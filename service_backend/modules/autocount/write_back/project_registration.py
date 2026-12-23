"""AutoCount project registration (plan 71, lane AUTOCOUNT-PROJREG-SPO-SS).

The CRM numbers a project (ProjNo ``PPF`` + yy + mm + 4 digits) and registers it in AutoCount through
four wrapper doors: ``POST /NewProjectReg``, ``PUT /EditProjectRegbyProjNo`` (the whole record, ProjNo
in the body), ``GET /ProjectRegbyProjNo?ProjNo=`` and ``GET /ProjectRegbyDate?Date=yyyymmdd``.

Same frame as the quotation / sales order writes (``WriteFrame``): the company's write connection
resolved WITH tenant_id, the db3 write guard and the test-company check before any request, every
request (reads too) through the logged client (``ac_api_call_log``, ``X-Request-ID`` and the acting
user), one ``ac_write_action`` row per write and one ``ac_write_operation`` row per idempotency key.
Behind ``settings.autocount_project_registration_enabled`` (OFF by default): off = ``VENDOR_UNSUPPORTED``
with no request at all.

Rules (owner, 11 Nov / 21 Nov):
- a create reads the ProjNo first; one AutoCount already holds is refused ``REGISTRATION_EXISTS`` with
  AutoCount's record (it is linked back by the caller, never written over);
- every create / edit is read back by ProjNo and compared with what was sent (trimmed,
  case-insensitive, newline-normalised, a date by its day: AutoCount upper-cases agent / state / mukim /
  building type); a real difference is a ``FIELD_CHANGED`` warning on ``done`` with AutoCount's value;
- an unclear create (timeout, connection drop, unreadable read-back) answers ``pending_verification``;
  a same-key resend looks the ProjNo up BEFORE any re-send: found = checked and ``done``, absent =
  still ``pending_verification`` while the first save may land, then sent again (found with other
  fields = ``REGISTRATION_EXISTS``, for a person to link). A refusal (AutoCount's own reason) releases
  the key; only a confirmed success locks it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.exc import IntegrityError

from app.config import settings
from modules.autocount.http_source.client import USER_AGENT
from modules.autocount.models import AcCompany, AcWriteAction, AcWriteOperation
from modules.autocount.repositories import CompanyRepository
from modules.autocount.write_back import frame, guard, timeout_readback
from modules.autocount.write_back.client import WriteTransportError
from modules.autocount.write_back.guard import WriteConnectionError
from modules.autocount.write_back.frame import (
    DOC_BUSY,
    INTERNAL_ERROR,
    OUTCOME_DONE,
    OUTCOME_PENDING,
    OUTCOME_REFUSED,
    OUTCOME_VENDOR_ERROR,
    VENDOR_UNSUPPORTED,
    WRITE_DISABLED,
    WriteActionResult,
    WriteFrame,
    _Stop,
)
from modules.autocount.write_back.primitives import is_business_refusal, is_vendor_timeout, vendor_class_of, vendor_message
from modules.autocount.write_back.reader import READ_FAILED, DocReadError
from modules.autocount.write_back.repository import OUTCOME_IN_FLIGHT, OperationRepository

logger = logging.getLogger(__name__)

KIND = "PROJREG"
WIRE_KIND = "project-registrations"
PRIMITIVES = ("create_doc", "edit_doc")

NEW_PATH = "/NewProjectReg"
EDIT_PATH = "/EditProjectRegbyProjNo"
BY_PROJ_NO_PATH = "/ProjectRegbyProjNo"
BY_DATE_PATH = "/ProjectRegbyDate"

REGISTRATION_EXISTS = "REGISTRATION_EXISTS"
REGISTRATION_NOT_FOUND = "REGISTRATION_NOT_FOUND"
REGISTRATION_AMBIGUOUS = "REGISTRATION_AMBIGUOUS"
# done, but AutoCount holds a different value for a field sent (``changedFields`` names them)
FIELD_CHANGED = "FIELD_CHANGED"
VENDOR_REFUSED = "VENDOR_REFUSED"
VENDOR_ERROR = "VENDOR_ERROR"
IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
OPERATION_IN_PROGRESS = "OPERATION_IN_PROGRESS"

IN_PROGRESS = "in_progress"
SENT_WHEN_ABSENT = "sentWhenAbsent"  # operation snapshot: its create went out while the ProjNo was absent
FIRST_SENT = "start"  # operation snapshot: when its create was last sent (the wait before a re-send counts from it)
SEND_ENDED = "end"  # operation snapshot: when the call that sent it ended
IN_PROGRESS_MESSAGE = "This change is still being saved in AutoCount. Please check again in a moment."

Record = Dict[str, Any]


def enabled() -> bool:
    """The admin switch, read per call."""
    return bool(getattr(settings, "autocount_project_registration_enabled", False))


# The registration fields (CRM plan Part A, 21 Nov): the caller's camelCase name -> AutoCount's field
# name. The CRM always sends the whole record; SS never merges fields itself.
FIELDS: Dict[str, str] = {
    "projNo": "ProjNo", "projectTitle": "ProjectTitle", "distributorName": "DistributorName",
    "salesAgent": "SalesAgent", "customerName": "CustomerName", "date": "Date",
    "typeOfBuilding": "TypeofBuilding", "state": "State", "mukim": "Mukim", "developer": "Developer",
    "architect": "Architect", "mainContractor": "MainContractor", "status": "Status",
}
DATE_FIELDS = frozenset({"Date"})
_CAMEL = {v: k for k, v in FIELDS.items()}


def camel(name: str) -> str:
    """AutoCount's field name as the caller's name (``TypeofBuilding`` -> ``typeOfBuilding``)."""
    return _CAMEL.get(name) or name[:1].lower() + name[1:]


@dataclass
class RegResult:
    """What one project registration call answered (the gateway shapes it)."""

    outcome: str
    error_code: Optional[str] = None
    message: str = ""
    warnings: List[str] = field(default_factory=list)
    proj_no: Optional[str] = None
    registration: Optional[Record] = None
    registrations: Optional[List[Record]] = None
    operation_id: Optional[str] = None
    action_id: Optional[str] = None
    changed: List[Dict[str, Any]] = field(default_factory=list)
    found: Optional[bool] = None  # set by the read by ProjNo only

    def answer(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "operationId": self.operation_id, "actionId": self.action_id, "outcome": self.outcome,
            "errorCode": self.error_code, "message": self.message, "warnings": list(self.warnings),
            "projNo": self.proj_no, "registration": self.registration, "changedFields": list(self.changed),
        }
        if self.found is not None:
            out["found"] = self.found
        if self.registrations is not None:
            out["registrations"] = self.registrations
        return out


# ── comparison (read-back) ───────────────────────────────────────────────────

def _norm(value: Any) -> Any:
    """A value as compared: numbers by value, text trimmed per line + case-folded with ``\\r\\n`` as
    ``\\n``, ``None`` as empty text."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        try:
            return Decimal(str(value)).normalize()
        except InvalidOperation:
            return str(value)
    if isinstance(value, str):
        text = value.replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.strip() for line in text.split("\n")]
        while lines and not lines[-1]:
            lines.pop()
        while lines and not lines[0]:
            lines.pop(0)
        return "\n".join(lines).casefold()
    return value


