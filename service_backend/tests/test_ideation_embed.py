"""Ideation iframe-embed SSO tests (PLAN-ideation-embed-sso, AC-E-5..9, E-12).

Covers the shared-service half of the handshake: connection verify happy path,
tampered / expired / wrong-secret / wrong-issuer / wrong-audience rejection (no
token minted), the embed token's tenant scope, cross-tenant read denial, the
``/embed/validate`` gate, and that the omnichannel widget's ``/embed/session``
still works through the shared dispatcher.

The assertion helper mirrors sorento's ``mint_embed_assertion`` EXACTLY (the
cross-repo contract) so a drift on either side fails here.
"""
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from jose import jwt

from app.config import settings
from app.database import get_db
from app.main import app
from app.models import DEFAULT_TENANT_ID

CONNECTION_ID = "sorento-ideation"
SIGNING_SECRET = "ideation-embed-shared-secret-0123456789"
ORIGIN = "https://fe-sorento.foundryx.my"
AUD = "ideation-embed"


# ── fixtures / helpers ────────────────────────────────────────────────────────
@pytest.fixture
def ideation_client(ideation_session_factory):
    def override_get_db():
        db = ideation_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        c._factory = ideation_session_factory
        yield c
    app.dependency_overrides.clear()


def _seed_connection(
    factory, *, connection_id=CONNECTION_ID, secret=SIGNING_SECRET, tenant_id=DEFAULT_TENANT_ID, active=True
):
    from modules.ideation.services.embed import upsert_connection

    db = factory()
    try:
        upsert_connection(
            db,
            connection_id=connection_id,
            tenant_id=tenant_id,
            signing_secret=secret,
            allowed_origins=[ORIGIN],
            is_active=active,
        )
    finally:
        db.close()


def _assertion(
    *,
    secret=SIGNING_SECRET,
    connection_id=CONNECTION_ID,
    sub="user-1",
    email="a@sorento.my",
    name="Alice",
    aud=AUD,
    iss="sorento",
    typ="assertion",
    iat=None,
    exp=None,
    alg=None,
):
    """Mirrors sorento ``mint_embed_assertion`` - the cross-repo contract."""
    now = datetime.now(timezone.utc)
    payload = {
        "typ": typ,
        "aud": aud,
        "iss": iss,
        "sub": sub,
        "email": email,
        "name": name,
        "connection_id": connection_id,
        "iat": iat if iat is not None else int(now.timestamp()),
        "exp": exp if exp is not None else int((now + timedelta(seconds=120)).timestamp()),
    }
    return jwt.encode(payload, secret, algorithm=alg or settings.jwt_algorithm)


def _session(client, *, connection_id=CONNECTION_ID, assertion=None, idea_id=None):
    body = {"connection_id": connection_id, "assertion": assertion or _assertion()}
    if idea_id:
        body["idea_id"] = idea_id
    return client.post("/embed/session", json=body)


def _create_software_product(client, h, name="Sorento CRM") -> str:
    res = client.post("/products", headers=h, json={"name": name, "kind": "software"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _token(client, email="demo@example.com", password="demo1234") -> str:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(client, **kw) -> dict:
    return {"Authorization": f"Bearer {_token(client, **kw)}"}


def _insert_idea(factory, product_id, *, problem="Export orders to Excel", tenant_id=DEFAULT_TENANT_ID, status_key="captured") -> str:
    from modules.ideation.models import Idea
    from modules.ideation.services.statuses import idea_status_id

    db = factory()
    try:
        idea = Idea(
            tenant_id=tenant_id,
            product_id=product_id,
            status_id=idea_status_id(db, status_key),
            intake_definition_key="ideation",
            problem=problem,
            raw_text=problem,
            source="whatsapp",
        )
        db.add(idea)
        db.commit()
        return idea.id
    finally:
        db.close()


# ── AC-E-5: verify happy path + mint ──────────────────────────────────────────
def test_valid_assertion_mints_embed_token(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["token"]
    assert body["expires_at"]
    # No cookie is set.
    assert "set-cookie" not in {k.lower() for k in res.headers}
    # The minted token is an embed token scoped to the connection's tenant.
    from app.security import decode_access_token

    claims = decode_access_token(body["token"])
    assert claims["typ"] == "embed"
    assert claims["tenant_id"] == DEFAULT_TENANT_ID
    assert claims["connection_id"] == CONNECTION_ID


def test_idea_id_carried_into_token(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client, idea_id="idea-123")
    assert res.status_code == 200, res.text
    from app.security import decode_access_token

    assert decode_access_token(res.json()["token"])["idea_id"] == "idea-123"


# ── AC-E-6: rejection matrix (never mints) ────────────────────────────────────
def test_unknown_connection_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client, connection_id="does-not-exist")
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_connection"


def test_wrong_secret_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client, assertion=_assertion(secret="the-wrong-secret-abcdefghij"))
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


def test_tampered_assertion_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    good = _assertion()
    tampered = good[:-3] + ("aaa" if good[-3:] != "aaa" else "bbb")
    res = _session(ideation_client, assertion=tampered)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


def test_expired_assertion_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    now = int(time.time())
    res = _session(ideation_client, assertion=_assertion(iat=now - 600, exp=now - 300))
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "expired"


def test_wrong_audience_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client, assertion=_assertion(aud="some-other-aud"))
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


