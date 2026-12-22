"""AUTOCOUNT-HOSTS-AGAIN (g): a session or link signed before the move from
python-jose to PyJWT still opens after it.

Each token is minted by its own module with the old library's output format
(compact JSON, ``{"alg","typ"}`` header, whole-second dates) and read back by
the same module.
"""
from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
from datetime import datetime

import jwt
import pytest


def _part(raw: bytes) -> bytes:
    return base64.urlsafe_b64encode(raw).rstrip(b"=")


def _old_encode(claims, key, algorithm="HS256", **_kw) -> str:
    """What ``jose.jwt.encode`` returned."""
    assert algorithm == "HS256"
    claims = {k: calendar.timegm(v.utctimetuple()) if isinstance(v, datetime) else v for k, v in claims.items()}
    head = _part(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":"), sort_keys=True).encode())
    body = head + b"." + _part(json.dumps(claims, separators=(",", ":")).encode())
    key = key.encode() if isinstance(key, str) else key
    return (body + b"." + _part(hmac.new(key, body, hashlib.sha256).digest())).decode()


@pytest.fixture(autouse=True)
def _signed_by_the_old_library(monkeypatch):
    monkeypatch.setattr(jwt, "encode", _old_encode)


def test_the_format_is_the_old_librarys():
    """A token python-jose 3.5.0 made from these values."""
    assert _old_encode({"sub": "user-1", "exp": 4102444800}, "fake-secret") == (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1c2VyLTEiLCJleHAiOjQxMDI0NDQ4MDB9.dMdjt1_OpCuCyWryYDpeJ_ojiZZeLU23ZkZKpLDYWzs"
    )


def test_a_sign_in(client):
    from tests.test_integrations import _demo_headers

    assert client.get("/auth/me", headers=_demo_headers(client)).status_code == 200


@pytest.mark.parametrize("typ", ["embed", "lead_capture_embed", "webchat"])
def test_an_embedded_or_hosted_page(typ):
    from app.scoped_tokens import decode_scoped_token, mint_scoped_token

    token = mint_scoped_token(typ, {"sub": "visitor-1"}, ttl_minutes=5)
    assert decode_scoped_token(token, typ)["sub"] == "visitor-1"
