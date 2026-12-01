"""Hub connector: incremental CRM pull, configurable interval, Sync-now dedupe,
and the nested GET /products v1 row (lane HUB-SYNC-INCREMENTAL, PR #369).

Owner rulings 30 Nov: "i think 10 minutes is fine now" / "just make it
configurable"; reshape /products v1 to nested blocks before EcoHub builds,
extra fields additive and off by default, breaking changes go to /v2.

Reuses the fake CRM + stub hub from ``test_hub_connector`` (same contract).
"""
from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.hub_connector import crm_feed
from modules.hub_connector.models import HcItem, HcSyncState
from modules.hub_connector.services import availability, sync_service
from tests.test_hub_connector import (  # noqa: F401 - fixtures
    FakeCrm,
    _add_customer,
    _connect_feed,
    _facts,
    _hub,
    _login,
    _policy,
    _product,
    hc,
    stub_hub,
)

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "service_backend/modules/hub_connector/alembic/versions"


class IncrementalCrm(FakeCrm):
    """The CRM feed honouring ``updated_since`` (rows with updated_at >= it)."""

    def __init__(self):
        super().__init__()
        self.honour_since = True
        self.products[0]["updated_at"] = "2026-11-26T19:10:00+08:00"
        self.products[1]["updated_at"] = "2026-11-26T18:00:00+08:00"

    def product_calls(self):
        return [c for c in self.calls if c.url.path.endswith("/products")]

    def availability_codes(self):
        out = []
        for c in self.calls:
            if c.url.path.endswith("/availability"):
                out.extend(c.url.params["codes"].split(","))
        return out

    def handler(self, request: httpx.Request) -> httpx.Response:
        since = request.url.params.get("updated_since")
        if since and self.honour_since and request.url.path.endswith("/products"):
            self.calls.append(request)
            cut = datetime.fromisoformat(since.replace("Z", "+00:00"))
            rows = [p for p in self.products if datetime.fromisoformat(p["updated_at"]) >= cut]
            return httpx.Response(200, json={"data": rows, "total": len(rows)})
        return super().handler(request)


@pytest.fixture
def crm(monkeypatch):
    fake = IncrementalCrm()
    monkeypatch.setattr(crm_feed, "_http", lambda: httpx.Client(transport=httpx.MockTransport(fake.handler)))
    return fake


def _state(db) -> HcSyncState:
    db.expire_all()
    return db.get(HcSyncState, DEFAULT_TENANT_ID)


def _make_due(db):
    st = _state(db)
    st.last_run_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()


def _beat(db) -> int:
    _make_due(db)
    return sync_service.run_due(db)


def _ready(client):
    headers = _login(client)
    _connect_feed(client, headers)
    res = client.post("/hub-connector/sync", headers=headers)
    assert res.status_code == 200, res.text
    return headers


# ── /products v1 nested row (the one shared view) ───────────────────────────

def test_view_is_nested_blocks_and_price_only_behind_the_switch():
    assert availability.view_for(_facts(), _policy()) == {
        "code": "SR-1",
        "name": "Item one",
        "brand": "Brand A",
        "stock": {"in_stock": False},
        "incoming": {"has_incoming": False},
    }
    shown = availability.view_for(_facts(), _policy(price=True))
    assert shown["price"] == {"list_price": "12.50", "currency": "MYR"}
    assert "price" not in availability.view_for(_facts(price=None), _policy(price=True))
    # Reserved v1 fields stay absent until a toggle exists (default off).
    flat = json.dumps(shown)
    for absent in ("qty", "next_eta", "brand_name", "in_stock\": false, \"incoming"):
        assert absent not in flat
    assert set(shown) == {"code", "name", "brand", "stock", "incoming", "price"}
    assert "qty" not in shown["stock"] and set(shown["incoming"]) == {"has_incoming"}


def test_brand_falls_back_to_code_when_the_crm_has_no_name():
    assert availability.view_for(_facts(brand_name=None), _policy())["brand"] == "BR-A"


def test_api_products_and_webhook_items_share_the_nested_row(client, hc, crm, stub_hub):
    headers = _ready(client)
    hub = _hub(client, headers)["hub"]
    _add_customer(client, headers, hub["id"], "C-1", "Customer one", ["WH-S"], ["BR-A", "BR-B"])
    res = client.post(f"/hub-connector/hubs/{hub['id']}/keys", json={"name": "k"}, headers=headers)
    key = res.json()["key"]
    page = client.get(
        "/api/v1/hub-connector/products", params={"customer": "C-1"}, headers={"Authorization": f"Bearer {key}"}
    ).json()
    row = next(r for r in page["data"] if r["code"] == "SR-1001")
    assert row == {
        "code": "SR-1001",
        "name": "Basin mixer",
        "brand": "Brand A",
        "stock": {"in_stock": True},
        "incoming": {"has_incoming": True},
    }
    from tests.test_hub_connector import _force_due  # noqa: F401
    from modules.hub_connector.services import delivery_service

    db = hc()
    try:
        delivery_service.run_due(db)
    finally:
        db.close()
    items = [i for d in stub_hub.by_customer("C-1") for i in d["items"]]
    assert items and all(set(i) == {"code", "name", "brand", "stock", "incoming"} for i in items)
    sent = next(i for i in items if i["code"] == "SR-1001")
    assert sent == row


