"""Shared by the create resend tests: move the clock past the wait a resent create keeps
(``operations.LOOKUP_SETTLE_SECONDS``) by making every stored first attempt older."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional

from modules.autocount.models import AcWriteOperation
from modules.autocount.write_back import operations as ops_mod


def age_creates(db, seconds: float = ops_mod.LOOKUP_SETTLE_SECONDS + 5, ended: Optional[float] = None) -> None:
    """Every stored create was first sent ``seconds`` ago; its call ended ``ended`` seconds ago (default: 180 s
    after the send, two timeouts, or now when that is still to come)."""
    db.expire_all()
    now = datetime.now(timezone.utc)
    at = now - timedelta(seconds=seconds)
    end = now - timedelta(seconds=max(seconds - 180, 0) if ended is None else ended)
    for op in db.query(AcWriteOperation).filter(AcWriteOperation.op.like("create_doc:%")).all():
        op.created_at = at
        op.snapshot_json = dict(op.snapshot_json or {}, start=at.isoformat(), end=end.isoformat())
    db.commit()
