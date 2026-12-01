"""Planner 3D admin Jobs list + read-only detail (SS-PLANNER3D-JOBS-LIST).

One service behind two doors: the tenant view (``tenant_id`` = the JWT tenant)
and the platform operator view (``tenant_id=None``, all tenants, reachable only
from the platform-gated router). Read-only: nothing here writes.

Reuses: ``job_service._fetch`` (tenant-scoped blob read), ``job_service.report_costs``
(per-candidate US$), ``gateway_service._wire_role`` / ``_z`` (the consumer's file
roles + ISO-Z), ``signed_files.signed_url`` (the gateway's fresh signed links) and
the core ``filter_translator``.
"""
from __future__ import annotations

import io
from typing import List, Optional, Sequence, Tuple

from PIL import Image
from sqlalchemy.orm import Session

from app.schemas.filters import FilterGroup
from app.services.filter_translator import FilterError, translate_filter

from .. import schemas
from ..models import DIRECTION_OUT, KIND_MODEL, P3Job, P3JobFile
from ..repositories import job_admin_repository as admin_repo
from ..repositories import job_repository as repo
from . import gateway_service, job_service, signed_files
from .errors import P3Error

THUMB_SIDE = 320
THUMB_MAX_PIXELS = 40_000_000
_IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp")


class ListParams:
    def __init__(
        self,
        *,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "desc",
        filter_json: Optional[str] = None,
    ) -> None:
        self.search = search
        self.sort_by = sort_by
        self.sort_dir = sort_dir
        self.filter_json = filter_json


def _bad(message: str) -> P3Error:
    return P3Error(422, "invalid_query", message)


def _query(db: Session, tenant_id: Optional[str], params: ListParams):
    all_tenants = tenant_id is None
    clause = None
    if params.filter_json:
        try:
            group = FilterGroup.model_validate_json(params.filter_json)
        except ValueError as exc:
            raise _bad("Invalid filter.") from exc
        try:
            clause = translate_filter(group, admin_repo.filter_columns(all_tenants))
        except FilterError as exc:
            raise _bad(str(exc)) from exc
    sort_expr = None
    if params.sort_by:
        allowed = admin_repo.SORT_COLUMNS + (("tenant",) if all_tenants else ())
        if params.sort_by not in allowed:
            raise _bad(f"Cannot sort by {params.sort_by}.")
        sort_expr = admin_repo.sort_expression(db, params.sort_by)
    q = admin_repo.base_query(db, tenant_id)
    return admin_repo.apply(
        db, q, search=params.search, clause=clause, sort_expr=sort_expr, sort_desc=params.sort_dir != "asc"
    )


# ── presenters ──────────────────────────────────────────────────────────────

def _duration(job: P3Job) -> Optional[float]:
    if job.started_at is None or job.finished_at is None:
        return None
    return max(0.0, round((job.finished_at - job.started_at).total_seconds(), 1))


def _rows(db: Session, jobs: Sequence[P3Job], all_tenants: bool) -> List[schemas.AdminJobRow]:
    counts = admin_repo.candidate_counts(db, jobs)
    keys = admin_repo.key_names(db, jobs)
    users = admin_repo.user_names(db, jobs)
    tenants = admin_repo.tenant_names(db, jobs) if all_tenants else {}
    out = []
    for job in jobs:
        params = job.params_json or {}
        if job.api_key_id:
            via, by = "key", keys.get((job.tenant_id, job.api_key_id))
        elif job.created_by_user_id:
            via, by = "user", users.get((job.tenant_id, job.created_by_user_id))
        else:
            via, by = None, None
        out.append(
            schemas.AdminJobRow(
                id=job.id,
                tenantId=job.tenant_id if all_tenants else None,
                tenantName=tenants.get(job.tenant_id) if all_tenants else None,
                kind=job.kind,
                status=job.status,
                engine=job.engine,
                productCode=params.get("productCode"),
                submittedBy=by,
                submittedVia=via,
                createdAt=job.created_at,
                startedAt=job.started_at,
                finishedAt=job.finished_at,
                durationSeconds=_duration(job),
                attempts=job.attempts or 0,
                costUsd=job.cost_usd,
                candidates=counts.get(job.id, 0) if job.kind == KIND_MODEL else None,
                error=(
                    schemas.AdminJobError(code=job.error_code, message=job.error_message or "")
                    if job.error_code
                    else None
                ),
            )
        )
    return out


# ── list / at / detail ──────────────────────────────────────────────────────