def _same(sent: Any, read: Any, *, is_date: bool = False) -> bool:
    if is_date and isinstance(sent, str) and isinstance(read, str):
        return sent.strip()[:10] == read.strip()[:10]
    a, b = _norm(sent), _norm(read)
    if isinstance(a, Decimal) and isinstance(b, str):
        try:
            return a == Decimal(b).normalize()
        except InvalidOperation:
            return False
    if isinstance(b, Decimal) and isinstance(a, str):
        return _same(read, sent)
    return a == b


def changed_fields(sent: Record, read: Record) -> List[str]:
    """AutoCount field names whose read-back differs from what was sent (trimmed, case-insensitive,
    newline-normalised; a date by its day)."""
    return sorted(k for k, v in sent.items() if not _same(v, read.get(k), is_date=k in DATE_FIELDS))


def lock_key(proj_no: str) -> int:
    """The per-ProjNo lock number on the operation and action rows (their ``doc_key``), so the
    existing partial unique indexes (one ``in_progress`` operation, one ``in_flight`` action per
    document) serialise two writes of the same ProjNo. Always in [2**62, 2**63): never a real DocKey."""
    digest = hashlib.sha256(f"{KIND}:{proj_no.strip().upper()}".encode()).hexdigest()
    return 2**62 + int(digest[:16], 16) % 2**62


def _hash(label: str, params: Dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps({"op": label, "params": params}, sort_keys=True, default=str).encode()
    ).hexdigest()


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


