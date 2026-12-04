"""``X-Connector-Signature`` - the connector v1 signing scheme.

    X-Connector-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>

The MAC'd message is ``"{t}."`` followed by the raw request body for a call
with a body, or by the request path for a read (S2). Window: 300 s either side,
checked BEFORE the constant-time compare. The CRM side uses one secret per CRM
install (entered on the tenant's CRM connection); the EcoHub side uses the
per-company secret SS mints.
"""
import hashlib
import hmac
import secrets
import time
from typing import Optional, Tuple

HEADER = "X-Connector-Signature"
TOLERANCE_SECONDS = 300
SECRET_PREFIX = "fxev_"


def new_secret() -> str:
    return SECRET_PREFIX + secrets.token_urlsafe(32)


def _mac(secret: str, t: str, payload: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{t}.".encode("utf-8") + payload, hashlib.sha256).hexdigest()


def header_value(secret: str, payload: bytes, *, t: Optional[int] = None) -> str:
    ts = str(int(time.time()) if t is None else t)
    return f"t={ts},v1={_mac(secret, ts, payload)}"


def parse(header: Optional[str]) -> Optional[Tuple[str, str]]:
    if not header:
        return None
    parts = {}
    for piece in header.split(","):
        key, sep, value = piece.strip().partition("=")
        if sep:
            parts[key.strip()] = value.strip()
    t, v1 = parts.get("t"), parts.get("v1")
    if not t or not v1 or not t.isdigit():
        return None
    return t, v1


def verify(secret: str, header: Optional[str], payload: bytes, *, now: Optional[float] = None) -> bool:
    if not secret:
        return False
    parsed = parse(header)
    if parsed is None:
        return False
    t, v1 = parsed
    current = time.time() if now is None else now
    if abs(current - int(t)) > TOLERANCE_SECONDS:
        return False
    return hmac.compare_digest(_mac(secret, t, payload), v1)
