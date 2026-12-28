"""Ideation iframe-embed SSO - verify + mint (PLAN-ideation-embed-sso §8, AC-E-5..9).

The shared-service side of the SSO handshake. The host (sorento) mints a
short-lived **assertion** signed with the connection's shared signing secret and
POSTs ``{connection_id, assertion, idea_id?}`` to ``/embed/session``. This
service:

  1. resolves the ``EmbedConnection`` by the body ``connection_id`` (active only);
  2. verifies the assertion signature against the connection's DECRYPTED secret,
     plus ``aud="ideation-embed"`` + ``iss="sorento"`` + ``typ="assertion"`` +
     expiry - a rotated secret invalidates every outstanding assertion (blast
     radius = one connection, AC-E-6);
  3. on success mints a short-lived **embed token** (``typ="embed"``, ≤ a few
     minutes, carrying the connection's ``tenant_id`` + optional ``idea_id``,
     AC-E-7) signed with the shared-service app JWT secret - NOT the app session
     token, NOT the shared signing secret.

Fail closed on every check with a typed :class:`IdeationEmbedError` (401/403) -
the router maps it to the uniform ``{"error":{code,message}}`` envelope. Secrets
(the shared signing secret, the assertion, the minted token) are NEVER logged.

``resolve_embed_token`` is the reverse: it verifies an embed token (for
``POST /embed/validate`` + the embed data reads) and returns the tenant scope,
re-checking the connection is still active (a disabled connection kills its live
embed tokens on the next request).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from cryptography.fernet import InvalidToken
import jwt
from jwt import ExpiredSignatureError, PyJWTError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.catalog import Product
from app.secrets import decrypt_secret, encrypt_secret
from app.assertions import EXP_TOO_FAR_MESSAGE, assertion_failure_message, exp_too_far
from app.security import create_access_token, decode_access_token

from ..models import EmbedConnection

ASSERTION_AUDIENCE = "ideation-embed"
ASSERTION_ISSUER = "sorento"
ASSERTION_TYP = "assertion"
EMBED_TOKEN_TYP = "embed"
EMBED_TOKEN_TTL_MINUTES = 5
# Reject an assertion minted "in the future" beyond this clock-skew tolerance
# (the library's own future-``iat`` check is off so this skew applies).
IAT_SKEW_SECONDS = 60


class IdeationEmbedError(Exception):
    """A typed verification failure - the router emits the uniform envelope."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class EmbedProductNotFound(ValueError):
    """``product_id`` is not a product of the connection's tenant (FOSS-30)."""


EMBED_PRODUCT_NOT_FOUND_DETAIL = "product_id does not resolve to a product for this workspace."


def product_in_tenant(db: Session, tenant_id: str, product_id: Optional[str]) -> bool:
    """True when ``product_id`` is empty (an unscoped connection) or names a
    product of ``tenant_id``. The id is resolved WITH the tenant every time it is
    written and every time it is used, so another tenant's product id never
    scopes this tenant's embed (FOSS-30)."""
    if not product_id:
        return True
    return (
        db.query(Product.id)
        .filter(Product.id == product_id, Product.tenant_id == tenant_id)
        .first()
        is not None
    )


def _require_product_in_tenant(db: Session, tenant_id: str, product_id: Optional[str]) -> None:
    if not product_in_tenant(db, tenant_id, product_id):
        raise EmbedProductNotFound(product_id)


@dataclass
class EmbedTokenPrincipal:
    """Resolved from a valid embed token - the tenant scope the data reads use.

    ``product_id`` (from the connection, WS-C) is the canonical embed scope: when
    set, every embed read/write is additionally scoped to that one product - a
    write targeting an idea in the same tenant but a different product is denied
    (404). ``None`` = the connection is not product-scoped (tenant-only, today's
    behaviour)."""

    tenant_id: str
    connection_id: str
    idea_id: Optional[str] = None
    product_id: Optional[str] = None
    sub: Optional[str] = None
    # The host user's email claim (from the assertion) - resolves the shared-service
    # user for embed promote-to-BR (plan sprint-5/15, AC-15-21).
    email: Optional[str] = None
    scope: str = "ideation"
    # The viewing CRM user's phone (optional assertion claim) - a second
    # ownership link for ``isMine`` (ideas sent from WhatsApp carry the phone).
    phone: Optional[str] = None
    name: Optional[str] = None
    # Optional ``ideas_manage`` assertion claim. ``False`` = the viewer may only
    # edit/move/delete/reorder their OWN ideas; ``True`` or absent (``None``) =
    # unrestricted (legacy behaviour for hosts that do not send the claim).
    ideas_manage: Optional[bool] = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── admin / seed ──────────────────────────────────────────────────────────────
