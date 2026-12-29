"""Workflow Celery app (plan sprint-2/08 D1) - reuses the Redis broker. The run
service enqueues ``run_workflow_task``; a worker executes node-by-node. Dev/E2E
set ``CELERY_TASK_ALWAYS_EAGER=true`` → inline, zero extra process.

    celery -A app.workflow_engine.worker worker --loglevel info
"""
import logging
from typing import Optional
from datetime import datetime, timezone

from celery import Celery
from celery.schedules import crontab
from celery.exceptions import SoftTimeLimitExceeded

from app.celery_results import CELERY_RESULT_SETTINGS
from app.config import settings
from app.lazy_registry import lazy_once
from app.ops_liveness import KNOWN_QUEUES

logger = logging.getLogger("foundryx.workflows")

# Request URLs (which can carry query secrets) must never reach INFO logs, whatever
# the root level becomes (same pin as app/main.py).
logging.getLogger("httpx").setLevel(logging.WARNING)

# Review round 1 (B2) - the stable sentence stamped on a run this app's
# `workflows.run_workflow` / `workflows.wake_serialized` tasks stop
# cooperatively at their own soft time limit (`settings.
# workflow_run_soft_time_limit_seconds`), mirroring `JobService.
# SOFT_TIME_LIMIT_ERROR`'s pattern: a clean, expected stop at a configured
# bound, not a crash, so it is worded distinctly from "Run crashed
# unexpectedly."
WORKFLOW_RUN_TIME_LIMIT_ERROR = (
    "Stopped: this run exceeded its soft time limit."
)


def _boot_module_nodes() -> None:
    from app.module_loader import boot_module_hooks

    boot_module_hooks()


_ensure_module_nodes = lazy_once(_boot_module_nodes)

celery_app = Celery(
    "workflows",
    broker=settings.redis_url,
    backend=settings.redis_url,
)

# Module schema drift guard (issue #89): a worker/beat process refuses to start
# when a module's database schema is BEHIND this code (fires on worker_init /
# beat_init only - never when the API merely imports this module to enqueue).
from app.module_platform.drift_guard import install_celery_drift_guard  # noqa: E402

install_celery_drift_guard()
celery_app.conf.update(
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=False,  # a failing run is recorded, not raised
    broker_connection_retry_on_startup=True,
    # Dedicated queue - worker_workflow + beat use ONLY this (see omni worker for
    # why). run_workflow / run_due / status.reevaluate / webhooks.retry_due all
    # publish here; worker runs with `-Q workflow`, beat inherits this default.
    task_default_queue="workflow",
    **CELERY_RESULT_SETTINGS,
    # ── Worker starvation fix (sprint-5/11 S1, incident 2026-09-20/21) ──────
    # `jobs.run` (background_jobs, potentially a 20+ minute AutoCount build)
    # routes onto its OWN `jobs` queue - the dedicated `worker_jobs` compose
    # service - so it can never again starve every beat tick sharing this
    # app's single `workflow` queue. Every OTHER task (a tick,
    # `workflows.run_workflow`, `jobs.sweep_orphaned`, `ops.ping`, ...) keeps
    # the `task_default_queue` above. `jobs.run` stays REGISTERED on this
    # same app (`app.jobs.worker` is imported below) - a message already
    # queued on `workflow` at deploy time still executes; the isolation is
    # queue ROUTING, not a second Celery app (D15/AC-11-80). An explicit
    # `apply_async(queue=...)` override (a `JobHandlerDef.queue` type like
    # `stt`/`bots`) still wins over this routing table.
    # `planner3d.claude_run` (a 10-50 minute Claude 3D model run) gets its own
    # `planner3d` queue + `worker_planner3d` service (-c 1, SS-PLANNER3D-CLAUDE-WORKER)
    # so it never blocks the `jobs` / `workflow` ticks.
    task_routes={"jobs.run": {"queue": "jobs"}, "planner3d.claude_run": {"queue": "planner3d"}},
    # Never hold a second message hostage (AC-11-81): the default prefetch
    # of 4 is exactly what let one blocked child hold several beat messages
    # in its buffer during the incident ("received by MainProcess, never
    # executed"). `acks_late` stays the Celery default (False) for every
    # task on this app - see `app/jobs/worker.py`'s own note (D17) for why
    # `jobs.run` in particular must never ack late.
    worker_prefetch_multiplier=1,
    # App-level bound for the tick family (AC-11-82): any task with no OWN
    # declared limit (every beat tick, `jobs.sweep_orphaned`, `ops.ping`)
    # inherits this. `jobs.run` overrides it with its own generous,
    # settings-driven bound (`app/jobs/worker.py`) - a legitimate 25+ minute
    # build must survive where a wedged 5-minute tick must not.
    task_soft_time_limit=300,
    task_time_limit=330,
)

