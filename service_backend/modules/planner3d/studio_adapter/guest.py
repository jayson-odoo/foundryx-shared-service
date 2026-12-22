"""Public studio guest (SS-STUDIO-ADAPTER-S4 G3, contract 3.10).

``start`` opens one new empty design for an anonymous visitor and answers a guest token scoped to it.
The company code goes through the public planner's own gate (``company_service.resolve_public``): unknown
code, inactive company, planner3d off or the tenant's public planner switch off all answer the SAME 404,
so codes cannot be enumerated. The per-IP throttle runs in the router before this.
"""
from __future__ import annotations

import secrets
from typing import Any, Dict

from sqlalchemy.orm import Session

from ..services import company_service
from ..services.errors import P3Error
from . import auth, designs

SOURCE_MAX = 64
NOT_AVAILABLE = "This page is not available."


def start(db: Session, body: Any) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    company = b.get("company")
    if not isinstance(company, str) or not company.strip():
        raise designs.invalid("company", "Give the company code.")
    source = b.get("source")
    if source is not None and (not isinstance(source, str) or len(source) > SOURCE_MAX):
        raise designs.invalid("source", f"source is text of up to {SOURCE_MAX} characters.")
    planner = company_service.resolve_public(db, company.strip())
    if planner is None:
        raise P3Error(404, "not_found", NOT_AVAILABLE)
    ref = designs.GUEST_REF_PREFIX + secrets.token_urlsafe(12)
    user = auth.StudioUser(planner.tenant_id, planner.company_id, planner.code, ref, auth.GUEST_NAME, "DESIGNER", guest=True)
    design = designs.create(db, user, None)
    token, expires = auth.guest_token(planner.tenant_id, planner.company_id, ref, design["id"])
    return {"access_token": token, "expires_at": expires.isoformat().replace("+00:00", "Z"), "designId": design["id"]}