class ProjectRegistrationService(WriteFrame):
    """Create, edit and read AutoCount project registrations for one company."""

    def __init__(self, db: Any, **kwargs: Any) -> None:
        super().__init__(db, **kwargs)
        self.ops = OperationRepository(db)
        self._lock: Optional[int] = None  # ``lock_key`` of the ProjNo being written
        self._may_still_land = False  # the pending create being resent is too young to trust "not there"
        self._earlier_send_open = False  # a retry was refused, the send before it timed out and may still land
        self.sent_when_absent = False  # the create was sent while AutoCount held no such ProjNo

    # ── public ───────────────────────────────────────────────────────────────

    def capabilities(self, off_reason: Optional[str]) -> List[Dict[str, Any]]:
        """The capability feed entries (``off_reason`` = no usable write connection)."""
        reason = off_reason or (None if enabled() else VENDOR_UNSUPPORTED)
        return [{"op": p, "kind": WIRE_KIND, "enabled": reason is None, "reasonCode": reason} for p in PRIMITIVES]

    def create(
        self, *, tenant_id: str, company_id: str, key_id: Optional[str], idempotency_key: str,
        proj_no: str, record: Record, params: Dict[str, Any],
    ) -> RegResult:
        return self._idempotent(
            tenant_id=tenant_id, company_id=company_id, key_id=key_id, idempotency_key=idempotency_key,
            name="create_doc", proj_no=proj_no, params=params,
            run=lambda company, op_id, look_up: self._create(company, key_id, op_id, proj_no, record, look_up),
        )

    def edit(
        self, *, tenant_id: str, company_id: str, key_id: Optional[str], idempotency_key: Optional[str],
        proj_no: str, record: Record, params: Dict[str, Any],
    ) -> RegResult:
        run = lambda company, op_id, look_up: self._edit(company, key_id, op_id, proj_no, record)  # noqa: E731
        if not idempotency_key:  # a whole-record PUT is safe to send again: no key, no lock
            return self._plain(tenant_id, company_id, run)
        return self._idempotent(
            tenant_id=tenant_id, company_id=company_id, key_id=key_id, idempotency_key=idempotency_key,
            name="edit_doc", proj_no=proj_no, params=params, run=run,
        )

    def read(self, *, tenant_id: str, company_id: str, key_id: Optional[str], proj_no: str) -> RegResult:
        def run(company: AcCompany, op_id: Optional[str], look_up: Optional[str]) -> RegResult:
            base_url = self._open(company, key_id, proj_no)
            reader = self._reader_for(base_url)
            try:
                found = self._find(reader, proj_no)
            except DocReadError as exc:
                return RegResult(OUTCOME_REFUSED, exc.code, proj_no=proj_no)
            if found is None:
                return RegResult(OUTCOME_DONE, proj_no=proj_no, found=False)
            return RegResult(OUTCOME_DONE, proj_no=proj_no, registration=found, found=True)

        return self._plain(tenant_id, company_id, run)

    def read_day(self, *, tenant_id: str, company_id: str, key_id: Optional[str], day: date) -> RegResult:
        def run(company: AcCompany, op_id: Optional[str], look_up: Optional[str]) -> RegResult:
            base_url = self._open(company, key_id, None)
            reader = self._reader_for(base_url)
            try:
                rows = reader.fetch_records(BY_DATE_PATH, {"Date": day.strftime("%Y%m%d")})
            except DocReadError as exc:
                return RegResult(OUTCOME_REFUSED, exc.code)
            return RegResult(OUTCOME_DONE, registrations=rows)

        return self._plain(tenant_id, company_id, run)

    # ── frame pieces ─────────────────────────────────────────────────────────

    def _company(self, tenant_id: str, company_id: str) -> Optional[AcCompany]:
        return CompanyRepository(self.db).get(tenant_id, company_id)

    def _plain(self, tenant_id: str, company_id: str,
               run: Callable[[AcCompany, Optional[str], Optional[str]], RegResult]) -> RegResult:
        """A call without an idempotency row: switch, company, then ``run`` (refusals as answers)."""
        if not enabled():
            return RegResult(OUTCOME_REFUSED, VENDOR_UNSUPPORTED)
        company = self._company(tenant_id, company_id)
        if company is None:
            return RegResult(OUTCOME_REFUSED, WRITE_DISABLED)
        try:
            return run(company, None, None)
        except _Stop as stop:
            return _from_stop(stop.result)
        finally:
            self.db.rollback()

    def _open(self, company: AcCompany, key_id: Optional[str], proj_no: Optional[str],
              row: Optional[AcWriteAction] = None, operation_id: Optional[str] = None) -> str:
        """The write URL after the guard and the test-company check, and the call log wired up;
        a refusal is a ``_Stop`` (no request was made)."""
        base_url, refusal = self._resolve_write_base_url(company)
        if base_url is None:
            code, message = refusal  # type: ignore[misc]
            self._log_refused_connection(company, code, kind=KIND, action_id=row.id if row else None)
            if row is not None:
                raise self._refuse(row, code, message)
            raise _Stop(WriteActionResult(None, OUTCOME_REFUSED, code, message))
        try:
            if not self.simulating(company):  # SS-AUTOCOUNT-SIMULATE: a simulated book is never a live book
                guard.assert_test_company(self.db, company.tenant_id, company.id, book=self._company_book(company))
        except WriteConnectionError as exc:
            if row is not None:
                raise self._refuse(row, exc.code) from None
            raise _Stop(WriteActionResult(None, OUTCOME_REFUSED, exc.code)) from None
        self._call_log = self.new_call_log(
            company, kind=KIND, doc_no=proj_no, key_id=key_id, operation_id=operation_id,
            action_id=row.id if row else None,
        )
        return base_url

    def _reader_for(self, base_url: str, log: Any = None) -> Any:
        reader = super()._reader_for(base_url, log)
        setter = getattr(reader, "set_user_agent", None)
        if callable(setter):
            setter(USER_AGENT)
        return reader

    def _client_for(self, base_url: str, log: Any = None) -> Any:
        client = super()._client_for(base_url, log)
        setter = getattr(client, "set_user_agent", None)
        if callable(setter):
            setter(USER_AGENT)
        return client

    @staticmethod
    def _find(reader: Any, proj_no: str) -> Optional[Record]:
        """AutoCount's record for exactly ``proj_no`` (trimmed, case-insensitive like AutoCount's SQL
        collation and ``lock_key``), None when absent; more than one is ``REGISTRATION_AMBIGUOUS``, a
        failed read ``READ_FAILED``."""
        rows = reader.fetch_records(BY_PROJ_NO_PATH, {"ProjNo": proj_no}, not_found_404=True)
        wanted = proj_no.strip().casefold()
        matches = [r for r in rows if str(r.get("ProjNo") or "").strip().casefold() == wanted]
        if len(matches) > 1:
            raise DocReadError(REGISTRATION_AMBIGUOUS)
        return matches[0] if matches else None

    def _new_row(self, company: AcCompany, name: str, key_id: Optional[str], op_id: Optional[str]) -> AcWriteAction:
        return self.actions.add(AcWriteAction(
            tenant_id=company.tenant_id, company_id=company.id, action=name, doc_type=KIND, doc_key=self._lock,
            outcome=OUTCOME_REFUSED, key_id=key_id, operation_id=op_id, created_at=datetime.now(timezone.utc),
            **self._trace_columns(),
        ))

    def _done(self, row: AcWriteAction, sent: Record, read: Record, proj_no: str) -> RegResult:
        """Compare the read-back with what was sent: ``done``; a difference is a ``FIELD_CHANGED``
        warning carrying AutoCount's value (``changedFields``)."""
        row.after_json = read
        self._finish(row, OUTCOME_DONE)
        changed = changed_fields(sent, read)
        if not changed:
            return RegResult(OUTCOME_DONE, proj_no=proj_no, registration=read, action_id=row.id)
        names = [camel(n) for n in changed]
        return RegResult(
            OUTCOME_DONE, None, "AutoCount kept a different value for: " + ", ".join(names) + ".",
            [FIELD_CHANGED], proj_no, read, action_id=row.id,
            changed=[{"field": camel(n), "sent": sent.get(n), "autocount": read.get(n)} for n in changed],
        )

    def _write(
        self, company: AcCompany, key_id: Optional[str], op_id: Optional[str], name: str, proj_no: str,
        method: str, path: str, body: Record, *, must_exist: bool, look_up: Optional[str],
    ) -> RegResult:
        """One create or edit: read first, send, read back, compare. ``look_up`` (a same-key resend of a
        pending create): ``"ours"`` = that create was sent while the ProjNo was absent, so a record found
        now is its own; ``"unknown"`` = not known whether it was sent; None = an ordinary call."""
        from modules.autocount.write_back.operations import CREATE_SETTLING_MESSAGE  # it imports this module

        self._lock = lock_key(proj_no)
        self._deadline = time.monotonic() + frame.ACTION_DEADLINE_SECONDS
        self._put_sent = False
        row = self._new_row(company, name, key_id, op_id)
        self.db.commit()  # the audit row survives any later rollback
        try:
            base_url = self._open(company, key_id, proj_no, row, op_id)
            reader = self._reader_for(base_url)
            try:
                before = self._find(reader, proj_no)
            except DocReadError as exc:
                if look_up:  # an unclear earlier create: still unknown
                    return _of(self._finish(row, OUTCOME_PENDING, exc.code), proj_no)
                return _of(self._finish(row, OUTCOME_REFUSED, exc.code), proj_no)
            row.before_json = before
            if look_up and before is not None:  # never re-sent
                if look_up != "ours" and changed_fields(body, before):  # not known to be ours
                    res = self._finish(row, OUTCOME_REFUSED, REGISTRATION_EXISTS, message=_exists(proj_no))
                    return _of(res, proj_no, registration=before)
                return self._done(row, body, before, proj_no)
            if look_up and self._may_still_land:  # absent, but the first save may still land: no second post yet
                return _of(self._finish(row, OUTCOME_PENDING, REGISTRATION_NOT_FOUND,
                                        message=CREATE_SETTLING_MESSAGE), proj_no)
            if must_exist and before is None:
                res = self._finish(row, OUTCOME_REFUSED, REGISTRATION_NOT_FOUND, message=_not_found(proj_no))
                return _of(res, proj_no)
            if not must_exist and before is not None:
                res = self._finish(row, OUTCOME_REFUSED, REGISTRATION_EXISTS, message=_exists(proj_no))
                return _of(res, proj_no, registration=before)
            # a create while another write of this ProjNo has an unknown outcome could register it twice; an
            # edit cannot (the record exists, a whole-record PUT is safe to repeat): only in_flight holds it
            if not must_exist and self._pending_elsewhere(company):
                return _of(self._finish(row, OUTCOME_REFUSED, DOC_BUSY, message=IN_PROGRESS_MESSAGE), proj_no)
            self._check_deadline(row)
            row.request_method, row.request_path, row.request_json = method, path, body
            window = datetime.now(timezone.utc) - timedelta(seconds=frame.BUSY_WINDOW_SECONDS)
            self.actions.expire_stale_in_flight(company.tenant_id, company.id, self._lock, window)
            row.outcome = OUTCOME_IN_FLIGHT
            operation = self.ops.get(company.tenant_id, company.id, op_id) if before is None and op_id else None
            if operation is not None:  # with the in_flight row, before the call: a run that dies still waits
                operation.snapshot_json = dict(operation.snapshot_json or {},
                                               **{FIRST_SENT: datetime.now(timezone.utc).isoformat()})
            try:
                self.db.commit()  # in_flight + the exact body committed before the call
            except IntegrityError:  # another write of this ProjNo is in flight (one per ProjNo)
                self.db.rollback()
                busy = self._new_row(company, name, key_id, op_id)
                return _of(self._finish(busy, OUTCOME_REFUSED, DOC_BUSY, message=IN_PROGRESS_MESSAGE), proj_no)
            client = self._client_for(base_url)
            self._put_sent = True
            self.sent_when_absent = before is None
            try:  # a timeout is read back and an unsaved write resent (timeout_readback, same rule as a document)
                settled = timeout_readback.send_settled(
                    client, method, path,
                    send=lambda: client.post(path, body) if method == "POST" else client.put(path, body),
                    read=lambda: self._read_for_timeout(row, reader, proj_no),
                    unchanged=lambda after: after == before,
                    in_time=lambda: not self._expired(), before_read=self.db.commit,
                )
            except WriteTransportError as exc:
                return self._after_send(row, reader, body, before, proj_no, exc.code)
            if settled.pending is not None:
                message = timeout_readback.check_message(proj_no) if settled.retried else ""
                return _of(self._finish(row, OUTCOME_PENDING, settled.pending, message=message), proj_no)
            if settled.after is not None:  # it landed: an edit holding something else is not ours
                if row.action == "edit_doc" and changed_fields(body, settled.after):
                    return _of(self._finish(row, OUTCOME_PENDING, timeout_readback.WRITE_TIMEOUT,
                                            message=timeout_readback.check_message(proj_no)),
                               proj_no, registration=settled.after)
                return self._done(row, body, settled.after, proj_no)
            response = settled.response
            row.response_status, row.response_json = response.status_code, _json_safe(response.stored)
            if not response.ok:
                self._earlier_send_open = settled.retried and before is None
                return self._after_refusal(row, reader, body, before, proj_no, response, base_url)
            return self._after_send(row, reader, body, before, proj_no, READ_FAILED, sent_ok=True)
        except _Stop as stop:
            return _of(stop.result, proj_no)
        except Exception:  # noqa: BLE001 - the in_flight row must never be stranded
            logger.exception("autocount project registration failed (action %s)", row.id)
            self.db.rollback()
            outcome = OUTCOME_PENDING if self._put_sent else OUTCOME_REFUSED
            return _of(self._finish(row, outcome, INTERNAL_ERROR), proj_no)

    def _pending_elsewhere(self, company: AcCompany) -> bool:
        """Another write of this ProjNo ended ``pending_verification`` (or a keyless one is open) inside
        the busy window: sending now could register it twice (the same rule as a document)."""
        since = datetime.now(timezone.utc) - timedelta(seconds=frame.BUSY_WINDOW_SECONDS)
        return (self.ops.has_recent_pending(company.tenant_id, company.id, KIND, self._lock, since)
                or self.actions.has_open(company.tenant_id, company.id, self._lock, since, standalone_only=True))

    def _read_for_timeout(self, row: AcWriteAction, reader: Any, proj_no: str) -> Record:
        """The ProjNo for ``send_settled``: an absent one is ``DOC_NOT_FOUND`` (a create not saved), any
        failed read is the reader's own ``DocReadError``."""
        found = self._read_after(row, reader, proj_no)
        if found is None:
            raise DocReadError("DOC_NOT_FOUND")
        return found

    def _read_after(self, row: AcWriteAction, reader: Any, proj_no: str) -> Optional[Record]:
        """The ProjNo read after a send (no read past the deadline: ``pending_verification``)."""
        self._check_deadline(row)
        return self._find(reader, proj_no)

    def _after_send(self, row: AcWriteAction, reader: Any, body: Record, before: Optional[Record], proj_no: str,
                    code: str, *, sent_ok: bool = False) -> RegResult:
        """Read the ProjNo back after a 2xx or an unclear send: found (and, on an edit after an unclear
        send, holding what was sent) = compared, ``done`` with differences as warnings; absent or
        unreadable = ``pending_verification`` (with ``code`` after an unclear send; a resend looks the
        ProjNo up before sending again)."""
        try:
            after = self._read_after(row, reader, proj_no)
        except DocReadError as exc:
            return _of(self._finish(row, OUTCOME_PENDING, exc.code if sent_ok else code), proj_no)
        if after is None:
            return _of(self._finish(row, OUTCOME_PENDING, REGISTRATION_NOT_FOUND if sent_ok else code), proj_no)
        if not sent_ok and row.action == "edit_doc" and changed_fields(body, after):
            return _of(self._finish(row, OUTCOME_PENDING, code), proj_no, registration=after)
        return self._done(row, body, after, proj_no)

    def _after_refusal(self, row: AcWriteAction, reader: Any, body: Record, before: Optional[Record], proj_no: str,
                       response: Any, base_url: str) -> RegResult:
        """A non-2xx answer: the read decides, never the answer text (plan 69 Q1). The record found where
        there was none (create) or changed (edit) = it landed: compared as a 2xx. Else nothing applied:
        AutoCount's reason = ``refused VENDOR_REFUSED`` (key released); a bare 5xx = ``pending``; a bare 4xx
        = ``vendor_error``; a create refused with AutoCount's own SQL timeout text = ``pending``. An
        unreadable record = ``pending_verification``."""
        business = is_business_refusal(response.status_code, response.body)
        message = vendor_message(response.stored, base_url) if business else ""  # API key masked
        try:
            after = self._read_after(row, reader, proj_no)
        except DocReadError as exc:
            return _of(self._finish(row, OUTCOME_PENDING, exc.code, message=message), proj_no)
        if after is not None and (before is None or after != before):
            return self._done(row, body, after, proj_no)
        if business and before is None and is_vendor_timeout(message, vendor_class_of(response.body)):
            # a create AutoCount's own SQL command timed out on may still land (the same rule as a document)
            return _of(self._finish(row, OUTCOME_PENDING, timeout_readback.WRITE_TIMEOUT, message=message), proj_no)
        if business:
            return _of(self._finish(row, OUTCOME_REFUSED, VENDOR_REFUSED, message=message), proj_no)
        if response.status_code >= 500:
            return _of(self._finish(row, OUTCOME_PENDING, VENDOR_ERROR), proj_no)
        return _of(self._finish(row, OUTCOME_VENDOR_ERROR, VENDOR_ERROR), proj_no)

    def _create(self, company: AcCompany, key_id: Optional[str], op_id: Optional[str], proj_no: str,
                record: Record, look_up: Optional[str]) -> RegResult:
        body = dict(record, ProjNo=proj_no)
        return self._write(company, key_id, op_id, "create_doc", proj_no, "POST", NEW_PATH, body,
                           must_exist=False, look_up=look_up)

    def _edit(self, company: AcCompany, key_id: Optional[str], op_id: Optional[str], proj_no: str,
              record: Record) -> RegResult:
        body = dict(record, ProjNo=proj_no)
        return self._write(company, key_id, op_id, "edit_doc", proj_no, "PUT", EDIT_PATH, body,
                           must_exist=True, look_up=None)

    # ── idempotency (one ac_write_operation row per key) ─────────────────────

    def _idempotent(
        self, *, tenant_id: str, company_id: str, key_id: Optional[str], idempotency_key: str, name: str,
        proj_no: str, params: Dict[str, Any],
        run: Callable[[AcCompany, Optional[str], Optional[str]], RegResult],
    ) -> RegResult:
        """The stored answer on a same-key replay, ``IDEMPOTENCY_CONFLICT`` for another body, else run.
        A stored refusal / vendor refusal releases the key (runs fresh); an unknown create outcome is
        looked up by ProjNo before anything is sent again; only done stays locked."""
        from modules.autocount.write_back.operations import create_may_still_land  # it imports this module

        if not enabled():
            return RegResult(OUTCOME_REFUSED, VENDOR_UNSUPPORTED, proj_no=proj_no)
        company = self._company(tenant_id, company_id)
        if company is None:
            return RegResult(OUTCOME_REFUSED, WRITE_DISABLED, proj_no=proj_no)
        label = f"{name}:{KIND}"
        request_hash = _hash(label, params)
        look_up: Optional[str] = None
        pending: Dict[str, Any] = {}  # what a pending create being resent held before this press
        existing = self.ops.by_key(tenant_id, company_id, key_id, idempotency_key)
        if existing is not None:
            if existing.op != label or existing.request_hash != request_hash:
                return RegResult(OUTCOME_REFUSED, IDEMPOTENCY_CONFLICT, proj_no=proj_no)
            window = datetime.now(timezone.utc) - timedelta(seconds=frame.BUSY_WINDOW_SECONDS)
            if existing.status == IN_PROGRESS:
                if not self.ops.expire_stale_operation(tenant_id, company_id, existing.id, window):
                    return RegResult(OUTCOME_REFUSED, OPERATION_IN_PROGRESS, IN_PROGRESS_MESSAGE, proj_no=proj_no)
                self.db.commit()
                self.db.refresh(existing)
            if existing.status == OUTCOME_DONE and existing.result_json:
                return _stored(existing.result_json)
            # refused / vendor error / pending edit: release the key and run again. A pending create keeps its
            # row (and the time it was sent) and looks its ProjNo up first, so it is never sent twice
            if name == "create_doc" and existing.status == OUTCOME_PENDING:
                look_up = "unknown"  # until the row is ours (below)
                pending = {"error_code": existing.error_code, "result_json": existing.result_json,
                           "updated_at": existing.updated_at}
            else:
                self.ops.delete(existing)
                self.db.commit()
        lock = lock_key(proj_no)
        window = datetime.now(timezone.utc) - timedelta(seconds=frame.BUSY_WINDOW_SECONDS)
        if self.ops.expire_stale_in_progress(tenant_id, company_id, KIND, lock, window):
            self.db.commit()  # a crashed run no longer holds the ProjNo
        try:  # the partial unique index allows one in_progress operation per ProjNo
            if look_up:
                op_id = existing.id
                if not self.ops.claim_pending(tenant_id, company_id, op_id):
                    self.db.rollback()
                    return RegResult(OUTCOME_REFUSED, OPERATION_IN_PROGRESS, IN_PROGRESS_MESSAGE, proj_no=proj_no)
            else:
                op_id = self.ops.add(AcWriteOperation(
                    tenant_id=tenant_id, company_id=company_id, key_id=key_id, idempotency_key=idempotency_key,
                    request_hash=request_hash, op=label, doc_type=KIND, doc_key=lock, status=IN_PROGRESS,
                    snapshot_json={"projNo": proj_no, FIRST_SENT: datetime.now(timezone.utc).isoformat()},
                )).id
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            if not look_up and self.ops.by_key(tenant_id, company_id, key_id, idempotency_key) is not None:
                return RegResult(OUTCOME_REFUSED, OPERATION_IN_PROGRESS, IN_PROGRESS_MESSAGE, proj_no=proj_no)
            return RegResult(OUTCOME_REFUSED, DOC_BUSY, IN_PROGRESS_MESSAGE, proj_no=proj_no)
        if look_up:  # read again now that it is ours: another press may have sent it since the first read
            self.db.refresh(existing)
            snapshot = existing.snapshot_json or {}
            stored_start = snapshot.get(FIRST_SENT)
            self._may_still_land = create_may_still_land(
                datetime.fromisoformat(stored_start) if stored_start else existing.created_at, snapshot.get(SEND_ENDED))
            look_up = "ours" if snapshot.get(SENT_WHEN_ABSENT) else "unknown"
            pending.update(error_code=existing.error_code, result_json=existing.result_json)
            if snapshot.get(SEND_ENDED):  # the ProjNo is held from the last send, whoever made it
                pending["updated_at"] = max(pending["updated_at"], datetime.fromisoformat(snapshot[SEND_ENDED]))
        result = RegResult(OUTCOME_PENDING, INTERNAL_ERROR, proj_no=proj_no)
        try:
            result = run(company, op_id, look_up)
        except Exception:  # noqa: BLE001 - the in_progress lock must never be stranded
            logger.exception("autocount project registration failed (operation %s)", op_id)
            self.db.rollback()
        finally:
            result.operation_id = op_id
            stored = self.ops.get(tenant_id, company_id, op_id)
            if stored is not None:
                stored.status, stored.error_code = result.outcome, result.error_code
                stored.result_json = _json_safe(result.answer())
                if self.sent_when_absent or look_up == "ours":  # what a same-key resend needs to know
                    stored.snapshot_json = dict(stored.snapshot_json or {}, **{SENT_WHEN_ABSENT: True})
                if self.sent_when_absent:
                    stored.snapshot_json = dict(stored.snapshot_json or {},
                                                **{SEND_ENDED: datetime.now(timezone.utc).isoformat()})
                    if self._earlier_send_open and stored.status != OUTCOME_DONE:
                        stored.status = OUTCOME_PENDING  # the caller gets the reason; the next press looks first
                if look_up and not self.sent_when_absent and result.error_code != REGISTRATION_EXISTS:
                    _keep_pending(stored, pending)
            self.db.commit()
        return result