# ── incremental pull ────────────────────────────────────────────────────────

def test_first_run_is_full_and_stores_the_crm_watermark(client, hc, crm):
    _ready(client)
    assert all("updated_since" not in c.url.params for c in crm.product_calls())
    db = hc()
    try:
        st = _state(db)
        # max CRM updated_at (19:10+08 = 11:10Z) minus the 5 minute overlap
        assert st.watermark == datetime(2026, 11, 26, 11, 5, tzinfo=timezone.utc)
        assert st.last_full_at is not None
    finally:
        db.close()


def test_beat_run_sends_updated_since_and_upserts_only_changed(client, hc, crm):
    _ready(client)
    crm.calls.clear()
    crm.products[0]["name"] = "Basin mixer v2"
    crm.products[0]["updated_at"] = "2026-11-27T09:00:00+08:00"
    crm.products = [crm.products[0]]  # SR-1002 no longer listed: incremental must NOT remove it
    db = hc()
    try:
        assert _beat(db) == 1
        calls = crm.product_calls()
        assert len(calls) == 1 and calls[0].url.params["updated_since"] == "2026-11-26T11:05:00Z"
        names = {r.code: r.name for r in db.query(HcItem).filter(HcItem.tenant_id == DEFAULT_TENANT_ID)}
        assert names == {"SR-1001": "Basin mixer v2", "SR-1002": "Shower set"}
        # Stock moves without a product edit: availability covers every known code.
        assert sorted(crm.availability_codes()) == ["SR-1001", "SR-1002"]
        st = _state(db)
        assert st.watermark == datetime(2026, 11, 27, 0, 55, tzinfo=timezone.utc)
        assert st.products == 2 and st.last_error is None
    finally:
        db.close()


def test_incremental_with_no_changes_keeps_the_watermark(client, hc, crm):
    _ready(client)
    db = hc()
    try:
        before = _state(db).watermark
        crm.calls.clear()
        _beat(db)
        assert crm.product_calls()[0].url.params["updated_since"] == "2026-11-26T11:05:00Z"
        assert _state(db).watermark == before
    finally:
        db.close()


def test_old_crm_ignoring_updated_since_is_still_correct(client, hc, crm):
    _ready(client)
    crm.honour_since = False  # answers with every product, paged
    db = hc()
    try:
        _beat(db)
        assert {r.code for r in db.query(HcItem).filter(HcItem.tenant_id == DEFAULT_TENANT_ID)} == {"SR-1001", "SR-1002"}
        assert _state(db).last_error is None
    finally:
        db.close()


def test_manual_sync_now_is_a_full_pull_and_removes_unlisted(client, hc, crm):
    headers = _ready(client)
    crm.calls.clear()
    crm.products = [crm.products[0]]
    res = client.post("/hub-connector/sync", headers=headers)
    assert res.status_code == 200, res.text
    assert all("updated_since" not in c.url.params for c in crm.product_calls())
    db = hc()
    try:
        assert {r.code for r in db.query(HcItem).filter(HcItem.tenant_id == DEFAULT_TENANT_ID)} == {"SR-1001"}
    finally:
        db.close()


def test_scheduled_task_run_now_is_a_full_pull(client, hc, crm):
    headers = _ready(client)
    crm.calls.clear()
    res = client.post("/hub-connector/scheduled-tasks/crm-sync/run", headers=headers)
    assert res.status_code == 200, res.text
    assert all("updated_since" not in c.url.params for c in crm.product_calls())


def test_daily_safety_net_full_pull(client, hc, crm):
    _ready(client)
    db = hc()
    try:
        st = _state(db)
        st.last_full_at = datetime.now(timezone.utc) - timedelta(hours=25)
        db.commit()
        crm.calls.clear()
        crm.products = [crm.products[0]]
        _beat(db)
        assert all("updated_since" not in c.url.params for c in crm.product_calls())
        assert {r.code for r in db.query(HcItem).filter(HcItem.tenant_id == DEFAULT_TENANT_ID)} == {"SR-1001"}
    finally:
        db.close()


