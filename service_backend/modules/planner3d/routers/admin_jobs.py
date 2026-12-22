"""Shared HTTP surface of the admin Jobs list + detail (SS-PLANNER3D-JOBS-LIST).

Not a manifest router: ``staff.py`` mounts it at ``/planner3d/job-list`` (JWT
tenant, ``planner3d.jobs.read``) and ``platform.py`` at ``/platform/planner3d/jobs``
(platform tenant + ``tenants.read``, every tenant). ``scope(user)`` is the only
thing that differs: the user's tenant, or ``None`` for the operator. HTTP only.
"""
from __future__ import annotations

from typing import Callable, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User

from .. import schemas
from ..services import job_admin_service as svc
from ..services.errors import P3Error

_FILE_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox",
    "Cache-Control": "private, no-store",
}


def _http(exc: P3Error) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message})


def build(dependency: Callable[..., User], scope: Callable[[User], Optional[str]]) -> APIRouter:
    router = APIRouter()

    def _params(search, sort_by, sort_dir, filter) -> svc.ListParams:  # noqa: A002 - wire name
        return svc.ListParams(search=search, sort_by=sort_by, sort_dir=sort_dir, filter_json=filter)

    @router.get("", response_model=schemas.AdminJobList)
    def list_jobs(
        page: int = Query(0, ge=0),
        page_size: int = Query(25, ge=1, le=200),
        search: Optional[str] = Query(None, max_length=100),
        sort_by: Optional[str] = Query(None, max_length=32),
        sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
        filter: Optional[str] = Query(None, max_length=8000),  # noqa: A002 - wire name
        user: User = Depends(dependency),
        db: Session = Depends(get_db),
    ) -> schemas.AdminJobList:
        try:
            return svc.list_jobs(db, scope(user), _params(search, sort_by, sort_dir, filter), page, page_size)
        except P3Error as exc:
            raise _http(exc)

    @router.get("/at", response_model=schemas.AdminJobAt)
    def job_at(
        index: int = Query(0, ge=0),
        search: Optional[str] = Query(None, max_length=100),
        sort_by: Optional[str] = Query(None, max_length=32),
        sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
        filter: Optional[str] = Query(None, max_length=8000),  # noqa: A002 - wire name
        user: User = Depends(dependency),
        db: Session = Depends(get_db),
    ) -> schemas.AdminJobAt:
        try:
            return svc.job_at(db, scope(user), _params(search, sort_by, sort_dir, filter), index)
        except P3Error as exc:
            raise _http(exc)

    @router.get("/{job_id}", response_model=schemas.AdminJobDetail)
    def get_job(job_id: str, user: User = Depends(dependency), db: Session = Depends(get_db)) -> schemas.AdminJobDetail:
        try:
            return svc.get_job(db, scope(user), job_id)
        except P3Error as exc:
            raise _http(exc)

    @router.get("/{job_id}/files/{name}/link", response_model=schemas.AdminFileLink)
    def file_link(
        job_id: str, name: str, user: User = Depends(dependency), db: Session = Depends(get_db)
    ) -> schemas.AdminFileLink:
        try:
            return svc.file_link(db, scope(user), job_id, name)
        except P3Error as exc:
            raise _http(exc)

    @router.get("/{job_id}/files/{name}")
    def file_bytes(
        job_id: str,
        name: str,
        variant: Optional[str] = Query(None, pattern="^thumb$"),
        user: User = Depends(dependency),
        db: Session = Depends(get_db),
    ) -> Response:
        try:
            data, mime = svc.file_bytes(db, scope(user), job_id, name, thumb=variant == "thumb")
        except P3Error as exc:
            raise _http(exc)
        headers = {**_FILE_HEADERS, "Content-Disposition": f'inline; filename="{name}"'}
        return Response(content=data, media_type=mime, headers=headers)

    return router
