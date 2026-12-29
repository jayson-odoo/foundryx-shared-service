"""The AutoCount ETL beat sweep (plan 22 S3, AC-22-13/14).

ONE indexed query selects every ACTIVE ``sql_db`` task whose next incremental
or reconcile time is due; each is then claimed (a guarded ``UPDATE`` so two
beats ticking the same task never both enqueue), overlap-guarded (a run still
in flight → a ``skipped`` run-history row, no job queued; a skipped
RECONCILE slot is deferred, not consumed - it stays due and runs on the first
tick after the in-flight run ends), and enqueued
through the SAME ``autocount_sync`` background job the manual "Run now" button
uses - ``mode='incremental'`` or ``'reconcile'`` (reconcile wins when both are
due).

**The sweep itself does NO extraction** - it selects, claims, guards and
enqueues; ``run_autocount_sync`` (``sync.py``) does the actual work, exactly
as it does for a manual run. **Per-task failure isolation**: one bad task's
exception never stops the sweep or corrupts a sibling task's row (mirrors
``app/workflow_engine/scheduler.reevaluate_time_based``).

**Timezone note.** A "Daily at HH:MM" reconcile is read in the task's own
``source_config.reconcileTimezone`` (SS-SO-FAST-QUEUE, owner 8 Nov: new tasks
are written Asia/Kuala_Lumpur so the admin sees MYT; a task saved before the
key existed has none and keeps its historical UTC reading). Resolved by the
SAME pure function at activate/resume (``EtlService.next_run_times``) and here
at the sweep, called fresh against ``now`` so drift never compounds.
"""
from __future__ import annotations

import contextvars
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.db_errors import stored_error_text
from app.jobs.service import JobService
from app.models.background_job import JOB_PENDING, JOB_RUNNING
from app.models.module import MODULE_STATUS_ACTIVE, Module, TenantModule
from app.models.status import Status
from app.models.tenant import Tenant

from .models import (
    DELIVERY_MODE_PUSH,
    ETL_STATUS_ACTIVE,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_RECONCILE,
    RUN_MODE_SKIPPED,
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_SQL_DB,
    AcEntityConfig,
    AcSyncRun,
)
from .repositories import SyncJobRepository, SyncRunRepository, WatermarkRepository
from .services.etl_service import EtlService, in_quiet_hours, quiet_hours_end
from .bootstrap import MODULE_NAME as AUTOCOUNT_MODULE_NAME
from . import office_hours, repush_progress
from .canonical.masters import ENTITY_STOCK_BALANCE

logger = logging.getLogger("foundryx.autocount")

# How often a re-push's lost full read is tried again between the daily ones.
FULL_READ_TRIES = 2
FULL_READ_RETRY_WINDOW = timedelta(hours=1)

# The run-history ``skip_reason`` of a reconcile deferred by the overlap guard
# (SS-RECONCILE-SKIP-FIX) - also the prefix the one-row-per-slot dedupe reads.
RECONCILE_DEFERRED_REASON = (
    "A run for this task was still in progress when the reconcile schedule "
    "fired; the reconcile stays due and is retried on the first tick after "
    "that run ends."
)

# S3 review SHOULD-FIX 3: a job wedged in ``running``/``pending`` forever (a
# crashed worker that never reached a terminal status) makes the overlap
# guard fire on EVERY tick - 1440 skip rows/day and no signal an operator can
# act on. Past this age the tick is treated as STALE rather than merely
# in-flight: bounded, one-time, visible.
def _orphan_after() -> timedelta:
    from app.config import settings

    return timedelta(minutes=settings.background_job_orphan_after_minutes)


# sprint-5/11 S2 (incident 2026-09-21) - sibling threshold to ``_orphan_after``
# for a PENDING job whose Celery message was itself lost (never became
# RUNNING, so it has no heartbeat/started_at to judge liveness by).
def _undispatched_after() -> timedelta:
    from app.config import settings

    return timedelta(minutes=settings.background_job_undispatched_after_minutes)


