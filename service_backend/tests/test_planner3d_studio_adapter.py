"""ECOHUB-DESIGNER-FORK red tests: the designer studio adapter (planner3d studio_adapter).

UAC: documentation/plans/planner3d-studio/s1-studio-adapter-acceptance-criteria.md (AC-1 .. AC-20).
The adapter answers the EDS fork's backend contract (fork `sorento/ADAPTER-CONTRACT.md`).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.config import settings
from app.models.connection import Connection
from app.models.status import Status
from app.models.tenant import Tenant
from app.secrets import encrypt_secret
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD, DEFAULT_TENANT_ID
from tests.planner3d_helpers import TENANT_B, glb_bytes, login, p3, worker_token  # noqa: F401

from modules.planner3d.models import P3Company, P3Settings, P3StudioDesign, P3StudioTicket
from modules.planner3d.services import catalogue_service, key_service
from modules.planner3d.studio_adapter import auth as studio_auth
from modules.planner3d.studio_adapter import products as studio_products

CODE = "SRT"
GW = "/api/v1/planner3d/studio/tickets"
BASE = "/planner3d/studio"
USER = {"id": "crm-user-7", "name": "Aina", "role": "DESIGNER"}


# ── setup ───────────────────────────────────────────────────────────────────

def _company(sf, tenant_id=DEFAULT_TENANT_ID, code=CODE, active=True):
    db = sf()
    try:
        db.add(P3Company(tenant_id=tenant_id, code=code, code_lookup=code.lower(), display_name="Sorento", active=active))
        db.commit()
    finally:
        db.close()


def _studio_switches(sf, tenant_id=DEFAULT_TENANT_ID, **on):
    """``staff`` / ``public``: the two designer switches in 3D Planner settings (both OFF without a row)."""
    db = sf()
    try:
        row = db.get(P3Settings, tenant_id)
        if row is None:
            row = P3Settings(tenant_id=tenant_id)
            db.add(row)
        for name, value in on.items():
            setattr(row, f"studio_{name}_enabled", value)
        db.commit()
    finally:
        db.close()


def _connection(sf, tenant_id=DEFAULT_TENANT_ID):
    db = sf()
    try:
        db.add(Connection(
            tenant_id=tenant_id, provider="planner_catalogue", type="catalogue", name="Catalogue",
            config_json={"baseUrl": "https://crm.example.com"}, credentials_json=encrypt_secret({"apiKey": "k"}),
            is_active=True,
        ))
        db.commit()
    finally:
        db.close()


def _gateway_key(sf, tenant_id=DEFAULT_TENANT_ID) -> str:
    db = sf()
    try:
        _row, key = key_service.issue(db, tenant_id, name="CRM", created_by=None)
        db.commit()
        return key
    finally:
        db.close()


def _crm_row(code, *, price="1260.00", length=680, width=365, height=735, front="length", facing=0, mount=None, model=True, cat="Water Closet"):
    return {
        "code": code, "name": f"{code} name", "category_code": "WC", "category_name": cat,
        "length_mm": length, "width_mm": width, "height_mm": height,
        "model_url": f"https://r2.example.com/{code}.glb?sig=x" if model else None,
        "front_side": front, "mounting_height_mm": mount, "facing_deg": facing,
        "list_price": price, "currency": "MYR", "cost_price": "700.00",
    }


ROWS = [
    _crm_row("SRTWC286-SH"),
    _crm_row("SRTWCX8840-P-SH", price="1020.00", length=375, width=675, height=815),
    _crm_row("SRTBF11847", price="2000.00", length=780, width=490, height=450, front="width", facing=90, mount=800, cat="Bathroom Furniture"),
    _crm_row("NO-MODEL", model=False),
]


@pytest.fixture
def crm(monkeypatch):
    """Fake CRM catalogue (C1) and model host behind the transport seams."""
    state = {"rows": list(ROWS), "status": 200, "model_status": 200, "model_body": glb_bytes("crm"), "model_type": "model/gltf-binary", "calls": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(str(request.url))
        if request.url.host == "r2.example.com":
            return httpx.Response(state["model_status"], content=state["model_body"], headers={"content-type": state["model_type"]})
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"error": "x"})
        if request.url.path.endswith("/categories"):
            return httpx.Response(200, json={"data": [{"code": "WC", "name": "Water Closet", "display_order": 1}]})
        offset = int(request.url.params.get("offset", "0"))
        page = state["rows"] if offset == 0 else []
        return httpx.Response(200, json={"data": page, "total": len(state["rows"]), "limit": 200, "offset": offset})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(catalogue_service, "TRANSPORT", transport)
    monkeypatch.setattr(catalogue_service, "assert_deliverable", lambda url, subject="": None)
    monkeypatch.setattr(studio_products, "TRANSPORT", transport)
    monkeypatch.setattr(studio_products, "assert_deliverable", lambda url, subject="": None)
    return state


@pytest.fixture
def world(p3):
    _studio_switches(p3, staff=True)
    _company(p3)
    _connection(p3)
    return p3


def _ticket(client, key, *, company=CODE, user=None, lead=None):
    body = {"company": company, "user": USER if user is None else user}
    if lead is not None:
        body["lead"] = lead
    return client.post(GW, json=body, headers={"Authorization": f"Bearer {key}"})


def _token(client, sf, user=None) -> str:
    key = _gateway_key(sf)
    res = _ticket(client, key, user=user)
    assert res.status_code == 201, res.text
    launch = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": res.json()["ticket"]})
    assert launch.status_code == 200, launch.text
    return launch.json()["access_token"]


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def tok(client, world):
    return _token(client, world)


def _draft(points=()):
    return {"schemaVersion": 1, "engineVersion": "x", "levels": [{"id": "l1", "name": "Ground", "walls": [], "mepPoints": list(points)}]}


def _point(i, code):
    return {"id": f"pt{i}", "ref": f"WC{i}", "symbolId": "wc", "discipline": "P", "attachment": {"kind": "free", "position": [0, 0]}, "heightMm": 0, "productId": code}


def _design(client, tok, name="Bathroom", draft=None):
    res = client.post(f"{BASE}/v1/studio/designs", json={"name": name, "draft": draft or _draft()}, headers=_h(tok))
    assert res.status_code == 201, res.text
    return res.json()


# ── AC-1 tickets ────────────────────────────────────────────────────────────

def test_ac1_gateway_issues_a_one_time_ticket(client, world):
    key = _gateway_key(world)
    res = _ticket(client, key)
    assert res.status_code == 201, res.text
    body = res.json()
    assert len(body["ticket"]) >= 40
    exp = datetime.fromisoformat(body["expiresAt"].replace("Z", "+00:00"))
    assert timedelta(seconds=50) < exp - datetime.now(timezone.utc) <= timedelta(seconds=60)
    db = world()
    try:
        row = db.query(P3StudioTicket).one()
        assert row.ticket_hash == hashlib.sha256(body["ticket"].encode()).hexdigest()
        assert body["ticket"] not in json.dumps({c.name: str(getattr(row, c.name)) for c in row.__table__.columns})
    finally:
        db.close()


def test_ac1_ticket_needs_a_key(client, world):
    assert client.post(GW, json={"company": CODE, "user": USER}).status_code == 401


@pytest.mark.parametrize("company", ["NOPE", "other-tenant"])
def test_ac1_unknown_or_foreign_company_is_404(client, world, company):
    _company(world, tenant_id=TENANT_B, code="other-tenant")
    assert _ticket(client, _gateway_key(world), company=company).status_code == 404


@pytest.mark.parametrize("user", [{}, {"id": "", "name": "A", "role": "DESIGNER"}, {"id": "u", "name": "A", "role": "MASTER_ADMIN"}, {"id": "u", "name": "", "role": "DESIGNER"}])
def test_ac1_bad_user_is_422(client, world, user):
    assert _ticket(client, _gateway_key(world), user=user).status_code == 422


# ── AC-2 launch ─────────────────────────────────────────────────────────────

def test_ac2_ticket_works_once(client, world):
    ticket = _ticket(client, _gateway_key(world)).json()["ticket"]
    first = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket})
    assert first.status_code == 200
    body = first.json()
    assert body["access_token"] and body["expires_at"]
    assert client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket}).status_code == 401


def test_ac2_expired_and_unknown_tickets_are_401(client, world):
    ticket = _ticket(client, _gateway_key(world)).json()["ticket"]
    db = world()
    try:
        row = db.query(P3StudioTicket).one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    finally:
        db.close()
    assert client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket}).status_code == 401
    assert client.post(f"{BASE}/v1/sorento/launch", json={"ticket": "x" * 43}).status_code == 401
    assert client.post(f"{BASE}/v1/sorento/launch", json={}).status_code == 401


# ── AC-3 / AC-4 / AC-5 sign-in ──────────────────────────────────────────────

def test_ac3_auth_me_is_the_crm_user(client, tok):
    res = client.get(f"{BASE}/v1/auth/me", headers=_h(tok))
    assert res.status_code == 200, res.text
    user = res.json()["user"]
    assert user == {
        "id": "crm-user-7", "name": "Aina", "email": None, "role": "DESIGNER", "organization_id": CODE,
        "organization_count": 1, "studio_access": True, "can_view_cost_price": False, "mask_cost_price": True,
        "guest": False,  # SS-STUDIO-ADAPTER-S4 G3
    }


def test_ac3_org_admin_role_passes_through(client, world):
    tok = _token(client, world, user={**USER, "role": "ORG_ADMIN"})
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(tok)).json()["user"]["role"] == "ORG_ADMIN"


@pytest.mark.parametrize("bad", [None, "Bearer", "Bearer x.y.z", "Basic abc"])
def test_ac4_bad_tokens_are_401(client, world, bad):
    headers = {"Authorization": bad} if bad else {}
    assert client.get(f"{BASE}/v1/auth/me", headers=headers).status_code == 401
    assert client.get(f"{BASE}/v1/studio/designs", headers=headers).status_code == 401


def test_ac4_expired_token_is_401(client, world, monkeypatch):
    tok = _token(client, world)
    real = studio_auth._now
    monkeypatch.setattr(studio_auth, "_now", lambda: real() + timedelta(hours=9))
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(tok)).status_code == 401


def test_ac4_tokens_never_cross(client, world):
    tok = _token(client, world)
    # A studio token is not an SS user token ...
    assert client.get("/auth/me", headers=_h(tok)).status_code == 401
    # ... and an SS user token is not a studio token.
    staff = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert client.get(f"{BASE}/v1/auth/me", headers=staff).status_code == 401


@pytest.mark.parametrize("case", ["company_off", "module_off", "suspended"])
def test_ac5_unavailable_tenant_or_company_is_403(client, world, case):
    tok = _token(client, world)
    db = world()
    try:
        if case == "company_off":
            db.query(P3Company).filter(P3Company.code == CODE).one().active = False
        elif case == "module_off":
            from app.services.app_store_service import AppStoreService
            AppStoreService(db).deactivate(DEFAULT_TENANT_ID, "planner3d")
        else:
            blocked = db.query(Status).filter(Status.blocks_access.is_(True)).first()
            db.get(Tenant, DEFAULT_TENANT_ID).status_id = blocked.id
        db.commit()
    finally:
        db.close()
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(tok)).status_code == 403


# ── AC-6 .. AC-9 products ───────────────────────────────────────────────────

def test_ac6_products_in_the_eds_shape(client, tok, crm):
    res = client.get(f"{BASE}/v1/studio/products", headers=_h(tok))
    assert res.status_code == 200, res.text
    rows = {r["id"]: r for r in res.json()}
    assert set(rows) == {"SRTWC286-SH", "SRTWCX8840-P-SH", "SRTBF11847"}
    wc = rows["SRTWC286-SH"]
    assert wc == {
        "id": "SRTWC286-SH", "code": "SRTWC286-SH", "name": "SRTWC286-SH name", "category": "plumbing", "unit": "pcs",
        "sellPrice": 1260.0, "color": "#f2f2f2", "width": 680, "depth": 365, "height": 735,
        "sorentoModel": {"mountMm": 0, "facingDeg": 0},
    }
    vanity = rows["SRTBF11847"]
    # front_side "width": the width_mm side runs along the wall.
    assert (vanity["width"], vanity["depth"], vanity["height"]) == (490, 780, 450)
    assert vanity["sorentoModel"] == {"mountMm": 800, "facingDeg": 90}
    assert all("cost" not in r for r in rows.values())


def test_ac7_model_bytes_are_read_server_side(client, tok, crm):
    res = client.get(f"{BASE}/v1/studio/products/SRTWC286-SH/model", headers=_h(tok))
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("model/gltf-binary")
    assert res.content == glb_bytes("crm")
    assert any("r2.example.com/SRTWC286-SH.glb" in c for c in crm["calls"])


def test_ac7_model_of_unplaceable_or_unknown_product_is_404(client, tok, crm):
    assert client.get(f"{BASE}/v1/studio/products/NO-MODEL/model", headers=_h(tok)).status_code == 404
    assert client.get(f"{BASE}/v1/studio/products/NOPE/model", headers=_h(tok)).status_code == 404


@pytest.mark.parametrize("case", ["status", "not_glb"])
def test_ac7_bad_model_answer_is_503(client, tok, crm, case):
    if case == "status":
        crm["model_status"] = 500
    else:
        crm["model_body"] = b"<html>nope</html>"
    assert client.get(f"{BASE}/v1/studio/products/SRTWC286-SH/model", headers=_h(tok)).status_code == 503


SAMPLES = Path(__file__).resolve().parents[2] / "service_frontend" / "public" / "planner3d-samples"


@pytest.fixture
def sandbox(client, p3, monkeypatch):
    """Development sandbox with the sample catalogue and no CRM connection."""
    monkeypatch.setattr(settings, "planner3d_sample_catalogue", True)
    monkeypatch.setattr(settings, "environment", "development")
    _company(p3)
    _studio_switches(p3, staff=True)
    return _token(client, p3)


def test_ac7_sandbox_serves_the_sample_models(client, sandbox):
    rows = client.get(f"{BASE}/v1/studio/products", headers=_h(sandbox)).json()
    assert "SMP-WC-01" in [r["id"] for r in rows]
    res = client.get(f"{BASE}/v1/studio/products/SMP-WC-01/model", headers=_h(sandbox))
    assert res.status_code == 200, res.text
    assert res.headers["content-type"].startswith("model/gltf-binary")
    assert res.content == (SAMPLES / "sample-toilet.glb").read_bytes()


def test_ac7_sample_models_only_in_the_sandbox(client, sandbox, monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    assert client.get(f"{BASE}/v1/studio/products/SMP-WC-01/model", headers=_h(sandbox)).status_code == 503


def test_ac8_crm_down_is_503_not_empty(client, tok, crm):
    crm["status"] = 500
    res = client.get(f"{BASE}/v1/studio/products", headers=_h(tok))
    assert res.status_code == 503
    assert isinstance(res.json()["detail"], str)


def test_ac9_catalog_has_category_folders_and_no_items(client, tok, crm):
    body = client.get(f"{BASE}/v1/studio/catalog", headers=_h(tok)).json()
    assert body["items"] == []
    assert body["folders"] == [{"id": "WC", "label": "Water Closet", "tier": "public"}]


# ── AC-10 / AC-11 MEP ───────────────────────────────────────────────────────

def test_ac10_plumbing_symbols_paged(client, tok):
    res = client.get(f"{BASE}/v1/studio/mep/symbols?page=1&page_size=100&discipline=P", headers=_h(tok))
    assert res.status_code == 200
    body = res.json()
    keys = {s["standard_key"] for s in body["items"]}
    assert {"wc", "wb", "ft"} <= keys
    assert body["total_count"] == len(body["items"])
    assert all(s["discipline"] == "P" for s in body["items"])
    one = client.get(f"{BASE}/v1/studio/mep/symbols?page=1&page_size=1", headers=_h(tok)).json()
    assert len(one["items"]) == 1 and one["total_count"] >= 3


def test_ac11_symbol_products_and_search(client, tok, crm):
    res = client.get(f"{BASE}/v1/studio/mep/symbols/wc/products", headers=_h(tok))
    assert res.status_code == 200
    rows = res.json()["products"]
    assert {r["product_id"] for r in rows} == {"SRTWC286-SH", "SRTWCX8840-P-SH", "SRTBF11847"}
    wc = next(r for r in rows if r["product_id"] == "SRTWC286-SH")
    assert wc["sku"] == "SRTWC286-SH" and wc["unit_price"] == "1260.00" and wc["cost_price"] is None
    found = client.get(f"{BASE}/v1/studio/mep/products/search?q=x8840&discipline=P&limit=10", headers=_h(tok)).json()
    assert [r["product_id"] for r in found] == ["SRTWCX8840-P-SH"]
    assert found[0]["discipline"] == "P" and found[0]["unit_price"] == "1020.00"
    assert client.get(f"{BASE}/v1/studio/mep/products/search?q=srt&limit=1", headers=_h(tok)).json().__len__() == 1


# ── AC-12 .. AC-16 designs ──────────────────────────────────────────────────

def test_ac12_create_list_get_rename(client, tok):
    d = _design(client, tok, name="  Master bath  ")
    assert d["name"] == "Master bath" and d["draftVersion"] == 1 and d["versions"] == [] and d["orgId"] == CODE
    assert d["id"].startswith("sdn_")
    listed = client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).json()
    assert [(x["id"], x["name"], x["versionCount"], x["leadId"]) for x in listed] == [(d["id"], "Master bath", 0, None)]
    got = client.get(f"{BASE}/v1/studio/designs/{d['id']}", headers=_h(tok)).json()
    assert got["draft"] == _draft()
    ren = client.patch(f"{BASE}/v1/studio/designs/{d['id']}", json={"name": "Guest bath"}, headers=_h(tok))
    assert ren.status_code == 200 and ren.json()["name"] == "Guest bath"


@pytest.mark.parametrize("name", ["", "   ", "x" * 121])
def test_ac12_bad_name_is_422(client, tok, name):
    res = client.post(f"{BASE}/v1/studio/designs", json={"name": name}, headers=_h(tok))
    assert res.status_code == 422
    assert res.json()["detail"][0]["type"] == "validation_error"


def test_ac12_create_without_draft_gets_an_empty_design(client, tok):
    res = client.post(f"{BASE}/v1/studio/designs", json={}, headers=_h(tok))
    assert res.status_code == 201
    body = res.json()
    assert body["name"] and isinstance(body["draft"]["levels"], list) and len(body["draft"]["levels"]) == 1


def test_ac12_other_company_cannot_see_the_design(client, world):
    tok = _token(client, world)
    d = _design(client, tok)
    _company(world, code="OTHER")
    key = _gateway_key(world)
    other = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": _ticket(client, key, company="OTHER").json()["ticket"]}).json()["access_token"]
    assert client.get(f"{BASE}/v1/studio/designs", headers=_h(other)).json() == []
    for method, path in [("get", ""), ("patch", ""), ("put", "/draft"), ("post", "/versions"), ("post", "/price-preview")]:
        res = getattr(client, method)(f"{BASE}/v1/studio/designs/{d['id']}{path}", headers={**_h(other), "If-Match": "1"}, **({} if method == "get" else {"json": {"name": "x", "draft": _draft()}}))
        assert res.status_code == 404, (method, path, res.status_code)


def test_ac13_draft_save_with_if_match(client, tok):
    d = _design(client, tok)
    new = _draft([_point(1, "SRTWC286-SH")])
    ok = client.put(f"{BASE}/v1/studio/designs/{d['id']}/draft", json={"draft": new}, headers={**_h(tok), "If-Match": "1"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["draftVersion"] == 2 and ok.json()["updatedAt"]
    stale = client.put(f"{BASE}/v1/studio/designs/{d['id']}/draft", json={"draft": _draft()}, headers={**_h(tok), "If-Match": "1"})
    assert stale.status_code == 409
    assert stale.json()["detail"][0]["type"] == "version_conflict"
    missing = client.put(f"{BASE}/v1/studio/designs/{d['id']}/draft", json={"draft": _draft()}, headers=_h(tok))
    assert missing.status_code == 409
    assert client.get(f"{BASE}/v1/studio/designs/{d['id']}", headers=_h(tok)).json()["draft"] == new


@pytest.mark.parametrize("draft", [None, [], {"levels": "x"}, {"levels": [], "pad": "x" * (2 * 1024 * 1024)}])
def test_ac13_bad_draft_is_422(client, tok, draft):
    d = _design(client, tok)
    res = client.put(f"{BASE}/v1/studio/designs/{d['id']}/draft", json={"draft": draft}, headers={**_h(tok), "If-Match": "1"})
    assert res.status_code == 422


def test_ac14_versions(client, tok):
    d = _design(client, tok)
    v1 = client.post(f"{BASE}/v1/studio/designs/{d['id']}/versions", json={"label": "First"}, headers=_h(tok))
    assert v1.status_code == 201, v1.text
    assert v1.json()["version"] == 1 and v1.json()["label"] == "First" and v1.json()["frozen"] is True
    v2 = client.post(f"{BASE}/v1/studio/designs/{d['id']}/versions", json={}, headers=_h(tok)).json()
    assert v2["version"] == 2 and v2["createdBy"] == "Aina"
    got = client.get(f"{BASE}/v1/studio/designs/{d['id']}", headers=_h(tok)).json()
    assert [v["version"] for v in got["versions"]] == [1, 2]
    assert client.get(f"{BASE}/v1/studio/designs", headers=_h(tok)).json()[0]["versionCount"] == 2


def test_ac15_price_preview_prices_mep_points(client, tok, crm):
    d = _design(client, tok)
    draft = _draft([_point(1, "SRTWC286-SH"), _point(2, "SRTWC286-SH"), _point(3, "SRTBF11847"), _point(4, "GONE")])
    points = [{"id": p["id"], "ref": p["ref"], "discipline": "P", "productId": p["productId"], "area": None} for p in draft["levels"][0]["mepPoints"]]
    res = client.post(f"{BASE}/v1/studio/designs/{d['id']}/price-preview", json={"draft": draft, "parts": [], "mep": {"version": 1, "points": points}}, headers=_h(tok))
    assert res.status_code == 200, res.text
    body = res.json()
    mep = body["mep"]
    lines = {l["product_id"]: l for l in mep["lines"]}
    assert lines["SRTWC286-SH"]["quantity"] == "2" and lines["SRTWC286-SH"]["unit_price"] == "1260.00"
    assert lines["SRTWC286-SH"]["total_price"] == "2520.00" and lines["SRTWC286-SH"]["refs"] == ["WC1", "WC2"]
    assert lines["SRTBF11847"]["total_price"] == "2000.00"
    assert mep["plumbing_total"] == "4520.00" and mep["total_price"] == "4520.00" and mep["electrical_total"] == "0.00"
    assert mep["priced"] is True and mep["total_cost"] is None
    assert [m.get("ref") for m in mep["missing"]] == ["WC4"]
    assert body["lines"] == [] and body["total"] == "4520.00" and body["currency"] == "MYR"


def test_ac16_quotation_is_slice_3(client, tok):
    d = _design(client, tok)
    q = client.get(f"{BASE}/v1/studio/designs/{d['id']}/quotation", headers=_h(tok))
    assert q.status_code == 200 and q.json()["exists"] is False
    s = client.post(f"{BASE}/v1/studio/designs/{d['id']}/sync-quotation", json={}, headers=_h(tok))
    assert s.status_code == 409 and isinstance(s.json()["detail"], str)


def test_ac14_version_read_is_the_frozen_document(client, tok):
    # EDS versions menu (components/editor/versions-menu.tsx:111) reads the bare DesignFile.
    d = _design(client, tok, draft=_draft([_point(1, "SRTWC286-SH")]))
    client.post(f"{BASE}/v1/studio/designs/{d['id']}/versions", json={}, headers=_h(tok))
    client.put(f"{BASE}/v1/studio/designs/{d['id']}/draft", json={"draft": _draft()}, headers={**_h(tok), "If-Match": "1"})
    res = client.get(f"{BASE}/v1/studio/designs/{d['id']}/versions/1", headers=_h(tok))
    assert res.status_code == 200, res.text
    assert res.json() == _draft([_point(1, "SRTWC286-SH")])
    assert client.get(f"{BASE}/v1/studio/designs/{d['id']}/versions/2", headers=_h(tok)).status_code == 404
    assert client.get(f"{BASE}/v1/studio/designs/{d['id']}/versions/x", headers=_h(tok)).status_code == 404


@pytest.mark.parametrize("path", [
    # 404 = "never synced" for EDS (lib/design-quotation-sync.ts:62-69); a bare [] crashed the parity page.
    "/v1/studio/designs/{id}/quotation/parity-report",
    # A single floor plan: none exist here; a bare [] broke "Use this plan" with a raw TypeError.
    "/v1/studio/floor-plans/fp-1",
])
def test_ac18_single_reads_that_do_not_exist_are_404(client, tok, path):
    d = _design(client, tok)
    assert client.get(f"{BASE}{path.format(id=d['id'])}", headers=_h(tok)).status_code == 404


# ── AC-17 / AC-18 not offered ───────────────────────────────────────────────

@pytest.mark.parametrize("path,expect", [
    ("/v1/studio/option-lists", {"factoryRules": [], "hingeCount": [], "lists": []}),
    ("/v1/studio/material-packages", []),
    ("/v1/studio/templates", {"items": [], "total_count": 0}),
    ("/v1/studio/mep/title-blocks", {"items": [], "total_count": 0}),
    ("/v1/leads?q=ab", {"leads": []}),
    # EDS FloorPlanPage (lib/floor-plan-library.ts:166): a bare [] crashed the studio home.
    ("/v1/studio/floor-plans?tier=personal", {"items": [], "total_items": 0, "limit": 0, "offset": 0}),
    ("/v1/studio/floor-plans/pending-promotions", {"items": [], "total_items": 0, "limit": 0, "offset": 0}),
    # EDS MEP history (lib/mep-versions.ts:19): a bare [] crashed the panel.
    ("/v1/studio/mep/designs/d-1/versions?page=1&page_size=20", {"items": [], "total_count": 0}),
])
def test_ac17_not_offered_routes_are_empty(client, tok, path, expect):
    res = client.get(f"{BASE}{path}", headers=_h(tok))
    assert res.status_code == 200
    assert res.json() == expect


def test_ac17_factory_settings_keeps_limits(client, tok):
    body = client.get(f"{BASE}/v1/studio/factory-settings", headers=_h(tok)).json()
    assert body["boardSizes"] == [] and body["edgeBands"] == [] and body["processes"] == []
    assert set(body["limits"]) == {"maxDoorHeight", "maxDoorWidth", "maxPanelLength", "maxPanelWidth", "minPanelWidth"}


def test_ac18_other_reads_are_empty_lists_and_writes_404(client, tok):
    assert client.get(f"{BASE}/v1/studio/cabinets", headers=_h(tok)).json() == []
    assert client.get(f"{BASE}/v1/studio/production/jobs", headers=_h(tok)).json() == []
    assert client.post(f"{BASE}/v1/studio/cabinets", json={}, headers=_h(tok)).status_code == 404
    assert client.get(f"{BASE}/v1/studio/cabinets").status_code == 401


# ── AC-20 ───────────────────────────────────────────────────────────────────

def test_ac20_nothing_secret_is_logged(client, world, crm, caplog):
    caplog.set_level("DEBUG")
    key = _gateway_key(world)
    ticket = _ticket(client, key).json()["ticket"]
    token = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket}).json()["access_token"]
    client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket})
    client.get(f"{BASE}/v1/studio/products", headers=_h(token))
    text = caplog.text
    assert ticket not in text and token not in text and key not in text


def test_design_rows_are_tenant_and_company_scoped(client, tok, world):
    d = _design(client, tok)
    db = world()
    try:
        row = db.get(P3StudioDesign, d["id"])
        assert row.tenant_id == DEFAULT_TENANT_ID and row.created_by_ref == "crm-user-7"
    finally:
        db.close()


@pytest.mark.parametrize("url", ["/planner3d-samples/../../service_backend/app/config.py", "/planner3d-samples/other.glb", "/planner3d-samples/unused.glb"])
def test_ac7_sample_reader_reads_only_listed_sample_files(monkeypatch, url):
    monkeypatch.setattr(settings, "planner3d_sample_catalogue", True)
    monkeypatch.setattr(settings, "environment", "development")
    assert catalogue_service.sample_model_bytes(url) is None
    assert catalogue_service.sample_model_bytes("/planner3d-samples/sample-toilet.glb") is not None


# ── slice 3: design lines for design.saved (CRM makes the C6 from the lead, crew s10 Q2 a) ──

def test_s3_design_lines_count_each_product_across_levels():
    from modules.planner3d.studio_adapter import lines
    draft = {"levels": [
        {"mepPoints": [{"productId": "SRTWC286-SH"}, {"productId": "SRTBF11847"}, {"productId": "SRTWC286-SH"}, {"symbolId": "ft"}]},
        {"mepPoints": [{"productId": " SRTWC286-SH "}, {"productId": ""}, {"productId": 7}]},
        {},
    ]}
    assert lines.design_lines(draft) == [
        {"productCode": "SRTBF11847", "quantity": 1, "zone": None},
        {"productCode": "SRTWC286-SH", "quantity": 3, "zone": None},
    ]


def test_s3_design_lines_are_capped_and_safe_on_junk():
    from modules.planner3d.studio_adapter import lines
    assert lines.design_lines(None) == [] and lines.design_lines({"levels": "x"}) == []
    many = {"levels": [{"mepPoints": [{"productId": f"P{i:04d}"} for i in range(250)]}]}
    assert len(lines.design_lines(many)) == lines.MAX_LINES == 200
    long_code = {"levels": [{"mepPoints": [{"productId": "X" * 101}]}]}
    assert lines.design_lines(long_code) == []



# ── slice 3: designer from a CRM lead (s3-lead-designer-acceptance-criteria.md) ──

LEAD = {"id": "lead-42", "code": "RL-0042", "customer": "Tan Ah Kow"}


def _lead_launch(client, sf, *, company=CODE, lead=LEAD):
    res = _ticket(client, _gateway_key(sf), company=company, lead=lead)
    assert res.status_code == 201, res.text
    out = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": res.json()["ticket"]})
    assert out.status_code == 200, out.text
    return out.json()


@pytest.mark.parametrize("lead", ["x", {"id": ""}, {"id": "a" * 65}, {"id": "l", "code": 5}, {"id": "l", "customer": "c" * 201}])
def test_s3_ac1_bad_lead_is_422(client, world, lead):
    assert _ticket(client, _gateway_key(world), lead=lead).status_code == 422


def test_s3_ac2_lead_launch_opens_that_leads_design(client, world):
    first = _lead_launch(client, world)
    assert first["designId"]
    d = client.get(f"{BASE}/v1/studio/designs/{first['designId']}", headers=_h(first["access_token"])).json()
    assert (d["leadId"], d["leadName"], d["name"]) == ("lead-42", "Tan Ah Kow", "RL-0042 Tan Ah Kow")
    assert _lead_launch(client, world)["designId"] == first["designId"]
    plain = client.post(f"{BASE}/v1/sorento/launch", json={"ticket": _ticket(client, _gateway_key(world)).json()["ticket"]}).json()
    assert "designId" not in plain


def test_s3_ac2_another_company_never_gets_that_design(client, world):
    _company(world, code="OTH")
    mine = _lead_launch(client, world)["designId"]
    other = _lead_launch(client, world, company="OTH")
    assert other["designId"] != mine
    assert client.get(f"{BASE}/v1/studio/designs/{mine}", headers=_h(other["access_token"])).status_code == 404


def test_s3_ac3_ac4_the_studio_reads_ticket_leads(client, world):
    _company(world, code="OTH")
    tok = _lead_launch(client, world)["access_token"]
    one = client.get(f"{BASE}/v1/leads/lead-42", headers=_h(tok))
    assert one.status_code == 200, one.text
    assert one.json() == {"id": "lead-42", "lead_ref": "RL-0042", "client": {"full_name": "Tan Ah Kow"}, "status": "open"}
    assert client.get(f"{BASE}/v1/leads/nope", headers=_h(tok)).status_code == 404
    assert [l["id"] for l in client.get(f"{BASE}/v1/leads?q=tan", headers=_h(tok)).json()["leads"]] == ["lead-42"]
    assert client.get(f"{BASE}/v1/leads?q=zzz", headers=_h(tok)).json() == {"leads": []}
    other = _lead_launch(client, world, company="OTH", lead={"id": "lead-9", "code": "RL-9", "customer": "Other"})["access_token"]
    assert client.get(f"{BASE}/v1/leads/lead-42", headers=_h(other)).status_code == 404


@pytest.fixture
def sent(monkeypatch):
    from app.services import webhook_post
    from modules.planner3d.services import events_service

    calls = []

    def fake_post(url, *, content, headers, timeout):
        calls.append({"url": url, "body": content, "headers": headers})
        return webhook_post.PostReply(status_code=200)

    monkeypatch.setattr(events_service, "_post", fake_post)
    monkeypatch.setattr(events_service, "_check_address", lambda url, budget: budget)
    return calls


def _crm_receiver(client):
    staff = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.post("/planner3d/receivers", json={"url": "https://crm.example.test/api/v1/public/planner/events", "events": ["design.saved"]}, headers=staff)
    assert res.status_code == 201, res.text
    return res.json()


def test_s3_ac6_ac7_save_version_sends_the_lead_its_design(client, world, sent, caplog):
    from modules.planner3d.services import events_service

    receiver = _crm_receiver(client)
    launched = _lead_launch(client, world)
    tok, design_id = launched["access_token"], launched["designId"]
    draft = _draft([_point(1, "SRTWC286-SH"), _point(2, "SRTWC286-SH"), _point(3, "SRTBF11847")])
    assert client.put(f"{BASE}/v1/studio/designs/{design_id}/draft", json={"draft": draft}, headers={**_h(tok), "If-Match": "1"}).status_code == 200
    assert client.post(f"{BASE}/v1/studio/designs/{design_id}/versions", json={}, headers=_h(tok)).status_code == 201
    assert len(sent) == 1
    call = sent[0]
    assert call["headers"]["X-Planner3d-Event"] == "design.saved"
    assert events_service.verify(receiver["secret"], call["headers"]["X-Planner3d-Signature"], call["body"])
    data = json.loads(call["body"])["data"]
    assert data["designId"] == design_id and data["revision"] == 1 and data["company"] == CODE and data["leadId"] == "lead-42"
    assert data["lines"] == [{"productCode": "SRTBF11847", "quantity": 1, "zone": None}, {"productCode": "SRTWC286-SH", "quantity": 2, "zone": None}]
    assert data["savedAt"].endswith("Z")
    assert not {"person", "consent", "shareUrl"} & set(data)
    client.post(f"{BASE}/v1/studio/designs/{design_id}/versions", json={}, headers=_h(tok))
    assert json.loads(sent[1]["body"])["data"]["revision"] == 2
    assert "SRTWC286" not in caplog.text and receiver["secret"] not in caplog.text


def test_s3_ac6_design_without_a_lead_sends_nothing(client, tok, sent):
    _crm_receiver(client)
    d = _design(client, tok)
    assert client.post(f"{BASE}/v1/studio/designs/{d['id']}/versions", json={}, headers=_h(tok)).status_code == 201
    assert sent == []
