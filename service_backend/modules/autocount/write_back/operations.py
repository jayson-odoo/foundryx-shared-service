"""Write-back operations (plan 57 section 5.3, AC-57-30..40).

The level-2 unit a caller asks for: link / unlink / relink of a PO row (to an SO
row) or an SPO row (to a PO row), and the plan 55 split link, each under an
idempotency key. AutoCount never changes a link in place, so a row operation is
snapshot -> ONE replace PUT (the row ``"D"`` plus a new row with the new link or
none, plan 61 F4 / F5, all or nothing F8) -> move the new row's location and
delivery date back (AutoCount forces HQ and clears the date on a new linked row),
every step one primitive (``PrimitiveService``, no second write frame). A partly
received row is cut to its received qty and the remainder added. The cross-step
busy lock is the ``in_progress`` partial unique index of ``ac_write_operation``.
A replace that landed wrong (or a remainder add that failed) is recovered from the
snapshot; when that fails too the operation is ``needs_attention``, one alert mail
goes out and nothing is retried automatically; ``resume`` re-reads AutoCount and
re-creates the line only when it is still absent.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import html
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, ContextManager, Dict, Iterator, List, Optional, Tuple, Union

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from modules.autocount.alerts import _safe_subject, alert_recipients
from modules.autocount.models import AcCompany, AcSpoPoLink, AcWriteAction, AcWriteOperation
from modules.autocount.repositories import CompanyRepository
from modules.autocount.write_back import (
    call_log as cl, capabilities, frame, guard, payloads, print_door, simulate, timeout_readback,
)
from modules.autocount.write_back.guard import WriteConnectionError
from modules.autocount.write_back.constants import EDIT_PO_PATH
from modules.autocount.write_back.frame import (
    BUSY_WINDOW_SECONDS,
    DOC_BUSY,
    DOC_STALE,
    INTERNAL_ERROR,
    OUTCOME_DONE,
    OUTCOME_MISMATCH,
    OUTCOME_PENDING,
    OUTCOME_REFUSED,
    OUTCOME_VENDOR_ERROR,
    VENDOR_UNSUPPORTED,
    WRITE_DISABLED,
    WriteActionResult,
    _dec,
)
from modules.autocount.write_back.doc_kinds import KINDS, WIRE_SLUGS
from modules.autocount.write_back.project_registration import ProjectRegistrationService
from modules.autocount.write_back.link_index import refresh_po_links_from_doc
from modules.autocount.write_back.link_lock import SoRowBusy, link_locks, so_row_locks
from modules.autocount.write_back.payloads import WriteRefusal
from modules.autocount.write_back.primitives import (
    LOOKUP_FAILED,
    LOOKUP_FAILED_MESSAGE,
    NOT_YET_CONFIRMED_MESSAGE,
    ROW_NEEDS_ATTENTION,
    VENDOR_REFUSED,
    VENDOR_TIMEOUT,
    VENDOR_TIMEOUT_MESSAGE,
    PrimitiveResult,
    PrimitiveService,
    is_vendor_timeout,
)
from modules.autocount.write_back.reader import DocReadError
from modules.autocount.write_back.repository import (
    DEAD_CLAIM_SECONDS,
    OUTCOME_IN_FLIGHT,
    OperationRepository,
    SpoPoLinkRepository,
)
from modules.autocount.write_back.service import WriteBackService, verify_split

logger = logging.getLogger("foundryx.autocount")

Doc = Dict[str, Any]

# operation statuses (= the answer's outcome)
IN_PROGRESS = "in_progress"
DONE = "done"
REFUSED = "refused"
RECOVERED = "recovered"
NEEDS_ATTENTION = "needs_attention"
PENDING = "pending_verification"
VENDOR_ERROR = "vendor_error"

IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
OPERATION_IN_PROGRESS = "OPERATION_IN_PROGRESS"
IN_PROGRESS_MESSAGE = "This change is still being saved in AutoCount. Please check again in a moment."
# SS-WRITE-STUCK-FREE: a busy answer's ``retryAfterSeconds`` = when the holding run is either finished or treated
# as dead, never more than this (a live run usually answers well before; the CRM polls again then).
RETRY_AFTER_MAX_SECONDS = 30
# AUTOCOUNT-STRANDED-OPS-B: the single-document writes whose unknown outcome a same-key resend looks up
LOOKUP_PRIMITIVES = ("edit_doc", "add_line", "delete_line", "cancel_doc")
OWNED_ACTIONS = "actionsCarryOperation"  # snapshot_json marker: this row's actions carry its id
# "not in AutoCount" is trusted only once the latest possible PUT has had time to finish: the action row is made
# before the reads that precede the PUT, the PUT may go out up to the action deadline later, then run up to the
# vendor's write timeout. A fresh run before then could write twice. Stays under the busy window, so a row the
# crash sweep flipped is always settled.
VENDOR_WRITE_TIMEOUT_SECONDS = 90  # = AutoCountWriteClient's default timeout
LAND_MARGIN_SECONDS = 60  # how long after the client gave up a save may still commit
LOOKUP_SETTLE_SECONDS = int(frame.ACTION_DEADLINE_SECONDS) + VENDOR_WRITE_TIMEOUT_SECONDS + LAND_MARGIN_SECONDS
CREATE_SETTLING_MESSAGE = "AutoCount is still being checked. Press again in a few minutes."
LEGACY_MATCH_SLACK_SECONDS = 5  # app clock vs database clock, for rows written before actions carried them
NOT_CHECKABLE_MESSAGE = ("This change could not be checked automatically. Check the document in AutoCount "
                         "before changing it again.")
SUPERSEDED = "SUPERSEDED"  # PO-LINK-STUCK-RECONCILE-B s2: a parked operation an operator closed, nothing written
SUPERSEDED_MESSAGE = "Closed without changing AutoCount. A new link press starts fresh."
NOT_LINKED_MESSAGE = "Nothing of this link is in AutoCount. Please try again."
STILL_DIFFERENT_MESSAGE = ("AutoCount shows this line differently from the link that was sent. Check the purchase "
                           "order in AutoCount, then try again or close it.")
UNKNOWN_OPERATION = "UNKNOWN_OPERATION"
OPERATION_NOT_RESUMABLE = "OPERATION_NOT_RESUMABLE"
INVALID_PARAMS = "INVALID_PARAMS"
ROW_RECEIVED = "ROW_RECEIVED"
TRANSFER_STATE_UNKNOWN = "TRANSFER_STATE_UNKNOWN"
LOCATION_NOT_MOVED = "LOCATION_NOT_MOVED"
ROW_VALUES_NOT_KEPT = "ROW_VALUES_NOT_KEPT"
NOT_APPLIED = "OPERATION_NOT_APPLIED"
SPLIT_LINK = "split_link"
LINK_BATCH = "link_batch"  # plan 62: one PO row to N SO rows in one PUT
LINK_DOC_BATCH = "link_doc_batch"  # plan 69: every linked row of ONE PO document, one PUT per chunk
SPO_MOVE = "spo_move_row"  # plan 71: move / split one SPO row onto another PO row, ONE PUT on the SPO
_COMPOSITE_OPS = (SPLIT_LINK, LINK_BATCH, LINK_DOC_BATCH, SPO_MOVE)  # the operations outside ``OPS``
TARGET_RECEIVED = "TARGET_RECEIVED"  # plan 71: the target PO row is fully received
SPO_NOT_FOLLOWED = "SPO_NOT_FOLLOWED"  # plan 71 slice 2: the PO link landed, an SPO row did not follow (resumable)
# Plan 71 slice 2 (review round 2): the SPO row fields the follow PUT sends again (``payloads.LINE_KEYS`` less the
# transfer markers every sent row carries); the PUT goes only while each still reads as planned.
FOLLOW_KEPT_FIELDS = tuple(k for k in payloads.LINE_KEYS if k not in payloads.NORMAL_ROW_KEYS)
# Plan 69 D2: new linked rows per link PUT (a chunk); a longer document batch is split, never refused.
MAX_LINES_PER_PUT = 40
SOME_LINES_NOT_LINKED = "SOME_LINES_NOT_LINKED"  # plan 69: a done document batch with skipped / failed lines
NOT_SENT = "NOT_SENT"  # plan 69: a document batch line whose chunk was never sent (an earlier chunk stopped)
ALL_LINKS_SKIPPED = "ALL_LINKS_SKIPPED"
RESTORE_NOT_LANDED = "RESTORE_NOT_LANDED"  # plan 65 D3: the batch's restore PUT did not land (resumable)
FOC_ON_ROW = "FOC_ON_ROW"  # plan 65 D2a: the line would take the whole of a row carrying FOC (hapi cannot move it)
# Plan 71 (owner 20 Nov; CRM SS contract, sorento-crm#2607): an unlink's ``return_to_dtl_key`` row could not
# take the qty back (not found / not open / tied / another item or unit / ...). ONE warning code on a done
# unlink (the qty went the plan 66 / plan 62 way instead), never a refusal. The precise reason is logged.
RETURN_SOURCE_NOT_OPEN = "RETURN_SOURCE_NOT_OPEN"
RETURN_WARNINGS = frozenset({RETURN_SOURCE_NOT_OPEN})
QTY_ABOVE_OPEN = "QTY_ABOVE_OPEN"  # PO-LINK-REMARK-SS: the quantity to move is above the PO row's open quantity
QTY_ABOVE_OPEN_MESSAGE = "The quantity is more than what is still open on this purchase order line."
# Plan 69 D2: no size refusal a real press can reach - only a body guard far above a PO's row count.
MAX_BATCH_LINKS = 2000
TEMPLATE_KEY = "autocount_write_needs_attention"

# Plan 62 review: vendor exception classes proven to refuse BEFORE anything is saved (db3 probe, 11 Nov
# 2026): a create refused with one of these created no document, so its key is released at once.
PRE_SAVE_REFUSALS = frozenset({
    "ViolateCreditLimitNotAllowToSaveException", "NotExistItemCodeException", "DebtorRecordNotFoundException",
})
CREATE_AMBIGUOUS = "CREATE_AMBIGUOUS"
LOOKUP_WINDOW_SECONDS = 600  # AutoCount stamps with the customer server's clock, which may be minutes off ours
LOOKUP_MAX_DAYS = 7

ReceiptReader = Callable[[str, Doc, Doc], Optional[Decimal]]
Notifier = Callable[[Dict[str, Any]], None]


@dataclass(frozen=True)
class _OpDef:
    """``kind`` = the document the row lives on, ``target`` = what it links to."""

    kind: str
    target: Optional[str]
    mode: str  # link | unlink | relink


OPS: Dict[str, _OpDef] = {
    "link_row": _OpDef("PO", "SO", "link"),
    "unlink_row": _OpDef("PO", None, "unlink"),
    "relink_row": _OpDef("PO", "SO", "relink"),
    "spo_link_row": _OpDef("SPO", "PO", "link"),
    "spo_unlink_row": _OpDef("SPO", None, "unlink"),
    "spo_relink_row": _OpDef("SPO", "PO", "relink"),
    "po_move_row": _OpDef("PO", "SO", "move"),  # PO-LINK-REMARK-SS: the remark-only link, nothing tied to the SO row
}
_PARAM_NAMES = {
    "PO": ("doc_key", "dtl_key", "so_doc_key", "so_dtl_key"),
    "SPO": ("spo_doc_key", "spo_dtl_key", "po_doc_key", "po_dtl_key"),
}
_NO_LINK = {"FromDocType": "", "FromDocNo": "", "FromDocDtlKey": 0}
# The vendor switch an op needs on top of the primitives (plan 61 section 4.5).
_OP_FLAGS = {("PO", "link"): "link_existing_row", ("PO", "relink"): "link_existing_row", ("PO", "unlink"): "unlink"}
_OP_PRIMITIVES = ("delete_line", "add_line", "edit_doc")


def op_capable(defn: "_OpDef") -> bool:
    """A row op = one replace PUT (delete_line + add_line on the edit door) and the
    move edit; a PO op also needs its vendor switch."""
    if not all(capabilities.capable(defn.kind, p) for p in _OP_PRIMITIVES):
        return False
    flag = _OP_FLAGS.get((defn.kind, defn.mode))
    return flag is None or bool(capabilities.VENDOR_CAPABILITIES.get(flag))


def spo_move_capable() -> bool:
    """Plan 71: the SPO move / split is ONE PUT on the SPO edit door; its own switch (``spo_move``), off
    until a db3 probe proves it (F14: no SPO write was ever probed)."""
    return capabilities.capable("SPO", "edit_doc") and bool(capabilities.VENDOR_CAPABILITIES.get("spo_move"))


SPO_MOVE_MODE = "spo_move"  # the snapshot ``mode`` of a plan 71 move


@dataclass
class OperationResult:
    """The answer of ``run`` / ``resume`` / ``get`` (stored verbatim for replays)."""

    operation_id: Optional[str]
    outcome: str
    error_code: Optional[str] = None
    message: str = ""
    warnings: List[str] = field(default_factory=list)
    replaced_lines: List[Tuple[int, int]] = field(default_factory=list)
    document: Optional[Doc] = None
    doc_key: Optional[int] = None
    doc_no: Optional[str] = None
    batch: Optional[Dict[str, Any]] = None  # link_batch only: {"links": [...], "freeLine": {...} | None}
    detail: Optional[Doc] = None  # plan 64: link_row / split_link - the PO row the link landed on
    # plan 69 D5 (ISO-Z): the request reached SS / the first write landed in AutoCount / the answer was settled
    requested_at: Optional[str] = None
    linked_at: Optional[str] = None
    finished_at: Optional[str] = None
    # plan 71: unlink merged back into its source row: {fromDtlKey, toDtlKey, qty, location} (else None)
    returned_to: Optional[Dict[str, Any]] = None
    # SS-WRITE-STUCK-FREE: a busy answer (OPERATION_IN_PROGRESS) says when to ask again (else None)
    retry_after_seconds: Optional[int] = None


@dataclass
class _Spec:
    doc_key: int
    dtl_key: int
    target_doc_key: Optional[int] = None
    target_dtl_key: Optional[int] = None
    doc_date: Optional[date] = None
    expected_last_modified: Optional[str] = None
    target_doc_date: Optional[date] = None  # AC-57-44: soDocDate / poDocDate for an unstaged target


class _Done(Exception):
    """Internal early exit carrying a finished result."""

    def __init__(self, status: str, code: Optional[str] = None, message: str = "",
                 batch: Optional[Dict[str, Any]] = None) -> None:
        self.status, self.code, self.message, self.batch = status, code, message, batch


def primitive_answer(res: PrimitiveResult, doc_key: Optional[int] = None) -> Dict[str, Any]:
    """The gateway answer of a primitive (contract section 4)."""
    return {
        "operationId": None, "actionId": res.action_id, "outcome": res.outcome, "errorCode": res.error_code,
        "message": res.message, "warnings": list(res.warnings), "docKey": res.doc_key or doc_key,
        "docNo": res.doc_no, "replacedLines": [], "document": res.document,
    }


def _as_date(value: Any) -> Optional[date]:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _doc_no(document: Optional[Doc], snapshot: Optional[Doc]) -> Optional[str]:
    number = (document or {}).get("DocNo") or (snapshot or {}).get("docNo")
    return str(number) if number else None


def _pool_of(defn: _OpDef, params: Dict[str, Any]) -> Optional[str]:
    """Plan 66: the pool location an unlinked PO row returns to (the caller's ``pool_location``, an
    exact Location code). Other operations, or none given, keep today's behaviour."""
    if defn.kind != "PO" or defn.mode != "unlink":
        return None
    value = params.get("pool_location")
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _return_of(defn: _OpDef, params: Dict[str, Any]) -> Optional[int]:
    """Plan 71: the PO row an unlink returns its qty to (the caller's ``return_to_dtl_key``, the row the
    qty was linked FROM). Other operations, or none given, keep today's behaviour."""
    if defn.kind != "PO" or defn.mode != "unlink":
        return None
    value = params.get("return_to_dtl_key")
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _requested_locations(op: str, params: Dict[str, Any]) -> List[str]:
    """Plan 70: the locations a request names (trimmed, in order): each batch line's ``location``; the one
    ``location`` of a PO link / relink / split. Every other operation ignores it (an unlink frees nothing
    to a link location; it has ``pool_location``)."""
    if op in (LINK_BATCH, LINK_DOC_BATCH):
        raw = params.get("links") if isinstance(params.get("links"), list) else []
        found = (frame.clean_location(item.get("location")) for item in raw if isinstance(item, dict))
        return [code for code in found if code]
    defn = OPS.get(op)
    if op == SPLIT_LINK or (defn is not None and defn.kind == "PO" and defn.mode in ("link", "relink", "move")):
        code = frame.clean_location(params.get("location"))
        return [code] if code else []
    return []


def _iso_z(value: Optional[datetime]) -> Optional[str]:
    """An aware (or SQLite-naive UTC) datetime as ``YYYY-MM-DDTHH:MM:SS.mmmZ`` (one width, so the strings order like the times)."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _qty_text(value: Any) -> str:
    """A quantity as plain text without trailing zeros (``2.0`` -> ``"2"``, ``1.50`` -> ``"1.5"``)."""
    text = format(_dec(value).normalize(), "f")
    return text if text not in ("", "-0") else "0"


def _landed_at(steps: Any) -> Optional[str]:
    """Plan 69 D5: when the operation's first AutoCount write landed (its first ``done`` write step)."""
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, dict) and step.get("outcome") == OUTCOME_DONE and step.get("at"):
            return str(step["at"])
    return None


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _plain_number(value: Any) -> Any:
    """Plan 71: a qty for the answer: a whole number as int (``1275``), else a float; None stays None."""
    if value is None:
        return None
    d = _dec(value)
    return int(d) if d == d.to_integral_value() else float(d)


def _without_note(row: Optional[Doc]) -> Optional[Doc]:
    """A stored copy of a row without its Further Description (never compared, and it can be about a megabyte)."""
    return None if row is None else {k: v for k, v in row.items() if k != payloads.FURTHER_DESC}


def _row_in(document: Optional[Doc], dtl_key: int) -> Optional[Doc]:
    """Plan 64: row ``dtl_key`` of the read-back ``document`` (the ``detail`` answer)."""
    return next((r for r in (document or {}).get("Details") or [] if r.get("DtlKey") == dtl_key), None)


def received_message(kind: str, row: Doc) -> str:
    """Plan 64: the plain reason for ``ROW_RECEIVED`` (the CRM shows it as is)."""
    where = f" at {row['Location']}" if row.get("Location") else ""
    noun = "shipping purchase order" if kind == "SPO" else "purchase order"
    return (f"Goods have already been received on this {noun} line{where}, so the change was not made. "
            "Handle the received goods in AutoCount, then try again.")


def _link_of(kind: str, row: Doc) -> int:
    """The link key a row reads back with: PO rows carry ``FromSODtlKey``, SPO
    rows ``FromDocDtlKey``."""
    return int((row.get("FromSODtlKey") if kind == "PO" else row.get("FromDocDtlKey")) or 0)


class _Abandoned(Exception):
    """The run's own row left ``in_progress`` before its snapshot was stored (expired past the busy window,
    then settled not-applied): nothing was written, and nothing may be written now."""


class _AmbiguousCreate(Exception):
    """More than one document matches a create that may have landed."""


class _LookupFailed(Exception):
    """The document could not be looked up (no write connection, a failed read)."""


# The till-order layer sets this in the create params it builds (never read from a caller's body).
MATCH_REF = "matchRef"
EARLIER_SEND_OPEN = "earlierSendOpen"  # snapshot_json of a create: ``PrimitiveResult.earlier_send_open``


def create_may_still_land(first_sent: datetime, ended: Optional[str] = None) -> bool:
    """SS-CREATE-WAIT-BEFORE-RESEND: a create of unknown outcome first sent at ``first_sent`` may still be saving
    in AutoCount, so "not there" proves nothing yet (the wait an edit keeps, ``LOOKUP_SETTLE_SECONDS``). A call
    that ran longer than that (it queued, or sent again) keeps the same last margin after it ``ended``."""
    now = datetime.now(timezone.utc)
    if (now - first_sent).total_seconds() < LOOKUP_SETTLE_SECONDS:
        return True
    return bool(ended) and (now - datetime.fromisoformat(str(ended))).total_seconds() < LAND_MARGIN_SECONDS


def _create_info(kind: str, params: Dict[str, Any], started: datetime) -> Dict[str, Any]:
    """What a later lookup needs to find the document this create may have saved."""
    header = params.get("header") if isinstance(params.get("header"), dict) else {}
    number = str(header.get("docNo") or "").strip()
    lines = []
    for line in params.get("lines") if isinstance(params.get("lines"), list) else []:
        if isinstance(line, dict):
            lines.append([line.get("itemCode"), str(line.get("qty")), line.get("uom")])
    info = {
        "kind": kind, "docNo": None if number in ("", "<<New>>") else number,
        "party": header.get("debtorCode") or header.get("creditorCode"), "lines": lines,
        "start": started.isoformat(),
    }
    if params.get(MATCH_REF) is True and str(header.get("ref") or "").strip():
        # SS-AUTOCOUNT-SO-WRITE: a till-order create carries the consumer's order number in ``ref``; a
        # look-up then also requires that exact Ref, so a same-party same-lines order is never adopted
        info["ref"] = str(header["ref"]).strip()
    return info


NOT_APPLIED_MESSAGE = "Nothing was changed in AutoCount. Please try again."
_NOT_APPLIED_STORED = {
    "outcome": RECOVERED, "errorCode": NOT_APPLIED, "message": NOT_APPLIED_MESSAGE, "warnings": [],
    "replacedLines": [], "document": None, "batch": None, "detail": None,
}


def settle_never_applied_ops(db: Session, *, system: bool = False, **scope: Any) -> int:
    """SS-WRITE-STUCK-FREE, the one dead-run rule (``OperationRepository.settle_dead_never_applied``): every
    never-applied row operation that is parked ``pending_verification`` or ``in_progress`` past
    ``DEAD_CLAIM_SECONDS`` ends ``recovered`` / ``OPERATION_NOT_APPLIED``: its document lock and its PO row are
    free, and the same-key look-up gets the key released (``_settle_existing``). ``scope`` narrows it (a claim
    path: ``tenant_id`` + ``company_id`` + ``doc_type`` + ``doc_key``, or ``operation_id``); none = every tenant
    (the beat sweep: only with ``system=True``, never from a request). Idempotent; commits only when it settled
    something; logs the count."""
    if not system and not (scope.get("tenant_id") and (scope.get("operation_id") or scope.get("company_id"))):
        raise ValueError("settle_never_applied_ops: a request path settles inside its tenant + company only")
    ids = OperationRepository(db).settle_dead_never_applied(
        datetime.now(timezone.utc), NOT_APPLIED, dict(_NOT_APPLIED_STORED), **scope)
    if ids:
        db.commit()  # only when it changed something: a caller's pending work is never committed early
        logger.warning("autocount write operations: settled %d never-applied (dead run, nothing written): %s",
                       len(ids), ", ".join(ids[:20]))
    elif not scope:
        logger.info("autocount write operations: settled 0 never-applied")
    return len(ids)


def retry_after_seconds(ops: OperationRepository, row: AcWriteOperation) -> int:
    """SS-WRITE-STUCK-FREE: seconds until the busy holder ``row`` is finished or treated as dead (never-applied:
    ``DEAD_CLAIM_SECONDS``, else the busy window), capped at ``RETRY_AFTER_MAX_SECONDS``, at least 1."""
    limit = DEAD_CLAIM_SECONDS if ops.is_never_applied(row) else BUSY_WINDOW_SECONDS
    moved = row.updated_at or row.created_at
    if moved is None:
        return RETRY_AFTER_MAX_SECONDS
    if moved.tzinfo is None:
        moved = moved.replace(tzinfo=timezone.utc)
    left = limit - (datetime.now(timezone.utc) - moved).total_seconds()
    return int(max(1, min(left, RETRY_AFTER_MAX_SECONDS)))


def sweep_stranded_operations(db: Session) -> int:
    """API-start crash sweep: every ``in_progress`` operation older than the busy window was left by a
    process that died (gunicorn timeout, OOM kill, deploy) -> ``pending_verification`` (its document is free
    again). A never-applied row operation is then settled ``recovered`` by its next resend / resume or by the
    beat sweep ``autocount.settle_never_applied`` within a minute (BL-SS-368, SS-WRITE-STUCK-FREE). Returns how
    many were flipped."""
    window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
    swept = OperationRepository(db).sweep_stale_in_progress(window)
    db.commit()
    return swept


