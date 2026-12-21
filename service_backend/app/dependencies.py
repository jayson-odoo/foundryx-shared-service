"""Shared FastAPI dependencies - current-user resolution, impersonation, gating.

`get_current_user` returns the *effective* user (the impersonation target when an
active session matches the `X-Impersonate-User-Id` header), so permission checks +
tenant scoping reflect the target. `get_real_user` ignores the header (used by the
impersonation endpoints). `get_actor_user_id` always returns the real admin, so
records are never attributed to the impersonated user (plan 03 §13).
"""
from datetime import datetime, timezone
from typing import Callable, Optional, Set

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from jwt import PyJWTError
from python_multipart.exceptions import ParseError
from sqlalchemy.orm import Session
from starlette.formparsers import MultiPartException
from starlette.requests import ClientDisconnect

from app.database import get_db
from app.models.tenant import DEFAULT_TENANT_ID, Tenant
from app.models.user import User, UserStatus
from app.repositories.user_repository import UserRepository
from app.security import decode_access_token, token_issued_before

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=True)

IMPERSONATE_HEADER = "X-Impersonate-User-Id"
IMPERSONATE_PERMISSION = "users.impersonate"

def _credentials_exc() -> HTTPException:
    # A new instance per raise: a shared instance would keep appending to one
    # traceback, whose frames hold the request.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _tenant_inactive_exc() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="This tenant is suspended. Contact support.",
    )


def assert_staff_token(payload: dict) -> None:
    """Refuse token types that must never authenticate a staff session route:
    Profile-portal tokens (kind="profile") and every scoped token carrying a
    ``typ`` (omnichannel embed, Lead Capture wizard, ...), whose `sub` is not
    a staff user id. Staff tokens carry neither claim."""
    if payload.get("kind") == "profile":
        raise _credentials_exc()
    # Any typed token is a scoped token (``app/scoped_tokens.py``: omnichannel
    # embed, Lead Capture wizard, webchat visitor, ...), never a staff session.
    if payload.get("typ"):
        raise _credentials_exc()


def tenant_signin_allowed(db: Session, tenant_id: str) -> bool:
    """True while the tenant exists and may sign in (not suspended or archived).
    The lifecycle check for token types that do not load a user row."""
    tenant = db.get(Tenant, tenant_id)
    return tenant is not None and tenant.signin_allowed


def assert_tenant_signin_allowed(user: User) -> None:
    """The per-request tenant lifecycle check (suspended or archived tenants are
    refused with 403). Shared by every route that authenticates a user token."""
    # user.tenant (and its status) ride the user query via lazy="joined" - the
    # lifecycle re-check costs no extra round-trip.
    if user.tenant is None or not user.tenant.signin_allowed:
        raise _tenant_inactive_exc()


async def read_request_body(request: Request) -> None:
    """Receive the whole request body and cache it on the request, so the route's own
    ``request.form()`` / ``request.json()`` return the cached result. A client that
    leaves mid-body, or a multipart body the parser refuses, answers 400."""
    try:
        # Starlette's form() reads the stream only for multipart/form-data and
        # returns empty without reading for other types; body() always reads.
        if request.headers.get("content-type", "").startswith("multipart/form-data"):
            await request.form()
        else:
            await request.body()
    except ClientDisconnect:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Request body was not received.")
    except MultiPartException as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, exc.message)
    except ParseError:
        # The parser library's own error (for example a boundary that does not match).
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Malformed multipart body.")


async def read_body_after_token_check(request: Request, token: str = Depends(oauth2_scheme)) -> None:
    """Route-level dependency: no query runs before the body has arrived. Only the
    token signature is checked here (no database); user, tenant and permission
    checks stay in ``get_current_user``, after the body."""
    try:
        payload = decode_access_token(token)
    except PyJWTError:
        raise _credentials_exc()
    # Same refusals as _resolve_user that need no database: token kind and subject.
    # Staff sign-in tokens carry no `typ` claim; any typed token (visitor, portal) is not one.
    if not payload.get("sub") or payload.get("typ"):
        raise _credentials_exc()
    assert_staff_token(payload)
    await read_request_body(request)


def user_session_valid(user: Optional[User], payload: dict) -> bool:
    """The ONE per-request liveness check for a staff user token.

    Shared by every path that turns a staff JWT into a user (``_resolve_user``,
    the omnichannel media route, the omnichannel WS staff branch) so they can
    never drift: only an ACTIVE, untrashed user's token authenticates (a user later set
    BLOCKED / INACTIVE is signed out on their next request), and only a token
    issued after the user's last revocation stamp.
    """
    if user is None:
        return False
    if user.status != UserStatus.ACTIVE.value:
        return False
    # A trashed user keeps their status and revocation stamp, so check it here
    # for every caller (the live socket loads the user without a trash filter).
    if getattr(user, "is_trashed", False):
        return False
    # Revoked by a password set/reset, block or logout after this token was issued.
    if token_issued_before(payload, user.tokens_valid_after):
        return False
    return True


def _resolve_user(token: str, db: Session) -> User:
    """Decode the JWT and load the real user (tenant-scoped). No impersonation.

    Also re-checks the tenant's lifecycle per request (plan 07 §4) - suspending
    or archiving a tenant kills its live sessions on their next request.
    """
    try:
        payload = decode_access_token(token)
    except PyJWTError:
        raise _credentials_exc()

    user_id: Optional[str] = payload.get("sub")
    if not user_id:
        raise _credentials_exc()

    assert_staff_token(payload)

    tenant_id: str = payload.get("tenant_id") or DEFAULT_TENANT_ID
    user = UserRepository(db).get_by_id(user_id, tenant_id)
    if not user_session_valid(user, payload):
        raise _credentials_exc()

    assert_tenant_signin_allowed(user)
    return user


