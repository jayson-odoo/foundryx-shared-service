"""SS-STUDIO-ADAPTER-S4 PR 2 red tests: the studio guest (G3 public start, G5 guest scope).

Card: documentation/plans/planner3d-studio/s4-studio-adapter-card.md. Contract: module-contract 3.10.
G3 `POST /v1/sorento/public/start {company, source?}` (company per crew-ask 7650238318 option (a)): no bearer,
own per-IP bucket keyed by ``client_ip`` (SS-118), gated like the public planner (company active, module on,
the tenant's public planner switch on; any miss = the same 404). Answers a 24 h guest token scoped to ONE new
design. G5: the guest reaches only its own design's editor routes plus the catalogue reads the editor needs;
everything else, and every other design, answers 403.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import jwt

from app.config import settings
from tests.conftest import DEFAULT_TENANT_ID
from tests.planner3d_helpers import TENANT_B, p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, CODE, _company, _connection, _design, _draft, _h, crm, tok, world  # noqa: F401
from modules.planner3d.models import P3Company, P3Settings, P3StudioDesign
from modules.planner3d.studio_adapter import auth as studio_auth

START = f"{BASE}/v1/sorento/public/start"


def _switch(sf, on=True, tenant_id=DEFAULT_TENANT_ID):
    db = sf()
    try:
        row = db.query(P3Settings).filter(P3Settings.tenant_id == tenant_id).first()
        if row is None:
            row = P3Settings(tenant_id=tenant_id)
            db.add(row)
        row.studio_public_enabled = on
        db.commit()
    finally:
        db.close()


@pytest.fixture
def pub(world):
    _switch(world)
    return world


def _hourly(sf, n):
    """3D Planner settings, "Public designs per hour, per connection"."""
    db = sf()
    try:
        db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).update({"studio_hourly_starts": n})
        db.commit()
    finally:
        db.close()


def _start(client, company=CODE, **extra):
    body = {"company": company, **extra}
    return client.post(START, json=body)


@pytest.fixture
def guest(client, pub):
    res = _start(client)
    assert res.status_code == 200, res.text
    return res.json()


def _row(sf, design_id):
    db = sf()
    try:
        return db.get(P3StudioDesign, design_id)
    finally:
        db.close()


def _hand_over(sf, design_id, lead):
    """What "Open designer" on the customer's lead does (``contact.take_over``)."""
    db = sf()
    try:
        studio_designs.hand_over(db, db.get(P3StudioDesign, design_id), lead)
        db.commit()
    finally:
        db.close()


# ── G3 start ────────────────────────────────────────────────────────────────

def test_g3_start_answers_a_guest_token_and_one_new_design(client, pub):
    res = _start(client, source="landing")
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"access_token", "expires_at", "designId"}
    expires = datetime.fromisoformat(body["expires_at"].replace("Z", "+00:00"))
    left = expires - datetime.now(timezone.utc)
    assert timedelta(hours=23, minutes=58) < left <= timedelta(hours=24)
    row = _row(pub, body["designId"])
    assert row is not None and row.tenant_id == DEFAULT_TENANT_ID
    assert row.created_by_ref.startswith("guest:") and row.lead_ref is None
    assert row.draft_json["levels"][0]["mepPoints"] == []


def test_g3_every_start_is_its_own_design_and_guest(client, pub):
    a, b = _start(client).json(), _start(client).json()
    assert a["designId"] != b["designId"]
    assert _row(pub, a["designId"]).created_by_ref != _row(pub, b["designId"]).created_by_ref


def test_g3_the_token_is_a_studio_token_with_the_design_claim(client, guest):
    claims = jwt.decode(guest["access_token"], studio_auth._key(), algorithms=["HS256"], audience=studio_auth.AUDIENCE)
    assert claims["guest"] is True and claims["did"] == guest["designId"] and claims["role"] == "DESIGNER"
    assert claims["exp"] - claims["iat"] == 24 * 3600


@pytest.mark.parametrize("case", ["unknown", "switch_off", "inactive", "module_off"])
def test_g3_a_closed_company_is_the_same_404(client, world, case, monkeypatch):
    _switch(world, on=case != "switch_off")
    code = CODE
    if case == "unknown":
        code = "NOPE"
    if case == "inactive":
        db = world()
        try:
            db.query(P3Company).update({P3Company.active: False})
            db.commit()
        finally:
            db.close()
    if case == "module_off":
        from modules.planner3d import gateway_auth
        monkeypatch.setattr(gateway_auth, "module_enabled", lambda db, tid: False)
        monkeypatch.setattr("modules.planner3d.services.company_service.module_enabled", lambda db, tid: False)
    res = _start(client, company=code)
    assert res.status_code == 404
    assert res.json() == {"detail": "This page is not available."}


