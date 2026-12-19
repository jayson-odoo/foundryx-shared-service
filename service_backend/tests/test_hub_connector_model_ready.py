"""SS-HUB-MODEL-READY-SIGNAL - ``POST /crm/v1/signals`` accepts ``model.ready``.

The CRM sends ``model.ready`` (data: company, codes) once a product's 3D model
is done. SS checks the same signature + dedupe as ``event.changed``, re-reads
``/products?codes=`` for exactly those codes, updates the stored items and
queues the changed hub views on the existing delivery ledger.

Every outbound call hits a FAKE (CRM via ``crm_feed._http``, hub via
``delivery_service._post``). All codes, names and prices are invented.
"""
from __future__ import annotations

import json
import time
from decimal import Decimal
from typing import List

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.hub_connector import crm_feed, schemas
from modules.hub_connector.models import HcBrand, HcDelivery, HcEventSignal, HcItem, HcLocation
from modules.hub_connector.services import delivery_service
from tests.test_hub_connector_events import (  # noqa: F401 - fixtures
    COMPANY,
    CRM_KEY,
    CRM_SECRET,
    _hub,
    hc,
    hub_rx,
    staff,
)

SIGNAL_ID = "evt_" + "c" * 32
FEED = "/api/v1/external/connector/v1"


class FakeProducts:
    """``GET /products?codes=`` only; records every request."""

    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.status = 200
        self.rows = {
            "SR-1": {"code": "SR-1", "name": "Basin mixer v2", "brand_code": "BR-A", "brand_name": "Brand A",
                     "list_price": "130.00", "currency": "MYR",
                     "model": {"available": True, "formats": ["glb"]}},
            "SR-2": {"code": "SR-2", "name": "Shower set", "brand_code": "BR-A", "brand_name": "Brand A",
                     "list_price": "300.00", "currency": "MYR",
                     "model": {"available": True, "formats": ["glb"]}},
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["X-API-Key"] == CRM_KEY
        if self.status != 200:
            return httpx.Response(self.status, json={"code": "boom"})
        assert request.url.path == FEED + "/products"
        codes = request.url.params["codes"].split(",")
        return httpx.Response(200, json={"data": [self.rows[c] for c in codes if c in self.rows]})


@pytest.fixture
def crm(monkeypatch):
    fake = FakeProducts()
    monkeypatch.setattr(crm_feed, "_http", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


def _seed_items(hc, *codes):
    db = hc()
    try:
        if db.query(HcLocation).count() == 0:
            db.add(HcLocation(tenant_id=DEFAULT_TENANT_ID, code="WH-1", name="Warehouse one"))
            db.add(HcBrand(tenant_id=DEFAULT_TENANT_ID, code="BR-A", name="Brand A"))
        for code in codes:
            db.add(HcItem(tenant_id=DEFAULT_TENANT_ID, code=code, name="Old name", brand_code="BR-A",
                          brand_name="Brand A", price=Decimal("120.00"), currency="MYR",
                          locations_json=[{"code": "WH-1", "available": 3}], incoming_json=[]))
        db.commit()
    finally:
        db.close()


def _customer(client, staff, hub):
    res = client.post(f"/hub-connector/hubs/{hub['id']}/customers", headers=staff, json={
        "customerCode": "C-1", "customerName": "Customer one", "locationCodes": ["WH-1"], "brandCodes": ["BR-A"]})
    assert res.status_code == 201, res.text


def _raw(codes, *, signal_id=SIGNAL_ID, company=COMPANY, **override) -> bytes:
    body = {"v": 1, "id": signal_id, "type": "model.ready", "created_at": "2026-12-13T10:00:00+08:00",
            "data": {"company": company, "codes": codes}}
    body.update(override)
    return json.dumps(body).encode()


def _signal(client, raw, *, secret=CRM_SECRET):
    return client.post("/crm/v1/signals", content=raw, headers={
        "Content-Type": "application/json",
        "X-Connector-Signature": delivery_service.sign(secret, str(int(time.time())), raw)})


def _items(hc):
    db = hc()
    try:
        return {i.code: (i.name, i.price) for i in db.query(HcItem).filter(HcItem.tenant_id == DEFAULT_TENANT_ID)}
    finally:
        db.close()


# ── AC-MR-01 / 02 / 03 ───────────────────────────────────────────────────────
def test_model_ready_is_accepted_and_re_reads_exactly_those_codes(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1", "SR-2", "SR-3")
    res = _signal(client, _raw(["SR-1", "SR-2"]))
    assert res.status_code == 200, res.text
    assert res.json()["updated"] == 2 and res.json()["duplicate"] is False
    assert len(crm.requests) == 1
    assert crm.requests[0].url.params["codes"] == "SR-1,SR-2"
    items = _items(hc)
    assert items["SR-1"] == ("Basin mixer v2", Decimal("130.0000"))
    assert items["SR-2"][0] == "Shower set"
    assert items["SR-3"] == ("Old name", Decimal("120.0000"))  # not asked for, untouched


def test_model_ready_queues_the_changed_hub_view(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    hub = _hub(client, staff, hub_rx)
    _customer(client, staff, hub)
    before = len(hub_rx.received)
    res = _signal(client, _raw(["SR-1"]))
    assert res.status_code == 200 and res.json()["queued"] == 1
    sent = hub_rx.received[before:]
    assert len(sent) == 1
    assert [i["name"] for i in sent[0]["body"]["data"]["items"]] == ["Basin mixer v2"]


def test_model_ready_with_nothing_changed_queues_nothing(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    hub = _hub(client, staff, hub_rx)
    _customer(client, staff, hub)
    assert _signal(client, _raw(["SR-1"])).json()["queued"] == 1
    again = _signal(client, _raw(["SR-1"], signal_id="evt_" + "d" * 32))
    assert again.status_code == 200 and again.json()["queued"] == 0


# ── AC-MR-07: only items SS already holds ────────────────────────────────────
def test_model_ready_never_creates_or_removes_items(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-9")  # the CRM no longer lists SR-9
    res = _signal(client, _raw(["SR-1", "SR-9"]))  # SR-1 unknown to SS: no stock read yet
    assert res.status_code == 200 and res.json()["updated"] == 0
    assert set(_items(hc)) == {"SR-9"}


# ── AC-MR-04: dedupe ─────────────────────────────────────────────────────────
def test_model_ready_is_deduped_on_its_id(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    assert _signal(client, _raw(["SR-1"])).status_code == 200
    again = _signal(client, _raw(["SR-1"]))
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert len(crm.requests) == 1


def test_model_ready_read_failure_is_503_and_can_be_retried(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    crm.status = 500
    res = _signal(client, _raw(["SR-1"]))
    assert res.status_code == 503 and res.json()["code"] == "products_read_failed"
    db = hc()
    assert db.query(HcEventSignal).count() == 0  # not recorded: the same id may come again
    db.close()
    crm.status = 200
    assert _signal(client, _raw(["SR-1"])).json()["updated"] == 1


# ── AC-MR-05: signature + body ───────────────────────────────────────────────
def test_model_ready_bad_signature_is_401_and_reads_nothing(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    assert _signal(client, _raw(["SR-1"]), secret="wrong").status_code == 401
    assert _signal(client, _raw(["SR-1"], company="OTHER")).status_code == 401
    assert crm.requests == [] and _items(hc)["SR-1"][0] == "Old name"


@pytest.mark.parametrize("codes", [[], ["x" * 65], [""], ["SR-%d" % n for n in range(schemas.MODEL_READY_MAX_CODES + 1)]])
def test_model_ready_bad_codes_is_422(client, staff, crm, codes):
    res = _signal(client, _raw(codes))
    assert res.status_code == 422
    assert crm.requests == []


def test_unknown_signal_type_is_still_422(client, staff, crm):
    assert _signal(client, _raw(["SR-1"], type="model.deleted")).status_code == 422


def test_model_ready_never_touches_the_event_ledger(client, staff, crm, hub_rx, hc):
    _seed_items(hc, "SR-1")
    hub = _hub(client, staff, hub_rx, sendEvents=True)
    _customer(client, staff, hub)
    _signal(client, _raw(["SR-1"]))
    db = hc()
    try:
        assert db.query(HcDelivery).filter(HcDelivery.event == "event.changed").count() == 0
    finally:
        db.close()


# ── crew (a): carry model_url to the hub item view ──────────────────────────
MODEL_URL = "https://cdn.example.test/models/sr-1.glb"


def _facts(**kw):
    from modules.hub_connector.services import availability

    base = dict(code="SR-1", name="Item one", brand_code="BR-A", brand_name="Brand A", price=None,
                currency=None, locations=[{"code": "WH-1", "available": 1}], incoming=[])
    base.update(kw)
    return availability.ItemFacts(**base)


def test_view_carries_model_only_when_set():
    from modules.hub_connector.services import availability

    policy = availability.make_policy(["WH-1"], ["BR-A"], False)
    plain = availability.view_for(_facts(), policy)
    assert "model" not in plain
    # an item with no model keeps its exact old view (no mass re-send on deploy)
    assert availability.view_hash(plain) == availability.view_hash(
        {"code": "SR-1", "name": "Item one", "brand": "Brand A", "stock": {"in_stock": True},
         "incoming": {"has_incoming": False}})
    assert availability.view_for(_facts(model_url=MODEL_URL), policy)["model"] == {"url": MODEL_URL}


@pytest.mark.parametrize("value,stored", [
    (MODEL_URL, MODEL_URL),
    ("  " + MODEL_URL + "  ", MODEL_URL),
    ("http://cdn.example.test/m.glb", None),
    ("javascript:alert(1)", None),
    ("/relative/m.glb", None),
    ("", None),
    (None, None),
    (123, None),
    ("https://" + "a" * 2100, None),
])
def test_product_mapping_keeps_https_model_url_only(value, stored):
    from modules.hub_connector.services.sync_service import apply_product

    row = HcItem(tenant_id=DEFAULT_TENANT_ID, code="SR-1", name="x")
    apply_product(row, {"code": "SR-1", "name": "Item one", "model_url": value})
    assert row.model_url == stored


def test_model_ready_stores_model_url_and_sends_it_to_the_hub(client, staff, crm, hub_rx, hc):
    crm.rows["SR-1"]["model_url"] = MODEL_URL
    crm.rows["SR-1"]["name"] = "Old name"  # only the model changed
    crm.rows["SR-1"]["list_price"] = "120.00"
    _seed_items(hc, "SR-1")
    hub = _hub(client, staff, hub_rx)
    _customer(client, staff, hub)
    before = len(hub_rx.received)
    res = _signal(client, _raw(["SR-1"]))
    assert res.status_code == 200 and res.json()["queued"] == 1
    db = hc()
    try:
        assert db.query(HcItem).filter(HcItem.code == "SR-1").one().model_url == MODEL_URL
    finally:
        db.close()
    items = hub_rx.received[before]["body"]["data"]["items"]
    assert items[0]["model"] == {"url": MODEL_URL}


def test_hub_pull_api_carries_the_model_too(client, staff, crm, hub_rx, hc):
    crm.rows["SR-1"]["model_url"] = MODEL_URL
    _seed_items(hc, "SR-1")
    hub = _hub(client, staff, hub_rx)
    _customer(client, staff, hub)
    _signal(client, _raw(["SR-1"]))
    res = client.get("/api/v1/hub-connector/products", params={"customer": "C-1"}, headers=hub["key"])
    assert res.status_code == 200, res.text
    assert res.json()["data"][0]["model"] == {"url": MODEL_URL}


def test_migration_0005_adds_model_url_and_chains_on_0004():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "modules/hub_connector/alembic/versions/0005_hc_item_model_url.py"
    text = path.read_text()
    assert 'revision = "0005_hc_item_model_url"' in text and len("0005_hc_item_model_url") <= 32
    assert 'down_revision = "0004_hc_events"' in text
    assert "ADD COLUMN IF NOT EXISTS model_url" in text
