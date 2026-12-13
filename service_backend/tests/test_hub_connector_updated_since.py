"""Hub Connector read API: ``updated_since`` pull option (lane HUB-CONNECTOR-UPDATED-SINCE).

Owner 2 Dec: the hub gets both options - the ``availability.updated`` webhook
AND a changed-since pull. Contract (additive only):

- no ``updated_since`` = byte-identical response to before (golden);
- ``updated_since`` = this customer's change stream ordered
  ``(updated_at, code)``; rows carry ``updated_at``; the body adds ``as_of``,
  ``removed``, ``full_resync_required`` and ``next_updated_since``;
- the change detector is the webhook's own (``availability.view_for`` +
  ``view_hash``): a policy change / Show price flip bumps exactly the rows
  whose view changed;
- removals are kept as tombstones >= 30 days; an older cursor gets
  ``full_resync_required: true`` plus the full list.
"""
from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

from modules.hub_connector.models import HcPullState, HcViewState
from modules.hub_connector.services import changes_service
from tests.test_hub_connector import (  # noqa: F401 - fixtures
    _add_customer,
    _hub,
    _product,
    _ready,
    _sync,
    crm,
    hc,
    stub_hub,
)

ROOT = Path(__file__).resolve().parents[2]
API = "/api/v1/hub-connector/products"
EPOCH = "1970-01-01T00:00:00Z"


def _key(client, headers, hub_id):
    res = client.post(f"/hub-connector/hubs/{hub_id}/keys", json={"name": "k"}, headers=headers)
    assert res.status_code == 201, res.text
    return {"Authorization": f"Bearer {res.json()['key']}"}


def _pull_only(client, headers, *, brands=("BR-A", "BR-B"), locs=("WH-S",), price=False):
    """A hub with NO receiver URL: pull is its only way to learn changes."""
    hub_id = _hub(client, headers, callbackUrl=None, exposePrice=price)["hub"]["id"]
    customer = _add_customer(client, headers, hub_id, "C-T", "Customer T", list(locs), list(brands))
    return hub_id, customer["id"], _key(client, headers, hub_id)


def _get(client, key, **params):
    params.setdefault("customer", "C-T")
    res = client.get(API, params=params, headers=key)
    assert res.status_code == 200, res.text
    return res.json()


def _drain(client, key, since, limit=200, between=None):
    """The documented client loop: keyset on next_updated_since, store as_of."""
    pages = []
    while True:
        page = _get(client, key, updated_since=since, limit=limit)
        pages.append(page)
        if between is not None and len(pages) == 1:
            between()
        if not page.get("next_updated_since"):
            return pages, page["as_of"]
        since = page["next_updated_since"]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ── AC-1 golden: no param = byte-identical to before ────────────────────────

GOLDEN = {
    (("customer", "C-T"),): b'{"data":[{"code":"SR-1001","name":"Basin mixer","brand":"Brand A","stock":{"in_stock":true},"incoming":{"has_incoming":true},"price":{"list_price":"120.00","currency":"MYR"}},{"code":"SR-1002","name":"Shower set","brand":"Brand B","stock":{"in_stock":false},"incoming":{"has_incoming":true},"price":{"list_price":"300.00","currency":"MYR"}}],"total":2,"limit":100,"offset":0}',
    (("customer", "C-T"), ("limit", 1), ("offset", 1)): b'{"data":[{"code":"SR-1002","name":"Shower set","brand":"Brand B","stock":{"in_stock":false},"incoming":{"has_incoming":true},"price":{"list_price":"300.00","currency":"MYR"}}],"total":2,"limit":1,"offset":1}',
    (("customer", "C-T"), ("codes", "SR-1002")): b'{"data":[{"code":"SR-1002","name":"Shower set","brand":"Brand B","stock":{"in_stock":false},"incoming":{"has_incoming":true},"price":{"list_price":"300.00","currency":"MYR"}}],"total":1,"limit":100,"offset":0}',
}


