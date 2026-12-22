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
from typing import List, NamedTuple, Optional, Tuple

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, not_, or_, select
from sqlalchemy.orm import Query, Session

from app.secrets import encrypt_secret

from .. import schemas
from ..models import (
    DELIVERY_PENDING,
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
# Below the 60 s after which a countdown action still running is taken for dead.
PERSON_BUDGET_SECONDS = 40
# A delivery is stamped just before it is saved, maybe on another server: one
# changed this shortly before a count is neither counted nor deleted.
SETTLE = timedelta(minutes=1)


class CleanUpError(Exception):
    """Refused; the text is shown to the person."""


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
    now = now or datetime.now(timezone.utc)
    before = now - timedelta(days=days)
    return schemas.CleanUpItem(
        enabled=True,
        days=days,
        due=_old(db.query(LcLead.id), tenant_id, before).filter(_delivered()).count(),
        undelivered=_old(db.query(LcLead.id), tenant_id, before).filter(_undelivered(now)).count(),
        countedAt=now,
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


def _undelivered(counted_at: datetime):
    """Not delivered as counted at ``counted_at``. A lead with a push waiting,
    or whose deliveries changed after the count or shortly before it, is
    neither counted nor deleted: the next count shows it."""
    moment = counted_at - SETTLE
    return and_(
        not_(_delivered()),
        not_(
            _has_delivery(
                or_(
                    LcDelivery.status == DELIVERY_PENDING,
                    LcDelivery.created_at > moment,
                    LcDelivery.changed_at > moment,
                )
            )
        ),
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
        undelivered += _old(db.query(LcLead.id), tenant_id, before).filter(_undelivered(now)).count()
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


def clean_batch(db: Session, tenant_id: str, before: datetime, now: datetime, which) -> Batch:
    """Clean one company's oldest leads received at or before ``before`` that
    match ``which``, at most ``BATCH_SIZE``, in one transaction."""
    picked = [
        lead_id
        for (lead_id,) in _old(db.query(LcLead.id), tenant_id, before)
        .filter(which)
        .order_by(LcLead.received_at.asc(), LcLead.id.asc())
        .limit(BATCH_SIZE)
        .with_for_update(skip_locked=True)
        .all()
    ]
    # Asked again now the leads are locked: a redelivery (it takes the same
    # lock) may have been saved after the query above began.
    rows = (
        db.query(LcLead.id, LcLead.source_id, LcLead.form_id, LcLead.platform, LcLead.received_at)
        .filter(LcLead.id.in_(picked), which)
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


def clean_undelivered(
    db: Session, tenant_id: str, counted_at: str, days_shown: int, *, now: Optional[datetime] = None
) -> int:
    """Delete the undelivered leads a person was warned about at ``counted_at``,
    when the setting was ``days_shown``. A lead that came due, or whose
    deliveries changed, after that warning is kept: it needs a new one.
    Refused when the clean-up was turned off meanwhile."""
    now = now or datetime.now(timezone.utc)
    try:
        warned = datetime.fromisoformat(counted_at.replace("Z", "+00:00"))
    except ValueError:
        warned = None
    if warned is None or warned.tzinfo is None or warned > now or days_shown < schemas.CLEAN_UP_MIN_DAYS:
        raise CleanUpError("Reload the page and try again.")
    deadline = time.monotonic() + PERSON_BUDGET_SECONDS
    which = _undelivered(warned)
    total = 0
    while True:
        days = _days(db, tenant_id)
        if days is None:
            so_far = f" Deleted {total} before that." if total else ""
            raise CleanUpError(f"Deleting old lead data is switched off.{so_far}")
        before = warned - timedelta(days=max(days, days_shown))
        batch = clean_batch(db, tenant_id, before, now, which)
        total += batch.leads
        if batch.picked < BATCH_SIZE:
            break
        if time.monotonic() >= deadline:
            if _old(db.query(LcLead.id), tenant_id, before).filter(which).first() is None:
                break
            raise CleanUpError(f"Deleted {total} so far. Press Delete again for the rest.")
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
                batch = clean_batch(db, tenant_id, now - timedelta(days=days), now, _delivered())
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
