"""The progress of one "Re-push all": reading, sending, done.

One small record in ``ac_watermark.cursor_json``, beside ``pass``::

    "repush": {"startedAt", "readAt", "doneAt", "refused"}

The states are decided HERE and nowhere else:

* **reading** - the full read that belongs to this re-push has not completed;
* **sending** - that read is complete and records still wait;
* **done**    - that read is complete and nothing waited. ``doneAt`` is written
  once, by the run that sent the last one, and stays until the next re-push:
  a later change does not turn it back.

"Waiting" is ``StagedRecordRepository.count_pending_for_entity``, the rows the
next pushes take. A record the consumer refused, or that could not be mapped,
is not waiting; ``refused`` holds how many there are, and falls when a later run
gets them through.

Every function returns a FRESH dict (SQLAlchemy misses an in-place JSON change).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, Optional

REPUSH_KEY = "repush"

REPUSH_READING = "reading"
REPUSH_SENDING = "sending"
REPUSH_DONE = "done"


def _record(cursor: Any) -> Optional[Dict[str, Any]]:
    record = cursor.get(REPUSH_KEY) if isinstance(cursor, dict) else None
    return record if isinstance(record, dict) and record.get("startedAt") else None


def _parse(value: Any) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def start(cursor: Any, *, now: datetime) -> Dict[str, Any]:
    """The cursor with a new re-push recorded and any paged read CLOSED, so the
    next tick reads from the beginning: an open read already passed records this
    re-push has to send again."""
    kept = dict(cursor) if isinstance(cursor, dict) else {}
    if kept.get("pass") is not None:
        kept["pass"] = None
    kept[REPUSH_KEY] = {
        "startedAt": now.isoformat(), "readAt": None, "doneAt": None, "refused": None,
    }
    return kept


def forget(cursor: Any) -> Any:
    """The cursor without a re-push record: what it says is about a target the
    task no longer has."""
    if _record(cursor) is None:
        return cursor
    return {key: value for key, value in cursor.items() if key != REPUSH_KEY}


def carry(previous: Any, rewritten: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """``rewritten`` (a cursor built from nothing) with the re-push record of
    the cursor it replaces."""
    record = _record(previous)
    if record is None:
        return rewritten
    return {**(rewritten or {}), REPUSH_KEY: record}


def token(cursor: Any) -> Optional[str]:
    """Which re-push the cursor holds. A run takes it BEFORE it reads and hands
    it to ``mark_read``, so a read that began earlier never completes a re-push
    recorded meanwhile. Compared by value: no two servers' clocks are."""
    record = _record(cursor)
    return record["startedAt"] if record is not None else None


def mark_read(cursor: Any, run_token: Optional[str], *, now: datetime) -> Any:
    """The full read of re-push ``run_token`` is complete (first time only)."""
    record = _record(cursor)
    if record is None or record["startedAt"] != run_token or record.get("readAt"):
        return cursor
    return {**cursor, REPUSH_KEY: {**record, "readAt": now.isoformat()}}


def is_reading(cursor: Any) -> bool:
    record = _record(cursor)
    return record is not None and not record.get("readAt") and not record.get("doneAt")


def is_sending(cursor: Any) -> bool:
    record = _record(cursor)
    return record is not None and bool(record.get("readAt")) and not record.get("doneAt")


def started_at(cursor: Any) -> Optional[datetime]:
    record = _record(cursor)
    return _parse(record["startedAt"]) if record is not None else None


def finished_at(cursor: Any) -> Optional[datetime]:
    record = _record(cursor)
    return _parse(record.get("doneAt")) if record is not None else None


def recount(cursor: Any, *, refused: int) -> Any:
    """A finished re-push with the refused records that are still refused."""
    record = _record(cursor)
    if record is None or not record.get("doneAt") or record.get("refused") == refused:
        return cursor
    return {**cursor, REPUSH_KEY: {**record, "refused": int(refused)}}


def mark_done(cursor: Any, *, refused: int, now: datetime) -> Any:
    record = _record(cursor)
    if record is None or not is_sending(cursor):
        return cursor
    return {**cursor, REPUSH_KEY: {**record, "doneAt": now.isoformat(), "refused": int(refused)}}


def state_of(cursor: Any) -> Optional[Dict[str, Any]]:
    """The one answer to "how far is the re-push"; ``None`` when there is none."""
    record = _record(cursor)
    if record is None:
        return None
    if record.get("doneAt"):
        state = REPUSH_DONE
    elif not record.get("readAt"):
        state = REPUSH_READING
    else:
        # Also when nothing waits but the time is not written (the worker died
        # after the last answer): the next run writes it. "Done" before that
        # would turn back with the next change.
        state = REPUSH_SENDING
    return {
        "state": state,
        "started_at": _parse(record["startedAt"]),
        "finished_at": _parse(record.get("doneAt")),
        "refused": int(record.get("refused") or 0),
    }
