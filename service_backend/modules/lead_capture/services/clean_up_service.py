"""Lead clean-up: captured personal data goes ``KEEP_DAYS`` after the lead arrived.

One rule for every platform, tenant and delivery state, whether or not the
tenant still uses Lead Capture. The lead's row stays with its ids, so a lead
read from the platform again is still a repeat (``uq_lc_lead_source_platform_id``).

The one unscoped sweep over leads in this module: it reads no answer into any
result, and its log holds counts only.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, NamedTuple, Optional, Tuple

from sqlalchemy import case
from sqlalchemy.orm import Query, Session

from app.secrets import encrypt_secret

from ..models import DELIVERY_FAILED, DELIVERY_PENDING, PLATFORM_GOOGLE, LcDelivery, LcLead
from . import form_service, source_service

logger = logging.getLogger(__name__)

KEEP_DAYS = 90
BATCH_SIZE = 1000
# Below the worker's 300 s soft limit; the task queues itself again when more is due.
RUN_BUDGET_SECONDS = 200
CLEANED = "This lead's personal data was deleted."


class CleanUpResult(NamedTuple):
    leads: int
    deliveries: int
    more: bool  # stopped by the time budget with leads still due


def _due(query: Query, now: datetime) -> Query:
    return query.filter(LcLead.purged_at.is_(None), LcLead.received_at <= now - timedelta(days=KEEP_DAYS))


def count_due(db: Session, *, now: Optional[datetime] = None) -> Tuple[int, int]:
    """``(leads, deliveries)`` the next run would clean. Changes nothing."""
    now = now or datetime.now(timezone.utc)
    leads = _due(db.query(LcLead.id), now).count()
    deliveries = _due(db.query(LcDelivery.id).join(LcLead, LcLead.id == LcDelivery.lead_id), now).count()
    return leads, deliveries


def _keep_google_questions(db: Session, rows: List) -> None:
    """A Google Ads form's questions are read from its newest lead: keep their
    keys and labels (never an answer) on the source before the lead is emptied.
    ``rows`` are oldest first, as are the batches, so the newest lead wins."""
    newest: Dict[Tuple[str, str], str] = {
        (row.source_id, row.form_id): row.id for row in rows if row.platform == PLATFORM_GOOGLE and row.form_id
    }
    if not newest:
        return
    raws = dict(db.query(LcLead.id, LcLead.raw_encrypted).filter(LcLead.id.in_(list(newest.values()))).all())
    by_source: Dict[str, Dict[str, List[Dict[str, str]]]] = {}
    for (source_id, form_id), lead_id in newest.items():
        questions = form_service.google_lead_questions(raws.get(lead_id))
        if questions:
            by_source.setdefault(source_id, {})[form_id] = questions
    for source_id in sorted(by_source):
        source = source_service.locked_source(db, source_id)
        if source is None:
            continue
        config = dict(source.config_json or {})
        config[form_service.FORM_QUESTIONS_KEY] = {
            **(config.get(form_service.FORM_QUESTIONS_KEY) or {}),
            **by_source[source_id],
        }
        source.config_json = config  # fresh dict: in-place JSON edits are not tracked
    db.flush()


def _empty_leads(db: Session, lead_ids: List[str], now: datetime) -> None:
    db.query(LcLead).filter(LcLead.id.in_(lead_ids)).update(
        {"fields_encrypted": None, "raw_encrypted": None, "email": None, "phone_e164": None, "purged_at": now},
        synchronize_session=False,
    )


def _empty_deliveries(db: Session, lead_ids: List[str]) -> int:
    pending = LcDelivery.status == DELIVERY_PENDING
    return (
        db.query(LcDelivery)
        .filter(LcDelivery.lead_id.in_(lead_ids))
        .update(
            {
                "body_encrypted": encrypt_secret({}),  # the column is not nullable
                "status": case((pending, DELIVERY_FAILED), else_=LcDelivery.status),
                "last_error": case((pending, CLEANED), else_=LcDelivery.last_error),
                "next_at": None,
            },
            synchronize_session=False,
        )
    )


def clean_batch(db: Session, now: datetime) -> Tuple[int, int]:
    """Clean the oldest due leads, at most ``BATCH_SIZE``, in one transaction."""
    rows = (
        _due(db.query(LcLead.id, LcLead.source_id, LcLead.form_id, LcLead.platform), now)
        .order_by(LcLead.received_at.asc(), LcLead.id.asc())
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True)
        .all()
    )
    if not rows:
        db.rollback()
        return 0, 0
    lead_ids = [row.id for row in rows]
    _keep_google_questions(db, rows)
    _empty_leads(db, lead_ids, now)
    deliveries = _empty_deliveries(db, lead_ids)
    db.commit()
    return len(lead_ids), deliveries


def run_due(db: Session, *, now: Optional[datetime] = None) -> CleanUpResult:
    """Clean batch after batch until none is due or the time budget is used."""
    now = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    leads = deliveries = 0
    more = False
    while True:
        batch_leads, batch_deliveries = clean_batch(db, now)
        leads += batch_leads
        deliveries += batch_deliveries
        if batch_leads < BATCH_SIZE:
            break
        if time.monotonic() >= deadline:
            more = True
            break
    logger.info("lead clean-up: %s leads and %s deliveries cleaned", leads, deliveries)
    return CleanUpResult(leads, deliveries, more)