def active_tenant_service_join(query, tenant_id_column):
    """sprint-5/14 (D14) - the SAME canonical tenant-lifecycle + module-active
    predicate ``sweep_etl_tasks`` established (S3 review BLOCKER 3),
    extracted so ``doc_feed.scheduler.sweep_doc_feeds`` can share it
    byte-for-byte rather than cloning the four-way join a second time.
    ``sweep_etl_tasks``'s own behaviour is unchanged - it now calls this
    helper instead of inlining the same joins."""
    return (
        query
        .join(Tenant, Tenant.id == tenant_id_column)
        .join(Status, Status.id == Tenant.status_id)
        .join(
            TenantModule,
            and_(
                TenantModule.tenant_id == tenant_id_column,
                TenantModule.status == MODULE_STATUS_ACTIVE,
            ),
        )
        .join(
            Module,
            and_(
                Module.id == TenantModule.module_id,
                Module.name == AUTOCOUNT_MODULE_NAME,
            ),
        )
        .filter(Status.blocks_access.is_(False), Status.is_archived.is_(False))
    )


def sweep_order_key(entity_type: str) -> int:
    """Plan 32 (D11) - the enqueue order of one tick's due tasks: credit and
    debit notes after every other entity (so after invoices and cash sales);
    every other entity keeps its relative order (a stable sort on 0).
    Plan 37 (D5) - item classes first, so they reach the CRM before the
    brands and products that name them (the CRM adopts by code either way).
    Plan 60 - payment terms next, so they reach the CRM before the customers
    whose ``payment_terms_code`` names them (the CRM matches by code at
    quotation time, so correctness never depends on it).
    SS-AR-KNOCKOFFS - the knock-off record last, after the credit and debit
    notes, so every billing document it names reaches the CRM first (the CRM
    skips a knock-off whose document it does not hold yet).
    AR-DOCS-FEED-SS - the receivable documents last too: the CRM stores one
    whose paid document it does not hold, but warns. SS-RECEIVABLE-FEED - the
    accounts with them, so new customers go first."""
    from .canonical.documents import (
        ENTITY_AR_DOCUMENTS,
        ENTITY_AR_KNOCKOFFS,
        ENTITY_CREDIT_NOTE,
        ENTITY_DEBIT_NOTE,
        ENTITY_RECEIVABLE_ACCOUNTS,
    )
    from .canonical.masters import ENTITY_ITEM_CLASS, ENTITY_PAYMENT_TERM

    if entity_type == ENTITY_ITEM_CLASS:
        return -2
    if entity_type == ENTITY_PAYMENT_TERM:
        return -1
    if entity_type in (ENTITY_AR_KNOCKOFFS, ENTITY_AR_DOCUMENTS, ENTITY_RECEIVABLE_ACCOUNTS):
        return 2
    return 1 if entity_type in (ENTITY_CREDIT_NOTE, ENTITY_DEBIT_NOTE) else 0


