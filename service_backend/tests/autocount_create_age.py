"""Shared by the create resend tests: move the clock past the wait a resent create keeps
(``operations.LOOKUP_SETTLE_SECONDS``) by making every stored first attempt older."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from modules.autocount.models import AcWriteOperation
from modules.autocount.write_back import operations as ops_mod


def age_creates(db, seconds: float = ops_mod.LOOKUP_SETTLE_SECONDS + 5) -> None:
    """Every stored create was first sent ``seconds`` ago."""
    db.expire_all()
    at = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    for op in db.query(AcWriteOperation).filter(AcWriteOperation.op.like("create_doc:%")).all():
        op.created_at = at
        op.snapshot_json = dict(op.snapshot_json or {}, start=at.isoformat())
    db.commit()