class EmbedConnectionTaken(ValueError):
    """The ``connection_id`` is registered to another tenant."""


def upsert_connection(
    db: Session,
    *,
    connection_id: str,
    tenant_id: str,
    signing_secret: str,
    allowed_origins: Optional[List[str]] = None,
    product_id: Optional[str] = None,
    is_active: bool = True,
) -> EmbedConnection:
    """Create or update an embed connection (admin/seed path, AC-E-5). The signing
    secret is Fernet-encrypted at rest and never returned in plaintext. Idempotent
    by ``connection_id`` within one tenant so a seed script / admin re-save is
    safe; raises ``EmbedConnectionTaken`` when another tenant holds the id."""
    if not connection_id or not tenant_id or not signing_secret:
        raise ValueError("connection_id, tenant_id and signing_secret are required")
    origins = [o for o in (allowed_origins or []) if isinstance(o, str) and o]
    product_id = product_id or None
    _require_product_in_tenant(db, tenant_id, product_id)
    row = (
        db.query(EmbedConnection)
        .filter(EmbedConnection.connection_id == connection_id)
        .first()
    )
    ciphertext = encrypt_secret({"signingSecret": signing_secret})
    if row is None:
        row = EmbedConnection(
            connection_id=connection_id,
            tenant_id=tenant_id,
            signing_secret_ciphertext=ciphertext,
            allowed_origins=origins,
            product_id=product_id,
            is_active=is_active,
        )
        db.add(row)
    else:
        # The id is a public handle (host pages send it to /embed/session), so
        # a re-save never moves a row to another tenant.
        if row.tenant_id != tenant_id:
            raise EmbedConnectionTaken(connection_id)
        row.signing_secret_ciphertext = ciphertext
        row.allowed_origins = origins
        row.product_id = product_id
        row.is_active = is_active
    db.commit()
    db.refresh(row)
    return row


# Sentinel for "field not supplied" in a partial update (so ``product_id=None``
# meaning "clear the scope" is distinguishable from "leave it unchanged").
_UNSET: Any = object()


def get_connection(
    db: Session, *, connection_id: str, tenant_id: str
) -> Optional[EmbedConnection]:
    """Fetch one embed connection scoped to the caller's tenant (admin CRUD). A
    connection registered for another tenant is invisible (returns ``None``)."""
    return (
        db.query(EmbedConnection)
        .filter(
            EmbedConnection.connection_id == connection_id,
            EmbedConnection.tenant_id == tenant_id,
        )
        .first()
    )


def rotate_secret(
    db: Session, *, connection_id: str, tenant_id: str, signing_secret: str
) -> Optional[EmbedConnection]:
    """Replace the connection's signing secret (rotation, AC-E-6). The new secret
    is Fernet-encrypted at rest; it is NEVER returned here - the caller (which
    supplied the plaintext) is the only side that reveals it. Rotating
    invalidates every outstanding assertion signed with the old secret. Returns
    ``None`` when the connection is not in the caller's tenant."""
    if not signing_secret:
        raise ValueError("signing_secret is required")
    row = get_connection(db, connection_id=connection_id, tenant_id=tenant_id)
    if row is None:
        return None
    row.signing_secret_ciphertext = encrypt_secret({"signingSecret": signing_secret})
    db.commit()
    db.refresh(row)
    return row


def update_connection_fields(
    db: Session,
    *,
    connection_id: str,
    tenant_id: str,
    allowed_origins: Any = _UNSET,
    product_id: Any = _UNSET,
    is_active: Any = _UNSET,
) -> Optional[EmbedConnection]:
    """Partial update of the non-secret fields (enable/disable, re-scope, edit the
    origin allow-list) WITHOUT touching the signing secret. Only the fields
    explicitly supplied are written. Returns ``None`` when the connection is not
    in the caller's tenant."""
    row = get_connection(db, connection_id=connection_id, tenant_id=tenant_id)
    if row is None:
        return None
    if allowed_origins is not _UNSET:
        row.allowed_origins = [
            o for o in (allowed_origins or []) if isinstance(o, str) and o
        ]
    if product_id is not _UNSET:
        _require_product_in_tenant(db, tenant_id, product_id or None)
        row.product_id = product_id or None
    if is_active is not _UNSET:
        row.is_active = bool(is_active)
    db.commit()
    db.refresh(row)
    return row


