"""Per-HTTP-call log of the write layer (plan 61 section 4.8, owner ruling R3, AC-61-60..64).

``AutoCountWriteClient`` and ``AutoCountDocReader`` call ``CallLog.record`` once per
request (or once per refused request: the allowlist guard ran first and nothing was
sent). The caller hands the log in explicitly (``attach_call_log``) with a
``CallContext``: tenant, company, actor, request id, operation / action, document.

Durable and harmless: each row is written through the ``AcApiCallLog`` model on its
OWN short session (``Session(bind=db.get_bind())``, committed at once), so it survives
a rollback of the business transaction; any failure to write it is swallowed (the app
logger gets the code only, never a body). Never stored: API keys, header values, the
base URL host (``book`` is the URL's last path segment, ``path`` the vendor path plus
query as sent).
"""

from __future__ import annotations

import json
import logging
import re
import string
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import unquote_to_bytes, urlsplit

from sqlalchemy import select
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session

from modules.autocount.models import AcApiCallLog, AcWriteOperation

logger = logging.getLogger("foundryx.autocount")

BODY_CAP = 32768
ACTOR_SYSTEM = "system"
ACTOR_RUNNER = "runner"

OK = "ok"
HTTP_ERROR = "http_error"
TIMEOUT = "timeout"
CONNECT_ERROR = "connect_error"
GUARD_REFUSED = "guard_refused"
# AUTOCOUNT-PO-TIMEOUT-READBACK: not a request - the decision after a timed-out write (``timeout_readback``),
# its code in ``error_code``
TIMEOUT_CHECK = "timeout_check"

# The caller's optional correlation header (contract 57 section 8); else the Idempotency-Key.
REQUEST_ID_HEADER = "X-Request-ID"
REQUEST_ID_MAX = 128
_PRINTABLE = frozenset(string.printable) - frozenset("\t\n\r\x0b\x0c")


def clean_request_id(value: Optional[str]) -> Optional[str]:
    """The caller's ``X-Request-ID`` when it is 1..128 printable characters, else None."""
    if not value or len(value) > REQUEST_ID_MAX or not all(c in _PRINTABLE for c in value):
        return None
    return value


def request_id_of(x_request_id: Optional[str], idempotency_key: Optional[str]) -> Optional[str]:
    """``X-Request-ID`` when valid, else the ``Idempotency-Key`` (same 1..128 printable rule)."""
    return clean_request_id(x_request_id) or clean_request_id(idempotency_key)


# The acting person (plan 63 section 3.3): who in the calling system caused the write.
ACTING_USER_ID_HEADER = "X-Acting-User-Id"
ACTING_USER_NAME_HEADER = "X-Acting-User-Name"
ACTING_USER_ID_MAX = 64
ACTING_USER_NAME_MAX = 128


def _person_id(value: Optional[str]) -> Optional[str]:
    if not value or len(value) > ACTING_USER_ID_MAX or not all(0x20 <= ord(c) <= 0x7E for c in value):
        return None
    return value


def _person_name(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        decoded = unquote_to_bytes(value).decode("utf-8")
    except UnicodeDecodeError:
        return None
    cleaned = "".join(c for c in decoded if unicodedata.category(c) not in ("Cc", "Cf"))
    return cleaned if 1 <= len(cleaned) <= ACTING_USER_NAME_MAX else None


def person_of(user_id: Optional[str], user_name: Optional[str]) -> "tuple[Optional[str], Optional[str]]":
    """``(id, name)`` from the two optional headers; an invalid one is None, never a refusal."""
    return _person_id(user_id), _person_name(user_name)


@dataclass
class CallContext:
    """Who and what one call belongs to; the frame fills ``action_id`` / ``doc_no`` as
    they become known (the same object is shared by the client and the reader)."""

    tenant_id: str
    company_id: str
    actor: str = ACTOR_SYSTEM
    request_id: Optional[str] = None
    operation_id: Optional[str] = None
    action_id: Optional[str] = None
    doc_type: Optional[str] = None
    doc_no: Optional[str] = None
    doc_key: Optional[int] = None
    acting_user_id: Optional[str] = None
    acting_user_name: Optional[str] = None


_STACK_KEY = re.compile(r"stack\s*trace", re.IGNORECASE)
# A drive path (``X:\`` or ``X:/``) or a UNC path, cut to the end of the value / line or the
# closing quote (a path may hold spaces); the readable text before it stays.
_WINDOWS_PATH = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\)[^\r\n\"'<>|]*")
_STACK_LINE = re.compile(r"^\s*at .*$", re.MULTILINE)
REDACTED_HOST = "[host]"
REDACTED_PATH = "[path]"