def test_g3_no_design_is_made_when_the_start_is_refused(client, world):
    _start(client)  # switch off
    db = world()
    try:
        assert db.query(P3StudioDesign).count() == 0
    finally:
        db.close()


@pytest.mark.parametrize("body", [None, {}, {"company": 5}, {"company": ""}, {"company": CODE, "source": 7},
                                  {"company": CODE, "source": "x" * 65}])
def test_g3_bad_body_is_422(client, pub, body):
    res = client.post(START, json=body) if body is not None else client.post(START)
    assert res.status_code == 422
    assert res.json()["detail"][0]["type"] == "validation_error"


def test_g3_needs_no_bearer_and_ignores_one(client, pub, tok):
    res = client.post(START, json={"company": CODE}, headers=_h(tok))
    assert res.status_code == 200
    claims = _unverified_claims(res.json()["access_token"])
    assert claims["guest"] is True


def test_g3_start_is_rate_limited_per_ip(client, pub):
    _hourly(pub, 3)
    codes = [_start(client).status_code for _ in range(3)]
    assert codes == [200, 200, 200]
    res = _start(client)
    assert res.status_code == 429 and "Retry-After" in res.headers
    # One count per connection, whatever the company: 3 are taken, and an unknown code is refused from 5 on.
    assert [_start(client, company="NOPE").status_code for _ in range(3)] == [404, 404, 429]