def delete_connection(db: Session, *, connection_id: str, tenant_id: str) -> bool:
    """Hard-delete an embed connection (off-boarding). Any live embed token for it
    stops resolving on its next request. Returns ``False`` when the connection is
    not in the caller's tenant."""
    row = get_connection(db, connection_id=connection_id, tenant_id=tenant_id)
    if row is None:
        return False
    db.delete(row)
    db.commit()
    return True


def _decrypt_signing_secret(conn: EmbedConnection) -> str:
    try:
        creds = decrypt_secret(conn.signing_secret_ciphertext or "")
    except (InvalidToken, ValueError, TypeError):
        # A secret we cannot decrypt is unusable - fail closed (never 500).
        raise IdeationEmbedError(401, "invalid_assertion", "Assertion verification failed.")
    secret = (creds or {}).get("signingSecret")
    if not secret:
        raise IdeationEmbedError(
            401, "invalid_assertion", "Embed is not configured for this connection."
        )
    return secret


def _assert_tenant_serves(db: Session, tenant_id: str) -> None:
    """The shared Feedback tenant gate (``modules.ideation.tenant_gate``),
    surfaced as this module's error type."""
    from ..tenant_gate import FeedbackNotServed, assert_ideation_serves

    try:
        assert_ideation_serves(db, tenant_id)
    except FeedbackNotServed as exc:
        raise IdeationEmbedError(exc.status_code, exc.code, exc.message)


