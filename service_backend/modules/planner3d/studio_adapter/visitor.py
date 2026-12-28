"""The visitor behind a guest start (DESIGNER-3D-FINISH S6).

The studio server calls SS, so the caller's address is the studio's own and every visitor would share one start limit.
The studio therefore sends ``X-Studio-Visitor: <ip>;<unix time>;<hmac>``, signed with the cookie secret both sides hold
(``session_secret``). A start whose header is missing, old or not signed right did not come through the studio: all of
those share one count (``UNSIGNED``), whatever address they come from.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import time

from fastapi import Request

from . import session_secret

HEADER = "x-studio-visitor"
TOLERANCE_SECONDS = 300
UNSIGNED = "unsigned"


def sign(secret: str, ip: str, at: int) -> str:
    mac = hmac.new(secret.encode(), f"studio-visitor|{ip}|{at}".encode(), hashlib.sha256).hexdigest()
    return f"{ip};{at};{mac}"


def address(request: Request) -> str:
    given = request.headers.get(HEADER) or ""
    parts = given.split(";")
    if len(parts) == 3 and parts[1].isascii() and parts[1].isdigit() and len(parts[1]) <= 12:
        ip, at = parts[0], int(parts[1])
        signed = hmac.compare_digest(sign(session_secret.derive(), ip, at).encode(), given.encode())
        if signed and abs(time.time() - at) <= TOLERANCE_SECONDS:
            try:
                found = ipaddress.ip_address(ip)
            except ValueError:
                return UNSIGNED
            found = getattr(found, "ipv4_mapped", None) or found
            # One home or phone gets a whole IPv6 /64: any address in it is the same visitor.
            return str(found if found.version == 4 else ipaddress.ip_network((found, 64), strict=False))
    return UNSIGNED