def test_feed_connection_change_forces_a_full_pull(client, hc, crm):
    headers = _ready(client)
    conns = client.get("/integrations/connections", headers=headers).json()
    conn = next(c for c in (conns.get("data") or conns.get("items") or []) if c["provider"] == crm_feed.PROVIDER_KEY)
    res = client.patch(
        f"/integrations/connections/{conn['id']}", json={"credentials": {"apiKey": "crm-connector-key-123"}}, headers=headers
    )
    assert res.status_code == 200, res.text
    # Same key re-entered = same fingerprint, still incremental.
    db = hc()
    try:
        crm.calls.clear()
        _beat(db)
        assert "updated_since" in crm.product_calls()[0].url.params
        st = _state(db)
        st.feed_fingerprint = "something-else"
        db.commit()
        crm.calls.clear()
        _beat(db)
        assert all("updated_since" not in c.url.params for c in crm.product_calls())
    finally:
        db.close()


def test_failed_run_keeps_the_watermark_and_releases_the_claim(client, hc, crm):
    _ready(client)
    db = hc()
    try:
        before = _state(db).watermark
        crm.status = 503
        _beat(db)
        st = _state(db)
        assert st.watermark == before and st.running_since is None and st.last_error
    finally:
        db.close()


def test_the_api_key_is_never_in_the_sync_state_or_error(client, hc, crm):
    headers = _ready(client)
    crm.status = 401
    out = client.post("/hub-connector/sync", headers=headers).json()
    assert "crm-connector-key-123" not in json.dumps(out)


# ── interval (DB, default 10 min, 1..1440) ──────────────────────────────────

def test_interval_defaults_to_10_and_is_saved_and_validated(client, hc, crm):
    headers = _ready(client)
    assert client.get("/hub-connector/sync", headers=headers).json()["intervalMinutes"] == 10
    res = client.put("/hub-connector/sync/settings", json={"intervalMinutes": 30}, headers=headers)
    assert res.status_code == 200 and res.json()["intervalMinutes"] == 30
    assert client.get("/hub-connector/sync", headers=headers).json()["intervalMinutes"] == 30
    for bad in (0, 1441, -5):
        res = client.put("/hub-connector/sync/settings", json={"intervalMinutes": bad}, headers=headers)
        assert res.status_code == 422, (bad, res.text)
    assert client.get("/hub-connector/sync", headers=headers).json()["intervalMinutes"] == 30
    tasks = client.get("/hub-connector/scheduled-tasks", headers=headers).json()["data"]
    assert next(t for t in tasks if t["key"] == "crm-sync")["schedule"] == "Every 30 minutes"


def test_interval_needs_manage(client, hc, crm):
    from tests.meetings_helpers import make_admin_user  # noqa: F401

    headers = _ready(client)
    res = client.put("/hub-connector/sync/settings", json={"intervalMinutes": 5}, headers={})
    assert res.status_code in (401, 403)
    assert client.get("/hub-connector/sync", headers=headers).json()["intervalMinutes"] == 10


def test_beat_honours_the_per_tenant_interval(client, hc, crm):
    headers = _ready(client)
    client.put("/hub-connector/sync/settings", json={"intervalMinutes": 60}, headers=headers)
    db = hc()
    try:
        st = _state(db)
        st.last_run_at = datetime.now(timezone.utc) - timedelta(minutes=30)
        db.commit()
        assert sync_service.run_due(db) == 0
        st = _state(db)
        st.last_run_at = datetime.now(timezone.utc) - timedelta(minutes=61)
        db.commit()
        assert sync_service.run_due(db) == 1
    finally:
        db.close()


def test_beat_ticks_every_minute():
    text = (ROOT / "service_backend/app/workflow_engine/worker.py").read_text()
    line = next(ln for ln in text.splitlines() if "hub-connector-sync-due" in ln)
    assert '"schedule": 60.0' in line


# ── Sync now dedupe ─────────────────────────────────────────────────────────

def test_second_sync_while_one_runs_is_refused(client, hc, crm):
    headers = _ready(client)
    db = hc()
    try:
        st = _state(db)
        st.running_since = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
        crm.calls.clear()
        res = client.post("/hub-connector/sync", headers=headers)
        assert res.status_code == 409 and res.json()["detail"]["code"] == "sync_running"
        assert res.json()["detail"]["message"] == "A sync is already running."
        assert crm.calls == []  # refused before any CRM call
        _make_due(db)
        st = _state(db)
        st.running_since = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
        assert sync_service.run_due(db) == 0  # the beat skips a running tenant
        res = client.post("/hub-connector/scheduled-tasks/crm-sync/run", headers=headers)
        assert res.status_code == 409
    finally:
        db.close()


