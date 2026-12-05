"""Platform operator view of every tenant's 3D Planner jobs (SS-PLANNER3D-JOBS-LIST).

``"public": true`` in the manifest only skips the per-tenant module gate (the
platform tenant can never install a module); the double lock
``require_platform_permission("tenants.read")`` (platform tenant + key) guards
every route. Read-only. HTTP only.
"""
from __future__ import annotations

from fastapi import APIRouter

from app.dependencies import require_platform_permission

from . import admin_jobs

router = APIRouter()
router.include_router(
    admin_jobs.build(require_platform_permission("tenants.read"), lambda _user: None), prefix="/jobs"
)
