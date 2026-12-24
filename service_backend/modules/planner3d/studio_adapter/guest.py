"""Public studio guest (SS-STUDIO-ADAPTER-S4 G3, contract 3.10).

``start`` opens one new empty design for an anonymous visitor and answers a guest token scoped to it.
The company code goes through ``company_service.resolve_studio_public``: unknown code, inactive company,
planner3d off or the tenant's "Public designer page" switch off all answer the SAME 404,
so codes cannot be enumerated. The per-IP throttle runs in the router before this; the workspace's daily cap
(``p3_settings.studio_daily_starts``) runs here, after the 404. ``ref`` is the salesperson code on the link, as on
today's public planner: a bad one is dropped, never refused.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import P3StudioDesign
from ..services import company_service, settings_service
from ..services.design_service import REF_RE
from ..services.errors import P3Error
from . import auth, designs

SOURCE_MAX = 64
NOT_AVAILABLE = "This page is not available."


def _check_daily_starts(db: Session, tenant_id: str) -> None:
    """Holds the tenant's settings row until the design is committed, so starts at the same moment count one by one."""
    cap = settings_service.studio_daily_starts(db, tenant_id, lock=True)
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    count = (
        db.query(func.count(P3StudioDesign.id))
        .filter(P3StudioDesign.tenant_id == tenant_id, P3StudioDesign.guest.is_(True), P3StudioDesign.created_at >= today)
        .scalar()
    ) or 0
    if count >= cap:
        raise P3Error(429, "rate_limited", "Too many designs were started today. Try again tomorrow.")


def hourly_limit(db: Session, body: Any) -> Optional[int]:
    """The starts one connection has per hour at the body's company; None (the fixed, low number) when that page is not
    open, so trying company codes stays slow."""
    company = body.get("company") if isinstance(body, dict) else None
    planner = company_service.resolve_studio_public(db, company.strip()) if isinstance(company, str) else None
    return settings_service.studio_hourly_starts(db, planner.tenant_id) if planner else None


def start(db: Session, body: Any) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    company = b.get("company")
    if not isinstance(company, str) or not company.strip():
        raise designs.invalid("company", "Give the company code.")
    source = b.get("source")
    if source is not None and (not isinstance(source, str) or len(source) > SOURCE_MAX):
        raise designs.invalid("source", f"source is text of up to {SOURCE_MAX} characters.")
    planner = company_service.resolve_studio_public(db, company.strip())
    if planner is None:
        raise P3Error(404, "not_found", NOT_AVAILABLE)
    _check_daily_starts(db, planner.tenant_id)
    code = b.get("ref")
    code = code.strip() if isinstance(code, str) else ""
    ref = designs.GUEST_REF_PREFIX + secrets.token_urlsafe(12)
    user = auth.StudioUser(planner.tenant_id, planner.company_id, planner.code, ref, auth.GUEST_NAME, "DESIGNER", guest=True)
    design = designs.create(db, user, None, planner_code=code if REF_RE.match(code) else None)
    return _answer(planner.tenant_id, planner.company_id, ref, design["id"])


def _answer(tenant_id: str, company_id: str, ref: str, design_id: str) -> Dict[str, Any]:
    token, expires = auth.guest_token(tenant_id, company_id, ref, design_id)
    return {"access_token": token, "expires_at": expires.isoformat().replace("+00:00", "Z"), "designId": design_id}


def resume(db: Session, user: auth.StudioUser) -> Dict[str, Any]:
    """The same visitor again (crew s40): a new token for the design their old one names, or 404 when it is gone. The visit
    counts as a change for the clean-up; a design a salesperson works on already is not touched."""
    row = designs.get_row(db, user, user.design_id or "", lock=True)
    if not row.guest or row.created_by_ref != user.user_ref:
        db.rollback()
        raise P3Error(404, "not_found", "Design not found.")
    design_id = row.id
    if not row.lead_ref:
        row.updated_at = datetime.now(timezone.utc)
    db.commit()
    return _answer(user.tenant_id, user.company_id, user.user_ref, design_id)
