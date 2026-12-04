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

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db
from app.services.throttle import Throttled, ThrottleService, client_ip

from ..services import catalogue_service, company_service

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
