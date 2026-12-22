"""Company codes of the public planner (PLANNER-3D-PUBLIC-S1, contract 7.1 and 9).

``resolve_public`` is the ONE query in the module with no ``tenant_id``: it reads the
unique lookup form of the code, and everything after it is scoped to the tenant it
returns. Unknown code, inactive company, switch off, module off or tenant suspended all
give ``None`` - the router answers the same 404 for every case (no enumeration).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.tenant import Tenant

from ..gateway_auth import module_enabled
from ..models import COMPANY_CODE_MAX, P3Company
from . import settings_service
from .errors import P3Error

CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,%d}$" % COMPANY_CODE_MAX)


@dataclass(frozen=True)
class PublicPlanner:
    tenant_id: str
    company_id: str
    code: str
    display_name: str


def lookup_form(code: str) -> str:
    return code.strip().lower()


def valid_code(code: Optional[str]) -> bool:
    return bool(code) and bool(CODE_RE.match(code.strip()))


def resolve_public(db: Session, code: str) -> Optional[PublicPlanner]:
    """The public bathroom planner's company, or None (one same miss for every reason)."""
    return _resolve(db, code, settings_service.public_planner_enabled)


def resolve_studio_public(db: Session, code: str) -> Optional[PublicPlanner]:
    """The public designer page's company: the same gate on its own switch."""
    return _resolve(db, code, settings_service.studio_public_enabled)


def _resolve(db: Session, code: str, switch: Callable[[Session, str], bool]) -> Optional[PublicPlanner]:
    if not valid_code(code):
        return None
    company = db.query(P3Company).filter(P3Company.code_lookup == lookup_form(code)).first()
    if company is None or not company.active:
        return None
    if not module_enabled(db, company.tenant_id):
        return None
    if not switch(db, company.tenant_id):
        return None
    tenant = db.get(Tenant, company.tenant_id)
    name = (company.display_name or "").strip() or (tenant.name if tenant else "")
    return PublicPlanner(company.tenant_id, company.id, company.code, name)


# ── operator registry (contract 8) ──────────────────────────────────────────

def list_for_tenant(db: Session, tenant_id: str) -> List[P3Company]:
    return (
        db.query(P3Company).filter(P3Company.tenant_id == tenant_id).order_by(P3Company.code_lookup).all()
    )


def register(db: Session, tenant_id: str, code: str, display_name: Optional[str]) -> P3Company:
    if db.get(Tenant, tenant_id) is None:
        raise P3Error(404, "tenant", "Not found.")
    form = _checked_form(db, code)
    row = P3Company(
        tenant_id=tenant_id,
        code=code.strip(),
        code_lookup=form,
        display_name=(display_name or "").strip()[:200] or None,
        active=True,
    )
    db.add(row)
    commit_or_409(db)
    db.refresh(row)
    return row


CODE_RULE = "Use 1 to 32 letters, digits, - or _."
CODE_TAKEN = "This code is already registered."


def _checked_form(db: Session, code: Optional[str], exclude_id: Optional[str] = None) -> str:
    """The ONE code rule (operator registry and tenant settings): valid shape, and its
    lookup form free across every tenant (case-insensitive), ``exclude_id`` aside."""
    if not valid_code(code):
        raise P3Error(422, "code", CODE_RULE)
    form = lookup_form(code)
    q = db.query(P3Company.id).filter(P3Company.code_lookup == form)
    if exclude_id:
        q = q.filter(P3Company.id != exclude_id)
    if q.first() is not None:
        raise P3Error(409, "code", CODE_TAKEN)
    return form


def commit_or_409(db: Session) -> None:
    """Commit; a concurrent save that took the same code meanwhile (unique index) is 409."""
    _or_409(db.commit, db)


def _or_409(step, db: Session) -> None:
    try:
        step()
    except IntegrityError:
        db.rollback()
        raise P3Error(409, "code", CODE_TAKEN)


# ── the tenant's own link code (PLANNER-CODE-SETTING) ───────────────────────

def tenant_code_row(db: Session, tenant_id: str) -> Optional[P3Company]:
    """The company row the tenant's Settings field shows and edits: its first one."""
    return (
        db.query(P3Company).filter(P3Company.tenant_id == tenant_id)
        .order_by(P3Company.created_at, P3Company.id).first()
    )


def tenant_code(db: Session, tenant_id: str) -> Optional[str]:
    row = tenant_code_row(db, tenant_id)
    return row.code if row is not None else None


def set_tenant_code(db: Session, tenant_id: str, code: Optional[str]) -> None:
    """Create or rename the tenant's own link code, in the caller's transaction (no commit).
    ``None`` = keep. A blank code with nothing stored = keep; blank over a stored code = 422
    (the public switch turns the page off). Only the tenant's own row is ever touched; the
    active flag an operator set is kept."""
    if code is None:
        return
    row = tenant_code_row(db, tenant_id)
    if not code.strip():
        if row is None:
            return
        raise P3Error(422, "code", CODE_RULE)
    form = _checked_form(db, code, exclude_id=row.id if row is not None else None)
    if row is None:
        db.add(P3Company(tenant_id=tenant_id, code=code.strip(), code_lookup=form, active=True))
    else:
        row.code = code.strip()
        row.code_lookup = form
    # flushed here so a concurrent save of the same code is a 409 now, not a 500 at a
    # later autoflush; the unique row lock then holds until the caller commits
    _or_409(db.flush, db)


def update(db: Session, tenant_id: str, company_id: str, *, display_name: Optional[str], active: Optional[bool]) -> P3Company:
    row = (
        db.query(P3Company).filter(P3Company.tenant_id == tenant_id, P3Company.id == company_id).first()
    )
    if row is None:
        raise P3Error(404, "company", "Not found.")
    if display_name is not None:
        row.display_name = display_name.strip()[:200] or None
    if active is not None:
        row.active = bool(active)
    db.commit()
    db.refresh(row)
    return row


def shown_name(db: Session, planner: PublicPlanner) -> str:
    """The name the page shows for the company: its display name, else the tenant's, else
    the tenant's app name. The ONE source for the header and the consent sentence."""
    if planner.display_name:
        return planner.display_name
    from app.services.branding_service import BrandingService

    return (BrandingService(db).get(planner.tenant_id).get("appName") or "").strip()


def public_config(db: Session, planner: PublicPlanner) -> dict:
    """What the public page may show about the company: its display name, the tenant's
    own logo and primary colour (white-label: never the platform's). No ids, no codes,
    no tenant fields beyond these three (AC-20)."""
    from app.services.branding_service import BrandingService

    branding = BrandingService(db).get(planner.tenant_id)
    tokens = branding.get("tokens") or {}
    light = tokens.get("light") if isinstance(tokens, dict) else None
    colour = light.get("primary") if isinstance(light, dict) else None
    app_name = (branding.get("appName") or "").strip()
    from .design_service import consent_sentence

    name = planner.display_name or app_name  # == shown_name(db, planner), branding already read
    return {
        "displayName": name,
        "logoUrl": branding.get("logoUrl"),
        "primaryColor": colour if isinstance(colour, str) else None,
        "rendersEnabled": settings_service.renders_enabled(db, planner.tenant_id),
        # PLANNER-3D-PUB-S3: the one consent tick of the Save dialog, naming the company.
        "consentText": consent_sentence(name),
    }
