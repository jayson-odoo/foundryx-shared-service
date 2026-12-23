"""Lead clean-up: a company may have the personal data of its old leads deleted.

Off until a person turns it on, with the company's own number of days
(``lc_settings``). Only DELIVERED leads go. A lead that was not delivered is
never deleted, by the run or by a person: ``clean_batch``, the only place that
empties a lead, takes no others. A lead's row stays with its ids, so a lead
read from the platform again is still a repeat (``uq_lc_lead_source_platform_id``).

Logs hold counts only.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import List, NamedTuple, Optional, Tuple

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, not_, select
from sqlalchemy.orm import Query, Session

from app.secrets import encrypt_secret

from .. import schemas
from ..models import (
    DELIVERY_SUCCESS,
    PLATFORM_GOOGLE,
    LcDelivery,
    LcLead,
    LcSettings,
)
from . import form_service, leadgen_service, source_service

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 90
BATCH_SIZE = 1000
# Below the worker's 300 s soft limit; the task queues itself again when more is due.
RUN_BUDGET_SECONDS = 200


class CleanUpResult(NamedTuple):
    leads: int
    deliveries: int
    more: bool  # stopped by the time budget with leads still due
    failed: int  # companies whose clean-up stopped on an error


class Batch(NamedTuple):
    picked: int  # fewer than BATCH_SIZE = none left
    leads: int
    deliveries: int


class CleanUpCount(NamedTuple):
    leads: int  # delivered: the next run deletes them
    deliveries: int
    undelivered: int  # just as old, never deleted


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
    )


# -- which leads ---------------------------------------------------------------


def _old(query: Query, tenant_id: str, before: datetime) -> Query:
    return query.filter(LcLead.tenant_id == tenant_id, LcLead.purged_at.is_(None), LcLead.received_at <= before)


def _has_delivery(*conditions):
    return (
        select(LcDelivery.id).where(LcDelivery.lead_id == LcLead.id, *conditions).correlate(LcLead).exists()
    )


def _delivered():
    """At least one push arrived and none is waiting or failed. A lead read
    only through ``GET /leads`` leaves no record of it, so it counts as not
    delivered."""
    return and_(
        _has_delivery(LcDelivery.status == DELIVERY_SUCCESS), not_(_has_delivery(LcDelivery.status != DELIVERY_SUCCESS))
    )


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
    # Lead Capture deactivated, or the company suspended: its data is kept.
    return [(tenant_id, days) for tenant_id, days in rows if leadgen_service._active(db, tenant_id)]


# -- cleaning ------------------------------------------------------------------


def _keep_google_questions(db: Session, rows: List) -> None:
    """A Google Ads form's questions are read from its newest lead: keep their
    keys and labels (never an answer) on the source, with that lead's arrival
    time, before the lead is emptied. An older lead cleaned later never
    replaces a newer lead's list."""
    newest = {
        (row.source_id, row.form_id): row
        for row in sorted(rows, key=lambda r: (r.received_at, r.id))
        if row.platform == PLATFORM_GOOGLE and row.form_id
    }
    if not newest:
        return
    ids = [row.id for row in newest.values()]
    raws = dict(db.query(LcLead.id, LcLead.raw_encrypted).filter(LcLead.id.in_(ids)).all())
    for source_id in sorted({source_id for source_id, _ in newest}):
        source = source_service.locked_source(db, source_id)
        if source is None:
            continue
        kept = dict((source.config_json or {}).get(form_service.FORM_QUESTIONS_KEY) or {})
        for (row_source, form_id), row in newest.items():
            questions = form_service.google_lead_questions(raws.get(row.id)) if row_source == source_id else []
            _, kept_at = form_service.kept_questions(source, form_id)
            if questions and (kept_at is None or row.received_at >= kept_at):
                kept[form_id] = {"at": row.received_at.isoformat(), "questions": questions}
        if kept:  # fresh dict: in-place JSON edits are not tracked
            source.config_json = {**(source.config_json or {}), form_service.FORM_QUESTIONS_KEY: kept}
    db.flush()


def _empty_leads(db: Session, lead_ids: List[str], now: datetime) -> None:
    db.query(LcLead).filter(LcLead.id.in_(lead_ids)).update(
        {"fields_encrypted": None, "raw_encrypted": None, "email": None, "phone_e164": None, "purged_at": now},
        synchronize_session=False,
    )


def _empty_deliveries(db: Session, lead_ids: List[str]) -> int:
    return (
        db.query(LcDelivery)
        .filter(LcDelivery.lead_id.in_(lead_ids))
        .update({"body_encrypted": encrypt_secret({})}, synchronize_session=False)  # the column is not nullable
    )


def clean_batch(db: Session, tenant_id: str, before: datetime, now: datetime) -> Batch:
    """Clean one company's oldest delivered leads received at or before
    ``before``, at most ``BATCH_SIZE``, in one transaction."""
    picked = [
        lead_id
        for (lead_id,) in _old(db.query(LcLead.id), tenant_id, before)
        .filter(_delivered())
        .order_by(LcLead.received_at.asc(), LcLead.id.asc())
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True)
        .all()
    ]
    # Asked again now the leads are locked: a redelivery (it takes the same
    # lock) may have been saved after the query above began.
    rows = (
        db.query(LcLead.id, LcLead.source_id, LcLead.form_id, LcLead.platform, LcLead.received_at)
        .filter(LcLead.id.in_(picked), _delivered())
        .all()
        if picked
        else []
    )
    lead_ids = [row.id for row in rows]
    deliveries = 0
    if lead_ids:
        _keep_google_questions(db, rows)
        _empty_leads(db, lead_ids, now)
        deliveries = _empty_deliveries(db, lead_ids)
    db.commit()
    return Batch(len(picked), len(lead_ids), deliveries)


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
                batch = clean_batch(db, tenant_id, now - timedelta(days=days), now)
                leads += batch.leads
                deliveries += batch.deliveries
                more = batch.leads > 0 and time.monotonic() >= deadline
                if batch.picked < BATCH_SIZE:
                    break
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 - type only: a database error's text can hold row values
            db.rollback()
            failed += 1
            logger.error("lead clean-up failed for one company (%s)", type(exc).__name__)
        if more:
            break
    logger.info("lead clean-up: %s leads and %s deliveries cleaned, %s companies failed", leads, deliveries, failed)
    return CleanUpResult(leads, deliveries, more, failed)
