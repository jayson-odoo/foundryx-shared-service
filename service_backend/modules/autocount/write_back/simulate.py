"""AutoCount simulate mode, per company (SS-AUTOCOUNT-SIMULATE).

Headline rule (owner, 3 Dec): a NON-production shared service (dev, crew copies, sandboxes, CI) can never
write to a live AutoCount book. So:

* **Outside production every company is SIMULATED by default**: every write-back route (create / edit /
  lines / cancel / read / links / project registrations) answers from the in-memory ``FakeAutoCountVendor``
  instead of the AutoCount wrapper. AutoCount is never called (no HTTP, no line-notes SQL read). The answers
  keep the exact gateway contract, read-backs included, plus a ``simulated: true`` marker, and every
  simulated vendor call logs one ``SIMULATED`` line.
* An admin may switch a company to ``real`` outside production only when its write connection is the test
  book (``guard.TEST_BOOKS``, db3); a real write to any other book stays refused by the write guard
  (``guard.writable_books``) with a plain reason.
* **In production nothing changes**: the mode is always ``real`` and switching a company to ``simulate`` is
  refused (``SIMULATE_NOT_ALLOWED_IN_PRODUCTION``).
* The switch is an admin setting (``ac_write_mode`` row, set through the companies route or the admin
  CLI), never an env var alone. The environment flag only picks the default and the production refusal.
* No route mixes simulated and real calls for one company: a frame pins the company's mode the first time it
  resolves it (``WriteFrame.simulating``) and the gateway frames pin it once per request before any service
  call; the direct real-book paths (``pull_docs.write_base_url``: the db3 runner and the document pull)
  refuse a simulated company.

The simulated book is persisted per company (``ac_write_mode.state_json``): each vendor call loads it, runs,
and saves it back in its own short transaction (row-locked on Postgres), so a CRM sim session survives a
restart and two calls never lose each other's writes.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

import json

import httpx
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from modules.autocount.models import AcCompany, AcWriteMode
from modules.autocount.write_back import guard
from modules.autocount.write_back.client import AutoCountWriteClient
from modules.autocount.write_back.fake_vendor import FakeAutoCountVendor
from modules.autocount.write_back.reader import AutoCountDocReader

logger = logging.getLogger(__name__)

SIMULATE = "simulate"
REAL = "real"
MODES = (SIMULATE, REAL)

# The base URL every simulated client / reader carries. ``.invalid`` never resolves and its host is not on the
# write allowlist, so even a real client handed this URL refuses before sending (defence in depth).
SIM_BASE_URL = "https://autocount-simulated.invalid/api/simulate"
# What ``write-capabilities`` names as the book a simulated company writes to.
SIM_BOOK = "simulate"
# The marker field every simulated gateway answer carries, and the response header beside it.
MARKER_FIELD = "simulated"
MARKER_HEADER = "X-AutoCount-Simulated"
LOG_TAG = "SIMULATED"

# A simulated book has no Debtor master of its own: a debtor it does not hold answers this AutoCount term
# code (the vendor's own default), so a create without displayTerm behaves as on a book that knows the debtor.
DEFAULT_DEBTOR_TERM = "C.B.D."

SIMULATE_NOT_ALLOWED_IN_PRODUCTION = "SIMULATE_NOT_ALLOWED_IN_PRODUCTION"
REAL_WRITE_TEST_BOOK_ONLY = "REAL_WRITE_TEST_BOOK_ONLY"
WRITES_OPEN = "WRITES_OPEN"
INVALID_MODE = "INVALID_MODE"
COMPANY_SIMULATED = "COMPANY_SIMULATED"


MESSAGES = {
    SIMULATE_NOT_ALLOWED_IN_PRODUCTION: "Simulate mode cannot be turned on in production.",
    REAL_WRITE_TEST_BOOK_ONLY: (
        "This is not the production system, so real AutoCount writes are allowed only to the test book. "
        "Point this company at the test book first, or keep simulate mode on."
    ),
    INVALID_MODE: "Mode must be simulate or real.",
    WRITES_OPEN: (
        "This company has AutoCount changes that are still being saved or need attention. "
        "Finish or close them first, then switch the mode."
    ),
}

# The plain reason a real write is refused off production (the write guard's WRITE_NOT_ALLOWED).
OFF_PROD_WRITE_REFUSED = (
    "This is not the production system, so it cannot write to this AutoCount book. "
    "Only the test book can be written here; nothing was sent."
)


class WriteModeError(Exception):
    """A refused mode change. ``code`` is stable; ``message`` is the plain reason."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.message = MESSAGES.get(code, code)
        super().__init__(code)