def effective_permission_keys(user: User) -> Set[str]:
    """Union of permission keys across all the user's roles (resolved per request).

    Read fresh from the DB (via the selectin-loaded role.permissions), NOT from
    the JWT - so RBAC edits take effect immediately, not on token refresh.
    """
    keys: Set[str] = set()
    for role in user.roles:
        for perm in role.permissions:
            keys.add(perm.key)
    return keys


def _maybe_apply_impersonation(request: Request, db: Session, real_user: User) -> User:
    """Swap to the target user when a valid active impersonation session matches.

    Stashes the real user on ``request.state.real_user`` regardless. Stale/invalid
    headers are silently ignored - the admin simply browses as themselves.
    """
    request.state.real_user = real_user
    target_id = request.headers.get(IMPERSONATE_HEADER)
    if not target_id:
        return real_user
    # Only users that may impersonate can have the header honored.
    if IMPERSONATE_PERMISSION not in effective_permission_keys(real_user):
        return real_user

    from app.models.impersonation import ImpersonationSession

    row = (
        db.query(ImpersonationSession)
        .filter(
            ImpersonationSession.admin_user_id == real_user.id,
            ImpersonationSession.target_user_id == target_id,
            ImpersonationSession.ended_at.is_(None),
        )
        .first()
    )
    if row is None:
        return real_user
    if row.is_past_max_age():
        # FOSS-27: a session past its maximum age ends here; this request and
        # every later one run as the admin (no error, not signed out).
        row.ended_at = datetime.now(timezone.utc)
        db.commit()
        return real_user

    target = UserRepository(db).get_by_id(target_id, real_user.tenant_id)
    if target is None or target.status != UserStatus.ACTIVE.value:
        return real_user
    # The start rules hold on every request, not only at start: a role edit
    # after start must not let the session reach a permission the admin lacks.
    target_keys = effective_permission_keys(target)
    if IMPERSONATE_PERMISSION in target_keys or not target_keys <= effective_permission_keys(real_user):
        return real_user

    request.state.impersonation_session_id = row.id
    return target


def get_real_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """The authenticated user, ignoring impersonation - used by the impersonation
    endpoints so an impersonated session can't start/stop its own impersonation."""
    real_user = _resolve_user(token, db)
    request.state.real_user = real_user
    return real_user


def get_current_user(
    request: Request,
    token: str = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User:
    """The *effective* user - the impersonation target when active, else the real user."""
    real_user = _resolve_user(token, db)
    return _maybe_apply_impersonation(request, db, real_user)


def get_actor_user_id(request: Request, current_user: User = Depends(get_current_user)) -> str:
    """The *real* user id for audit / created_by - stays the admin while impersonating."""
    real = getattr(request.state, "real_user", None)
    if isinstance(real, User) and real.id:
        return str(real.id)
    return str(current_user.id)


def require_permission(key: str) -> Callable[..., User]:
    """Dependency factory: 403 unless the current (effective) user holds `key`.

    No superuser bypass - Admin passes because it is seeded with every key.
    """

    def dependency(current_user: User = Depends(get_current_user)) -> User:
        if key not in effective_permission_keys(current_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing permission: {key}",
            )
        return current_user

    return dependency


def require_module(name: str) -> Callable[..., User]:
    """Dependency factory: 403 unless `name` is installed AND ACTIVE for the
    current user's tenant (plan 08 §6). Injected by the module loader at
    ``include_router`` time - module code stays untouched. Same fresh-from-DB
    philosophy as ``require_permission``: deactivation applies on the next
    request, no token refresh needed.
    """

    def dependency(
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        from app.repositories.module_repository import ModuleRepository

        if not ModuleRepository(db).is_active(current_user.tenant_id, name):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Module not installed",
            )
        return current_user

    return dependency


def module_version(db: Session, tenant_id: str, name: str) -> Optional[str]:
    """The version this tenant's DATA is provisioned at (None = not installed)."""
    from app.repositories.module_repository import ModuleRepository

    return ModuleRepository(db).installed_version(tenant_id, name)


def requires_version(name: str, spec: str) -> Callable[..., User]:
    """Version gate for endpoints introduced after a module's 1.0 (plan 08 §6).

    ``spec`` is ``">=X.Y.Z"`` - tenants provisioned below it get 403 until they
    run Update (D4: version gating, not code pinning). First real use arrives
    with the first post-1.0 module feature.
    """
    if not spec.startswith(">="):
        # Wiring error, not a request error - fail loudly at import/decoration
        # time (asserts vanish under `python -O`, so raise explicitly).
        raise ValueError(f"requires_version: only '>=' specs are supported, got {spec!r}")
    minimum = spec[2:].strip()

    def dependency(
        current_user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> User:
        from app.models.module import parse_version

        installed = module_version(db, current_user.tenant_id, name)
        if installed is None or parse_version(installed) < parse_version(minimum):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"This feature requires {name} {spec}. Update the module.",
            )
        return current_user

    return dependency


def require_platform_permission(key: str) -> Callable[..., User]:
    """Dependency factory for platform-operator endpoints (plan 07 §5).

    Double lock: the user must hold `key` AND belong to the platform tenant -
    a tenant role that somehow acquired a platform key is still blocked. Keys
    off the tenant's `is_platform` flag (the schema's source of truth), not the
    seeded id constant.
    """

    def dependency(current_user: User = Depends(require_permission(key))) -> User:
        if current_user.tenant is None or not current_user.tenant.is_platform:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Platform operators only.",
            )
        return current_user

    return dependency