# Single minute-tick draining due scheduled workflows (plan sprint-2/09 D9).
# Needs a `celery -A app.workflow_engine.worker beat` process beside the worker;
# eager dev has no beat, so trigger run_due_workflows directly there.
celery_app.conf.beat_schedule = {
    "run-due-workflows": {"task": "workflows.run_due", "schedule": 60.0},
    # Derived status time sweep (sprint-4/03 G4) - advance time-conditioned auto
    # edges (e.g. invoice Overdue) the event bus can't catch. Same 60s tick.
    "reevaluate-derived-status": {"task": "status.reevaluate_time_based", "schedule": 60.0},
    # Reclaim consumer-webhook deliveries whose backoff elapsed but whose worker
    # self-reschedule was lost to a crash (omnichannel Slice 4). Defined in this
    # worker (the sole beat host); guarded so a missing module is a no-op.
    "retry-due-webhooks": {"task": "webhooks.retry_due", "schedule": 60.0},
    # Lead Capture consumer deliveries (plan 64 AC-64-63) - re-drives PENDING
    # rows whose retry time passed (a lost self-reschedule). Module-absence safe.
    "lead-capture-deliveries-due": {"task": "lead_capture.deliveries_due", "schedule": 60.0},
    # Lead Capture backfill (plan 64 AC-64-28) - re-reads every routing
    # source's forms for leads the webhook missed. Module-absence safe.
    "lead-capture-backfill-due": {"task": "lead_capture.backfill_due", "schedule": 900.0},
    # Lead Capture Google Forms - one task per live form, reading its new
    # answers. A no-op while the channel is switched off. Module-absence safe.
    "lead-capture-google-forms-due": {"task": "lead_capture.google_forms_due", "schedule": 300.0},
    # Lead Capture clean-up - for companies that turned it on, deletes the
    # personal data of delivered leads older than their number of days. Once a
    # day at a quiet hour. Module-absence safe.
    "lead-capture-clean-up": {"task": "lead_capture.clean_up_due", "schedule": crontab(minute=20, hour=19)},
    # Hub Connector availability webhooks (AC-18) - re-drives PENDING rows
    # whose retry time passed (a lost self-reschedule). Module-absence safe.
    "hub-connector-deliveries-due": {"task": "hub_connector.deliveries_due", "schedule": 60.0},
    # Hub Connector CRM stock feed pull (AC-17) - ticks every minute; each
    # tenant runs only when its own interval (DB, default 10 min) has passed.
    # Module-absence safe.
    "hub-connector-sync-due": {"task": "hub_connector.sync_due", "schedule": 60.0},
    # Hub Connector Events E2 - sends hub winners to the CRM wins intake whose
    # retry time has come (only on hubs whose "Send winners" switch is on).
    # Module-absence safe.
    "hub-connector-wins-due": {"task": "hub_connector.wins_due", "schedule": 60.0},
    # Planner 3D (lane PLANNER-3D-S1, contract 5.4 + 3.2) - re-drives PENDING
    # event deliveries whose retry time passed and removes uploads no job used
    # once they expired. Module-absence safe.
    "planner3d-deliveries-due": {"task": "planner3d.deliveries_due", "schedule": 60.0},
    # Public designer page: abandoned guest designs go 30 days after their last change or visit. 19:00 UTC = 03:00 in Malaysia.
    "planner3d-guest-designs": {"task": "planner3d.guest_designs", "schedule": crontab(minute=0, hour=19)},
    # Planner 3D Claude engine in Shared Service (SS-PLANNER3D-CLAUDE-WORKER) - every
    # 30 s, run the next queued `engine=claude` model job on the `planner3d` queue. A
    # tick that waited behind a running job expires (it would only find the queue the
    # running job already empties). Module-absence safe.
    "planner3d-claude-due": {"task": "planner3d.claude_run", "schedule": 30.0, "options": {"expires": 25}},
    # Resume workflow runs parked by an omnichannel Ask-a-question / Wait step
    # whose deadline passed (plan sprint-4/31 S4, D-A5-10/F8). Module-owned
    # work, defined + scheduled HERE (the sole beat host) and guarded exactly
    # like `webhooks.retry_due` so a missing module is a no-op. A 60s tick means
    # a "1 hour" timeout fires between 60:00 and 61:00 - a deadline sweep, not a
    # precise timer.
    "omnichannel-wait-sweep": {"task": "omnichannel.wait_sweep", "schedule": 60.0},
    # Scheduled-broadcast sweep (plan 29 S2b, AC-BRD-42) - starts every
    # SCHEDULED broadcast whose `scheduledAt` has passed and reconciles any
    # broadcast stuck in SENDING. Same module-absence guard as the webhook
    # retry tick above (this worker is the sole beat host).
    "broadcasts-due": {"task": "omnichannel.broadcasts_due", "schedule": 60.0},
    # respond.io continuous sync (plan 52, D4) - enqueues the due poll / hints
    # / final tick per active sync. Same module-absence guard as above.
    "omnichannel-migration-sync-due": {"task": "omnichannel.migration_sync_due", "schedule": 60.0},
    # WhatsApp token health scan (plan 42) - queues one check per live channel
    # onto the omni queue every 6 hours on the wall clock (00, 06, 12, 18: a deploy does not
    # restart the clock); makes no Meta call itself.
    "omnichannel-token-health": {"task": "omnichannel.token_checks_due", "schedule": crontab(minute=0, hour="*/6")},
    # Meetings calendar sync (sprint-5 S0) - a new event with a conference link
    # must surface within 60 s, so this is a minute tick like the rest. It only
    # enqueues for tenants that have the module active AND someone opted in.
    "meetings-calendar-sync": {"task": "meetings.calendar_sync_due", "schedule": 60.0},
    # Meetings bot dispatch (sprint-5 S2) - a meeting is joined 2 min before it
    # starts, so the tick has to be finer than that lead. Same minute tick as
    # the sync; it enqueues onto the `bots` queue, which this worker never
    # consumes.
    "meetings-dispatch-bots": {"task": "meetings.bot_dispatch_due", "schedule": 60.0},
    # AutoCount direct-DB ETL sweep (plan 22 S3, AC-22-13) - selects due
    # ACTIVE sql_db tasks and enqueues the SAME `autocount_sync` job the
    # manual Run-now button uses; does no extraction itself. 15 s, not 60
    # (SS-SO-FAST-QUEUE, owner 8 Nov): a document task may run every N
    # seconds (floor 15); a minute-cadence task is unaffected (its due time
    # simply matches one of four ticks). The failure-alert pass that rides
    # the sweep stays once a minute (`scheduler.alert_pass_due`).
    "autocount-etl-sweep": {"task": "autocount.etl_sweep", "schedule": 15.0},
    # AutoCount pull snapshot prune (sprint-5/10 §2.4, AC-10-25) - deletes
    # every EXPIRED snapshot (+ its rows) and drops any READY snapshot beyond
    # the newest 3 per (tenant, company, entity) triple. Hourly, beside the
    # ETL sweep above - snapshots are held for 24h, so a sub-minute tick
    # would buy nothing.
    "autocount-prune-pull-snapshots": {
        "task": "autocount.prune_pull_snapshots", "schedule": 3600.0,
    },
    # AutoCount document feed sweep (sprint-5/14 D14) - polls due DO/GRN
    # feeds hourly and sweeps deletions daily; enqueues the
    # SAME `autocount_doc_feed_run` job Run now/Run sweep now use. Same 60s
    # tick as the ETL sweep above; does no extraction itself.
    "autocount-doc-feed-sweep": {"task": "autocount.doc_feed_sweep", "schedule": 60.0},
    # AutoCount write operations (lane SS-WRITE-STUCK-FREE, incident INC-LINK-SLOW-1215) - settles every
    # never-applied row operation a dead run left (in_progress past DEAD_CLAIM_SECONDS = 240 s, or parked pending_verification with no
    # snapshot) as recovered / OPERATION_NOT_APPLIED, so it never holds a PO or a PO row. Idempotent; the claim
    # path applies the same rule on the next press, this tick frees rows nobody presses again.
    "autocount-settle-never-applied": {"task": "autocount.settle_never_applied", "schedule": 60.0},
    # Deferred actions (sprint-4/23, T5, AC-DLA-41) - commits every pending
    # row whose grace window has closed. Under eager dev (no beat process)
    # the frontend's lapse-time `GET current` performs the lazy commit
    # instead; this sweep is the safety net for whoever isn't watching.
    "pending-actions-commit-due": {"task": "pending_actions.commit_due", "schedule": 60.0},
    # ── Worker starvation fix (sprint-5/11 S1, AC-11-56/AC-11-86, D16/D20) ──
    # The orphan sweep's OWN beat tick, decoupled from the AutoCount
    # scheduler: outside app startup, the scheduler tick was the ONLY caller
    # of `fail_orphaned_running_jobs` - itself a tick on the very `workflow`
    # queue the incident starved, so recovery was queued behind the thing it
    # recovers. This tick runs on `workflow` (the app default; deliberately
    # NEVER `jobs` - D16: the sweep must never share a queue with the jobs
    # it sweeps) every 5 minutes and wraps BOTH `sweep_orphaned_jobs(db)`
    # (RUNNING-only) and (sprint-5/11 S2) `sweep_undispatched_pending_jobs(db)`
    # (PENDING-only, incident 2026-09-21).
    "jobs-sweep-orphaned": {"task": "jobs.sweep_orphaned", "schedule": 300.0},
    # A frozen worker is visible within minutes (AC-11-86, D20): beat itself
    # stayed healthy for the whole 8-hour incident, so the signal has to be
    # stamped by the CONSUMING worker, per queue - one beat entry PER known
    # queue, each pinned onto that queue via `options.queue` so the ping
    # actually reaches the worker consuming it (a ping that always landed on
    # `workflow` would never catch a wedged `worker_jobs`).
    **{
        f"ops-ping-{queue}": {
            "task": "ops.ping",
            "schedule": 60.0,
            "kwargs": {"queue": queue},
            "options": {"queue": queue},
        }
        for queue in KNOWN_QUEUES
    },
}