def is_production() -> bool:
    """The environment flag, read per call: the write guard's own definition (``guard.is_production``), so the
    default mode, the simulate refusal and the writable books can never disagree."""
    return guard.is_production()


def default_mode() -> str:
    """The mode of a company with no explicit setting: SIMULATE outside production, REAL in production."""
    return REAL if is_production() else SIMULATE


# ── the setting ──────────────────────────────────────────────────────────────

class WriteModeRepository:
    """``ac_write_mode`` queries; every one filters tenant AND company."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get(self, tenant_id: str, company_id: str, *, lock: bool = False) -> Optional[AcWriteMode]:
        query = self.db.query(AcWriteMode).filter(
            AcWriteMode.tenant_id == tenant_id, AcWriteMode.company_id == company_id
        )
        if lock:
            query = query.with_for_update()
        return query.one_or_none()

    def get_or_add(self, tenant_id: str, company_id: str, *, lock: bool = False) -> AcWriteMode:
        """The company's row, created when absent. Two first calls racing: the loser's insert hits the UNIQUE,
        is rolled back to its savepoint, and it reads (and locks) the winner's row."""
        row = self.get(tenant_id, company_id, lock=lock)
        if row is not None:
            return row
        try:
            with self.db.begin_nested():
                self.db.add(AcWriteMode(tenant_id=tenant_id, company_id=company_id, mode=None))
        except IntegrityError:
            pass
        return self.get(tenant_id, company_id, lock=lock)  # type: ignore[return-value]

    def has_open_writes(self, tenant_id: str, company_id: str) -> bool:
        """An operation not finished (in progress / unknown outcome / needs attention) or an action in flight:
        switching the mode under it would resume or verify it against the other book."""
        from modules.autocount.models import AcWriteAction, AcWriteOperation

        open_op = self.db.query(AcWriteOperation.id).filter(
            AcWriteOperation.tenant_id == tenant_id, AcWriteOperation.company_id == company_id,
            AcWriteOperation.status.in_(("in_progress", "pending_verification", "needs_attention")),
        ).first()
        if open_op is not None:
            return True
        return self.db.query(AcWriteAction.id).filter(
            AcWriteAction.tenant_id == tenant_id, AcWriteAction.company_id == company_id,
            AcWriteAction.outcome == "in_flight",
        ).first() is not None


def stored_mode(db: Session, company: AcCompany) -> Optional[str]:
    row = WriteModeRepository(db).get(company.tenant_id, company.id)
    return row.mode if row is not None and row.mode in MODES else None


def effective_mode(db: Session, company: AcCompany) -> str:
    """The mode a write for ``company`` runs in now. Production is ALWAYS real (a stored ``simulate`` row,
    e.g. from a copied database, is ignored). Outside production: the admin's setting, else simulate."""
    if is_production():
        return REAL
    return stored_mode(db, company) or default_mode()


def is_simulated(db: Session, company: AcCompany) -> bool:
    return effective_mode(db, company) == SIMULATE


def _company_book(db: Session, company: AcCompany) -> Optional[str]:
    from modules.autocount.provider import PROVIDER_KEY
    from modules.autocount.repositories import ConnectionRepository

    if not company.write_connection_id:
        return None
    conn = ConnectionRepository(db).get_for_provider(company.tenant_id, company.write_connection_id, PROVIDER_KEY)
    if conn is None or not conn.is_active:
        return None
    return guard.book_of(str((conn.config_json or {}).get("baseUrl") or ""))


