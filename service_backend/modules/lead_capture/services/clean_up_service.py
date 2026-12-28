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
from typing import Dict, List, NamedTuple, Optional, Tuple

from celery.exceptions import SoftTimeLimitExceeded
from sqlalchemy import and_, not_, or_, select
from sqlalchemy.orm import Query, Session, joinedload

from app.models.module import MODULE_STATUS_ACTIVE, Module, TenantModule
from app.models.tenant import Tenant
from app.secrets import encrypt_secret

from .. import schemas
from ..models import (
    DELIVERY_SUCCESS,
    PLATFORM_GOOGLE,
    LcCleanUpEvent,
    LcDelivery,
    LcJobRun,
    LcLead,
    LcSettings,
)
from . import form_service, source_service

logger = logging.getLogger(__name__)

DEFAULT_DAYS = 90
BATCH_SIZE = 1000
# Below the worker's 300 s soft limit; the task queues itself again when more is due.
RUN_BUDGET_SECONDS = 200
# A person waits for a Run now; what is left goes on in the background.
RUN_NOW_BUDGET_SECONDS = 10
MODULE_NAME = "lead_capture"
JOB = "clean-up"
SCHEDULE = "Every day at 19:20 UTC"  # the beat entry ``lead-capture-clean-up``
FAILED = "The clean-up stopped with an error. It tries again in the next daily run."


class CleanUpError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code, self.code, self.message = status_code, code, message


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


def _label(enabled: bool, days: int) -> str:
    return f"{'On' if enabled else 'Off'}, {days} days"


def save_setting(
    db: Session, tenant_id: str, *, enabled: bool, days: int, user_id: Optional[str], on_behalf_of: Optional[str] = None
) -> None:
    row = db.get(LcSettings, tenant_id, with_for_update=True)
    if row is None:
        row = LcSettings(tenant_id=tenant_id, clean_up_enabled=False, clean_up_days=DEFAULT_DAYS)
        db.add(row)
    was_on, was_days = row.clean_up_enabled, row.clean_up_days
    if (was_on, was_days) != (enabled, days):
        action = "Days changed" if was_on == enabled else "Turned on" if enabled else "Turned off"
        _record(db, tenant_id, action, user_id, on_behalf_of, _label(was_on, was_days), _label(enabled, days))
    row.clean_up_enabled, row.clean_up_days, row.updated_by = enabled, days, user_id
    db.commit()


# -- history -------------------------------------------------------------------


def _record(
    db: Session,
    tenant_id: str,
    action: str,
    user_id: Optional[str],
    on_behalf_of: Optional[str],
    before: Optional[str],
    after: str,
) -> LcCleanUpEvent:
    """No commit: the change it records owns the transaction."""
    row = LcCleanUpEvent(
        tenant_id=tenant_id,
        action=action,
        actor_id=user_id,
        on_behalf_of_id=on_behalf_of if on_behalf_of != user_id else None,
        from_value=before,
        to_value=after,
        created_at=datetime.now(timezone.utc),
    )
    db.add(row)
    return row


def history(db: Session, tenant_id: str, limit: int = 500) -> schemas.CleanUpEventList:
    rows = (
        db.query(LcCleanUpEvent)
        .filter(LcCleanUpEvent.tenant_id == tenant_id)
        .order_by(LcCleanUpEvent.created_at.desc(), LcCleanUpEvent.id.desc())
        .limit(limit)
        .all()
    )
    ids = {user_id for row in rows for user_id in (row.actor_id, row.on_behalf_of_id) if user_id}
    names = source_service.user_names(db, tenant_id, ids)
    return schemas.CleanUpEventList(
        data=[
            schemas.CleanUpEventItem(
                id=row.id,
                at=row.created_at,
                who=names.get(row.actor_id or "", "Removed user"),
                onBehalfOf=names.get(row.on_behalf_of_id, "Removed user") if row.on_behalf_of_id else None,
                action=row.action,
                **{"from": row.from_value, "to": row.to_value},
            )
            for row in rows
        ]
    )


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
    companies: Dict[int, List[str]] = {}
    for tenant_id, days in _tenants(db):
        companies.setdefault(days, []).append(tenant_id)
    if not companies:
        return CleanUpCount(0, 0, 0)
    old = and_(
        LcLead.purged_at.is_(None),
        or_(
            *(
                and_(LcLead.tenant_id.in_(tenant_ids), LcLead.received_at <= now - timedelta(days=days))
                for days, tenant_ids in companies.items()
            )
        ),
    )
    return CleanUpCount(
        leads=db.query(LcLead.id).filter(old, _delivered()).count(),
        deliveries=db.query(LcDelivery.id)
        .filter(LcDelivery.lead_id.in_(select(LcLead.id).where(old, _delivered())))
        .count(),
        undelivered=db.query(LcLead.id).filter(old, not_(_delivered())).count(),
    )