@celery_app.task(name="workflows.run_due")
def run_due_workflows_task() -> dict:
    from app.database import SessionLocal
    from app.workflow_engine.scheduler import prune_runs, run_due_workflows

    db = SessionLocal()
    try:
        fired = run_due_workflows(db)
        # Durable serialized runs are re-woken from Postgres. A Redis outage is
        # isolated here and never converts them to parallel execution.
        redriven = 0
        try:
            from app.workflow_engine.serialization import (
                redrive_pending_serialized_runs,
            )

            redriven = redrive_pending_serialized_runs(db)
        except Exception:  # noqa: BLE001
            logger.exception("serialized workflow recovery failed")
            db.rollback()
        # Housekeeping pass (plan 10 D4) - bound run-history growth. Isolated so
        # a prune failure never masks a successful fire.
        pruned = 0
        try:
            pruned = prune_runs(db)
        except Exception:  # noqa: BLE001
            logger.exception("workflow run prune failed")
            db.rollback()
        # Centralized background_jobs retention (plan sprint-4/10) - same beat
        # tick, isolated so a prune failure never masks a successful fire.
        try:
            from app.jobs.service import prune_jobs

            prune_jobs(db)
        except Exception:  # noqa: BLE001
            logger.exception("background job prune failed")
            db.rollback()
        # Integration-activity retention (plan sprint-4/12 AC-DLC-22) - per-tenant
        # window, same beat tick, isolated.
        try:
            from app.activity_log.retention import prune_integration_activity

            prune_integration_activity(db)
        except Exception:  # noqa: BLE001
            logger.exception("integration-activity prune failed")
            db.rollback()
        # AI trace retention (Phase B-i, AC-BI-10) - `ok` traces prune on a
        # short window, `error`/`flagged` on a longer one. Same beat tick,
        # isolated so a prune failure never breaks the beat.
        try:
            from app.ai.retention import prune_traces

            prune_traces(db)
        except Exception:  # noqa: BLE001
            logger.exception("AI trace prune failed")
            db.rollback()
        # Claude connector housekeeping (plan sprint-4/19) - idle-grant expiry +
        # call_log retention; same beat tick, isolated. Rides workflows.run_due for
        # now (no dedicated connector beat task yet).
        try:
            from datetime import datetime, timezone

            from modules.connector.services import maintenance as connector_maintenance

            connector_maintenance.prune(db, datetime.now(timezone.utc))
            db.commit()
        except Exception:  # noqa: BLE001
            logger.exception("connector prune failed")
            db.rollback()
        return {"fired": fired, "pruned": pruned, "redriven": redriven}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("scheduled-workflow tick failed")
        db.rollback()
        return {"fired": 0, "pruned": 0, "redriven": 0}
    finally:
        db.close()


