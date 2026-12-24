"""Till-order Sales Orders (SS-AUTOCOUNT-SO-WRITE): create and cancel ONE AutoCount SO per consumer
order number (EcoHub till order ``EW...``).

    !!  ONE ORDER NUMBER = AT MOST ONE SALES ORDER, WHATEVER RETRIES, TIMEOUTS OR KILLS HAPPEN.  !!

This is a thin layer. Every write goes through the gateway's own ``OperationService.run_primitive`` +
``PrimitiveService.create_doc`` / ``cancel_doc``, so the db3-only write guard, the company write mode,
the vendor capability switches, the in-flight action row committed before the call, the never-retried
vendor call, the call log and the unknown-outcome look-up (``_create_resend``) all apply unchanged.
What this layer adds (AutoCount has no vendor idempotency, plan 13 section 4 / AC-13-32):

* ONE idempotency key per order number (``till-order:<ref>``) under a fixed ledger key id, so the guard
  holds whichever API key (or rotated key) the CRM sends with; the unique index on the operation ledger
  then rejects a racing second create.
* The order number in the SO header ``Ref``, and the look-up of an unknown outcome also requires that
  ``Ref`` (``operations.MATCH_REF``).
* ``ac_till_order``: order number -> SO (``doc_key``/``doc_no``), the body last sent (a retry after an
  unknown outcome resends it UNCHANGED, so the gateway looks the SO up instead of answering
  ``IDEMPOTENCY_CONFLICT``), and the cancel.
* Cancel by order number, with clear no-op results (already cancelled, never created).

The answers name a ``result`` (created | existing | recovered | in_progress | failed | unknown |
needs_attention | cancelled | already_cancelled | not_found | not_cancellable) next to the gateway's own
``outcome`` / ``errorCode``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modules.autocount.models import (
    TILL_CANCELLED,
    TILL_FAILED,
    TILL_NEEDS_ATTENTION,
    TILL_PENDING,
    TILL_SYNCED,
    TILL_UNKNOWN,
    AcTillOrder,
    AcWriteOperation,
)
from modules.autocount.write_back.frame import (
    BUSY_WINDOW_SECONDS,
    OUTCOME_DONE,
    OUTCOME_MISMATCH,
    OUTCOME_PENDING,
    OUTCOME_REFUSED,
    OUTCOME_VENDOR_ERROR,
)
from modules.autocount.write_back.operations import (
    IDEMPOTENCY_CONFLICT,
    IN_PROGRESS,
    MATCH_REF,
    NEEDS_ATTENTION,
    OPERATION_IN_PROGRESS,
    EARLIER_SEND_OPEN,
    PRE_SAVE_REFUSALS,
    OperationService,
)
from modules.autocount.write_back.primitives import (
    DOC_BUSY,
    DOC_CANCELLED,
    DOC_HAS_TRANSFERS,
    DOC_NOT_FOUND,
    ROW_HAS_TRANSFERS,
    ROW_RECEIVED,
    VENDOR_REFUSED,
    PrimitiveResult,
    PrimitiveService,
)

logger = logging.getLogger("foundryx.autocount")
MYT = timezone(timedelta(hours=8))  # AutoCount's books run on Malaysia time

KIND = "SO"
# The operation ledger's key column for till orders: NOT the caller's API key, so the idempotency
# holds across keys. Non-NULL on purpose: Postgres treats NULLs as distinct, so a NULL key id would
# let the unique index admit two racing creates.
TILL_KEY_ID = "till-orders"
# AutoCount's SO ``Ref``. Longer is refused up front: a cut Ref would make the look-up miss.
MAX_REF_LENGTH = 30
_REF_RE = re.compile(r"^[\x21-\x7e]+$")  # printable, no spaces (also safe inside an idempotency key)

RESULT_CREATED = "created"
RESULT_EXISTING = "existing"
RESULT_RECOVERED = "recovered"
RESULT_IN_PROGRESS = "in_progress"
RESULT_FAILED = "failed"
RESULT_UNKNOWN = "unknown"
RESULT_NEEDS_ATTENTION = "needs_attention"
RESULT_CANCELLED = "cancelled"
RESULT_ALREADY_CANCELLED = "already_cancelled"
RESULT_NOT_FOUND = "not_found"
RESULT_NOT_CANCELLABLE = "not_cancellable"

TILL_REF_INVALID = "TILL_REF_INVALID"
TILL_REF_CONFLICT = "TILL_REF_CONFLICT"
# a cancel settling an unknown create only LOOKS AutoCount up; when nothing is found it answers this
# instead of writing (a cancel never creates an SO)
TILL_NOT_CREATED = "TILL_NOT_CREATED"
_NOT_CANCELLABLE_CODES = (DOC_HAS_TRANSFERS, ROW_HAS_TRANSFERS, ROW_RECEIVED)
IN_PROGRESS_MESSAGE = "This order is being written to AutoCount right now. Please try again shortly."
NOT_CREATED_MESSAGE = "No sales order was created in AutoCount for this order."
NOT_CANCELLABLE_MESSAGE = "This sales order is already delivered or invoiced in AutoCount, so it cannot be cancelled."


class TillOrderInvalid(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def create_key(ref: str) -> str:
    return f"till-order:{ref}"


def cancel_key(ref: str) -> str:
    return f"till-order-cancel:{ref}"


def check_ref(order_ref: Any) -> str:
    ref = str(order_ref or "").strip()
    if not ref or len(ref) > MAX_REF_LENGTH or not _REF_RE.match(ref):
        raise TillOrderInvalid(
            TILL_REF_INVALID, f"orderRef must be 1 to {MAX_REF_LENGTH} printable characters without spaces.")
    return ref


def _hash(params: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class TillOrderService:
    def __init__(self, db: Session, ops: OperationService, prims: PrimitiveService,
                 *, now: Optional[Callable[[], datetime]] = None) -> None:
        self.db = db
        self.ops = ops
        self.prims = prims
        self._now = now or (lambda: datetime.now(timezone.utc))

    # ── ledger ───────────────────────────────────────────────────────────────

    def get(self, tenant_id: str, company_id: str, order_ref: str, *, lock: bool = False) -> Optional[AcTillOrder]:
        """Tenant- AND company-scoped (AC-13-41). ``lock``: row lock until the next commit (Postgres;
        SQLite ignores it)."""
        query = self.db.query(AcTillOrder).filter(
            AcTillOrder.tenant_id == tenant_id, AcTillOrder.company_id == company_id,
            AcTillOrder.order_ref == order_ref)
        return (query.with_for_update() if lock else query).one_or_none()

    def read(self, tenant_id: str, company_id: str, order_ref: str) -> Dict[str, Any]:
        """The ledger row as an answer; never calls AutoCount."""
        ref = check_ref(order_ref)
        row = self.get(tenant_id, company_id, ref)
        if row is None:
            return self.answer(None, RESULT_NOT_FOUND, ref=ref, message=NOT_CREATED_MESSAGE)
        return self.answer(row, row.status, message=row.message or "")

    def _row(self, tenant_id: str, company_id: str, ref: str) -> AcTillOrder:
        row = self.get(tenant_id, company_id, ref)
        if row is not None:
            return row
        row = AcTillOrder(tenant_id=tenant_id, company_id=company_id, order_ref=ref, status=TILL_PENDING)
        self.db.add(row)
        try:
            self.db.commit()
        except IntegrityError:  # a racing first create inserted it
            self.db.rollback()
            row = self.get(tenant_id, company_id, ref)
            if row is None:  # pragma: no cover - defensive
                raise
        return row

    def _op(self, tenant_id: str, company_id: str, key: str) -> Optional[AcWriteOperation]:
        return self.ops.ops.by_key(tenant_id, company_id, TILL_KEY_ID, key)

    def _free_stale(self, tenant_id: str, company_id: str, op: Optional[AcWriteOperation]) -> None:
        """A run killed mid-call leaves its operation ``in_progress``; past the busy window it is the gateway's
        own ``pending_verification`` (the API-start sweep does the same), which the next create looks up."""
        if op is None or op.status != IN_PROGRESS:
            return
        window = self._now() - timedelta(seconds=BUSY_WINDOW_SECONDS)
        if self.ops.ops.expire_stale_operation(op.tenant_id, op.company_id, op.id, window):
            self.db.commit()
            self.db.refresh(op)

    @staticmethod
    def answer(row: Optional[AcTillOrder], result: str, *, ref: str = "", gateway: Optional[Dict[str, Any]] = None,
               message: Optional[str] = None, payload_changed: bool = False) -> Dict[str, Any]:
        gateway = gateway or {}
        return {
            "orderRef": row.order_ref if row is not None else ref,
            "result": result,
            "status": row.status if row is not None else None,
            "docKey": row.doc_key if row is not None else None,
            "docNo": row.doc_no if row is not None else None,
            "outcome": gateway.get("outcome"),
            "errorCode": gateway.get("errorCode"),
            "operationId": gateway.get("operationId"),
            "message": message if message is not None else (gateway.get("message") or ""),
            "payloadChanged": payload_changed,
            "warnings": list(gateway.get("warnings") or []),
        }

    # ── create ───────────────────────────────────────────────────────────────

    def create(
        self, *, tenant_id: str, company_id: str, order_ref: str, params: Dict[str, Any],
        header: Dict[str, Any], lines: List[Dict[str, Any]], key_id: Optional[str] = None,
        lookup_only: bool = False,
    ) -> Dict[str, Any]:
        """``params`` = the caller's camelCase ``{header, lines}``; ``header`` / ``lines`` = the same in
        AutoCount field names (the gateway's own parsing). ``key_id`` = the caller's API key, kept on the
        action rows for the audit only. ``lookup_only``: settle an earlier attempt by looking AutoCount up,
        never POST (a cancel uses it: nothing found = ``failed`` / ``TILL_NOT_CREATED``)."""
        ref = check_ref(order_ref)
        given_ref = str((params.get("header") or {}).get("ref") or "").strip()
        if given_ref and given_ref != ref:
            raise TillOrderInvalid(TILL_REF_CONFLICT, "header.ref must be left out: it is set to the orderRef.")
        params = _json_safe({"header": {**(params.get("header") or {}), "ref": ref},
                             "lines": params.get("lines") or [], MATCH_REF: True})
        header = _json_safe({**header, "Ref": ref})
        lines = _json_safe(lines)
        digest = _hash(params)

        row = self._row(tenant_id, company_id, ref)
        if row.status in (TILL_SYNCED, TILL_CANCELLED):
            return self.answer(row, RESULT_EXISTING, message="", payload_changed=row.payload_hash != digest)

        self._free_stale(tenant_id, company_id, self._op(tenant_id, company_id, create_key(ref)))
        # serialise first attempts per order number: the lock holds until run_primitive commits its operation
        # row, so a racing create then sees that operation (and resends THIS body) instead of a different one
        row = self.get(tenant_id, company_id, ref, lock=True) or row
        if row.status in (TILL_SYNCED, TILL_CANCELLED):
            self.db.commit()
            return self.answer(row, RESULT_EXISTING, message="", payload_changed=row.payload_hash != digest)
        op = self._op(tenant_id, company_id, create_key(ref))
        sent = row.sent_json if isinstance(row.sent_json, dict) else None
        # only an attempt that MAY have landed is settled with its own body; a refused one never landed
        # (the gateway releases its key), so the caller's corrected body runs fresh
        prior = op is not None and row.status != TILL_FAILED
        if prior and sent:
            # the earlier attempt may have landed: resend THAT body so the gateway looks the SO up (a new body
            # would be IDEMPOTENCY_CONFLICT and could never settle it)
            params, header, lines = sent["params"], sent["header"], sent["lines"]
        payload_changed = _hash(params) != digest
        if not lookup_only:
            row.sent_json = {"params": params, "header": header, "lines": lines}
            row.payload_hash = _hash(params)
        # no commit here: run_primitive's own commit of its operation row also releases the row lock

        def call() -> PrimitiveResult:
            if lookup_only:
                return PrimitiveResult(None, OUTCOME_REFUSED, TILL_NOT_CREATED, NOT_CREATED_MESSAGE)
            return self.prims.create_doc(tenant_id=tenant_id, company_id=company_id, kind=KIND,
                                         header=header, lines=lines, key_id=key_id)

        answer = self.ops.run_primitive(
            tenant_id=tenant_id, company_id=company_id, key_id=TILL_KEY_ID, idempotency_key=create_key(ref),
            name="create_doc", kind=KIND, doc_key=None, params=params, call=call, frame=self.prims,
        )
        self.db.commit()
        self.db.expire_all()
        row = self.get(tenant_id, company_id, ref) or row
        op = self._op(tenant_id, company_id, create_key(ref))
        row.create_operation_id = op.id if op is not None else row.create_operation_id
        result = self._settle_create(row, answer, prior, header, op)
        self.db.commit()
        return self.answer(row, result, gateway=dict(answer, operationId=answer.get("operationId") or row.create_operation_id),
                           payload_changed=payload_changed)

    def _settle_create(self, row: AcTillOrder, answer: Dict[str, Any], prior: bool, header: Dict[str, Any],
                       op: Optional[AcWriteOperation]) -> str:
        outcome, code = answer.get("outcome"), answer.get("errorCode")
        if row.status in (TILL_SYNCED, TILL_CANCELLED) and not (outcome in (OUTCOME_DONE, OUTCOME_MISMATCH)
                                                               and answer.get("docKey")):
            return RESULT_EXISTING  # a racing call already settled it: never downgrade
        row.error_code, row.message = code, answer.get("message") or None
        if outcome in (OUTCOME_DONE, OUTCOME_MISMATCH) and answer.get("docKey"):
            # mismatch = the SO exists but read back differently: it is still THE SO (never create another)
            row.status, row.doc_key, row.doc_no = TILL_SYNCED, int(answer["docKey"]), answer.get("docNo")
            document = answer.get("document") if isinstance(answer.get("document"), dict) else {}
            # the cancel reads the SO by its date: AutoCount's own, else the date sent, else today in MYT
            row.doc_date = (_ymd(document.get("DocDate") or document.get("docDate")) or _ymd(header.get("DocDate"))
                            or row.doc_date or datetime.now(MYT).date().isoformat())
            if outcome == OUTCOME_DONE:
                row.error_code = None
            return RESULT_RECOVERED if prior else RESULT_CREATED
        if code in (OPERATION_IN_PROGRESS, DOC_BUSY):
            return RESULT_IN_PROGRESS
        if code == IDEMPOTENCY_CONFLICT:  # unreachable while sent_json is kept in step; never a write
            row.status = TILL_UNKNOWN
            return RESULT_UNKNOWN
        if outcome == NEEDS_ATTENTION:
            row.status = TILL_NEEDS_ATTENTION
            return RESULT_NEEDS_ATTENTION
        snapshot = op.snapshot_json if op is not None and isinstance(op.snapshot_json, dict) else {}
        if not snapshot.get(EARLIER_SEND_OPEN) and (outcome == OUTCOME_REFUSED or (
                outcome == OUTCOME_VENDOR_ERROR and snapshot.get("vendorClass") in PRE_SAVE_REFUSALS)):
            # only what provably saved nothing (the gateway's own release rule); any other vendor refusal may
            # have landed and stays unknown, so the next create or cancel looks it up
            row.status = TILL_FAILED
            return RESULT_FAILED
        row.status = TILL_UNKNOWN  # vendor_error / pending_verification: may have landed, looked up next time
        return RESULT_UNKNOWN

    # ── cancel ───────────────────────────────────────────────────────────────

    def cancel(self, *, tenant_id: str, company_id: str, order_ref: str, reason: str = "",
               key_id: Optional[str] = None) -> Dict[str, Any]:
        ref = check_ref(order_ref)
        reason = str(reason or "").strip()[:500]
        row = self.get(tenant_id, company_id, ref)
        if row is None:
            return self.answer(None, RESULT_NOT_FOUND, ref=ref, message=NOT_CREATED_MESSAGE)
        if row.status == TILL_CANCELLED:
            return self.answer(row, RESULT_ALREADY_CANCELLED, message="")
        if row.status in (TILL_PENDING, TILL_UNKNOWN) and isinstance(row.sent_json, dict):
            # the create's outcome is not known: settle it first (a look-up, never a blind second create)
            settled = self.create(tenant_id=tenant_id, company_id=company_id, order_ref=ref,
                                  params=row.sent_json["params"], header=row.sent_json["header"],
                                  lines=row.sent_json["lines"], key_id=key_id, lookup_only=True)
            row = self.get(tenant_id, company_id, ref) or row
            if row.status != TILL_SYNCED:
                if row.status == TILL_FAILED:
                    return self.answer(row, RESULT_NOT_FOUND, message=NOT_CREATED_MESSAGE)
                return dict(settled, result=settled["result"] if settled["result"] != RESULT_CREATED else RESULT_UNKNOWN)
        if row.status in (TILL_FAILED, TILL_PENDING):
            return self.answer(row, RESULT_NOT_FOUND, message=NOT_CREATED_MESSAGE)
        if row.status == TILL_NEEDS_ATTENTION or row.doc_key is None:
            return self.answer(row, RESULT_NEEDS_ATTENTION, message=row.message or "")

        doc_date = _as_date(row.doc_date)
        answer = self.ops.run_primitive(
            tenant_id=tenant_id, company_id=company_id, key_id=TILL_KEY_ID, idempotency_key=cancel_key(ref),
            name="cancel_doc", kind=KIND, doc_key=row.doc_key, params={"orderRef": ref},
            call=lambda: self.prims.cancel_doc(tenant_id=tenant_id, company_id=company_id, kind=KIND,
                                               doc_key=int(row.doc_key), doc_date=doc_date, key_id=key_id),
            frame=self.prims,
        )
        self.db.expire_all()
        row = self.get(tenant_id, company_id, ref) or row
        op = self._op(tenant_id, company_id, cancel_key(ref))
        row.cancel_operation_id = op.id if op is not None else row.cancel_operation_id
        result, message = self._settle_cancel(row, answer, reason)
        self.db.commit()
        return self.answer(row, result, gateway=dict(answer, operationId=answer.get("operationId") or row.cancel_operation_id),
                           message=message)

    def _settle_cancel(self, row: AcTillOrder, answer: Dict[str, Any], reason: str) -> Tuple[str, Optional[str]]:
        outcome, code = answer.get("outcome"), answer.get("errorCode")
        if outcome == OUTCOME_DONE or code == DOC_CANCELLED:
            row.status = TILL_CANCELLED
            row.cancel_reason = row.cancel_reason or reason or None
            row.cancelled_at = row.cancelled_at or self._now()
            row.error_code = None
            return (RESULT_CANCELLED if outcome == OUTCOME_DONE else RESULT_ALREADY_CANCELLED), ""
        if code in _NOT_CANCELLABLE_CODES:
            return RESULT_NOT_CANCELLABLE, NOT_CANCELLABLE_MESSAGE
        if code == DOC_NOT_FOUND:
            return RESULT_NOT_FOUND, f"Sales order {row.doc_no or ''} is no longer in AutoCount.".replace("  ", " ")
        if code in (OPERATION_IN_PROGRESS, DOC_BUSY):
            return RESULT_IN_PROGRESS, IN_PROGRESS_MESSAGE
        if outcome == OUTCOME_REFUSED or (outcome == OUTCOME_VENDOR_ERROR and code == VENDOR_REFUSED):
            return RESULT_FAILED, None
        if outcome == NEEDS_ATTENTION:
            return RESULT_NEEDS_ATTENTION, None
        if outcome in (OUTCOME_PENDING, OUTCOME_VENDOR_ERROR, OUTCOME_MISMATCH):
            return RESULT_UNKNOWN, None
        return RESULT_UNKNOWN, None


def _ymd(value: Any) -> Optional[str]:
    text = str(value or "")[:10].replace("/", "-")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _as_date(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None
