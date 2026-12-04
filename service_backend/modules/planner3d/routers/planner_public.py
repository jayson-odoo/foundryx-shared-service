"""Public bathroom planner ``/public/planner3d/{company}`` (contract 7; PLANNER-3D-PUBLIC-S1).

No sign-in. Every request: per-IP throttle (own bucket ``planner3d_public``), then the
company code resolves to ONE tenant (``company_service.resolve_public``). Unknown code,
inactive company, switch off (the default), module off or tenant suspended all answer
the SAME 404 ``not_found`` (no enumeration). Responses carry display data only: no ids,
no tenant id or slug as a field (the logo link is the tenant's public
branding asset URL, which names its host slug, as the public branding route always has),
no internal fields. HTTP only; the work is in the services.
"""
from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db
from app.services.throttle import Throttled, ThrottleService, client_ip

from ..services import catalogue_service, company_service, design_service
from ..services.errors import P3Error

router = APIRouter()

_NOT_FOUND = ("not_found", "This page is not available.")


def _planner(request: Request, company: str, db: Session) -> company_service.PublicPlanner:
    throttle = ThrottleService(db)
    ip = client_ip(request)
    try:
        throttle.enforce_planner3d_public(ip=ip)
    except Throttled as exc:
        raise ApiError(429, "rate_limited", "Too many requests. Try again shortly.").with_retry_after(
            exc.retry_after_seconds
        )
    throttle.record_planner3d_public_request(ip=ip)
    planner = company_service.resolve_public(db, company)
    if planner is None:
        raise ApiError(404, *_NOT_FOUND)
    return planner


def _unavailable() -> ApiError:
    return ApiError(503, "catalogue_unavailable", "The product list is not available right now.")


@router.get("/{company}/config")
def get_config(company: str, request: Request, db: Session = Depends(get_db)):
    planner = _planner(request, company, db)
    return company_service.public_config(db, planner)


@router.get("/{company}/catalogue/products")
async def get_products(company: str, request: Request, db: Session = Depends(get_db)):
    planner = await run_in_threadpool(_planner, request, company, db)
    try:
        return await run_in_threadpool(catalogue_service.products, db, planner.tenant_id, planner.code)
    except catalogue_service.CatalogueUnavailable:
        raise _unavailable()


@router.get("/{company}/catalogue/categories")
async def get_categories(company: str, request: Request, db: Session = Depends(get_db)):
    planner = await run_in_threadpool(_planner, request, company, db)
    try:
        return await run_in_threadpool(catalogue_service.categories, db, planner.tenant_id, planner.code)
    except catalogue_service.CatalogueUnavailable:
        raise _unavailable()


# ── Save, save again, share link (PLANNER-3D-PUB-S3, contract 7.3) ──────────

def _api(exc: P3Error) -> ApiError:
    return ApiError(exc.status_code, exc.code, exc.message, exc.details)


def _save_throttle(request: Request, db: Session) -> None:
    """10 Save attempts per IP per hour, refused ones included (own bucket)."""
    throttle = ThrottleService(db)
    ip = client_ip(request)
    try:
        throttle.enforce_planner3d_save(ip=ip)
    except Throttled as exc:
        raise ApiError(429, "rate_limited", "Too many saves. Try again later.").with_retry_after(
            exc.retry_after_seconds
        )
    throttle.record_planner3d_save(ip=ip)


# A Save body is the 512 KB scene plus a few KB of room, lines and contact: anything over this
# is refused while streaming, before it is parsed (this route is not under the gateway body cap).
BODY_MAX_BYTES = 640 * 1024


def _too_large() -> ApiError:
    return ApiError(413, "body_too_large", "The design is too large to save.")


async def _body(request: Request):
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > BODY_MAX_BYTES:
        raise _too_large()
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > BODY_MAX_BYTES:
            raise _too_large()
    try:
        return json.loads(bytes(raw))
    except Exception:  # noqa: BLE001 - a malformed body is a 422, never a 500
        raise ApiError(422, "invalid_design", "The design could not be read.", {"fields": ["body"]})


def _run(fn, *args):
    try:
        return fn(*args)
    except P3Error as exc:
        raise _api(exc)
    except catalogue_service.CatalogueUnavailable:
        raise _unavailable()


@router.post("/{company}/designs", status_code=201)
async def create_design(company: str, request: Request, db: Session = Depends(get_db)):
    # Order: per-IP limit and company (uniform 404), then the Save limit, and only then the body.
    planner = await run_in_threadpool(_planner, request, company, db)
    await run_in_threadpool(_save_throttle, request, db)
    body = await _body(request)
    saved = await run_in_threadpool(_run, design_service.create, db, planner, body)
    return saved.out()


@router.put("/{company}/designs/{design_id}")
async def update_design(
    company: str,
    design_id: str,
    request: Request,
    db: Session = Depends(get_db),
    edit_token: Optional[str] = Header(default=None, alias="X-Planner3d-Edit-Token"),
):
    # Order: per-IP limit and company (uniform 404), then the Save limit, and only then the body.
    planner = await run_in_threadpool(_planner, request, company, db)
    await run_in_threadpool(_save_throttle, request, db)
    body = await _body(request)
    saved = await run_in_threadpool(_run, design_service.update, db, planner, design_id, edit_token, body)
    return saved.out()


@router.get("/{company}/designs/{design_id}")
def get_design(company: str, design_id: str, request: Request, db: Session = Depends(get_db)):
    planner = _planner(request, company, db)
    return _run(design_service.read, db, planner, design_id)
