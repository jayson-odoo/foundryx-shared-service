"""Platform operator view of every tenant's 3D Planner jobs (SS-PLANNER3D-JOBS-LIST).

``"public": true`` in the manifest only skips the per-tenant module gate (the
platform tenant can never install a module); the double lock
``require_platform_permission("tenants.read")`` (platform tenant + key) guards
every route. Read-only. HTTP only.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_platform_permission
from app.models.user import User

from .. import schemas
from ..services import tasks_service
from ..services.errors import P3Error
from . import admin_jobs

# FOSS-28: the ticks work every tenant's queue, so Run now is a platform key.
RUN_TASKS_PERMISSION = "tenants.manage_modules"

router = APIRouter()
router.include_router(
    admin_jobs.build(require_platform_permission("tenants.read"), lambda _user: None), prefix="/jobs"
)


# ── scheduled tasks (FOSS-28: platform-wide ticks, operator only) ───────────

_RUN = require_platform_permission(RUN_TASKS_PERMISSION)


def _tasks(db: Session) -> schemas.ScheduledTaskList:
    return schemas.ScheduledTaskList(data=[schemas.ScheduledTask(**t) for t in tasks_service.list_jobs(db)])


@router.get("/scheduled-tasks", response_model=schemas.ScheduledTaskList)
def scheduled_tasks(_user: User = Depends(_RUN), db: Session = Depends(get_db)) -> schemas.ScheduledTaskList:
    return _tasks(db)


@router.post("/scheduled-tasks/{job}/run", response_model=schemas.ScheduledTaskList)
def run_scheduled_task(job: str, _user: User = Depends(_RUN), db: Session = Depends(get_db)) -> schemas.ScheduledTaskList:
    try:
        tasks_service.run_now(job)
    except P3Error as exc:
        raise HTTPException(exc.status_code, {"code": exc.code, "message": exc.message})
    db.expire_all()
    return _tasks(db)
