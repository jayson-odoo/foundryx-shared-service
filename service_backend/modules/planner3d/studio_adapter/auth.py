"""Studio sign-in: one-time launch tickets and the studio token (plan D2, D3).

The CRM asks for a ticket with its planner3d gateway key; the EDS copy trades it once, within 60 s, for a
studio token. The token is an HS256 JWT on a key DERIVED from ``jwt_secret`` (label ``planner3d-studio``),
so it can never pass as an SS user token and an SS user token never passes here. Each request re-checks
that the tenant may sign in, planner3d is active, the company code is active and the studio's switch
(staff or public, 3D Planner settings) is on.

Tickets and tokens are never logged; only a ticket's sha256 is stored.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

import jwt
from jwt import PyJWTError
from sqlalchemy.orm import Session

from app.config import settings

from ..gateway_auth import module_enabled
from ..models import P3Company, P3StudioTicket
from ..services import settings_service
from ..services.errors import P3Error
from .guest_cleanup import KEEP_DAYS

TICKET_SECONDS = 60
TOKEN_HOURS = 8
GUEST_HOURS = 24
GUEST_NAME = "Guest"
AUDIENCE = "planner3d-studio"
ROLES = ("DESIGNER", "ORG_ADMIN")
_ALG = "HS256"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _key() -> bytes:
    return hmac.new(settings.jwt_secret.encode(), AUDIENCE.encode(), hashlib.sha256).digest()


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _text(value: Any, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value[:limit] if value else None


@dataclass(frozen=True)
class StudioUser:
    tenant_id: str
    company_id: str
    company_code: str
    user_ref: str
    name: str
    role: str
    guest: bool = False
    design_id: Optional[str] = None


# What a route lets a guest reach (G5): nothing (the default), the catalogue reads the editor needs, or the
# guest's own design (the route passes the design id). Checked in ONE place, ``resolve``.
GUEST_CATALOGUE = object()
_GUEST_DENIED = "Not available as a guest."


# ── tickets ─────────────────────────────────────────────────────────────────

def _lead(raw: Any) -> Optional[Dict[str, Optional[str]]]:
    """The optional CRM lead on a ticket (slice 3 D1): ``{id, code, customer, designId}``, or 422.
    ``designId`` is the design the CRM holds for the lead: a customer's own, to be opened (``contact.take_over``)."""
    if raw is None:
        return None
    bad = P3Error(422, "invalid_request", "lead needs an id (up to 64 characters), with an optional code, customer and designId.")
    if not isinstance(raw, dict):
        raise bad
    out: Dict[str, Optional[str]] = {}
    for field, limit, required in (("id", 64, True), ("code", 64, False), ("customer", 200, False), ("designId", 64, False)):
        value = raw.get(field)
        if value is None and not required:
            out[field] = None
            continue
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
            raise bad
        out[field] = value.strip()
    return out


def issue_ticket(db: Session, tenant_id: str, company: Any, user: Any, lead: Any = None) -> Tuple[str, datetime]:
    """A ticket for ``user`` of the key's tenant at company code ``company``."""
    code = _text(company, 64)
    row = None
    if code:
        row = (
            db.query(P3Company)
            .filter(P3Company.tenant_id == tenant_id, P3Company.code_lookup == code.lower())
            .first()
        )
    if row is None or not row.active:
        raise P3Error(404, "not_found", "No active company with this code for this key.")
    if not settings_service.studio_staff_enabled(db, tenant_id):
        raise P3Error(409, "designer_off", "The designer is not set up.")
    u = user if isinstance(user, dict) else {}
    ref, name, role = _text(u.get("id"), 100), _text(u.get("name"), 200), u.get("role")
    if not ref or not name or role not in ROLES:
        raise P3Error(422, "invalid_request", "user needs id, name and role (DESIGNER or ORG_ADMIN).")
    lead_json = _lead(lead)
    ticket = secrets.token_urlsafe(32)
    expires = _now() + timedelta(seconds=TICKET_SECONDS)
    db.add(P3StudioTicket(
        tenant_id=tenant_id, company_id=row.id, ticket_hash=_sha(ticket), user_ref=ref, user_name=name,
        role=role, expires_at=expires, lead_json=lead_json,
    ))
    db.commit()
    return ticket, expires


@dataclass(frozen=True)
class Launch:
    token: str
    expires: datetime
    tenant_id: str
    company_id: str
    user_ref: str
    lead: Optional[Dict[str, Optional[str]]]