def _tenants(db: Session, only: Optional[str] = None) -> List[Tuple[str, int]]:
    """The companies to clean with their days (``only`` = at most that one).
    Lead Capture deactivated, or the company suspended: its data is kept."""
    query = (
        db.query(Tenant, LcSettings.clean_up_days)
        .join(LcSettings, LcSettings.tenant_id == Tenant.id)
        .join(TenantModule, TenantModule.tenant_id == Tenant.id)
        .join(Module, Module.id == TenantModule.module_id)
        .filter(
            LcSettings.clean_up_enabled.is_(True),
            Module.name == MODULE_NAME,
            TenantModule.status == MODULE_STATUS_ACTIVE,
        )
        .options(joinedload(Tenant.status))
        .order_by(Tenant.id)
    )
    if only is not None:
        query = query.filter(Tenant.id == only)
    return [(tenant.id, days) for tenant, days in query.all() if tenant.signin_allowed]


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
    for source in source_service.locked_sources(db, {source_id for source_id, _ in newest}):
        kept = dict((source.config_json or {}).get(form_service.FORM_QUESTIONS_KEY) or {})
        for (row_source, form_id), row in newest.items():
            questions = form_service.google_lead_questions(raws.get(row.id)) if row_source == source.id else []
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


def _clean_company(db: Session, tenant_id: str, now: datetime, deadline: float) -> CleanUpResult:
    """One company, batch after batch, until none is due or the deadline
    passed. An error ends this company only; its last run and error are kept."""
    leads = deliveries = 0
    more = False
    try:
        while not more:
            # rule-ok: BD3 each batch of at most 1,000 is its own transaction, and switching off stops the next one
            days = _days(db, tenant_id)
            if days is None:
                break
            batch = clean_batch(db, tenant_id, now - timedelta(days=days), now)
            leads += batch.leads
            deliveries += batch.deliveries
            if batch.picked < BATCH_SIZE:
                break
            more = batch.leads > 0 and time.monotonic() >= deadline
    except SoftTimeLimitExceeded:
        db.rollback()
        _stamp(db, tenant_id, FAILED)
        raise
    except Exception as exc:  # noqa: BLE001 - type only: a database error's text can hold row values
        db.rollback()
        logger.error("lead clean-up failed for one company (%s)", type(exc).__name__)
        _stamp(db, tenant_id, FAILED)
        return CleanUpResult(leads, deliveries, False, 1)
    _stamp(db, tenant_id, None)
    return CleanUpResult(leads, deliveries, more, 0)


def run_due(
    db: Session,
    *,
    now: Optional[datetime] = None,
    tenant_id: Optional[str] = None,
    budget: Optional[float] = None,
) -> CleanUpResult:
    """Clean every company that turned it on (``tenant_id`` = only that one),
    until none is due or the time budget is used."""
    now = now or datetime.now(timezone.utc)
    deadline = time.monotonic() + (RUN_BUDGET_SECONDS if budget is None else budget)
    leads = deliveries = failed = 0
    more = False
    for company, _ in _tenants(db, tenant_id):
        # rule-ok: BD3 one company's error must never stop the others
        result = _clean_company(db, company, now, deadline)
        leads += result.leads
        deliveries += result.deliveries
        failed += result.failed
        more = result.more
        if more:
            break
    logger.info("lead clean-up: %s leads and %s deliveries cleaned, %s companies failed", leads, deliveries, failed)
    return CleanUpResult(leads, deliveries, more, failed)


# -- scheduled tasks list ------------------------------------------------------


def _stamp(db: Session, tenant_id: str, error: Optional[str]) -> None:
    """Keep the last run. A problem here never fails the run itself."""
    try:
        row = db.get(LcJobRun, (tenant_id, JOB))
        if row is None:
            row = LcJobRun(tenant_id=tenant_id, job=JOB)
            db.add(row)
        row.last_run_at, row.last_error = datetime.now(timezone.utc), error
        db.commit()
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        logger.error("lead clean-up: last run not saved (%s)", type(exc).__name__)


def list_tasks(db: Session, tenant_id: str) -> List[schemas.ScheduledTask]:
    row = db.get(LcJobRun, (tenant_id, JOB), populate_existing=True)
    enabled = _days(db, tenant_id) is not None
    return [
        schemas.ScheduledTask(
            key=JOB,
            name="Clean-up of old lead data",
            schedule=SCHEDULE if enabled else "Off",
            lastRunAt=row.last_run_at if row else None,
            lastError=row.last_error if row else None,
            canRun=enabled,
        )
    ]


def run_now(db: Session, tenant_id: str, job: str, *, user_id: Optional[str], on_behalf_of: Optional[str]) -> None:
    """A person's run of this company's clean-up; the same leads as the daily run."""
    if job != JOB:
        raise CleanUpError(404, "task_not_found", "This task does not exist.")
    if _days(db, tenant_id) is None:
        raise CleanUpError(409, "clean_up_off", "Turn on the setting first.")
    # Saved before anything is deleted, so a run cut off half-way still shows who started it.
    row = _record(db, tenant_id, "Run now", user_id, on_behalf_of, None, "Started")
    db.commit()
    result = run_due(db, tenant_id=tenant_id, budget=RUN_NOW_BUDGET_SECONDS)
    counted = f"{result.leads} {'lead' if result.leads == 1 else 'leads'} deleted"
    row.to_value = f"{counted}, more to go" if result.more else counted
    db.commit()
    if result.more:
        _enqueue_rest(tenant_id)


def _enqueue_rest(tenant_id: str) -> None:
    """The rest of a big Run now, in the background. Never raises: leads are
    already deleted, and the daily run is the backstop."""
    try:
        from app.workflow_engine.worker import lead_capture_clean_up_due

        lead_capture_clean_up_due.apply_async(kwargs={"tenant_id": tenant_id})
    except Exception as exc:  # noqa: BLE001 - type only: a queue error's text can hold its address
        logger.error("lead clean-up: the rest of a run was not queued (%s)", type(exc).__name__)
