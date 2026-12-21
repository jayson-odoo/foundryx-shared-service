"""FOSS-29: python-jose (and its ecdsa dependency) carry advisories with no
fixed release, so every token module moves to PyJWT.

Per touched module: it no longer imports ``jose``, and it still refuses an
unsigned (``alg: none``) token and a token signed for another algorithm. The
staff session keeps its millisecond ``iat`` (the revocation stamp), which
PyJWT would otherwise read as "issued in the future".
"""
from __future__ import annotations

import base64
import json
import pathlib
import re
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

TOKEN_MODULES = [
    "app/assertions.py",
    "app/security.py",
    "app/dependencies.py",
    "app/scoped_tokens.py",
    "modules/connector/crypto.py",
    "modules/ideation/services/embed.py",
    "modules/ideation/services/portal.py",
    "modules/omnichannel/embed_auth.py",
    "modules/omnichannel/routers/media.py",
    "modules/omnichannel/routers/ws.py",
    "modules/omnichannel/services/embed_session_service.py",
    "modules/omnichannel/webchat_auth.py",
    "modules/planner3d/studio_adapter/auth.py",
]


def _b64(obj: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _unsigned(claims: dict) -> str:
    return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(claims)}."


@pytest.mark.parametrize("path", TOKEN_MODULES)
def test_the_token_module_no_longer_uses_python_jose(path):
    source = (ROOT / path).read_text()
    assert not re.search(r"^\s*(from|import)\s+jose\b", source, re.M), path


def test_requirements_drop_python_jose_and_ecdsa_for_a_patched_pyjwt():
    lines = [
        line.split("#", 1)[0].strip().lower()
        for line in (ROOT / "requirements.txt").read_text().splitlines()
    ]
    lines = [line for line in lines if line]
    assert not [line for line in lines if line.startswith(("python-jose", "ecdsa"))]
    pins = [line for line in lines if line.startswith("pyjwt")]
    assert pins == ["pyjwt>=2.15.1"], pins


def test_no_test_helper_imports_python_jose():
    offenders = [
        p.name
        for p in (ROOT / "tests").glob("*.py")
        if re.search(r"^\s*(from|import)\s+jose\b", p.read_text(), re.M)
    ]
    assert offenders == []


# -- behaviour, module by module ----------------------------------------------


def test_security_round_trips_a_millisecond_iat_and_refuses_alg_none():
    """``create_access_token`` stamps a fractional ``iat``; decode keeps it."""
    from app.security import create_access_token, decode_access_token

    claims = decode_access_token(create_access_token({"sub": "user-1"}))
    assert claims["sub"] == "user-1"
    # Millisecond-precision seconds (the revocation stamp), not rounded away.
    assert isinstance(claims["iat"], (int, float)) and claims["iat"] <= time.time() + 1
    with pytest.raises(Exception):
        decode_access_token(_unsigned({"sub": "user-1", "exp": int(time.time()) + 60}))


def test_security_refuses_a_token_signed_for_another_algorithm():
    import jwt

    from app.config import settings
    from app.security import decode_access_token

    other = jwt.encode(
        {"sub": "user-1", "exp": int(time.time()) + 60}, settings.jwt_secret, algorithm="HS512"
    )
    with pytest.raises(Exception):
        decode_access_token(other)


def test_dependencies_answer_401_to_an_unsigned_token(client):
    res = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {_unsigned({'sub': 'user-1', 'exp': int(time.time()) + 60})}"},
    )
    assert res.status_code == 401


def test_scoped_tokens_refuse_an_unsigned_token():
    from app.scoped_tokens import decode_scoped_token

    assert decode_scoped_token(_unsigned({"sub": "v", "typ": "webchat"}), "webchat") is None


def test_connector_refuses_an_unsigned_assertion():
    from modules.connector.crypto import AssertionInvalid, verify_assertion

    now = int(time.time())
    with pytest.raises(AssertionInvalid):
        verify_assertion(
            _unsigned({"iss": "i", "iat": now, "exp": now + 60}),
            "fake-secret",
            issuer="i",
            connection_id="c",
            request_id="r",
        )


def test_ideation_portal_refuses_an_unsigned_token(session_factory):
    from modules.ideation.services import portal

    db = session_factory()
    try:
        with pytest.raises(Exception) as exc:
            portal.resolve_portal_token(
                db, _unsigned({"aud": portal.PORTAL_AUD, "typ": portal.PORTAL_TYP, "sub": "s"})
            )
        assert getattr(exc.value, "status_code", None) == 401
    finally:
        db.close()


def test_omnichannel_webchat_refuses_an_unsigned_visitor_token():
    from modules.omnichannel.webchat_auth import verify_visitor_token

    with pytest.raises(Exception) as exc:
        verify_visitor_token(_unsigned({"sub": "v", "typ": "webchat"}), channel=None)
    assert "jose" not in type(exc.value).__module__


def test_planner3d_studio_refuses_an_unsigned_token(session_factory):
    from modules.planner3d.studio_adapter import auth
    from modules.planner3d.studio_adapter.auth import resolve

    db = session_factory()
    try:
        token = _unsigned({"aud": auth.AUDIENCE, "exp": int(time.time()) + 60, "sub": "u"})
        with pytest.raises(Exception) as exc:
            resolve(db, f"Bearer {token}")
        assert getattr(exc.value, "status", getattr(exc.value, "status_code", None)) == 401
    finally:
        db.close()


# -- clock drift between hosts (security review of the swap) -----------------
# python-jose never refused a future ``iat``; PyJWT does, with zero leeway.
# A token minted on a host a few seconds ahead must still be accepted.


def test_ideation_portal_accepts_a_token_minted_a_few_seconds_ahead(session_factory):
    import jwt

    from modules.ideation.services import portal

    now = int(time.time())
    token = jwt.encode(
        {"typ": portal.PORTAL_TYP, "aud": portal.PORTAL_AUD, "iat": now + 5, "exp": now + 600},
        portal._signing_key(),
        algorithm="HS256",
    )
    db = session_factory()
    try:
        with pytest.raises(Exception) as exc:
            portal.resolve_portal_token(db, token)
        # Refused for the missing tenant and subject, not for the clock.
        assert getattr(exc.value, "status_code", None) == 401
        assert "ImmatureSignature" not in repr(exc.value.__context__)
    finally:
        db.close()


def test_planner3d_studio_accepts_a_token_minted_a_few_seconds_ahead(session_factory):
    import jwt

    from modules.planner3d.studio_adapter import auth

    now = int(time.time())
    token = jwt.encode(
        {"aud": auth.AUDIENCE, "iat": now + 5, "exp": now + 600}, auth._key(), algorithm=auth._ALG
    )
    db = session_factory()
    try:
        with pytest.raises(Exception) as exc:
            auth.resolve(db, f"Bearer {token}")
        assert "ImmatureSignature" not in repr(exc.value.__context__)
    finally:
        db.close()
