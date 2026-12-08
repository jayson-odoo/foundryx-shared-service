"""Studio sign-in: one-time launch tickets and the studio token (plan D2, D3).

The CRM asks for a ticket with its planner3d gateway key; the EDS copy trades it once, within 60 s, for a
studio token. The token is an HS256 JWT on a key DERIVED from ``jwt_secret`` (label ``planner3d-studio``),
so it can never pass as an SS user token and an SS user token never passes here. Each request re-checks
that the tenant may sign in, planner3d is active and the company code is active.

Tickets and tokens are never logged; only a ticket's sha256 is stored.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, Tuple

from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.config import settings

from ..gateway_auth import module_enabled
from ..models import P3Company, P3StudioTicket
from ..services.errors import P3Error

TICKET_SECONDS = 60
TOKEN_HOURS = 8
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


# ── tickets ─────────────────────────────────────────────────────────────────

def issue_ticket(db: Session, tenant_id: str, company: Any, user: Any) -> Tuple[str, datetime]:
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
    u = user if isinstance(user, dict) else {}
    ref, name, role = _text(u.get("id"), 100), _text(u.get("name"), 200), u.get("role")
    if not ref or not name or role not in ROLES:
        raise P3Error(422, "invalid_request", "user needs id, name and role (DESIGNER or ORG_ADMIN).")
    ticket = secrets.token_urlsafe(32)
    expires = _now() + timedelta(seconds=TICKET_SECONDS)
    db.add(P3StudioTicket(
        tenant_id=tenant_id, company_id=row.id, ticket_hash=_sha(ticket), user_ref=ref, user_name=name,
        role=role, expires_at=expires,
    ))
    db.commit()
    return ticket, expires


def redeem(db: Session, ticket: Any) -> Optional[Tuple[str, datetime]]:
    """Spends the ticket and answers (token, expiry), or None when it is unknown, used or expired."""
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
    expires = now + timedelta(hours=TOKEN_HOURS)
    claims = {
        "aud": AUDIENCE, "iat": int(now.timestamp()), "exp": int(expires.timestamp()),
        "tid": row.tenant_id, "cid": company.id, "sub": row.user_ref, "name": row.user_name, "role": row.role,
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


def resolve(db: Session, authorization: Optional[str]) -> StudioUser:
    """The studio user of the request. 401 = no usable token, 403 = tenant/module/company off."""
    token = bearer(authorization)
    if token is None:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    try:
        claims = jwt.decode(token, _key(), algorithms=[_ALG], audience=AUDIENCE, options={"verify_exp": False})
    except JWTError:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.") from None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp <= _now().timestamp():
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    tid, cid, sub, name, role = (claims.get(k) for k in ("tid", "cid", "sub", "name", "role"))
    if not all(isinstance(v, str) and v for v in (tid, cid, sub, name)) or role not in ROLES:
        raise P3Error(401, "unauthorized", "Sign in again from the CRM.")
    company = db.get(P3Company, cid)
    if company is None or company.tenant_id != tid or not company.active or not module_enabled(db, tid):
        raise P3Error(403, "forbidden", "The designer studio is not available for this company now.")
    return StudioUser(tid, cid, company.code, sub, name, role)
