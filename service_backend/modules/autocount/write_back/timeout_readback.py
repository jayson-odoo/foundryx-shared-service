"""AUTOCOUNT-PO-TIMEOUT-READBACK: what happens after an AutoCount write timed out.

The client sends every write once (``client.py``): a timeout raises ``WriteTransportError("WRITE_TIMEOUT")``
and the save may or may not have landed. ``send_settled`` is the ONE place that decides it, for every document
write (``primitives._send``, ``service._put_and_verify`` and the split's second PUT):

* one read of the document right after the timeout (the caller's own read-back);
* the document reads exactly as before (or a create cannot be found) -> not saved: the write is sent again (``settings.autocount_write_timeout_retries`` times, default 1),
  whatever it is (owner ruling, 18 Dec: AutoCount itself governs whether a repeat applies);
* the document changed -> ``after`` goes back to the caller, whose own verify says saved (``SAVED_AFTER_TIMEOUT``)
  or partly saved (``PARTLY_SAVED``, never retried: "check in AutoCount");
* the retry answered a refusal -> read again: changed = the first save landed meanwhile (judged as above),
  unchanged = the refusal stands;
* the document cannot be read, the action's deadline has passed or every retry timed out -> unknown, as before.

An unchanged read cannot tell a lost write from one AutoCount is still saving; AutoCount's own rules decide a repeat.

Only a timeout starts this: a connect error, a vendor answer and a guard refusal are unchanged. Every step is a
row in ``ac_api_call_log`` (the timed-out call, the GET and the retry by the client and reader themselves, the
decision by ``note``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from app.config import settings
from modules.autocount.write_back.client import WriteResponse, WriteTransportError
from modules.autocount.write_back.reader import DocReadError

logger = logging.getLogger("foundryx.autocount")

WRITE_TIMEOUT = "WRITE_TIMEOUT"

# the decision codes (``ac_api_call_log.error_code`` of the ``timeout_check`` row)
SAVED_AFTER_TIMEOUT = "SAVED_AFTER_TIMEOUT"
RETRY_AFTER_TIMEOUT = "RETRY_AFTER_TIMEOUT"
NOT_SAVED_NO_RETRY = "NOT_SAVED_NO_RETRY"  # retries set to 0
PARTLY_SAVED = "PARTLY_SAVED"
CHECK_UNREADABLE = "CHECK_UNREADABLE"
TIMEOUT_AGAIN = "TIMEOUT_AGAIN"
NO_TIME_LEFT = "NO_TIME_LEFT"

CHECK_IN_AUTOCOUNT = "Check in AutoCount"

Doc = Dict[str, Any]


def check_message(doc_no: Any) -> str:
    """The plain answer the CRM shows when only a person can tell what AutoCount holds."""
    return f"{CHECK_IN_AUTOCOUNT}: {doc_no}" if doc_no else CHECK_IN_AUTOCOUNT


@dataclass
class Settled:
    """Exactly one is set: ``response`` (a write answered: the first or the retry), ``after`` (the document
    changed after a timeout: the caller verifies it) or ``pending`` (unknown: the code to finish with)."""

    response: Optional[WriteResponse] = None
    after: Optional[Doc] = None
    pending: Optional[str] = None
    retried: bool = False
    timed_out: bool = False


def note(client: Any, method: str, path: str, code: str) -> None:
    """One ``timeout_check`` call-log row for the decision (a client without the hook, e.g. a test tap, is skipped)."""
    hook = getattr(client, "note_timeout_check", None)
    if callable(hook):
        hook(method, path, code)
    logger.info("autocount write timeout check %s %s: %s", method, path, code)


def send_settled(
    client: Any,
    method: str,
    path: str,
    body: Any,
    *,
    send: Callable[[], WriteResponse],
    read: Callable[[], Doc],
    unchanged: Callable[[Doc], bool],
    in_time: Callable[[], bool],
    before_read: Optional[Callable[[], None]] = None,
) -> Settled:
    """Send once; on a timeout read, then resend an unsaved write up to ``autocount_write_timeout_retries`` times (see the module doc). ``read`` raises
    ``DocReadError`` when the document cannot be told (``DOC_NOT_FOUND`` for a create = not saved)."""
    try:
        return Settled(response=send())
    except WriteTransportError as exc:
        if exc.code != WRITE_TIMEOUT:
            raise
    max_retries = settings.autocount_write_timeout_retries
    sent = 0
    while True:
        retried = sent > 0
        after = _read(client, method, path, read, in_time, before_read, retried)
        if isinstance(after, Settled):
            return after
        if after is _NOT_THERE:  # a create that cannot be found yet reads as not saved
            after = None
        elif not unchanged(after):
            return Settled(after=after, retried=retried, timed_out=True)
        if sent >= max_retries:  # the last allowed retry timed out too (or none allowed): the document decides
            if not retried:
                note(client, method, path, NOT_SAVED_NO_RETRY)
                return Settled(pending=WRITE_TIMEOUT, timed_out=True)
            note(client, method, path, TIMEOUT_AGAIN)
            return Settled(pending=WRITE_TIMEOUT, retried=True, timed_out=True)
        if not in_time():
            note(client, method, path, NO_TIME_LEFT)
            return Settled(pending=WRITE_TIMEOUT, timed_out=True)
        note(client, method, path, RETRY_AFTER_TIMEOUT)
        sent += 1
        try:
            response = send()
        except WriteTransportError as exc:
            if exc.code != WRITE_TIMEOUT:
                note(client, method, path, exc.code)
                return Settled(pending=exc.code, retried=True, timed_out=True)
            continue  # timed out again: read once more, then retry only while retries remain
        if response.ok:
            return Settled(response=response, retried=True, timed_out=True)
        # the retry was refused: the first save may have landed meanwhile (the read could not see it coming), so
        # the document decides, never the answer alone
        after = _read(client, method, path, read, in_time, before_read, True)
        if isinstance(after, Settled):
            return after
        if after is not _NOT_THERE and not unchanged(after):
            return Settled(after=after, retried=True, timed_out=True)
        return Settled(response=response, retried=True, timed_out=True)


_NOT_THERE: Any = object()


def _read(
    client: Any, method: str, path: str, read: Callable[[], Doc], in_time: Callable[[], bool],
    before_read: Optional[Callable[[], None]], retried: bool,
) -> "Doc | Settled":
    if not in_time():
        note(client, method, path, NO_TIME_LEFT)
        return Settled(pending=WRITE_TIMEOUT, retried=retried, timed_out=True)
    if before_read is not None:
        before_read()
    try:
        return read()
    except DocReadError as exc:
        if exc.code == "DOC_NOT_FOUND" and method.upper() == "POST":
            if not retried:
                return _NOT_THERE
            note(client, method, path, TIMEOUT_AGAIN)  # the retried create is still not there
        else:
            note(client, method, path, CHECK_UNREADABLE)
        return Settled(pending=WRITE_TIMEOUT, retried=retried, timed_out=True)