def set_mode(db: Session, company: AcCompany, mode: str, *, actor_id: Optional[str] = None) -> AcWriteMode:
    """The admin switch. Refuses simulate in production and, outside production, real for a company whose
    write connection is not the test book. Committed; one log line."""
    if mode not in MODES:
        raise WriteModeError(INVALID_MODE)
    if mode == SIMULATE and is_production():
        raise WriteModeError(SIMULATE_NOT_ALLOWED_IN_PRODUCTION)
    if mode == REAL and not is_production() and _company_book(db, company) not in guard.TEST_BOOKS:
        raise WriteModeError(REAL_WRITE_TEST_BOOK_ONLY)
    repo = WriteModeRepository(db)
    if effective_mode(db, company) != mode and repo.has_open_writes(company.tenant_id, company.id):
        raise WriteModeError(WRITES_OPEN)  # no operation is ever finished against the other book
    row = repo.get_or_add(company.tenant_id, company.id)
    row.mode = mode
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = actor_id
    db.commit()
    logger.info("autocount write mode set: company=%s mode=%s", company.id, mode)
    return row


def reset_book(db: Session, company: AcCompany, *, actor_id: Optional[str] = None) -> AcWriteMode:
    """Empty the company's simulated book (its documents, numbers and projects). The mode is kept."""
    row = WriteModeRepository(db).get_or_add(company.tenant_id, company.id)
    row.state_json = None
    row.updated_at = datetime.now(timezone.utc)
    row.updated_by = actor_id
    db.commit()
    logger.info("autocount simulated book reset: company=%s", company.id)
    return row


def book_summary(state: Optional[Dict[str, Any]]) -> Dict[str, int]:
    """Counts of the simulated book (for the admin view): documents per kind and project registrations."""
    docs = (state or {}).get("docs") or {}
    out = {kind: len(docs.get(kind) or []) for kind in ("QT", "SO", "PO")}
    out["projects"] = len((state or {}).get("projects") or {})
    return out


# ── the simulated book behind a transport ────────────────────────────────────

class SimulatedBook:
    """One company's simulated AutoCount book. ``transport`` is an ``httpx`` transport whose every request is
    answered by ``FakeAutoCountVendor`` over the persisted state: load (row-locked), answer, save, commit, in
    a session of its own (never the request's), so the state survives restarts and concurrent calls queue."""

    def __init__(self, bind: Any, tenant_id: str, company_id: str) -> None:
        self._bind = bind
        self.tenant_id = tenant_id
        self.company_id = company_id
        self.transport = httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        try:
            with Session(bind=self._bind) as session:
                row = WriteModeRepository(session).get_or_add(self.tenant_id, self.company_id, lock=True)
                vendor = FakeAutoCountVendor.from_state(row.state_json, learn_locations=True, today=date.today())
                before = vendor.to_state()
                request.read()
                response = vendor.transport.handle_request(request)
                after = vendor.to_state()
                if after != before:  # a write, or a GET that taught the book something
                    row.state_json = after
                session.commit()
        except SQLAlchemyError:  # the book could not be read or saved: nothing applied, an unclear transport
            logger.warning("%s autocount book unavailable company=%s", LOG_TAG, self.company_id)
            raise httpx.ConnectError("simulated book unavailable", request=request) from None
        # WARNING, not INFO: uvicorn sets no root handler, so a module logger's INFO line is dropped and the
        # SIMULATED trail never reached the process log (crew E2E run, 3 Dec). Loud on purpose.
        logger.warning("%s autocount %s %s company=%s status=%s", LOG_TAG, request.method,
                    request.url.path, self.company_id, response.status_code)
        return response


class SimulatedWriteClient(AutoCountWriteClient):
    """The write client of a simulated company: the same request shaping, call log and answer type as the
    real one, but its transport is the simulated book and nothing leaves the process (no allowlist host,
    no server gate, no pooled client)."""

    def __init__(self, base_url: str, book: SimulatedBook, *, timeout: float = 90.0) -> None:
        self._book = book
        super().__init__(base_url, transport=book.transport, timeout=timeout)

    def _guard(self) -> None:
        if self.base_url != SIM_BASE_URL:  # never a real URL behind a simulated client
            raise guard.WriteNotAllowed("")

    def _dispatch(self, http: httpx.Client, request: httpx.Request) -> httpx.Response:
        return http.send(request)