def test_no_param_is_byte_identical_before_and_after_change_tracking(client, hc, crm, stub_hub):
    headers = _ready(client)
    hub_id = _hub(client, headers, exposePrice=True)["hub"]["id"]
    _add_customer(client, headers, hub_id, "C-T", "Customer T", ["WH-S"], ["BR-A", "BR-B"])
    key = _key(client, headers, hub_id)
    for params, body in GOLDEN.items():
        assert client.get(API, params=dict(params), headers=key).content == body
    # Using the new option must not change what an old caller gets.
    _get(client, key, updated_since=EPOCH)
    for params, body in GOLDEN.items():
        assert client.get(API, params=dict(params), headers=key).content == body


# ── AC-2 since-filter ───────────────────────────────────────────────────────

def test_first_pull_lists_everything_then_only_what_changed(client, hc, crm):
    headers = _ready(client)
    _, _, key = _pull_only(client, headers)
    first = _get(client, key, updated_since=EPOCH)
    assert [r["code"] for r in first["data"]] == ["SR-1001", "SR-1002"]
    assert first["removed"] == [] and first["full_resync_required"] is True
    assert first["total"] == 2 and first["next_updated_since"] is None
    for row in first["data"]:
        assert row["updated_at"].endswith("Z") and row["updated_at"] <= first["as_of"]
    assert set(first["data"][0]) == {"code", "name", "brand", "stock", "incoming", "updated_at"}

    quiet = _get(client, key, updated_since=first["as_of"])
    assert quiet["data"] == [] and quiet["removed"] == [] and quiet["total"] == 0
    assert quiet["full_resync_required"] is False

    # A stock change at a location this customer does NOT see changes nothing.
    crm.availability["SR-1002"]["locations"][0]["available_qty"] = 9  # WH-N
    _sync(client, headers)
    assert _get(client, key, updated_since=quiet["as_of"])["data"] == []

    # A stock change at his location: only that row, newer than the cursor.
    crm.availability["SR-1002"]["locations"][1]["available_qty"] = 4  # WH-S
    _sync(client, headers)
    changed = _get(client, key, updated_since=quiet["as_of"])
    assert [r["code"] for r in changed["data"]] == ["SR-1002"]
    assert changed["data"][0]["stock"] == {"in_stock": True}
    assert changed["data"][0]["updated_at"] > quiet["as_of"]
    assert changed["as_of"] >= changed["data"][0]["updated_at"]
    # The unchanged row keeps its first updated_at.
    full = _get(client, key, updated_since=EPOCH)
    by = {r["code"]: r["updated_at"] for r in full["data"]}
    assert by["SR-1001"] == first["data"][0]["updated_at"]


def test_name_change_bumps_the_row_and_codes_filter_still_applies(client, hc, crm):
    headers = _ready(client)
    _, _, key = _pull_only(client, headers)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    crm.products[0]["name"] = "Basin mixer v2"
    crm.products[1]["name"] = "Shower set v2"
    _sync(client, headers)
    page = _get(client, key, updated_since=since, codes="SR-1001")
    assert [(r["code"], r["name"]) for r in page["data"]] == [("SR-1001", "Basin mixer v2")]


# ── AC-3 removals ───────────────────────────────────────────────────────────

def test_brand_unticked_and_item_leaving_the_catalogue_show_in_removed(client, hc, crm):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers)
    since = start = _get(client, key, updated_since=EPOCH)["as_of"]

    client.patch(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", json={"brandCodes": ["BR-A"]}, headers=headers)
    page = _get(client, key, updated_since=since)
    assert page["data"] == [] and page["removed"] == ["SR-1002"] and page["total"] == 1
    since = page["as_of"]
    # Told once: the next pull is quiet.
    assert _get(client, key, updated_since=since)["removed"] == []

    crm.products = [p for p in crm.products if p["code"] != "SR-1001"]
    _sync(client, headers)  # Sync now = full pull: SR-1001 left the catalogue
    page = _get(client, key, updated_since=since)
    assert page["data"] == [] and page["removed"] == ["SR-1001"]
    # A pull from before both removals hears about both.
    assert sorted(_get(client, key, updated_since=start)["removed"]) == ["SR-1001", "SR-1002"]


def test_item_coming_back_is_a_changed_row_not_a_removal(client, hc, crm):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers)
    client.patch(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", json={"brandCodes": ["BR-A"]}, headers=headers)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    client.patch(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", json={"brandCodes": ["BR-A", "BR-B"]}, headers=headers)
    page = _get(client, key, updated_since=since)
    assert [r["code"] for r in page["data"]] == ["SR-1002"] and page["removed"] == []