def list_jobs(
    db: Session, tenant_id: Optional[str], params: ListParams, page_index: int, page_size: int
) -> schemas.AdminJobList:
    rows, total = admin_repo.page(_query(db, tenant_id, params), page_index, page_size)
    return schemas.AdminJobList(data=_rows(db, rows, tenant_id is None), total=total, page=page_index)


def job_at(db: Session, tenant_id: Optional[str], params: ListParams, index: int) -> schemas.AdminJobAt:
    row, total = admin_repo.at(_query(db, tenant_id, params), index)
    job = _rows(db, [row], tenant_id is None)[0] if row is not None else None
    return schemas.AdminJobAt(job=job, total=total)


def _job(db: Session, tenant_id: Optional[str], job_id: str) -> P3Job:
    job = admin_repo.get(db, tenant_id, job_id)
    if job is None:
        raise P3Error(404, "job_not_found", "Job not found.")
    return job


def _is_result(job: P3Job, row: P3JobFile) -> bool:
    """The files a person opens: a model job's candidate .glb, every render /
    convert output. ``candidate-N.json`` is the engine's own report."""
    if row.direction != DIRECTION_OUT:
        return False
    return not (job.kind == KIND_MODEL and not row.name.endswith(".glb"))


def get_job(db: Session, tenant_id: Optional[str], job_id: str) -> schemas.AdminJobDetail:
    job = _job(db, tenant_id, job_id)
    row = _rows(db, [job], tenant_id is None)[0]
    params = job.params_json or {}
    costs = job_service.report_costs(db, job) if job.kind == KIND_MODEL else {}
    inputs = [
        schemas.AdminJobFile(name=f.name, role=f.role, mime=f.mime, size=f.size)
        for f in repo.in_files(db, job.tenant_id, job.id)
    ]
    outputs = sorted(
        (
            schemas.AdminJobFile(
                name=f.name,
                role=gateway_service._wire_role(job.kind, f.name, f.role),
                mime=f.mime,
                size=f.size,
                approved=job.approved_candidate == f.name,
                costUsd=costs.get(f.name),
            )
            for f in repo.out_files(db, job.tenant_id, job.id)
            if _is_result(job, f)
        ),
        key=lambda f: f.name,
    )
    dims = params.get("dimensionsMm")
    return schemas.AdminJobDetail(
        **row.model_dump(),
        company=params.get("company"),
        dimensionsMm=dims if isinstance(dims, dict) else None,
        computeSeconds=job.gpu_seconds,
        approvedCandidate=job.approved_candidate,
        sourceJobId=job.source_job_id,
        inputs=inputs,
        outputs=outputs,
    )


def _file(db: Session, tenant_id: Optional[str], job_id: str, name: str) -> Tuple[P3Job, P3JobFile]:
    job = _job(db, tenant_id, job_id)
    row = repo.find_file(db, job.tenant_id, job.id, name)
    if row is None:
        raise P3Error(404, "file_not_found", "File not found.")
    return job, row


def file_link(db: Session, tenant_id: Optional[str], job_id: str, name: str) -> schemas.AdminFileLink:
    """A fresh signed link (the gateway's, 1 hour) for a result file only:
    inputs never get a bearer-less link."""
    job, row = _file(db, tenant_id, job_id, name)
    if not _is_result(job, row):
        raise P3Error(404, "file_not_found", "File not found.")
    url, expires = signed_files.signed_url(row.id)
    return schemas.AdminFileLink(url=url, expiresAt=gateway_service._z(expires))


def _thumb(data: bytes) -> bytes:
    with Image.open(io.BytesIO(data)) as img:
        # Size check BEFORE decoding: a tiny file can claim a huge canvas
        # (Pillow only refuses far above this), and thumbnails decode per view.
        if max(img.size) > job_service.MAX_SIDE_PX * 2 or img.size[0] * img.size[1] > THUMB_MAX_PIXELS:
            raise ValueError("image too large for a preview")
        img.draft("RGB", (THUMB_SIDE, THUMB_SIDE))
        img.thumbnail((THUMB_SIDE, THUMB_SIDE))
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return buf.getvalue()


def file_bytes(
    db: Session, tenant_id: Optional[str], job_id: str, name: str, thumb: bool
) -> Tuple[bytes, str]:
    """``(bytes, mime)``; ``thumb`` = a small PNG of an image file."""
    job, row = _file(db, tenant_id, job_id, name)
    data, mime = job_service._fetch(db, job.tenant_id, row)
    if not thumb:
        return data, mime
    if row.mime not in _IMAGE_MIMES:
        raise P3Error(404, "file_not_found", "File not found.")
    try:
        return _thumb(data), "image/png"
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise P3Error(404, "file_not_found", "File not found.") from exc

