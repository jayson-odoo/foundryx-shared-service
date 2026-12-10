"""Sales Order writes into AutoCount for consumer orders (plan 19).

First consumer: EcoHub till orders (``EW...`` numbers), via the CRM.

    !!  ONE CONSUMER ORDER NUMBER = AT MOST ONE SALES ORDER.  !!

AutoCount has no request id, no external id and no request-status endpoint
(plan 13 §4, AC-13-32): a write is synchronous and the only handle it gives back
is the persisted ``DocKey``/``DocNo``. So idempotency is ENTIRELY ours:

* ``ac_so_write`` holds one row per (tenant, company, order number) - the
  unique key is the guard against a second SO.
* The row is COMMITTED (status PENDING, ``attempts`` bumped) BEFORE the
  AutoCount call, so a process killed mid-call leaves a marker.
* An attempt whose outcome is not known (timeout, relay fault, killed process
  once its lease expires) is READ BACK by the SO header ``Ref`` - which carries
  the order number - before anything is written again. Never a blind resend.
* A refusal (``Status: Fail``) is definitive: recorded verbatim and released,
  so the next call simply tries again once the cause is fixed.

Two locks before any write (owner rule: ERP writes OFF by default; live books
only on the owner's own go): the company's ``so_write_enabled`` switch AND the
deployment's ``autocount_so_write_databases`` allow-list.

Every AutoCount call is logged (masked) to the Developer Logs under source
``autocount`` with ``external_ref`` = the order number. Logging commits the
session it is given, so it only ever runs right after our own commit.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings

from ..activity import ACTIVITY_ERROR, ACTIVITY_SUCCESS, record_activity, record_client_calls
from ..client import (
    AutoCountAppError,
    AutoCountClient,
    AutoCountError,
    build_read_filter,
    cancel_sales_order as client_cancel_sales_order,
    create_sales_order as client_create_sales_order,
    FILTER_DATE_FORMAT,
)
from ..models import (
    SO_CANCELLED,
    SO_FAILED,
    SO_PENDING,
    SO_SYNCED,
    SO_UNKNOWN,
    AcCompany,
    AcSoWrite,
)
from ..repositories import SoWriteRepository
from .company_service import AutocountServiceError, CompanyService

logger = logging.getLogger("foundryx.autocount.so_write")

# ── outcomes (the result a caller branches on) ────────────────────────────────
OUTCOME_CREATED = "created"  # we wrote it now
OUTCOME_EXISTING = "existing"  # already in the ledger; nothing sent
OUTCOME_RECOVERED = "recovered"  # an earlier unknown attempt had landed
OUTCOME_IN_PROGRESS = "in_progress"  # another attempt holds the row; retry later
OUTCOME_FAILED = "failed"  # AutoCount refused it (verbatim); retry after fixing
OUTCOME_UNKNOWN = "unknown"  # could not tell if it landed; retry reads back first
OUTCOME_CANCELLED = "cancelled"
OUTCOME_ALREADY_CANCELLED = "already_cancelled"
OUTCOME_NOT_FOUND = "not_found"
OUTCOME_NOT_CANCELLABLE = "not_cancellable"

# AutoCount's SO header ``Ref``. Assumed 30 (behaviour card Q1) - longer is
# refused up front rather than silently truncated (a truncated Ref would make
# the read-back miss and the next retry write a duplicate).
MAX_ORDER_REF_LENGTH = 30
# Header keys we own - a caller setting them would break the correlation.
RESERVED_HEADER_KEYS = ("Ref", "DocNo", "DocKey", "SODTL", "Cancelled")

DEFAULT_LEASE = timedelta(minutes=5)
DEFAULT_READ_BACK_CAP = 500
# Read-back window margin. AutoCount stamps ``CreatedTimeStamp`` in the
# server's LOCAL time and filters by whole day; a day either side covers any
# timezone and the day boundary.
READ_BACK_MARGIN = timedelta(days=1)

# Tests (and a smoke script) swap this to route every client through a fake.
DEFAULT_TRANSPORT_FACTORY: Optional[Callable[[], Any]] = None

_TRANSFERRED_KEYS = ("TransferedQty", "TransferedAOQty", "TransferredQty")


class SoWriteError(AutocountServiceError):
    pass


class SoWriteDisabled(SoWriteError):
    """Writes are switched off for this company (or this deployment)."""


class SoWriteInvalid(SoWriteError):
    """The request is malformed - refused before any AutoCount call."""


class ReadBackInconclusive(Exception):
    """The read-back could not prove presence OR absence (full page)."""


@dataclass
class SoWriteResult:
    outcome: str
    order_ref: str
    status: Optional[str] = None
    doc_no: Optional[str] = None
    doc_key: Optional[str] = None
    message: Optional[str] = None
    payload_changed: bool = False
    retryable: bool = False


def _json_safe(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def payload_hash(header: Dict[str, Any], lines: List[Dict[str, Any]]) -> str:
    raw = json.dumps(
        {"header": _json_safe(header), "lines": _json_safe(lines)},
        sort_keys=True,
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().upper() in ("T", "TRUE", "Y", "YES", "1")


def _is_transferred(doc: Dict[str, Any]) -> bool:
    """Any line delivered/invoiced (transferred to DO/IV) - never cancellable."""
    for line in doc.get("SODTL") or []:
        if not isinstance(line, dict):
            continue
        for key in _TRANSFERRED_KEYS:
            try:
                if Decimal(str(line.get(key) or 0)) > 0:
                    return True
            except Exception:  # noqa: BLE001 - unparseable = treat as transferred (safe side)
                return True
    return False


def allowed_databases() -> List[str]:
    raw = settings.autocount_so_write_databases or ""
    return [name.strip().upper() for name in raw.split(",") if name.strip()]


class SalesOrderWriteService:
    def __init__(
        self,
        db: Session,
        *,
        now: Optional[Callable[[], datetime]] = None,
        lease: timedelta = DEFAULT_LEASE,
        transport_factory: Optional[Callable[[], Any]] = None,
    ):
        self.db = db
        self._now_fn = now or (lambda: datetime.now(timezone.utc))
        self.lease = lease
        self.read_back_cap = DEFAULT_READ_BACK_CAP
        self._transport_factory = transport_factory
        self.ledger = SoWriteRepository(db)

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _now(self) -> datetime:
        return self._now_fn()

    def _company(self, tenant_id: str, company_id: str) -> AcCompany:
        return CompanyService(self.db).get(tenant_id, company_id)

    def _writable_company(self, tenant_id: str, company_id: str) -> AcCompany:
        company = self._company(tenant_id, company_id)
        if not company.is_active:
            raise SoWriteDisabled("This AutoCount company is inactive.")
        if not company.so_write_enabled:
            raise SoWriteDisabled(
                "Sales Order writing is switched off for this AutoCount company."
            )
        if (company.database_name or "").strip().upper() not in allowed_databases():
            raise SoWriteDisabled(
                "This AutoCount company is not on this deployment's list of books "
                "that may receive Sales Orders."
            )
        return company

    def _client(self, tenant_id: str, company: AcCompany) -> AutoCountClient:
        factory = self._transport_factory or DEFAULT_TRANSPORT_FACTORY
        transport = factory() if factory is not None else None
        return CompanyService(self.db).client_for(tenant_id, company, transport=transport)

    def _log(
        self,
        client: Optional[AutoCountClient],
        tenant_id: str,
        row: AcSoWrite,
        operation: str,
        result: SoWriteResult,
    ) -> None:
        """Call ONLY right after a commit - ``record_activity`` commits."""
        trace_id = f"acso-{row.id}"
        if client is not None:
            record_client_calls(
                self.db, client, tenant_id=tenant_id, trace_id=trace_id,
                external_ref=row.order_ref,
            )
        ok = result.outcome not in (OUTCOME_FAILED, OUTCOME_UNKNOWN, OUTCOME_NOT_CANCELLABLE)
        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation=f"{operation}: {result.outcome}",
            status=ACTIVITY_SUCCESS if ok else ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=row.order_ref,
            error_message=None if ok else result.message,
            response={"outcome": result.outcome, "docNo": result.doc_no},
        )

    @staticmethod
    def _result(row: AcSoWrite, outcome: str, **kw: Any) -> SoWriteResult:
        return SoWriteResult(
            outcome=outcome,
            order_ref=row.order_ref,
            status=row.status,
            doc_no=row.doc_no,
            doc_key=row.doc_key,
            **kw,
        )

    @staticmethod
    def _validate_ref(order_ref: Any) -> str:
        ref = str(order_ref or "").strip()
        if not ref:
            raise SoWriteInvalid("The order number is required.")
        if len(ref) > MAX_ORDER_REF_LENGTH:
            raise SoWriteInvalid(
                f"The order number is longer than {MAX_ORDER_REF_LENGTH} characters, "
                f"the most AutoCount's reference field holds."
            )
        return ref

    @staticmethod
    def _validate_body(header: Any, lines: Any) -> None:
        if not isinstance(header, dict):
            raise SoWriteInvalid("The order header must be an object.")
        reserved = [k for k in RESERVED_HEADER_KEYS if k in header]
        if reserved:
            raise SoWriteInvalid(
                f"The header may not set {', '.join(reserved)} - these are filled in "
                f"by the service."
            )
        if not str(header.get("DebtorCode") or "").strip():
            raise SoWriteInvalid("The header needs a DebtorCode.")
        if not isinstance(lines, list) or not lines:
            raise SoWriteInvalid("The order needs at least one line.")
        for index, line in enumerate(lines, start=1):
            if not isinstance(line, dict):
                raise SoWriteInvalid(f"Line {index} must be an object.")
            if not str(line.get("ItemCode") or "").strip():
                raise SoWriteInvalid(f"Line {index} needs an ItemCode.")
            if line.get("Qty") in (None, ""):
                raise SoWriteInvalid(f"Line {index} needs a Qty.")

    def _claim(self, row: AcSoWrite, token: str) -> bool:
        now = self._now()
        won = self.ledger.claim(
            row.id,
            row.tenant_id,
            row.company_id,
            released_statuses=(SO_FAILED, SO_UNKNOWN),
            stale_before=now - self.lease,
            token=token,
            now=now,
        )
        self.db.commit()
        self.db.refresh(row)
        return won

    def _lease_is_live(self, row: AcSoWrite) -> bool:
        claimed = row.claimed_at
        if claimed is None:
            return False
        if claimed.tzinfo is None:
            claimed = claimed.replace(tzinfo=timezone.utc)
        return claimed >= self._now() - self.lease

    def _release(self, row: AcSoWrite, status: str, error: Optional[str] = None) -> None:
        row.status = status
        row.claim_token = None
        row.claimed_at = None
        row.last_error = error
        self.db.commit()

    def _mark_synced(self, row: AcSoWrite, doc: Dict[str, Any]) -> None:
        row.doc_key = str(doc.get("DocKey")) if doc.get("DocKey") is not None else None
        row.doc_no = str(doc.get("DocNo")) if doc.get("DocNo") is not None else None
        status = SO_CANCELLED if _truthy(doc.get("Cancelled")) else SO_SYNCED
        if status == SO_CANCELLED and row.cancelled_at is None:
            row.cancelled_at = self._now()
        self._release(row, status)

    def _read_back(self, client: AutoCountClient, row: AcSoWrite) -> Optional[Dict[str, Any]]:
        """Find the SO an earlier, unknown-outcome attempt may have written,
        matched on ``Ref`` == order number, among SOs CREATED since that attempt.

        Raises ``ReadBackInconclusive`` when a full page came back without a
        match - absence is then NOT proven and nothing may be written.
        """
        since = (row.first_attempt_at or row.created_at or self._now())
        if since.tzinfo is None:
            since = since.replace(tzinfo=timezone.utc)
        payload = build_read_filter(record_count=self.read_back_cap)
        payload["CreatedTimeFrom"] = (since - READ_BACK_MARGIN).strftime(FILTER_DATE_FORMAT)
        payload["CreatedTimeTo"] = (self._now() + READ_BACK_MARGIN).strftime(FILTER_DATE_FORMAT)
        records = client.read("SalesOrder", payload).records
        matches = [r for r in records if str(r.get("Ref") or "").strip() == row.order_ref]
        if matches:
            if len(matches) > 1:
                logger.warning(
                    "AutoCount holds %d Sales Orders with Ref %s; using the first.",
                    len(matches), row.order_ref,
                )
            live = [m for m in matches if not _truthy(m.get("Cancelled"))]
            return (live or matches)[0]
        if len(records) >= self.read_back_cap:
            raise ReadBackInconclusive(
                "Could not confirm whether the Sales Order reached AutoCount (the "
                "look-up returned a full page). Nothing was written; try again."
            )
        return None

    def _read_by_doc_no(self, client: AutoCountClient, doc_no: str) -> Optional[Dict[str, Any]]:
        payload = build_read_filter(record_count=1, doc_numbers=[doc_no])
        records = client.read("SalesOrder", payload).records
        for record in records:
            if str(record.get("DocNo") or "") == doc_no:
                return record
        return None

    # ── public API ───────────────────────────────────────────────────────────

    def get(self, tenant_id: str, company_id: str, order_ref: str) -> Optional[AcSoWrite]:
        return self.ledger.get(tenant_id, company_id, str(order_ref or "").strip())

    def set_enabled(self, tenant_id: str, company_id: str, enabled: bool) -> AcCompany:
        company = self._company(tenant_id, company_id)
        company.so_write_enabled = bool(enabled)
        self.db.commit()
        self.db.refresh(company)
        return company

    def create_sales_order(
        self,
        tenant_id: str,
        company_id: str,
        order_ref: str,
        header: Dict[str, Any],
        lines: List[Dict[str, Any]],
    ) -> SoWriteResult:
        ref = self._validate_ref(order_ref)
        self._validate_body(header, lines)
        company = self._writable_company(tenant_id, company_id)
        digest = payload_hash(header, lines)
        token = str(uuid.uuid4())
        now = self._now()

        row = self.ledger.get(tenant_id, company.id, ref)
        needs_read_back = False
        if row is None:
            row = AcSoWrite(
                tenant_id=tenant_id,
                company_id=company.id,
                order_ref=ref,
                status=SO_PENDING,
                claimed_at=now,
                claim_token=token,
                payload_hash=digest,
                attempts=0,
                first_attempt_at=now,
            )
            self.db.add(row)
            try:
                self.db.commit()
            except IntegrityError:
                # A concurrent create inserted it first - it owns the attempt.
                self.db.rollback()
                row = self.ledger.get(tenant_id, company.id, ref)
                if row is None:  # pragma: no cover - defensive
                    raise
                if row.status in (SO_SYNCED, SO_CANCELLED):
                    return self._result(row, OUTCOME_EXISTING, payload_changed=row.payload_hash != digest)
                return self._result(row, OUTCOME_IN_PROGRESS, retryable=True,
                                    message="This order is being written right now; try again shortly.")
        else:
            if row.status in (SO_SYNCED, SO_CANCELLED):
                return self._result(
                    row, OUTCOME_EXISTING, payload_changed=row.payload_hash != digest
                )
            if row.status == SO_PENDING and self._lease_is_live(row):
                return self._result(row, OUTCOME_IN_PROGRESS, retryable=True,
                                    message="This order is being written right now; try again shortly.")
            prior = row.status
            if not self._claim(row, token):
                return self._result(row, OUTCOME_IN_PROGRESS, retryable=True,
                                    message="This order is being written right now; try again shortly.")
            # A refusal (FAILED) is definitive - nothing landed. Anything else
            # (UNKNOWN, or a dead holder's PENDING) may have landed.
            needs_read_back = prior != SO_FAILED
            row.payload_hash = digest
            if row.first_attempt_at is None:
                row.first_attempt_at = now
            self.db.commit()

        client = self._client(tenant_id, company)
        try:
            result = self._do_create(client, row, header, lines, needs_read_back)
        finally:
            client.close()
        self._log(client, tenant_id, row, "create sales order", result)
        return result

    def _do_create(
        self,
        client: AutoCountClient,
        row: AcSoWrite,
        header: Dict[str, Any],
        lines: List[Dict[str, Any]],
        needs_read_back: bool,
    ) -> SoWriteResult:
        if needs_read_back:
            try:
                found = self._read_back(client, row)
            except (AutoCountError, ReadBackInconclusive) as exc:
                message = getattr(exc, "message", None) or str(exc)
                self._release(row, SO_UNKNOWN, message)
                return self._result(row, OUTCOME_UNKNOWN, message=message, retryable=True)
            if found is not None:
                self._mark_synced(row, found)
                return self._result(row, OUTCOME_RECOVERED)

        # Sign in BEFORE the write so a sign-in failure is known to have
        # happened with nothing sent - a clean, retryable refusal.
        try:
            client.ensure_session()
        except AutoCountError as exc:
            self._release(row, SO_FAILED, exc.message)
            return self._result(row, OUTCOME_FAILED, message=exc.message, retryable=True)

        # The attempt marker is DURABLE before the request leaves: a process
        # killed from here on leaves a PENDING row that will be read back.
        row.attempts = (row.attempts or 0) + 1
        self.db.commit()

        record = {
            **_json_safe(header),
            "Ref": row.order_ref,
            "SODTL": _json_safe(lines),
        }
        try:
            doc = client_create_sales_order(client, record)
        except AutoCountAppError as exc:
            # ``Status: Fail`` - AutoCount refused; nothing was written.
            self._release(row, SO_FAILED, exc.message)
            return self._result(row, OUTCOME_FAILED, message=exc.message, retryable=True)
        except AutoCountError as exc:
            # Timeout / relay fault / odd success body: may have landed.
            message = (
                f"Could not confirm the Sales Order was created ({exc.message}). "
                f"The next try checks AutoCount first."
            )
            self._release(row, SO_UNKNOWN, message)
            return self._result(row, OUTCOME_UNKNOWN, message=message, retryable=True)

        if not doc.get("DocNo"):
            message = "AutoCount accepted the Sales Order but returned no document number."
            self._release(row, SO_UNKNOWN, message)
            return self._result(row, OUTCOME_UNKNOWN, message=message, retryable=True)
        self._mark_synced(row, doc)
        return self._result(row, OUTCOME_CREATED)

    def cancel_sales_order(
        self,
        tenant_id: str,
        company_id: str,
        order_ref: str,
        reason: str = "",
    ) -> SoWriteResult:
        ref = self._validate_ref(order_ref)
        company = self._writable_company(tenant_id, company_id)
        reason = str(reason or "").strip()

        row = self.ledger.get(tenant_id, company.id, ref)
        if row is None:
            return SoWriteResult(
                outcome=OUTCOME_NOT_FOUND, order_ref=ref,
                message="No Sales Order was created for this order.",
            )
        if row.status == SO_CANCELLED:
            return self._result(row, OUTCOME_ALREADY_CANCELLED)
        if row.status == SO_FAILED:
            return self._result(row, OUTCOME_NOT_FOUND,
                                message="No Sales Order was created for this order.")
        if row.status == SO_PENDING and self._lease_is_live(row):
            return self._result(row, OUTCOME_IN_PROGRESS, retryable=True,
                                message="This order is being written right now; try again shortly.")

        needs_read_back = row.status != SO_SYNCED
        if needs_read_back and not self._claim(row, str(uuid.uuid4())):
            return self._result(row, OUTCOME_IN_PROGRESS, retryable=True,
                                message="This order is being written right now; try again shortly.")

        client = self._client(tenant_id, company)
        try:
            result = self._do_cancel(client, row, reason, needs_read_back)
        finally:
            client.close()
        self._log(client, tenant_id, row, "cancel sales order", result)
        return result

    def _do_cancel(
        self, client: AutoCountClient, row: AcSoWrite, reason: str, needs_read_back: bool
    ) -> SoWriteResult:
        if needs_read_back:
            try:
                found = self._read_back(client, row)
            except (AutoCountError, ReadBackInconclusive) as exc:
                message = getattr(exc, "message", None) or str(exc)
                self._release(row, SO_UNKNOWN, message)
                return self._result(row, OUTCOME_UNKNOWN, message=message, retryable=True)
            if found is None:
                message = "No Sales Order was created for this order."
                self._release(row, SO_FAILED, "Not found in AutoCount on read-back.")
                return self._result(row, OUTCOME_NOT_FOUND, message=message)
            self._mark_synced(row, found)

        try:
            doc = self._read_by_doc_no(client, row.doc_no or "")
        except AutoCountError as exc:
            self.db.commit()
            return self._result(row, OUTCOME_UNKNOWN, message=exc.message, retryable=True)

        if doc is None:
            row.last_error = f"Sales Order {row.doc_no} is no longer in AutoCount."
            self.db.commit()
            return self._result(row, OUTCOME_NOT_FOUND, message=row.last_error)
        if _truthy(doc.get("Cancelled")):
            row.cancel_reason = row.cancel_reason or reason or None
            row.cancelled_at = row.cancelled_at or self._now()
            self._release(row, SO_CANCELLED)
            return self._result(row, OUTCOME_ALREADY_CANCELLED)
        if _is_transferred(doc):
            message = (
                f"Sales Order {row.doc_no} cannot be cancelled: it is already "
                f"delivered or invoiced."
            )
            row.last_error = message
            self.db.commit()
            return self._result(row, OUTCOME_NOT_CANCELLABLE, message=message)

        try:
            client_cancel_sales_order(client, row.doc_no or "")
        except AutoCountAppError as exc:
            row.last_error = exc.message
            self.db.commit()
            return self._result(row, OUTCOME_FAILED, message=exc.message, retryable=True)
        except AutoCountError as exc:
            message = (
                f"Could not confirm the cancel ({exc.message}). The next try checks "
                f"AutoCount first."
            )
            row.last_error = message
            self.db.commit()
            return self._result(row, OUTCOME_UNKNOWN, message=message, retryable=True)

        row.cancel_reason = reason or None
        row.cancelled_at = self._now()
        self._release(row, SO_CANCELLED)
        return self._result(row, OUTCOME_CANCELLED)