def test_g3_refused_starts_count_too(client, world, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_start_max_requests", 2)
    assert [_start(client, company="NOPE").status_code for _ in range(2)] == [404, 404]
    assert _start(client, company="NOPE").status_code == 429


def test_g3_client_written_forwarded_for_does_not_mint_a_new_bucket(client, pub):
    """SS-118: without a trusted proxy the X-Forwarded-For header is the client's own text."""
    _hourly(pub, 2)
    for i in range(2):
        assert client.post(START, json={"company": CODE}, headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code == 200
    res = client.post(START, json={"company": CODE}, headers={"X-Forwarded-For": "203.0.113.99"})
    assert res.status_code == 429


def test_g3_bucket_is_its_own(client, pub, monkeypatch):
    """Spending the public planner's bucket never blocks a start, and the reverse."""
    monkeypatch.setattr(settings, "throttle_planner3d_public_max_requests", 1)
    client.get(f"/public/planner3d/{CODE}/config")
    client.get(f"/public/planner3d/{CODE}/config")
    assert _start(client).status_code == 200


# ── auth/me ─────────────────────────────────────────────────────────────────

def test_g3_auth_me_says_guest(client, guest):
    user = client.get(f"{BASE}/v1/auth/me", headers=_h(guest["access_token"])).json()["user"]
    assert user["guest"] is True and user["role"] == "DESIGNER"
    assert user["can_view_cost_price"] is False and user["mask_cost_price"] is True
    assert user["email"] is None and user["organization_id"] == CODE
    assert user["name"] == "Guest" and isinstance(user["id"], str) and user["id"]


def test_g3_auth_me_says_not_guest_for_a_crm_user(client, tok):
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(tok)).json()["user"]["guest"] is False


# ── G5 scope: allowed on its own design ─────────────────────────────────────

def test_g5_guest_edits_its_own_design(client, guest):
    h, did = _h(guest["access_token"]), guest["designId"]
    got = client.get(f"{BASE}/v1/studio/designs/{did}", headers=h)
    assert got.status_code == 200, got.text
    v = got.json()["draftVersion"]
    saved = client.put(f"{BASE}/v1/studio/designs/{did}/draft", json={"draft": _draft()}, headers={**h, "If-Match": str(v)})
    assert saved.status_code == 200, saved.text
    assert client.patch(f"{BASE}/v1/studio/designs/{did}", json={"name": "My bathroom"}, headers=h).status_code == 200
    ver = client.post(f"{BASE}/v1/studio/designs/{did}/versions", json={}, headers=h)
    assert ver.status_code == 201, ver.text
    assert client.get(f"{BASE}/v1/studio/designs/{did}/versions/1", headers=h).status_code == 200


def test_g5_guest_quotes_its_own_design(client, guest, crm):
    h, did = _h(guest["access_token"]), guest["designId"]
    assert client.post(f"{BASE}/v1/studio/designs/{did}/price-preview", json={"draft": _draft()}, headers=h).status_code == 200
    assert client.get(f"{BASE}/v1/studio/designs/{did}/quotation", headers=h).status_code == 200
    sync = client.post(f"{BASE}/v1/studio/designs/{did}/sync-quotation", json={}, headers=h)
    assert sync.status_code == 409 and sync.json()["detail"] != "forbidden"  # same answer as a CRM user (slice 3)
    assert client.post(f"{BASE}/v1/studio/designs/{did}/suggest-layout", json={"draft": _draft()}, headers=h).status_code == 422
    assert client.get(f"{BASE}/v1/studio/mep/designs/{did}/versions", headers=h).status_code == 200
    assert client.get(f"{BASE}/v1/studio/designs/{did}/quotation/parity-report", headers=h).status_code == 404


def test_g5_guest_price_preview_carries_no_cost(client, guest, crm):
    h, did = _h(guest["access_token"]), guest["designId"]
    from tests.test_planner3d_studio_adapter import _point
    body = client.post(f"{BASE}/v1/studio/designs/{did}/price-preview", json={"draft": _draft([_point(1, "SRTWC286-SH")])}, headers=h).json()
    assert "700" not in str(body)

    def costs(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if "cost" in k:
                    yield v
                yield from costs(v)
        elif isinstance(node, list):
            for v in node:
                yield from costs(v)

    found = list(costs(body))
    assert found and all(v is None for v in found)


@pytest.mark.parametrize("path", [
    "/v1/studio/products", "/v1/studio/catalog", "/v1/studio/render-providers", "/v1/studio/mep/symbols",
    "/v1/studio/mep/symbols/wc/products", "/v1/studio/mep/products/search?q=wc", "/v1/studio/mep/title-blocks",
    # constant empty shapes the editor loads at start (no tenant data)
    "/v1/studio/templates", "/v1/studio/factory-settings", "/v1/studio/option-lists", "/v1/studio/material-packages",
    "/v1/studio/floor-plans",
])
def test_g5_guest_reads_the_catalogue_the_editor_needs(client, guest, crm, path):
    res = client.get(f"{BASE}{path}", headers=_h(guest["access_token"]))
    assert res.status_code == 200, (path, res.text)
    assert "700.00" not in res.text


def test_g5_guest_reads_a_product_model(client, guest, crm):
    res = client.get(f"{BASE}/v1/studio/products/SRTWC286-SH/model", headers=_h(guest["access_token"]))
    assert res.status_code == 200


# ── G5 scope: 403 everywhere else ───────────────────────────────────────────

@pytest.mark.parametrize("method,path", [
    ("GET", "/v1/studio/designs"),
    ("POST", "/v1/studio/designs"),
    ("GET", "/v1/leads"),
    ("GET", "/v1/leads/L1"),
    ("GET", "/v1/studio/floor-plans/p1"),
    ("GET", "/v1/studio/unknown-read"),
    ("POST", "/v1/studio/anything/else"),
    ("DELETE", "/v1/studio/designs/x"),
])
def test_g5_guest_is_403_on_every_other_route(client, guest, crm, method, path):
    res = client.request(method, f"{BASE}{path}", json={}, headers=_h(guest["access_token"]))
    assert res.status_code == 403, (method, path, res.status_code, res.text)
    assert res.json() == {"detail": "Not available as a guest."}


_DESIGN_ROUTES = [
    ("GET", "/v1/studio/designs/{id}"),
    ("PATCH", "/v1/studio/designs/{id}"),
    ("PUT", "/v1/studio/designs/{id}/draft"),
    ("POST", "/v1/studio/designs/{id}/versions"),
    ("GET", "/v1/studio/designs/{id}/versions/1"),
    ("POST", "/v1/studio/designs/{id}/price-preview"),
    ("POST", "/v1/studio/designs/{id}/suggest-layout"),
    ("GET", "/v1/studio/designs/{id}/quotation"),
    ("POST", "/v1/studio/designs/{id}/sync-quotation"),
    ("GET", "/v1/studio/designs/{id}/quotation/parity-report"),
    ("GET", "/v1/studio/mep/designs/{id}/versions"),
]


@pytest.mark.parametrize("method,path", _DESIGN_ROUTES)
def test_g5_guest_is_403_on_a_crm_design_of_its_company(client, guest, tok, crm, method, path):
    other = _design(client, tok)["id"]
    res = client.request(method, f"{BASE}{path.format(id=other)}", json={"draft": _draft(), "name": "x"},
                         headers={**_h(guest["access_token"]), "If-Match": "1"})
    assert res.status_code == 403, (method, path, res.text)


@pytest.mark.parametrize("method,path", _DESIGN_ROUTES)
def test_g5_guest_is_403_on_another_guests_design(client, guest, crm, method, path):
    other = _start(client).json()["designId"]
    res = client.request(method, f"{BASE}{path.format(id=other)}", json={"draft": _draft(), "name": "x"},
                         headers={**_h(guest["access_token"]), "If-Match": "1"})
    assert res.status_code == 403, (method, path, res.text)


def test_g5_a_guest_never_changes_another_design(client, pub, guest, tok):
    other = _design(client, tok, name="Kept")
    client.patch(f"{BASE}/v1/studio/designs/{other['id']}", json={"name": "Taken"}, headers=_h(guest["access_token"]))
    client.put(f"{BASE}/v1/studio/designs/{other['id']}/draft", json={"draft": _draft()},
               headers={**_h(guest["access_token"]), "If-Match": "1"})
    row = _row(pub, other["id"])
    assert row.name == "Kept" and row.draft_version == 1


def test_g5_guest_design_is_403_for_a_guest_of_a_made_up_design_id(client, guest):
    res = client.get(f"{BASE}/v1/studio/designs/sdn_missing", headers=_h(guest["access_token"]))
    assert res.status_code == 403


def test_g5_crm_user_reaches_everything_and_a_guests_design_once_its_lead_opened_it(client, pub, tok, guest, crm):
    _hand_over(pub, guest["designId"], "L-1001")
    assert client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=_h(tok)).status_code == 200
    assert client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).status_code == 200
    assert client.get(f"{BASE}/v1/leads", headers=_h(tok)).status_code == 200


