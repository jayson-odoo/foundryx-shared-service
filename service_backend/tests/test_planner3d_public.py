"""PLANNER-3D-PUBLIC-S1 red tests: the public planner API and the company registry.

UAC: documentation/plans/planner3d-public/s1-public-planner-acceptance-criteria.md
(AC-01 reach, AC-02 switch OFF, AC-03 throttle, AC-08 placeable + whitelist,
AC-18 503 with no connection, AC-19 sample only in development, AC-20 config).
"""
from __future__ import annotations

import json

import httpx
import pytest

from app.config import settings
from app.models.connection import Connection
from app.models.status import Status
from app.models.tenant import Tenant
from app.secrets import encrypt_secret
from app.seed import PLATFORM_TENANT_ID
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD, DEFAULT_TENANT_ID, PLATFORM_EMAIL, PLATFORM_PASSWORD
from tests.planner3d_helpers import TENANT_B, err_code, login, p3, worker_token  # noqa: F401

from modules.planner3d.models import P3Company, P3Settings
from modules.planner3d.services import catalogue_service

CODE = "Acme-Bath"
BASE = f"/public/planner3d/{CODE}"
PUBLIC_PRODUCT_KEYS = {
    "code", "name", "category_code", "category_name", "length_mm", "width_mm", "height_mm",
    "thumbnail_url", "model_url", "front_side", "mounting_height_mm", "facing_deg", "list_price", "currency",
}


# ── setup helpers ───────────────────────────────────────────────────────────

def _company(sf, tenant_id=DEFAULT_TENANT_ID, code=CODE, active=True, switch=True, name="Acme Bathrooms"):
    db = sf()
    try:
        db.add(P3Company(tenant_id=tenant_id, code=code, code_lookup=code.lower(), display_name=name, active=active))
        row = db.query(P3Settings).filter(P3Settings.tenant_id == tenant_id).first()
        if row is None:
            row = P3Settings(tenant_id=tenant_id)
            db.add(row)
        row.public_planner_enabled = switch
        db.commit()
    finally:
        db.close()


def _connection(sf, tenant_id=DEFAULT_TENANT_ID, base_url="https://crm.example.com", api_key="k-test"):
    db = sf()
    try:
        db.add(Connection(
            tenant_id=tenant_id, provider="planner_catalogue", type="catalogue", name="Catalogue",
            config_json={"baseUrl": base_url}, credentials_json=encrypt_secret({"apiKey": api_key}),
            is_active=True,
        ))
        db.commit()
    finally:
        db.close()


def _row(i, **over):
    row = {
        "code": f"P{i}", "name": f"Product {i}", "category_code": "basins", "category_name": "Basins",
        "length_mm": 600, "width_mm": 450, "height_mm": 850, "thumbnail_url": "https://cdn.example.com/t.png",
        "model_url": f"https://cdn.example.com/m{i}.glb", "front_side": "length", "mounting_height_mm": None,
        "facing_deg": 0, "list_price": "100.00", "currency": "MYR",
        # internal fields C1 might add: never public
        "cost_price": "55.00", "supplier_code": "SUP-1", "stock_qty": 9, "id": 1234,
    }
    row.update(over)
    return row


