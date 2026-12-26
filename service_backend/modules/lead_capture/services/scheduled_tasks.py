"""Lead Capture's Scheduled tasks list: each task's last run, last error and
Run now, for one company."""
from __future__ import annotations

from typing import List, Optional

from sqlalchemy.orm import Session

from .. import schemas
from . import clean_up_service, google_forms_service


def list_tasks(db: Session, tenant_id: str) -> List[schemas.ScheduledTask]:
    reading = google_forms_service.scheduled_task(db, tenant_id)
    return [*clean_up_service.list_tasks(db, tenant_id), *([reading] if reading else [])]


def run_now(
    db: Session, tenant_id: str, job: str, *, user_id: Optional[str], on_behalf_of: Optional[str]
) -> List[schemas.ScheduledTask]:
    """Runs one task; answers the list after it."""
    if job != google_forms_service.JOB:
        clean_up_service.run_now(db, tenant_id, job, user_id=user_id, on_behalf_of=on_behalf_of)
        return list_tasks(db, tenant_id)
    google_forms_service.run_now(db, tenant_id)
    # Read by the worker: what the list holds now is still the run before.
    return [t.model_copy(update={"running": True}) if t.key == job else t for t in list_tasks(db, tenant_id)]