# ── token life and tampering ────────────────────────────────────────────────

def test_g5_expired_guest_token_is_401(client, guest, monkeypatch):
    later = datetime.now(timezone.utc) + timedelta(hours=24, minutes=1)
    monkeypatch.setattr(studio_auth, "_now", lambda: later)
    res = client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=_h(guest["access_token"]))
    assert res.status_code == 401


def _forge(started, **changes):
    claims = jwt.decode(started["access_token"], studio_auth._key(), algorithms=["HS256"], audience=studio_auth.AUDIENCE)
    claims.update(changes)
    return claims


def test_g5_a_token_signed_with_another_key_is_401(client, guest):
    bad = jwt.encode(_forge(guest, did="sdn_other"), "not-the-key", algorithm="HS256")
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(bad)).status_code == 401


@pytest.mark.parametrize("changes", [{"did": None}, {"did": 5}, {"did": ""}, {"guest": "yes"}])
def test_g5_a_guest_token_without_a_clean_design_claim_is_401(client, guest, changes):
    token = jwt.encode(_forge(guest, **changes), studio_auth._key(), algorithm="HS256")
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 401


def test_g5_a_guest_token_longer_than_24h_is_401(client, guest):
    claims = _forge(guest)
    claims["exp"] = claims["iat"] + 25 * 3600
    token = jwt.encode(claims, studio_auth._key(), algorithm="HS256")
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 401


def test_g5_guest_is_403_once_the_public_switch_is_off(client, pub, guest):
    _switch(pub, on=False)
    res = client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=_h(guest["access_token"]))
    assert res.status_code == 403


def test_g5_guest_never_reaches_the_launch_or_gateway(client, guest):
    h = _h(guest["access_token"])
    assert client.post("/api/v1/planner3d/studio/tickets", json={"company": CODE}, headers=h).status_code == 401


# ── security review round 1 ─────────────────────────────────────────────────

from modules.planner3d.studio_adapter import designs as studio_designs  # noqa: E402
from modules.planner3d.studio_adapter import leads as studio_leads  # noqa: E402


def _remember_lead(sf, lead_id="L-1001", customer="Customer One"):
    db = sf()
    try:
        studio_leads.remember(db, DEFAULT_TENANT_ID, _company_id(sf), {"id": lead_id, "code": "LD-1", "customer": customer})
        db.commit()
    finally:
        db.close()


def _company_id(sf):
    db = sf()
    try:
        return db.query(P3Company).filter(P3Company.code_lookup == CODE.lower()).one().id
    finally:
        db.close()


