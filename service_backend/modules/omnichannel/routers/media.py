"""Omnichannel media serving.

ONE authed route on the ``/omnichannel/media`` mount (declared public in the
manifest - auth is enforced INSIDE):

``GET /omnichannel/media/{message_id}`` (plan 12 AC-12-05): blob-fetch a message's
stored media, authed by **either** a session JWT (agent browser via
``apiFetchBlob``) **or** a workspace API key (EMS). Both paths are tenant-scoped;
the API-key path is additionally workspace-scoped and follows the same key rule as
``api_auth.get_api_workspace`` (tenant may sign in, module active, workspace not
trashed); the session path re-checks the tenant lifecycle and requires the
``conversations.read`` permission (the same gate that exposes the mediaUrl on
``/contacts/{id}/messages``). ``Content-Security-Policy: sandbox`` + nosniff.
No auth → 401; a message id the caller can't reach → 404.

NOTE: the legacy unauthenticated ``GET /{path:path}`` local-disk route was removed
(plan 12 review) - it co-served outbound blobs under ``media_root`` with no auth/
CSP. All blobs now flow through this authed endpoint only.
"""
import logging
from typing import Optional, Tuple

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from jwt import PyJWTError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import (
    assert_staff_token,
    assert_tenant_signin_allowed,
    effective_permission_keys,
    user_session_valid,
)
from app.models.tenant import DEFAULT_TENANT_ID
from app.repositories.user_repository import UserRepository
from app.security import decode_access_token
from app.services.storage import (
    StorageUnavailable,
    UnresolvableKey,
    storage_for_tenant,
)

from ..api_auth import _parse_bearer, gateway_key_enabled
from ..repositories.contact_repository import ContactRepository
from ..security import verify_media_sig
from ..services import key_limits
from ..services.api_key_service import ApiKeyService

logger = logging.getLogger(__name__)

router = APIRouter()

_MEDIA_HEADERS = {
    "Content-Security-Policy": "sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=300",
}
_READ_PERMISSION = "conversations.read"


def _resolve_principal(
    authorization: Optional[str], db: Session, held: list
) -> Tuple[str, Optional[str]]:
    """Resolve either auth path → (tenant_id, workspace_id | None). API-key auth
    is workspace-scoped and follows ``gateway_key_enabled``; session auth is
    tenant-scoped (workspace None), refused for a tenant that may not sign in, and gated by ``conversations.read``. Raises 401 on any miss
    (uniform - no enumeration). A key-limit slot taken for a workspace key is
    appended to ``held`` at once, so the caller's ``finally`` releases it on
    every exit path."""
    token = _parse_bearer(authorization)
    if not token:
        raise HTTPException(status_code=401, detail="Missing or invalid credentials.")
    # Workspace API key (EMS path).
    if token.startswith("fxw_"):
        row = ApiKeyService(db).resolve(token)
        if row is None:
            raise HTTPException(status_code=401, detail="Invalid API key.")
        # Plan 50: a workspace key is counted per key like the gateway routes.
        try:
            slot = key_limits.acquire(row.id)
        except key_limits.KeyLimitExceeded as exc:
            key_limits.log_refusal(row.id, exc, "serve_message_media")
            raise HTTPException(
                status_code=429,
                detail="Too many requests for this key.",
                headers={"Retry-After": str(exc.retry_after)},
            )
        if slot is not None:
            held.append(slot)
        ApiKeyService(db).touch(row)
        # Same key rule as get_api_workspace (tenant, module and workspace state).
        if not gateway_key_enabled(db, row.tenant_id, row.workspace_id):
            raise HTTPException(status_code=403, detail="This service is not enabled.")
        return row.tenant_id, row.workspace_id
    # Session JWT (agent path).
    try:
        payload = decode_access_token(token)
    except PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    # Same accepted token types as every other session route.
    assert_staff_token(payload)
    tenant_id = payload.get("tenant_id") or DEFAULT_TENANT_ID
    user = UserRepository(db).get_by_id(user_id, tenant_id)
    if not user_session_valid(user, payload):
        raise HTTPException(status_code=401, detail="Invalid credentials.")
    # Same tenant lifecycle check as every other session route.
    assert_tenant_signin_allowed(user)
    # Permission gate: only a conversations reader may fetch media (the same gate
    # that exposes the mediaUrl on /contacts/{id}/messages). Read fresh, not from
    # the JWT (RBAC edits apply immediately).
    if _READ_PERMISSION not in effective_permission_keys(user):
        raise HTTPException(status_code=403, detail=f"Missing permission: {_READ_PERMISSION}")
    return tenant_id, None


@router.get("/{message_id}")
def serve_message_media(
    message_id: str,
    authorization: Optional[str] = Header(default=None),
    exp: Optional[int] = Query(default=None),
    sig: Optional[str] = Query(default=None),
    db: Session = Depends(get_db),
) -> Response:
    held: list = []  # the key-limit slot, once a workspace key is admitted
    try:
        return _serve(message_id, authorization, exp, sig, db, held)
    finally:
        for slot in held:
            key_limits.release(slot)


def _serve(
    message_id: str,
    authorization: Optional[str],
    exp: Optional[int],
    sig: Optional[str],
    db: Session,
    held: list,
) -> Response:
    # Signed-URL path (public gateway, respond.io parity): a valid HMAC signature
    # over (message_id, exp) IS the authorization - no header needed, so the link
    # opens on a raw browser click. Signed links are deliberately not gated on
    # tenant or workspace state here; they expire on their own. Resolved GLOBALLY (the signature already binds
    # this exact message id; it can't be pointed at another).
    if exp is not None and sig is not None:
        if not verify_media_sig(message_id, exp, sig):
            raise HTTPException(status_code=401, detail="Invalid or expired media link.")
        message = ContactRepository(db).get_message_global(message_id)
        if message is None or not message.media_key:
            raise HTTPException(status_code=404, detail="Not found")
        tenant_id = message.tenant_id
    else:
        tenant_id, workspace_id = _resolve_principal(authorization, db, held)
        # Defense-in-depth: resolve the message tenant-scoped (never unscoped).
        message = ContactRepository(db).get_message(message_id, tenant_id)
        if message is None or not message.media_key:
            raise HTTPException(status_code=404, detail="Not found")
        # API-key callers are additionally workspace-scoped (AC-12-27).
        if workspace_id is not None:
            contact = ContactRepository(db).get_by_id(message.contact_id, tenant_id)
            if contact is None or contact.workspace_id != workspace_id:
                raise HTTPException(status_code=404, detail="Not found")

    # Stream the bytes back SAME-ORIGIN (plan 12 review). A remote backend (R2/
    # S3) is read through the storage adapter and re-served from our origin -
    # never a 307 to a presigned bucket URL, which the browser then CORS-blocks
    # (the client sends x-tenant-slug/Authorization, so the redirected fetch
    # triggers an OPTIONS preflight the bucket 403s). Local disk still streams
    # from the media root.
    try:
        data, stored_mime = storage_for_tenant(db, tenant_id).fetch(message.media_key)
    except (UnresolvableKey, FileNotFoundError):
        raise HTTPException(status_code=404, detail="Not found")
    except StorageUnavailable as exc:
        cause = exc.__cause__ or exc
        logger.warning(
            "Media read failed for message %s (%s)", message_id, type(cause).__name__
        )
        raise HTTPException(
            status_code=503,
            detail="The file is temporarily unavailable. Please try again.",
            headers={"Retry-After": "5"},
        )
    media_type = message.media_mime or stored_mime or "application/octet-stream"
    return Response(content=data, media_type=media_type, headers=_MEDIA_HEADERS)
