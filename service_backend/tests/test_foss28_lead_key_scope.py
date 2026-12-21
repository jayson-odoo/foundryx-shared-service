"""FOSS-28 (REG5-R20 pen test), Lead Capture key scope.

Owner ruling D13 stands (consumer guide sections 1 and Settings): a key holder
lists / creates / revokes keys and changes ``allowSharedPages``. This adds a
key scope, purely additive:

- ``manage`` (every existing key, backfilled): everything as today.
- ``leads``: the lead and source routes only; key management and settings
  answer ``403 insufficient_scope``.
- A key can only mint a key with its own scope or narrower; staff can issue a
  ``leads`` key.
- Key create / revoke through the gateway have their own rate limit; each call
  is audited with the calling key id (``lc_api_audit``).
"""
from __future__ import annotations

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.lead_capture.models import LcApiAudit, LcApiKey
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

GW = "/api/v1/lead-capture"


@pytest.fixture
def lc(session_factory, monkeypatch):
    import app.database as database
    from app.services.app_store_service import AppStoreService
    from modules.lead_capture import gateway_auth

    monkeypatch.setattr(database, "SessionLocal", session_factory)
    monkeypatch.setattr(gateway_auth, "_audit_session", session_factory)
    db = session_factory()
    try:
        AppStoreService(db).install(DEFAULT_TENANT_ID, "lead_capture")
        db.commit()
    finally:
        db.close()
    return session_factory


def _staff(client) -> dict:
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _bearer(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _staff_key(client, **body) -> dict:
    res = client.post("/lead-capture/keys", json={"name": "Product", **body}, headers=_staff(client))
    assert res.status_code == 201, res.text
    return res.json()


# ---- existing keys unchanged ----


def test_a_key_without_a_scope_choice_is_manage_and_keeps_every_route(client, lc):
    """Existing keys (backfilled manage) and keys issued as today keep D13."""
    key = _staff_key(client)
    assert key["scope"] == "manage"
    h = _bearer(key["key"])
    assert client.get(f"{GW}/keys", headers=h).status_code == 200
    assert client.get(f"{GW}/settings", headers=h).status_code == 200
    assert client.put(f"{GW}/settings", json={"allowSharedPages": True}, headers=h).status_code == 200
    minted = client.post(f"{GW}/keys", json={"name": "Second"}, headers=h)
    assert minted.status_code == 201, minted.text
    assert minted.json()["scope"] == "manage" and minted.json()["key"].startswith("fxl_live_")
    assert client.delete(f"{GW}/keys/{minted.json()['id']}", headers=h).status_code == 204
    assert client.get(f"{GW}/sources", headers=h).status_code == 200


def test_a_row_stored_before_the_scope_column_reads_as_manage(client, lc):
    key = _staff_key(client)
    db = lc()
    db.query(LcApiKey).filter(LcApiKey.id == key["id"]).update({LcApiKey.scope: None})
    db.commit()
    db.close()
    h = _bearer(key["key"])
    assert client.get(f"{GW}/keys", headers=h).status_code == 200


# ---- leads scope ----


def test_a_leads_key_cannot_manage_keys_or_settings(client, lc):
    key = _staff_key(client, scope="leads")
    assert key["scope"] == "leads"
    h = _bearer(key["key"])
    for method, path, body in (
        ("get", "/keys", None),
        ("post", "/keys", {"name": "Escalate", "scope": "manage"}),
        ("post", "/keys", {"name": "Same"}),
        ("delete", f"/keys/{key['id']}", None),
        ("get", "/settings", None),
        ("put", "/settings", {"allowSharedPages": True}),
    ):
        res = getattr(client, method)(f"{GW}{path}", headers=h, **({"json": body} if body else {}))
        assert res.status_code == 403, (method, path, res.text)
        assert res.json()["error"]["code"] == "insufficient_scope"
    assert client.get(f"{GW}/sources", headers=h).status_code == 200
    assert client.get(f"{GW}/leads", headers=h).status_code == 200


def test_a_manage_key_can_mint_a_narrower_leads_key(client, lc):
    h = _bearer(_staff_key(client)["key"])
    minted = client.post(f"{GW}/keys", json={"name": "Runtime", "scope": "leads"}, headers=h)
    assert minted.status_code == 201, minted.text
    assert minted.json()["scope"] == "leads"


def test_an_unknown_scope_is_refused(client, lc):
    h = _bearer(_staff_key(client)["key"])
    assert client.post(f"{GW}/keys", json={"name": "X", "scope": "root"}, headers=h).status_code == 422
    res = client.post("/lead-capture/keys", json={"name": "X", "scope": "root"}, headers=_staff(client))
    assert res.status_code == 422


def test_key_list_shows_each_keys_scope(client, lc):
    _staff_key(client, scope="leads")
    rows = client.get("/lead-capture/keys", headers=_staff(client)).json()["data"]
    assert {r["scope"] for r in rows} == {"leads"}


# ---- rate limit + audit ----


def test_gateway_key_create_and_revoke_are_rate_limited(client, lc, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "throttle_lead_key_admin_max", 3)
    h = _bearer(_staff_key(client)["key"])
    ids = []
    for i in range(2):
        res = client.post(f"{GW}/keys", json={"name": f"k{i}"}, headers=h)
        assert res.status_code == 201, res.text
        ids.append(res.json()["id"])
    assert client.delete(f"{GW}/keys/{ids[0]}", headers=h).status_code == 204
    res = client.post(f"{GW}/keys", json={"name": "over"}, headers=h)
    assert res.status_code == 429, res.text
    assert res.json()["error"]["code"] == "rate_limited"
    assert client.delete(f"{GW}/keys/{ids[1]}", headers=h).status_code == 429
    # Reads are not counted by this bucket.
    assert client.get(f"{GW}/keys", headers=h).status_code == 200


def test_gateway_key_create_and_revoke_are_audited_with_the_calling_key(client, lc):
    key = _staff_key(client)
    h = _bearer(key["key"])
    minted = client.post(f"{GW}/keys", json={"name": "Audited"}, headers=h).json()
    client.delete(f"{GW}/keys/{minted['id']}", headers=h)
    db = lc()
    rows = db.query(LcApiAudit).filter(LcApiAudit.key_id == key["id"]).all()
    db.close()
    seen = {(r.method, r.route, r.status_code) for r in rows}
    assert ("POST", "/keys", 201) in {(m, p.rsplit(GW, 1)[-1] if GW in p else p, s) for m, p, s in seen} or any(
        m == "POST" and p.endswith("/keys") and s == 201 for m, p, s in seen
    )
    assert any(m == "DELETE" and "/keys/" in p and s == 204 for m, p, s in seen)


def test_the_service_never_mints_a_key_wider_than_its_minter(session_factory):
    """Defence in depth under the route gate: even a direct service call with
    a leads minter cannot produce a manage key (no widening)."""
    from modules.lead_capture.services.key_service import ScopeTooWide, issue

    db = session_factory()
    try:
        with pytest.raises(ScopeTooWide):
            issue(db, DEFAULT_TENANT_ID, name="wide", created_by=None, scope="manage", caller_scope="leads")
        row, _ = issue(db, DEFAULT_TENANT_ID, name="same", created_by=None, scope="leads", caller_scope="leads")
        assert row.scope == "leads"
        assert db.query(LcApiKey).filter(LcApiKey.name == "wide").count() == 0
    finally:
        db.close()