def _keep_pending(stored: AcWriteOperation, pending: Dict[str, Any]) -> None:
    """A press that sent nothing settles nothing about the earlier send: unless it found the record, the
    create stays pending as it was, and holds its ProjNo no longer than its own send does."""
    if stored.status == OUTCOME_DONE:
        return
    if stored.status != OUTCOME_PENDING:
        stored.status = OUTCOME_PENDING
        stored.error_code, stored.result_json = pending["error_code"], pending["result_json"]
    stored.updated_at = pending["updated_at"]


def _not_found(proj_no: str) -> str:
    return f"AutoCount has no registration {proj_no}."


def _exists(proj_no: str) -> str:
    return f"AutoCount already has {proj_no}."


def _of(res: WriteActionResult, proj_no: str, registration: Optional[Record] = None) -> RegResult:
    return RegResult(res.outcome, res.error_code, res.message, list(res.warnings), proj_no,
                     registration if registration is not None else res.document, action_id=res.action_id)


def _from_stop(res: WriteActionResult) -> RegResult:
    return RegResult(res.outcome, res.error_code, res.message, action_id=res.action_id)


def _stored(answer: Dict[str, Any]) -> RegResult:
    return RegResult(
        answer.get("outcome") or OUTCOME_PENDING, answer.get("errorCode"), answer.get("message") or "",
        list(answer.get("warnings") or []), answer.get("projNo"), answer.get("registration"),
        answer.get("registrations"), answer.get("operationId"), answer.get("actionId"),
        list(answer.get("changedFields") or []), answer.get("found"),
    )

