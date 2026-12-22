"""Lead clean-up: a company may have the personal data of its old leads deleted.

Off until a person turns it on, with the company's own number of days
(``lc_settings``). The daily run deletes only leads that were DELIVERED; a lead
that was not is kept until a person, shown how many there are, deletes them
(``clean_undelivered``). A lead's row stays with its ids, so a lead read from
the platform again is still a repeat (``uq_lc_lead_source_platform_id``).

Logs hold counts only.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, NamedTuple, Optional, Tuple

from sqlalchemy import and_, case, not_
from sqlalchemy.orm import Query, Session

from app.secrets import encrypt_secret

from .. import schemas
from ..models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCESS,
    PLATFORM_GOOGLE,
    LcDelivery,
    LcLead,
    LcSettings,
)
from . import form_service, source_service

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 90
BATCH_SIZE = 1000
# Below the worker's 300 s soft limit; the task queues itself again when more is due.
RUN_BUDGET_SECONDS = 200
CLEANED = "This lead's personal data was deleted."


class CleanUpError(Exception):
    """Refused; the text is shown to the person."""


class CleanUpResult(NamedTuple):
    leads: int
    deliveries: int
    more: bool  # stopped by the time budget with leads still due
    failed: int  # companies whose clean-up stopped on an error


class CleanUpCount(NamedTuple):
    leads: int  # delivered: the next run deletes them
    deliveries: int
    undelivered: int  # kept until a person deletes them


# -- the setting ---------------------------------------------------------------


def _days(db: Session, tenant_id: str) -> Optional[int]:
    """The company's number of days, None while the clean-up is off. Read
    fresh, so switching it off stops a run at the next batch."""
    return (
        db.query(LcSettings.clean_up_days)
        .filter(LcSettings.tenant_id == tenant_id, LcSettings.clean_up_enabled.is_(True))
        .scalar()
    )


def save_setting(db: Session, tenant_id: str, *, enabled: bool, days: int, user_id: Optional[str]) -> None:
    row = db.get(LcSettings, tenant_id)
    if row is None:
        row = LcSettings(tenant_id=tenant_id)
        db.add(row)
    row.clean_up_enabled, row.clean_up_days, row.updated_by = enabled, days, user_id
    db.commit()


def setting_item(db: Session, tenant_id: str, *, now: Optional[datetime] = None) -> schemas.CleanUpItem:
    row = db.get(LcSettings, tenant_id)
    days = row.clean_up_days if row else DEFAULT_DAYS
    if row is None or not row.clean_up_enabled:
        return schemas.CleanUpItem(enabled=False, days=days, due=0, undelivered=0)
    before = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return schemas.CleanUpItem(
        enabled=True,
        days=days,
        due=_old(db.query(LcLead.id), tenant_id, before).filter(_delivered()).count(),
        undelivered=_old(db.query(LcLead.id), tenant_id, before).filter(not_(_delivered())).count(),
        receivedBefore=before,
    )


# -- which leads ---------------------------------------------------------------


def _old(query: Query, tenant_id: str, before: datetime) -> Query:
    return query.filter(LcLead.tenant_id == tenant_id, LcLead.purged_at.is_(None), LcLead.received_at <= before)


def _delivered():
    """At least one push arrived and none is waiting or failed. A lead read
    only through ``GET /leads`` leaves no record of it, so it counts as not
    delivered."""
    pushes = LcDelivery.lead_id == LcLead.id
    arrived = LcDelivery.status == DELIVERY_SUCCESS
    any_arrived = LcDelivery.__table__.select().where(and_(pushes, arrived)).correlate(LcLead.__table__).exists()
    any_missing = LcDelivery.__table__.select().where(and_(pushes, not_(arrived))).correlate(LcLead.__table__).exists()
    return and_(any_arrived, not_(any_missing))


def count_due(db: Session, *, now: Optional[datetime] = None) -> CleanUpCount:
    """What the next run would clean and what it keeps back, over every company
    that turned the clean-up on. Changes nothing."""
    now = now or datetime.now(timezone.utc)
    leads = deliveries = undelivered = 0
    for tenant_id, days in _tenants(db):
        before = now - timedelta(days=days)
        leads += _old(db.query(LcLead.id), tenant_id, before).filter(_delivered()).count()
        pushes = db.query(LcDelivery.id).join(LcLead, LcLead.id == LcDelivery.lead_id)
        deliveries += _old(pushes, tenant_id, before).filter(
            LcLead.id.in_(_old(db.query(LcLead.id), tenant_id, before).filter(_delivered()))
        ).count()
        undelivered += _old(db.query(LcLead.id), tenant_id, before).filter(not_(_delivered())).count()
    return CleanUpCount(leads, deliveries, undelivered)


def _tenants(db: Session) -> List[Tuple[str, int]]:
    rows = (
        db.query(LcSettings.tenant_id, LcSettings.clean_up_days)
        .filter(LcSettings.clean_up_enabled.is_(True))
        .order_by(LcSettings.tenant_id)
        .all()
    )
    return [(tenant_id, days) for tenant_id, days in rows]


# -- cleaning ------------------------------------------------------------------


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


def clean_batch(
    db: Session, tenant_id: str, before: datetime, now: datetime, *, delivered: bool = True
) -> Tuple[int, int]:
    """Clean one company's oldest leads received at or before ``before``, at
    most ``BATCH_SIZE``, in one transaction."""
    rows = (
        _old(db.query(LcLead.id, LcLead.source_id, LcLead.form_id, LcLead.platform), tenant_id, before)
        .filter(_delivered() if delivered else not_(_delivered()))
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


def clean_undelivered(db: Session, tenant_id: str, received_before: str, *, now: Optional[datetime] = None) -> int:
    """Delete the undelivered leads a person was warned about: those received
    at or before the moment their warning named, never a lead that came due
    after it. Refused when the clean-up was turned off meanwhile."""
    now = now or datetime.now(timezone.utc)
    try:
        warned = datetime.fromisoformat(received_before.replace("Z", "+00:00"))
    except ValueError:
        warned = None
    if warned is None or warned.tzinfo is None:
        raise CleanUpError("Reload the page and try again.")
    total = 0
    while True:
        days = _days(db, tenant_id)
        if days is None:
            raise CleanUpError("Deleting old lead data is switched off.")
        leads, _ = clean_batch(db, tenant_id, min(warned, now - timedelta(days=days)), now, delivered=False)
        total += leads
        if leads < BATCH_SIZE:
            break
    logger.info("lead clean-up: %s undelivered leads cleaned by a person", total)
    return total


def run_due(db: Session, *, now: Optional[datetime] = None) -> CleanUpResult:
    """Clean every company that turned it on, batch after batch, until none is
    due or the time budget is used. One company's error never stops the rest."""
    now = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    leads = deliveries = failed = 0
    more = False
    for tenant_id, _ in _tenants(db):
        try:
            while not more:
                days = _days(db, tenant_id)
                if days is None:
                    break
                batch_leads, batch_deliveries = clean_batch(db, tenant_id, now - timedelta(days=days), now)
                leads += batch_leads
                deliveries += batch_deliveries
                more = batch_leads > 0 and time.monotonic() >= deadline
                if batch_leads < BATCH_SIZE:
                    break
        except Exception as exc:  # noqa: BLE001 - type only: a database error's text can hold row values
            db.rollback()
            failed += 1
            logger.error("lead clean-up failed for one company (%s)", type(exc).__name__)
        if more:
            break
    logger.info("lead clean-up: %s leads and %s deliveries cleaned, %s companies failed", leads, deliveries, failed)
    return CleanUpResult(leads, deliveries, more, failed)
