"""3D Planner scheduled tasks (owner standing rule: every background or scheduled job is
listed with last run, last error and Run now).

- ``claude-models``: ``planner3d.claude_run`` - runs the next queued Claude 3D model job.
- ``deliveries``: ``planner3d.deliveries_due`` - webhook retries + expired-upload cleanup +
  ending AI room pictures whose worker was lost.
- ``guest-designs``: ``planner3d.guest_designs`` - removes abandoned public designs (``studio_adapter/guest_cleanup.py``).

All are platform-wide beat ticks (one ``p3_job_run`` row each). Run now ENQUEUES the same
Celery task (a Claude run takes minutes; it never runs inside the request outside eager dev).
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..models import P3JobRun
from .errors import P3Error

JOB_CLAUDE = "claude-models"
JOB_DELIVERIES = "deliveries"
JOB_GUEST_DESIGNS = "guest-designs"
JOBS: Dict[str, Dict[str, str]] = {
    JOB_CLAUDE: {"name": "Claude 3D models", "schedule": "Every 30 seconds", "task": "planner3d.claude_run"},
    JOB_DELIVERIES: {"name": "Webhook retries and upload clean-up", "schedule": "Every minute", "task": "planner3d.deliveries_due"},
    JOB_GUEST_DESIGNS: {"name": "Clean-up of old public designs", "schedule": "Every day at 03:00", "task": "planner3d.guest_designs"},
}
FAILED = "The task stopped with an error. It runs again on its next turn."


def stamp(db: Session, job: str, error: Optional[str] = None) -> None:
    """Record one run; failure-isolated (a stamp problem never fails the task)."""
    try:
        row = db.get(P3JobRun, job)
        if row is None:
            row = P3JobRun(job=job)
            db.add(row)
        row.last_run_at = datetime.now(timezone.utc)
        row.last_error = (error or None) and error[:500]
        db.commit()
    except Exception:  # noqa: BLE001
        db.rollback()


def list_jobs(db: Session) -> List[Dict[str, Any]]:
    out = []
    for key, meta in JOBS.items():
        row = db.get(P3JobRun, key)
        out.append({
            "key": key,
            "name": meta["name"],
            "schedule": meta["schedule"],
            "lastRunAt": row.last_run_at if row else None,
            "lastError": row.last_error if row else None,
        })
    return out


def run_now(job: str) -> None:
    meta = JOBS.get(job)
    if meta is None:
        raise P3Error(404, "task_not_found", "This task does not exist.")
    from app.workflow_engine.worker import celery_app

    celery_app.tasks[meta["task"]].apply_async()  # routed by task_routes (claude -> `planner3d` queue); eager in dev