def _scrub_text(text: str, host: str) -> str:
    if host:
        text = re.sub(re.escape(host), REDACTED_HOST, text, flags=re.IGNORECASE)
    return _WINDOWS_PATH.sub(REDACTED_PATH, text)


def _scrub(value: Any, host: str) -> Any:
    if isinstance(value, dict):
        return {
            (_scrub_text(k, host) if isinstance(k, str) else k): _scrub(v, host)
            for k, v in value.items() if not _STACK_KEY.search(str(k))
        }
    if isinstance(value, list):
        return [_scrub(v, host) for v in value]
    if isinstance(value, str):
        return _scrub_text(value, host)
    return value


def redact_error_body(text: str, base_url: str) -> str:
    """A non-2xx answer as stored (AC-61-64): the write host removed everywhere, every
    ``StackTrace`` (nested ``InnerException`` too) dropped, Windows paths gone; the
    ``ExceptionMessage`` / ``Message`` text is kept. A non-JSON answer loses its
    ``at ...`` stack lines the same way."""
    host = urlsplit(base_url).hostname or ""
    try:
        parsed = json.loads(text)
    except ValueError:
        return _scrub_text(_STACK_LINE.sub("", text), host)
    if not isinstance(parsed, (dict, list)):
        return _scrub_text(text, host)
    return json.dumps(_scrub(parsed, host), ensure_ascii=False)


def cap_bytes(text: str, cap: int = BODY_CAP) -> "tuple[str, bool]":
    """``text`` cut to at most ``cap`` UTF-8 bytes on a character boundary, and whether it was cut."""
    encoded = text.encode("utf-8")
    if len(encoded) <= cap:
        return text, False
    return encoded[:cap].decode("utf-8", "ignore"), True


def book_of(base_url: str) -> Optional[str]:
    """The base URL's last path segment (``db3``), never the host."""
    segments = [s for s in (urlsplit(base_url).path or "").split("/") if s]
    return segments[-1][:64] if segments else None


def vendor_path(base_url: str, raw_path: str) -> str:
    """``raw_path`` (path + query as sent) without the base URL's own path prefix."""
    prefix = (urlsplit(base_url).path or "").rstrip("/")
    return raw_path[len(prefix):] if prefix and raw_path.startswith(prefix) else raw_path