@pytest.fixture
def crm(monkeypatch):
    """A fake C1 behind the catalogue TRANSPORT seam; records every request."""
    state = {"calls": [], "pages": None, "status": 200, "categories": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["calls"].append(request)
        if state["status"] != 200:
            return httpx.Response(state["status"], json={"error": "x"})
        if request.url.path.endswith("/categories"):
            return httpx.Response(200, json={"data": state["categories"]})
        offset = int(request.url.params.get("offset", "0"))
        pages = state["pages"]
        page = pages(offset) if callable(pages) else []
        return httpx.Response(200, json={"data": page, "total": 10_000, "limit": 200, "offset": offset})

    monkeypatch.setattr(catalogue_service, "TRANSPORT", httpx.MockTransport(handler))
    monkeypatch.setattr(catalogue_service, "assert_deliverable", lambda url, subject="": None)
    return state


@pytest.fixture
def prod_env(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")


@pytest.fixture
def dev_env(monkeypatch):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "planner3d_sample_catalogue", True)


# ── AC-01 / AC-02 uniform 404 ───────────────────────────────────────────────

def test_ac02_switch_is_off_by_default_and_answers_404(client, p3):
    db = p3()
    try:
        db.add(P3Company(tenant_id=DEFAULT_TENANT_ID, code=CODE, code_lookup=CODE.lower(), active=True))
        db.commit()
    finally:
        db.close()
    res = client.get(f"{BASE}/config")
    assert res.status_code == 404
    assert err_code(res) == "not_found"


def test_ac01_switch_on_answers_config(client, p3):
    _company(p3)
    res = client.get(f"{BASE}/config")
    assert res.status_code == 200, res.text
    assert res.json()["displayName"] == "Acme Bathrooms"


def test_ac01_code_is_case_insensitive(client, p3):
    _company(p3)
    assert client.get("/public/planner3d/ACME-BATH/config").status_code == 200


@pytest.mark.parametrize("case", ["unknown", "inactive", "switch_off", "module_off", "suspended", "bad_code"])
def test_ac01_every_unavailable_case_is_the_same_404(client, p3, case):
    code = CODE
    if case == "inactive":
        _company(p3, active=False)
    elif case == "switch_off":
        _company(p3, switch=False)
    elif case == "module_off":
        db = p3()
        try:
            t = Tenant(id="tenant-p3-nomod", name="No Module", slug="no-module",
                       status_id=db.get(Tenant, DEFAULT_TENANT_ID).status_id)
            db.add(t)
            db.commit()
        finally:
            db.close()
        _company(p3, tenant_id="tenant-p3-nomod")
    elif case == "suspended":
        _company(p3, tenant_id=TENANT_B)
        db = p3()
        try:
            blocked = db.query(Status).filter(Status.blocks_access.is_(True)).first()
            assert blocked is not None
            db.get(Tenant, TENANT_B).status_id = blocked.id
            db.commit()
        finally:
            db.close()
    elif case == "bad_code":
        code = "not a code!"
    base = f"/public/planner3d/{code}"
    for path in ("/config", "/catalogue/products", "/catalogue/categories"):
        res = client.get(base + path)
        assert res.status_code == 404, (case, path, res.text)
        assert res.json() == {"error": {"code": "not_found", "message": "This page is not available."}}


# ── AC-20 config carries display data only ──────────────────────────────────

def test_ac20_config_returns_display_fields_only(client, p3):
    _company(p3)
    body = client.get(f"{BASE}/config").json()
    assert set(body) == {"displayName", "logoUrl", "primaryColor", "rendersEnabled", "consentText"}  # consentText: S3
    # PLANNER-3D-PUB-S5 (contract v1.2): the p3 fixture configures a worker, so Render shows;
    # with no worker and the test-tenant switch off it is false (test_planner3d_renders_s5).
    assert body["rendersEnabled"] is True
    text = json.dumps(body)
    assert DEFAULT_TENANT_ID not in text


def test_ac20_display_name_falls_back_to_tenant_name(client, p3):
    _company(p3, name=None)
    db = p3()
    try:
        tenant_name = db.get(Tenant, DEFAULT_TENANT_ID).name
    finally:
        db.close()
    assert client.get(f"{BASE}/config").json()["displayName"] == tenant_name


# ── AC-03 throttle ──────────────────────────────────────────────────────────

def test_ac03_public_calls_are_rate_limited_per_ip(client, p3, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_public_max_requests", 3)
    _company(p3)
    codes = [client.get(f"{BASE}/config").status_code for _ in range(4)]
    assert codes[:3] == [200, 200, 200]
    assert codes[3] == 429
    res = client.get("/public/planner3d/unknown-code/config")
    assert res.status_code == 429  # the bucket is per IP, not per company
    assert "Retry-After" in res.headers


# ── AC-08 placeable only + whitelist ────────────────────────────────────────

def test_ac08_only_placeable_products_with_whitelisted_fields(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["pages"] = lambda offset: [
        _row(1),
        _row(2, model_url=None),                      # no approved model
        _row(3, height_mm=None),                      # missing size
        _row(4, model_url="http://cdn.example.com/m.glb"),  # not https
        _row(5, model_url="/planner3d-samples/sample-toilet.glb"),  # relative only for samples
        _row(6, list_price="0.00"),                   # no public price
        _row(7, length_mm=0),
    ] if offset == 0 else []
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 200, res.text
    body = res.json()
    assert [p["code"] for p in body["data"]] == ["P1", "P6"]
    assert body["total"] == 2
    for p in body["data"]:
        assert set(p) == PUBLIC_PRODUCT_KEYS
    assert body["data"][1]["list_price"] is None and body["data"][1]["currency"] is None
    assert "cost_price" not in res.text and "SUP-1" not in res.text


def test_ac08_crm_is_called_with_key_and_company_and_walks_at_most_three_pages(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3, api_key="k-secret-1")
    crm["pages"] = lambda offset: [_row(offset + i, model_url=None) for i in range(200)]
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 200
    assert res.json()["data"] == []
    calls = [c for c in crm["calls"] if c.url.path.endswith("/products")]
    assert len(calls) == 3
    assert [c.url.params["offset"] for c in calls] == ["0", "200", "400"]
    assert all(c.headers["X-API-Key"] == "k-secret-1" for c in calls)
    assert all(c.url.params["company"] == CODE for c in calls)
    assert "k-secret-1" not in res.text


def test_ac08_short_page_stops_the_walk(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["pages"] = lambda offset: [_row(i) for i in range(5)] if offset == 0 else [_row(99)]
    assert len(client.get(f"{BASE}/catalogue/products").json()["data"]) == 5
    assert len([c for c in crm["calls"] if c.url.path.endswith("/products")]) == 1


def test_ac08_categories_whitelisted(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["categories"] = [
        {"code": "basins", "name": "Basins", "parent_code": None, "display_order": 1, "internal_note": "x"},
        {"code": "", "name": "Empty"},
    ]
    body = client.get(f"{BASE}/catalogue/categories").json()
    assert body == {"data": [{"code": "basins", "name": "Basins", "parent_code": None, "display_order": 1}]}


# ── AC-18 catalogue unavailable ─────────────────────────────────────────────

def test_ac18_no_connection_outside_development_is_503(client, p3, prod_env):
    _company(p3)
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 503
    assert err_code(res) == "catalogue_unavailable"


def test_ac18_platform_connection_is_never_a_fallback(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3, tenant_id=PLATFORM_TENANT_ID)
    crm["pages"] = lambda offset: [_row(1)]
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 503
    assert crm["calls"] == []


def test_ac18_other_tenants_connection_is_never_used(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3, tenant_id=TENANT_B)
    crm["pages"] = lambda offset: [_row(1)]
    assert client.get(f"{BASE}/catalogue/products").status_code == 503
    assert crm["calls"] == []


@pytest.mark.parametrize("status", [401, 403, 429, 500, 502])
def test_ac18_crm_failure_is_503(client, p3, crm, prod_env, status):
    _company(p3)
    _connection(p3)
    crm["status"] = status
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 503
    assert err_code(res) == "catalogue_unavailable"


def test_ac18_blocked_target_is_never_called(client, p3, monkeypatch, prod_env):
    calls = []
    monkeypatch.setattr(catalogue_service, "TRANSPORT", httpx.MockTransport(lambda r: calls.append(r) or httpx.Response(200, json={"data": []})))
    _company(p3)
    _connection(p3, base_url="https://10.0.0.5")
    assert client.get(f"{BASE}/catalogue/products").status_code == 503
    assert calls == []


def test_ac18_plain_http_target_outside_development_is_503(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3, base_url="http://crm.example.com")
    crm["pages"] = lambda offset: [_row(1)]
    assert client.get(f"{BASE}/catalogue/products").status_code == 503
    assert crm["calls"] == []


# ── AC-19 sample catalogue in development only ──────────────────────────────

def test_ac19_development_without_connection_serves_placeable_samples(client, p3, dev_env):
    _company(p3)
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 200, res.text
    codes = [p["code"] for p in res.json()["data"]]
    assert "SMP-WC-01" in codes
    assert "SMP-TAP-01" not in codes and "SMP-RAIL-01" not in codes
    assert all(p["model_url"].startswith("/planner3d-samples/") for p in res.json()["data"])
    cats = client.get(f"{BASE}/catalogue/categories").json()["data"]
    assert any(c["code"] == "toilets" for c in cats)


# ── operator registry ───────────────────────────────────────────────────────

def _platform(client):
    return login(client, PLATFORM_EMAIL, PLATFORM_PASSWORD, slug="platform")


def test_operator_registers_lists_and_deactivates_a_code(client, p3):
    h = _platform(client)
    res = client.post(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies",
                      json={"code": "Shop-1", "displayName": "Shop One"}, headers=h)
    assert res.status_code == 201, res.text
    cid = res.json()["id"]
    listed = client.get(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies", headers=h).json()
    assert [c["code"] for c in listed] == ["Shop-1"]
    dup = client.post(f"/planner3d/platform/tenants/{TENANT_B}/companies", json={"code": "shop-1"}, headers=h)
    assert dup.status_code == 409
    off = client.patch(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies/{cid}",
                       json={"active": False}, headers=h)
    assert off.status_code == 200 and off.json()["active"] is False
    other = client.patch(f"/planner3d/platform/tenants/{TENANT_B}/companies/{cid}", json={"active": True}, headers=h)
    assert other.status_code == 404


def test_operator_rejects_a_bad_code_and_unknown_tenant(client, p3):
    h = _platform(client)
    assert client.post(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies",
                       json={"code": "has space"}, headers=h).status_code == 422
    assert client.post("/planner3d/platform/tenants/nope/companies",
                       json={"code": "ok-code"}, headers=h).status_code == 404


def test_operator_api_is_closed_to_tenant_admins(client, p3):
    h = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.post(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies", json={"code": "x1"}, headers=h)
    assert res.status_code == 403
    assert client.get(f"/planner3d/platform/tenants/{DEFAULT_TENANT_ID}/companies", headers=h).status_code == 403


# ── AC-02 the switch on the Settings form ───────────────────────────────────

def test_ac02_settings_switch_round_trip(client, p3):
    h = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    current = client.get("/planner3d/settings", headers=h).json()
    assert current["publicPlannerEnabled"] is False
    body = {
        "modelEngine": current["modelEngine"], "anthropicConnectionId": current["anthropicConnectionId"],
        "jobCapUsd": current["jobCapUsd"], "monthlyCapUsd": current["monthlyCapUsd"], "publicPlannerEnabled": True,
    }
    res = client.put("/planner3d/settings", json=body, headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["publicPlannerEnabled"] is True
    body.pop("publicPlannerEnabled")
    assert client.put("/planner3d/settings", json=body, headers=h).json()["publicPlannerEnabled"] is True


# ── catalogue connection Test reports the approved-model count ──────────────

def test_provider_test_counts_products_with_an_approved_model(crm):
    from modules.planner3d.catalogue_provider import PlannerCatalogueProvider

    crm["pages"] = lambda offset: [_row(1), _row(2), _row(3, model_url=None)] if offset == 0 else []
    result = PlannerCatalogueProvider().test(
        {"baseUrl": "https://crm.example.com", "companyCode": CODE}, {"apiKey": "k"})
    assert result.ok is True
    assert result.message == "Connected. 2 products have an approved 3D model."


def test_provider_test_names_the_failure(crm):
    from modules.planner3d.catalogue_provider import PlannerCatalogueProvider

    crm["status"] = 401
    result = PlannerCatalogueProvider().test(
        {"baseUrl": "https://crm.example.com", "companyCode": CODE}, {"apiKey": "k"})
    assert result.ok is False
    assert PlannerCatalogueProvider().test({"baseUrl": "http://crm.example.com", "companyCode": CODE}, {"apiKey": "k"}).ok is False


# ── security review follow-ups ──────────────────────────────────────────────

def test_ac19_development_without_the_opt_in_is_503(client, p3, monkeypatch):
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "planner3d_sample_catalogue", False)
    _company(p3)
    assert client.get(f"{BASE}/catalogue/products").status_code == 503


def test_ac19_opt_in_outside_development_is_503(client, p3, monkeypatch, prod_env):
    monkeypatch.setattr(settings, "planner3d_sample_catalogue", True)
    _company(p3)
    assert client.get(f"{BASE}/catalogue/products").status_code == 503


def test_ac08_non_finite_numbers_drop_the_row_not_the_list(client, p3, monkeypatch, prod_env):
    body = (
        '{"data": [' + json.dumps(_row(1)) + ', '
        + json.dumps(_row(2)).replace('"length_mm": 600', '"length_mm": Infinity') + ', '
        + json.dumps(_row(3)).replace('"width_mm": 450', '"width_mm": NaN') + ', '
        + json.dumps(_row(4)).replace('"height_mm": 850', '"height_mm": 1e999')
        + '], "total": 4}'
    )
    monkeypatch.setattr(catalogue_service, "TRANSPORT", httpx.MockTransport(
        lambda r: httpx.Response(200, content=body.encode(), headers={"content-type": "application/json"})))
    monkeypatch.setattr(catalogue_service, "assert_deliverable", lambda url, subject="": None)
    _company(p3)
    _connection(p3)
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 200, res.text
    assert [p["code"] for p in res.json()["data"]] == ["P1"]


def test_ac18_a_trickling_crm_is_cut_at_the_total_budget(client, p3, monkeypatch, prod_env):
    import time as _time

    monkeypatch.setattr(catalogue_service, "TIMEOUT_SECONDS", 0.5)

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):
            yield b'{"data": ['
            for _ in range(50):
                _time.sleep(0.05)
                yield b" "
            yield b"]}"

    monkeypatch.setattr(catalogue_service, "TRANSPORT", httpx.MockTransport(lambda r: httpx.Response(200, stream=Trickle())))
    monkeypatch.setattr(catalogue_service, "assert_deliverable", lambda url, subject="": None)
    _company(p3)
    _connection(p3)
    started = _time.monotonic()
    res = client.get(f"{BASE}/catalogue/products")
    assert res.status_code == 503
    assert _time.monotonic() - started < 2.0


def test_ac18_busy_tenant_answers_503_at_once(client, p3, crm, prod_env, monkeypatch):
    monkeypatch.setattr(catalogue_service, "MAX_CONCURRENT_PER_TENANT", 0)
    monkeypatch.setattr(catalogue_service, "_slots", {})
    _company(p3)
    _connection(p3)
    crm["pages"] = lambda offset: [_row(1)]
    assert client.get(f"{BASE}/catalogue/products").status_code == 503
    assert crm["calls"] == []


def test_ac08_enum_and_range_fields_are_checked(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["pages"] = lambda offset: [
        _row(1, front_side="diagonal", facing_deg=45, mounting_height_mm=99999, currency="MYR", list_price="abc"),
        _row(2, front_side="width", facing_deg=270, mounting_height_mm=1150),
    ] if offset == 0 else []
    rows = client.get(f"{BASE}/catalogue/products").json()["data"]
    assert (rows[0]["front_side"], rows[0]["facing_deg"], rows[0]["mounting_height_mm"]) == (None, None, None)
    assert rows[0]["list_price"] is None and rows[0]["currency"] is None
    assert (rows[1]["front_side"], rows[1]["facing_deg"], rows[1]["mounting_height_mm"]) == ("width", 270, 1150)