# ── AC-4 policy change + price switch ───────────────────────────────────────

def test_location_change_bumps_only_rows_whose_view_changed(client, hc, crm):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers, locs=("WH-S",))
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    # WH-N on top of WH-S: SR-1001 stays in stock (3 at WH-S), SR-1002 goes
    # in stock (2 at WH-N).
    client.patch(
        f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", json={"locationCodes": ["WH-S", "WH-N"]}, headers=headers
    )
    page = _get(client, key, updated_since=since)
    assert [(r["code"], r["stock"]["in_stock"]) for r in page["data"]] == [("SR-1002", True)]
    assert page["full_resync_required"] is False


def test_show_price_switch_bumps_every_visible_row(client, hc, crm):
    headers = _ready(client)
    hub_id, _, key = _pull_only(client, headers)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    client.patch(f"/hub-connector/hubs/{hub_id}", json={"exposePrice": True}, headers=headers)
    on = _get(client, key, updated_since=since)
    assert [r["price"]["list_price"] for r in on["data"]] == ["120.00", "300.00"]
    client.patch(f"/hub-connector/hubs/{hub_id}", json={"exposePrice": False}, headers=headers)
    off = _get(client, key, updated_since=on["as_of"])
    assert [r["code"] for r in off["data"]] == ["SR-1001", "SR-1002"]
    assert all("price" not in r for r in off["data"])


def test_pull_does_not_disturb_the_webhook_diff(client, hc, crm, stub_hub):
    headers = _ready(client)
    hub_id = _hub(client, headers)["hub"]["id"]
    _add_customer(client, headers, hub_id, "C-T", "Customer T", ["WH-S"], ["BR-A", "BR-B"])
    key = _key(client, headers, hub_id)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    before = len(stub_hub.by_customer("C-T"))
    crm.availability["SR-1001"]["locations"][1]["available_qty"] = 0
    _sync(client, headers)
    _get(client, key, updated_since=since)  # pulled first ...
    sent = stub_hub.by_customer("C-T")[before:]
    # ... the webhook still delivered the same change.
    assert [i["code"] for d in sent for i in d["items"]] == ["SR-1001"]


# ── AC-5 paging stability ───────────────────────────────────────────────────

def _many(crm, n=5):
    crm.products = [_product(f"SR-{i}", f"Item {i}", "BR-A", "10.00") for i in range(1, n + 1)]
    crm.availability = {
        f"SR-{i}": {
            "code": f"SR-{i}",
            "locations": [{"code": "WH-S", "available_qty": 1}],
            "incoming_lines": [],
            "as_of": None,
        }
        for i in range(1, n + 1)
    }


def test_keyset_paging_is_complete_under_a_concurrent_sync(client, hc, crm):
    _many(crm)
    headers = _ready(client)
    _, _, key = _pull_only(client, headers, brands=("BR-A",))

    def sync_mid_run():
        # Rows from page 1 AND a not-yet-read row change between pages.
        crm.availability["SR-1"]["locations"][0]["available_qty"] = 0
        crm.availability["SR-4"]["locations"][0]["available_qty"] = 0
        _sync(client, headers)

    pages, as_of = _drain(client, key, EPOCH, limit=2, between=sync_mid_run)
    seen = [r["code"] for p in pages for r in p["data"]]
    assert set(seen) == {f"SR-{i}" for i in range(1, 6)}  # nothing skipped
    stamps = [r["updated_at"] for p in pages for r in p["data"]]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
    final = {}
    for p in pages:
        for r in p["data"]:
            final[r["code"]] = r["stock"]["in_stock"]
    assert final["SR-1"] is False and final["SR-4"] is False  # latest state wins
    # The stored as_of picks up nothing twice and misses nothing.
    assert _get(client, key, updated_since=as_of)["data"] == []