class OperationService:
    def __init__(
        self,
        db: Session,
        *,
        client_factory: Optional[Callable[[str], Any]] = None,
        reader_factory: Optional[Callable[[str], Any]] = None,
        sink_factory: Optional[Callable[..., Any]] = None,
        receipt_reader: Optional[ReceiptReader] = None,
        notifier: Optional[Notifier] = None,
        actor: Optional[str] = None,
        request_id: Optional[str] = None,
    ) -> None:
        self.db = db
        self.prims = PrimitiveService(
            db, client_factory=client_factory, reader_factory=reader_factory, sink_factory=sink_factory,
            actor=actor, request_id=request_id,
        )
        self.ops = OperationRepository(db)
        self._receipt_reader = receipt_reader  # None = the default source order (frame)
        self._notifier = notifier or self._mail
        self._steps: List[Dict[str, Any]] = []
        self._warnings: List[str] = []
        self._mail_allowed = True
        self._base_url = ""
        self._row: Optional[AcWriteOperation] = None
        self._op_deadline = 0.0
        self._pool_location: Optional[str] = None  # plan 66: the unlink's pool location (the caller's)
        self._return_to: Optional[int] = None  # plan 71: the unlink's source row (the caller's)
        # plan 70: the caller's location for a PO link / relink / split (AutoCount's own spelling, checked)
        self._link_location: Optional[str] = None
        self._locations: Dict[str, str] = {}  # plan 70: casefold(code) -> code, every checked code of the run
        # (kind, doc_key) -> (date, document | the read's exception): a side read made beside another
        # GET, consumed by the next ``_read`` of that document (SS-AUTOCOUNT-SPEEDUP).
        self._prefetched: Dict[Tuple[str, int], Tuple[date, Any]] = {}
        # PO-LINK-STUCK-RECONCILE-B s3/s4: the operation being reconciled timed out in AutoCount (VENDOR_TIMEOUT)
        self._timeout_origin = False

    # ── public ───────────────────────────────────────────────────────────────

    def use_trace(
        self, request_id: Optional[str], person: "Tuple[Optional[str], Optional[str]]" = (None, None)
    ) -> None:
        """The caller's request id and acting person for every step (plan 61 section 4.8, plan 63)."""
        self.prims.use_trace(request_id, person)

    def _reader(self, company: AcCompany, base_url: str, kind: str, doc_key: Optional[int], doc_no: Optional[str]) -> Any:
        """A reader whose GETs are logged under this operation (plan 61 section 4.8)."""
        row = self._row
        log = self.prims.new_call_log(
            company, kind=kind, doc_key=doc_key, doc_no=doc_no, key_id=row.key_id if row else None,
            operation_id=row.id if row else None,
        )
        return self.prims._reader_for(base_url, log)

    def get(self, *, tenant_id: str, company_id: str, operation_id: str) -> OperationResult:
        row = self.ops.get(tenant_id, company_id, operation_id)
        if row is None:
            raise LookupError("operation not found")
        return self._from_row(row)

    def run(
        self, *, tenant_id: str, company_id: str, key_id: Optional[str], idempotency_key: str,
        op: str, params: Dict[str, Any],
    ) -> OperationResult:
        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            return OperationResult(None, REFUSED, WRITE_DISABLED)
        if op not in _COMPOSITE_OPS and op not in OPS:
            return OperationResult(None, REFUSED, UNKNOWN_OPERATION)
        request_hash = hashlib.sha256(
            json.dumps({"op": op, "params": params}, sort_keys=True, default=str).encode()
        ).hexdigest()
        existing = self.ops.by_key(tenant_id, company.id, key_id, idempotency_key)
        if (existing is not None and existing.status in (IN_PROGRESS, PENDING) and existing.op == op
                and existing.request_hash == request_hash):
            # SS-WRITE-STUCK-FREE: a dead never-applied run is settled first (its key is then released below);
            # another body on the key stays IDEMPOTENCY_CONFLICT (``_settle_existing``)
            if settle_never_applied_ops(self.db, tenant_id=tenant_id, company_id=company.id, operation_id=existing.id):
                self.db.refresh(existing)
        if existing is not None and existing.status == IN_PROGRESS:
            # a same-key resend of a crashed run (its worker killed before ``_guarded``'s finally): past the busy
            # window it is reconciled like any stale op, then settled below, never OPERATION_IN_PROGRESS for ever
            window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
            if self.ops.expire_stale_operation(tenant_id, company.id, existing.id, window):
                self.db.commit()
                self.db.refresh(existing)
        if existing is not None:
            settled = self._settle_existing(existing, tenant_id, company, op, request_hash)
            if settled is not None:
                return settled
        try:
            spec = self._spec(op, params)
        except (KeyError, TypeError, ValueError):
            return OperationResult(None, REFUSED, INVALID_PARAMS)
        kind = OPS[op].kind if op in OPS else ("SPO" if op == SPO_MOVE else "PO")
        # SS-WRITE-STUCK-FREE: a dead never-applied run on the document holds nothing (DEAD_CLAIM_SECONDS)
        settle_never_applied_ops(self.db, tenant_id=tenant_id, company_id=company.id, doc_type=kind,
                                 doc_key=spec.doc_key)
        window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
        if self.ops.expire_stale_in_progress(tenant_id, company.id, kind, spec.doc_key, window):
            self.db.commit()  # a crashed run no longer holds the document (AC-57-43)
        row = AcWriteOperation(
            tenant_id=tenant_id, company_id=company.id, key_id=key_id, idempotency_key=idempotency_key,
            request_hash=request_hash, op=op, doc_type=kind, doc_key=spec.doc_key, dtl_key=spec.dtl_key,
            status=IN_PROGRESS,
        )
        try:
            self.ops.add(row)
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raced = self.ops.by_key(tenant_id, company.id, key_id, idempotency_key)
            if raced is not None:
                return self._replay(raced, op, request_hash)
            return OperationResult(None, REFUSED, DOC_BUSY)  # not stored: the key stays usable
        self._steps, self._warnings = [], []
        self._mail_allowed = True
        self._timeout_origin = False
        self._pool_location = None  # set per run by ``_execute_unlocked`` (plan 66)
        self._return_to = None  # set per run by ``_execute_unlocked`` (plan 71)
        self._take = None  # set per run by ``_execute_unlocked`` (PO-LINK-REMARK-SS: a po_move_row's quantity)
        self._link_location, self._locations = None, {}  # set per run by ``_check_locations`` (plan 70)
        self._row = row
        self._op_deadline = time.monotonic() + frame.ACTION_DEADLINE_SECONDS
        return self._guarded(row, company, lambda: self._execute(row, company, op, spec, params))

    def resume(self, *, tenant_id: str, company_id: str, operation_id: str) -> OperationResult:
        row = self.ops.get(tenant_id, company_id, operation_id)
        if row is None:
            raise LookupError("operation not found")
        if row.doc_key is not None:
            # SS-WRITE-STUCK-FREE: the dead-run rule first (a never-applied row is then answered as settled)
            if settle_never_applied_ops(self.db, tenant_id=tenant_id, company_id=row.company_id,
                                        doc_type=row.doc_type, doc_key=row.doc_key):
                self.db.refresh(row)
            # plan 65 B2: a request that died mid-way never holds the document (or itself) for ever: the same
            # expiry as ``run`` (AC-57-43), updated_at kept; a young in_progress op is still respected
            window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
            if self.ops.expire_stale_in_progress(tenant_id, row.company_id, row.doc_type, row.doc_key, window):
                self.db.commit()
                self.db.refresh(row)
        if row.status == IN_PROGRESS:
            return self._in_progress(row)
        if row.op not in _COMPOSITE_OPS and row.op not in OPS:
            return OperationResult(row.id, REFUSED, OPERATION_NOT_RESUMABLE)  # a document primitive (create): untouched
        if self._never_applied(row):
            return self._settle_not_applied(row)
        parked = self._parked_statuses(row)
        if row.status not in parked or not row.snapshot_json:
            return self._from_row(row)
        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            return OperationResult(row.id, REFUSED, WRITE_DISABLED)
        was = row.status
        # a resume re-reads and may PUT the PO: it holds the per-PO-document lock from before the claim to the
        # end; not won = DOC_BUSY with the row untouched (still resumable)
        locks = ExitStack()
        try:
            locks.enter_context(link_locks(
                self.db, company.id, po_doc_keys=[row.doc_key] if row.doc_type == "PO" else [],
                spo_doc_keys=[row.doc_key] if row.doc_type == "SPO" else []))
        except SoRowBusy:
            return OperationResult(row.id, REFUSED, DOC_BUSY)
        with locks:
            try:
                claimed = self.ops.claim(tenant_id, company_id, row.id, parked)
                self.db.commit()
            except IntegrityError:  # another operation holds the document
                self.db.rollback()
                return OperationResult(row.id, REFUSED, DOC_BUSY)
            if not claimed:  # a concurrent resume won the conditional update
                return self._in_progress(row)
            self.db.refresh(row)
            self._mail_allowed = was != NEEDS_ATTENTION  # a failed resume never mails again
            self._row = row
            self._op_deadline = time.monotonic() + frame.ACTION_DEADLINE_SECONDS
            self._steps, self._warnings = list(row.steps_json or []), []
            snap = row.snapshot_json if isinstance(row.snapshot_json, dict) else {}
            self._warnings.extend(w for w in snap.get("returnWarnings") or [] if w in RETURN_WARNINGS)  # plan 71
            self._timeout_origin = row.error_code == VENDOR_TIMEOUT
            body = self._resume_split if row.op == SPLIT_LINK else self._resume
            # s2 / s3: a ``refused`` / ``NOT_APPLIED`` answer here (nothing of it in AutoCount) releases the key
            # like every refusal (``_settle_existing``); nothing is re-sent from a Resume
            return self._guarded(row, company, lambda: body(row, company, was), restore=was)

    def close_superseded(self, *, tenant_id: str, company_id: str, operation_id: str) -> OperationResult:
        """PO-LINK-STUCK-RECONCILE-B s2, an operator action: a parked operation (``pending_verification`` /
        ``needs_attention`` / a timed-out ``vendor_error``) ends a final ``refused`` / ``SUPERSEDED``. Nothing is
        sent to AutoCount. The key is NOT released: the CRM's next look-up (same key + body) gets this answer
        back and releases its hold; only a new press (a new key) writes again. A final or running operation is
        answered as it stands, unchanged."""
        row = self.ops.get(tenant_id, company_id, operation_id)
        if row is None:
            raise LookupError("operation not found")
        if row.status == IN_PROGRESS:
            return self._in_progress(row)
        if row.status not in self._parked_statuses(row):
            return self._from_row(row)
        if not self._write_settled(row):
            # its write may still be saving (a late commit after a timeout): closing now could let a new press
            # link it a second time. Answered as it stands until the save had time to finish.
            answer = self._from_row(row)
            answer.message = NOT_YET_CONFIRMED_MESSAGE
            return answer
        now = _iso_z(datetime.now(timezone.utc))
        stored = _json_safe({
            "outcome": REFUSED, "errorCode": SUPERSEDED, "message": SUPERSEDED_MESSAGE, "warnings": [],
            "replacedLines": [], "document": None, "batch": None, "detail": None,
            "requestedAt": _iso_z(row.created_at), "linkedAt": None, "finishedAt": now,
        })
        closed = self.ops.close_parked(tenant_id, company_id, row.id, self._parked_statuses(row), SUPERSEDED, stored)
        self.db.commit()
        self.db.refresh(row)
        if not closed:  # a resume or another close won the conditional update
            return self._from_row(row) if row.status != IN_PROGRESS else self._in_progress(row)
        logger.warning("autocount operation %s closed as superseded by an operator: nothing sent", row.id)
        return self._from_row(row)

    @staticmethod
    def _parked_statuses(row: AcWriteOperation) -> Tuple[str, ...]:
        """The statuses a Resume / a close may take an operation from: unknown or stopped part way. A
        timed-out write (``VENDOR_TIMEOUT``) is unknown whatever its stored outcome."""
        if row.error_code == VENDOR_TIMEOUT:
            return (NEEDS_ATTENTION, PENDING, VENDOR_ERROR)
        return (NEEDS_ATTENTION, PENDING)

    # ── frame ────────────────────────────────────────────────────────────────

    def _guarded(self, row: AcWriteOperation, company: AcCompany, body: Callable[[], OperationResult],
                 restore: Optional[str] = None) -> OperationResult:
        """Run ``body``; whatever happens the operation row leaves ``in_progress``."""
        try:
            return body()
        except _Done as done:
            if done.code == DOC_BUSY and restore is None:  # never stored under the key
                if self.ops.settled_not_applied(row.tenant_id, row.id):  # settled meanwhile: that answer stands
                    self.db.refresh(row)
                    return self._from_row(row)
                self.ops.delete(row)
                self.db.commit()
                return OperationResult(None, REFUSED, DOC_BUSY)
            return self._finish(row, done.status, done.code, message=done.message, batch=done.batch)
        except _Abandoned:  # the row is no longer ours: answer from it as stored, never overwrite it
            self.db.rollback()
            logger.warning("autocount operation %s lost its row before the snapshot: stopped, nothing sent", row.id)
            fresh = self.ops.get(row.tenant_id, row.company_id, row.id)
            return self._from_row(fresh) if fresh is not None else OperationResult(None, REFUSED, NOT_APPLIED)
        except Exception:  # noqa: BLE001 - the in_progress lock must never be stranded
            logger.exception("autocount operation failed (%s)", row.id)
            self.db.rollback()
            return self._finish(row, restore or PENDING, INTERNAL_ERROR)
        finally:
            self._prefetched = {}  # an unused side read never outlives its run
            self.db.rollback()

    @staticmethod
    def _spec(op: str, params: Dict[str, Any]) -> _Spec:
        if op == LINK_DOC_BATCH:  # the row column carries the first PO row (the snapshot lists them all)
            if not isinstance(params["links"], list) or not params["links"]:
                raise TypeError("links")
            return _Spec(
                int(params["doc_key"]), int(params["links"][0]["po_dtl_key"]), None, None,
                params.get("doc_date"), params.get("expected_last_modified"), None,
            )
        if op == LINK_BATCH:
            if not isinstance(params["links"], list):
                raise TypeError("links")
            return _Spec(
                int(params["doc_key"]), int(params["dtl_key"]), None, None,
                params.get("doc_date"), params.get("expected_last_modified"), None,
            )
        if op == SPO_MOVE:
            return _Spec(
                int(params["spo_doc_key"]), int(params["spo_dtl_key"]),
                int(params["po_doc_key"]), int(params["po_dtl_key"]),
                params.get("doc_date"), params.get("expected_last_modified"), params.get("target_doc_date"),
            )
        if op == SPLIT_LINK:
            return _Spec(
                int(params["po_doc_key"]), int(params["po_dtl_key"]),
                int(params["so_doc_key"]), int(params["so_dtl_key"]),
                params.get("doc_date"), params.get("expected_last_modified"), params.get("target_doc_date"),
            )
        names = _PARAM_NAMES[OPS[op].kind]
        target = OPS[op].target
        return _Spec(
            int(params[names[0]]), int(params[names[1]]),
            int(params[names[2]]) if target else None, int(params[names[3]]) if target else None,
            params.get("doc_date"), params.get("expected_last_modified"), params.get("target_doc_date"),
        )

    @staticmethod
    def _nothing_landed(status: Optional[str], code: Optional[str]) -> bool:
        """Plan 62 D6: the stored outcome proves nothing reached AutoCount: a refusal, or AutoCount's
        own business refusal (``VENDOR_REFUSED``). A bare vendor failure (5xx, IIS page) may have landed.
        Plan 65 B3 (owner: only a confirmed success locks): every ``recovered`` answer, whatever its code,
        left the PO as it was; the next press runs fresh (re-read and re-guarded, so it cannot write twice)."""
        return (status == REFUSED or (status == VENDOR_ERROR and code == VENDOR_REFUSED)
                or status == RECOVERED)

    def _release_key(self, row: AcWriteOperation) -> None:
        """Free the idempotency key of a confirmed not-landed operation: the row is kept for history
        under a re-keyed value, so a resend runs fresh (any body)."""
        # \x1f is outside the printable range the Idempotency-Key header accepts, so no client can send this form
        self.ops.rekey(row, f"{row.idempotency_key}\x1freleased\x1f{row.id}")
        self.db.commit()

    def _settle_existing(self, row: AcWriteOperation, tenant_id: str, company: AcCompany, op: str,
                         request_hash: str) -> Optional[OperationResult]:
        """The answer for a key that already has a row, or None when the key was released and the
        operation must run fresh (plan 62 D6)."""
        if row.error_code == SUPERSEDED:  # closed by an operator: final, never run again under this key
            return self._replay(row, op, request_hash)
        if self._nothing_landed(row.status, row.error_code):
            self._release_key(row)
            return None
        if ((row.op == SPLIT_LINK or row.error_code == VENDOR_TIMEOUT) and row.op == op
                and row.request_hash == request_hash and row.snapshot_json
                and row.status in self._parked_statuses(row)):
            # s2 / s3: a parked split, or a write AutoCount timed out on, is re-verified against AutoCount now;
            # the look-up never sends the write again (only a later fresh press, once the read proved it absent)
            return self.resume(tenant_id=tenant_id, company_id=company.id, operation_id=row.id)
        if (row.status == PENDING and row.op == op and row.request_hash == request_hash
                and (row.snapshot_json or self._never_applied(row))):
            res = self.resume(tenant_id=tenant_id, company_id=company.id, operation_id=row.id)
            if res.error_code == NOT_APPLIED and res.outcome in (RECOVERED, REFUSED):
                fresh = self.ops.get(tenant_id, company.id, row.id)
                if fresh is not None:  # reconciled: the first request never changed AutoCount
                    self._release_key(fresh)
                    return None
            return res
        return self._replay(row, op, request_hash)

    def _never_applied(self, row: AcWriteOperation) -> bool:
        """BL-SS-368: a pending row operation that never stored its snapshot never wrote: every row
        operation commits its snapshot BEFORE its first AutoCount write (``_execute_unlocked``,
        ``_batch_locked``, ``_split_link``). Belt and braces: no step and no write action recorded."""
        return (row.status == PENDING and not row.snapshot_json and not row.steps_json
                and (row.op in OPS or row.op in _COMPOSITE_OPS)
                and not self.ops.has_actions(row.tenant_id, row.id))

    def _settle_not_applied(self, row: AcWriteOperation) -> OperationResult:
        """End a never-applied pending operation ``recovered`` / ``OPERATION_NOT_APPLIED`` (conditional, so
        a concurrent settle or resume wins once); the next same-key press then runs fresh."""
        result = OperationResult(row.id, RECOVERED, NOT_APPLIED, NOT_APPLIED_MESSAGE, doc_key=row.doc_key)
        stored = _json_safe(dict(_NOT_APPLIED_STORED))
        settled = self.ops.settle_not_applied(row.tenant_id, row.company_id, row.id, NOT_APPLIED, stored)
        self.db.commit()
        self.db.refresh(row)
        if not settled:
            return self._from_row(row) if row.status != IN_PROGRESS else self._in_progress(row)
        logger.warning("autocount operation %s ended before its snapshot: settled as not applied", row.id)
        return result

    def _replay(self, row: AcWriteOperation, op: str, request_hash: str) -> OperationResult:
        if row.op != op or row.request_hash != request_hash:
            return OperationResult(None, REFUSED, IDEMPOTENCY_CONFLICT)
        if row.status == IN_PROGRESS:
            return self._in_progress(row)
        return self._from_row(row)

    def _in_progress(self, row: AcWriteOperation) -> OperationResult:
        """The busy answer for a running operation, with when to ask again (SS-WRITE-STUCK-FREE)."""
        return OperationResult(row.id, REFUSED, OPERATION_IN_PROGRESS, IN_PROGRESS_MESSAGE,
                               retry_after_seconds=retry_after_seconds(self.ops, row))

    @staticmethod
    def _from_row(row: AcWriteOperation) -> OperationResult:
        stored = row.result_json or {}
        return OperationResult(
            row.id, stored.get("outcome") or row.status, stored.get("errorCode", row.error_code),
            stored.get("message") or "", list(stored.get("warnings") or []),
            [(int(o), int(n)) for o, n in stored.get("replacedLines") or []], stored.get("document"),
            row.doc_key, _doc_no(stored.get("document"), row.snapshot_json), stored.get("batch"),
            stored.get("detail"), stored.get("requestedAt") or _iso_z(row.created_at),
            stored.get("linkedAt") or _landed_at(row.steps_json), stored.get("finishedAt"),
            stored.get("returnedTo"),
        )

    def _finish(self, row: AcWriteOperation, status: str, code: Optional[str] = None, *, message: str = "",
                replaced: Optional[List[Tuple[int, int]]] = None,
                document: Optional[Doc] = None, batch: Optional[Dict[str, Any]] = None,
                detail: Optional[Doc] = None, returned_to: Optional[Dict[str, Any]] = None) -> OperationResult:
        if self.ops.settled_not_applied(row.tenant_id, row.id):
            # SS-WRITE-STUCK-FREE review: the dead-run rule settled this row while the run was still reading (it
            # wrote nothing, or it would hold a snapshot): the settled answer stands, never overwritten
            self.db.refresh(row)
            logger.warning("autocount operation %s was settled as not applied while running: answer kept", row.id)
            return self._from_row(row)
        if self._timeout_origin:
            status, code, message = self._timeout_verdict(row, status, code, message)
        result = OperationResult(
            row.id, status, code, message, list(self._warnings), list(replaced or []), document,
            row.doc_key, _doc_no(document, row.snapshot_json), batch, detail if status == DONE else None,
            _iso_z(row.created_at), _landed_at(self._steps), _iso_z(datetime.now(timezone.utc)),
            returned_to if status == DONE else None,
        )
        row.status, row.error_code = status, code
        row.steps_json = _json_safe(self._steps)
        row.result_json = _json_safe({
            "outcome": status, "errorCode": code, "message": message, "warnings": result.warnings,
            "replacedLines": [list(p) for p in result.replaced_lines], "document": document,
            "batch": batch, "detail": result.detail, "requestedAt": result.requested_at,
            "linkedAt": result.linked_at, "finishedAt": result.finished_at,
            **({"returnedTo": result.returned_to} if result.returned_to else {}),
        })
        self.db.commit()
        return result

    def _timeout_verdict(self, row: AcWriteOperation, status: str, code: Optional[str],
                         message: str) -> Tuple[str, Optional[str], str]:
        """s3/s4: a Resume / look-up of a write AutoCount timed out on. "Nothing landed" is only trusted once the
        save had time to finish (``LOOKUP_SETTLE_SECONDS`` after the last write): before that it stays unknown
        (``vendor_error`` / ``VENDOR_TIMEOUT``, the key kept), after it is a final ``refused`` (released, safe to
        press again). A read that could not be made = a person checks (``needs_attention``)."""
        if code == NOT_APPLIED and status in (RECOVERED, REFUSED):
            if not self._write_settled(row):
                return VENDOR_ERROR, VENDOR_TIMEOUT, NOT_YET_CONFIRMED_MESSAGE
            return REFUSED, NOT_APPLIED, message or NOT_LINKED_MESSAGE
        if status in (VENDOR_ERROR, PENDING) and code != VENDOR_TIMEOUT:
            return NEEDS_ATTENTION, VENDOR_TIMEOUT, VENDOR_TIMEOUT_MESSAGE
        return status, code, message

    def _write_settled(self, row: AcWriteOperation) -> bool:
        """The operation's last write is older than the longest a PUT can still be saving."""
        last = self.prims.actions.newest_of_operation(row.tenant_id, row.company_id, row.id)
        if last is None or last.created_at is None:
            return True
        made = last.created_at if last.created_at.tzinfo else last.created_at.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - made).total_seconds() >= LOOKUP_SETTLE_SECONDS

    def _step(self, name: str, res: PrimitiveResult) -> None:
        if payloads.STORED_FIELDS_CHANGED in (res.warnings or ()) and payloads.STORED_FIELDS_CHANGED not in self._warnings:
            self._warnings.append(payloads.STORED_FIELDS_CHANGED)  # plan 73: the operation says so too
        self._steps.append({"step": name, "outcome": res.outcome, "code": res.error_code,
                            "actionId": res.action_id, "newDtlKey": res.new_dtl_key,
                            "at": _iso_z(datetime.now(timezone.utc))})
        if self._row is not None:  # heartbeat: a live operation never looks stale (AC-57-43)
            self._row.updated_at = datetime.now(timezone.utc)
            self._row.steps_json = _json_safe(self._steps)
            self.db.commit()

    def _store_snapshot(self, row: AcWriteOperation, snapshot: Doc) -> None:
        """A fresh run's first snapshot, the line before its first AutoCount write: stored only while the row is
        still ``in_progress`` (BL-SS-368 settles a pending row with no snapshot as not applied, so a run that lost
        its row in between must stop here, unwritten)."""
        stored = _json_safe(snapshot)
        kept = self.ops.store_snapshot(row.tenant_id, row.company_id, row.id, stored)
        self.db.commit()
        if not kept:
            raise _Abandoned()
        self.db.refresh(row)

    def _check_deadline(self) -> None:
        """No further step past the operation-wide deadline (below the busy window,
        read through ``time`` so a patched clock works): pending_verification, resumable."""
        if time.monotonic() > self._op_deadline:
            raise _Done(PENDING, "DEADLINE_EXCEEDED")

    # ── execute ──────────────────────────────────────────────────────────────

    def _execute(self, row: AcWriteOperation, company: AcCompany, op: str, spec: _Spec,
                 params: Dict[str, Any]) -> OperationResult:
        """Every row operation that writes a PO (the document primitives keep the action / operation indexes)
        runs under the per-PO-document lock, and a link-type operation
        also under its per-SO-row lock (``link_lock``, PO first): the read, the over-link guard and the write
        that follows must not interleave with another caller's on the same PO or the same SO row. A lock not
        won is ``DOC_BUSY`` (never stored under the key)."""
        po_keys = [spec.doc_key] if row.doc_type == "PO" else []
        if row.doc_type == "SPO" and spec.target_doc_key:  # plan 71: the target PO row's room, guard to write
            po_keys = [spec.target_doc_key]  # (every SPO op with a target, so a move and a relink serialise)
        # plan 71 slice 2 (review round 2): the SPO document itself, which a PO batch's follow also writes
        spo_keys = [spec.doc_key] if row.doc_type == "SPO" else []
        so_keys = [spec.target_dtl_key] if op in (SPLIT_LINK, "link_row", "relink_row") and spec.target_dtl_key else []
        try:
            with link_locks(self.db, company.id, po_doc_keys=po_keys, so_dtl_keys=so_keys, spo_doc_keys=spo_keys):
                return self._execute_unlocked(row, company, op, spec, params)
        except SoRowBusy:  # this lock, or a nested one (the batch's SO rows), was not won: nothing sent
            raise _Done(REFUSED, DOC_BUSY) from None

    def _execute_unlocked(self, row: AcWriteOperation, company: AcCompany, op: str, spec: _Spec,
                          params: Dict[str, Any]) -> OperationResult:
        base_url, refusal = self.prims._resolve_write_base_url(company)
        if base_url is None:
            if refusal:
                self.prims._log_refused_connection(company, refusal[0], doc_key=spec.doc_key)
            raise _Done(REFUSED, refusal[0] if refusal else WRITE_DISABLED)
        self._base_url = base_url
        self._prefetched = {}
        self._check_test_company(company)
        self._check_locations(company, op, spec, params)  # plan 70: before any document read or write
        if op == LINK_BATCH:
            return self._batch_link(row, company, spec, params)
        if op == LINK_DOC_BATCH:
            return self._doc_batch_link(row, company, spec, params)
        if op == SPO_MOVE:
            return self._spo_move(row, company, spec, params)
        if op == SPLIT_LINK or (
            op == "link_row" and not params.get("whole_row") and self._is_part_of_row(company, base_url, spec, params)
        ):
            return self._split_link(row, company, spec, params)
        defn = OPS[op]
        if not op_capable(defn):
            raise _Done(REFUSED, VENDOR_UNSUPPORTED)
        self._pool_location = _pool_of(defn, params)
        self._return_to = _return_of(defn, params)
        self._take = self._move_qty(params) if defn.mode == "move" else None
        self._check_not_busy(company, spec.doc_key, defn.kind)
        doc_date, doc = self._read(company, defn.kind, spec.doc_key, spec.doc_date,
                                   beside=self._target_beside(company, defn, spec))
        if spec.expected_last_modified and doc.get("LastModified") != spec.expected_last_modified:
            raise _Done(REFUSED, DOC_STALE)
        if defn.kind == "PO" and defn.mode in ("unlink", "relink"):
            self._check_row_resolved(company, spec, doc)
        if defn.kind == "PO" and defn.mode in ("link", "relink"):
            self._log_remark_overwrite(doc)
        with self.prims.staged_memo():  # C.d: one staged read per document for the row AND every merge candidate
            plan = self._guards(company, defn, spec, doc)
        snapshot = self._snapshot(company, defn, spec, doc, doc_date, plan)
        self._store_snapshot(row, snapshot)
        return self._steps_run(row, company, op, defn, spec, snapshot)

    def _check_locations(self, company: AcCompany, op: str, spec: _Spec, params: Dict[str, Any]) -> None:
        """Plan 70: every location the request names, checked with ONE logged ``GET /location``. A single
        link / relink / split naming an unknown code is refused ``LOCATION_UNKNOWN`` (nothing written, the
        key released); a batch line naming one is skipped with that code (``_line_skip``); a failed read
        refuses the request with the read's code. No location named = no call (today's behaviour)."""
        codes = _requested_locations(op, params)
        if not codes:
            return
        reader = self._reader(company, self._base_url, "PO", spec.doc_key, None)
        self.db.commit()  # no transaction open during the GET
        try:
            self._locations = frame.known_locations(reader, codes)
        except DocReadError as exc:
            raise _Done(REFUSED, exc.code) from None
        if op in (LINK_BATCH, LINK_DOC_BATCH):
            return
        code = codes[0]
        found = self._locations.get(code.casefold())
        if found is None:
            raise _Done(REFUSED, frame.LOCATION_UNKNOWN, frame.unknown_location_message(code))
        self._link_location = found

    def _is_part_of_row(self, company: AcCompany, base_url: str, spec: _Spec, params: Dict[str, Any]) -> bool:
        """A ``link_row`` that names a qty below the FRESH row qty is the split link
        (no delete needed); anything else, or a row that cannot be read, is a whole row."""
        if params.get("qty") is None:
            return False
        found, _code = self.prims.find_date(company, "PO", spec.doc_key, spec.doc_date)
        if found is None:
            return False
        doc_no = self.prims.find_doc_no(company, "PO", spec.doc_key)
        reader = self._reader(company, base_url, "PO", spec.doc_key, doc_no)  # before the commit (row ids)
        self.db.commit()
        try:
            fresh = reader.get_document("PO", spec.doc_key, found, doc_no=doc_no)
        except DocReadError:
            return False
        row = next((r for r in fresh.get("Details") or [] if r.get("DtlKey") == spec.dtl_key), None)
        return row is not None and _dec(row.get("Qty")) != _dec(params["qty"])

    def _check_test_company(self, company: AcCompany, restore: Optional[str] = None) -> None:
        if self.prims.simulating(company):  # SS-AUTOCOUNT-SIMULATE: a simulated book is never a live book
            return
        try:
            guard.assert_test_company(
                self.db, company.tenant_id, company.id, book=self.prims._company_book(company))
        except WriteConnectionError as exc:
            raise _Done(restore or REFUSED, exc.code) from None

    def _check_not_busy(self, company: AcCompany, doc_key: int, kind: str) -> None:
        """Standalone actions, young pending operations and other ``in_progress`` operations hold the
        document; an operation's own actions and its own row do not (the row carries its age, AC-57-43)."""
        window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
        if self.prims.actions.expire_stale_in_flight(company.tenant_id, company.id, doc_key, window):
            self.db.commit()
        if self.prims.actions.has_open(
            company.tenant_id, company.id, doc_key, window, standalone_only=True
        ) or self.ops.has_recent_pending(company.tenant_id, company.id, kind, doc_key, window) or self.ops.has_in_progress(
            company.tenant_id, company.id, kind, doc_key, window, exclude_id=self._row.id if self._row else None,
        ):
            raise _Done(REFUSED, DOC_BUSY)

    def _check_row_resolved(self, company: AcCompany, spec: _Spec, doc: Doc) -> None:
        """Plan 65 D6: an unlink / relink of a PO row an unresolved link operation covers is refused
        ``ROW_NEEDS_ATTENTION`` before anything is sent (Resume is the repair). Same rule as the
        ``delete_line`` primitive (``PrimitiveService.row_needs_attention``); other rows stay writable."""
        row = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == spec.dtl_key), None)
        if row is not None and self.prims.row_needs_attention(
                company, spec.doc_key, row, exclude_id=self._row.id if self._row else None):
            raise _Done(REFUSED, ROW_NEEDS_ATTENTION)

    def _log_remark_overwrite(self, doc: Doc) -> None:
        """Plan 65 D1b (owner ruling 16 Nov: no warning to users): AutoCount writes Remark1 over
        Remark2..4 on every PUT; a link on a PO whose remarks differ leaves one server-side line
        (operation id only, never the text; the old texts stay in the step's stored before-read)."""
        first = doc.get("Remark1")
        if any(not payloads._same(doc.get(k), first) for k in ("Remark2", "Remark3", "Remark4")):
            logger.info("autocount link on a PO whose Remark2..4 differ from Remark1 (operation %s)",
                        self._row.id if self._row else None)

    def _read(self, company: AcCompany, kind: str, doc_key: int,
              doc_date: Optional[date], *, beside: Optional[ContextManager[None]] = None) -> Tuple[date, Doc]:
        """AC-57-20 date, then one fresh GET with no transaction open. ``beside`` runs around the GET
        only (the independent target read, ``_target_beside``); a read it already made is used here."""
        held = self._prefetched.pop((kind, doc_key), None)
        if held is not None:
            found, outcome = held
            if isinstance(outcome, DocReadError):
                raise _Done(REFUSED, outcome.code) from None
            if isinstance(outcome, BaseException):
                raise outcome
            return found, outcome
        found, code = self.prims.find_date(company, kind, doc_key, _as_date(doc_date))
        if found is None:
            raise _Done(REFUSED, code)
        doc_no = self.prims.find_doc_no(company, kind, doc_key)
        reader = self._reader(company, self._base_url, kind, doc_key, doc_no)  # before the commit (row ids)
        self.db.commit()
        with beside or contextlib.nullcontext():
            try:
                return found, reader.get_document(kind, doc_key, found, doc_no=doc_no)
            except DocReadError as exc:
                raise _Done(REFUSED, exc.code) from None

    @contextlib.contextmanager
    def _target_beside(self, company: AcCompany, defn: _OpDef, spec: _Spec) -> Iterator[None]:
        """SS-AUTOCOUNT-SPEEDUP: the target document's first read (SO for a PO link, PO for an SPO
        link) does not depend on the document's own, so it runs on a second thread during it. Nothing
        else moves: the target is still checked in ``_guard_target`` after the document's own guards
        (same refusal order and codes), every call is still logged (``BufferedCallLog``, written here on
        this thread), and the live re-read before the write is untouched. No date for the target = no
        side read (``_guard_target`` refuses it as before)."""
        key = spec.target_doc_key
        if not defn.target or key is None:
            yield
            return
        if self._base_url == simulate.SIM_BASE_URL:
            # SS-FLAKY-AUTOCOUNT-SIM: a simulated book answers from the database (load, answer, save), so its
            # read is not the network-only work this thread is for; the target is read in line as before.
            yield
            return
        found, _code = self.prims.find_date(company, defn.target, key, _as_date(spec.target_doc_date))
        if found is None:
            yield
            return
        doc_no = self.prims.find_doc_no(company, defn.target, key)
        row = self._row
        log = cl.BufferedCallLog(self.prims.new_call_log(
            company, kind=defn.target, doc_key=key, doc_no=doc_no, key_id=row.key_id if row else None,
            operation_id=row.id if row else None,
        ))
        reader = self.prims._reader_for(self._base_url, log)  # type: ignore[arg-type]
        self.db.commit()  # no transaction open during the GETs
        context = contextvars.copy_context()  # request id / logging / tracing context follow the read
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="ac-side-read") as pool:
            future = pool.submit(context.run, reader.get_document, defn.target, key, found, doc_no=doc_no)
            failed = True
            try:
                yield
                failed = False
            finally:
                # Waited for even when the document's own read failed: its calls are then logged
                # here, on this thread, like every other call (the log's session never crosses threads).
                try:
                    outcome: Any = future.result()
                except BaseException as exc:  # noqa: BLE001 - handed to the target's own _read
                    outcome = exc
                log.flush()
                if not failed:  # a refused run never leaves a read behind for a later one
                    self._prefetched[(defn.target, key)] = (found, outcome)

    # ── guards (AC-57-32, 33): every refusal before any write ────────────────

    def _guards(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc) -> Dict[str, Any]:
        try:
            row = payloads.check_row(defn.kind, doc, spec.dtl_key)  # kind, cancelled, row exists
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None
        spo_ref = self._spo_ref(company, spec.dtl_key) if defn.kind == "PO" else None
        if spo_ref:
            raise _Done(REFUSED, "ROW_ON_SPO", payloads.on_spo_message(spo_ref))
        linked = _link_of(defn.kind, row)
        if defn.mode in ("link", "move") and linked:
            raise _Done(REFUSED, "ROW_ALREADY_LINKED")
        if defn.mode == "move":
            return self._move_plan(company, defn, spec, doc, row)
        if defn.mode in ("unlink", "relink") and not linked:
            raise _Done(REFUSED, "ROW_NOT_LINKED")
        if defn.mode == "relink" and linked == spec.target_dtl_key:
            raise _Done(REFUSED, "NO_CHANGE")
        mode, received = self._receipt(company, defn, doc, row)
        qty = _dec(row.get("Qty"))
        link_qty = qty - received if mode == "partial" else qty
        if defn.kind == "PO" and mode == "delete" and payloads.foc_on_row(row, link_qty):
            # plan 65 D2a / AC-65-28 / B1: a link, unlink (merge or replace) or relink that removes a row carrying
            # FOC would lose it (hapi cannot write FOCQty): the batch's skip rule, refused before any PUT
            raise _Done(REFUSED, FOC_ON_ROW)
        target: Optional[Doc] = None
        if defn.target and spec.target_doc_key is not None:
            target = self._guard_target(company, defn, spec, doc, row, link_qty)
        if mode == "partial" and self._return_to is not None:
            # plan 71: the tied row is partly received, so it stays (cut): today's cut + add, plus the warning
            logger.info("unlink return-to %s not used: the tied row is partly received", self._return_to)
            self._warn(RETURN_SOURCE_NOT_OPEN)
        merge = self._merge_target(company, defn, doc, row) if mode == "delete" else None
        merge_qty = None
        if merge is not None:  # the free row's quantity now: a pending merge is judged against it
            merge_qty = str(_dec(next(r for r in doc.get("Details") or [] if r.get("DtlKey") == merge).get("Qty")))
        return {"mode": mode, "received": received, "target": target, "linkQty": link_qty, "merge": merge,
                "mergeQty": merge_qty}

    @staticmethod
    def _move_qty(params: Dict[str, Any]) -> Decimal:
        """PO-LINK-REMARK-SS: the quantity of a ``po_move_row`` under the house quantity rule."""
        try:
            return payloads.validate_qty(Decimal(str(params["qty"])))
        except (KeyError, ArithmeticError, ValueError):
            raise _Done(REFUSED, INVALID_PARAMS, "qty must be a number") from None
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None

    def _move_plan(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc, row: Doc) -> Dict[str, Any]:
        """PO-LINK-REMARK-SS guards of ``po_move_row`` (the row exists, is not on an SPO and is not linked, checked
        by ``_guards``): the row is received (``_receipt``), the quantity is within what is open, a whole row at its
        place is no change, a whole row with FOC cannot move; the SO row is read for the note and its item only."""
        take = self._take
        assert take is not None
        _mode, received = self._receipt(company, defn, doc, row)
        qty = _dec(row.get("Qty"))
        if take > qty - (received or Decimal(0)):
            raise _Done(REFUSED, QTY_ABOVE_OPEN, QTY_ABOVE_OPEN_MESSAGE)
        whole = take == qty
        if whole and payloads.foc_on_row(row, take):
            raise _Done(REFUSED, FOC_ON_ROW)
        if whole and row.get("Location") == self._link_location:
            raise _Done(REFUSED, "NO_CHANGE")
        target = self._guard_target(company, defn, spec, doc, row, take)
        return {"mode": "delete" if whole else "partial", "received": received, "target": target, "linkQty": take,
                "merge": None, "mergeQty": None}

    def _merge_target(self, company: AcCompany, defn: _OpDef, doc: Doc, row: Doc) -> Optional[int]:
        """Plan 62 D7: the DtlKey of the FIRST free row (row order) the unlinked quantity can join:
        same item, unit, location, price and delivery date, not linked, no SPO row pointing at it,
        no known receipt above zero. An UNKNOWN receipt (the vendor hides it) allows the merge, like the
        linked row's own receipt check. None = no merge (today's new free row).

        Plan 66 (owner 17 Nov): with a pool location the free row must sit AT the pool location (exact
        code) and match on item and unit ONLY. Unit price and delivery date are not matched (the date is
        the SO's, meaningless once unlinked; owner: "unit price also can ignore"): the pool row keeps its
        own price and date, only its Qty goes up."""
        if defn.kind != "PO" or defn.mode != "unlink":
            return None
        if self._return_to is not None:
            why = self._return_refusal(company, doc, row, self._return_to)
            if why is None:
                return self._return_to
            logger.info("unlink return-to %s not used: %s", self._return_to, why)
            self._warn(RETURN_SOURCE_NOT_OPEN)  # plan 71: the qty goes the plan 66 / plan 62 way below
        pool = self._pool_location
        same = ("ItemCode", "UOM") if pool else ("ItemCode", "UOM", "Location")
        values: Tuple[str, ...] = () if pool else ("UnitPrice", "DeliveryDate")
        for cand in doc.get("Details") or []:
            if cand.get("DtlKey") == row.get("DtlKey") or _link_of("PO", cand):
                continue
            if cand.get("FromDocType") not in ("", None):
                continue
            if pool and cand.get("Location") != pool:
                continue
            if any(cand.get(k) != row.get(k) for k in same):
                continue
            if not all(payloads.same_row_value(k, row.get(k), cand.get(k)) for k in values):
                continue
            if self._spo_ref(company, int(cand["DtlKey"])):
                continue
            if self.prims.row_needs_attention(company, int(doc.get("DocKey") or 0), cand,
                                              exclude_id=self._row.id if self._row else None):
                continue  # plan 65 R1: growing a row an unresolved link covers breaks its Resume
            if self._receipt_reader is not None:
                received = self._receipt_reader("PO", doc, cand)
            else:
                received = self.prims._row_received(company, "PO", dict(cand, DocKey=doc.get("DocKey")))
            if received is not None and received > 0:  # unknown (the vendor hides it) joins the rule of _receipt
                continue
            return int(cand["DtlKey"])
        return None

    def _warn(self, code: str) -> None:
        if code not in self._warnings:
            self._warnings.append(code)

    def _row_receipt(self, company: AcCompany, doc: Doc, cand: Doc) -> Optional[Decimal]:
        """A PO row's received qty from the run's receipt source (None = unknown)."""
        if self._receipt_reader is not None:
            return self._receipt_reader("PO", doc, cand)
        return self.prims._row_received(company, "PO", dict(cand, DocKey=doc.get("DocKey")))

    def _return_refusal(self, company: AcCompany, doc: Doc, row: Doc, key: int) -> Optional[str]:
        """Plan 71 (owner 20 Nov: "return to whatever line it linked from"): None when the source row can take
        the tied row's qty in ONE merge PUT (plan 62 D7's ``unlink_merge``), else the plain reason (logged; the
        answer carries ``RETURN_SOURCE_NOT_OPEN``).
        The source row is matched on the same PO (it is in ``doc``), item and unit ONLY: it keeps its own
        location, price and date (that is the point: the qty goes back WHERE it came from). Open = not fully
        received; a partly received or unknown receipt still takes the qty (only its Qty goes up)."""
        cand = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == key), None)
        if cand is None:
            return "not on this PO"
        if key == row.get("DtlKey") or _link_of("PO", cand) or cand.get("FromDocType") not in ("", None):
            return "tied to an SO row"
        if any(cand.get(k) != row.get(k) for k in ("ItemCode", "UOM")):
            return "another item or unit"
        if self._spo_ref(company, key):
            return "an SPO row points at it"
        if self.prims.row_needs_attention(company, int(doc.get("DocKey") or 0), cand,
                                          exclude_id=self._row.id if self._row else None):
            return "an unresolved link operation covers it"  # plan 65 R1: growing a row an unresolved link covers breaks its Resume
        received = self._row_receipt(company, doc, cand)
        if received is not None and received >= _dec(cand.get("Qty")):
            return "fully received"
        return None

    def _receipt(self, company: AcCompany, defn: _OpDef, doc: Doc, row: Doc) -> Tuple[str, Optional[Decimal]]:
        """``("delete" | "partial", received)``; an unknown received qty goes the
        delete way with a warning (owner ruling: the refusal comes from AutoCount)."""
        if self._receipt_reader is not None:
            received = self._receipt_reader(defn.kind, doc, row)
        else:
            received = self.prims._row_received(company, defn.kind, dict(row, DocKey=doc.get("DocKey")))
        if received is None:
            self._warnings.append(TRANSFER_STATE_UNKNOWN)
            return "delete", None
        if received <= 0:
            return "delete", received
        if received >= _dec(row.get("Qty")) or not capabilities.PARTIAL_RECEIPT_SPLIT:
            raise _Done(REFUSED, ROW_RECEIVED, received_message(defn.kind, row))
        return "partial", received

    def _guard_target(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc,
                      row: Doc, link_qty: Decimal) -> Doc:
        assert defn.target and spec.target_doc_key is not None
        _date, tdoc = self._read(company, defn.target, spec.target_doc_key, spec.target_doc_date)
        if tdoc.get("Cancelled") == "T":
            raise _Done(REFUSED, "DOC_CANCELLED")
        trow = next((r for r in tdoc.get("Details") or [] if r.get("DtlKey") == spec.target_dtl_key), None)
        if trow is None:
            raise _Done(REFUSED, "ROW_NOT_FOUND")
        if row.get("ItemCode") != trow.get("ItemCode"):
            raise _Done(REFUSED, "ITEM_MISMATCH")
        if defn.mode == "move":  # PO-LINK-REMARK-SS: the SO row only gives the note; nothing is linked to it
            return tdoc
        if row.get("UOM") != trow.get("UOM"):
            raise _Done(REFUSED, "UOM_MISMATCH")
        if defn.target == "SO":
            used = self.prims._so_linked_qty(company, int(spec.target_dtl_key or 0), fresh_po=doc)
        else:
            if self._follow_target(company, int(spec.target_doc_key), trow):  # plan 71: an SPO row still to follow
                raise _Done(REFUSED, ROW_NEEDS_ATTENTION)
            used = self._spo_linked_qty(company, doc, int(spec.target_dtl_key or 0), spec.dtl_key)
        if link_qty > payloads.so_outstanding(trow, used):
            raise _Done(REFUSED, "QTY_ABOVE_OUTSTANDING")
        return tdoc

    def _spo_ref(self, company: AcCompany, po_dtl_key: int) -> Optional[str]:
        """DocNo of a staged, non-cancelled SPO with a row pointing at the PO row."""
        return self.prims._spo_ref(company.tenant_id, company.id, po_dtl_key)

    def _spo_linked_qty(self, company: AcCompany, fresh_spo: Doc, po_dtl_key: int, own_dtl: int) -> Decimal:
        """Qty of one PO row already taken by SPO rows: the fresh SPO (minus the row
        being moved) plus every other staged, non-cancelled SPO."""
        own_ref = f"{company.database_name}:{fresh_spo.get('DocKey')}"
        own = sum(
            (_dec(r.get("Qty")) for r in fresh_spo.get("Details") or []
             if r.get("DtlKey") != own_dtl and r.get("FromDocDtlKey") == po_dtl_key),
            Decimal(0),
        )
        # C.d: every OTHER SPO from the indexed newest copies (one query), never a load of every staged SPO
        return own + SpoPoLinkRepository(self.db).linked_qty(
            company.tenant_id, company.id, po_dtl_key, except_ref=own_ref)

    # ── snapshot ─────────────────────────────────────────────────────────────

    def _snapshot(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc, doc_date: date,
                  plan: Dict[str, Any]) -> Doc:
        row = next(r for r in doc.get("Details") or [] if r.get("DtlKey") == spec.dtl_key)
        target = plan["target"]
        new_link = dict(_NO_LINK)
        if target is not None and defn.mode != "move":
            new_link = {"FromDocType": defn.target, "FromDocNo": target.get("DocNo"),
                        "FromDocDtlKey": spec.target_dtl_key}
        move_to = row.get("Location")  # unlink / SPO: the line stays where it was ...
        if defn.mode == "unlink" and self._pool_location:
            move_to = self._pool_location  # ... plan 66: an unlinked PO row goes back to the pool
        so_link: Optional[Doc] = None
        if target is not None and defn.target == "SO":
            trow = next((r for r in target.get("Details") or [] if r.get("DtlKey") == spec.target_dtl_key), {})
            # owner ruling: a linked PO row sits at its SO row; plan 70 (owner 19 Nov): at the caller's location
            # when the CRM names one (an Order Inquiry row's location, e.g. the donor of an order back)
            move_to = self._link_location or trow.get("Location") or move_to
            so_link = self._so_link_values(target, trow)
        move: Doc = {}
        if defn.mode == "move":  # PO-LINK-REMARK-SS: the copy's quantity and what the cut row keeps
            take = self._take or Decimal(0)
            move = {"moveTake": str(take), "moveCutTo": str(_dec(row.get("Qty")) - take)}
        return _json_safe({
            **move,
            "soLink": so_link,
            "moveTo": move_to, "kind": defn.kind, "mode": plan["mode"], "docKey": spec.doc_key, "docNo": doc.get("DocNo"),
            "docDate": doc_date.isoformat(), "lastModified": doc.get("LastModified"),
            "knownKeys": [r.get("DtlKey") for r in doc.get("Details") or []],
            "row": row, "received": None if plan["received"] is None else str(plan["received"]),
            "newLink": new_link, "oldLink": self._old_link(company, defn, row), "mergeInto": plan.get("merge"), "mergeBeforeQty": plan.get("mergeQty"),
            "location": row.get("Location"), "companyName": company.company_name or company.name,
            # plan 71: why the source row was not used, kept so a Resume answer still says it (review)
            **({"returnWarnings": [w for w in self._warnings if w in RETURN_WARNINGS]} if self._return_to else {}),
            # plan 71: the merge goes back into the source row: its key and before-image (the exact read-back)
            **({"returnTo": plan["merge"], "returnBefore": _without_note(_row_in(doc, plan["merge"]))}
               if self._return_to is not None and plan.get("merge") == self._return_to else {}),
            **self._unlink_note(company, defn, plan, row),
        })

    def _unlink_note(self, company: AcCompany, defn: _OpDef, plan: Dict[str, Any], row: Doc) -> Doc:
        """Lane SS-UNLINK-STRIP-SO-NOTE (owner 26 Nov): a PO unlink that REPLACES the linked row (no merge target, no
        receipt cut) keeps the S/O note text the link wrote, so the new free row is sent without it (and Resume
        needs no second look-up). Empty for every other op / path, and when the note is unknown."""
        if defn.kind != "PO" or defn.mode != "unlink" or plan.get("merge") or plan["mode"] == "partial":
            return {}
        key = _link_of("PO", row)
        note = self.prims._so_link_note(company, int(key)) if key else None
        return {"unlinkNote": note} if note else {}

    @staticmethod
    def _so_link_values(so: Doc, so_row: Doc) -> Doc:
        """Plan 65 D2 / D4: what the restore of a row newly linked to ``so_row`` needs from the SO, kept
        in the snapshot at link time so Resume needs no guess: the SO row's day and the note text."""
        return payloads.so_link_values(so, so_row)

    def _old_link(self, company: AcCompany, defn: _OpDef, row: Doc) -> Doc:
        """The link fields the row has now, to restore it (a PO row linked to an SO
        row may read back without ``FromDocNo``: found on the staged SO)."""
        key = _link_of(defn.kind, row)
        if not key:
            return dict(_NO_LINK)
        if defn.kind == "SPO":
            return {"FromDocType": "PO", "FromDocNo": row.get("FromDocNo") or "", "FromDocDtlKey": key}
        number = row.get("FromDocNo") or ""
        if not number:  # C.d: one indexed query, never a load of every staged SO
            found = self.prims._so_row(company.tenant_id, company.id, key)
            number = found[0] if found else ""
        return {"FromDocType": "SO", "FromDocNo": number, "FromDocDtlKey": key}

    # ── steps (AC-57-30, 31, 33, 34, 35, 39) ─────────────────────────────────

    def _line_of(self, snap: Doc, link: Doc, qty: Optional[Decimal] = None) -> Doc:
        line = {k: v for k, v in snap["row"].items() if k != "DtlKey"}
        line.update(link)
        # plan 66: the note goes on the NEW linked row in the PUT that creates it. ``soLink`` describes the
        # new link only, so the recover row (``oldLink``, e.g. a relink's previous SO row) never takes it.
        note = (snap.get("soLink") or {}).get("note") if link is snap["newLink"] else None
        if note and link.get("FromDocType") == "SO":
            line[payloads.LINK_NOTE_KEY] = note
        so_link = snap.get("soLink") if link is snap["newLink"] else None
        if so_link is not None and link.get("FromDocType") == "SO":
            # PO-LINK-STUCK-RECONCILE-B s11 (owner rule 16 Nov): the new tied row carries the SO line's date
            # (none when the SO line has none), never the PO row's; the same rule as the split and the batches.
            payloads.with_so_delivery_date(line, so_link.get("soDeliveryDate"))
        if snap.get("moveTake") and link is snap["newLink"]:
            self._move_copy(snap, line, qty)
        if qty is not None:
            line["Qty"] = float(qty)
        return line

    @staticmethod
    def _move_copy(snap: Doc, line: Doc, qty: Optional[Decimal]) -> None:
        """PO-LINK-REMARK-SS: the copy a ``po_move_row`` adds: the whole source row (the caller's ``line`` copy of
        it), unlinked, at the requested location, its Further Description the S/O note ALONE, the note the exact link
        writes for the same SO line (PO-LINK-REMARK-FD-NOTE-ONLY, owner 9 Dec): never the source row's FD (often
        pictures), on a part move and a whole-row replace alike; a part move's cut row keeps its own FD; its delivery date the SO line's (none when it has none), like the direct link
        (``with_so_delivery_date``); a discount only when it is a percentage
        and the row is split (the direct link's ``link_discount`` rule)."""
        so_link = snap.get("soLink") or {}
        payloads.with_so_delivery_date(line, so_link.get("soDeliveryDate"))
        note = so_link.get("note")
        if note:
            line[payloads.FURTHER_DESC] = payloads.append_note(None, str(note))
        if snap.get("moveTo"):
            line["Location"] = snap["moveTo"]
        if qty is not None and qty != _dec(snap["row"].get("Qty")) and "Discount" in line:
            line["Discount"] = payloads.link_discount(line.get("Discount"))

    @staticmethod
    def _restore_link(snap: Doc) -> Optional[Doc]:
        """The S/O values a row op's restore takes; a ``po_move_row`` links nothing, so its restore is the plain one
        (the note stays in the snapshot for Resume only)."""
        return None if snap.get("moveTake") else snap.get("soLink")

    def _call(self, row: AcWriteOperation, company: AcCompany, snap: Doc, name: str) -> Dict[str, Any]:
        return dict(
            tenant_id=company.tenant_id, company_id=company.id, kind=snap["kind"], doc_key=snap["docKey"],
            doc_date=date.fromisoformat(snap["docDate"]), key_id=row.key_id, operation_id=row.id,
            step=name, stage=False,
        )

    def _steps_run(self, row: AcWriteOperation, company: AcCompany, op: str, defn: _OpDef, spec: _Spec,
                   snap: Doc) -> OperationResult:
        old_key = int(snap["row"]["DtlKey"])
        qty = _dec(snap["row"].get("Qty"))
        received = None if snap["received"] is None else Decimal(snap["received"])
        # The deadline may stop an operation only HERE, before its first write. After the
        # replace / cut has landed every further step runs (the heartbeat guards the lock).
        self._check_deadline()
        if snap.get("mergeInto"):
            return self._merge_run(row, company, snap, old_key, int(snap["mergeInto"]))
        if not snap["mode"] == "partial":
            return self._replace_run(row, company, snap, old_key)
        if snap.get("moveTake"):  # PO-LINK-REMARK-SS: cut to what stays, add what moves
            cut_to, added = Decimal(snap["moveCutTo"]), Decimal(snap["moveTake"])
        else:
            assert received is not None
            cut_to, added = received, qty - received
        cut = self.prims.edit_doc(
            **self._call(row, company, snap, "cut"), header_changes={},
            line_changes=[{"DtlKey": old_key, "Qty": cut_to}],
        )
        self._step("cut", cut)
        self._abort_unless_done(cut)
        add = self.prims.add_line(
            **self._call(row, company, snap, "add"),
            # a LINK keeps the cut row's Further Description and the new row carries only the S/O note (owner 25 Nov);
            # unlink / relink / SPO ops add the remainder with the original's note as before
            line={k: v for k, v in self._line_of(snap, snap["newLink"], added).items()
                  if not (k == payloads.FURTHER_DESC and self._note_only_op(row))},
        )
        self._step("add", add)
        if add.error_code == VENDOR_TIMEOUT:  # the add may still be saving: unknown, never undone straight away
            if add.outcome == OUTCOME_VENDOR_ERROR:
                raise _Done(VENDOR_ERROR, VENDOR_TIMEOUT, VENDOR_TIMEOUT_MESSAGE)
            raise _Done(NEEDS_ATTENTION, VENDOR_TIMEOUT, VENDOR_TIMEOUT_MESSAGE)
        if add.outcome == OUTCOME_PENDING:
            raise _Done(PENDING, add.error_code)
        if add.outcome != OUTCOME_DONE or add.new_dtl_key is None:
            return self._recover(row, company, snap, add.error_code or INTERNAL_ERROR, True)
        new_key = int(add.new_dtl_key)
        document, landed = self._link_move(row, company, snap, new_key, add.document, self._restore_link(snap))
        self.prims._stage(company, snap["kind"], document, None)
        if not landed:
            return self._needs_attention(row, company, snap, RESTORE_NOT_LANDED, document=document)
        return self._finish(row, DONE, None, replaced=[], document=document, detail=_row_in(document, new_key))

    def _merge_run(self, row: AcWriteOperation, company: AcCompany, snap: Doc, old_key: int,
                   free_key: int) -> OperationResult:
        """Plan 62 D7: ONE PUT [linked row "D", free row raised]. All or nothing: a refusal changed
        nothing; no move step (no new row, so nothing was reset)."""
        res = self.prims.unlink_merge(**self._call(row, company, snap, "merge"), dtl_key=old_key, merge_key=free_key)
        self._step("merge", res)
        if res.outcome == OUTCOME_VENDOR_ERROR:
            self._vendor_stop(res)
        if res.outcome == OUTCOME_MISMATCH:  # the PUT landed but reads back wrong
            raise _Done(NEEDS_ATTENTION, res.error_code or INTERNAL_ERROR, res.message)
        if res.outcome != OUTCOME_DONE or res.document is None:
            self._abort_unless_done(res)
            raise _Done(PENDING, res.error_code or INTERNAL_ERROR)
        self.prims._stage(company, snap["kind"], res.document, None)
        return self._merge_done(row, snap, old_key, free_key, res.document)

    def _merge_done(self, row: AcWriteOperation, snap: Doc, old_key: int, free_key: int,
                    document: Doc) -> OperationResult:
        """A landed merge. Plan 71 (CRM SS contract): back into the source row = ``replacedLines`` [] and
        ``returnedTo``; a pool / same-location merge (plan 62 / 66) answers as before."""
        detail = _row_in(document, free_key)
        if snap.get("returnTo") == free_key:
            returned = {"fromDtlKey": old_key, "toDtlKey": free_key, "qty": _plain_number(snap["row"].get("Qty")),
                        "location": (detail or {}).get("Location")}
            return self._finish(row, DONE, None, replaced=[], document=document, detail=detail,
                                returned_to=returned)
        return self._finish(row, DONE, None, replaced=[(old_key, free_key)], document=document, detail=detail)

    def _replace_run(self, row: AcWriteOperation, company: AcCompany, snap: Doc, old_key: int) -> OperationResult:
        """Plan 61: ONE PUT [row "D", new row with the new link or none], then the move.
        AutoCount applies the PUT all or nothing (F8): a refusal changed nothing."""
        line = self._line_of(snap, snap["newLink"])
        if snap.get("unlinkNote") and payloads.FURTHER_DESC in line:
            # the new free row of an unlink: the linked row's Further Description without the S/O note (owner 26 Nov)
            line[payloads.FURTHER_DESC] = payloads.strip_note(line[payloads.FURTHER_DESC], snap["unlinkNote"])
        res = self.prims.replace_line(
            **self._call(row, company, snap, "replace"), dtl_key=old_key, line=line,
        )
        self._step("replace", res)
        if res.outcome == OUTCOME_VENDOR_ERROR:
            self._vendor_stop(res)  # a timeout or a bare 5xx: the replace may have landed (AC-57-42)
        if res.outcome == OUTCOME_MISMATCH:  # the PUT landed but reads back wrong
            return self._recover(row, company, snap, res.error_code or INTERNAL_ERROR, False)
        if res.outcome != OUTCOME_DONE or res.new_dtl_key is None:
            self._abort_unless_done(res)
            raise _Done(PENDING, res.error_code or INTERNAL_ERROR)
        new_key = int(res.new_dtl_key)
        document, landed = self._link_move(row, company, snap, new_key, res.document, self._restore_link(snap))
        self.prims._stage(company, snap["kind"], document, {new_key: old_key})
        if not landed:
            return self._needs_attention(row, company, snap, RESTORE_NOT_LANDED, replaced=[(old_key, new_key)],
                                         document=document)
        return self._finish(row, DONE, None, replaced=[(old_key, new_key)], document=document,
                            detail=_row_in(document, new_key))

    def _abort_unless_done(self, res: PrimitiveResult) -> None:
        """A first step that did not land cleanly: nothing to recover."""
        if res.outcome == OUTCOME_DONE:
            return
        if res.outcome == OUTCOME_REFUSED:
            raise _Done(REFUSED, res.error_code, res.message)
        if res.outcome == OUTCOME_VENDOR_ERROR:
            self._vendor_stop(res)
        if res.error_code == VENDOR_TIMEOUT:  # timed out and the read failed: a person checks (never refused)
            raise _Done(NEEDS_ATTENTION, VENDOR_TIMEOUT, VENDOR_TIMEOUT_MESSAGE)
        raise _Done(PENDING, res.error_code, res.message)  # mismatch / pending: resume decides

    @staticmethod
    def _vendor_stop(res: PrimitiveResult) -> None:
        """The one mapping of a write AutoCount answered with an error: its own refusal (the read proved nothing
        changed) = ``VENDOR_REFUSED``, released; its SQL timeout with nothing changed YET = ``VENDOR_TIMEOUT``,
        unknown (the key stays, a look-up or Resume reads again); anything else (a bare 5xx) may have landed =
        pending, Resume reads."""
        if res.error_code in (VENDOR_REFUSED, VENDOR_TIMEOUT):
            raise _Done(VENDOR_ERROR, res.error_code, res.message if res.error_code == VENDOR_REFUSED
                        else VENDOR_TIMEOUT_MESSAGE)
        raise _Done(PENDING, res.error_code, res.message)

    def _move(self, row: AcWriteOperation, company: AcCompany, snap: Doc, new_key: int,
              document: Optional[Doc], location: Optional[str], *, deadline: bool = True,
              reuse_read: bool = True) -> Doc:
        """Put the new row back where and as the old row was when the read-back differs:
        ``location`` and the old row's unit price and delivery date (AutoCount resets all
        three on a new SO-linked row, F5; the split link's rule, ``payloads.transfer_restore``).
        A row newly linked to an SO row goes through ``_link_move`` instead (plan 65 D2, R2).
        One edit PUT, never retried; a failed move is a warning, never a failure (the link
        stays): ``LOCATION_NOT_MOVED``, plus ``ROW_VALUES_NOT_KEPT`` when price / date did
        not go back. ``reuse_read`` False: the edit re-reads the document first (plan 71 slice 2: a batch's
        follow writes an SPO the operation does not hold)."""
        return self._move_rows(row, company, snap, [(new_key, location, None)], document, deadline=deadline,
                               reuse_read=reuse_read)

    def _link_move(self, row: AcWriteOperation, company: AcCompany, snap: Doc, new_key: int,
                   document: Optional[Doc], so_link: Optional[Doc], *, deadline: bool = True) -> Tuple[Doc, bool]:
        """The move of a row op's new row, ``(document, landed)``. A row newly linked to an SO row
        (``so_link``) is restored by the batch's rule and a restore that did not land is not landed (plan 65
        R2: the op is resumable, never done with warnings); any other new row keeps ``_move``'s warnings."""
        location = snap.get("moveTo") or snap["location"]
        if so_link is None and snap.get("moveTake"):
            # a po_move_row's COPY goes back with the SO line's delivery date (none when it has none); a recovered
            # or resumed ORIGINAL row (``_move``) keeps its own
            source = {k: v for k, v in snap["row"].items() if k != "DeliveryDate"}
            so_day = (snap.get("soLink") or {}).get("soDeliveryDate")
            if so_day:
                source["DeliveryDate"] = f"{so_day}T00:00:00"
            moved = self._move_rows(row, company, snap, [(new_key, location, None, source)], document,
                                    deadline=deadline)
            return moved, True
        if so_link is None:
            return self._move(row, company, snap, new_key, document, location, deadline=deadline), True
        document, failed = self._restore_rows(row, company, snap, [(new_key, location, so_link)], document,
                                              deadline=deadline)
        return document, not failed

    def _move_rows(self, row: AcWriteOperation, company: AcCompany, snap: Doc,
                   moves: List[Tuple[int, Optional[str], Optional[Doc]]], document: Optional[Doc], *,
                   deadline: bool = True, reuse_read: bool = True) -> Doc:
        """``_move`` for N new rows (plan 62 D4): every row whose read-back drifted goes back in
        ONE edit PUT; a failed PUT is the same warnings, never a failure."""
        document, failed = self._restore_rows(row, company, snap, moves, document, deadline=deadline,
                                              reuse_read=reuse_read)
        if failed:
            self._move_warnings({k: None for k in failed})
        return document

    @staticmethod
    def _note_only_op(row: AcWriteOperation) -> bool:
        """The owner's note-only rule (a split's new line carries only the S/O note) is the PO LINK's alone."""
        return row.op == "link_row"

    @staticmethod
    def _note_source(original: Doc, inherits: bool) -> Doc:
        """The row whose Further Description the restore appends the S/O note to: the original's (``inherits``, the
        note PUT 1 sent) or none (a split's new row carries only the S/O note, owner 25 Nov)."""
        if inherits:
            return original
        return {k: v for k, v in original.items() if k != payloads.FURTHER_DESC}

    def _restore_rows(self, row: AcWriteOperation, company: AcCompany, snap: Doc,
                      moves: List[Tuple[int, Optional[str], Optional[Doc]]], document: Optional[Doc], *,
                      deadline: bool = True, reuse_read: bool = True) -> Tuple[Doc, Optional[set]]:
        """The restore PUT of ``_move_rows``: ``(document, None)`` when it landed (or nothing drifted),
        else ``(the last read, the fields that did not go back)``. Each move is ``(new row, location,
        so_link)``; the values are ``payloads.transfer_restore`` (one rule). ``reuse_read`` False: the edit
        PUT is built on a fresh read, not on ``document`` (which still decides what drifted)."""
        document = document or {}
        changes_by_key: Dict[int, Dict[str, Any]] = {}
        for move in moves:
            new_key, location, so_link = move[0], move[1], move[2]
            source = move[3] if len(move) > 3 else self._note_source(
                snap["row"], not (snap.get("mode") == "partial" and self._note_only_op(row)))
            landed = next((r for r in document.get("Details") or [] if r.get("DtlKey") == new_key), {})
            # AutoCount reads a new SO-linked row back with an EMPTY note (live db3 25 Nov), so the restore value is
            # never built from the read-back: it is the note PUT 1 sent (original + note, or the note alone).
            changes = payloads.transfer_row_drift(payloads.transfer_restore(source, location, so_link), landed)
            if changes:
                changes_by_key[new_key] = changes
        if not changes_by_key:
            return document, None
        fields = {k for changes in changes_by_key.values() for k in changes}
        if deadline and time.monotonic() > self._op_deadline:  # move due, deadline past: skip it
            return document, fields
        # ``document`` is the last read of this document (the step's read-back or resume's read), with
        # no vendor call since: the move is built on it, not on a second identical GET (SS-AUTOCOUNT-SPEEDUP).
        moved = self.prims.edit_doc(
            **self._call(row, company, snap, "move"), header_changes={},
            line_changes=[{"DtlKey": key, **changes} for key, changes in changes_by_key.items()],
            fresh_doc=document if reuse_read else None, restore=True,
        )
        self._step("move", moved)
        if moved.outcome == OUTCOME_DONE and moved.document:
            return moved.document, None
        return document, fields

    def _move_warnings(self, changes: Dict[str, Any]) -> None:
        codes = [LOCATION_NOT_MOVED] + ([ROW_VALUES_NOT_KEPT] if set(changes) - {"Location"} else [])
        self._warnings.extend(c for c in codes if c not in self._warnings)

    def _recover(self, row: AcWriteOperation, company: AcCompany, snap: Doc, failed_code: str,
                 partial: bool) -> OperationResult:
        """The add failed after step 1 landed: put the line back as it was."""
        old_key = int(snap["row"]["DtlKey"])
        if partial:
            remainder = Decimal(snap["moveTake"]) if snap.get("moveTake") else (
                _dec(snap["row"].get("Qty")) - Decimal(snap["received"]))
            if self._remove_strays(row, company, snap, remainder) is None:
                return self._needs_attention(row, company, snap, failed_code)
            back = self.prims.edit_doc(
                **self._call(row, company, snap, "recover"), header_changes={},
                line_changes=[{"DtlKey": old_key, "Qty": _dec(snap["row"].get("Qty"))}],
            )
            self._step("recover", back)
            if back.outcome == OUTCOME_DONE:
                self.prims._stage(company, snap["kind"], back.document or {})
                return self._finish(row, RECOVERED, failed_code, document=back.document)
        else:
            doc = self._remove_strays(row, company, snap)
            if doc is None:
                return self._needs_attention(row, company, snap, failed_code)
            if any(r.get("DtlKey") == old_key for r in doc.get("Details") or []):
                # the "D" never landed: the line is as it was once the strays are gone
                self.prims._stage(company, snap["kind"], doc)
                return self._finish(row, RECOVERED, failed_code, document=doc)
            if payloads.FURTHER_DESC not in snap["row"]:
                # plan 73 F4: a snapshot from before the line notes were kept. The "D" already landed, so refusing
                # would strand a deleted row: the re-add stands, without a Further Description (code only, no content).
                logger.warning("autocount recover re-adds a row without its Further Description (%s), op %s",
                               payloads.AUTOCOUNT_DB_UNREAD, row.id)
            res = self.prims.add_line(
                **self._call(row, company, snap, "recover"), line=self._line_of(snap, snap["oldLink"])
            )
            self._step("recover", res)
            if res.outcome == OUTCOME_PENDING:
                raise _Done(PENDING, res.error_code)
            if res.outcome == OUTCOME_DONE and res.new_dtl_key is not None:
                new_key = int(res.new_dtl_key)
                document = self._move(row, company, snap, new_key, res.document, snap["location"], deadline=False)
                self.prims._stage(company, snap["kind"], document, {new_key: old_key})
                return self._finish(row, RECOVERED, failed_code, replaced=[(old_key, new_key)], document=document)
        return self._needs_attention(row, company, snap, failed_code)

    def _remove_strays(
        self, row: AcWriteOperation, company: AcCompany, snap: Doc, qty: Optional[Decimal] = None
    ) -> Optional[Doc]:
        """AC-57-41: a replace or add that read back wrong may still have left a copy
        (link lost). Delete any new row that looks like the line before the original
        is re-added, so recovery never doubles the quantity. Returns the document as
        read (strays then gone); None when AutoCount cannot be read or a stray cannot be
        removed (needs_attention). A partial operation looks for the remainder (``qty``)."""
        doc = self._read_snapshot_doc(company, snap)
        if doc is None:
            return None
        known, base = set(snap["knownKeys"]), snap["row"]
        strays = [
            r for r in doc.get("Details") or []
            if r.get("DtlKey") not in known and r.get("ItemCode") == base.get("ItemCode")
            and r.get("UOM") == base.get("UOM")
            and _dec(r.get("Qty")) == (qty if qty is not None else _dec(base.get("Qty")))
        ]
        for stray in strays:
            gone = self.prims.delete_line(**self._call(row, company, snap, "unstray"), dtl_key=int(stray["DtlKey"]))
            self._step("unstray", gone)
            if gone.outcome != OUTCOME_DONE:
                return None
            doc = gone.document or doc
        return doc

    def _read_snapshot_doc(self, company: AcCompany, snap: Doc) -> Optional[Doc]:
        """The snapshot's document as AutoCount holds it now (bydocno, day list as the
        fallback), or None when it cannot be read."""
        reader = self._reader(company, self._base_url, snap["kind"], int(snap["docKey"]), snap.get("docNo"))
        self.db.commit()
        try:
            return reader.get_document(snap["kind"], int(snap["docKey"]), date.fromisoformat(snap["docDate"]),
                                       doc_no=snap.get("docNo"))
        except DocReadError:
            return None

    def _needs_attention(self, row: AcWriteOperation, company: AcCompany, snap: Doc, code: str,
                         notify: bool = True, *, batch: Optional[Dict[str, Any]] = None,
                         replaced: Optional[List[Tuple[int, int]]] = None,
                         document: Optional[Doc] = None) -> OperationResult:
        result = self._finish(row, NEEDS_ATTENTION, code, batch=batch, replaced=replaced, document=document)
        if notify and self._mail_allowed:
            self._notify(company, row, snap)
        return result

    # ── resume (AC-57-36) ────────────────────────────────────────────────────

    def _resume(self, row: AcWriteOperation, company: AcCompany, was: str) -> OperationResult:
        snap = row.snapshot_json or {}
        base_url, refusal = self.prims._resolve_write_base_url(company)
        if base_url is None:
            if refusal:
                self.prims._log_refused_connection(company, refusal[0], doc_key=int(snap.get("docKey") or 0) or None)
            raise _Done(was, refusal[0] if refusal else WRITE_DISABLED)
        self._base_url = base_url
        self._check_test_company(company, restore=was)
        kind, doc_date = snap["kind"], date.fromisoformat(snap["docDate"])
        reader = self._reader(company, base_url, kind, int(snap["docKey"]), snap.get("docNo"))
        self.db.commit()
        try:
            doc = reader.get_document(kind, int(snap["docKey"]), doc_date, doc_no=snap.get("docNo"))
        except DocReadError as exc:
            raise _Done(was, exc.code) from None
        if snap.get("mode") == "batch":
            return self._resume_batch(row, company, snap, doc)
        if snap.get("mode") == "doc_batch":
            return self._resume_doc_batch(row, company, snap, doc)
        if snap.get("mode") == SPO_MOVE_MODE:
            return self._resume_spo_move(row, company, snap, doc)
        rows = doc.get("Details") or []
        old_key = int(snap["row"]["DtlKey"])
        original = next((r for r in rows if r.get("DtlKey") == old_key), None)
        if snap.get("mergeInto"):
            return self._resume_merge(row, company, snap, doc, original, old_key)
        partial = snap["mode"] == "partial"
        if original is not None and not partial:
            # the replace never landed: the line is as it was (no write)
            return self._finish(row, RECOVERED, NOT_APPLIED, document=doc)
        known = set(snap["knownKeys"])
        fresh = [r for r in rows if r.get("DtlKey") not in known]
        base = snap["row"]
        qty = _dec(base.get("Qty"))
        if snap.get("moveTake"):  # a move's received may be unknown (None): its added quantity is the take
            want_qty = Decimal(snap["moveTake"])
        else:
            want_qty = qty - Decimal(snap["received"]) if partial else qty

        def matching(link: Doc, wanted: Decimal) -> Optional[Doc]:
            return next((r for r in fresh if r.get("ItemCode") == base.get("ItemCode")
                         and r.get("UOM") == base.get("UOM") and _dec(r.get("Qty")) == wanted
                         and _link_of(kind, r) == int(link.get("FromDocDtlKey") or 0)), None)

        intended = matching(snap["newLink"], want_qty)
        if intended is not None:
            new_key = int(intended["DtlKey"])
            replaced = [] if partial else [(old_key, new_key)]
            so_link = None if snap.get("moveTake") else self._row_so_link(row, company, snap)
            if so_link is False:  # an older snapshot whose SO cannot be read: no PUT
                return self._needs_attention(row, company, snap, RESTORE_NOT_LANDED, replaced=replaced, document=doc)
            document, landed = self._link_move(row, company, snap, new_key, doc, so_link or None, deadline=False)
            self.prims._stage(company, snap["kind"], document, None if partial else {new_key: old_key})
            if not landed:
                return self._needs_attention(row, company, snap, RESTORE_NOT_LANDED, replaced=replaced,
                                             document=document)
            return self._finish(row, DONE, None, replaced=replaced, document=document,
                                detail=_row_in(document, new_key))
        if self._timeout_origin and not self._write_settled(row):
            # s3: the timed-out write may still land; no undo / recovery write before the save had time to finish
            return self._finish(row, VENDOR_ERROR, VENDOR_TIMEOUT, message=NOT_YET_CONFIRMED_MESSAGE, document=doc)
        if partial:
            if _dec(original.get("Qty")) == qty if original else True:
                return self._finish(row, REFUSED, NOT_APPLIED, document=doc)
            return self._recover(row, company, snap, "RESUMED", True)
        old = matching(snap["oldLink"], qty)
        if old is not None:
            document = self._resume_move(row, company, snap, int(old["DtlKey"]), doc, snap["location"])
            self.prims._stage(company, snap["kind"], document, {int(old["DtlKey"]): old_key})
            return self._finish(row, RECOVERED, None, replaced=[(old_key, int(old["DtlKey"]))], document=document)
        res = self._recover(row, company, snap, "RESUMED", False)
        if res.outcome == NEEDS_ATTENTION and was == NEEDS_ATTENTION:
            return res
        return res

    def _resume_merge(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc,
                      original: Optional[Doc], old_key: int) -> OperationResult:
        """A pending merge. The linked row still there: it never landed. Gone and the free row holds
        exactly its quantity before plus the freed quantity: it landed. Anything else (the row deleted by
        hand, the free row changed since) needs a person; no PUT is sent."""
        if original is not None:
            return self._finish(row, RECOVERED, NOT_APPLIED, document=doc)
        free_key = int(snap["mergeInto"])
        free = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == free_key), None)
        before = snap.get("mergeBeforeQty")
        landed = (free is not None and before is not None
                  and _dec(free.get("Qty")) == _dec(before) + _dec(snap["row"].get("Qty")))
        if landed and snap.get("returnTo") == free_key and snap.get("returnBefore"):
            # plan 71: the source row kept its own values (exact read-back, CRM SS contract)
            landed = not payloads.merge_row_drift(snap["kind"], snap["returnBefore"], free)
        if not landed:
            return self._needs_attention(row, company, snap, "RESUMED")
        self.prims._stage(company, snap["kind"], doc, None)
        return self._merge_done(row, snap, old_key, free_key, doc)

    def _resume_move(self, row: AcWriteOperation, company: AcCompany, snap: Doc, key: int, doc: Doc,
                     location: Optional[str]) -> Doc:
        return self._move(row, company, snap, key, doc, location, deadline=False)

    def _row_so_link(self, row: AcWriteOperation, company: AcCompany, snap: Doc) -> "Union[Doc, None, bool]":
        """The SO values a row op's restore needs (plan 65 R3): the snapshot's, or for a snapshot stored
        before plan 65 the SO re-read through the logged reader (``_so_reread``, the batch's helper) and kept
        in the snapshot. None = the new row is not linked to an SO row; False = the SO could not be read."""
        if "soLink" in snap:
            return snap["soLink"]
        link = snap.get("newLink") or {}
        if link.get("FromDocType") != "SO":
            return None
        values = self._so_reread(company, link.get("FromDocNo"), None, int(link.get("FromDocDtlKey") or 0), {})
        if values is None:
            return False
        row.snapshot_json = _json_safe(dict(snap, soLink=values))
        self.db.commit()
        return values

    # ── link batch (plan 62 D1-D5): one PO row to N SO rows in ONE PUT ───────

    def _batch_params(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The batch's links, checked before anything is read: 1..MAX_BATCH_LINKS, no repeated SO row. A quantity that is
        not valid does not refuse the batch: that line is skipped (``QTY_INVALID``)."""
        raw = params["links"]
        if not 1 <= len(raw) <= MAX_BATCH_LINKS:
            raise _Done(REFUSED, INVALID_PARAMS, f"links must hold 1 to {MAX_BATCH_LINKS} entries")
        links: List[Dict[str, Any]] = []
        seen: set = set()
        for item in raw:
            try:
                so_doc, so_dtl = int(item["so_doc_key"]), int(item["so_dtl_key"])
                qty = Decimal(str(item["qty"]))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                raise _Done(REFUSED, INVALID_PARAMS) from None
            if so_dtl in seen:
                raise _Done(REFUSED, INVALID_PARAMS, f"SO row {so_dtl} is listed twice")
            seen.add(so_dtl)
            skip = None
            try:
                qty = payloads.validate_qty(qty)
            except WriteRefusal:
                skip = "QTY_INVALID"
            links.append({"so_doc_key": so_doc, "so_dtl_key": so_dtl, "qty": qty,
                          "so_doc_date": item.get("so_doc_date"), "skip": skip,
                          "to_location": frame.clean_location(item.get("location"))})  # plan 70
        return links

    def _batch_link(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                    params: Dict[str, Any]) -> OperationResult:
        links = self._batch_params(params)
        # The guard and PUT 1 run under a per-SO-row lock (link_lock); the restore PUT runs after it is
        # released. All requested SO rows are locked, in sorted order (no deadlock): which lines are valid is
        # only known after reading, and a lock taken before the reads is the one that covers the guard.
        try:
            with so_row_locks(self.db, company.id, [link["so_dtl_key"] for link in links]):
                outcome = self._batch_locked(row, company, spec, links)
        except SoRowBusy:
            raise _Done(REFUSED, DOC_BUSY) from None
        if isinstance(outcome, OperationResult):
            return outcome
        snapshot, document = outcome
        return self._batch_done(row, company, snapshot, document)

    def _batch_locked(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                      links: List[Dict[str, Any]]) -> "Union[OperationResult, Tuple[Doc, Doc]]":
        defn = OPS["link_row"]  # D9: the batch rides the link switch and the delete / add / edit primitives
        if not op_capable(defn):
            raise _Done(REFUSED, VENDOR_UNSUPPORTED)
        self._check_not_busy(company, spec.doc_key, "PO")
        doc_date, doc = self._read(company, "PO", spec.doc_key, spec.doc_date)
        if spec.expected_last_modified and doc.get("LastModified") != spec.expected_last_modified:
            raise _Done(REFUSED, DOC_STALE)
        follow_on = spo_move_capable()  # read ONCE: the SPO check is this run's ``_spo_follow_plan`` or the old refusal
        old, free = self._link_row_checks(company, defn, spec, doc, spo_follow=follow_on)
        # Owner rule (plan 62, 12 Nov): a bad line never fails the batch. Each line is checked on its own,
        # in request order; a failing line is skipped and named, the rest are linked.
        sources: Dict[int, Doc] = {}
        lines: List[Doc] = []
        applied: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []
        running = Decimal(0)
        standing = payloads.standing_links(doc)  # SS-LINK-TRUST-AC: what AutoCount shows, never SS's history
        for link in links:
            code = link["skip"] or (
                "ROW_ALREADY_LINKED" if payloads.take_standing_link(standing, link["so_dtl_key"], link["qty"])
                else None
            ) or self._line_skip(company, doc, old, link, sources, free, running)
            if code:
                skipped.append({"soDocKey": link["so_doc_key"], "soDtlKey": link["so_dtl_key"], "code": code})
                continue
            running += link["qty"]
            applied.append(link)
            lines.append(payloads.with_so_delivery_date(dict(
                {k: v for k, v in old.items() if k != "DtlKey"},
                FromDocType="SO", FromDocNo=link["so_no"], FromDocDtlKey=link["so_dtl_key"],
                Location=link["location"], Qty=float(link["qty"]), FOCQty=0,
                Discount=payloads.link_discount(old.get("Discount")),  # D2a: an amount stays on the kept row
                **{payloads.LINK_NOTE_KEY: link["so_link"]["note"]},  # plan 66: the note in the link PUT
            ), link["so_link"]["soDeliveryDate"]))
        if not applied:  # nothing to link: refused, nothing sent, the key is released
            return self._finish(row, REFUSED, ALL_LINKS_SKIPPED, message="every link was skipped",
                                batch={"links": [], "skipped": skipped, "freeLine": None})
        follows = self._spo_follow_plan(company, spec, old, applied, running) if follow_on else []
        snapshot = _json_safe({
            "kind": "PO", "mode": "batch", "docKey": spec.doc_key, "docNo": doc.get("DocNo"),
            "docDate": doc_date.isoformat(), "lastModified": doc.get("LastModified"),
            "knownKeys": [r.get("DtlKey") for r in doc.get("Details") or []], "row": old,
            "received": None, "location": old.get("Location"), "companyName": company.company_name or company.name,
            "links": [{"soDocKey": link["so_doc_key"], "soDtlKey": link["so_dtl_key"], "qty": str(link["qty"]),
                       "soNo": link["so_no"], "location": link["location"],
                       "soDeliveryDate": link["so_link"]["soDeliveryDate"], "note": link["so_link"]["note"]}
                      for link in applied],
            "skipped": skipped, "spoFollows": follows,
        })
        self._store_snapshot(row, snapshot)
        self._log_remark_overwrite(doc)
        none_linked = {"links": [], "skipped": skipped, "freeLine": None}
        try:
            self._check_deadline()
            res = self.prims.batch_link(
                **self._call(row, company, snapshot, "link"), dtl_key=spec.dtl_key, lines=lines,
            )
            self._step("link", res)
            if res.outcome == OUTCOME_VENDOR_ERROR:
                self._vendor_stop(res)  # all or nothing: a refusal landed nothing, a timeout is unknown
            if res.outcome == OUTCOME_MISMATCH:  # the PUT landed but reads back wrong
                raise _Done(NEEDS_ATTENTION, res.error_code or INTERNAL_ERROR, res.message)
            if res.outcome != OUTCOME_DONE or res.document is None:
                self._abort_unless_done(res)
                raise _Done(PENDING, res.error_code or INTERNAL_ERROR)
        except _Done as done:
            if done.batch is None:
                done.batch = none_linked  # the skipped lines are part of every answer
            raise
        refresh_po_links_from_doc(self.db, company.tenant_id, company.id,
                                  f"{company.database_name}:{spec.doc_key}", res.document)
        self.db.commit()  # the next guard sees these links before the lock is released
        return snapshot, res.document

    def _link_row_checks(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc, *,
                         spo_follow: bool = False) -> Tuple[Doc, Decimal]:
        """The PO row ``spec.dtl_key`` may be linked: ``(row, free qty)``, else ``_Done(REFUSED, code)``. One
        rule for the one-row batch (plan 62) and every row of a document batch (plan 69). ``spo_follow``
        (plan 71 slice 2, the one-row batch with the SPO move switch on): an SPO row on the PO row is judged
        later by ``_spo_follow_plan`` instead of refused here."""
        try:
            old = payloads.check_row("PO", doc, spec.dtl_key)  # kind, cancelled, row exists
            payloads._refuse_other_transfer(old)
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None
        spo_ref = None if spo_follow else self._spo_ref(company, spec.dtl_key)
        if spo_ref:
            raise _Done(REFUSED, "ROW_ON_SPO", payloads.on_spo_message(spo_ref))
        if _link_of("PO", old):
            raise _Done(REFUSED, "ROW_ALREADY_LINKED")
        mode, _received = self._receipt(company, defn, doc, old)
        if mode == "partial":
            raise _Done(REFUSED, ROW_RECEIVED, received_message("PO", old))
        # the PO row's qty that pending link operations on it may already have taken (outcome unknown) is not free
        return old, _dec(old.get("Qty")) - self._po_row_pending_qty(company, spec, doc)

    def _po_row_pending_qty(self, company: AcCompany, spec: _Spec, doc: Doc) -> Decimal:
        """Qty of the PO row that unresolved link operations on it (``pending_verification`` or
        ``needs_attention``: they may have landed) would cover and that the fresh read does not show yet (a
        landed link is already in the fresh rows: never counted twice, and one fresh row answers for one link
        only). A whole-row link that has not landed covers the whole row (less any received qty)."""
        total = Decimal(0)
        rows = doc.get("Details") or []
        pool = list(rows)
        for op in self.ops.pending_po_row_links(company.tenant_id, company.id, spec.doc_key, spec.dtl_key,
                                                exclude_id=self._row.id if self._row else None):
            whole = op.snapshot_json if isinstance(op.snapshot_json, dict) else {}
            if whole.get("mode") == "doc_batch":  # plan 69: the sent parts on THIS row, each a one-row batch
                parts = [p for p in whole.get("parts") or [] if isinstance(p, dict) and p.get("sent")
                         and int((p.get("row") or {}).get("DtlKey") or 0) == spec.dtl_key]
            elif whole.get("mode") in ("batch", "split"):  # a part-row link_row runs as a split: its snapshot says
                parts = [whole]
            else:
                parts = []
            for snap in parts:
                known = set(snap.get("knownKeys") or [])
                for link in snap.get("links") or []:
                    want, qty = int(link.get("soDtlKey") or 0), _dec(link.get("qty"))
                    match = next((r for r in pool if r.get("DtlKey") not in known and _link_of("PO", r) == want
                                  and _dec(r.get("Qty")) == qty), None)
                    if match is None:
                        total += qty
                    else:
                        pool.remove(match)
            if whole.get("mode") in ("batch", "split", "doc_batch"):
                continue
            snap = whole
            if op.status != PENDING or not any(r.get("DtlKey") == op.dtl_key for r in rows):
                # the row was replaced (the whole-row link landed), or a person is resolving an operation whose
                # row still stands (its replace never landed): nothing of the row is reserved
                continue
            qty = _dec((snap.get("row") or {}).get("Qty"))
            if snap.get("received") is not None:
                qty -= _dec(snap["received"])
            total += qty
        return total

    def _line_skip(self, company: AcCompany, doc: Doc, old: Doc, link: Dict[str, Any], sources: Dict[int, Doc],
                   free: Decimal, running: Decimal, claimed: Decimal = Decimal(0)) -> Optional[str]:
        """The reason one line cannot be linked (None = it can); fills ``so_no`` and ``location``. ``claimed``
        = the SO row's qty earlier lines of the same document batch take (plan 69: not in AutoCount yet).
        Plan 70: a line naming a location lands there (``_check_locations`` checked it; unknown = skipped)."""
        wanted = link.get("to_location")
        to_location = self._locations.get(wanted.casefold()) if wanted else None
        if wanted and to_location is None:
            return frame.LOCATION_UNKNOWN
        so = sources.get(link["so_doc_key"])
        if so is None:
            try:
                _d, so = self._read(company, "SO", link["so_doc_key"], _as_date(link["so_doc_date"]))
            except _Done as done:
                if done.status != REFUSED:
                    raise
                return done.code or "ROW_NOT_FOUND"
            sources[link["so_doc_key"]] = so
        if so.get("Cancelled") == "T":
            return "DOC_CANCELLED"
        so_row = next((r for r in so.get("Details") or [] if r.get("DtlKey") == link["so_dtl_key"]), None)
        if so_row is None:
            return "ROW_NOT_FOUND"
        if old.get("ItemCode") != so_row.get("ItemCode"):
            return "ITEM_MISMATCH"
        if old.get("UOM") != so_row.get("UOM"):
            return "UOM_MISMATCH"
        used = self.prims._so_linked_qty(company, link["so_dtl_key"], fresh_po=doc) + claimed
        if link["qty"] > payloads.so_outstanding(so_row, used):
            return "QTY_ABOVE_OUTSTANDING"
        if running + link["qty"] > free:
            return "QTY_ABOVE_FREE"
        if payloads.foc_on_row(old, running + link["qty"]):
            return FOC_ON_ROW  # the row would go with its FOC, which hapi cannot put on a new row (D2a)
        link["so_no"], link["location"] = so.get("DocNo"), to_location or so_row.get("Location")
        link["so_link"] = self._so_link_values(so, so_row)
        return None

    def _batch_done(self, row: AcWriteOperation, company: AcCompany, snap: Doc, document: Doc,
                    *, deadline: bool = True) -> OperationResult:
        """PUT 1 landed (or was found landed): match each link to its new row, run the ONE restore
        PUT when a read-back drifted, stage, answer with the new DtlKeys (plan 62 D4, D5). A restore
        that did not land (vendor error, read-back mismatch, deadline) leaves the operation
        ``needs_attention`` / ``RESTORE_NOT_LANDED`` with the landed links in its answer; Resume
        re-runs only the restore (plan 65 D3)."""
        known = set(snap["knownKeys"])
        fresh = [r for r in document.get("Details") or [] if r.get("DtlKey") not in known]
        answer: List[Dict[str, Any]] = []
        moves: List[Tuple[int, Optional[str], Optional[Doc], Doc]] = []
        rest = _dec(snap["row"].get("Qty")) - sum((_dec(lk["qty"]) for lk in snap["links"]), Decimal(0))
        for index, link in enumerate(snap["links"]):
            match = next((r for r in fresh if _link_of("PO", r) == int(link["soDtlKey"])
                          and _dec(r.get("Qty")) == _dec(link["qty"])), None)
            if match is None:  # cannot happen after a verified PUT; resume rejects it earlier
                raise _Done(NEEDS_ATTENTION, INTERNAL_ERROR)
            fresh.remove(match)
            answer.append({"soDocKey": link["soDocKey"], "soDtlKey": link["soDtlKey"], "qty": link["qty"],
                           "poDtlKey": int(match["DtlKey"])})
            moves.append((int(match["DtlKey"]), link.get("location"),
                          {"soDeliveryDate": link.get("soDeliveryDate"), "note": link.get("note")},
                          self._note_source(snap["row"], payloads.inherits_original_note(rest, index))))
        document, failed = self._restore_rows(row, company, snap, moves, document, deadline=deadline)
        self.prims._stage(company, snap["kind"], document, None)
        old_key = int(snap["row"]["DtlKey"])
        kept = next((r for r in document.get("Details") or [] if r.get("DtlKey") == old_key), None)
        batch = {"links": answer, "skipped": list(snap.get("skipped") or []),
                 "freeLine": None if kept is None else {"poDtlKey": old_key, "qty": str(_dec(kept.get("Qty")))}}
        if snap.get("spoFollows"):  # plan 71 slice 2: the SPO rows follow their new PO rows (one PUT per SPO row)
            batch["spoLines"], followed = self._spo_follow_run(row, company, snap, answer, document,
                                                                deadline=deadline)
            if not followed:  # the PO link stands; the SPO row still sits on the kept PO row (Resume finishes it)
                return self._needs_attention(row, company, snap, SPO_NOT_FOLLOWED, batch=batch, document=document)
        if failed:
            return self._needs_attention(row, company, snap, RESTORE_NOT_LANDED, batch=batch)
        return self._finish(row, DONE, None, document=document, batch=batch)

    # ── SPO rows follow a PO split (plan 71 slice 2, crew ruling 20 Nov) ──────

    def _spo_follow_plan(self, company: AcCompany, spec: _Spec, old: Doc, applied: List[Dict[str, Any]],
                         taken: Decimal) -> List[Doc]:
        """The SPO rows that follow this batch's new PO rows; ``[]`` when no SPO row sits on the PO row and no
        move onto it is pending. One SPO row follows one link of the SAME quantity (the row ``/spo-links/move``
        put there for it). Still ``ROW_ON_SPO`` (nothing sent, as before): no SPO row matches a link; the batch
        takes the whole PO row (no kept row to hold on to until the follow); the kept row cannot hold the SPO
        rows that stay (pending moves onto it counted, also before the index knows any row there); a follower
        that is not movable as a whole (received, changed since the index). A follower whose SPO is busy is
        ``DOC_BUSY``. An earlier link on this PO row with an SPO row still to follow holds the row:
        ``ROW_NEEDS_ATTENTION``, its Resume comes first, so a second split can never take the SPO row the first
        one planned."""
        if self._unfinished_follows(company, spec.doc_key, spec.dtl_key):
            raise _Done(REFUSED, ROW_NEEDS_ATTENTION)
        index = SpoPoLinkRepository(self.db).rows_on_po_row(
            company.tenant_id, company.id, str(company.database_name), spec.dtl_key)
        pending = self.ops.pending_spo_move_qty(  # moves onto this PO row whose outcome is unknown: not indexed
            company.tenant_id, company.id, spec.dtl_key, exclude_doc_key=None)
        if not index and not pending:
            return []
        refusal = _Done(REFUSED, "ROW_ON_SPO", payloads.on_spo_message(
            str(index[0].spo_doc_no or index[0].spo_source_ref) if index else None))
        pool = list(index)
        picked: List[Tuple[Dict[str, Any], AcSpoPoLink]] = []
        for link in applied:
            match = next((r for r in pool if r.spo_dtl_key and _dec(r.qty) == link["qty"]), None)
            if match is not None:
                pool.remove(match)
                picked.append((link, match))
        rest = _dec(old.get("Qty")) - taken
        staying = sum((_dec(r.qty) for r in pool), Decimal(0)) + pending
        if not picked or rest <= 0 or staying > rest:
            raise refusal
        follows: List[Doc] = []
        docs: Dict[int, Tuple[date, Doc]] = {}
        for link, found in picked:
            try:
                spo_key = int(str(found.spo_source_ref).rsplit(":", 1)[-1])
            except ValueError:
                raise refusal from None
            if spo_key not in docs:
                self._check_not_busy(company, spo_key, "SPO")
                docs[spo_key] = self._read(company, "SPO", spo_key, None)
            spo_date, spo = docs[spo_key]
            line = _row_in(spo, int(found.spo_dtl_key))
            if (spo.get("Cancelled") == "T" or line is None or _link_of("SPO", line) != spec.dtl_key
                    or _dec(line.get("Qty")) != link["qty"] or line.get("ItemCode") != old.get("ItemCode")
                    or line.get("UOM") != old.get("UOM") or self._spo_received(company, "SPO", spo, line) > 0):
                raise refusal
            follows.append({
                "soDtlKey": link["so_dtl_key"], "kind": "SPO", "docKey": spo_key, "docNo": spo.get("DocNo"),
                "docDate": spo_date.isoformat(), "row": line, "take": str(link["qty"]),
                "knownKeys": [r.get("DtlKey") for r in spo.get("Details") or []],
                "location": line.get("Location"), "fromPoDtlKey": spec.dtl_key,
            })
        return follows

    def _spo_follow_run(self, row: AcWriteOperation, company: AcCompany, snap: Doc, answer: List[Dict[str, Any]],
                        po_doc: Doc, *, deadline: bool = True) -> Tuple[List[Doc], bool]:
        """Move each planned SPO row onto ITS link's new PO row: ``(the rows that followed, all followed)``.
        ``po_doc`` is the PO as it reads now (the new rows' room). Each SPO row under its SPO's lock
        (``_follow_one``). A row that did not follow still sits on the kept PO row. Safe to run again (Resume).
        ``deadline``: a first run past the operation's time budget sends nothing more (not followed, Resume
        finishes it), like every other step."""
        moved: List[Doc] = []
        ok = True
        for index, follow in enumerate(snap["spoFollows"]):
            new_po = next((int(a["poDtlKey"]) for a in answer if int(a["soDtlKey"]) == int(follow["soDtlKey"])), None)
            line: Optional[Doc] = None
            if new_po is not None:
                fsnap = dict(follow, newLink={"FromDocType": "PO", "FromDocNo": snap.get("docNo"),
                                              "FromDocDtlKey": new_po})
                try:  # review round 2: the operation holds the PO; the SPO it writes is locked here
                    with link_locks(self.db, company.id, spo_doc_keys=[int(follow["docKey"])]):
                        line = self._follow_one(row, company, fsnap, index, po_doc, deadline=deadline)
                except SoRowBusy:  # another SS write holds this SPO: not now, nothing sent
                    line = None
            if line is None:
                ok = False
                continue
            moved.append(line)
        return moved, ok

    def _follow_one(self, row: AcWriteOperation, company: AcCompany, fsnap: Doc, index: int, po_doc: Doc, *,
                    deadline: bool) -> Optional[Doc]:
        """One planned SPO row onto its new PO row: its ``spoLines`` entry, or None when it did not follow. Read
        the SPO fresh (another SS operation writing it = not now): the new row already there = landed (no PUT);
        the old row as planned and sendable (``_follow_sendable``) = ONE PUT (old row ``"D"``, a new row of the
        same qty tied to the new PO row, the move's own shape); anything else = nothing sent (a person looks).
        The new row's location / price / date go back with an edit built on a FRESH read: the operation never
        held this SPO before its lock."""
        spo_key, old_key = int(fsnap["docKey"]), int(fsnap["row"]["DtlKey"])
        try:
            self._check_not_busy(company, spo_key, "SPO")
            _d, spo = self._read(company, "SPO", spo_key, date.fromisoformat(fsnap["docDate"]))
        except _Done:
            return None
        new, kept = self._spo_move_rows(fsnap, spo)
        if new is None:
            if not self._follow_sendable(company, fsnap, index, spo, kept, po_doc, deadline=deadline):
                return None
            res = self.prims.batch_link(
                **self._call(row, company, fsnap, f"follow_spo{index}"), dtl_key=old_key,
                lines=[self._line_of(fsnap, fsnap["newLink"], Decimal(fsnap["take"]))],
                expected_last_modified=spo.get("LastModified"))
            self._step(f"follow_spo{index}", res)
            if res.outcome != OUTCOME_DONE or res.document is None:
                return None
            spo = res.document
            new, kept = self._spo_move_rows(fsnap, spo)
        if new is None or kept is not None:  # the whole row moves: no old row may stay
            return None
        new_key = int(new["DtlKey"])
        spo = self._move(row, company, fsnap, new_key, spo, fsnap.get("location"), deadline=deadline,
                         reuse_read=False)
        self.prims._stage(company, "SPO", spo, {new_key: old_key})
        return {"spoDocKey": spo_key, "fromSpoDtlKey": old_key, "spoDtlKey": new_key,
                "fromPoDtlKey": int(fsnap["fromPoDtlKey"]), "toPoDtlKey": int(fsnap["newLink"]["FromDocDtlKey"]),
                "qty": _qty_text(fsnap["take"])}

    def _follow_sendable(self, company: AcCompany, fsnap: Doc, index: int, spo: Doc, kept: Optional[Doc],
                         po_doc: Doc, *, deadline: bool) -> bool:
        """The follow PUT may go (review round 2): the SPO row still reads as planned on every field the PUT
        re-sends (a hand edit is never reverted) with nothing received; no earlier PUT of this follow may still
        land (an unknown outcome waits ``LOOKUP_SETTLE_SECONDS``); the new PO row still has room for it (other SPO
        rows and pending moves on it counted); the time budget is not spent."""
        base = fsnap["row"]
        if kept is None or not all(payloads.same_row_value(k, base.get(k), kept.get(k)) for k in FOLLOW_KEPT_FIELDS):
            return False
        if self._spo_received(company, "SPO", spo, kept) > 0 or self._follow_unsettled(index):
            return False
        new_po = int(fsnap["newLink"]["FromDocDtlKey"])
        target = _row_in(po_doc, new_po)
        used = self._spo_linked_qty(company, spo, new_po, int(base["DtlKey"])) + self.ops.pending_spo_move_qty(
            company.tenant_id, company.id, new_po, exclude_doc_key=int(fsnap["docKey"]))
        if target is None or Decimal(fsnap["take"]) > payloads.so_outstanding(target, used):
            return False
        return not (deadline and time.monotonic() > self._op_deadline)

    def _follow_unsettled(self, index: int) -> bool:
        """The last ``follow_spo<index>`` PUT has an unknown outcome (neither done nor refused, AutoCount's own
        refusal included) and is younger than ``LOOKUP_SETTLE_SECONDS``: it may still land, so no second PUT yet
        (the same settle rule as a same-key resend's look-up)."""
        last = next((s for s in reversed(self._steps) if s.get("step") == f"follow_spo{index}"), None)
        if last is None or last.get("outcome") in (OUTCOME_DONE, OUTCOME_REFUSED) or (
                last.get("outcome") == OUTCOME_VENDOR_ERROR and last.get("code") == VENDOR_REFUSED):
            return False
        try:
            at = datetime.fromisoformat(str(last.get("at")).replace("Z", "+00:00"))
        except ValueError:
            return True
        return (datetime.now(timezone.utc) - at).total_seconds() < LOOKUP_SETTLE_SECONDS

    def _unfinished_follows(self, company: AcCompany, po_doc_key: int,
                            po_dtl_key: Optional[int] = None) -> List[Tuple[AcWriteOperation, List[Doc]]]:
        """The unresolved link batches on the PO (``po_dtl_key``: on that row) with SPO rows still to follow,
        each with those rows: planned in the snapshot, not in the stored answer's ``spoLines``. A batch whose SPO
        rows all followed (``RESTORE_NOT_LANDED`` after the follow) holds nothing (review round 2)."""
        found: List[Tuple[AcWriteOperation, List[Doc]]] = []
        for op in self.ops.pending_po_row_links(company.tenant_id, company.id, po_doc_key, po_dtl_key,
                                                exclude_id=self._row.id if self._row else None):
            snap = op.snapshot_json if isinstance(op.snapshot_json, dict) else {}
            batch = (op.result_json or {}).get("batch") if isinstance(op.result_json, dict) else None
            moved = {int(s.get("fromSpoDtlKey") or 0) for s in (batch or {}).get("spoLines") or []}
            waiting = [f for f in snap.get("spoFollows") or []
                       if int((f.get("row") or {}).get("DtlKey") or 0) not in moved]
            if waiting:
                found.append((op, waiting))
        return found

    def _follow_target(self, company: AcCompany, po_doc_key: int, row: Doc) -> bool:
        """``row`` is the new PO row an SPO row still has to follow onto (a row that batch's read did not know,
        linked to the SO row of a link whose SPO row has not followed): that SPO row may still land on it, so no
        other SPO row is linked, moved or relinked there until the batch is resumed (review round 2)."""
        linked = int(row.get("FromSODtlKey") or 0)
        if not linked:
            return False
        for op, waiting in self._unfinished_follows(company, po_doc_key):
            snap = op.snapshot_json if isinstance(op.snapshot_json, dict) else {}
            so_rows = {int(f.get("soDtlKey") or 0) for f in waiting}
            if row.get("DtlKey") not in set(snap.get("knownKeys") or []) and linked in so_rows:
                return True
        return False

    def _resume_batch(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc) -> OperationResult:
        """A pending batch. Everything landed (every expected (FromSODtlKey, qty) new row is on the PO)
        -> repair it (plan 65 D5): re-judge the stored link PUT, check the fresh PO's shape, then the ONE
        restore PUT (never the link PUT again). Nothing landed (no new row carries any batch SO row, and
        the old row reads back at its snapshot quantity) -> ``NOT_APPLIED``, the caller runs it fresh.
        Anything in between needs a person: no PUT is sent."""
        known = set(snap["knownKeys"])
        fresh = [r for r in doc.get("Details") or [] if r.get("DtlKey") not in known]
        batch_keys = {int(link["soDtlKey"]) for link in snap["links"]}
        pool = list(fresh)
        landed = True
        for link in snap["links"]:
            match = next((r for r in pool if _link_of("PO", r) == int(link["soDtlKey"])
                          and _dec(r.get("Qty")) == _dec(link["qty"])), None)
            if match is None:
                landed = False
                break
            pool.remove(match)
        if landed:
            code = self._link_step_verdict(row, company, snap, doc) or self._batch_shape(snap, doc)
            if code:
                return self._needs_attention(row, company, snap, code)
            snap = self._batch_so_values(row, company, snap)
            if snap is None:
                return self._needs_attention(row, company, row.snapshot_json or {}, "RESUMED")
            return self._batch_done(row, company, snap, doc, deadline=False)
        old_key = int(snap["row"]["DtlKey"])
        old = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == old_key), None)
        any_batch_row = any(_link_of("PO", r) in batch_keys for r in fresh)
        if not any_batch_row and old is not None and _dec(old.get("Qty")) == _dec(snap["row"].get("Qty")):
            return self._finish(row, RECOVERED, NOT_APPLIED, document=doc)
        return self._needs_attention(row, company, snap, "RESUMED")

    def _batch_lines(self, snap: Doc) -> List[Doc]:
        """The new rows the link PUT asked for, as ``verify_link_batch`` compares them."""
        base = snap["row"]
        return [{"FromDocDtlKey": int(link["soDtlKey"]), "Qty": link["qty"], "ItemCode": base.get("ItemCode"),
                 "UOM": base.get("UOM")} for link in snap["links"]]

    def _link_step_verdict(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc) -> Optional[str]:
        """Plan 65 D5 (1), pure: the stored link PUT re-judged with today's verify (D1 tolerance): its
        before-read against its read-back, or against the fresh read when it has none (a timeout). None
        = it verifies; else the code (real collateral drift stays with a person)."""
        action = self.prims.actions.operation_step(company.tenant_id, company.id, row.id, "link")
        before = action.before_json if action is not None else None
        if not isinstance(before, dict):
            return "RESUMED"
        stored = action.after_json if isinstance(action.after_json, dict) else None
        verdict = None
        # the stored read-back first; then today's read (a timed-out save read "nothing yet", then landed)
        for after in [a for a in (stored, doc) if a is not None]:
            verdict = payloads.verify_link_batch("PO", before, int(snap["row"]["DtlKey"]), self._batch_lines(snap),
                                                 after)
            if verdict.outcome == payloads.DONE:
                return None
        return (verdict.code if verdict is not None else None) or INTERNAL_ERROR

    @staticmethod
    def _batch_shape(snap: Doc, doc: Doc) -> Optional[str]:
        """Plan 65 D5 (2): the fresh PO as the batch left it: the kept row at its snapshot qty less the
        linked qty (or gone when all was taken), exactly one new row per link (FromSODtlKey + qty), and
        no other new row linked to a batch SO row. None = it is; else the code."""
        old_key = int(snap["row"]["DtlKey"])
        rest = _dec(snap["row"].get("Qty")) - sum((_dec(link["qty"]) for link in snap["links"]), Decimal(0))
        kept = next((r for r in doc.get("Details") or [] if r.get("DtlKey") == old_key), None)
        if rest == 0 and kept is not None:
            return "LINE_NOT_DELETED"
        if rest != 0 and (kept is None or _dec(kept.get("Qty")) != rest):
            return "ROW_MISMATCH"
        known = set(snap["knownKeys"])
        batch_keys = {int(link["soDtlKey"]) for link in snap["links"]}
        pool = [r for r in doc.get("Details") or [] if r.get("DtlKey") not in known and _link_of("PO", r) in batch_keys]
        for link in snap["links"]:
            match = next((r for r in pool if _link_of("PO", r) == int(link["soDtlKey"])
                          and _dec(r.get("Qty")) == _dec(link["qty"])), None)
            if match is None:
                return "LINK_MISMATCH"
            pool.remove(match)
        return "ROWS_UNEXPECTED" if pool else None

    def _so_reread(self, company: AcCompany, so_no: Optional[str], so_doc_key: Optional[int], so_dtl_key: int,
                   sources: Dict[Any, Doc]) -> Optional[Doc]:
        """Plan 65 D5 / R3: the SO values of one SO row for a snapshot stored without them, from a fresh read
        through the logged reader (bydocno by its number, else by its key and staged date; ``sources`` caches
        one read per SO). None = it cannot be read or the row is gone."""
        cache_key = so_no or so_doc_key
        so = sources.get(cache_key)
        if so is None:
            if so_no:
                reader = self._reader(company, self._base_url, "SO", so_doc_key, so_no)
                self.db.commit()
                try:
                    so = reader.get_by_doc_no("SO", str(so_no))
                except DocReadError:
                    return None
            elif so_doc_key is not None:
                try:
                    _d, so = self._read(company, "SO", so_doc_key, None)
                except _Done:
                    return None
            else:
                return None
            sources[cache_key] = so
        so_row = next((r for r in so.get("Details") or [] if r.get("DtlKey") == so_dtl_key), None)
        return None if so_row is None else self._so_link_values(so, so_row)

    def _batch_so_values(self, row: AcWriteOperation, company: AcCompany, snap: Doc) -> Optional[Doc]:
        """Plan 65 D5 (3): the snapshot with every link's SO row date and note. An older snapshot that has
        none re-reads its SO (the logged reader, once per SO) and keeps the values; None = an SO could
        not be read (no PUT)."""
        if all("note" in link for link in snap["links"]):
            return snap
        sources: Dict[Any, Doc] = {}
        links: List[Doc] = []
        for link in snap["links"]:
            link = dict(link)
            if "note" not in link:
                values = self._so_reread(company, link.get("soNo"), int(link["soDocKey"]), int(link["soDtlKey"]),
                                         sources)
                if values is None:
                    return None
                link.update(values)
            links.append(link)
        fresh = _json_safe(dict(snap, links=links))
        row.snapshot_json = fresh
        self.db.commit()
        return fresh

    # ── document batch (plan 69): every linked row of ONE PO document, one link PUT per chunk ──────

    def _doc_batch_params(self, params: Dict[str, Any]) -> List[Dict[str, Any]]:
        """The document batch's links, checked before anything is read: 1..MAX_BATCH_LINKS (a body guard,
        never a press), no PO row listing the same SO row twice. A bad quantity skips its line only."""
        raw = params["links"]
        if not 1 <= len(raw) <= MAX_BATCH_LINKS:
            raise _Done(REFUSED, INVALID_PARAMS, f"links must hold 1 to {MAX_BATCH_LINKS} entries")
        links: List[Dict[str, Any]] = []
        seen: set = set()
        for index, item in enumerate(raw):
            try:
                po_dtl, so_doc, so_dtl = int(item["po_dtl_key"]), int(item["so_doc_key"]), int(item["so_dtl_key"])
                qty = Decimal(str(item["qty"]))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                raise _Done(REFUSED, INVALID_PARAMS) from None
            if (po_dtl, so_dtl) in seen:
                raise _Done(REFUSED, INVALID_PARAMS, f"PO row {po_dtl} lists SO row {so_dtl} twice")
            seen.add((po_dtl, so_dtl))
            skip = None
            try:
                qty = payloads.validate_qty(qty)
            except WriteRefusal:
                skip = "QTY_INVALID"
            links.append({"index": index, "po_dtl_key": po_dtl, "so_doc_key": so_doc, "so_dtl_key": so_dtl,
                          "qty": qty, "so_doc_date": item.get("so_doc_date"), "skip": skip,
                          "to_location": frame.clean_location(item.get("location"))})  # plan 70
        return links

    @staticmethod
    def _doc_line(link: Doc, result: str, code: Optional[str] = None, message: str = "",
                  new_key: Optional[int] = None) -> Doc:
        """One line of a document batch answer (``link`` = a request link, snake or snapshot camel)."""
        return {"index": int(link["index"]), "poDtlKey": int(link.get("poDtlKey", link.get("po_dtl_key")) or 0),
                "soDocKey": int(link.get("soDocKey", link.get("so_doc_key")) or 0),
                "soDtlKey": int(link.get("soDtlKey", link.get("so_dtl_key")) or 0),
                "qty": _qty_text(link.get("qty")), "result": result, "code": code, "message": message or "",
                "newPoDtlKey": new_key}

    def _doc_batch_link(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                        params: Dict[str, Any]) -> OperationResult:
        links = self._doc_batch_params(params)
        limit = max(1, int(params.get("max_lines_per_put") or MAX_LINES_PER_PUT))
        try:  # every SO row of the request, sorted (no deadlock), for the whole run: each chunk's guard needs it
            with so_row_locks(self.db, company.id, [link["so_dtl_key"] for link in links]):
                return self._doc_batch_locked(row, company, spec, links, limit)
        except SoRowBusy:
            raise _Done(REFUSED, DOC_BUSY) from None

    def _doc_batch_locked(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                          links: List[Dict[str, Any]], limit: int) -> OperationResult:
        defn = OPS["link_row"]  # the document batch rides the link switch, like the one-row batch (plan 62 D9)
        if not op_capable(defn):
            raise _Done(REFUSED, VENDOR_UNSUPPORTED)
        self._check_not_busy(company, spec.doc_key, "PO")
        doc_date, doc = self._read(company, "PO", spec.doc_key, spec.doc_date)
        if spec.expected_last_modified and doc.get("LastModified") != spec.expected_last_modified:
            raise _Done(REFUSED, DOC_STALE)
        if doc.get("Cancelled") == "T":
            raise _Done(REFUSED, "DOC_CANCELLED")
        answers: Dict[int, Doc] = {}
        by_row: Dict[int, List[Dict[str, Any]]] = {}
        for link in links:
            by_row.setdefault(link["po_dtl_key"], []).append(link)
        sources: Dict[int, Doc] = {}
        claimed: Dict[int, Decimal] = {}  # SO row -> qty earlier lines of THIS batch take (not in AutoCount yet)
        planned: List[Tuple[Doc, List[Doc]]] = []
        standing = payloads.standing_links(doc)  # SS-LINK-TRUST-AC: what AutoCount shows, never SS's history
        for po_dtl, row_links in by_row.items():
            self._check_deadline()  # the guard reads (SO docs, receipts) are bounded like the writes
            try:  # owner rule: a row that cannot be linked skips its own lines, never the batch
                old, free = self._link_row_checks(company, defn, replace(spec, dtl_key=po_dtl), doc)
            except _Done as done:
                if done.status != REFUSED:
                    raise
                for link in row_links:
                    answers[link["index"]] = self._doc_line(link, "skipped", done.code, done.message)
                continue
            running = Decimal(0)
            applied: List[Doc] = []
            for link in row_links:
                self._check_deadline()
                code = link["skip"] or (  # one standing PO row answers for one asked line only
                    "ALREADY_LINKED" if payloads.take_standing_link(standing, link["so_dtl_key"], link["qty"])
                    else None) or self._line_skip(
                    company, doc, old, link, sources, free, running, claimed.get(link["so_dtl_key"], Decimal(0)))
                if code:
                    answers[link["index"]] = self._doc_line(link, "skipped", code)
                    continue
                running += link["qty"]
                claimed[link["so_dtl_key"]] = claimed.get(link["so_dtl_key"], Decimal(0)) + link["qty"]
                applied.append({"index": link["index"], "poDtlKey": po_dtl, "soDocKey": link["so_doc_key"],
                                "soDtlKey": link["so_dtl_key"], "qty": str(link["qty"]), "soNo": link["so_no"],
                                "location": link["location"], "soDeliveryDate": link["so_link"]["soDeliveryDate"],
                                "note": link["so_link"]["note"]})
            rest_total = _dec(old.get("Qty")) - sum((_dec(a["qty"]) for a in applied), Decimal(0))
            for position, a in enumerate(applied):  # the first new line OVERALL of a fully taken row inherits its note
                a["inheritNote"] = payloads.inherits_original_note(rest_total, position)
            if applied:
                planned.append((old, applied))
        requested = [{"index": link["index"], "poDtlKey": link["po_dtl_key"], "soDocKey": link["so_doc_key"],
                      "soDtlKey": link["so_dtl_key"], "qty": str(link["qty"])} for link in links]
        if not planned:  # nothing to link: refused, nothing sent, the key is released
            return self._finish(row, REFUSED, ALL_LINKS_SKIPPED, message="every link was skipped",
                                batch=self._doc_answer({"requested": requested}, answers, None))
        chunks: List[List[Doc]] = []
        current: List[Doc] = []
        count = 0
        # Whole rows where they fit; a row longer than a chunk spans chunks. Two links whose new rows would read
        # back alike (same SO row, item, unit and qty, from different PO rows) never share a chunk: each new row
        # must be told apart from the read-back so it gets ITS source row's restore values (code review).
        signs: set = set()
        for old, applied in planned:
            entry: Optional[Doc] = None
            for link in applied:
                sign = (int(link["soDtlKey"]), old.get("ItemCode"), old.get("UOM"), _dec(link["qty"]))
                if count == limit or sign in signs:
                    chunks.append(current)
                    current, count, signs, entry = [], 0, set(), None
                if entry is None:
                    entry = {"rowKey": int(old["DtlKey"]), "links": []}
                    current.append(entry)
                entry["links"].append(link)
                signs.add(sign)
                count += 1
        if current:
            chunks.append(current)
        snapshot = _json_safe({
            "kind": "PO", "mode": "doc_batch", "docKey": spec.doc_key, "docNo": doc.get("DocNo"),
            "docDate": doc_date.isoformat(), "lastModified": doc.get("LastModified"),
            "companyName": company.company_name or company.name, "row": planned[0][0],
            "location": planned[0][0].get("Location"), "requested": requested, "chunks": chunks, "parts": [],
            "lineResults": {str(k): v for k, v in answers.items()}, "rowKeys": [int(o["DtlKey"]) for o, _ in planned],
        })
        self._store_snapshot(row, snapshot)
        self._log_remark_overwrite(doc)
        return self._doc_batch_chunks(row, company, snapshot, doc, 0)

    def _doc_batch_chunks(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc,
                          start: int) -> OperationResult:
        """Send chunks ``start..``: per chunk ONE link PUT (the primitive re-reads the PO first) and ONE
        restore PUT. A chunk AutoCount refused (the read proved nothing landed) fails its own lines and
        stops the later ones (``NOT_SENT``, retryable); an unknown or wrong result stops for Resume."""
        results: Dict[str, Doc] = dict(snap.get("lineResults") or {})
        landed_any = any(v.get("result") == "linked" for v in results.values())
        last = doc
        for ci in range(start, len(snap["chunks"])):
            chunk = snap["chunks"][ci]
            if ci > start and time.monotonic() > self._op_deadline:
                break  # past the deadline between chunks: the rest stays unsent (NOT_SENT), never half-sent
            groups: List[Tuple[int, List[Doc]]] = []
            parts: List[Doc] = []
            for entry in chunk:
                old = _row_in(last, int(entry["rowKey"]))
                if old is None:  # an earlier chunk took the row: cannot happen (the split keeps a rest)
                    return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION, "ROW_MISMATCH", last)
                groups.append((int(entry["rowKey"]), [self._doc_new_row(old, link) for link in entry["links"]]))
                parts.append({"mode": "batch", "sent": True, "chunk": ci, "row": old, "links": entry["links"],
                              "knownKeys": [r.get("DtlKey") for r in last.get("Details") or []]})
            self._check_deadline()
            snap = _json_safe(dict(snap, parts=list(snap.get("parts") or []) + parts, lineResults=results))
            self._store_snapshot(row, snap)  # the parts are on the row before their PUT (pending guards read them)
            res = self.prims.batch_link(**self._call(row, company, snap, f"link{ci}"), dtl_key=groups[0][0],
                                        lines=groups[0][1], groups=groups)
            self._step(f"link{ci}", res)
            if res.outcome == OUTCOME_REFUSED or (res.outcome == OUTCOME_VENDOR_ERROR and res.error_code == VENDOR_REFUSED):
                for entry in chunk:  # plan 69 D3: the read proved nothing of this chunk landed
                    for link in entry["links"]:
                        results[str(link["index"])] = self._doc_line(link, "failed", res.error_code, res.message)
                snap = dict(snap, parts=[p for p in snap["parts"] if p.get("chunk") != ci])
                if not landed_any:
                    status = REFUSED if res.outcome == OUTCOME_REFUSED else VENDOR_ERROR
                    return self._doc_stop(row, company, snap, results, status, res.error_code, last,
                                          message=res.message)
                break
            if res.error_code == VENDOR_TIMEOUT:  # s3/s4: unknown, never refused; read failed too = a person checks
                status = VENDOR_ERROR if res.outcome == OUTCOME_VENDOR_ERROR else NEEDS_ATTENTION
                return self._doc_stop(row, company, snap, results, status, VENDOR_TIMEOUT, last, checking=ci,
                                      message=VENDOR_TIMEOUT_MESSAGE)
            if res.outcome == OUTCOME_MISMATCH:
                return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION,
                                      res.error_code or INTERNAL_ERROR, last, checking=ci, message=res.message)
            if res.outcome != OUTCOME_DONE or res.document is None:
                return self._doc_stop(row, company, snap, results, PENDING, res.error_code or INTERNAL_ERROR,
                                      last, checking=ci, message=res.message)
            refresh_po_links_from_doc(self.db, company.tenant_id, company.id,
                                      f"{company.database_name}:{snap['docKey']}", res.document)
            self.db.commit()
            outcome = self._doc_chunk_landed(row, company, snap, ci, res.document, results, deadline=True)
            if isinstance(outcome, OperationResult):
                return outcome
            snap, last = outcome
            landed_any = True
        return self._doc_stop(row, company, snap, results, DONE, None, last)

    @staticmethod
    def _doc_new_row(old: Doc, link: Doc) -> Doc:
        """One new linked row of a document batch PUT (the one-row batch's shape, ``_batch_locked``)."""
        return payloads.with_so_delivery_date(dict(
            {k: v for k, v in old.items() if k != "DtlKey"},
            FromDocType="SO", FromDocNo=link["soNo"], FromDocDtlKey=int(link["soDtlKey"]),
            Location=link["location"], Qty=float(_dec(link["qty"])), FOCQty=0,
            Discount=payloads.link_discount(old.get("Discount")),
            **{payloads.LINK_NOTE_KEY: link.get("note")},
            **({payloads.INHERIT_NOTE_KEY: bool(link["inheritNote"])} if "inheritNote" in link else {}),
        ), link.get("soDeliveryDate"))

    def _doc_chunk_landed(self, row: AcWriteOperation, company: AcCompany, snap: Doc, ci: int, document: Doc,
                          results: Dict[str, Doc], *, deadline: bool) -> "Union[OperationResult, Tuple[Doc, Doc]]":
        """Chunk ``ci``'s link PUT landed: match every link to its new row, run the ONE restore PUT of the
        chunk, record the lines. A restore that did not land is ``needs_attention`` (Resume re-runs it)."""
        moves: List[Tuple[int, Optional[str], Optional[Doc], Doc]] = []
        found: List[Tuple[Doc, int]] = []
        matched = self._chunk_matches([p for p in snap["parts"] if p.get("chunk") == ci], document)
        if matched is None:  # cannot happen after a verified PUT
            return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION, INTERNAL_ERROR, document,
                                  checking=ci)
        for part, link, new_row in matched:
            found.append((link, int(new_row["DtlKey"])))
            links = list(part.get("links") or [])
            rest = _dec(part["row"].get("Qty")) - sum((_dec(lk.get("qty")) for lk in links), Decimal(0))
            index = next((i for i, lk in enumerate(links) if lk.get("index") == link.get("index")), 0)
            inherit = bool(link["inheritNote"]) if "inheritNote" in link else payloads.inherits_original_note(rest, index)
            moves.append((int(new_row["DtlKey"]), link.get("location"),
                          {"soDeliveryDate": link.get("soDeliveryDate"), "note": link.get("note")},
                          self._note_source(part["row"], inherit)))
        document, failed = self._restore_rows(row, company, snap, moves, document, deadline=deadline)
        for link, new_key in found:
            results[str(link["index"])] = self._doc_line(link, "linked", new_key=new_key)
        if failed:
            return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION, RESTORE_NOT_LANDED, document,
                                  restore_of=ci)
        parts = [dict(p, settled=True) if p.get("chunk") == ci else p for p in snap["parts"]]
        snap = _json_safe(dict(snap, parts=parts, lineResults=results))
        row.snapshot_json = snap
        self.db.commit()
        return snap, document

    def _doc_answer(self, snap: Doc, results: Dict[Any, Doc], document: Optional[Doc]) -> Doc:
        """The answer's ``lines`` (one per requested link, request order) and ``freeLines``. A line with no
        recorded result was never sent: ``failed`` / ``NOT_SENT`` (retryable)."""
        by_index = {int(k): v for k, v in results.items()}
        lines = [by_index.get(int(link["index"])) or self._doc_line(link, "failed", NOT_SENT)
                 for link in snap.get("requested") or []]
        free: List[Doc] = []
        if document is not None:
            for key in snap.get("rowKeys") or []:
                kept = _row_in(document, int(key))
                if kept is not None:
                    free.append({"poDtlKey": int(key), "qty": _qty_text(kept.get("Qty"))})
        return {"lines": lines, "freeLines": free}

    def _doc_stop(self, row: AcWriteOperation, company: AcCompany, snap: Doc, results: Dict[str, Doc],
                  status: str, code: Optional[str], document: Optional[Doc], *, checking: Optional[int] = None,
                  restore_of: Optional[int] = None, message: str = "") -> OperationResult:
        """Finish the document batch. ``checking`` = the chunk whose outcome is not known yet (its lines read
        ``checking``); ``restore_of`` = the landed chunk whose restore Resume re-runs."""
        results = dict(results)
        if checking is not None:
            for entry in snap["chunks"][checking]:
                for link in entry["links"]:
                    results[str(link["index"])] = self._doc_line(link, "checking", code)
        snap = _json_safe(dict(snap, lineResults=results, restoreOf=restore_of))
        row.snapshot_json = snap
        if status == DONE and SOME_LINES_NOT_LINKED not in self._warnings and any(
                v.get("result") != "linked" for v in self._doc_answer(snap, results, None)["lines"]):
            self._warnings.append(SOME_LINES_NOT_LINKED)  # code review: never a bare "done" over failed lines
        landed = any(v.get("result") == "linked" for v in results.values())
        if landed and document is not None:
            self.prims._stage(company, "PO", document, None)
        batch = self._doc_answer(snap, results, document if landed else None)
        if status == NEEDS_ATTENTION:
            return self._needs_attention(row, company, snap, code or INTERNAL_ERROR, batch=batch,
                                         document=document if landed else None)
        return self._finish(row, status, code, message=message if status != DONE else "", batch=batch,
                            document=document if landed else None)

    def _resume_doc_batch(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc) -> OperationResult:
        """A pending / needs_attention document batch: only the chunk in doubt is repaired, never re-sent.
        Its link PUT landed in full (every link has its new row, each row as the chunk left it) -> the ONE
        restore PUT; nothing of it landed (no new row on its SO rows, every row at
        its snapshot quantity) -> its lines fail ``NOT_APPLIED`` (retryable); anything in between needs a
        person (no PUT). Later chunks stay ``NOT_SENT`` (a new press re-guards them)."""
        results: Dict[str, Doc] = dict(snap.get("lineResults") or {})
        open_parts = [p for p in snap.get("parts") or [] if p.get("sent") and not p.get("settled")]
        if not open_parts:
            if not any(v.get("result") == "linked" for v in results.values()):
                return self._finish(row, RECOVERED, NOT_APPLIED, document=doc)
            return self._doc_stop(row, company, snap, results, DONE, None, doc)
        ci = int(open_parts[0]["chunk"])
        landed = self._chunk_matches(open_parts, doc) is not None
        if landed:
            code = next((c for c in (self._batch_shape(part, doc) for part in open_parts) if c), None)
            if code:
                return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION, code, doc)
            outcome = self._doc_chunk_landed(row, company, snap, ci, doc, results, deadline=False)
            if isinstance(outcome, OperationResult):
                return outcome
            snap, last = outcome
            # later chunks are never sent by a Resume: their guards were judged at the first run, so they stay
            # NOT_SENT and a new press (re-read, re-guarded) links them
            return self._doc_stop(row, company, snap, results, DONE, None, last)
        untouched = all(self._part_untouched(part, doc) for part in open_parts)
        if not untouched:
            return self._doc_stop(row, company, snap, results, NEEDS_ATTENTION, "RESUMED", doc)
        if self._timeout_origin and not self._write_settled(row):  # s3: AutoCount may still be saving the chunk
            return self._doc_stop(row, company, snap, results, VENDOR_ERROR, VENDOR_TIMEOUT, doc, checking=ci,
                                  message=NOT_YET_CONFIRMED_MESSAGE)
        for part in open_parts:
            for link in part["links"]:
                results[str(link["index"])] = self._doc_line(link, "failed", NOT_APPLIED)
        snap = dict(snap, parts=[p for p in snap["parts"] if p.get("chunk") != ci])
        if not any(v.get("result") == "linked" for v in results.values()):
            row.snapshot_json = _json_safe(dict(snap, lineResults=results))
            return self._finish(row, RECOVERED, NOT_APPLIED, document=doc,
                                batch=self._doc_answer(snap, results, None))
        return self._doc_stop(row, company, snap, results, DONE, None, doc)

    @staticmethod
    def _chunk_matches(parts: List[Doc], doc: Doc) -> Optional[List[Tuple[Doc, Doc, Doc]]]:
        """Every link of one chunk matched to its own new row, ``[(part, link, new row)]``, from ONE pool of the
        chunk's new rows (a row taken is never matched twice); None when a link has no new row. The planner keeps
        alike links in different chunks, so a match by SO row, item, unit and qty is the link's own row."""
        if not parts:
            return []
        known = set(parts[0]["knownKeys"])
        pool = [r for r in doc.get("Details") or [] if r.get("DtlKey") not in known]
        out: List[Tuple[Doc, Doc, Doc]] = []
        for part in parts:
            source = part.get("row") or {}
            for link in part["links"]:
                match = next((r for r in pool if _link_of("PO", r) == int(link["soDtlKey"])
                              and _dec(r.get("Qty")) == _dec(link["qty"])
                              and r.get("ItemCode") == source.get("ItemCode") and r.get("UOM") == source.get("UOM")),
                             None)
                if match is None:
                    return None
                pool.remove(match)
                out.append((part, link, match))
        return out

    @staticmethod
    def _part_untouched(part: Doc, doc: Doc) -> bool:
        known = set(part["knownKeys"])
        keys = {int(link["soDtlKey"]) for link in part["links"]}
        if any(_link_of("PO", r) in keys for r in doc.get("Details") or [] if r.get("DtlKey") not in known):
            return False
        old = _row_in(doc, int(part["row"]["DtlKey"]))
        return old is not None and _dec(old.get("Qty")) == _dec(part["row"].get("Qty"))

    # ── split link (plan 55 wrapped, AC-57-40) ───────────────────────────────

    def _split_link(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                    params: Dict[str, Any]) -> OperationResult:
        legacy = WriteBackService(
            self.db, client_factory=self.prims._client_factory, reader_factory=self.prims._reader_factory,
            sink_factory=self.prims._sink_factory, actor=self.prims._actor, request_id=self.prims.request_id,
            operation_id=row.id,
        )
        legacy.use_trace(self.prims.request_id, (self.prims.acting_user_id, self.prims.acting_user_name))
        legacy._sim_pins.update(self.prims._sim_pins)  # SS-AUTOCOUNT-SIMULATE: same mode as this request, never re-read
        legacy.so_lock_held = True  # _execute holds the SO row lock around this call
        legacy.location_checked = True  # plan 70: ``_check_locations`` already checked it (one GET)
        qty = Decimal(str(params["qty"]))
        found, missing = self.prims.find_date(company, "PO", spec.doc_key, _as_date(spec.doc_date))
        if found is None and missing == frame.DOC_KIND_MISMATCH or found is None and missing:
            raise _Done(REFUSED, missing)
        # SS-LINK-TRUST-AC: "already linked" is judged on the link's own fresh PO read (``refuse_standing_link``:
        # a PO row linked to this SO line for this qty, whoever made it), never on SS's past results; no extra GET
        legacy.refuse_standing_link = True
        # the over-link guard of other callers counts this link while its outcome is unknown (pending_link_qty);
        # its write action carries the operation from its first commit (``OWNED_ACTIONS``: none = never sent)
        self._store_snapshot(row, {"mode": "split", "links": [{"soDtlKey": spec.target_dtl_key, "qty": str(qty)}],
                                   OWNED_ACTIONS: True})
        result: WriteActionResult = legacy.link(
            tenant_id=company.tenant_id, company_id=company.id, key_id=row.key_id,
            po_doc_key=spec.doc_key, po_dtl_key=spec.dtl_key, so_doc_key=int(spec.target_doc_key or 0),
            so_dtl_key=int(spec.target_dtl_key or 0), qty=qty,
            expected_last_modified=spec.expected_last_modified, so_doc_date=_as_date(spec.target_doc_date), doc_date=found,
            location=self._link_location,
        )
        if result.action_id and self.prims.actions.attach_to_operation(
            company.tenant_id, result.action_id, row.id, SPLIT_LINK, "PUT", EDIT_PO_PATH
        ):
            self.db.commit()
        self._steps.append({"step": SPLIT_LINK, "outcome": result.outcome, "code": result.error_code,
                            "actionId": result.action_id})
        if result.error_code == VENDOR_TIMEOUT:
            # s3/s4: AutoCount timed out; the save may land later. ONE read decides now (never a second PUT):
            # landed = done, nothing yet = unknown (the key stays), unreadable = a person checks
            self.db.commit()
            self._timeout_origin = True
            return self._resume_split(row, company, VENDOR_ERROR)
        status = result.outcome if result.outcome in (DONE, REFUSED, PENDING) else (
            # a mismatch or a bare vendor failure may have landed: parked, Resume re-verifies (never re-sent)
            PENDING if result.outcome in (OUTCOME_MISMATCH, VENDOR_ERROR) else result.outcome)
        return self._finish(row, status, result.error_code, message=result.message, document=result.document,
                            detail=result.detail)

    # ── SPO move / split (plan 71): ONE PUT on the SPO ───────────────────────

    def _spo_move(self, row: AcWriteOperation, company: AcCompany, spec: _Spec,
                  params: Dict[str, Any]) -> OperationResult:
        """Move ``take`` = min(qty, open qty) of one SPO row onto another PO row. ONE PUT on the SPO edit
        door (``batch_link``): the row ``"D"`` when all of it moves, else kept with its rest on its own PO
        row, plus one new row tied to the target PO row. AutoCount applies a PUT all or nothing (plan 61
        F8), so no outcome leaves an SPO row without a PO row. No PO document is written."""
        if not spo_move_capable():
            raise _Done(REFUSED, VENDOR_UNSUPPORTED)
        try:  # the house quantity rule (above 0, at most 1e9, at most 8 places), as every sibling
            wanted = payloads.validate_qty(Decimal(str(params["qty"])))
        except (KeyError, ArithmeticError, ValueError):
            raise _Done(REFUSED, INVALID_PARAMS, "qty must be a number") from None
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None
        defn = _OpDef("SPO", "PO", "relink")
        self._check_not_busy(company, spec.doc_key, "SPO")
        doc_date, doc = self._read(company, "SPO", spec.doc_key, spec.doc_date,
                                   beside=self._target_beside(company, defn, spec))
        if spec.expected_last_modified and doc.get("LastModified") != spec.expected_last_modified:
            raise _Done(REFUSED, DOC_STALE)
        with self.prims.staged_memo():
            snapshot = self._spo_move_plan(company, defn, spec, doc, doc_date, wanted)
        self._store_snapshot(row, snapshot)
        self._check_deadline()  # the only stop point: before the one write
        old_key = int(snapshot["row"]["DtlKey"])
        line = self._line_of(snapshot, snapshot["newLink"], Decimal(snapshot["take"]))
        res = self.prims.batch_link(  # the snapshot's LastModified: an SPO changed since is DOC_STALE, never sent
            **self._call(row, company, snapshot, "move_spo"), dtl_key=old_key, lines=[line],
            expected_last_modified=snapshot.get("lastModified"))
        self._step("move_spo", res)
        if res.outcome == OUTCOME_VENDOR_ERROR:
            if res.error_code == VENDOR_REFUSED:  # AutoCount said no: nothing landed
                raise _Done(VENDOR_ERROR, res.error_code, res.message)
            raise _Done(PENDING, res.error_code, res.message)  # may have landed: resume reads AutoCount
        if res.outcome == OUTCOME_MISMATCH:  # landed but reads back wrong: a person checks, never a guess
            return self._needs_attention(row, company, snapshot, res.error_code or INTERNAL_ERROR,
                                         document=res.document)
        if res.outcome != OUTCOME_DONE or res.document is None:
            self._abort_unless_done(res)
            raise _Done(PENDING, res.error_code or INTERNAL_ERROR)
        return self._spo_move_landed(row, company, snapshot, res.document, deadline=True)

    def _spo_move_plan(self, company: AcCompany, defn: _OpDef, spec: _Spec, doc: Doc, doc_date: date,
                       wanted: Decimal) -> Doc:
        """Every refusal before any write (AC-71-04), then the snapshot the PUT and its Resume use."""
        try:
            line = payloads.check_row("SPO", doc, spec.dtl_key)  # kind, cancelled, row exists
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None
        linked = _link_of("SPO", line)
        if not linked:
            raise _Done(REFUSED, "ROW_NOT_LINKED")
        if linked == spec.target_dtl_key:
            raise _Done(REFUSED, "NO_CHANGE")
        received = self._spo_received(company, "SPO", doc, line)
        qty = _dec(line.get("Qty"))
        if received >= qty:
            raise _Done(REFUSED, ROW_RECEIVED, received_message("SPO", line))
        take = min(wanted, qty - received)
        assert spec.target_doc_key is not None
        _tdate, tdoc = self._read(company, "PO", spec.target_doc_key, spec.target_doc_date)
        try:
            payloads._check_doc(tdoc, False)  # a PO, not cancelled
        except WriteRefusal as exc:
            raise _Done(REFUSED, exc.code, str(exc)) from None
        trow = next((r for r in tdoc.get("Details") or [] if r.get("DtlKey") == spec.target_dtl_key), None)
        if trow is None:
            raise _Done(REFUSED, "ROW_NOT_FOUND")
        if line.get("ItemCode") != trow.get("ItemCode"):
            raise _Done(REFUSED, "ITEM_MISMATCH")
        if line.get("UOM") != trow.get("UOM"):
            raise _Done(REFUSED, "UOM_MISMATCH")
        if self._spo_received(company, "PO", tdoc, trow) >= _dec(trow.get("Qty")):
            raise _Done(REFUSED, TARGET_RECEIVED, received_message("PO", trow))
        if self._follow_target(company, int(spec.target_doc_key), trow):  # slice 2: an SPO row still to follow
            raise _Done(REFUSED, ROW_NEEDS_ATTENTION)
        used = self._spo_linked_qty(company, doc, int(spec.target_dtl_key or 0), spec.dtl_key)
        used += self.ops.pending_spo_move_qty(  # moves on other SPOs whose outcome is still unknown
            company.tenant_id, company.id, int(spec.target_dtl_key or 0), exclude_doc_key=spec.doc_key)
        if take > payloads.so_outstanding(trow, used):
            raise _Done(REFUSED, "QTY_ABOVE_OUTSTANDING")
        return _json_safe({
            "mode": SPO_MOVE_MODE, "kind": "SPO", "docKey": spec.doc_key, "docNo": doc.get("DocNo"),
            "docDate": doc_date.isoformat(), "lastModified": doc.get("LastModified"),
            "knownKeys": [r.get("DtlKey") for r in doc.get("Details") or []],
            "row": line, "received": str(received), "take": str(take), "rest": str(qty - take),
            "newLink": {"FromDocType": "PO", "FromDocNo": tdoc.get("DocNo"), "FromDocDtlKey": spec.target_dtl_key},
            "oldLink": self._old_link(company, defn, line), "soLink": None,
            "location": line.get("Location"), "moveTo": line.get("Location"),
            "companyName": company.company_name or company.name,
        })

    def _spo_received(self, company: AcCompany, kind: str, doc: Doc, row: Doc) -> Decimal:
        """Received qty of an SPO / PO row; unknown (the vendor hides it) = 0 with the
        ``TRANSFER_STATE_UNKNOWN`` warning (AutoCount refuses a write over a real receipt)."""
        if self._receipt_reader is not None:
            received = self._receipt_reader(kind, doc, row)
        else:
            received = self.prims._row_received(company, kind, dict(row, DocKey=doc.get("DocKey")))
        if received is None:
            if TRANSFER_STATE_UNKNOWN not in self._warnings:
                self._warnings.append(TRANSFER_STATE_UNKNOWN)
            return Decimal(0)
        return received

    def _spo_move_rows(self, snap: Doc, doc: Doc) -> Tuple[Optional[Doc], Optional[Doc]]:
        """``(the new row, the kept row)`` of a landed move as ``doc`` reads it, or ``(None, _)`` when the
        intended new row is not there. The kept row is None on a whole move (or when it is gone)."""
        base, link = snap["row"], snap["newLink"]
        known = set(snap["knownKeys"])
        new = next((r for r in doc.get("Details") or [] if r.get("DtlKey") not in known
                    and r.get("ItemCode") == base.get("ItemCode") and r.get("UOM") == base.get("UOM")
                    and _dec(r.get("Qty")) == Decimal(snap["take"])
                    and _link_of("SPO", r) == int(link.get("FromDocDtlKey") or 0)), None)
        kept = _row_in(doc, int(base["DtlKey"]))
        return new, kept

    def _spo_move_landed(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc, *,
                         deadline: bool) -> OperationResult:
        """The PUT is in AutoCount: check the shape (U13: the kept row still on its old PO row, a whole
        move left no old row), put the new row's location / price / date back (warning only), stage."""
        new, kept = self._spo_move_rows(snap, doc)
        old_key = int(snap["row"]["DtlKey"])
        rest = Decimal(snap["rest"])
        old_po = int(snap["oldLink"].get("FromDocDtlKey") or 0)
        whole = rest == 0
        shape_ok = new is not None and (
            kept is None if whole else
            (kept is not None and _dec(kept.get("Qty")) == rest and _link_of("SPO", kept) == old_po))
        if not shape_ok:
            return self._needs_attention(row, company, snap, "ROW_MISMATCH", document=doc)
        assert new is not None
        new_key = int(new["DtlKey"])
        document = self._move(row, company, snap, new_key, doc, snap["location"], deadline=deadline)
        self.prims._stage(company, "SPO", document, {new_key: old_key} if whole else None)
        moved = {"spoDtlKey": new_key, "fromPoDtlKey": old_po,
                 "toPoDtlKey": int(snap["newLink"]["FromDocDtlKey"]), "qty": _qty_text(snap["take"])}
        remainder = None if whole else {"spoDtlKey": old_key, "poDtlKey": old_po, "qty": _qty_text(rest)}
        return self._finish(row, DONE, None, replaced=[(old_key, new_key)] if whole else [], document=document,
                            batch={"moved": moved, "remainder": remainder}, detail=_row_in(document, new_key))

    def _resume_spo_move(self, row: AcWriteOperation, company: AcCompany, snap: Doc, doc: Doc) -> OperationResult:
        """A pending move, read fresh: the new row there = it landed (confirm it, no second PUT); the old
        row exactly as it was and no new row = it never landed (``recovered`` / not applied, the next press
        runs fresh); anything else needs a person (no PUT is sent)."""
        new, kept = self._spo_move_rows(snap, doc)
        if new is not None:
            return self._spo_move_landed(row, company, snap, doc, deadline=False)
        base = snap["row"]
        untouched = (kept is not None and _dec(kept.get("Qty")) == _dec(base.get("Qty"))
                     and _link_of("SPO", kept) == _link_of("SPO", base))
        if untouched:
            return self._finish(row, RECOVERED, NOT_APPLIED, document=doc)
        return self._needs_attention(row, company, snap, "RESUMED", document=doc)

    def _resume_split(self, row: AcWriteOperation, company: AcCompany, was: str) -> OperationResult:
        """PO-LINK-STUCK-RECONCILE-B s2: a parked split link re-verified against AutoCount now; the link PUT is
        never sent again. Its tied row stands as the split made it (judged by the ONE link comparator on the
        stored read-back, else on today's read) -> ``done``, after the ONE restore PUT only when a readable value
        (location, price, date) is not as asked; nothing of it in AutoCount once the save had time to finish ->
        ``refused`` / ``NOT_APPLIED`` (released); anything else -> ``needs_attention`` with a plain message."""
        base_url, refusal = self.prims._resolve_write_base_url(company)
        if base_url is None:
            raise _Done(was, refusal[0] if refusal else WRITE_DISABLED)
        self._base_url = base_url
        self._check_test_company(company, restore=was)
        snap0 = dict(row.snapshot_json or {})
        action = self.prims.actions.operation_step(company.tenant_id, company.id, row.id, SPLIT_LINK)
        if action is None:  # an owned split never made its action = never sent; an older one cannot tell
            if snap0.get(OWNED_ACTIONS):
                return self._split_absent(row, was, None)
            return self._split_stop(row, company, snap0, "RESUMED")
        bodies = action.request_json
        body1 = bodies[0] if isinstance(bodies, list) and bodies else bodies
        before = action.before_json
        if action.outcome == OUTCOME_REFUSED or not isinstance(body1, dict) or not isinstance(before, dict):
            return self._split_absent(row, was, None)  # refused before its PUT (the body is committed first)
        new_sent = next((r for r in body1.get("Details") or [] if not r.get("DtlKey")), None)
        po_dtl = int(row.dtl_key or 0)
        old = _row_in(before, po_dtl)
        if new_sent is None or old is None:
            return self._split_stop(row, company, snap0, "RESUMED")
        snap = _json_safe(dict(
            snap0, kind="PO", docKey=row.doc_key, docNo=before.get("DocNo"),
            docDate=str(before.get("DocDate") or "")[:10], row=old,
            knownKeys=[r.get("DtlKey") for r in before.get("Details") or []],
            location=old.get("Location"), companyName=company.company_name or company.name,
        ))
        row.snapshot_json = snap
        self.db.commit()
        doc = self._read_snapshot_doc(company, snap)
        if doc is None:  # cannot tell
            if self._timeout_origin:
                return self._split_stop(row, company, snap, VENDOR_TIMEOUT, VENDOR_TIMEOUT_MESSAGE)
            raise _Done(was, LOOKUP_FAILED, LOOKUP_FAILED_MESSAGE)
        so_dtl, qty = int(new_sent.get("FromDocDtlKey") or 0), _dec(new_sent.get("Qty"))
        known = set(snap["knownKeys"])
        fresh = [r for r in doc.get("Details") or [] if r.get("DtlKey") not in known and _link_of("PO", r) == so_dtl]
        tied = next((r for r in fresh if _dec(r.get("Qty")) == qty), None)
        if tied is None:
            now_old = _row_in(doc, po_dtl)
            if not fresh and now_old is not None and _dec(now_old.get("Qty")) == _dec(old.get("Qty")):
                return self._split_absent(row, was, doc, action)
            return self._split_stop(row, company, snap, "RESUMED")
        stored = action.after_json[0] if isinstance(action.after_json, list) else action.after_json
        judged = [a for a in (stored, doc) if isinstance(a, dict)]
        if not any(verify_split(before, after, body1, po_dtl) for after in judged):
            return self._split_stop(row, company, snap, "READBACK_MISMATCH")
        new_key = int(tied["DtlKey"])
        location = new_sent.get("Location")
        so_link = self._so_reread(company, new_sent.get("FromDocNo"), None, so_dtl, {})
        if so_link is None:
            return self._split_stop(row, company, snap, RESTORE_NOT_LANDED, document=doc)
        sent_source = {k: v for k, v in old.items() if k != payloads.FURTHER_DESC}
        if payloads.FURTHER_DESC in new_sent:  # the note PUT 1 sent for this row (a split: the S/O note alone)
            sent_source[payloads.FURTHER_DESC] = new_sent[payloads.FURTHER_DESC]
        readable = {k: v for k, v in payloads.transfer_row_drift(
            payloads.transfer_restore(sent_source, location, so_link), tied).items()
            if k not in payloads.UNREADABLE_ROW_KEYS}
        document: Doc = doc
        if readable:  # the ONE restore PUT of the split (never the link PUT again)
            document, failed = self._restore_rows(row, company, snap, [(new_key, location, so_link, sent_source)], doc,
                                                  deadline=False)
            if failed:
                return self._split_stop(row, company, snap, RESTORE_NOT_LANDED, document=document)
        refresh_po_links_from_doc(self.db, company.tenant_id, company.id,
                                  f"{company.database_name}:{row.doc_key}", document)
        self.db.commit()
        self.prims._stage(company, "PO", document, None)
        return self._finish(row, DONE, None, document=document, detail=_row_in(document, new_key))

    def _split_absent(self, row: AcWriteOperation, was: str, doc: Optional[Doc],
                      action: Optional[AcWriteAction] = None) -> OperationResult:
        """Nothing of the split is in AutoCount. Trusted (``refused``, released by ``resume``) only once its PUT
        had time to finish saving; before that it stays as it was (unknown, the key kept)."""
        if action is not None and not self._write_settled(row):  # a slow save may still show up
            code = VENDOR_TIMEOUT if self._timeout_origin else (row.error_code or LOOKUP_FAILED)
            return self._finish(row, VENDOR_ERROR if self._timeout_origin else was, code,
                                message=NOT_YET_CONFIRMED_MESSAGE, document=doc)
        if action is not None and action.outcome in (OUTCOME_IN_FLIGHT, OUTCOME_PENDING):
            # proven not applied: the write no longer holds the document (a new press is not DOC_BUSY)
            action.outcome, action.error_code = OUTCOME_REFUSED, NOT_APPLIED
        return self._finish(row, REFUSED, NOT_APPLIED, message=NOT_LINKED_MESSAGE, document=doc)

    def _split_stop(self, row: AcWriteOperation, company: AcCompany, snap: Doc, code: str,
                    message: str = STILL_DIFFERENT_MESSAGE, document: Optional[Doc] = None) -> OperationResult:
        """A split that needs a person: ``needs_attention`` with a plain reason, nothing sent."""
        result = self._needs_attention(row, company, snap, code, notify="row" in snap and "companyName" in snap,
                                       document=document)
        if message:
            row.result_json = _json_safe(dict(row.result_json or {}, message=message))
            self.db.commit()
            result.message = message
        return result

    # ── gateway helpers (plan 57 S6) ─────────────────────────────────────────

    def write_book(self, company: AcCompany) -> Optional[str]:
        """The AutoCount book (``/api/<book>``) SS writes to for this company, or
        None when writes are off or the connection names a book off the allowlist
        (a refused book is never named, AC-57-47). Lets a consumer refuse an edit of
        a document keyed to another book (SS-WRITECAP-BOOK)."""
        base_url, _ = self.prims._resolve_write_base_url(company)
        if base_url == simulate.SIM_BASE_URL:  # SS-AUTOCOUNT-SIMULATE: the simulated book, never a real one
            return simulate.SIM_BOOK
        return None if base_url is None else guard.assert_write_allowed(base_url)

    def capabilities(self, company: AcCompany) -> List[Dict[str, Any]]:
        """Every primitive per kind and every operation, enabled or not and why
        (reads the flags now; no AutoCount call). No usable write connection =
        every write entry off with that reason; the pdf entries follow the print door's own
        settings (source connection, else write connection), not the write gate."""
        base_url, refusal = self.prims._resolve_write_base_url(company)
        off = None if base_url is not None else (refusal[0] if refusal else WRITE_DISABLED)
        items: List[Dict[str, Any]] = []

        def entry(op: str, kind: str, enabled: bool) -> None:
            reason = off or (None if enabled else VENDOR_UNSUPPORTED)
            items.append({"op": op, "kind": WIRE_SLUGS[kind], "enabled": reason is None, "reasonCode": reason})

        for kind in KINDS:
            for primitive in ("create_doc", "edit_doc", "add_line", "delete_line", "cancel_doc"):
                entry(primitive, kind, capabilities.capable(kind, primitive))
        entry(SPLIT_LINK, "PO", capabilities.capable("PO", "edit_doc") and capabilities.capable("PO", "add_line")
              and bool(capabilities.VENDOR_CAPABILITIES.get("link_new_row")))
        entry(LINK_BATCH, "PO", op_capable(OPS["link_row"]))
        entry(SPO_MOVE, "SPO", spo_move_capable())
        for name, defn in OPS.items():
            entry(name, defn.kind, op_capable(defn))
        # plan 71: project registrations, behind their own admin switch (OFF by default)
        items.extend(ProjectRegistrationService(self.db).capabilities(off))
        # the AutoCount print door is a read, not tied to the write connection: on per kind only when the
        # company's connection sets the door and that kind's layout, whatever ``off`` says about writes
        door = self.prims.print_settings(company)
        for slug, doc_type in print_door.PDF_KINDS.items():
            ready = print_door.enabled_for(door, doc_type)
            items.append({"op": "pdf", "kind": slug, "enabled": ready,
                          "reasonCode": None if ready else print_door.PDF_NOT_SET_UP})
        return items

    def run_primitive(
        self, *, tenant_id: str, company_id: str, key_id: Optional[str], idempotency_key: str,
        name: str, kind: str, doc_key: Optional[int], params: Dict[str, Any],
        call: Callable[[], PrimitiveResult], frame: Optional[PrimitiveService] = None,
    ) -> Dict[str, Any]:
        """One primitive under an idempotency key: the stored answer on a replay,
        ``IDEMPOTENCY_CONFLICT`` for another body, else run ``call`` and store the
        answer. Returns the answer dict (the gateway body). ``frame``: the service ``call`` runs on; its
        action rows and GETs then carry this operation, and an unknown outcome of a single-document write is
        looked up through it on a same-key resend (``_look_up_primitive``)."""
        label = f"{name}:{kind}"
        if CompanyRepository(self.db).get(tenant_id, company_id) is None:
            return primitive_answer(PrimitiveResult(None, OUTCOME_REFUSED, WRITE_DISABLED), doc_key)
        request_hash = hashlib.sha256(
            json.dumps({"op": label, "docKey": doc_key, "params": params}, sort_keys=True, default=str).encode()
        ).hexdigest()

        def replay(row: AcWriteOperation) -> Dict[str, Any]:
            if row.op != label or row.request_hash != request_hash:
                return primitive_answer(PrimitiveResult(None, OUTCOME_REFUSED, IDEMPOTENCY_CONFLICT), doc_key)
            if row.status == IN_PROGRESS or not row.result_json:
                return dict(primitive_answer(PrimitiveResult(
                    None, OUTCOME_REFUSED, OPERATION_IN_PROGRESS, IN_PROGRESS_MESSAGE), doc_key),
                    retryAfterSeconds=retry_after_seconds(self.ops, row))
            return dict(row.result_json)

        existing = self.ops.by_key(tenant_id, company_id, key_id, idempotency_key)
        if existing is not None:
            looked_up = name == "create_doc" and existing.op == label and "start" in (existing.snapshot_json or {})
            if looked_up:
                early = self._create_resend(existing, tenant_id, company_id, replay)
                if early is not None:
                    return early
            elif (existing.status == OUTCOME_REFUSED if name == "create_doc"
                  else self._nothing_landed(existing.status, existing.error_code)):
                # plan 62 D6: run fresh. A create stored before its first attempt was recorded cannot be
                # looked up, so only SS's own refusal releases it; a vendor failure stays locked
                self._release_key(existing)
            elif frame is not None and name.split(":")[0] in LOOKUP_PRIMITIVES:
                looked = self._look_up_primitive(existing, label, request_hash, name, frame, call, replay)
                if looked is not None:
                    return looked
            else:
                return replay(existing)
        if doc_key is not None:  # a crashed run of ANY kind no longer holds the document (AC-57-43)
            # SS-WRITE-STUCK-FREE: a dead never-applied row operation on it holds nothing either
            settle_never_applied_ops(self.db, tenant_id=tenant_id, company_id=company_id, doc_type=kind,
                                     doc_key=doc_key)
            window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
            if self.ops.expire_stale_in_progress(tenant_id, company_id, kind, doc_key, window):
                self.db.commit()
        info = _create_info(kind, params, datetime.now(timezone.utc)) if name == "create_doc" else None
        marker = {OWNED_ACTIONS: True} if frame is not None and info is None else None
        row = AcWriteOperation(
            tenant_id=tenant_id, company_id=company_id, key_id=key_id, idempotency_key=idempotency_key,
            request_hash=request_hash, op=label, doc_type=kind, doc_key=doc_key, status=IN_PROGRESS,
            snapshot_json=info or marker,
        )
        try:
            self.ops.add(row)
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raced = self.ops.by_key(tenant_id, company_id, key_id, idempotency_key)
            if raced is not None:
                return replay(raced)
            return primitive_answer(PrimitiveResult(None, OUTCOME_REFUSED, DOC_BUSY), doc_key)
        vendor_class: Optional[str] = None
        earlier_open = False
        status, code = PENDING, INTERNAL_ERROR
        answer = primitive_answer(PrimitiveResult(None, OUTCOME_PENDING, INTERNAL_ERROR), doc_key)
        try:
            if frame is not None:
                with frame.under_operation(row.id):
                    result = call()
            else:
                result = call()
            answer = primitive_answer(result, doc_key)
            status, code = result.outcome, result.error_code
            vendor_class, earlier_open = result.vendor_class, result.earlier_send_open
        except Exception:  # noqa: BLE001 - the in_progress lock must never be stranded
            logger.exception("autocount primitive call failed (%s)", row.id)
            self.db.rollback()
        finally:
            row = self.ops.get(tenant_id, company_id, row.id) or row
            if code == DOC_BUSY and status == OUTCOME_REFUSED:  # never stored: the key stays usable
                self.ops.delete(row)
            else:
                row.status, row.error_code, row.result_json = status, code, _json_safe(answer)
                if info is not None:  # what a resend needs to look the document up (class name only)
                    row.snapshot_json = dict(info, end=datetime.now(timezone.utc).isoformat(),
                                             vendorClass=vendor_class, **{EARLIER_SEND_OPEN: earlier_open})
            self.db.commit()
        return answer

    # ── single-document resend (AUTOCOUNT-STRANDED-OPS-B): look the outcome up before answering ──

    def _look_up_primitive(
        self, existing: AcWriteOperation, label: str, request_hash: str, name: str, frame: PrimitiveService,
        call: Callable[[], PrimitiveResult], replay: Callable[[AcWriteOperation], Dict[str, Any]],
    ) -> Optional[Dict[str, Any]]:
        """The answer for a same-key resend of an edit / add line / delete line / cancel whose outcome is
        unknown, or None when its key was released and it must run fresh (owner rule, 11 Nov: an unknown
        outcome is checked before retrying; only a confirmed success locks). A stale ``in_progress`` run (its
        worker died) is first flipped to ``pending_verification``. Then: nothing sent -> released; the change
        found in AutoCount -> ``done`` (locked); not found -> released; unreadable -> the pending answer, never
        "in progress" for ever."""
        if existing.op != label or existing.request_hash != request_hash:
            return replay(existing)
        tenant_id, company_id = existing.tenant_id, existing.company_id
        if existing.status == IN_PROGRESS:
            window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
            if not self.ops.expire_stale_operation(tenant_id, company_id, existing.id, window):
                return replay(existing)  # a live run: in progress
            self.db.commit()
            self.db.refresh(existing)
        if existing.status != PENDING:
            return replay(existing)
        owned = bool((existing.snapshot_json or {}).get(OWNED_ACTIONS))
        started = existing.created_at
        found = self.prims.actions.of_single_operation(
            tenant_id, company_id, existing.id, key_id=existing.key_id, doc_type=existing.doc_type or "",
            doc_key=existing.doc_key, action=name.split(":")[0], owned=owned,
            since=started - timedelta(seconds=LEGACY_MATCH_SLACK_SECONDS),
            until=started + timedelta(seconds=BUSY_WINDOW_SECONDS),
        )
        if len(found) > 1 or (not found and not owned):
            # a row written before actions carried their operation: no single action proves either way
            return self._unconfirmed(existing, replay, NOT_CHECKABLE_MESSAGE)
        action = found[0] if found else None
        if action is not None and action.outcome in (OUTCOME_DONE, OUTCOME_MISMATCH):
            # the write itself confirmed it (the worker died before the operation stored it): only that locks
            return self._store_primitive_answer(existing, PrimitiveResult(
                action.id, action.outcome, action.error_code, "",
                doc_key=existing.doc_key, document=action.after_json if isinstance(action.after_json, dict) else None,
                doc_no=(action.after_json or {}).get("DocNo") if isinstance(action.after_json, dict) else None))
        never_sent = action is None or action.outcome == OUTCOME_REFUSED or (
            action.outcome == OUTCOME_VENDOR_ERROR and action.error_code == VENDOR_REFUSED)
        if not never_sent:
            assert action is not None
            settled = (datetime.now(timezone.utc) - action.created_at).total_seconds() >= LOOKUP_SETTLE_SECONDS
            try:
                with frame.looking_up(action, existing.id, trust_absent=settled):
                    res = call()
            except Exception:  # noqa: BLE001 - a lookup that breaks decides nothing
                logger.exception("autocount look-up of operation %s failed", existing.id)
                self.db.rollback()
                return self._unconfirmed(existing, replay, LOOKUP_FAILED_MESSAGE)
            if res.outcome != OUTCOME_REFUSED:  # done (locked) or still unknown
                if res.outcome == OUTCOME_DONE:
                    return self._store_primitive_answer(existing, res)
                return self._unconfirmed(existing, replay, res.message or LOOKUP_FAILED_MESSAGE)
        logger.warning("autocount primitive %s did not change AutoCount: key released for a fresh run", existing.id)
        existing.status, existing.error_code = RECOVERED, NOT_APPLIED
        existing.result_json = _json_safe(primitive_answer(PrimitiveResult(
            None, RECOVERED, NOT_APPLIED, "Nothing was changed in AutoCount. Please try again.",
            doc_key=existing.doc_key), existing.doc_key))
        self.db.commit()
        self._release_key(existing)
        return None

    @staticmethod
    def _unconfirmed(existing: AcWriteOperation, replay: Callable[[AcWriteOperation], Dict[str, Any]],
                     message: str) -> Dict[str, Any]:
        """The pending answer when the lookup decided nothing: the stored row stays as it was (the next resend
        looks again), and the caller gets a plain reason, never "in progress" for ever."""
        answer = dict(existing.result_json) if existing.result_json else primitive_answer(
            PrimitiveResult(None, OUTCOME_PENDING, LOOKUP_FAILED), existing.doc_key)
        answer.update(outcome=OUTCOME_PENDING, message=message)
        if not answer.get("errorCode"):
            answer["errorCode"] = LOOKUP_FAILED
        return answer

    def _store_primitive_answer(self, row: AcWriteOperation, res: PrimitiveResult) -> Dict[str, Any]:
        answer = primitive_answer(res, row.doc_key)
        row.status, row.error_code, row.result_json = res.outcome, res.error_code, _json_safe(answer)
        self.db.commit()
        return answer

    # ── create resend (plan 62 review): look the document up before re-running ──

    def _create_resend(self, existing: AcWriteOperation, tenant_id: str, company_id: str,
                       replay: Callable[[AcWriteOperation], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The answer for a resent create, or None when the key was released and the create must run.
        A stored refusal and a refusal AutoCount raised before saving release at once; any other
        stored failure or pending outcome looks the document up first: found -> done (locked),
        several -> needs attention (locked), none -> released. None while the first save may still land
        (``create_may_still_land``) -> ``pending_verification``, the key and its first attempt kept: a post now
        could make a second document. A stale ``in_progress`` create (its worker died) is unknown, not running: it
        is flipped to ``pending_verification`` first, as ``_look_up_primitive`` does."""
        if existing.status == IN_PROGRESS:
            window = datetime.now(timezone.utc) - timedelta(seconds=BUSY_WINDOW_SECONDS)
            if not self.ops.expire_stale_operation(tenant_id, company_id, existing.id, window):
                return replay(existing)  # a live run: in progress
            self.db.commit()
            self.db.refresh(existing)
        if existing.status == OUTCOME_PENDING and not existing.result_json:
            # that run stored no answer, which a replay would read as still in progress
            existing.error_code = existing.error_code or INTERNAL_ERROR
            existing.result_json = _json_safe(primitive_answer(
                PrimitiveResult(None, OUTCOME_PENDING, existing.error_code, LOOKUP_FAILED_MESSAGE)))
        info = existing.snapshot_json or {}
        earlier_open = bool(info.get(EARLIER_SEND_OPEN))  # the refusal answered a retry, not the send before it
        if not earlier_open and (existing.status == OUTCOME_REFUSED or (
            existing.status == OUTCOME_VENDOR_ERROR and info.get("vendorClass") in PRE_SAVE_REFUSALS
        )):
            self._release_key(existing)
            return None
        if existing.status not in (OUTCOME_VENDOR_ERROR, OUTCOME_PENDING) and not (
                earlier_open and existing.status == OUTCOME_REFUSED):
            return replay(existing)
        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            return replay(existing)
        try:
            found = self.find_created_doc(company, existing.doc_type or "", info, key_id=existing.key_id,
                                          operation_id=existing.id)
        except _AmbiguousCreate:
            existing.status, existing.error_code = NEEDS_ATTENTION, CREATE_AMBIGUOUS
            existing.result_json = _json_safe(primitive_answer(PrimitiveResult(
                None, NEEDS_ATTENTION, CREATE_AMBIGUOUS,
                "More than one matching document exists in AutoCount; check it there."), None))
            self.db.commit()
            return replay(existing)
        except _LookupFailed:
            return replay(existing)  # cannot prove nothing was saved: the stored answer stands
        if found is None:
            if (earlier_open or not self._create_answered(existing)) and create_may_still_land(
                    datetime.fromisoformat(info["start"]), info.get("end")):
                logger.info("autocount create %s waits: nothing found yet and the first save may still land", existing.id)
                answer = self._unconfirmed(existing, replay, CREATE_SETTLING_MESSAGE)
                if answer["errorCode"] in (VENDOR_REFUSED, VENDOR_ERROR):  # unknown, never read as a refusal
                    answer["errorCode"] = timeout_readback.WRITE_TIMEOUT
                return answer
            self._release_key(existing)
            return None
        existing.status, existing.error_code = OUTCOME_DONE, None
        existing.result_json = _json_safe(primitive_answer(PrimitiveResult(
            None, OUTCOME_DONE, None, "The document was found in AutoCount.",
            doc_key=found.get("DocKey"), doc_no=found.get("DocNo")), None))
        self.db.commit()
        return replay(existing)

    @staticmethod
    def _create_answered(existing: AcWriteOperation) -> bool:
        """AutoCount refused the create with a reason: its save is over, nothing can land later. Its own SQL
        timeout text is no such answer, nor is a bare failure page."""
        return (existing.status == OUTCOME_VENDOR_ERROR and existing.error_code == VENDOR_REFUSED
                and not is_vendor_timeout(str((existing.result_json or {}).get("message") or ""),
                                          (existing.snapshot_json or {}).get("vendorClass")))

    def find_created_doc(self, company: AcCompany, kind: str, info: Dict[str, Any], *,
                         key_id: Optional[str] = None, operation_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The one document a create that may have landed produced, ``{"DocKey", "DocNo"}``, else None.
        A numbered body is read by DocNo; a ``<<New>>`` body is matched in the ``byLastModified`` day
        list(s) covering the first attempt (AutoCount local time, MYT): same party, ``CreatedTimeStamp``
        within a minute of the attempt, same line multiset (ItemCode, Qty, UOM). Several matches raise
        ``_AmbiguousCreate``. The day lists run from the first attempt's MYT day to today (a later edit moves a
        document to a later list), at most ``LOOKUP_MAX_DAYS`` back; an attempt older than that and not found
        stays locked. A document another done create of this company already owns is never adopted. Every GET
        is logged under the stored operation (``key_id``, ``operation_id``)."""
        from modules.autocount.doc_feed import clock
        from modules.autocount.doc_feed.clock import MYT

        base_url, _refusal = self.prims._resolve_write_base_url(company)
        if base_url is None or kind not in KINDS:
            raise _LookupFailed()
        reader = self.prims._reader_for(base_url, self.prims.new_call_log(
            company, kind=kind, key_id=key_id, operation_id=operation_id))
        start_at = datetime.fromisoformat(info["start"])
        # a run that died stored no end: its save cannot land later than the settle time, so a later document is
        # never taken for ours
        end_at = datetime.fromisoformat(info["end"]) if info.get("end") else min(
            datetime.now(timezone.utc), start_at + timedelta(seconds=LOOKUP_SETTLE_SECONDS))
        owned_keys, owned_numbers = self.ops.created_documents(
            company.tenant_id, company.id, operation_id or "",
            start_at - timedelta(seconds=LOOKUP_WINDOW_SECONDS), end_at + timedelta(seconds=LOOKUP_WINDOW_SECONDS))
        party_field = KINDS[kind].party_field
        wanted = [(str(i), _dec(q), u) for i, q, u in info.get("lines") or []]
        use_uom = bool(wanted) and all(u for _i, _q, u in wanted)

        def shape(rows: List[Doc]) -> List[Tuple[Any, ...]]:
            out = [(str(r.get("ItemCode")), _dec(r.get("Qty"))) + ((r.get("UOM"),) if use_uom else ()) for r in rows]
            return sorted(out, key=str)

        want_shape = sorted([(i, q) + ((u,) if use_uom else ()) for i, q, u in wanted], key=str)

        def ours(doc: Doc) -> bool:
            if doc.get("DocKey") in owned_keys or doc.get("DocNo") in owned_numbers:
                return False
            if info.get("party") and doc.get(party_field) != info["party"]:
                return False
            if info.get("ref") and str(doc.get("Ref") or "").strip() != info["ref"]:
                return False
            if kind in ("PO", "SPO") and (kind == "SPO") != (doc.get("ShippingPO") == "T"):
                return False
            return not wanted or shape(doc.get("Details") or []) == want_shape

        self.db.commit()  # no transaction open during a GET
        try:
            if info.get("docNo"):
                try:
                    doc = reader.get_by_doc_no(kind, str(info["docNo"]))
                except DocReadError as exc:
                    if exc.code == "DOC_NOT_FOUND":
                        return None
                    if exc.code == "DOC_AMBIGUOUS":
                        raise _AmbiguousCreate() from None
                    raise _LookupFailed() from None
                return {"DocKey": doc.get("DocKey"), "DocNo": doc.get("DocNo")} if ours(doc) else None
            start, end = start_at, end_at
            low = (start - timedelta(seconds=LOOKUP_WINDOW_SECONDS)).astimezone(MYT)
            high = (end + timedelta(seconds=LOOKUP_WINDOW_SECONDS)).astimezone(MYT)
            matches: List[Doc] = []
            today = clock.myt_today()
            oldest = today - timedelta(days=LOOKUP_MAX_DAYS)
            day = max(low.date(), oldest)
            too_old = low.date() < oldest
            while day <= max(high.date(), today):
                for doc in reader.list_day(kind, day, by_last_modified=True):
                    try:
                        created = datetime.fromisoformat(str(doc.get("CreatedTimeStamp"))).replace(tzinfo=MYT)
                    except ValueError:
                        continue
                    if low <= created <= high and ours(doc) and doc.get("DocKey") not in {m.get("DocKey") for m in matches}:
                        matches.append(doc)
                day += timedelta(days=1)
        except DocReadError:
            raise _LookupFailed() from None
        if len(matches) > 1:
            raise _AmbiguousCreate()
        if not matches and too_old:
            raise _LookupFailed()  # past the scan reach: nothing proves it was not saved
        return {"DocKey": matches[0].get("DocKey"), "DocNo": matches[0].get("DocNo")} if matches else None

    # ── needs_attention mail (AC-57-35) ──────────────────────────────────────

    def _notify(self, company: AcCompany, row: AcWriteOperation, snap: Doc) -> None:
        base = snap["row"]
        link = snap.get("oldLink") or {}
        text = ""
        if link.get("FromDocDtlKey"):
            text = f"{link.get('FromDocType')} {link.get('FromDocNo')} row {link.get('FromDocDtlKey')}"
        event = {
            "tenantId": company.tenant_id, "operationId": row.id, "company": snap["companyName"],
            "docType": snap["kind"], "docNo": snap["docNo"], "docKey": snap["docKey"],
            "item": base.get("ItemCode"), "uom": base.get("UOM"), "qty": str(base.get("Qty")),
            "location": base.get("Location"), "link": text or "none", "op": row.op,
        }
        if snap.get("mode") == "partial" and snap.get("received") is not None and not snap.get("moveTake"):
            remainder = _dec(base.get("Qty")) - Decimal(snap["received"])
            event.update(
                mode="partial", cutQty=str(Decimal(snap["received"])), remainderQty=str(remainder),
                note=f"the line was cut to the received quantity {Decimal(snap['received'])} and its "
                     f"remainder {remainder} could not be added",
            )
        if snap.get("mode") in ("batch", "doc_batch", "split") or snap.get("mergeInto") or snap.get("moveTake"):  # could not be confirmed
            event["mode"] = "check"
        if snap.get("spoFollows"):  # plan 71 slice 2: the shipping PO lines this split carries (a person checks them)
            event["spoLines"] = "; ".join(f"SPO {f.get('docNo')} row {(f.get('row') or {}).get('DtlKey')}"
                                          for f in snap["spoFollows"])
        if snap.get("mode") == SPO_MOVE_MODE:  # plan 71: the qty asked to move, and where to
            new = snap.get("newLink") or {}
            event.update(mode="check", qty=_qty_text(snap.get("take")),
                         moveTo=f"PO {new.get('FromDocNo')} row {new.get('FromDocDtlKey')}")
        try:
            self._notifier(event)
        except Exception:  # noqa: BLE001 - a mail fault never changes the outcome
            logger.exception("autocount needs-attention notice failed (%s)", row.id)

    def _mail(self, event: Dict[str, Any]) -> None:
        """One outbox mail per same-tenant alert recipient (no host, no key)."""
        from app.services.email_service import email_service

        rows = [
            ("Company", event["company"]), ("Document", f"{event['docType']} {event['docNo']}"),
            ("Item", event["item"]), ("Unit", event["uom"]), ("Quantity", event["qty"]),
            ("Location", event["location"]), ("Linked to", event["link"]),
        ]
        lead = "A line was deleted in AutoCount and could not be re-created. Re-key it:"
        if event.get("mode") == "check":
            lead = "A change to this line may or may not have reached AutoCount. Check the document there:"
        if event.get("moveTo"):  # plan 71: an SPO move: where the quantity was going
            rows.append(("Moving to", event["moveTo"]))
        if event.get("spoLines"):  # plan 71 slice 2: the shipping PO lines that follow the split
            rows.append(("Shipping PO lines", event["spoLines"]))
        if event.get("mode") == "partial":
            rows[4] = ("Remainder quantity", event["remainderQty"])
            rows.insert(5, ("Cut to (received)", event["cutQty"]))
            lead = ("A line was cut in AutoCount to its received quantity and the remainder could not be "
                    "added. Add the remainder:")
        text = "\n".join([lead, "", *[f"{k}: {v}" for k, v in rows]])
        cells = "".join(
            f'<tr><td style="padding:4px 16px 4px 0;color:#6b7280">{html.escape(str(k))}</td>'
            f'<td style="padding:4px 0">{html.escape(str(v))}</td></tr>' for k, v in rows
        )
        body = (f'<div style="font-family:Arial,sans-serif;font-size:14px;color:#111827">'
                f"<p>{html.escape(lead)}</p><table>{cells}</table></div>")
        what = "AutoCount line to check" if event.get("mode") == "check" else "AutoCount line needs re-keying"
        subject = _safe_subject(f"{what}: {event['company']} {event['docNo']}")
        for address, _zone in alert_recipients(self.db, event["tenantId"], []):
            email_service.enqueue_raw(
                self.db, event["tenantId"], address, subject, body, text,
                template_key=TEMPLATE_KEY, commit=False,
            )
        self.db.commit()