class CallLog:
    def __init__(self, bind: "Engine | Connection", context: CallContext) -> None:
        self._bind = bind
        self.context = context

    def started(self) -> "tuple[datetime, float]":
        """The call's start; for an operation's call also its heartbeat (SS-WRITE-STUCK-FREE), so the wait
        for the server turn and the call itself count from a fresh ``updated_at``. Never raises."""
        if self.context.operation_id:
            try:
                session = Session(bind=self._bind)
                try:
                    _heartbeat(session, self.context)
                finally:
                    session.close()
            except Exception as exc:  # noqa: BLE001 - the heartbeat never breaks the call
                logger.warning("autocount operation heartbeat failed (%s)", type(exc).__name__)
        return datetime.now(timezone.utc), time.monotonic()

    def record(
        self, *, base_url: str, method: str, path: str, started: "tuple[datetime, float]",
        request_json: Any = None, status: Optional[int] = None, body: Optional[str] = None,
        outcome: str, error_code: Optional[str] = None,
    ) -> None:
        """Write one row on its own session; never raises."""
        try:
            at, t0 = started
            text = body if isinstance(body, str) else None
            if text is not None and status is not None and not 200 <= status < 300:
                text = redact_error_body(text, base_url)
            truncated = False
            if text is not None:
                text, truncated = cap_bytes(text)
            ctx = self.context
            row = AcApiCallLog(
                tenant_id=ctx.tenant_id, company_id=ctx.company_id, created_at=at, actor=ctx.actor,
                request_id=ctx.request_id, operation_id=ctx.operation_id, action_id=ctx.action_id,
                book=book_of(base_url), method=method, path=path, doc_type=ctx.doc_type,
                doc_no=ctx.doc_no, doc_key=ctx.doc_key,
                request_json=request_json if method in ("POST", "PUT") else None,
                response_status=status, response_body=text, response_truncated=truncated,
                duration_ms=max(int((time.monotonic() - t0) * 1000), 0), outcome=outcome,
                error_code=error_code, acting_user_id=ctx.acting_user_id,
                acting_user_name=ctx.acting_user_name,
            )
            session = Session(bind=self._bind)
            try:
                session.add(row)
                session.commit()
                if ctx.operation_id:
                    _heartbeat(session, ctx)
            finally:
                session.close()
        except Exception as exc:  # noqa: BLE001 - the log never breaks the call
            logger.warning("autocount call log write failed (%s)", type(exc).__name__)


def _heartbeat(session: Session, ctx: CallContext) -> None:
    """SS-WRITE-STUCK-FREE: every AutoCount call of a live operation is its heartbeat (``updated_at``), so the
    dead-run rule (``repository.DEAD_CLAIM_SECONDS`` without a move) only ever meets a run that stopped calling
    AutoCount. Never blocks (a row another session holds is skipped: that holder is moving it anyway) and never
    raises; only an ``in_progress`` row is touched."""
    try:
        held = (
            select(AcWriteOperation.id)
            .where(AcWriteOperation.tenant_id == ctx.tenant_id, AcWriteOperation.id == ctx.operation_id,
                   AcWriteOperation.status == "in_progress")
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        session.query(AcWriteOperation).filter(
            AcWriteOperation.id == held, AcWriteOperation.status == "in_progress",
        ).update({"updated_at": datetime.now(timezone.utc)}, synchronize_session=False)
        session.commit()
    except Exception as exc:  # noqa: BLE001 - the heartbeat never breaks the call
        session.rollback()
        logger.warning("autocount operation heartbeat failed (%s)", type(exc).__name__)


class BufferedCallLog:
    """A ``CallLog`` for calls made on another thread (SS-AUTOCOUNT-SPEEDUP parallel reads): each
    call is held with its real start time and duration, and ``flush`` writes the rows through the
    wrapped log on the caller's thread (the log's own session never crosses threads). Same rows,
    same columns, same ``duration_ms`` as a direct record."""

    def __init__(self, log: CallLog) -> None:
        self._log = log
        self.context = log.context
        self._held: "list[tuple[datetime, float, dict[str, Any]]]" = []

    def started(self) -> "tuple[datetime, float]":
        # no start heartbeat from the side-read thread (no DB from it); the caller's own GET beside it beats
        return datetime.now(timezone.utc), time.monotonic()

    def record(self, *, started: "tuple[datetime, float]", **fields: Any) -> None:
        at, t0 = started
        self._held.append((at, time.monotonic() - t0, fields))

    def flush(self) -> None:
        held, self._held = self._held, []
        for at, elapsed, fields in held:
            self._log.record(started=(at, time.monotonic() - elapsed), **fields)


def give_trace(
    target: Any, request_id: Optional[str], person: "tuple[Optional[str], Optional[str]]" = (None, None)
) -> None:
    """Hand the caller's request id and acting person to a write service (any object without the hook is left alone)."""
    use = getattr(target, "use_trace", None)
    if callable(use):
        use(request_id, person)


def attach_call_log(target: Any, log: Optional[CallLog]) -> Any:
    """Hand ``log`` to a client or reader (or a wrapper that forwards it); returns ``target``."""
    attach = getattr(target, "attach_call_log", None)
    if log is not None and callable(attach):
        attach(log)
    return target