def test_order_is_updated_at_then_code_with_offset(client, hc, crm):
    _many(crm, 3)
    headers = _ready(client)
    _, _, key = _pull_only(client, headers, brands=("BR-A",))
    page = _get(client, key, updated_since=EPOCH, limit=1, offset=1)
    assert [r["code"] for r in page["data"]] == ["SR-2"] and page["total"] == 3
    assert page["limit"] == 1 and page["offset"] == 1
    assert page["next_updated_since"] == page["data"][0]["updated_at"]


# ── AC-6 validation, scoping, rate limit ────────────────────────────────────

def test_invalid_updated_since_is_422_invalid_request(client, hc, crm):
    headers = _ready(client)
    _, _, key = _pull_only(client, headers)
    for bad in (
        "yesterday", "2026-12-01T10:00:00", "2026-13-01T00:00:00Z", "",
        "9999-12-31T23:59:59-14:00", "0001-01-01T00:00:00+14:00", "2026-12-01T00:00:00\x00Z",
    ):
        res = client.get(API, params={"customer": "C-T", "updated_since": bad}, headers=key)
        assert res.status_code == 422, (bad, res.text)
        err = res.json()["error"]
        assert err["code"] == "invalid_request" and err["details"][0]["loc"] == ["query", "updated_since"]
    # Offsets and fractions are fine.
    assert client.get(API, params={"customer": "C-T", "updated_since": "2026-12-01T18:00:00.5+08:00"}, headers=key).status_code == 200


def test_updated_since_never_crosses_hub_or_tenant(client, hc, crm):
    headers = _ready(client)
    _, _, key = _pull_only(client, headers)
    other_id = _hub(client, headers, name="Other", code="other", callbackUrl=None)["hub"]["id"]
    _add_customer(client, headers, other_id, "C-X", "Other", ["WH-N"], ["BR-A"])
    for code in ("C-X", "NOPE"):
        res = client.get(API, params={"customer": code, "updated_since": EPOCH}, headers=key)
        assert res.status_code == 404 and res.json()["error"]["code"] == "customer_not_found"
    other_key = _key(client, headers, other_id)
    res = client.get(API, params={"customer": "C-T", "updated_since": EPOCH}, headers=other_key)
    assert res.status_code == 404
    assert client.get(API, params={"customer": "C-T", "updated_since": EPOCH}).status_code == 401


def test_rate_limit_is_unchanged_for_updated_since(client, hc, crm, monkeypatch):
    from app.config import settings

    headers = _ready(client)
    _, _, key = _pull_only(client, headers)
    monkeypatch.setattr(settings, "throttle_hub_api_key_max_requests", 2)
    codes = [
        client.get(API, params={"customer": "C-T", "updated_since": EPOCH}, headers=key).status_code for _ in range(2)
    ] + [client.get(API, params={"customer": "C-T"}, headers=key).status_code]
    assert codes == [200, 200, 429]


# ── AC-7 tombstone retention + stale cursor ─────────────────────────────────