def test_a_stale_claim_is_taken_over(client, hc, crm):
    headers = _ready(client)
    db = hc()
    try:
        st = _state(db)
        st.running_since = datetime.now(timezone.utc) - timedelta(minutes=20)
        db.commit()
        res = client.post("/hub-connector/sync", headers=headers)
        assert res.status_code == 200, res.text
        assert _state(db).running_since is None
    finally:
        db.close()


def test_sync_state_says_running(client, hc, crm):
    headers = _ready(client)
    assert client.get("/hub-connector/sync", headers=headers).json()["running"] is False


# ── migration ───────────────────────────────────────────────────────────────

def test_migration_0002_is_additive_idempotent_and_single_head():
    revs, downs = {}, []
    for path in VERSIONS.glob("*.py"):
        tree = ast.parse(path.read_text())
        vals = {}
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if isinstance(target, ast.Name) and target.id in ("revision", "down_revision"):
                    vals[target.id] = ast.literal_eval(node.value)
        revs[vals["revision"]] = path
        downs.append(vals["down_revision"])
    heads = set(revs) - set(downs)
    assert len(heads) == 1, heads
    head = revs[heads.pop()]
    assert head.name.startswith("0002")
    assert all(len(r) <= 32 for r in revs)
    body = head.read_text()
    assert "ADD COLUMN IF NOT EXISTS" in body and "DROP TABLE" not in body
    for col in ("watermark", "last_full_at", "feed_fingerprint", "running_since", "interval_minutes"):
        assert col in body



# ── public base (crew s4: option (a), no proxy change) ──────────────────────

def test_guide_documents_the_be_base_and_the_nested_row():
    guide = (ROOT / "documentation/hub-connector/integration-guide.md").read_text()
    assert "https://chat.foundryx.my/be/api/v1/hub-connector" in guide
    assert "/be/api/v2" in guide
    for key in ('"stock"', '"has_incoming"', '"brand"', "next_eta"):
        assert key in guide
    assert '"brand_name"' not in guide


def test_watermark_never_moves_back_when_the_crm_ignores_updated_since(client, hc, crm):
    _ready(client)
    crm.honour_since = False  # answers with every (older) product
    db = hc()
    try:
        ahead = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
        st = _state(db)
        st.watermark = ahead
        db.commit()
        _beat(db)
        assert _state(db).watermark == ahead
    finally:
        db.close()


# ── review round 1 ──────────────────────────────────────────────────────────

def test_interval_refuses_coercible_values(client, hc, crm):
    headers = _ready(client)
    for bad in (True, "5", 5.0, None):
        res = client.put("/hub-connector/sync/settings", json={"intervalMinutes": bad}, headers=headers)
        assert res.status_code == 422, (bad, res.text)
    assert client.get("/hub-connector/sync", headers=headers).json()["intervalMinutes"] == 10


def test_a_run_never_clears_a_claim_it_does_not_own(client, hc, crm):
    _ready(client)
    db = hc()
    try:
        old = sync_service._claim(db, DEFAULT_TENANT_ID)
        assert old is not None
        st = _state(db)
        st.running_since = datetime.now(timezone.utc) - timedelta(minutes=20)  # A stalls past stale
        db.commit()
        newer = sync_service._claim(db, DEFAULT_TENANT_ID)  # B takes over
        assert newer is not None
        sync_service._release(db, DEFAULT_TENANT_ID, old)  # A finally gives up
        assert _state(db).running_since == newer
        sync_service._release(db, DEFAULT_TENANT_ID, newer)
        assert _state(db).running_since is None
    finally:
        db.close()


def test_a_bad_feed_config_does_not_clear_a_running_claim(client, hc, crm, monkeypatch):
    _ready(client)
    db = hc()
    try:
        claim = sync_service._claim(db, DEFAULT_TENANT_ID)

        def broken(_db, _tenant):
            raise crm_feed.FeedError("The stored CRM key can no longer be read. Enter it again.")

        monkeypatch.setattr(sync_service, "feed_config", broken)
        sync_service.sync_tenant(db, DEFAULT_TENANT_ID)
        assert _state(db).running_since == claim
    finally:
        db.close()


def test_a_future_crm_time_never_becomes_the_watermark(client, hc, crm):
    _ready(client)
    crm.products[0]["updated_at"] = "2099-01-01T00:00:00+00:00"
    db = hc()
    try:
        _beat(db)
        st = _state(db)
        assert st.watermark is not None and st.watermark < datetime.now(timezone.utc)
    finally:
        db.close()


def test_fingerprint_is_keyed_not_a_plain_hash_of_the_key(client, hc, crm):
    import hashlib

    _ready(client)
    db = hc()
    try:
        fp = _state(db).feed_fingerprint
        assert fp and len(fp) == 64
        plain = hashlib.sha256("\n".join(("https://crm.example", "CO-1", "crm-connector-key-123")).encode()).hexdigest()
        assert fp != plain
    finally:
        db.close()