def test_wrong_issuer_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    res = _session(ideation_client, assertion=_assertion(iss="attacker"))
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


def test_future_iat_rejected(ideation_client):
    _seed_connection(ideation_client._factory)
    now = int(time.time())
    res = _session(ideation_client, assertion=_assertion(iat=now + 3600, exp=now + 7200))
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


def test_inactive_connection_rejected(ideation_client):
    _seed_connection(ideation_client._factory, active=False)
    res = _session(ideation_client)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_connection"


def test_rotating_secret_invalidates_old_assertion(ideation_client):
    _seed_connection(ideation_client._factory, secret=SIGNING_SECRET)
    old = _assertion(secret=SIGNING_SECRET)
    # Rotate the connection's signing secret.
    _seed_connection(ideation_client._factory, secret="rotated-secret-9876543210xyz")
    res = _session(ideation_client, assertion=old)
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_assertion"


# ── AC-E-7/8: embed token validate + tenant-scoped reads ──────────────────────
def test_validate_returns_tenant_scope(ideation_client):
    _seed_connection(ideation_client._factory)
    token = _session(ideation_client).json()["token"]
    res = ideation_client.post("/embed/validate", json={"token": token})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["tenant_id"] == DEFAULT_TENANT_ID
    assert body["connection_id"] == CONNECTION_ID
    assert body["scope"] == "ideation"


def test_validate_rejects_bad_token(ideation_client):
    _seed_connection(ideation_client._factory)
    res = ideation_client.post("/embed/validate", json={"token": "not-a-jwt"})
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_token"


