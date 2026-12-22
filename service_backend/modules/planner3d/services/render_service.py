"""Render of a saved design from the public planner (PLANNER-3D-PUB-S5, contract 3.4 / 7.3).

Render only after Save: a render names a saved design and draws its CURRENT revision from
the captures stored at that Save. The job is an ordinary ``render`` job (the staff / worker
pipeline of S1): its inputs are copies of the captures, SS re-runs ``product_diff`` on the
result and a render with an altered product is never delivered. The paid engine is never
used for a public render; with no worker configured the in-process stub runs it.

Order of the public checks (router + here): per-IP limit and company (uniform 404), the
render limit per IP, the edit token (uniform 404), Render switched on for the tenant, the
body, the view, then the per-design and per-tenant-day budgets.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import CAPTURE_VIEWS, KIND_RENDER, P3Design, P3Job, STATUS_SUCCEEDED
from . import capture_service, design_service, gateway_service, job_service, settings_service, sniff
from .company_service import PublicPlanner
from .errors import P3Error

BODY_KEYS = {"view", "prompt"}
FILE_ORDER = {"before": 0, "render": 1}
MAX_PROMPT = job_service.MAX_PROMPT


def _invalid(field: str) -> P3Error:
    return P3Error(422, "invalid_render", "The render request is not valid.", {"fields": [field]})


def _clean(body: Any) -> Dict[str, Any]:
    if not isinstance(body, dict) or set(body) - BODY_KEYS:
        raise _invalid("body")
    view = body.get("view")
    if view not in CAPTURE_VIEWS:
        raise _invalid("view")
    prompt = body.get("prompt", "")
    if prompt is None:
        prompt = ""
    if not isinstance(prompt, str) or len(prompt) > MAX_PROMPT:
        raise _invalid("prompt")
    return {"view": view, "prompt": design_service._clean_name(prompt)}


def _day_start() -> datetime:
    return datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)


def _check_budgets(db: Session, tenant_id: str, design_id: str) -> None:
    per_design = (
        db.query(func.count(P3Job.id))
        .filter(P3Job.tenant_id == tenant_id, P3Job.kind == KIND_RENDER, P3Job.design_id == design_id)
        .scalar()
    ) or 0
    if per_design >= settings_service.public_renders_per_design(db, tenant_id):
        raise P3Error(429, "rate_limited", "This design has reached its number of pictures.")
    today = (
        db.query(func.count(P3Job.id))
        .filter(
            P3Job.tenant_id == tenant_id,
            P3Job.kind == KIND_RENDER,
            P3Job.design_id.isnot(None),
            P3Job.created_at >= _day_start(),
        )
        .scalar()
    ) or 0
    if today >= settings_service.public_daily_renders(db, tenant_id):
        raise P3Error(429, "rate_limited", "Too many pictures were made today. Try again tomorrow.")


def start(db: Session, planner: PublicPlanner, design_id: str, token: Optional[str], body: Any) -> Dict[str, Any]:
    design = design_service.find_for_editor(db, planner, design_id, token)
    if not settings_service.renders_enabled(db, planner.tenant_id):
        raise P3Error(409, "renders_unavailable", "Pictures are not available right now.")
    clean = _clean(body)
    captures = capture_service.for_view(db, planner.tenant_id, design.id, design.revision, clean["view"])
    if set(captures) != {"scene", "depth", "mask"}:
        raise P3Error(422, "view_not_saved", "This view was not saved with the design.")
    try:
        inputs = [
            (f"{role}.png", f"{role}.png", capture_service.fetch(db, captures[role]), sniff.MIME_PNG)
            for role in ("scene", "mask", "depth")
        ]
    except Exception:  # noqa: BLE001 - a blob gone after a concurrent Save again is "not saved", never a 500
        raise P3Error(422, "view_not_saved", "This view was not saved with the design.")
    # Count and insert under the design row's lock, so two renders at once cannot both pass
    # the last place of the budget (SQLite ignores the lock; Postgres holds it to the commit).
    design_service.lock_design(db, planner.tenant_id, design.id)
    _check_budgets(db, planner.tenant_id, design.id)
    out = job_service._create_with_inputs(
        db,
        planner.tenant_id,
        None,
        KIND_RENDER,
        {"prompt": clean["prompt"], "seed": None, "view": clean["view"], "productCodes": _codes_in_view(design, captures["mask"])},
        inputs,
        design=(design.id, design.revision, clean["view"]),
    )
    return read(db, planner, design.id, token, out.id)


def read(db: Session, planner: PublicPlanner, design_id: str, token: Optional[str], job_id: str) -> Dict[str, Any]:
    design = design_service.find_for_editor(db, planner, design_id, token)
    job = (
        db.query(P3Job)
        .filter(
            P3Job.tenant_id == planner.tenant_id,
            P3Job.design_id == design.id,
            P3Job.kind == KIND_RENDER,
            P3Job.id == job_id,
        )
        .first()
        if isinstance(job_id, str) and len(job_id) <= 64
        else None
    )
    if job is None:
        raise P3Error(404, "not_found", design_service.NOT_FOUND_MESSAGE)
    return present(db, job)


def present(db: Session, job: P3Job) -> Dict[str, Any]:
    """The render object of the public routes. No engine, no ids beyond the job id."""
    # Always before, then render: the stored rows carry no order of their own.
    files = sorted(
        (
            {"role": f["role"], "url": f["url"], "expiresAt": f["expiresAt"]}
            for f in gateway_service.result_files(db, job)
        ),
        key=lambda f: FILE_ORDER.get(f["role"], len(FILE_ORDER)),
    )
    return {
        "jobId": job.id,
        "status": job.status,
        "view": job.view,
        "revision": job.design_revision,
        "prompt": (job.params_json or {}).get("prompt") or "",
        "files": files,
        "products": products_of(db, job),
        "error": gateway_service.error_out(job),
    }


def design_of(db: Session, job: P3Job) -> Optional[P3Design]:
    if not job.design_id:
        return None
    return db.query(P3Design).filter(P3Design.tenant_id == job.tenant_id, P3Design.id == job.design_id).first()


def _codes_in_view(design: P3Design, mask: Any) -> List[str]:
    """Product codes of the lines the view's mask marks, in line order, one per code. Kept on
    the job at submit, so a later Save again (which replaces the captures) cannot change it."""
    in_view = set(mask.mask_colours_json or {})
    codes: List[str] = []
    for line in design.lines_json or []:
        code = line.get("productCode")
        if line.get("lineId") in in_view and isinstance(code, str) and code not in codes:
            codes.append(code)
    return codes


def products_of(db: Session, job: P3Job) -> List[Dict[str, Any]]:
    """The products in the rendered view, each ``unchanged: true``: listed only for a
    succeeded job, and a job succeeds only when SS's own product check found no changed
    product pixel (contract 3.4)."""
    if job.status != STATUS_SUCCEEDED or not job.design_id:
        return []
    codes = (job.params_json or {}).get("productCodes") or []
    return [{"productCode": c, "unchanged": True} for c in codes if isinstance(c, str)]