def test_tombstones_are_kept_and_only_a_pre_tracking_cursor_needs_full_resync(client, hc, crm, session_factory):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    client.patch(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", json={"brandCodes": ["BR-A"]}, headers=headers)
    assert _get(client, key, updated_since=since)["removed"] == ["SR-1002"]
    assert changes_service.TOMBSTONE_MIN_DAYS >= 30

    # A tombstone far older than 30 days is still answered (never pruned).
    old = datetime.now(timezone.utc) - timedelta(days=90)
    db = session_factory()
    try:
        db.query(HcViewState).update({"changed_at": old})
        db.query(HcPullState).update({"horizon": old - timedelta(days=1), "clock": old})
        db.commit()
    finally:
        db.close()
    page = _get(client, key, updated_since=_iso(old - timedelta(seconds=1)))
    assert page["full_resync_required"] is False and page["removed"] == ["SR-1002"]

    # A cursor from before tracking started: full list to replace with.
    stale = _get(client, key, updated_since=_iso(old - timedelta(days=2)))
    assert stale["full_resync_required"] is True
    assert [r["code"] for r in stale["data"]] == ["SR-1001"] and stale["removed"] == []


def test_full_resync_pages_with_the_keyset_and_then_flows_normally(client, hc, crm):
    _many(crm, 5)
    headers = _ready(client)
    _, _, key = _pull_only(client, headers, brands=("BR-A",))
    pages, as_of = _drain(client, key, EPOCH, limit=2)
    assert [p["full_resync_required"] for p in pages] == [True, False, False]
    assert [r["code"] for p in pages for r in p["data"]] == [f"SR-{i}" for i in range(1, 6)]


def test_customer_re_added_starts_tracking_again(client, hc, crm):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers)
    since = _get(client, key, updated_since=EPOCH)["as_of"]
    client.delete(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", headers=headers)
    _add_customer(client, headers, hub_id, "C-T", "Customer T", ["WH-S"], ["BR-A"])
    page = _get(client, key, updated_since=since)
    assert page["full_resync_required"] is True and [r["code"] for r in page["data"]] == ["SR-1001"]


def test_removed_customer_change_state_goes_with_it(client, hc, crm, session_factory):
    headers = _ready(client)
    hub_id, customer_id, key = _pull_only(client, headers)
    _get(client, key, updated_since=EPOCH)
    assert client.delete(f"/hub-connector/hubs/{hub_id}/customers/{customer_id}", headers=headers).status_code in (200, 204)
    db = session_factory()
    try:
        assert db.query(HcViewState).filter(HcViewState.hub_customer_id == customer_id).count() == 0
    finally:
        db.close()


# ── migration + docs ────────────────────────────────────────────────────────

def test_migration_0003_creates_the_change_tables_and_is_the_single_head():
    versions = ROOT / "service_backend/modules/hub_connector/alembic/versions"
    revs, downs = {}, []
    for path in versions.glob("*.py"):
        vals = {}
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id in ("revision", "down_revision"):
                    vals[node.targets[0].id] = ast.literal_eval(node.value)
        revs[vals["revision"]] = path
        downs.append(vals["down_revision"])
    heads = set(revs) - set(downs)
    assert len(heads) == 1 and all(len(r) <= 32 for r in revs)
    assert revs[heads.pop()].name.startswith("0005")  # model_url (R78) builds on Events E2 (0004)
    body = revs["0003_hc_pull_changes"].read_text()
    assert "hc_view_states" in body and "hc_pull_states" in body and "DROP TABLE" not in body


def test_guide_documents_updated_since():
    guide = (ROOT / "documentation/hub-connector/integration-guide.md").read_text()
    for needle in ("updated_since", "as_of", '"removed"', "full_resync_required", "next_updated_since", "30 days"):
        assert needle in guide, needle


def test_stamps_never_go_below_an_as_of_already_handed_out(client, hc, crm, session_factory):
    """Clock skew between app servers: a later diff with an EARLIER wall clock
    still stamps after the last as_of, so a stored cursor never misses it."""
    from modules.hub_connector.models import HcHub, HcHubCustomer, HcItem

    headers = _ready(client)
    _, customer_id, key = _pull_only(client, headers)
    as_of = _get(client, key, updated_since=EPOCH)["as_of"]
    db = session_factory()
    try:
        customer = db.get(HcHubCustomer, customer_id)
        hub = db.get(HcHub, customer.hub_id)
        item = db.query(HcItem).filter(HcItem.code == "SR-1001").one()
        item.name = "Renamed"
        item.updated_at = datetime.now(timezone.utc)
        db.flush()
        _, new_as_of = changes_service.refresh(db, hub, customer, now=datetime.now(timezone.utc) - timedelta(hours=1))
        db.commit()
        row = db.query(HcViewState).filter(HcViewState.item_code == "SR-1001").one()
        assert changes_service.iso(row.changed_at) > as_of
        assert changes_service.iso(new_as_of) >= changes_service.iso(row.changed_at)
    finally:
        db.close()
    page = _get(client, key, updated_since=as_of)
    assert [r["name"] for r in page["data"]] == ["Renamed"]