def test_embed_ideas_scoped_to_token_tenant(ideation_client):
    _seed_connection(ideation_client._factory)
    h = _auth(ideation_client)
    pid = _create_software_product(ideation_client, h)
    _insert_idea(ideation_client._factory, pid, problem="mine A")
    _insert_idea(ideation_client._factory, pid, problem="mine B")
    token = _session(ideation_client).json()["token"]

    res = ideation_client.get("/embed/ideas", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 200, res.text
    problems = {r["problem"] for r in res.json()}
    assert problems == {"mine A", "mine B"}


def test_embed_ideas_cross_tenant_denied(ideation_client):
    _seed_connection(ideation_client._factory)  # connection for DEFAULT tenant
    h = _auth(ideation_client)
    pid = _create_software_product(ideation_client, h)
    _insert_idea(ideation_client._factory, pid, problem="default tenant idea")
    other_idea = _insert_idea(
        ideation_client._factory, pid, problem="OTHER tenant idea", tenant_id="tenant-other"
    )
    token = _session(ideation_client).json()["token"]
    bearer = {"Authorization": f"Bearer {token}"}

    # List returns ONLY the default tenant's ideas (no cross-tenant leak).
    listed = ideation_client.get("/embed/ideas", headers=bearer).json()
    assert {r["problem"] for r in listed} == {"default tenant idea"}
    # Detail on the other tenant's idea → 404 (not visible to this token).
    detail = ideation_client.get(f"/embed/ideas/{other_idea}", headers=bearer)
    assert detail.status_code == 404


def test_embed_ideas_requires_token(ideation_client):
    _seed_connection(ideation_client._factory)
    res = ideation_client.get("/embed/ideas")
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "invalid_token"


def test_embed_token_rejected_on_staff_endpoint(ideation_client):
    """Defense-in-depth: an embed token can't authenticate a staff route."""
    _seed_connection(ideation_client._factory)
    token = _session(ideation_client).json()["token"]
    res = ideation_client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 401


# ── AC-E-5/12: admin registry ─────────────────────────────────────────────────
def test_admin_create_and_list_never_returns_secret(ideation_client):
    h = _auth(ideation_client)
    create = ideation_client.post(
        "/ideation/embed-connections",
        headers=h,
        json={
            "connection_id": "admin-made",
            "signing_secret": "a-freshly-set-secret-value",
            "allowed_origins": [ORIGIN],
        },
    )
    assert create.status_code == 201, create.text
    body = create.json()
    assert body["connection_id"] == "admin-made"
    assert body["has_secret"] is True
    assert "signing_secret" not in body and "signing_secret_ciphertext" not in body

    listed = ideation_client.get("/ideation/embed-connections", headers=h)
    assert listed.status_code == 200
    assert any(r["connection_id"] == "admin-made" for r in listed.json())
    # created/updated timestamps are surfaced for the list (never the secret).
    row = next(r for r in listed.json() if r["connection_id"] == "admin-made")
    assert row["created_at"] and row["updated_at"]


def _admin_create(client, h, connection_id="admin-made", secret="a-freshly-set-secret-value"):
    return client.post(
        "/ideation/embed-connections",
        headers=h,
        json={
            "connection_id": connection_id,
            "signing_secret": secret,
            "allowed_origins": [ORIGIN],
        },
    )


def test_admin_patch_toggles_active_without_secret(ideation_client):
    """PATCH enables/disables + re-scopes WITHOUT re-supplying the secret, and the
    secret survives the toggle."""
    h = _auth(ideation_client)
    assert _admin_create(ideation_client, h).status_code == 201

    off = ideation_client.patch(
        "/ideation/embed-connections/admin-made", headers=h, json={"is_active": False}
    )
    assert off.status_code == 200, off.text
    assert off.json()["is_active"] is False
    assert "signing_secret" not in off.json()

    on = ideation_client.patch(
        "/ideation/embed-connections/admin-made",
        headers=h,
        json={"is_active": True, "allowed_origins": ["https://new.example.com"]},
    )
    assert on.status_code == 200
    assert on.json()["is_active"] is True
    assert on.json()["allowed_origins"] == ["https://new.example.com"]
    assert on.json()["has_secret"] is True


def test_admin_rotate_changes_secret_and_never_returns_it(ideation_client):
    """Rotate accepts a new secret, never echoes it, and the OLD secret stops
    verifying while the NEW one works (blast radius = one connection)."""
    h = _auth(ideation_client)
    assert (
        _admin_create(
            ideation_client, h, connection_id=CONNECTION_ID, secret=SIGNING_SECRET
        ).status_code
        == 201
    )
    # The original secret verifies.
    assert _session(ideation_client).status_code == 200

    new_secret = "a-rotated-brand-new-secret-value-9876"
    rot = ideation_client.post(
        f"/ideation/embed-connections/{CONNECTION_ID}/rotate",
        headers=h,
        json={"signing_secret": new_secret},
    )
    assert rot.status_code == 200, rot.text
    assert "signing_secret" not in rot.json() and "signing_secret_ciphertext" not in rot.json()
    assert rot.json()["has_secret"] is True

    # Old assertion (old secret) now fails; a new assertion (new secret) works.
    assert _session(ideation_client).status_code == 401
    new_assertion = _assertion(secret=new_secret)
    assert _session(ideation_client, assertion=new_assertion).status_code == 200


def test_admin_delete_removes_connection(ideation_client):
    h = _auth(ideation_client)
    assert _admin_create(ideation_client, h).status_code == 201
    dele = ideation_client.delete("/ideation/embed-connections/admin-made", headers=h)
    assert dele.status_code == 204
    listed = ideation_client.get("/ideation/embed-connections", headers=h).json()
    assert all(r["connection_id"] != "admin-made" for r in listed)


def test_admin_mutations_404_on_unknown_connection(ideation_client):
    h = _auth(ideation_client)
    assert (
        ideation_client.patch(
            "/ideation/embed-connections/nope", headers=h, json={"is_active": False}
        ).status_code
        == 404
    )
    assert (
        ideation_client.post(
            "/ideation/embed-connections/nope/rotate",
            headers=h,
            json={"signing_secret": "some-secret-value-1234"},
        ).status_code
        == 404
    )
    assert (
        ideation_client.delete(
            "/ideation/embed-connections/nope", headers=h
        ).status_code
        == 404
    )


# ── dispatcher: omnichannel widget embed still works ──────────────────────────
def test_omnichannel_embed_session_still_reachable(ideation_client):
    """A body WITHOUT connection_id is delegated to the omnichannel handler - an
    empty/omni request is NOT swallowed by the ideation path (regression guard)."""
    # No connection_id, no valid omni assertion → omnichannel rejects it (401),
    # proving the request reached the omnichannel handler (not ideation's 401).
    res = ideation_client.post("/embed/session", json={"assertion": "x", "parentOrigin": ORIGIN})
    assert res.status_code == 401
    # Omnichannel's typed code (its verifier), not ideation's invalid_connection.
    assert res.json()["error"]["code"] == "invalid_assertion"


# ── security addendum: connection create/patch/rotate need BOTH keys ──────────
TRIAGE = "ideation.triage.manage"
BR_MANAGE = "ideation.business_requirements.manage"


def test_admin_mutations_need_both_keys(ideation_client):
    from tests.test_ideation_br import _make_user

    c = ideation_client
    _make_user(c._factory, "triage@x.com", "triage1234", [TRIAGE])
    _make_user(c._factory, "both@x.com", "both12345", [TRIAGE, BR_MANAGE])
    _seed_connection(c._factory, connection_id="existing")
    th = _auth(c, email="triage@x.com", password="triage1234")
    bh = _auth(c, email="both@x.com", password="both12345")

    # Triage-only: list still works, create / patch / rotate are 403.
    assert c.get("/ideation/embed-connections", headers=th).status_code == 200
    assert _admin_create(c, th).status_code == 403
    assert c.patch("/ideation/embed-connections/existing", headers=th, json={"is_active": False}).status_code == 403
    rot = c.post(
        "/ideation/embed-connections/existing/rotate", headers=th, json={"signing_secret": "another-secret-1"}
    )
    assert rot.status_code == 403

    # Both keys: create 201, patch 200, rotate 200.
    assert _admin_create(c, bh).status_code == 201
    assert c.patch("/ideation/embed-connections/admin-made", headers=bh, json={"is_active": True}).status_code == 200
    rot = c.post(
        "/ideation/embed-connections/admin-made/rotate", headers=bh, json={"signing_secret": "another-secret-1"}
    )
    assert rot.status_code == 200


def _other_tenant_with_feedback(factory, tenant_id):
    """A real, active tenant with the Feedback module on (the embed serves a
    connection only for such a tenant, FOSS-24)."""
    from app.models.module import MODULE_STATUS_ACTIVE, Module, TenantModule
    from app.models.status import TENANT_STATUS_ACTIVE, TENANT_STATUS_IDS
    from app.models.tenant import Tenant

    db = factory()
    try:
        db.add(Tenant(id=tenant_id, name="Other Co", slug=tenant_id,
                      status_id=TENANT_STATUS_IDS[TENANT_STATUS_ACTIVE]))
        module = db.query(Module).filter(Module.name == "ideation").one()
        db.add(TenantModule(tenant_id=tenant_id, module_id=module.id,
                            status=MODULE_STATUS_ACTIVE, installed_version=module.version))
        db.commit()
    finally:
        db.close()


def test_another_tenants_connection_id_cannot_be_taken_over(ideation_client):
    """Pen-test finding: the id is public (host pages send it), and a re-save
    under it used to move the connection, secret and all, to the saver's tenant."""
    from modules.ideation.models import EmbedConnection

    _other_tenant_with_feedback(ideation_client._factory, "tenant-other")
    _seed_connection(ideation_client._factory, tenant_id="tenant-other")

    res = _admin_create(
        ideation_client, _auth(ideation_client), connection_id=CONNECTION_ID, secret="an-attackers-secret"
    )

    assert res.status_code == 409, res.text
    db = ideation_client._factory()
    try:
        assert db.get(EmbedConnection, CONNECTION_ID).tenant_id == "tenant-other"
    finally:
        db.close()
    # The owner's own secret still signs sessions; the posted one does not.
    assert _session(ideation_client).status_code == 200
    forged = _assertion(secret="an-attackers-secret")
    assert _session(ideation_client, assertion=forged).status_code == 401


def test_existing_connection_still_mints_sessions(ideation_client):
    _seed_connection(ideation_client._factory)
    assert _session(ideation_client).status_code == 200