def redeem(db: Session, ticket: Any) -> Optional[Launch]:
    """Spends the ticket and answers the studio token and what the ticket carried, or None when it is
    unknown, used or expired."""
    if not isinstance(ticket, str) or not 20 <= len(ticket) <= 200:
        return None
    now = _now()
    hashed = _sha(ticket)
    # One guarded UPDATE: of two concurrent redeems only one sees a row change.
    spent = (
        db.query(P3StudioTicket)
        .filter(P3StudioTicket.ticket_hash == hashed, P3StudioTicket.used_at.is_(None), P3StudioTicket.expires_at > now)
        .update({P3StudioTicket.used_at: now}, synchronize_session=False)
    )
    db.commit()
    if spent != 1:
        return None
    row = db.query(P3StudioTicket).filter(P3StudioTicket.ticket_hash == hashed).one()
    company = db.get(P3Company, row.company_id)
    if company is None or not company.active or not module_enabled(db, row.tenant_id):
        return None
    if not settings_service.studio_staff_enabled(db, row.tenant_id):
        return None
    expires = now + timedelta(hours=TOKEN_HOURS)
    claims = {
        "aud": AUDIENCE, "iat": int(now.timestamp()), "exp": int(expires.timestamp()),
        "tid": row.tenant_id, "cid": company.id, "sub": row.user_ref, "name": row.user_name, "role": row.role,
    }
    token = jwt.encode(claims, _key(), algorithm=_ALG)
    return Launch(token, expires, row.tenant_id, company.id, row.user_ref, row.lead_json)


def guest_token(tenant_id: str, company_id: str, user_ref: str, design_id: str) -> Tuple[str, datetime]:
    """A studio token for a public guest (G3): DESIGNER, scoped to ONE design by ``did``, 24 h."""
    now = _now()
    expires = now + timedelta(hours=GUEST_HOURS)
    claims = {
        "aud": AUDIENCE, "iat": int(now.timestamp()), "exp": int(expires.timestamp()), "tid": tenant_id,
        "cid": company_id, "sub": user_ref, "name": GUEST_NAME, "role": "DESIGNER", "guest": True, "did": design_id,
    }
    return jwt.encode(claims, _key(), algorithm=_ALG), expires


# ── per request ─────────────────────────────────────────────────────────────

def bearer(authorization: Optional[str]) -> Optional[str]:
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


def resolve(db: Session, authorization: Optional[str], guest_scope: Any = None, *, returning: bool = False) -> StudioUser:
    """The studio user of the request. 401 = no usable token, 403 = tenant/module/company off, or a guest
    outside ``guest_scope`` (None = no guest; ``GUEST_CATALOGUE``; or the design id the route acts on).
    ``returning`` is for ``guest.resume`` only: a visitor's token counts for ``KEEP_DAYS`` from its issue, although it has
    ended, and nobody else's does."""
    token = bearer(authorization)
    if token is None:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    try:
        claims = jwt.decode(token, _key(), algorithms=[_ALG], audience=AUDIENCE, options={"verify_exp": False, "verify_iat": False})
    except PyJWTError:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.") from None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or (not returning and exp <= _now().timestamp()):
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    tid, cid, sub, name, role = (claims.get(k) for k in ("tid", "cid", "sub", "name", "role"))
    if not all(isinstance(v, str) and v for v in (tid, cid, sub, name)) or role not in ROLES:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    guest, did = False, None
    if "guest" in claims or "did" in claims:
        did, iat = claims.get("did"), claims.get("iat")
        if (claims.get("guest") is not True or role != "DESIGNER" or not isinstance(did, str) or not did
                or len(did) > 64 or not isinstance(iat, (int, float)) or exp - iat > GUEST_HOURS * 3600):
            raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
        guest = True
    if returning and (not guest or claims["iat"] + KEEP_DAYS * 86400 <= _now().timestamp()):
        raise P3Error(401, "unauthorized", "Open the designer again from the link.")
    company = db.get(P3Company, cid)
    if company is None or company.tenant_id != tid or not company.active or not module_enabled(db, tid):
        raise P3Error(403, "forbidden", "The designer studio is not available for this company now.")
    switch = settings_service.studio_public_enabled if guest else settings_service.studio_staff_enabled
    if not switch(db, tid):
        raise P3Error(403, "forbidden", "The designer studio is not available for this company now.")
    if guest and not returning:
        if guest_scope is None or (guest_scope is not GUEST_CATALOGUE and guest_scope != did):
            raise P3Error(403, "forbidden", _GUEST_DENIED)
    return StudioUser(tid, cid, company.code, sub, name, role, guest=guest, design_id=did)