@celery_app.task(name="meetings.calendar_sync_due")
def meetings_calendar_sync_due_task() -> dict:
    """Minute tick enqueuing one calendar-sync job per due tenant (S0 plan §3).
    Failure-isolated; a no-op when the meetings module isn't installed."""
    from app.database import SessionLocal

    try:
        from modules.meetings.jobs import enqueue_due_calendar_syncs
    except ImportError:
        return {"enqueued": 0}

    db = SessionLocal()
    try:
        return {"enqueued": enqueue_due_calendar_syncs(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("meetings calendar sync tick failed")
        db.rollback()
        return {"enqueued": 0}
    finally:
        db.close()


@celery_app.task(name="meetings.bot_dispatch_due")
def meetings_bot_dispatch_due_task() -> dict:
    """Minute tick dispatching a bot run for every meeting about to start (S2
    plan §2). Failure-isolated; a no-op when the meetings module isn't
    installed. The runs themselves execute on the `bots` worker, never here."""
    from app.database import SessionLocal

    try:
        from modules.meetings.services.dispatch import dispatch_due_bot_runs
    except ImportError:
        return {"dispatched": 0}

    db = SessionLocal()
    try:
        return {"dispatched": dispatch_due_bot_runs(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("meetings bot dispatch tick failed")
        db.rollback()
        return {"dispatched": 0}
    finally:
        db.close()


@celery_app.task(name="webhooks.retry_due")
def retry_due_webhooks_task() -> dict:
    """Backstop re-driver for consumer-webhook deliveries (omnichannel Slice 4).
    Failure-isolated; a no-op when the omnichannel module isn't installed."""
    from app.database import SessionLocal

    try:
        from modules.omnichannel.services.webhook_delivery import run_due_deliveries
    except ImportError:
        return {"redriven": 0}

    db = SessionLocal()
    try:
        return {"redriven": run_due_deliveries(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("webhook retry tick failed")
        db.rollback()
        return {"redriven": 0}
    finally:
        db.close()


# ── Lead Capture (plan 64 L3/L4) - module-owned work on the deployed workflow
# worker (no extra process). Each task opens its own session; a missing module
# is a no-op. Only ids ever cross the queue (leads are personal data).
LEADGEN_RETRY_COUNTDOWNS = [60, 300, 900, 1800, 3600, 7200]


@celery_app.task(bind=True, name="lead_capture.process_leadgen", max_retries=len(LEADGEN_RETRY_COUNTDOWNS))
def lead_capture_process_leadgen(self, page_id: str, leadgen_id: str, form_id: str = "", created_time=None) -> dict:
    """The ingress already answered Meta 200, so Meta will not resend: a failed
    Graph read is retried HERE (1 min .. 2 h) until the lead is stored.
    Idempotent on (source, leadgen id), so a retry never doubles a lead."""
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.leadgen_service import process_leadgen
    except ImportError:
        return {"leads": 0}
    db = SessionLocal()
    try:
        return {"leads": len(process_leadgen(db, page_id, leadgen_id, form_id, created_time))}
    except Exception as exc:  # noqa: BLE001 - logged with ids only
        db.rollback()
        retries = self.request.retries or 0
        if not settings.celery_task_always_eager and retries < len(LEADGEN_RETRY_COUNTDOWNS):
            logger.warning("lead_capture leadgen processing failed (%s), retry %s", type(exc).__name__, retries + 1)
            raise self.retry(countdown=LEADGEN_RETRY_COUNTDOWNS[retries])
        logger.exception("lead_capture leadgen processing failed for good")
        return {"leads": 0, "error": "processing failed"}
    finally:
        db.close()


@celery_app.task(name="lead_capture.deliver")
def lead_capture_deliver(delivery_id: str) -> str:
    """One delivery attempt; a retry reschedules itself (the due tick is the
    backstop after a crash). Eager dev runs one attempt inline."""
    from datetime import datetime, timezone

    from app.database import SessionLocal

    try:
        from modules.lead_capture.models import LcDelivery
        from modules.lead_capture.services.delivery_service import dispatch
    except ImportError:
        return "skip"
    db = SessionLocal()
    try:
        outcome = dispatch(db, delivery_id)
        if outcome == "retry" and not settings.celery_task_always_eager:
            row = db.query(LcDelivery).filter(LcDelivery.id == delivery_id).first()
            if row is not None and row.next_at is not None:
                delay = (row.next_at - datetime.now(timezone.utc)).total_seconds()
                lead_capture_deliver.apply_async((delivery_id,), countdown=max(1, int(delay)))
        return outcome
    except Exception:  # noqa: BLE001
        logger.exception("lead_capture delivery %s failed", delivery_id)
        db.rollback()
        return "error"
    finally:
        db.close()


@celery_app.task(name="lead_capture.backfill_source")
def lead_capture_backfill_source(source_id: str) -> dict:
    """One backfill run for one source ("Run now", or right after a reconnect)."""
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.backfill_service import backfill_source
    except ImportError:
        return {"leads": 0}
    db = SessionLocal()
    try:
        return {"leads": backfill_source(db, source_id)}
    except Exception:  # noqa: BLE001 - ids only in the log
        logger.exception("lead_capture backfill failed for source %s", source_id)
        db.rollback()
        return {"leads": 0, "error": "backfill failed"}
    finally:
        db.close()


@celery_app.task(name="lead_capture.backfill_due")
def lead_capture_backfill_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.backfill_service import run_due
    except ImportError:
        return {"sources": 0}
    db = SessionLocal()
    try:
        return {"sources": run_due(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("lead_capture backfill tick failed")
        db.rollback()
        return {"sources": 0}
    finally:
        db.close()


@celery_app.task(name="lead_capture.google_forms_due")
def lead_capture_google_forms_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.google_forms_service import run_due
    except ImportError:
        return {"sources": 0}
    db = SessionLocal()
    try:
        return {"sources": run_due(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("lead_capture google forms tick failed")
        db.rollback()
        return {"sources": 0}
    finally:
        db.close()


@celery_app.task(name="lead_capture.import_existing")
def lead_capture_import_existing(source_id: str) -> dict:
    """One pass of a Google Form's import of old answers."""
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.google_forms_service import import_existing
    except ImportError:
        return {"leads": 0}
    db = SessionLocal()
    try:
        return {"leads": import_existing(db, source_id)}
    except Exception:  # noqa: BLE001 - ids only in the log
        logger.exception("lead_capture import failed for source %s", source_id)
        db.rollback()
        return {"leads": 0, "error": "import failed"}
    finally:
        db.close()


@celery_app.task(name="lead_capture.clean_up_due")
def lead_capture_clean_up_due(tenant_id: Optional[str] = None) -> dict:
    """One clean-up run, of every company or of one (the rest of a Run now);
    out of time with leads still due, it queues itself again."""
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.clean_up_service import run_due
    except ImportError:
        return {"leads": 0, "deliveries": 0}
    db = SessionLocal()
    try:
        result = run_due(db, tenant_id=tenant_id)
        if result.more and not settings.celery_task_always_eager:
            lead_capture_clean_up_due.apply_async(kwargs={"tenant_id": tenant_id}, countdown=5)
        return {"leads": result.leads, "deliveries": result.deliveries, "failed": result.failed}
    except Exception as exc:  # noqa: BLE001 - type only: a database error's text can hold row values
        logger.error("lead_capture clean-up failed (%s)", type(exc).__name__)
        db.rollback()
        return {"leads": 0, "deliveries": 0, "failed": 1}
    finally:
        db.close()


@celery_app.task(name="lead_capture.deliveries_due")
def lead_capture_deliveries_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.lead_capture.services.delivery_service import run_due
    except ImportError:
        return {"redriven": 0}
    db = SessionLocal()
    try:
        return {"redriven": run_due(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("lead_capture delivery tick failed")
        db.rollback()
        return {"redriven": 0}
    finally:
        db.close()


@celery_app.task(name="hub_connector.deliver")
def hub_connector_deliver(delivery_id: str) -> str:
    """One hub delivery attempt; a retry reschedules itself (the due tick is
    the backstop after a crash). Eager dev runs one attempt inline."""
    import math
    from datetime import datetime, timezone

    from app.database import SessionLocal

    try:
        from modules.hub_connector.models import HcDelivery
        from modules.hub_connector.services.delivery_service import dispatch
    except ImportError:
        return "skip"
    db = SessionLocal()
    try:
        outcome = dispatch(db, delivery_id)
        if outcome in ("retry", "waiting") and not settings.celery_task_always_eager:
            row = db.query(HcDelivery).filter(HcDelivery.id == delivery_id).first()
            if row is not None and row.next_at is not None:
                # Round UP: the claim needs next_at <= now, an early wake skips.
                delay = (row.next_at - datetime.now(timezone.utc)).total_seconds()
                hub_connector_deliver.apply_async((delivery_id,), countdown=max(1, math.ceil(delay)))
        return outcome
    except Exception:  # noqa: BLE001
        logger.exception("hub_connector delivery %s failed", delivery_id)
        db.rollback()
        return "error"
    finally:
        db.close()


@celery_app.task(name="hub_connector.sync_due")
def hub_connector_sync_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.hub_connector.services.sync_service import run_due
    except ImportError:
        return {"tenants": 0}
    db = SessionLocal()
    try:
        return {"tenants": run_due(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("hub_connector sync_due failed")
        db.rollback()
        return {"tenants": 0}
    finally:
        db.close()


@celery_app.task(name="hub_connector.deliveries_due")
def hub_connector_deliveries_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.hub_connector.services.delivery_service import run_due
    except ImportError:
        return {"redriven": 0}
    db = SessionLocal()
    try:
        return {"redriven": run_due(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("hub_connector deliveries_due failed")
        db.rollback()
        return {"redriven": 0}
    finally:
        db.close()


@celery_app.task(name="hub_connector.wins_due")
def hub_connector_wins_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.hub_connector.services.events_service import send_due_wins
    except ImportError:
        return {"wins": 0}
    db = SessionLocal()
    try:
        return {"wins": send_due_wins(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("hub_connector wins_due failed")
        db.rollback()
        return {"wins": 0}
    finally:
        db.close()


@celery_app.task(name="planner3d.deliver")
def planner3d_deliver(delivery_id: str) -> str:
    """One planner3d event delivery attempt; a retry reschedules itself (the due
    tick is the backstop after a crash). Eager dev runs one attempt inline."""
    from datetime import datetime, timezone

    from app.database import SessionLocal

    try:
        from modules.planner3d.models import P3Delivery
        from modules.planner3d.services.events_service import dispatch
    except ImportError:
        return "skip"
    db = SessionLocal()
    try:
        outcome = dispatch(db, delivery_id)
        if outcome == "retry" and not settings.celery_task_always_eager:
            row = db.query(P3Delivery).filter(P3Delivery.id == delivery_id).first()
            if row is not None and row.next_at is not None:
                import math

                # Rounded UP (+1 s): a task that fires before next_at is skipped by the claim.
                delay = (row.next_at - datetime.now(timezone.utc)).total_seconds()
                planner3d_deliver.apply_async((delivery_id,), countdown=max(1, math.ceil(delay) + 1))
        return outcome
    except Exception:  # noqa: BLE001
        logger.exception("planner3d delivery %s failed", delivery_id)
        db.rollback()
        return "error"
    finally:
        db.close()


@celery_app.task(name="planner3d.deliveries_due")
def planner3d_deliveries_due() -> dict:
    from app.database import SessionLocal

    try:
        from modules.planner3d.services import tasks_service
        from modules.planner3d.services.events_service import run_due
        from modules.planner3d.services.gateway_service import purge_unused_uploads
        from modules.planner3d.services.picture_service import sweep_lost
    except ImportError:
        return {"redriven": 0, "purged": 0}
    db = SessionLocal()
    out = {"redriven": 0, "purged": 0}
    failed = False
    try:
        out["redriven"] = run_due(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("planner3d delivery tick failed")
        db.rollback()
        failed = True
    try:
        out["purged"] = purge_unused_uploads(db)
    except Exception:  # noqa: BLE001
        logger.exception("planner3d upload purge failed")
        db.rollback()
        failed = True
    try:
        sweep_lost(db)
    except Exception:  # noqa: BLE001
        logger.exception("planner3d picture sweep failed")
        db.rollback()
        failed = True
    try:
        tasks_service.stamp(db, tasks_service.JOB_DELIVERIES, tasks_service.FAILED if failed else None)
    finally:
        db.close()
    return out


@celery_app.task(name="planner3d.guest_designs")
def planner3d_guest_designs() -> dict:
    """Remove abandoned designs of the public designer page. Failure-isolated; stamped for the Scheduled tasks list."""
    from app.database import SessionLocal

    try:
        from modules.planner3d.services import tasks_service
        from modules.planner3d.studio_adapter import guest_cleanup
    except ImportError:
        return {"removed": 0}
    db = SessionLocal()
    try:
        removed = guest_cleanup.remove(db)
        tasks_service.stamp(db, tasks_service.JOB_GUEST_DESIGNS)
        return {"removed": removed}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("planner3d guest design clean-up failed")
        db.rollback()
        tasks_service.stamp(db, tasks_service.JOB_GUEST_DESIGNS, tasks_service.FAILED)
        return {"removed": 0}
    finally:
        db.close()


@celery_app.task(name="planner3d.claude_run", soft_time_limit=3900, time_limit=4000)
def planner3d_claude_run() -> dict:
    """Run the next queued Claude 3D model job (at most one per tick, so one task stays
    inside its time limit; the 30 s beat picks up the next). Failure-isolated; each run is
    stamped for the 3D Planner Scheduled tasks list."""
    from app.config import settings
    from app.database import SessionLocal

    if not getattr(settings, "planner3d_claude_enabled", True):
        return {"jobId": None}
    try:
        from modules.planner3d.services import tasks_service
    except ImportError:  # module not installed on this deploy
        return {"jobId": None}
    try:
        from modules.planner3d.services.claude_worker import run_next
    except ImportError:
        # The module is here but the engine is not importable (e.g. planner3d_engine off
        # the path): a broken deploy, never a silent no-op - log it and stamp the error.
        logger.exception("planner3d claude worker cannot import the engine")
        db = SessionLocal()
        try:
            tasks_service.stamp(db, tasks_service.JOB_CLAUDE, tasks_service.FAILED)
        finally:
            db.close()
        return {"jobId": None}
    db = SessionLocal()
    try:
        job_id = run_next(db)
        tasks_service.stamp(db, tasks_service.JOB_CLAUDE)
        return {"jobId": job_id}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("planner3d claude tick failed")
        db.rollback()
        tasks_service.stamp(db, tasks_service.JOB_CLAUDE, tasks_service.FAILED)
        return {"jobId": None}
    finally:
        db.close()


@celery_app.task(name="omnichannel.wait_sweep")
def omnichannel_wait_sweep_task() -> dict:
    """Resume parked workflow runs whose wait deadline elapsed (plan 31 S4).
    Failure-isolated; a no-op when the omnichannel module isn't installed.
    Needs the module-registered workflow nodes booted - the resumed run
    executes IN THIS PROCESS."""
    from app.database import SessionLocal

    try:
        from modules.omnichannel.services.workflow_waits import sweep_due_waits
    except ImportError:
        return {"resumed": 0, "discarded": 0}

    _ensure_module_nodes()
    db = SessionLocal()
    try:
        try:
            # Files no automation names any more (ecohub-nextjs #1477).
            from modules.omnichannel.services.workflow_files import sweep_unused_files

            sweep_unused_files(db)
        except Exception:  # noqa: BLE001 - never holds up the wait sweep
            logger.exception("workflow file sweep failed")
            db.rollback()
        try:
            # Incoming webhook requests whose time window has passed (#526).
            from modules.omnichannel.services.incoming_webhooks import sweep_requests

            sweep_requests(db)
        except Exception:  # noqa: BLE001 - never holds up the wait sweep
            logger.exception("incoming webhook request sweep failed")
            db.rollback()
        return sweep_due_waits(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("omnichannel wait sweep tick failed")
        db.rollback()
        return {"resumed": 0, "discarded": 0}
    finally:
        db.close()


@celery_app.task(name="omnichannel.wait_deadline")
def omnichannel_wait_deadline_task(wait_id: str, tenant_id: str) -> dict:
    """One short wait's own timer, so it ends on time rather than at the next
    sweep. Harmless when the wait is gone or not yet due."""
    from app.database import SessionLocal
    from modules.omnichannel.services.workflow_waits import sweep_due_waits

    _ensure_module_nodes()
    db = SessionLocal()
    try:
        return sweep_due_waits(db, only=(wait_id, tenant_id))
    finally:
        db.close()


@celery_app.task(name="omnichannel.broadcasts_due")
def broadcasts_due_task() -> dict:
    """Scheduled-broadcast beat tick (plan 29 S2b, AC-BRD-42). Failure-
    isolated; a no-op when the omnichannel module is absent."""
    from app.database import SessionLocal

    try:
        from modules.omnichannel.services.broadcast_send_service import run_due_broadcasts
    except ImportError:
        return {"started": 0, "reconciled": 0, "finalized": 0}

    db = SessionLocal()
    try:
        return run_due_broadcasts(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("broadcasts-due tick failed")
        db.rollback()
        return {"started": 0, "reconciled": 0, "finalized": 0}
    finally:
        db.close()


@celery_app.task(name="omnichannel.migration_sync_due")
def migration_sync_due_task() -> dict:
    """respond.io continuous-sync beat tick (plan 52, D4). Failure-isolated; a
    no-op when the omnichannel module is absent."""
    from app.database import SessionLocal

    try:
        from modules.omnichannel.services.migration_sync_service import run_due_syncs
    except ImportError:
        return {"started": 0}

    db = SessionLocal()
    try:
        return run_due_syncs(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("migration-sync-due tick failed")
        db.rollback()
        return {"started": 0}
    finally:
        db.close()


@celery_app.task(name="omnichannel.token_checks_due")
def token_checks_due_task() -> dict:
    """WhatsApp token health beat tick (plan 42). Failure-isolated; a no-op when
    the omnichannel module is absent."""
    from app.database import SessionLocal

    try:
        from modules.omnichannel.services.token_health import run_channel_token_checks
    except ImportError:
        return {"queued": 0}

    db = SessionLocal()
    try:
        return {"queued": run_channel_token_checks(db)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("token health tick failed")
        db.rollback()
        return {"queued": 0}
    finally:
        db.close()


@celery_app.task(name="autocount.etl_sweep")
def autocount_etl_sweep_task() -> dict:
    """The AutoCount ETL beat sweep (plan 22 S3, AC-22-13). Failure-isolated
    like every other tick on this beat - a bad sweep never kills the loop."""
    from app.database import SessionLocal
    from datetime import datetime, timezone

    from modules.autocount.scheduler import alert_pass_due, sweep_etl_tasks

    db = SessionLocal()
    try:
        now = datetime.now(timezone.utc)
        return sweep_etl_tasks(db, now=now, run_alerts=alert_pass_due(now))
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("autocount ETL sweep tick failed")
        db.rollback()
        return {"fired": 0, "skipped": 0, "failed": 0}
    finally:
        db.close()


@celery_app.task(name="autocount.doc_feed_sweep")
def autocount_doc_feed_sweep_task() -> dict:
    """The doc-feed beat sweep (sprint-5/14 D14, AC-14-33). Failure-isolated
    like every other tick on this beat - a bad sweep never kills the loop."""
    from app.database import SessionLocal
    from modules.autocount.doc_feed.scheduler import sweep_doc_feeds

    db = SessionLocal()
    try:
        return sweep_doc_feeds(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("autocount doc-feed sweep tick failed")
        db.rollback()
        return {"fired": 0, "skipped": 0, "failed": 0}
    finally:
        db.close()


@celery_app.task(name="autocount.settle_never_applied")
def autocount_settle_never_applied_task() -> dict:
    """SS-WRITE-STUCK-FREE: settle never-applied write operations of dead runs (every tenant). Failure-isolated
    like every other tick on this beat; the count is logged by the sweep."""
    from app.database import SessionLocal
    from modules.autocount.write_back import operations

    db = SessionLocal()
    try:
        return {"settled": operations.settle_never_applied_ops(db, system=True)}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("autocount settle-never-applied tick failed")
        db.rollback()
        return {"settled": 0}
    finally:
        db.close()


@celery_app.task(name="autocount.prune_pull_snapshots")
def autocount_prune_pull_snapshots_task() -> dict:
    """The pull-snapshot prune beat (sprint-5/10 §2.4, AC-10-25).
    Failure-isolated like every other tick on this beat."""
    from app.database import SessionLocal
    from modules.autocount.services.pull_service import prune_pull_snapshots

    db = SessionLocal()
    try:
        return prune_pull_snapshots(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("autocount pull-snapshot prune tick failed")
        db.rollback()
        return {"expired": 0, "retentionPruned": 0}
    finally:
        db.close()


@celery_app.task(name="pending_actions.commit_due")
def pending_actions_commit_due_task() -> dict:
    """Deferred-actions beat sweep (sprint-4/23, T5, AC-DLA-41) - commits
    every pending row whose grace window closed. `commit_one` isolates each
    row's own transaction, so a handler failure here never blocks the rest;
    this outer try/except is only the beat-loop safety net."""
    from app.database import SessionLocal
    from app.deferred_actions.service import PendingActionService

    db = SessionLocal()
    try:
        committed = PendingActionService(db).commit_due()
        return {"committed": committed}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("pending-actions commit-due tick failed")
        db.rollback()
        return {"committed": 0}
    finally:
        db.close()


@celery_app.task(name="jobs.sweep_orphaned")
def sweep_orphaned_jobs_task() -> dict:
    """The orphan sweep's own 5-minute beat tick (sprint-5/11 S1, AC-11-56,
    D16) - decoupled from the AutoCount scheduler tick that was the only
    caller of this sweep outside app startup (and itself lived on the
    starved `workflow` queue during the 2026-09-20/21 incident). Runs BOTH
    sweeps in one invocation: the ALREADY-EXISTING `sweep_orphaned_jobs(db)`
    (RUNNING-only, every `heartbeats=True` job type) and (sprint-5/11 S2,
    AC-11-56, incident 2026-09-21) `sweep_undispatched_pending_jobs(db)`
    (PENDING-only, every job type - a lost message never gets a chance to
    heartbeat, so the type-declared restriction the running sweep uses does
    not apply here). One beat entry recovers every job type, whether or not
    a scheduler like AutoCount's own overlap guard sits in front of it. Each
    half is independently failure-isolated so a bug in one never blocks the
    other."""
    from app.database import SessionLocal
    from app.jobs.service import sweep_orphaned_jobs, sweep_undispatched_pending_jobs

    db = SessionLocal()
    running = 0
    try:
        running = sweep_orphaned_jobs(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("jobs.sweep_orphaned tick failed (running sweep)")
        db.rollback()
    undispatched = 0
    try:
        undispatched = sweep_undispatched_pending_jobs(db)
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("jobs.sweep_orphaned tick failed (undispatched sweep)")
        db.rollback()
    finally:
        db.close()
    return {"running": running, "undispatched": undispatched}


@celery_app.task(name="ops.ping")
def ops_ping_task(queue: str) -> dict:
    """Stamps this queue's liveness key (sprint-5/11 S1, AC-11-86, D20).
    Published by beat onto EACH `KNOWN_QUEUES` entry every 60s, pinned via
    `options.queue` so the ping actually lands on (and is answered by) the
    worker consuming that specific queue - a ping that always landed on
    `workflow` would never catch a wedged `worker_jobs`."""
    from app.ops_liveness import stamp_liveness

    stamp_liveness(queue)
    return {"queue": queue}


@celery_app.task(name="status.reevaluate_time_based")
def reevaluate_time_based_task() -> dict:
    from app.database import SessionLocal
    from app.status_engine.derived import install_derived_status
    from app.workflow_engine.scheduler import reevaluate_time_based

    # The worker process runs no FastAPI lifespan - ensure the derived-status
    # subscriber is registered so cross-entity cascades work here too.
    install_derived_status()
    db = SessionLocal()
    try:
        advanced = reevaluate_time_based(db)
        return {"advanced": advanced}
    except Exception:  # noqa: BLE001 - a bad tick never kills the beat loop
        logger.exception("derived-status time sweep failed")
        db.rollback()
        return {"advanced": 0}
    finally:
        db.close()


@celery_app.task(
    name="workflows.run_workflow",
    soft_time_limit=settings.workflow_run_soft_time_limit_seconds,
    time_limit=settings.workflow_run_soft_time_limit_seconds + 300,
)
def run_workflow_task(run_id: str) -> dict:
    from app.database import SessionLocal
    from app.models.workflow import RUN_FAILED, WorkflowRun
    from app.workflow_engine.executor import run_workflow

    # The worker runs no FastAPI lifespan, so module-registered workflow nodes
    # (omnichannel trigger/actions, plan sprint-4/17; any future module
    # TriggerDef/ActionDef) never got booted here - a prod run failed
    # `Unknown action "omnichannel.send_message"` (invisible in eager dev, which
    # executes inline in the API process where `load_modules` already ran).
    # Task-scoped + lazy_once, NOT module-level: worker.py is imported by the
    # API process too (jobs/import workers share `celery_app`), and booting
    # every module at import would run ahead of lifespan + pollute tests.
    _ensure_module_nodes()
    db = SessionLocal()
    try:
        run = run_workflow(db, run_id)
        return {"runId": run.id, "status": run.status}
    except SoftTimeLimitExceeded:
        # Review round 1 (B2) - caught BEFORE the generic `except Exception`
        # below (it IS an Exception subclass; the generic branch would
        # otherwise stamp it with the wrong "Run crashed unexpectedly." text).
        # Never re-raised: letting it propagate would crash the worker
        # process instead of failing this run cleanly.
        logger.error("workflow run %s hit its soft time limit", run_id)
        db.rollback()
        run = db.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
        if run is not None:
            run.status = RUN_FAILED
            run.error = WORKFLOW_RUN_TIME_LIMIT_ERROR
            run.finished_at = datetime.now(timezone.utc)
            db.commit()
        return {"runId": run_id, "status": RUN_FAILED}
    except Exception:  # noqa: BLE001 - never let a run crash the worker silently
        logger.exception("workflow run %s crashed", run_id)
        db.rollback()
        run = db.query(WorkflowRun).filter(WorkflowRun.id == run_id).first()
        if run is not None:
            run.status = RUN_FAILED
            run.error = "Run crashed unexpectedly."
            db.commit()
        return {"runId": run_id, "status": RUN_FAILED}
    finally:
        db.close()


@celery_app.task(
    name="workflows.wake_serialized",
    soft_time_limit=settings.workflow_run_soft_time_limit_seconds,
    time_limit=settings.workflow_run_soft_time_limit_seconds + 300,
)
def wake_serialized_task(tenant_id: str, workflow_id: str, digest: str) -> dict:
    """Idempotent wakeup for one durable Postgres FIFO scope."""
    from app.database import SessionLocal
    from app.workflow_engine.serialization import (
        SerializedCoordinationUnavailable,
        drain_serialized_runs,
    )

    # Same module-node boot as run_workflow_task: the drain executes runs
    # in THIS process, so module actions must be registered here too.
    _ensure_module_nodes()
    db = SessionLocal()
    try:
        return drain_serialized_runs(db, tenant_id, workflow_id, digest)
    except SerializedCoordinationUnavailable as exc:
        logger.error("serialized workflow coordination unavailable: %s", exc)
        db.rollback()
        return {"admitted": False, "drained": 0, "error": str(exc)}
    except SoftTimeLimitExceeded:
        # Review round 2 (B3) - `drain_serialized_runs` ITSELF now catches
        # `SoftTimeLimitExceeded` before its own inner generic except, fails
        # the EXACT run_id in flight (never a sibling's, never a guess at
        # "whatever is RUNNING for this scope" - the round-1 shape here used
        # to do exactly that, an ownership bug), and re-raises so the drain
        # loop stops immediately instead of continuing to the next pending
        # run past this worker's own soft limit. By the time it reaches
        # here the run row is already closed; this branch only logs and
        # returns.
        logger.error(
            "serialized workflow drain for workflow %s (tenant %s) hit its "
            "soft time limit", workflow_id, tenant_id,
        )
        db.rollback()
        return {"admitted": True, "drained": 0, "error": WORKFLOW_RUN_TIME_LIMIT_ERROR}
    except Exception:  # noqa: BLE001
        # A crash rolls the active transaction back to Pending. Recovery beat or
        # a duplicate wakeup will retry it after the lease is available.
        logger.exception("serialized workflow drain crashed")
        db.rollback()
        return {"admitted": True, "drained": 0, "error": "Drain crashed."}
    finally:
        db.close()


# ── Cross-package task + handler registration (worker has no FastAPI lifespan) ─
# `-A app.workflow_engine.worker` only sees tasks/handlers whose module is
# imported. Without these the worker DISCARDS `jobs.run` as an unregistered task
# (silent stall - the storage-migration job hangs Pending forever).
import app.jobs.worker  # noqa: E402,F401 - registers the `jobs.run` Celery task
import app.storage_migration.service  # noqa: E402,F401 - module-level register_storage_migration_handler()
import modules.autocount.sync  # noqa: E402,F401 - registers the `autocount_sync` AND `autocount_pull_snapshot` job handlers, AND (via its own import chain) the `sql_db` and `autocount_http` EntitySource factories - anything the module install hook registers API-process-only must also land here for the worker to run the task
import modules.meetings.jobs  # noqa: E402,F401 - registers the `meetings.calendar_sync` handler
import app.import_engine.worker  # noqa: E402,F401 - registers `imports.validate` / `imports.commit`
import app.services.list_export_service  # noqa: E402,F401 - registers the `documents.list_export` handler
import app.services.payment_worker  # noqa: E402,F401 - registers `payments.process_webhook`