def sweep_etl_tasks(
    db: Session, *, now: Optional[datetime] = None, run_alerts: bool = True
) -> Dict[str, int]:
    """The beat tick body. Returns ``{fired, skipped, failed}`` - a plain dict
    so the Celery task can hand it straight back as the task result."""
    now = now or datetime.now(timezone.utc)
    _SWEEP_READ_BUDGET.set(office_hours.ReadBudget(office_hours.SWEEP_MAX_READS))
    #     !!  A DEACTIVATED SERVICE / SUSPENDED TENANT MUST NEVER BE SWEPT.  !!
    # (S3 review BLOCKER 3.) After a tenant deactivates the autocount Service
    # (``tenant_modules`` INACTIVE - data kept, routes 403) or the tenant
    # itself is suspended/archived, an unguarded sweep keeps extracting their
    # production DB and pushing deletes with nobody able to see or stop it.
    # The join is the SAME canonical lifecycle predicate the platform uses
    # everywhere else (``Tenant.signin_allowed`` - not blocked, not archived)
    # plus the module-active check (mirrors ``active_modules``), done ONE
    # indexed join here rather than N+1 per-row checks in ``_sweep_one``.
    due = (
        active_tenant_service_join(db.query(AcEntityConfig), AcEntityConfig.tenant_id)
        .filter(
            AcEntityConfig.etl_status == ETL_STATUS_ACTIVE,
            AcEntityConfig.source_impl.in_(
                (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
            ),
            # sprint-5/10 (AC-10-13) - a ``pull`` task never runs on the
            # sweep at all: it is extracted on a consumer/operator request,
            # never on a schedule.
            AcEntityConfig.delivery_mode == DELIVERY_MODE_PUSH,
            or_(
                and_(
                    AcEntityConfig.next_incremental_at.isnot(None),
                    AcEntityConfig.next_incremental_at <= now,
                ),
                and_(
                    AcEntityConfig.next_reconcile_at.isnot(None),
                    AcEntityConfig.next_reconcile_at <= now,
                ),
            ),
        )
        .all()
    )
    fired = skipped = failed = 0
    # Plan 32 (D11) - within one tick, invoices and cash sales are enqueued
    # before credit and debit notes (contract 12: IV/CS before CN/DN). Best
    # effort only: the jobs run independently, and the CRM fills a note's
    # link when its invoice lands later, so the order is never load-bearing.
    due.sort(key=lambda config: sweep_order_key(config.entity_type))
    for config in due:
        try:
            outcome = _sweep_one(db, config, now=now)
        except Exception:  # noqa: BLE001 - one bad task never stops the sweep
            logger.exception(
                "autocount ETL sweep failed for task %s/%s/%s",
                config.tenant_id, config.company_id, config.entity_type,
            )
            db.rollback()
            failed += 1
            continue
        if outcome == "fired":
            fired += 1
        elif outcome == "skipped":
            skipped += 1
    # Plan 33 - the failure-alert check rides the same tick; its own crash
    # never changes what the sweep reports or whether the next tick enqueues.
    # SS-SO-FAST-QUEUE - the beat task passes ``run_alerts=alert_pass_due()``
    # so the pass runs at most once per wall-clock minute (the beat now ticks
    # every 15 s; the pass loads every task, a minute is its resolution).
    if not run_alerts:
        return {"fired": fired, "skipped": skipped, "failed": failed}
    try:
        from .alerts import evaluate_integration_alerts

        evaluate_integration_alerts(db, now=now)
    except Exception:  # noqa: BLE001 - alerting must never break the sweep
        logger.exception("autocount failure-alert check failed")
        db.rollback()
    return {"fired": fired, "skipped": skipped, "failed": failed}


# The wall-clock minute the failure-alert pass last ran in, per process. A
# prefork worker child keeps its own, so with N children the pass runs at
# most N times a minute - bounded, and each pass is idempotent.
_last_alert_bucket: Optional[int] = None


def alert_pass_due(now: datetime) -> bool:
    global _last_alert_bucket
    bucket = int(now.timestamp()) // 60
    if _last_alert_bucket == bucket:
        return False
    _last_alert_bucket = bucket
    return True


def _is_sub_minute(config: AcEntityConfig) -> bool:
    from app.config import settings

    source_config = config.source_config or {}
    return (
        bool(source_config.get("incrementalSeconds"))
        and bool(source_config.get("watermarkColumn"))
        and bool((settings.autocount_docs_queue or "").strip())
    )


# Shared prefix of both incremental skip reasons (queued / still running), so
# the sub-minute dedupe finds either.
INCREMENTAL_SKIP_PREFIXES = ("The previous run for this task was queued", "A run for this task was still in progress when the incremental")


def _sweep_one(db: Session, config: AcEntityConfig, *, now: datetime) -> str:
    """One due task's tick. Returns ``"fired" | "skipped" | "quiet" |
    "not_due"`` (``quiet`` = an incremental parked by the task's off hours,
    SS-QUIET-HOURS; ``not_due`` only if a sibling beat won the claim first)."""
    from .sync import AUTOCOUNT_SYNC

    due_incremental = (
        config.next_incremental_at is not None and config.next_incremental_at <= now
    )
    due_reconcile = (
        config.next_reconcile_at is not None and config.next_reconcile_at <= now
    )
    if not due_incremental and not due_reconcile:
        return "not_due"

    # Reconcile wins when both are due (plan §2.6) - the recorded MODE on the
    # job/run; the mechanics for a no-watermark task are the same diff either
    # way (AC-22-12 item 6), the source decides that on its own.
    mode = RUN_MODE_RECONCILE if due_reconcile else RUN_MODE_INCREMENTAL

    #     !!  AN OPEN PASS WINS OVER WHICHEVER SCHEDULE HAPPENED TO FIRE (F3,
    #         review round 2).  !!
    # A paged pass (plan sprint-5/03) can span several ticks (D3). If it is
    # still open when a DIFFERENT schedule fires - e.g. only the incremental
    # cadence is due while a reconcile pass is mid-flight, because the sweep's
    # own claim already re-armed ``next_reconcile_at`` into the future - the
    # tick must continue THAT pass, not silently start a plain incremental
    # one under a mismatched mode (which ``PageCursor.from_watermark_row``
    # would refuse to resume, wasting the tick and leaving the real pass
    # exactly where it was). The open pass's own ``kind`` always wins,
    # regardless of which schedule field was actually due this tick.
    watermark = WatermarkRepository(db).get(
        config.tenant_id, config.company_id, config.entity_type
    )
    pass_open = False
    if watermark is not None and isinstance(watermark.cursor_json, dict):
        pass_state = watermark.cursor_json.get("pass")
        if isinstance(pass_state, dict) and not pass_state.get("complete", False):
            pass_open = True
            open_kind = pass_state.get("kind")
            #     !!  A SCHEDULER TICK NEVER RECORDS mode='manual' (NIT,
            #         review round 3).  !!
            # A manual "Run now" can itself open an incomplete pass (an
            # operator-triggered initial load truncated by the budget) - the
            # scheduler continuing it must still record a SCHEDULE-driven
            # mode on the job/run, never the operator's own ``manual``
            # verbatim (a scheduler-fired job claiming to be "manual" is a
            # contradiction in terms and would misreport how the run
            # started). Falls back to incremental, the shorter/default
            # cadence - reconcile only ever opens its OWN kind, so this only
            # ever fires for a continued manual pass.
            if open_kind in (RUN_MODE_INCREMENTAL, RUN_MODE_RECONCILE):
                mode = open_kind
            elif open_kind:
                mode = RUN_MODE_INCREMENTAL

    #     !!  OFF HOURS: NO SCHEDULED INCREMENTAL, NO AUTOCOUNT QUERY
    #         (SS-QUIET-HOURS, owner 9 Nov).  !!
    # Inside the task's off-hours window an incremental tick (also the
    # continuation of an open incremental pass) queues nothing and writes no
    # skip row - a 15 s task would otherwise log ~2,000 rows a night for a
    # deliberate pause. ``next_incremental_at`` is parked at the window end;
    # that first tick runs a normal incremental from the stored watermark, so
    # every change made overnight lands in one catch-up run. A due reconcile
    # is never parked: it runs on its own time (inside the window too) and
    # an open incremental pass continues ahead of it. Activate/resume/a truncated pass may arm
    # ``next_incremental_at = now`` inside the window; this is where that is
    # caught. Manual Run now never comes through the sweep.
    # Review should-fix: a DUE RECONCILE is never parked. If an incremental
    # pass is still open (the F3 override above made the mode incremental),
    # that pass continues so the reconcile right behind it runs in the night
    # too, instead of the whole lot landing on AutoCount at 07:00.
    source_config = config.source_config or {}
    if (
        mode == RUN_MODE_INCREMENTAL
        and not due_reconcile
        and in_quiet_hours(source_config, now)
    ):
        if due_incremental:
            db.query(AcEntityConfig).filter(
                AcEntityConfig.id == config.id,
                AcEntityConfig.etl_status == ETL_STATUS_ACTIVE,
                AcEntityConfig.next_incremental_at <= now,
            ).update(
                {AcEntityConfig.next_incremental_at: quiet_hours_end(source_config, now)},
                synchronize_session=False,
            )
            db.commit()
        return "quiet"

    #     !!  OUTSIDE SORENTO CRM'S OFFICE HOURS (AUTOCOUNT-LOAD-STRATEGY,
    #         owner 27 Nov).  !!
    # Open-REST tasks only (each run is a full walk of AutoCount): the stock
    # balance runs at most hourly, every other list waits for the next
    # office-hours start. A due reconcile (the nightly full run) is never
    # held back. No readable calendar = every hour is office hours.
    closed_until = None
    if (
        mode == RUN_MODE_INCREMENTAL
        and not due_reconcile
        and config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
    ):
        closed_until = _outside_office_hours(db, config, now)
    if closed_until is not None and config.entity_type != ENTITY_STOCK_BALANCE:
        if due_incremental:
            db.query(AcEntityConfig).filter(
                AcEntityConfig.id == config.id,
                AcEntityConfig.etl_status == ETL_STATUS_ACTIVE,
                AcEntityConfig.next_incremental_at <= now,
            ).update(
                {AcEntityConfig.next_incremental_at: closed_until},
                synchronize_session=False,
            )
            db.commit()
        return "quiet"

    #     !!  A RE-PUSH WHOSE FULL READ WAS LOST READS AGAIN (SS-REPUSH-ALL).  !!
    # The read failed, its worker was killed before the first page, or "Run
    # now" replaced it: this ordinary tick takes it over instead of leaving it
    # to the next daily one. Never twice in a row, and not when two failed
    # within the hour, so a full read that keeps failing neither holds back new
    # changes nor loads AutoCount all day. No tick comes earlier for it.
    if (
        mode == RUN_MODE_INCREMENTAL
        and not pass_open
        and watermark is not None
        and repush_progress.is_reading(watermark.cursor_json)
        and SyncRunRepository(db).last_mode(
            config.tenant_id, config.company_id, config.entity_type
        ) != RUN_MODE_RECONCILE
        and SyncRunRepository(db).count_failed_since(
            config.tenant_id, config.company_id, config.entity_type,
            mode=RUN_MODE_RECONCILE, since=now - FULL_READ_RETRY_WINDOW,
        ) < FULL_READ_TRIES
    ):
        mode = RUN_MODE_RECONCILE

    next_incremental, next_reconcile = EtlService.next_run_times(
        source_config, now=now
    )
    if closed_until is not None and next_incremental is not None:
        # Hourly at most, but never past the next office-hours start.
        next_incremental = min(
            max(next_incremental, now + timedelta(minutes=office_hours.OFF_HOURS_STOCK_MINUTES)),
            max(next_incremental, closed_until),
        )
    # The reconcile slot exactly as it stood before this tick's claim - a
    # tick that ends up NOT running a reconcile puts it back (see
    # ``_keep_reconcile_due``).
    reconcile_slot = config.next_reconcile_at

    # Guarded claim - two beat processes ticking the same task must not both
    # enqueue (mirrors `run_due_workflows`'s claim-before-fire UPDATE). Only
    # the field(s) that were actually due are bumped; the other's due time is
    # left untouched even though `next_run_times` freshly computed a value for
    # it too (both halves are independent pure functions of `now`, so
    # discarding the one that was not due is harmless).
    updates: Dict[Any, Any] = {}
    conditions = []
    if due_incremental:
        updates[AcEntityConfig.next_incremental_at] = next_incremental
        conditions.append(AcEntityConfig.next_incremental_at <= now)
    if due_reconcile:
        updates[AcEntityConfig.next_reconcile_at] = next_reconcile
        conditions.append(AcEntityConfig.next_reconcile_at <= now)
    claimed = (
        db.query(AcEntityConfig)
        .filter(
            AcEntityConfig.id == config.id,
            # N3: re-assert ACTIVE on the claim itself, not just the earlier
            # ``due`` SELECT - the task may have been paused/deactivated in
            # the gap between the two.
            AcEntityConfig.etl_status == ETL_STATUS_ACTIVE,
            or_(*conditions),
        )
        .update(updates, synchronize_session=False)
    )
    if not claimed:
        db.rollback()
        return "not_due"
    db.commit()

    tenant_id, company_id, entity_type = (
        config.tenant_id, config.company_id, config.entity_type
    )

    # Overlap guard (AC-22-14) - a still-executing run for this (company,
    # entity) means this tick is skipped, not queued behind it.
    in_flight = SyncJobRepository(db).first_unfinished(
        tenant_id, AUTOCOUNT_SYNC, company_id, entity_type
    )
    if in_flight is not None:
        # Liveness, not age (fix/job-lease-orphan-sweep): a RUNNING job whose worker
        # has not heart-beaten (legacy/pre-checkpoint: not started) for
        # ``background_job_orphan_after_minutes`` is ORPHANED - a deploy
        # drain or a crash left ``running`` behind (prod 2026-09-07, PO sync).
        # Sweep exactly THAT job (failed + its run row closed through the
        # module hook) and carry on with this tick as if nothing were in
        # flight, instead of the old 60-minute JOB_STUCK pause that only a
        # human with SQL could lift. A FRESH in-flight job still skips the
        # tick below (overlap guard, AC-22-14).
        # Only a RUNNING job is judged here - a PENDING one is the sibling
        # branch below's business (a job cannot be both "never dispatched"
        # and "started"). And the tick proceeds ONLY when the sweep actually
        # failed that job (== 1): a job that beat again in between, or that
        # another process already swept, is not ours to run over.
        last_alive = in_flight.heartbeat_at or in_flight.started_at or in_flight.created_at
        stale = last_alive is not None and (now - last_alive) > _orphan_after()
        if (
            in_flight.status == JOB_RUNNING
            and stale
            and JobService(db).fail_orphaned_running_jobs(
                older_than=_orphan_after(), now=now, job_id=in_flight.id
            ) == 1
        ):
            logger.warning(
                "autocount scheduler swept orphaned job %s for %s/%s; proceeding with the tick",
                in_flight.id, company_id, entity_type,
            )
            in_flight = None
    if in_flight is not None:
        # sprint-5/11 S2 (incident 2026-09-21) - a sibling branch to the
        # RUNNING one above: a PENDING job (``started_at`` NULL) whose
        # Celery message was itself lost never becomes RUNNING at all, so it
        # never trips the orphan branch above and would otherwise sit
        # skipped forever (a deploy restarted the worker mid-``pending``,
        # the message never arrived, and every tick afterwards wrote a
        # skip row - "A run for this task was still in progress" - until the
        # owner reset the row by hand in SQL, 8+ hours later). Sweep exactly
        # THAT job once it is stale past
        # ``background_job_undispatched_after_minutes`` and carry on with
        # this tick as if nothing were in flight, one-for-one with the
        # RUNNING branch. A job that is merely PENDING and fresh - queued,
        # not lost - is left untouched; the tick below still skips for it
        # exactly as it does today (AC-11-54).
        undispatched_stale = (
            in_flight.created_at is not None
            and (now - in_flight.created_at) > _undispatched_after()
        )
        if (
            in_flight.status == JOB_PENDING
            and in_flight.started_at is None
            and undispatched_stale
            and JobService(db).fail_undispatched_pending_jobs(
                older_than=_undispatched_after(), now=now, job_id=in_flight.id
            ) == 1
        ):
            logger.warning(
                "autocount scheduler swept undispatched job %s for %s/%s; proceeding with the tick",
                in_flight.id, company_id, entity_type,
            )
            in_flight = None
    if in_flight is not None:
        runs = SyncRunRepository(db)
        if due_reconcile:
            #     !!  A SKIPPED RECONCILE IS DEFERRED, NEVER CONSUMED
            #         (SS-RECONCILE-SKIP-FIX, prod 27 Oct).  !!
            # The claim above already re-armed ``next_reconcile_at`` to the
            # NEXT day; leaving it there lost the whole day's reconcile (and
            # with it every line-only change the incremental cannot see).
            # Put the slot back so it stays due: every following tick meets
            # this same guard until the in-flight run ends, then the first
            # tick after that claims and runs the reconcile exactly once.
            _keep_reconcile_due(db, config.id, armed=next_reconcile, slot=reconcile_slot)
            # One skip row per deferred slot, not one per minute while the
            # run is in flight - unless the incremental cadence was ALSO due,
            # which has always written its own row per cadence.
            write_row = due_incremental or not runs.has_skip_since(
                tenant_id, company_id, entity_type,
                since=reconcile_slot, reason_prefix=RECONCILE_DEFERRED_REASON,
            )
            reason = RECONCILE_DEFERRED_REASON
        else:
            reason = _incremental_skip_reason(in_flight, now=now)
            # SS-SO-FAST-QUEUE - a 15-30 s task meets a 5-13 s run often;
            # one skip row per in-flight JOB, not one per tick (else ~5k
            # noise rows/day per task).
            # Per prefix (review): a job that goes from queued to running
            # (and then maybe hangs) writes one more row at that switch.
            prefix = next(
                (p for p in INCREMENTAL_SKIP_PREFIXES if reason.startswith(p)), reason
            )
            write_row = not (
                _is_sub_minute(config)
                and in_flight.created_at is not None
                and runs.has_skip_since(
                    tenant_id, company_id, entity_type,
                    since=in_flight.created_at, reason_prefix=prefix,
                )
            )
        if write_row:
            runs.add(
                AcSyncRun(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    job_id=None,
                    mode=RUN_MODE_SKIPPED,
                    skip_reason=reason,
                    started_at=now,
                    finished_at=now,
                    duration_ms=0,
                )
            )
        db.commit()
        return "skipped"

    _refill_empty_line_check(db, config)

    payload: Dict[str, Any] = {"companyId": company_id, "entityType": entity_type, "mode": mode}
    # SS-SO-FAST-QUEUE (review) - only a SHORT incremental may ride the docs
    # queue: a plain incremental of a task that has completed a run before
    # and has no open paged pass. A continued initial load (an open pass,
    # even under mode=incremental) or a first tick with no watermark yet can
    # run up to the 600 s budget and would fill the docs worker's slots.
    if mode == RUN_MODE_INCREMENTAL and _is_short_incremental(watermark):
        payload["fastLane"] = True

    try:
        JobService(db).create_and_enqueue(
            type=AUTOCOUNT_SYNC,
            tenant_id=tenant_id,
            payload=payload,
        )
    except Exception as exc:  # noqa: BLE001
        if due_reconcile and mode != RUN_MODE_RECONCILE:
            # The open-pass deferral below must not be lost to a failed
            # enqueue either (nothing was queued, so no overlap risk).
            db.rollback()
            _keep_reconcile_due(db, config.id, armed=next_reconcile, slot=reconcile_slot)
            db.commit()
        # S4 review SHOULD-FIX 4: the claim above already COMMITTED (the due
        # time already advanced), so a failure here is a genuinely LOST tick,
        # not a retried one - invisible unless it is stamped somewhere an
        # operator looks. Write it on a FRESH session bound to the same
        # connection: `db` may be left dirty by the failed flush, and the
        # caller's own `db.rollback()` on this re-raise would silently wipe
        # an error message set on `db` itself before it could be read back.
        logger.warning("scheduled run could not be enqueued", exc_info=exc)
        fresh = Session(bind=db.get_bind())
        try:
            fresh_config = (
                fresh.query(AcEntityConfig)
                .filter(AcEntityConfig.id == config.id)
                .first()
            )
            if fresh_config is not None:
                fresh_config.last_run_error = stored_error_text(
                    exc, "Scheduled run could not be enqueued"
                )[:4000]
                fresh_config.last_run_error_code = "ENQUEUE_FAILED"
                fresh.commit()
        finally:
            fresh.close()
        raise
    if due_reconcile and mode != RUN_MODE_RECONCILE:
        # An open non-reconcile pass won this tick's mode (F3 above), so the
        # reconcile that was due did not run - keep it due rather than lose
        # it to the claim's re-arm. Done AFTER the enqueue: the job now
        # exists, so a sibling beat that claims the slot meanwhile meets the
        # overlap guard instead of double-enqueueing.
        _keep_reconcile_due(db, config.id, armed=next_reconcile, slot=reconcile_slot)
        db.commit()
    return "fired"


# One ``office_hours.ReadBudget`` per sweep tick (security review S2): a slow
# CRM can delay the shared tick by at most SWEEP_MAX_READS x the timeout.
_SWEEP_READ_BUDGET: "contextvars.ContextVar[Optional[office_hours.ReadBudget]]" = contextvars.ContextVar(
    "autocount_sweep_read_budget", default=None,
)


def _outside_office_hours(db: Session, config: AcEntityConfig, now: datetime) -> Optional[datetime]:
    """The next office-hours start when ``now`` is outside Sorento CRM's
    office hours for this task's company, else ``None`` (also when the
    calendar cannot be read - never a reason to hold a sync back)."""
    try:
        from .repositories import CompanyRepository

        company = CompanyRepository(db).get(config.tenant_id, config.company_id)
        if company is None:
            return None
        read = office_hours.read_for_company(
            db, config.tenant_id, company, now=now, budget=_SWEEP_READ_BUDGET.get(),
        )
        if read.hours is None or read.hours.is_open(now):
            return None
        return read.hours.next_open(now)
    except Exception:  # noqa: BLE001 - the calendar is advisory, the sync is not
        logger.exception("office hours check failed for task %s", config.id)
        return None


def _is_short_incremental(watermark) -> bool:
    """A completed run exists (``last_success_at``) and no paged pass is open."""
    if watermark is None or watermark.last_success_at is None:
        return False
    cursor = watermark.cursor_json if isinstance(watermark.cursor_json, dict) else {}
    pass_state = cursor.get("pass")
    if isinstance(pass_state, dict) and not pass_state.get("complete", False):
        return False
    return True


def _incremental_skip_reason(in_flight, *, now: datetime) -> str:
    """SS-SO-FAST-QUEUE - say WHICH kind of in-flight job blocked the tick.

    A PENDING job never claimed by a worker is QUEUED, not running: the tick
    is skipped either way (one job per task, never a pile of duplicates
    behind a busy worker), but the run history must not call a job that is
    waiting for a worker "in progress" - that hid a 38% SO skip rate caused
    by queue wait, not by slow runs (prod 1-8 Nov)."""
    if in_flight.status == JOB_PENDING and in_flight.started_at is None:
        created = in_flight.created_at
        if created is not None and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        waited = (
            f" for {max(0, int((now - created).total_seconds()))} s"
            if created is not None else ""
        )
        return (
            f"The previous run for this task was queued{waited}, waiting for a "
            "worker, when the incremental schedule fired; this tick was skipped."
        )
    return (
        "A run for this task was still in progress when the incremental "
        "schedule fired; this tick was skipped."
    )


def _refill_empty_line_check(db: Session, config: AcEntityConfig) -> None:
    """SS-RECONCILE-SKIP-FIX (owner OK 27 Oct): a document task whose
    line-check query is empty gets it refilled from its preset right before
    the run is enqueued (the deploy-time refill covers the rest). A Python
    check first, so a task that has one costs no query. Never fails the tick:
    a refill problem is logged and the run goes ahead as before."""
    from .backfill import refill_empty_fingerprint_queries
    from .presets import DOCUMENT_PRESETS

    if config.entity_type not in DOCUMENT_PRESETS:
        return
    current = (config.source_config or {}).get("fingerprintQuery")
    if isinstance(current, str) and current.strip():
        return
    try:
        refill_empty_fingerprint_queries(db, config_ids=[config.id])
        db.commit()
    except Exception:  # noqa: BLE001 - a refill never blocks the run
        db.rollback()
        logger.exception("autocount line-check refill failed for task %s", config.id)


def _keep_reconcile_due(
    db: Session, config_id: str, *, armed: Optional[datetime], slot: Optional[datetime]
) -> None:
    """Undo this tick's re-arm of ``next_reconcile_at`` (back to ``slot``,
    still ``<= now`` so the next tick finds it due). Guarded on the value the
    claim wrote: if anything else re-armed the task since to a DIFFERENT value
    (an activate/resume with a changed schedule), that value wins. A re-arm
    that recomputes the very same slot is indistinguishable and gets the old
    slot back - at worst one extra reconcile, never a lost one."""
    if slot is None or armed is None:
        return
    db.query(AcEntityConfig).filter(
        AcEntityConfig.id == config_id,
        AcEntityConfig.next_reconcile_at == armed,
    ).update({AcEntityConfig.next_reconcile_at: slot}, synchronize_session=False)
