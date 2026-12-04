"""Operator registry of public-planner company codes (PLANNER-3D-PUBLIC-S1, contract 8).

A company code is one global namespace (``/p/<code>/planner``), so only a platform
operator binds a code to a tenant: ``require_platform_permission`` (key AND platform
membership). Mounted ``public`` in the manifest because the platform tenant does not
install the module; the dependency below is the gate. HTTP only.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db
from app.dependencies import require_platform_permission
from app.models.user import User

from ..services import company_service
from ..services.errors import P3Error

router = APIRouter()

# Contract section 1 and 8: the existing platform key for operating a tenant's modules.
MANAGE = "tenants.manage_modules"


class CompanyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)
    id: str
    tenantId: str = Field(validation_alias="tenant_id")
    code: str
    displayName: Optional[str] = Field(default=None, validation_alias="display_name")
    active: bool


class CompanyCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    displayName: Optional[str] = Field(default=None, max_length=200)


class CompanyUpdate(BaseModel):
    displayName: Optional[str] = Field(default=None, max_length=200)
    active: Optional[bool] = None


def _api(exc: P3Error) -> ApiError:
    return ApiError(exc.status_code, exc.code, exc.message, getattr(exc, "details", None))


@router.get("/tenants/{tenant_id}/companies", response_model=list[CompanyOut])
def list_companies(
    tenant_id: str,
    db: Session = Depends(get_db),
    _user: User = Depends(require_platform_permission(MANAGE)),
):
    return company_service.list_for_tenant(db, tenant_id)


@router.post("/tenants/{tenant_id}/companies", response_model=CompanyOut, status_code=201)
def create_company(
    tenant_id: str,
    body: CompanyCreate,
    db: Session = Depends(get_db),
    _user: User = Depends(require_platform_permission(MANAGE)),
):
    try:
        return company_service.register(db, tenant_id, body.code, body.displayName)
    except P3Error as exc:
        raise _api(exc)


@router.patch("/tenants/{tenant_id}/companies/{company_id}", response_model=CompanyOut)
def update_company(
    tenant_id: str,
    company_id: str,
    body: CompanyUpdate,
    db: Session = Depends(get_db),
    _user: User = Depends(require_platform_permission(MANAGE)),
):
    try:
        return company_service.update(db, tenant_id, company_id, display_name=body.displayName, active=body.active)
    except P3Error as exc:
        raise _api(exc)
