"""EVENTS-E2-SS - pass a CRM event to a hub (Shared Service half), connector v1.

Built on Hub Connector: the hub is the receiver, the CRM feed connection maps
company -> tenant and carries the CRM install's signing secret, events ride
the signed hub delivery ledger, winners go back to the CRM wins intake.

Every outbound call hits a FAKE: the CRM through ``crm_feed._http`` (an
``httpx.MockTransport``), the hub through ``delivery_service._post``. All
codes, names, phones and prices here are invented.
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, List, Optional

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.hub_connector import crm_feed
from modules.hub_connector.models import HcDelivery, HcEventSignal, HcEventStanding, HcEventWin, HcHub
from modules.hub_connector.services import delivery_service, events_service
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD
from tests.meetings_helpers import make_tenant

CRM_URL = "https://crm.example.test"
CRM_KEY = "crm-connector-key-test"
CRM_SECRET = "crm-install-secret-test"
HUB_URL = "https://hub.example.test/hooks"
COMPANY = "SRT"
EVENT = "EV-0004"
SIGNAL_ID = "evt_" + "a" * 32
NAME = "Test Winner One"  # invented
PHONE = "+00 0000 1111"  # invented


# ── fakes ─────────────────────────────────────────────────────────────────────
class FakeCrm:
    """R1 (read one event) and R2 (wins intake). Records every request."""

    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.read_status = 200
        self.wins_responder: Optional[Callable[[dict], httpx.Response]] = None

    def event_body(self, code: str) -> dict:
        return {
            "v": 1, "company": COMPANY, "code": code, "status": "scheduled", "type": "auction",
            "name": "Test event", "starts_at": "2026-12-10T10:00:00+08:00",
            "ends_at": "2026-12-10T12:00:00+08:00", "selling_mode": "bidding",
            "rules": {"bid_unit": "one_unit", "winner_pays": "own_bid", "bid_step_pct": "5.00",
                      "tie_rule": "earlier_wins", "extension_minutes": 0, "deposit_mode": "none",
                      "deposit_value": None, "pay_within_days": 3, "pay_where": "offline"},
            "items": [{"product_code": "P-1", "name": "Item one", "brand": None, "uom": None,
                       "photo_url": None, "qty": "3.0000", "start_price": "100.00",
                       "bid_step": "5.00", "currency": "MYR"}],
            "updated_at": "2026-12-04T10:00:00+08:00",
        }

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.headers["X-API-Key"] == CRM_KEY
        path = request.url.path
        if path.endswith("/wins"):
            body = json.loads(request.content)
            if self.wins_responder:
                return self.wins_responder(body)
            return httpx.Response(200, json={"v": 1, "results": [
                {"order_ref": w["order_ref"], "outcome": "created", "status": w["status"], "reason": None}
                for w in body["wins"]]})
        if self.read_status != 200:
            return httpx.Response(self.read_status, json={"code": "event_not_found"})
        return httpx.Response(200, json=self.event_body(path.rsplit("/", 1)[-1]))

    def reads(self) -> List[httpx.Request]:
        return [r for r in self.requests if not r.url.path.endswith("/wins")]

    def wins_posts(self) -> List[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/wins")]


class StubHub:
    def __init__(self) -> None:
        self.secret: Optional[str] = None
        self.received: List[dict] = []
        self.status = 200

    def post(self, url, *, content, headers, timeout):
        assert self.secret is None or delivery_service.verify(self.secret, headers["X-Hub-Connector-Signature"], content)
        if 200 <= self.status < 300:
            self.received.append({"headers": dict(headers), "body": json.loads(content)})
        return delivery_service.webhook_post.PostReply(self.status)


@pytest.fixture
def crm(monkeypatch):
    fake = FakeCrm()
    monkeypatch.setattr(crm_feed, "_http", lambda: httpx.Client(transport=httpx.MockTransport(fake.handle)))
    return fake


@pytest.fixture
def hub_rx(monkeypatch):
    stub = StubHub()
    monkeypatch.setattr(delivery_service, "_post", stub.post)
    monkeypatch.setattr(delivery_service, "_assert_deliverable", lambda url: None)
    return stub


@pytest.fixture
def hc(session_factory, monkeypatch):
    import app.database as database
    from app.services.app_store_service import AppStoreService

    monkeypatch.setattr(database, "SessionLocal", session_factory)
    db = session_factory()
    try:
        AppStoreService(db).install(DEFAULT_TENANT_ID, "hub_connector")
        db.commit()
    finally:
        db.close()
    return session_factory


@pytest.fixture
def staff(client, hc):
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    assert res.status_code == 200, res.text
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    res = client.post("/integrations/connections", headers=headers, json={
        "provider": crm_feed.PROVIDER_KEY, "name": "CRM feed",
        "config": {"baseUrl": CRM_URL, "company": COMPANY},
        "credentials": {"apiKey": CRM_KEY, "signingSecret": CRM_SECRET},
    })
    assert res.status_code == 201, res.text
    return headers


def _hub(client, staff, hub_rx, **switches) -> dict:
    res = client.post("/hub-connector/hubs", headers=staff,
                      json={"name": "Test hub", "code": "hub-1", "callbackUrl": HUB_URL})
    assert res.status_code == 201, res.text
    created = res.json()
    hub_rx.secret = created["signingSecret"]
    if switches:
        res = client.patch(f"/hub-connector/hubs/{created['hub']['id']}", headers=staff, json=switches)
        assert res.status_code == 200, res.text
    key = client.post(f"/hub-connector/hubs/{created['hub']['id']}/keys", headers=staff, json={"name": "k"}).json()["key"]
    return {"id": created["hub"]["id"], "key": {"Authorization": f"Bearer {key}"}}


def _signal(client, *, secret=CRM_SECRET, signal_id=SIGNAL_ID, t=None, company=COMPANY, raw=None):
    if raw is None:
        raw = json.dumps({"v": 1, "id": signal_id, "type": "event.changed",
                          "created_at": "2026-12-04T10:00:00+08:00",
                          "data": {"company": company, "code": EVENT}}).encode()
    stamp = str(t if t is not None else int(time.time()))
    return client.post("/crm/v1/signals", content=raw, headers={
        "Content-Type": "application/json", "Idempotency-Key": signal_id,
        "X-Connector-Signature": delivery_service.sign(secret, stamp, raw)})


def _standing(client, company=COMPANY, code=EVENT, secret=CRM_SECRET, signed_path=None):
    path = f"/crm/v1/events/{company}/{code}/standing"
    header = delivery_service.sign(secret, str(int(time.time())), (signed_path or path).encode())
    return client.get(path, headers={"X-Connector-Signature": header})


def _win(order_ref="SO-1", status="won", **extra) -> dict:
    line = {"order_ref": order_ref, "product_code": "P-1", "qty": "1", "price": "130",
            "winner_name": NAME, "winner_phone": PHONE, "status": status,
            "won_at": "2026-12-10T12:00:00+08:00"}
    line.update(extra)
    return line


def _push_wins(client, hub, wins):
    return client.post(f"/api/v1/hub-connector/events/{EVENT}/wins", headers=hub["key"], json={"v": 1, "wins": wins})


def _push_standing(client, hub, items, as_of="2026-12-10T11:00:00+08:00"):
    return client.put(f"/api/v1/hub-connector/events/{EVENT}/standing", headers=hub["key"],
                      json={"v": 1, "as_of": as_of, "items": items})


# ── switches + wiring ────────────────────────────────────────────────────────
def test_new_hub_has_both_switches_off_and_the_change_is_in_history(client, staff, hub_rx):
    hub = _hub(client, staff, hub_rx)
    item = client.get(f"/hub-connector/hubs/{hub['id']}", headers=staff).json()
    assert item["sendEvents"] is False and item["sendWins"] is False
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendEvents": True})
    actions = [h["action"] for h in client.get(f"/hub-connector/hubs/{hub['id']}/history", headers=staff).json()["data"]]
    assert "Send events changed" in actions


def test_signing_secret_is_a_write_only_field_on_the_feed_connection():
    fields = {f["key"]: f for f in crm_feed.HubSourceProvider().fields()}
    assert fields["signingSecret"]["secret"] is True and fields["signingSecret"]["required"] is False


def test_crm_events_router_is_public_in_the_manifest():
    from pathlib import Path

    manifest = json.loads((Path(__file__).resolve().parents[1] / "modules/hub_connector/manifest.json").read_text())
    routers = {r["name"]: r for r in manifest["routers"]}
    assert routers["crm_events"] == {"name": "crm_events", "prefix": "/crm/v1", "public": True}


# ── S1 signal ─────────────────────────────────────────────────────────────────
def test_signal_with_send_events_off_is_503_and_nothing_is_read_or_sent(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx)
    res = _signal(client)
    assert res.status_code == 503 and res.json()["code"] == "relay_switched_off"
    assert crm.requests == [] and hub_rx.received == []
    db = hc()
    assert db.query(HcEventSignal).count() == 0  # a later retry with the switch on still works
    db.close()


def test_signal_reads_the_event_and_delivers_it_signed_to_the_hub(client, staff, crm, hub_rx):
    _hub(client, staff, hub_rx, sendEvents=True)
    res = _signal(client)
    assert res.status_code == 200, res.text
    assert res.json()["queued"] == 1
    assert [r.url.path for r in crm.reads()] == [f"/api/v1/external/connector/v1/events/{COMPANY}/{EVENT}"]
    assert len(hub_rx.received) == 1
    got = hub_rx.received[0]
    assert got["headers"]["X-Hub-Connector-Event"] == "event.changed"
    body = got["body"]
    assert body["v"] == 1 and body["type"] == "event.changed" and body["id"].startswith("evt_")
    assert body["data"]["company"] == COMPANY and body["data"]["code"] == EVENT
    assert body["data"]["event"]["rules"]["pay_where"] == "offline"
    assert body["data"]["event"]["items"][0]["product_code"] == "P-1"


def test_signal_bad_or_stale_signature_is_401_and_does_nothing(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    assert _signal(client, secret="wrong").status_code == 401
    assert _signal(client, t=int(time.time()) - 301).status_code == 401
    raw = json.dumps({"v": 1, "id": SIGNAL_ID, "type": "event.changed", "created_at": "2026-12-04T10:00:00+08:00",
                      "data": {"company": COMPANY, "code": EVENT}}).encode()
    header = delivery_service.sign(CRM_SECRET, str(int(time.time())), raw)
    tampered = raw.replace(EVENT.encode(), b"EV-9999")
    res = client.post("/crm/v1/signals", content=tampered,
                      headers={"Content-Type": "application/json", "X-Connector-Signature": header})
    assert res.status_code == 401
    assert client.post("/crm/v1/signals", content=raw, headers={"Content-Type": "application/json"}).status_code == 401
    assert crm.requests == [] and hub_rx.received == []
    db = hc()
    assert db.query(HcEventSignal).count() == 0
    db.close()


def test_signal_for_a_company_no_tenant_maps_is_401(client, staff, crm, hub_rx):
    _hub(client, staff, hub_rx, sendEvents=True)
    assert _signal(client, company="OTHER").status_code == 401
    assert crm.requests == []


def test_signal_company_matches_case_insensitively(client, staff, crm, hub_rx):
    _hub(client, staff, hub_rx, sendEvents=True)
    assert _signal(client, company=COMPANY.lower()).status_code == 200


def test_signal_not_a_v1_body_is_422(client, staff, crm, hub_rx):
    raw = json.dumps({"v": 2, "id": SIGNAL_ID, "type": "event.changed", "created_at": "2026-12-04T10:00:00+08:00",
                      "data": {"company": COMPANY, "code": EVENT}}).encode()
    assert _signal(client, raw=raw).status_code == 422


def test_signal_is_deduped_on_its_id(client, staff, crm, hub_rx):
    _hub(client, staff, hub_rx, sendEvents=True)
    assert _signal(client).status_code == 200
    again = _signal(client)
    assert again.status_code == 200 and again.json()["duplicate"] is True
    assert len(crm.reads()) == 1 and len(hub_rx.received) == 1
    assert _signal(client, signal_id="evt_" + "b" * 32).status_code == 200
    assert len(hub_rx.received) == 2


def test_signal_when_the_crm_read_fails_is_503_and_can_be_retried(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    crm.read_status = 404
    res = _signal(client)
    assert res.status_code == 503 and res.json()["code"] == "event_read_failed"
    assert "no such event" in res.json()["message"]
    assert hub_rx.received == []
    db = hc()
    assert db.query(HcEventSignal).count() == 0  # not recorded: the same id may come again
    db.close()
    crm.read_status = 200
    assert _signal(client).status_code == 200 and len(hub_rx.received) == 1


def test_signal_hub_down_retries_on_the_ledger_and_send_again_re_reads(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendEvents=True)
    hub_rx.status = 503
    assert _signal(client).status_code == 200  # 2xx = the CRM's signal is delivered to SS
    db = hc()
    row = db.query(HcDelivery).filter(HcDelivery.event == "event.changed").one()
    assert row.status == "PENDING" and row.subject_code == EVENT and row.attempt == 1
    db.query(HcDelivery).filter(HcDelivery.id == row.id).update({"status": "FAILED", "next_at": None})
    db.commit()
    db.close()
    rows = client.get(f"/hub-connector/hubs/{hub['id']}/deliveries", headers=staff).json()["data"]
    assert rows[0]["eventCode"] == EVENT
    hub_rx.status = 200
    res = client.post(f"/hub-connector/deliveries/{rows[0]['id']}/redeliver", headers=staff)
    assert res.status_code == 200 and res.json()["queued"] == 1
    assert len(crm.reads()) == 2  # Send again pulls the CURRENT event, never the old body
    assert len(hub_rx.received) == 1


def test_a_newer_change_replaces_an_older_one_still_waiting(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    hub_rx.status = 503
    _signal(client)
    _signal(client, signal_id="evt_" + "c" * 32)
    db = hc()
    rows = db.query(HcDelivery).filter(HcDelivery.event == "event.changed").order_by(HcDelivery.created_at).all()
    assert [r.status for r in rows].count("PENDING") == 1
    assert any(r.last_error == "Replaced by a newer change." for r in rows)
    db.close()


def test_switching_send_events_off_stops_a_queued_event(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendEvents=True)
    hub_rx.status = 503
    _signal(client)
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendEvents": False})
    hub_rx.status = 200
    db = hc()
    row = db.query(HcDelivery).filter(HcDelivery.event == "event.changed").one()
    row.next_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    assert delivery_service.dispatch(db, row.id) == "skip"
    db.refresh(row)
    assert row.status == "FAILED" and "Send events" in row.last_error
    db.close()
    assert hub_rx.received == []


def test_signal_reaches_each_mapped_tenant_only_with_its_own_secret(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    db = hc()
    other = make_tenant(db, "tenant-ev-b", "ev-b")
    from app.services.app_store_service import AppStoreService

    AppStoreService(db).install(other.id, "hub_connector")
    db.add(Connection(tenant_id=other.id, provider=crm_feed.PROVIDER_KEY, type=crm_feed.CONNECTION_TYPE, name="CRM",
                      config_json={"baseUrl": CRM_URL, "company": COMPANY},
                      credentials_json=encrypt_secret({"apiKey": CRM_KEY, "signingSecret": "another-install"})))
    db.add(HcHub(tenant_id=other.id, name="B hub", code="b-hub", callback_url=HUB_URL,
                 secret_encrypted=encrypt_secret({"secret": "b"}), send_events=True))
    db.commit()
    assert _signal(client).status_code == 200
    tenants = {r.tenant_id for r in db.query(HcDelivery).filter(HcDelivery.event == "event.changed")}
    assert tenants == {DEFAULT_TENANT_ID}
    db.close()


def test_module_not_installed_refuses_signals(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    from app.services.app_store_service import AppStoreService

    db = hc()
    AppStoreService(db).deactivate(DEFAULT_TENANT_ID, "hub_connector")
    db.commit()
    db.close()
    assert _signal(client).status_code == 401
    assert crm.requests == []


# ── S2 standing + H1 push ─────────────────────────────────────────────────────
def test_standing_never_carries_bidder_identity(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)
    res = _push_standing(client, hub, [{
        "product_code": "P-1", "bids": 7, "lowest_winning_bid": "130.00", "highest_winning_bid": "150",
        "units_with_winning_bid": "3", "bidder_name": NAME, "bidder_phone": PHONE, "leaders": [{"name": NAME}]}])
    assert res.status_code == 200, res.text
    res = _standing(client)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["v"] == 1 and body["company"] == COMPANY and body["code"] == EVENT
    assert body["as_of"].endswith("Z")
    assert body["items"] == [{"product_code": "P-1", "bids": 7, "lowest_winning_bid": "130.00",
                              "highest_winning_bid": "150.00", "units_with_winning_bid": "3.0000"}]
    assert NAME not in res.text and PHONE not in res.text
    db = hc()
    assert NAME not in json.dumps(db.query(HcEventStanding).one().items_json)
    db.close()
    assert crm.requests == [] and hub_rx.received == []


def test_standing_before_any_push_is_empty(client, staff):
    body = _standing(client).json()
    assert body == {"v": 1, "company": COMPANY, "code": EVENT, "as_of": None, "items": []}


def test_standing_signature_is_bound_to_the_path(client, staff):
    assert _standing(client, signed_path=f"/crm/v1/events/{COMPANY}/OTHER/standing").status_code == 401
    assert _standing(client, secret="wrong").status_code == 401
    assert client.get(f"/crm/v1/events/{COMPANY}/{EVENT}/standing").status_code == 401


def test_standing_from_two_hubs_adds_up_and_an_older_push_never_overwrites(client, staff, hub_rx):
    one = _hub(client, staff, hub_rx)
    res = client.post("/hub-connector/hubs", headers=staff, json={"name": "Hub two", "code": "hub-2", "callbackUrl": HUB_URL})
    two_id = res.json()["hub"]["id"]
    two = {"id": two_id, "key": {"Authorization": "Bearer " + client.post(
        f"/hub-connector/hubs/{two_id}/keys", headers=staff, json={"name": "k"}).json()["key"]}}
    _push_standing(client, one, [{"product_code": "P-1", "bids": 2, "lowest_winning_bid": "120.00",
                                  "highest_winning_bid": "125.00", "units_with_winning_bid": "1.0000"}])
    _push_standing(client, two, [{"product_code": "P-1", "bids": 3, "lowest_winning_bid": "110.00",
                                  "highest_winning_bid": "160.00", "units_with_winning_bid": "2.0000"},
                                 {"product_code": "P-2", "bids": 0, "lowest_winning_bid": None,
                                  "highest_winning_bid": None, "units_with_winning_bid": "0.0000"}])
    _push_standing(client, one, [], as_of="2026-12-10T10:00:00+08:00")  # late, older: ignored
    items = {i["product_code"]: i for i in _standing(client).json()["items"]}
    assert items["P-1"] == {"product_code": "P-1", "bids": 5, "lowest_winning_bid": "110.00",
                            "highest_winning_bid": "160.00", "units_with_winning_bid": "3.0000"}
    assert items["P-2"]["bids"] == 0 and items["P-2"]["lowest_winning_bid"] is None


def test_hub_push_needs_the_hub_key(client, staff):
    res = client.put(f"/api/v1/hub-connector/events/{EVENT}/standing",
                     json={"v": 1, "as_of": "2026-12-10T11:00:00+08:00", "items": []})
    assert res.status_code == 401
    res = client.post(f"/api/v1/hub-connector/events/{EVENT}/wins", headers={"Authorization": "Bearer fxh_live_nope"},
                      json={"v": 1, "wins": [_win()]})
    assert res.status_code == 401


# ── H2 wins + R2 ──────────────────────────────────────────────────────────────
def test_win_is_stored_encrypted_and_held_while_send_wins_is_off(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)
    res = _push_wins(client, hub, [_win()])
    assert res.status_code == 200, res.text
    assert res.json()["results"][0]["outcome"] == "accepted"
    assert crm.requests == []
    db = hc()
    win = db.query(HcEventWin).one()
    assert NAME not in win.winner_encrypted and PHONE not in win.winner_encrypted
    assert win.qty == "1.0000" and win.price == "130.00" and win.send_status == "HELD"
    db.close()
    listing = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=staff)
    assert listing.json()["data"][0]["sendStatus"] == "HELD"
    assert NAME not in listing.text and PHONE not in listing.text


def test_win_goes_to_the_crm_in_the_contract_shape(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    assert _push_wins(client, hub, [_win()]).status_code == 200
    posts = crm.wins_posts()
    assert len(posts) == 1
    assert posts[0].url.path == f"/api/v1/external/connector/v1/events/{COMPANY}/{EVENT}/wins"
    assert json.loads(posts[0].content) == {"v": 1, "wins": [{
        "order_ref": "SO-1", "product_code": "P-1", "qty": "1.0000", "price": "130.00",
        "winner_name": NAME, "winner_phone": PHONE, "status": "won",
        "won_at": "2026-12-10T12:00:00+08:00", "paid_at": None, "lapsed_at": None}]}
    row = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=staff).json()["data"][0]
    assert row["sendStatus"] == "SENT" and row["orderRef"] == "SO-1" and row["sentAt"]


def test_same_win_again_is_unchanged_and_a_status_change_is_sent(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    _push_wins(client, hub, [_win()])
    assert _push_wins(client, hub, [_win()]).json()["results"][0]["outcome"] == "unchanged"
    assert len(crm.wins_posts()) == 1
    res = _push_wins(client, hub, [_win(status="lapsed", lapsed_at="2026-12-13T12:00:00+08:00")])
    assert res.json()["results"][0]["outcome"] == "accepted"
    posts = crm.wins_posts()
    assert len(posts) == 2 and json.loads(posts[1].content)["wins"][0]["status"] == "lapsed"


def test_offline_payment_wins_won_and_lapsed_and_paid_are_all_accepted(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    res = _push_wins(client, hub, [_win("SO-1"), _win("SO-2", status="lapsed", lapsed_at="2026-12-13T12:00:00+08:00"),
                                   _win("SO-3", status="paid", paid_at="2026-12-11T12:00:00+08:00")])
    assert [r["outcome"] for r in res.json()["results"]] == ["accepted"] * 3


def test_one_bad_win_line_never_fails_the_batch(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    res = _push_wins(client, hub, [_win("SO-1"), _win("SO-2", qty="1.00001"), _win("SO-3", status="paid"), "junk"])
    assert res.status_code == 200
    results = res.json()["results"]
    assert [r["outcome"] for r in results] == ["accepted", "rejected", "rejected", "rejected"]
    assert "paid_at" in results[2]["reason"]
    assert NAME not in res.text and PHONE not in res.text
    assert [w["order_ref"] for w in json.loads(crm.wins_posts()[0].content)["wins"]] == ["SO-1"]


def test_a_bad_phone_is_rejected_without_echoing_it(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    long_phone = "9" * 41
    res = _push_wins(client, hub, [_win(winner_phone=long_phone)])
    assert res.json()["results"][0]["outcome"] == "rejected"
    assert long_phone not in res.text


def test_an_order_ref_from_another_event_is_rejected(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx)
    _push_wins(client, hub, [_win()])
    res = client.post("/api/v1/hub-connector/events/EV-OTHER/wins", headers=hub["key"], json={"v": 1, "wins": [_win()]})
    assert res.json()["results"][0]["outcome"] == "rejected"


def test_held_wins_send_now_in_chunks_of_200(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx)
    for start in (0, 150):
        assert _push_wins(client, hub, [_win(f"SO-{i}") for i in range(start, start + 150)]).status_code == 200
    ids = []
    for page in (0, 1):
        ids += [r["id"] for r in client.get(f"/hub-connector/hubs/{hub['id']}/wins?pageSize=200&page={page}",
                                            headers=staff).json()["data"]]
    assert len(ids) == 300
    res = client.post(f"/hub-connector/hubs/{hub['id']}/wins/send", headers=staff, json={"ids": ids})
    assert res.json() == {"sent": 0, "skipped": 300, "failed": 0}  # switch still off
    assert crm.requests == []
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": True})
    res = client.post(f"/hub-connector/hubs/{hub['id']}/wins/send", headers=staff, json={"ids": ids})
    assert res.json() == {"sent": 300, "skipped": 0, "failed": 0}
    assert [len(json.loads(r.content)["wins"]) for r in crm.wins_posts()] == [200, 100]


def test_crm_skip_is_failed_with_the_reason_and_no_personal_data_is_logged(client, staff, crm, hub_rx, caplog):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(200, json={"v": 1, "results": [
        {"order_ref": "SO-1", "outcome": "skipped", "status": "paid", "reason": "status_change_not_allowed"}]})
    with caplog.at_level(logging.DEBUG):
        _push_wins(client, hub, [_win()])
    row = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=staff).json()["data"][0]
    assert row["sendStatus"] == "FAILED" and row["lastError"] == "The CRM skipped it: status_change_not_allowed"
    assert NAME not in caplog.text and PHONE not in caplog.text


def test_crm_429_retries_on_the_ladder_and_the_due_run_sends_it(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(429, json={"code": "rate_limited"})
    _push_wins(client, hub, [_win()])
    db = hc()
    win = db.query(HcEventWin).one()
    assert win.send_status == "PENDING" and win.attempt == 1 and "rate limit" in win.last_error
    win.next_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()
    crm.wins_responder = None
    assert events_service.send_due_wins(db) == 1
    db.refresh(win)
    assert win.send_status == "SENT"
    tasks = {t["key"]: t for t in client.get("/hub-connector/scheduled-tasks", headers=staff).json()["data"]}
    assert tasks["wins-to-crm"]["lastRunAt"]
    db.close()


def test_wins_without_a_feed_connection_fail_plainly(client, hc, crm, hub_rx):
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    headers = {"Authorization": f"Bearer {res.json()['access_token']}"}
    hub = _hub(client, headers, hub_rx, sendWins=True)
    _push_wins(client, hub, [_win()])
    row = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=headers).json()["data"][0]
    assert row["sendStatus"] == "FAILED" and "Settings > Integrations" in row["lastError"]
    assert crm.requests == []


def test_deleting_a_hub_removes_its_wins_and_standing(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)
    _push_wins(client, hub, [_win()])
    _push_standing(client, hub, [])
    assert client.delete(f"/hub-connector/hubs/{hub['id']}", headers=staff).status_code == 204
    db = hc()
    assert db.query(HcEventWin).count() == 0 and db.query(HcEventStanding).count() == 0
    db.close()


# ── security review fixes ─────────────────────────────────────────────────────
def test_an_oversized_unsigned_signal_is_refused_while_streaming(client, staff, crm):
    def chunks():
        for _ in range(40):
            yield b"x" * 1024

    res = client.post("/crm/v1/signals", content=chunks(), headers={"Content-Type": "application/json"})
    assert res.status_code == 413 and res.json()["error"]["code"] == "body_too_large"
    assert crm.requests == []


def test_an_oversized_hub_push_is_refused(client, staff, hub_rx):
    hub = _hub(client, staff, hub_rx)
    res = client.post(f"/api/v1/hub-connector/events/{EVENT}/wins", headers=hub["key"],
                      content=b"x" * (1024 * 1024 + 1))
    assert res.status_code == 413


def test_the_crms_own_error_text_never_reaches_the_staff_list(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(
        422, json={"detail": {"message": f"winner_phone {PHONE} invalid"}})
    _push_wins(client, hub, [_win()])
    listing = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=staff)
    assert listing.json()["data"][0]["lastError"] == "The CRM refused the request."
    assert PHONE not in listing.text


# ── review fixes ──────────────────────────────────────────────────────────────
def _due(db):
    db.query(HcEventWin).update({"next_at": datetime.now(timezone.utc) - timedelta(seconds=1)})
    db.commit()


def test_the_tick_never_sends_once_send_winners_is_switched_off(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(503, json={})
    _push_wins(client, hub, [_win()])
    assert len(crm.wins_posts()) == 1
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": False})
    crm.wins_responder = None
    db = hc()
    _due(db)
    assert events_service.send_due_wins(db) == 0
    assert len(crm.wins_posts()) == 1
    db.close()


def test_the_tick_never_sends_for_a_tenant_whose_service_is_off(client, staff, crm, hub_rx, hc):
    from app.services.app_store_service import AppStoreService

    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(503, json={})
    _push_wins(client, hub, [_win()])
    crm.wins_responder = None
    db = hc()
    AppStoreService(db).deactivate(DEFAULT_TENANT_ID, "hub_connector")
    db.commit()
    _due(db)
    assert events_service.send_due_wins(db) == 0
    assert len(crm.wins_posts()) == 1
    db.close()


def test_a_slow_send_never_overwrites_a_newer_state_from_the_hub(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)  # held: nothing sent inline
    _push_wins(client, hub, [_win()])
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": True})
    db = hc()
    stale = db.query(HcEventWin).one()

    def mid_send(body):
        # While this send is out, the hub reports "paid" (switch off again so
        # it is stored, not sent inline).
        client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": False})
        _push_wins(client, hub, [_win(status="paid", paid_at="2026-12-11T12:00:00+08:00")])
        return httpx.Response(200, json={"v": 1, "results": [
            {"order_ref": "SO-1", "outcome": "created", "status": "won", "reason": None}]})

    crm.wins_responder = mid_send
    events_service.send_wins(db, [stale])
    db.expire_all()
    win = db.query(HcEventWin).one()
    assert win.status == "paid" and win.send_status == "HELD"  # the newer state stands, not SENT
    db.close()


def test_two_senders_never_post_the_same_claimed_win_twice(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)
    _push_wins(client, hub, [_win()])
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": True})
    db1, db2 = hc(), hc()
    a, b = db1.query(HcEventWin).one(), db2.query(HcEventWin).one()
    events_service.send_wins(db1, [a])
    events_service.send_wins(db2, [b])  # read before the first claim: its claim misses
    assert len(crm.wins_posts()) == 1
    db1.close()
    db2.close()


def test_event_deliveries_carry_an_increasing_seq_per_event(client, staff, crm, hub_rx):
    _hub(client, staff, hub_rx, sendEvents=True)
    _signal(client)
    _signal(client, signal_id="evt_" + "d" * 32)
    seqs = [r["body"]["data"]["seq"] for r in hub_rx.received]
    assert seqs == [1, 2]


def test_repeated_bad_signatures_are_throttled_before_any_scan(client, staff, crm, hub_rx, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "throttle_hub_api_max_fails", 3)
    _hub(client, staff, hub_rx, sendEvents=True)
    codes = [_signal(client, secret="wrong").status_code for _ in range(4)]
    assert codes == [401, 401, 401, 429]
    assert _signal(client).status_code == 429  # the same IP waits, even when right


def test_a_malformed_or_stale_header_is_401_not_500(client, staff, crm, hub_rx):
    raw = json.dumps({"v": 1, "id": SIGNAL_ID, "type": "event.changed", "created_at": "2026-12-04T10:00:00+08:00",
                      "data": {"company": COMPANY, "code": EVENT}}).encode()
    for header in ("t=\u00b2,v1=ab".encode("utf-8"), "t=" + "9" * 5000 + ",v1=ab", "garbage", "t=1,v1=ab"):
        res = client.post("/crm/v1/signals", content=raw,
                          headers={"Content-Type": "application/json", "X-Connector-Signature": header})
        assert res.status_code == 401


def test_huge_or_exotic_numbers_reject_the_line_not_the_batch(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx)
    res = _push_wins(client, hub, [_win("SO-1", price="1E+30"), _win("SO-2", qty="1" * 40), _win("SO-3")])
    assert res.status_code == 200
    assert [r["outcome"] for r in res.json()["results"]] == ["rejected", "rejected", "accepted"]


def test_standing_leaves_out_a_switched_off_hub(client, staff, hub_rx):
    hub = _hub(client, staff, hub_rx)
    _push_standing(client, hub, [{"product_code": "P-1", "bids": 2, "lowest_winning_bid": "1.00",
                                  "highest_winning_bid": "2.00", "units_with_winning_bid": "1.0000"}])
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"active": False})
    assert _standing(client).json()["items"] == []


def test_winner_data_is_wiped_30_days_after_it_was_sent(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    _push_wins(client, hub, [_win()])
    db = hc()
    db.query(HcEventWin).update({"sent_at": datetime.now(timezone.utc) - timedelta(days=31)})
    db.commit()
    events_service.send_due_wins(db)
    assert db.query(HcEventWin).one().winner_encrypted == ""
    db.close()
    # the hub sending the same win again stores it again (and the CRM answers unchanged)
    assert _push_wins(client, hub, [_win()]).json()["results"][0]["outcome"] == "accepted"


def test_one_tenant_failing_its_read_does_not_fail_the_signal_for_the_rest(client, staff, crm, hub_rx, hc):
    _hub(client, staff, hub_rx, sendEvents=True)
    db = hc()
    other = make_tenant(db, "tenant-ev-c", "ev-c")
    from app.services.app_store_service import AppStoreService

    AppStoreService(db).install(other.id, "hub_connector")
    db.add(Connection(tenant_id=other.id, provider=crm_feed.PROVIDER_KEY, type=crm_feed.CONNECTION_TYPE, name="CRM",
                      config_json={"baseUrl": "https://other-crm.example.test", "company": COMPANY},
                      credentials_json=encrypt_secret({"apiKey": CRM_KEY, "signingSecret": CRM_SECRET})))
    db.add(HcHub(tenant_id=other.id, name="C hub", code="c-hub", callback_url=HUB_URL,
                 secret_encrypted=encrypt_secret({"secret": "c"}), send_events=True))
    db.commit()
    db.close()
    original = crm.handle

    def handle(request):
        if request.url.host == "other-crm.example.test":
            return httpx.Response(500, json={})
        return original(request)

    crm.handle = handle
    res = _signal(client)
    assert res.status_code == 200 and res.json()["queued"] == 1


def test_a_free_text_skip_reason_from_the_crm_is_never_stored(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(200, json={"v": 1, "results": [
        {"order_ref": "SO-1", "outcome": "skipped", "status": "won", "reason": f"phone {PHONE} is blocked"}]})
    _push_wins(client, hub, [_win()])
    row = client.get(f"/hub-connector/hubs/{hub['id']}/wins", headers=staff).json()["data"][0]
    assert row["lastError"] == "The CRM skipped it."


def test_a_second_sender_with_a_stale_read_never_posts_a_win_in_flight(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx)
    _push_wins(client, hub, [_win()])
    client.patch(f"/hub-connector/hubs/{hub['id']}", headers=staff, json={"sendWins": True})
    db1, db2 = hc(), hc()
    a, b = db1.query(HcEventWin).one(), db2.query(HcEventWin).one()
    inner = []

    def first_send(body):
        crm.wins_responder = None
        events_service.send_wins(db2, [b])  # stale read, while the first send is out
        inner.append(len(crm.wins_posts()))
        return httpx.Response(503, json={})

    crm.wins_responder = first_send
    events_service.send_wins(db1, [a])
    assert inner == [1]  # the second sender posted nothing
    db1.close()
    db2.close()


# ── till lines (the shape of ecohub-backend PR 514's outbox; values invented) ─
def _till(order_ref="TILL-77", product="P-1", **extra) -> dict:
    return _win(order_ref, product_code=product, status="paid", paid_at="2026-12-10T12:01:00+08:00",
                channel="counter", payment_method="cash", payment_reference="REF-0001", walk_in=True, **extra)


def test_two_lines_under_one_order_ref_are_two_rows_and_two_crm_lines(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    res = _push_wins(client, hub, [_till(product="P-1"), _till(product="P-2", qty="2")])
    assert [r["outcome"] for r in res.json()["results"]] == ["accepted", "accepted"]
    db = hc()
    assert sorted((w.product_code, w.send_status) for w in db.query(HcEventWin).all()) == [
        ("P-1", "SENT"), ("P-2", "SENT")]
    db.close()
    sent = json.loads(crm.wins_posts()[0].content)["wins"]
    assert [(w["order_ref"], w["product_code"], w["channel"]) for w in sent] == [
        ("TILL-77", "P-1", "counter"), ("TILL-77", "P-2", "counter")]
    assert all(not {"payment_method", "payment_reference", "walk_in"} & set(w) for w in sent)
    again = _push_wins(client, hub, [_till(product="P-1")])
    assert again.json()["results"][0]["outcome"] == "unchanged"


def test_a_walk_in_with_a_null_phone_is_accepted_and_sent_without_one(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    res = _push_wins(client, hub, [_till(winner_phone=None)])
    assert res.json()["results"][0]["outcome"] == "accepted"
    assert json.loads(crm.wins_posts()[0].content)["wins"][0]["winner_phone"] is None


def test_a_void_reaches_the_crm_as_cancelled(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    _push_wins(client, hub, [_till()])
    res = _push_wins(client, hub, [_win("TILL-77", status="cancelled", channel="counter")])
    assert res.json()["results"][0]["outcome"] == "accepted"
    assert json.loads(crm.wins_posts()[1].content)["wins"][0]["status"] == "cancelled"
    row = client.get(f"/hub-connector/hubs/{hub['id']}/wins?status=cancelled", headers=staff).json()["data"]
    assert [(r["status"], r["channel"]) for r in row] == [("cancelled", "counter")]


def test_a_bid_win_is_unchanged_without_a_channel(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    _push_wins(client, hub, [_win()])
    line = json.loads(crm.wins_posts()[0].content)["wins"][0]
    assert "channel" not in line and line["winner_phone"] == PHONE


def test_a_ref_used_by_another_event_is_rejected_for_a_new_product_too(client, staff, crm, hub_rx):
    hub = _hub(client, staff, hub_rx)
    _push_wins(client, hub, [_till(product="P-1")])
    res = client.post("/api/v1/hub-connector/events/EV-OTHER/wins", headers=hub["key"],
                      json={"v": 1, "wins": [_till(product="P-2")]})
    assert res.json()["results"][0]["outcome"] == "rejected"


def test_crm_answers_match_by_product_code_when_given_else_by_position(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    crm.wins_responder = lambda body: httpx.Response(200, json={"v": 1, "results": [
        {"order_ref": "TILL-77", "product_code": "P-2", "outcome": "skipped", "reason": "event_not_ended"},
        {"order_ref": "TILL-77", "product_code": "P-1", "outcome": "created", "reason": None}]})
    _push_wins(client, hub, [_till(product="P-1"), _till(product="P-2")])
    db = hc()
    by = {w.product_code: w.send_status for w in db.query(HcEventWin).all()}
    assert by == {"P-1": "SENT", "P-2": "FAILED"}
    db.close()
    crm.wins_responder = lambda body: httpx.Response(200, json={"v": 1, "results": [
        {"order_ref": "TILL-88", "outcome": "created", "reason": None},
        {"order_ref": "TILL-88", "outcome": "skipped", "reason": "event_not_ended"}]})
    _push_wins(client, hub, [_till("TILL-88", "P-1"), _till("TILL-88", "P-2")])
    db = hc()
    by = {w.product_code: w.send_status for w in db.query(HcEventWin).filter(HcEventWin.order_ref == "TILL-88")}
    assert by == {"P-1": "SENT", "P-2": "FAILED"}
    db.close()


def test_a_backfilled_bidding_row_re_pushed_without_a_channel_is_unchanged(client, staff, crm, hub_rx, hc):
    hub = _hub(client, staff, hub_rx, sendWins=True)
    _push_wins(client, hub, [_win()])
    db = hc()
    db.query(HcEventWin).update({"channel": "bidding"})  # what migration 0006 does to old rows
    db.commit()
    db.close()
    assert _push_wins(client, hub, [_win()]).json()["results"][0]["outcome"] == "unchanged"
    assert len(crm.wins_posts()) == 1