class SimulatedDocReader(AutoCountDocReader):
    """The document reader of a simulated company (see ``SimulatedWriteClient``)."""

    def __init__(self, base_url: str, book: SimulatedBook, *, timeout: float = 90.0) -> None:
        if base_url != SIM_BASE_URL:
            raise guard.WriteNotAllowed("")
        self._book = book
        super().__init__(base_url, transport=book.transport, timeout=timeout)

    def _dispatch(self, http: httpx.Client, request: httpx.Request) -> httpx.Response:
        return http.send(request)

    def debtor_term(
        self, debtor_code: str, *, before_page: Optional[Callable[[], None]] = None
    ) -> Tuple[bool, Optional[str]]:
        found, term = super().debtor_term(debtor_code, before_page=before_page)
        return (True, term) if found else (True, DEFAULT_DEBTOR_TERM)


def mark(answer: Any) -> Any:
    """A gateway answer with the simulate marker field (a dict answer only; anything else is left as is)."""
    if isinstance(answer, dict):
        return {**answer, MARKER_FIELD: True}
    return answer


def pin(services: Any, company_id: str, simulated: bool) -> None:
    """Pin ``company_id``'s mode on every write frame reachable from ``services`` (a service, its ``prims``
    / ``ops`` frames), so one request never resolves the mode twice."""
    seen = set()
    stack = list(services)
    while stack:
        item = stack.pop()
        if item is None or id(item) in seen:
            continue
        seen.add(id(item))
        pins = getattr(item, "_sim_pins", None)
        if isinstance(pins, dict):
            pins[company_id] = simulated
        for name in ("prims", "ops"):
            inner = getattr(item, name, None)
            if inner is not None:
                stack.append(inner)


def mark_response(response: Any) -> Any:
    """A gateway answer that is already a response (a refusal or the last-resort error): the marker field added
    to its JSON object body, and the header."""
    from fastapi.responses import JSONResponse

    try:
        body = json.loads(bytes(response.body))
    except (AttributeError, TypeError, ValueError):
        body = None
    if isinstance(body, dict):
        headers = {k: v for k, v in response.headers.items() if k.lower() not in ("content-length", "content-type")}
        response = JSONResponse(status_code=response.status_code, content=mark(body), headers=headers)
    try:
        response.headers[MARKER_HEADER] = "true"
    except (AttributeError, TypeError):
        pass
    return response


# ── the admin service (behind the companies route and the admin CLI) ────────

class CompanyNotFoundForMode(Exception):
    code = "COMPANY_NOT_FOUND"


class WriteModeService:
    """The admin setting: read, set, and empty the simulated book of one company, tenant-scoped."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _company(self, tenant_id: str, company_id: str) -> AcCompany:
        from modules.autocount.repositories import CompanyRepository

        company = CompanyRepository(self.db).get(tenant_id, company_id)
        if company is None:
            raise CompanyNotFoundForMode()
        return company

    def view(self, tenant_id: str, company_id: str) -> Dict[str, Any]:
        company = self._company(tenant_id, company_id)
        row = WriteModeRepository(self.db).get(company.tenant_id, company.id)
        stored = row.mode if row is not None and row.mode in MODES else None
        return {
            "companyId": company.id,
            "mode": effective_mode(self.db, company),
            "setting": stored,  # None = the environment default
            "defaultMode": default_mode(),
            "production": is_production(),
            "realAllowed": is_production() or _company_book(self.db, company) in guard.TEST_BOOKS,
            "simulatedBook": book_summary(row.state_json if row is not None else None),
            "updatedAt": row.updated_at.isoformat().replace("+00:00", "Z") if row is not None and row.updated_at else None,
        }

    def set(self, tenant_id: str, company_id: str, mode: str, actor_id: Optional[str]) -> Dict[str, Any]:
        set_mode(self.db, self._company(tenant_id, company_id), mode, actor_id=actor_id)
        return self.view(tenant_id, company_id)

    def reset(self, tenant_id: str, company_id: str, actor_id: Optional[str]) -> Dict[str, Any]:
        reset_book(self.db, self._company(tenant_id, company_id), actor_id=actor_id)
        return self.view(tenant_id, company_id)