def test_sr1_guest_rename_never_links_a_lead(client, pub, guest):
    _remember_lead(pub)
    h, did = _h(guest["access_token"]), guest["designId"]
    res = client.patch(f"{BASE}/v1/studio/designs/{did}", json={"name": "Mine", "leadId": "L-1001"}, headers=h)
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "Mine" and body["leadId"] is None and body["leadName"] is None
    assert "Customer One" not in res.text
    assert _row(pub, did).lead_ref is None


def test_sr1_guest_never_sees_a_linked_lead(client, pub, guest, tok):
    _remember_lead(pub)
    _hand_over(pub, guest["designId"], "L-1001")
    assert _row(pub, guest["designId"]).lead_ref == "L-1001"
    res = client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=_h(guest["access_token"]))
    assert res.json()["leadId"] is None and res.json()["leadName"] is None and "Customer One" not in res.text


def test_sr1_guest_versions_are_capped(client, guest, monkeypatch):
    h, did = _h(guest["access_token"]), guest["designId"]
    monkeypatch.setattr(studio_designs, "GUEST_MAX_VERSIONS", 3)
    codes = [client.post(f"{BASE}/v1/studio/designs/{did}/versions", json={}, headers=h).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 409]


def test_sr1_guest_version_cap_is_20():
    assert studio_designs.GUEST_MAX_VERSIONS == 20


def test_sr1_crm_user_versions_are_not_capped(client, tok, monkeypatch):
    monkeypatch.setattr(studio_designs, "GUEST_MAX_VERSIONS", 1)
    did = _design(client, tok)["id"]
    codes = [client.post(f"{BASE}/v1/studio/designs/{did}/versions", json={}, headers=_h(tok)).status_code for _ in range(3)]
    assert codes == [201, 201, 201]


def test_sr1_guest_requests_are_rate_limited_per_guest(client, guest, crm, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_guest_max_requests", 3)
    h = _h(guest["access_token"])
    codes = [client.get(f"{BASE}/v1/studio/designs/{guest['designId']}", headers=h).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    res = client.get(f"{BASE}/v1/studio/products", headers=h)
    assert res.status_code == 429 and "Retry-After" in res.headers and res.json() == {"detail": "Too many requests. Try again shortly."}


def test_sr1_crm_users_are_not_in_the_guest_bucket(client, guest, tok, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_studio_guest_max_requests", 1)
    for _ in range(3):
        assert client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).status_code == 200


def test_sr1_guest_designs_stay_out_of_the_crm_list_until_linked(client, pub, guest, tok):
    _design(client, tok, name="Staff design")
    names = [d["id"] for d in client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).json()]
    assert guest["designId"] not in names and len(names) == 1
    _hand_over(pub, guest["designId"], "L-1001")
    names = [d["id"] for d in client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).json()]
    assert guest["designId"] in names


def test_sr1_studio_bodies_are_capped(client, pub):
    big = b'{"company": "' + b"x" * (5 * 1024 * 1024) + b'"}'
    res = client.post(START, content=big, headers={"content-type": "application/json"})
    assert res.status_code == 413 and res.json() == {"detail": "Request body is too large."}


@pytest.mark.parametrize("changes", [{"role": "ORG_ADMIN"}])
def test_sr1_a_guest_token_must_be_a_designer(client, guest, changes):
    token = jwt.encode(_forge(guest, **changes), studio_auth._key(), algorithm="HS256")
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 401


def test_sr1_a_design_claim_without_the_guest_flag_is_401(client, guest):
    claims = _forge(guest)
    del claims["guest"]
    token = jwt.encode(claims, studio_auth._key(), algorithm="HS256")
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 401


def test_sr2_client_written_forwarded_for_does_not_mint_a_guest_bucket(client, guest, monkeypatch):
    """SS-118 for the guest bucket: without a trusted proxy X-Forwarded-For is the client's own text."""
    monkeypatch.setattr(settings, "throttle_planner3d_studio_guest_max_requests", 2)
    h = _h(guest["access_token"])
    url = f"{BASE}/v1/studio/designs/{guest['designId']}"
    codes = [client.get(url, headers={**h, "X-Forwarded-For": f"198.51.100.{i}"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


def test_sr2_guest_designs_stay_out_of_the_unlinked_view(client, guest, tok):
    rows = client.get(f"{BASE}/v1/studio/designs?unlinked=1", headers=_h(tok)).json()
    assert guest["designId"] not in [d["id"] for d in rows]


def _unverified_claims(token: str) -> dict:
    """A token's claims without checking its signature (test inspection only)."""
    import jwt

    return jwt.decode(token, options={"verify_signature": False})