# ── the SSO exchange ──────────────────────────────────────────────────────────
def verify_and_mint(
    db: Session,
    *,
    connection_id: Optional[str],
    assertion: str,
    idea_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Verify the host assertion + mint an embed token. Returns
    ``{"token", "expires_at"}``. Raises :class:`IdeationEmbedError` on any failure
    - never mints on a failed check (AC-E-6)."""
    assertion = (assertion or "").strip()
    if not connection_id:
        raise IdeationEmbedError(401, "invalid_connection", "Connection id missing.")
    if not assertion:
        raise IdeationEmbedError(401, "invalid_assertion", "Missing assertion.")

    conn = (
        db.query(EmbedConnection)
        .filter(
            EmbedConnection.connection_id == connection_id,
            EmbedConnection.is_active.is_(True),
        )
        .first()
    )
    if conn is None:
        raise IdeationEmbedError(401, "invalid_connection", "Unknown embed connection.")

    # Header must declare the app algorithm (the only one we verify against) -
    # blocks an alg-confusion downgrade.
    try:
        header = jwt.get_unverified_header(assertion)
    except PyJWTError:
        raise IdeationEmbedError(401, "invalid_assertion", "Malformed assertion.")
    if header.get("alg") != settings.jwt_algorithm:
        raise IdeationEmbedError(401, "invalid_assertion", "Unsupported assertion algorithm.")

    secret = _decrypt_signing_secret(conn)

    # Signature + audience + expiry, verified against THIS connection's secret.
    try:
        # FOSS-27: ``exp`` is REQUIRED - a signed assertion without it would
        # never expire.
        claims = jwt.decode(
            assertion,
            secret,
            algorithms=[settings.jwt_algorithm],
            audience=ASSERTION_AUDIENCE,
            # A future ``iat`` is judged below with IAT_SKEW_SECONDS of grace; ``exp`` is required (FOSS-27).
            options={"verify_iat": False, "require": ["exp"]},
        )
    except ExpiredSignatureError:
        raise IdeationEmbedError(401, "expired", "Assertion has expired.")
    except PyJWTError:
        raise IdeationEmbedError(401, "invalid_assertion", assertion_failure_message(assertion))

    if claims.get("iss") != ASSERTION_ISSUER:
        raise IdeationEmbedError(401, "invalid_assertion", "Unexpected assertion issuer.")
    if claims.get("typ") != ASSERTION_TYP:
        raise IdeationEmbedError(401, "invalid_assertion", "Unexpected assertion type.")

    iat = claims.get("iat")
    if isinstance(iat, (int, float)) and iat > int(_now().timestamp()) + IAT_SKEW_SECONDS:
        raise IdeationEmbedError(401, "invalid_assertion", "Assertion issued in the future.")
    if exp_too_far(claims, _now().timestamp()):
        raise IdeationEmbedError(401, "invalid_assertion", EXP_TOO_FAR_MESSAGE)

    # FOSS-24: a suspended tenant or a deactivated Feedback module mints nothing.
    _assert_tenant_serves(db, conn.tenant_id)
    # FOSS-30 read-time check (after the signature, so an unauthenticated
    # caller learns nothing about the scope): a scope stored before the write check (or a
    # product since moved or deleted) must not scope this tenant's embed.
    if not product_in_tenant(db, conn.tenant_id, conn.product_id):
        raise IdeationEmbedError(
            401, "invalid_connection", "Embed is not configured for this connection."
        )

    expires_at = _now() + timedelta(minutes=EMBED_TOKEN_TTL_MINUTES)
    token = create_access_token(
        {
            # ``typ="embed"`` is the sole discriminator: ``_resolve_user`` refuses
            # it on every staff endpoint, and ``resolve_embed_token`` accepts only
            # it - so it is single-purpose (AC-E-7). No ``aud`` claim: the app
            # ``decode_access_token`` verifies signature+exp only (matching the
            # omnichannel embed token), so an ``aud`` here would need every caller
            # to pass it back.
            "sub": str(claims.get("sub") or ""),
            "typ": EMBED_TOKEN_TYP,
            "tenant_id": conn.tenant_id,
            "connection_id": conn.connection_id,
            # Canonical embed scope (WS-C): the connection's product. Carried in
            # the token so every embed read/write is tenant+product scoped without
            # re-reading the connection. ``None`` when the connection is not
            # product-scoped (tenant-only).
            "product_id": conn.product_id,
            "idea_id": idea_id,
            "email": claims.get("email"),
            "name": claims.get("name"),
            # SS-IDEATION-OWN: the viewer's phone (ownership link) + the opt-in
            # manage gate. Only a real bool is honoured for ``ideas_manage`` so a
            # malformed claim can never be read as a grant or a lockout.
            "phone": claims.get("phone") if isinstance(claims.get("phone"), str) else None,
            "ideas_manage": (
                claims.get("ideas_manage")
                if isinstance(claims.get("ideas_manage"), bool)
                else None
            ),
            "scope": "ideation",
        },
        expires_minutes=EMBED_TOKEN_TTL_MINUTES,
    )
    return {"token": token, "expires_at": expires_at.isoformat()}


def resolve_embed_token(db: Session, token: str) -> EmbedTokenPrincipal:
    """Verify an embed token → the tenant scope. Raises :class:`IdeationEmbedError`
    (401) on any failure. Re-checks the connection is still active so a disabled
    connection invalidates its live embed tokens on the next request."""
    token = (token or "").strip()
    if not token:
        raise IdeationEmbedError(401, "invalid_token", "Missing embed token.")
    try:
        payload = decode_access_token(token)
    except PyJWTError:
        raise IdeationEmbedError(401, "invalid_token", "Invalid or expired session.")
    if payload.get("typ") != EMBED_TOKEN_TYP:
        raise IdeationEmbedError(401, "invalid_token", "Not an embed token.")
    tenant_id = payload.get("tenant_id")
    connection_id = payload.get("connection_id")
    if not tenant_id or not connection_id:
        raise IdeationEmbedError(401, "invalid_token", "Embed token missing scope.")
    conn = (
        db.query(EmbedConnection)
        .filter(
            EmbedConnection.connection_id == connection_id,
            EmbedConnection.is_active.is_(True),
        )
        .first()
    )
    if conn is None or conn.tenant_id != tenant_id:
        raise IdeationEmbedError(401, "invalid_token", "Embed connection is no longer active.")
    # FOSS-24: live embed tokens stop on the next request once the tenant is
    # suspended or the Feedback module is deactivated.
    _assert_tenant_serves(db, tenant_id)
    # FOSS-30: the token's product scope must still be this connection's and a
    # product of this tenant (a re-scoped connection ends its live tokens).
    if (payload.get("product_id") or None) != (conn.product_id or None) or not product_in_tenant(
        db, tenant_id, conn.product_id
    ):
        raise IdeationEmbedError(401, "invalid_token", "Embed connection is no longer active.")
    return EmbedTokenPrincipal(
        tenant_id=tenant_id,
        connection_id=connection_id,
        idea_id=payload.get("idea_id"),
        product_id=payload.get("product_id"),
        sub=payload.get("sub"),
        email=payload.get("email"),
        scope=payload.get("scope") or "ideation",
        phone=payload.get("phone") if isinstance(payload.get("phone"), str) else None,
        name=payload.get("name") if isinstance(payload.get("name"), str) else None,
        ideas_manage=(
            payload.get("ideas_manage")
            if isinstance(payload.get("ideas_manage"), bool)
            else None
        ),
    )
