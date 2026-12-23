"""Password hashing and JWT issuance/verification.

FastAPI is the single source of truth for auth: it hashes passwords (bcrypt),
issues access tokens (JWT signed with settings.jwt_secret), and verifies them.
NextAuth on the frontend merely carries the token in its session.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import bcrypt
import jwt

from app.config import settings


# bcrypt only considers the first 72 bytes and raises on longer input (>=4.x).
# Truncate consistently on both hash + verify so any caller is safe regardless
# of multibyte content (schema char-limits don't bound byte length).
_BCRYPT_MAX_BYTES = 72


def _to_bcrypt_bytes(plain: str) -> bytes:
    return plain.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(plain: str) -> str:
    return bcrypt.hashpw(_to_bcrypt_bytes(plain), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: Optional[str]) -> bool:
    if not hashed:
        return False
    try:
        return bcrypt.checkpw(_to_bcrypt_bytes(plain), hashed.encode("utf-8"))
    except Exception:
        return False


def _epoch_ms(moment: datetime) -> float:
    """Epoch seconds floored to whole milliseconds."""
    return int(moment.timestamp() * 1000) / 1000


def revoke_user_tokens(user: Any) -> None:
    """Invalidate every token issued to ``user`` so far (the caller commits).
    Checked per request in ``app.dependencies.user_session_valid``."""
    now = datetime.now(timezone.utc)
    user.tokens_valid_after = datetime.fromtimestamp(_epoch_ms(now), tz=timezone.utc)


def token_issued_before(payload: dict[str, Any], valid_after: Optional[datetime]) -> bool:
    """True when the token predates the user's revocation stamp. A token with no
    ``iat`` counts as predating any stamp (fail closed)."""
    if valid_after is None:
        return False
    iat = payload.get("iat")
    if not isinstance(iat, (int, float)):
        return True
    if valid_after.tzinfo is None:
        valid_after = valid_after.replace(tzinfo=timezone.utc)
    return iat < _epoch_ms(valid_after)


def create_access_token(
    claims: dict[str, Any], expires_minutes: Optional[int] = None
) -> str:
    """Issue a signed JWT. `claims` should include `sub` (user id).
    `expires_minutes` overrides the default TTL (rememberMe, plan 10 D4)."""
    to_encode = dict(claims)
    now = datetime.now(timezone.utc)
    # Millisecond-precision issued-at: compared against users.tokens_valid_after
    # (revocation), which is stamped at the same precision.
    to_encode.setdefault("iat", _epoch_ms(now))
    expire = now + timedelta(
        minutes=expires_minutes
        if expires_minutes is not None
        else settings.access_token_expire_minutes
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, *, verify_exp: bool = True) -> dict[str, Any]:
    """Decode/verify a JWT. Raises ``jwt.PyJWTError`` on failure.

    ``verify_exp=False`` only re-checks a token that already opened a live
    connection (the omnichannel socket); the signature is always verified.
    ``iat`` is the millisecond revocation stamp compared against
    ``tokens_valid_after`` (``token_revoked``), not a validity bound, so the
    library's own "issued in the future" check is off."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"verify_exp": verify_exp, "verify_iat": False},
    )
