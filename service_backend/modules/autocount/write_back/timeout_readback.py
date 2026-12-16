"""AUTOCOUNT-PO-TIMEOUT-READBACK: what happens after an AutoCount write timed out.

The client sends every write once (``client.py``): a timeout raises ``WriteTransportError("WRITE_TIMEOUT")``
and the save may or may not have landed. ``send_settled`` is the ONE place that decides it, for every document
write (``primitives._send``, ``service._put_and_verify`` and the split's second PUT):

* one read of the document right after the timeout (the caller's own read-back);
* the document reads exactly as before -> not saved: an idempotent edit (PUT by DocKey, every row carrying its
  DtlKey, no row delete, so a late first save and the retry write the same values) is sent ONCE more; anything
  else (a create, an edit adding a ``DtlKey 0`` row, a row delete, a cancel) is never resent and stays unknown;
* the document changed -> ``after`` goes back to the caller, whose own verify says saved (``SAVED_AFTER_TIMEOUT``)
  or partly saved (``PARTLY_SAVED``, never retried: "check in AutoCount");
* the retry answered a refusal -> read again: changed = the first save landed meanwhile (judged as above),
  unchanged = the refusal stands;
* the document cannot be read, the action's deadline has passed or the retry timed out too -> unknown, as before.

An unchanged read cannot tell a lost write from one AutoCount is still saving: for an idempotent edit that is
harmless (both write the same absolute values), which is why only those are ever resent.

Only a timeout starts this: a connect error, a vendor answer and a guard refusal are unchanged. Every step is a
row in ``ac_api_call_log`` (the timed-out call, the GET and the retry by the client and reader themselves, the
decision by ``note``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional

from modules.autocount.write_back.client import WriteResponse, WriteTransportError
from modules.autocount.write_back.reader import DocReadError

logger = logging.getLogger("foundryx.autocount")

WRITE_TIMEOUT = "WRITE_TIMEOUT"

# the decision codes (``ac_api_call_log.error_code`` of the ``timeout_check`` row)
SAVED_AFTER_TIMEOUT = "SAVED_AFTER_TIMEOUT"
RETRY_AFTER_TIMEOUT = "RETRY_AFTER_TIMEOUT"
NOT_SAVED_NO_RETRY = "NOT_SAVED_NO_RETRY"
PARTLY_SAVED = "PARTLY_SAVED"
CHECK_UNREADABLE = "CHECK_UNREADABLE"
TIMEOUT_AGAIN = "TIMEOUT_AGAIN"
NO_TIME_LEFT = "NO_TIME_LEFT"

CHECK_IN_AUTOCOUNT = "Check in AutoCount"

Doc = Dict[str, Any]


def check_message(doc_no: Any) -> str:
    """The plain answer the CRM shows when only a person can tell what AutoCount holds."""
    return f"{CHECK_IN_AUTOCOUNT}: {doc_no}" if doc_no else CHECK_IN_AUTOCOUNT


def _dtl_key(row: Any) -> Any:
    if not isinstance(row, dict):
        return None
    return row.get("DtlKey", row.get("Dtlkey"))  # GRN / PO casing, DO casing (mapping.py)


def is_idempotent_edit(method: str, body: Any) -> bool:
    """An edit sending it twice cannot change twice: a PUT by DocKey whose every row names an existing row
    (non-zero ``DtlKey`` / ``Dtlkey``) with absolute values. A ``DtlKey 0`` (or missing) row is a NEW row and a
    ``FullTransferOption "D"`` row deletes one: never."""
    if method.upper() != "PUT" or not isinstance(body, dict) or not body.get("DocKey"):
        return False
    rows = body.get("Details")
    if rows is None:
        return True  # a header-only edit
    if not isinstance(rows, list):
        return False
    for row in rows:
        if isinstance(row, dict) and str(row.get("FullTransferOption") or "").upper() == "D":
            return False  # a row delete: AutoCount's answer to a "D" for a row already gone is unconfirmed (vendor Q16)
        key = _dtl_key(row)
        try:
            if key is None or isinstance(key, bool) or int(key) <= 0:
                return False
        except (TypeError, ValueError):
            return False
    return True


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
    """Send once; on a timeout read, then retry an idempotent edit once (see the module doc). ``read`` raises
    ``DocReadError`` when the document cannot be told (``DOC_NOT_FOUND`` for a create = not saved)."""
    try:
        return Settled(response=send())
    except WriteTransportError as exc:
        if exc.code != WRITE_TIMEOUT:
            raise
    retry_ok = is_idempotent_edit(method, body)
    retried = False
    while True:
        after = _read(client, method, path, read, in_time, before_read, retried)
        if isinstance(after, Settled):
            return after
        if not unchanged(after):
            return Settled(after=after, retried=retried, timed_out=True)
        if retried:  # the retry timed out too and the document still reads as before: never a second retry
            note(client, method, path, TIMEOUT_AGAIN)
            return Settled(pending=WRITE_TIMEOUT, retried=True, timed_out=True)
        if not retry_ok:
            note(client, method, path, NOT_SAVED_NO_RETRY)
            return Settled(pending=WRITE_TIMEOUT, timed_out=True)
        if not in_time():
            note(client, method, path, NO_TIME_LEFT)
            return Settled(pending=WRITE_TIMEOUT, timed_out=True)
        note(client, method, path, RETRY_AFTER_TIMEOUT)
        retried = True
        try:
            response = send()
        except WriteTransportError as exc:
            if exc.code != WRITE_TIMEOUT:
                note(client, method, path, exc.code)
                return Settled(pending=exc.code, retried=True, timed_out=True)
            continue  # second timeout: one more read, never a second retry
        if response.ok:
            return Settled(response=response, retried=True, timed_out=True)
        # the retry was refused: the first save may have landed meanwhile (the read could not see it coming), so
        # the document decides, never the answer alone
        after = _read(client, method, path, read, in_time, before_read, retried)
        if isinstance(after, Settled):
            return after
        if not unchanged(after):
            return Settled(after=after, retried=True, timed_out=True)
        return Settled(response=response, retried=True, timed_out=True)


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
            note(client, method, path, TIMEOUT_AGAIN if retried else NOT_SAVED_NO_RETRY)  # a create not there (yet)
        else:
            note(client, method, path, CHECK_UNREADABLE)
        return Settled(pending=WRITE_TIMEOUT, retried=retried, timed_out=True)
