"""EVENTS-E2-SS - pass an event to EcoHub (Shared Service half), connector v1.

Every outbound call goes to a FAKE receiver (``httpx.MockTransport`` installed
on ``relay_service.TRANSPORT``); nothing reaches a real CRM or EcoHub. All
codes, names and phones here are invented.
"""
import json
import logging
import time
from typing import Callable, Dict, List, Optional

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.models.tenant import Tenant
from app.secrets import encrypt_secret
from app.services.app_store_service import AppStoreService
from modules.events_relay import signing
from modules.events_relay.models import EvDelivery, EvWin
from modules.events_relay.services import relay_service
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

CRM_BASE = "https://crm.example.test"
ECOHUB_URL = "https://ecohub.example.test/hooks/events"
CRM_SECRET = "crm-install-secret-for-tests"
READ_KEY = "read-key-test"
WINS_KEY = "wins-key-test"
COMPANY = "SRT"
EVENT = "EV-0004"
SIGNAL_ID = "evt_" + "a" * 32
PHONE = "+00 0000 1111"  # invented
NAME = "Test Winner One"  # invented


# ── fakes ─────────────────────────────────────────────────────────────────────
class FakeNet:
    """The fake CRM + fake EcoHub. Records every request; answers per route."""

    def __init__(self) -> None:
        self.requests: List[httpx.Request] = []
        self.ecohub_status = 200
        self.crm_read_status = 200
        self.wins_responder: Optional[Callable[[dict], httpx.Response]] = None

    def event_body(self, code: str = EVENT) -> dict:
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
        url = str(request.url)
        if url.startswith(ECOHUB_URL):
            return httpx.Response(self.ecohub_status, json={"ok": True})
        if url.startswith(CRM_BASE) and url.endswith("/wins"):
            body = json.loads(request.content)
            if self.wins_responder:
                return self.wins_responder(body)
            return httpx.Response(200, json={"v": 1, "results": [
                {"order_ref": w["order_ref"], "outcome": "created", "status": w["status"], "reason": None}
                for w in body["wins"]]})
        if url.startswith(CRM_BASE):
            if self.crm_read_status != 200:
                return httpx.Response(self.crm_read_status, json={"code": "event_not_found"})
            code = url.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.event_body(code))
        return httpx.Response(599)

    def to(self, prefix: str) -> List[httpx.Request]:
        return [r for r in self.requests if str(r.url).startswith(prefix)]


@pytest.fixture
def net(monkeypatch):
    fake = FakeNet()
    monkeypatch.setattr(relay_service, "TRANSPORT", httpx.MockTransport(fake.handle))
    return fake


@pytest.fixture
def setup(session_factory):
    db = session_factory()
    AppStoreService(db).install(DEFAULT_TENANT_ID, "events_relay")
    _crm_connection(db, DEFAULT_TENANT_ID)
    db.commit()
    db.close()
    return session_factory


def _crm_connection(db, tenant_id, secret=CRM_SECRET):
    db.add(Connection(
        tenant_id=tenant_id, provider="crm_events", type="events_crm", name="CRM",
        config_json={"baseUrl": CRM_BASE},
        credentials_json=encrypt_secret({"signingSecret": secret, "readKey": READ_KEY, "winsKey": WINS_KEY}),
    ))


@pytest.fixture
def admin(client, setup):
    res = client.post("/auth/login", json={"email": ACTIVE_EMAIL, "password": ACTIVE_PASSWORD})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _link(client, admin, *, on_ecohub=False, on_crm=False, company=COMPANY) -> Dict:
    res = client.post("/events-relay/companies", headers=admin,
                      json={"companyCode": company.lower(), "ecohubUrl": ECOHUB_URL})
    assert res.status_code == 201, res.text
    created = res.json()
    if on_ecohub or on_crm:
        res = client.patch(f"/events-relay/companies/{created['item']['id']}", headers=admin,
                           json={"sendToEcohub": on_ecohub, "sendWinsToCrm": on_crm})
        assert res.status_code == 200, res.text
    return created


def _signal(client, *, secret=CRM_SECRET, signal_id=SIGNAL_ID, t=None, body=None):
    payload = body if body is not None else {
        "v": 1, "id": signal_id, "type": "event.changed", "created_at": "2026-12-04T10:00:00+08:00",
        "data": {"company": COMPANY, "code": EVENT},
    }
    raw = json.dumps(payload).encode()
    return client.post("/crm/v1/signals", content=raw, headers={
        "Content-Type": "application/json", "Idempotency-Key": signal_id,
        signing.HEADER: signing.header_value(secret, raw, t=t)})


def _ecohub_call(client, method, map_id, suffix, secret, payload):
    raw = json.dumps(payload).encode()
    return client.request(method, f"/ecohub/v1/companies/{map_id}/events/{EVENT}/{suffix}", content=raw,
                          headers={"Content-Type": "application/json",
                                   signing.HEADER: signing.header_value(secret, raw)})


def _win(order_ref="SO-1", status="won", **extra):
    line = {"order_ref": order_ref, "product_code": "P-1", "qty": "1", "price": "130",
            "winner_name": NAME, "winner_phone": PHONE, "status": status,
            "won_at": "2026-12-10T12:00:00+08:00"}
    line.update(extra)
    return line


# ── signing ───────────────────────────────────────────────────────────────────
def test_signature_scheme_matches_contract():
    raw = b'{"v":1}'
    header = signing.header_value("s", raw, t=1700000000)
    assert header.startswith("t=1700000000,v1=")
    assert signing.verify("s", header, raw, now=1700000000)
    assert not signing.verify("s", header, raw + b" ", now=1700000000)  # body bound
    assert not signing.verify("other", header, raw, now=1700000000)  # secret bound
    assert not signing.verify("s", header, raw, now=1700000000 + 301)  # 300 s window
    assert not signing.verify("s", None, raw)
    assert not signing.verify("s", "garbage", raw)


# ── S1: signal ────────────────────────────────────────────────────────────────
def test_signal_with_switch_off_is_held_and_nothing_is_sent(client, admin, net):
    _link(client, admin)  # both switches OFF by default
    res = _signal(client)
    assert res.status_code == 503
    assert res.json()["code"] == "relay_switched_off"
    assert net.requests == []  # not even the CRM read


def test_signal_switch_on_reads_event_and_delivers_signed_to_ecohub(client, admin, net):
    created = _link(client, admin, on_ecohub=True)
    res = _signal(client)
    assert res.status_code == 200, res.text
    reads = net.to(CRM_BASE)
    assert len(reads) == 1
    assert reads[0].url.path == f"/api/v1/external/connector/v1/events/{COMPANY}/{EVENT}"
    assert reads[0].headers["X-API-Key"] == READ_KEY
    posts = net.to(ECOHUB_URL)
    assert len(posts) == 1
    sent = json.loads(posts[0].content)
    assert sent["v"] == 1 and sent["id"] == SIGNAL_ID and sent["type"] == "event.changed"
    assert sent["data"]["company"] == COMPANY and sent["data"]["code"] == EVENT
    assert sent["data"]["event"]["rules"]["pay_where"] == "offline"
    assert signing.verify(created["ecohubSecret"], posts[0].headers[signing.HEADER], posts[0].content)


def test_signal_bad_signature_is_401_and_records_nothing(client, admin, net, setup):
    _link(client, admin, on_ecohub=True)
    assert _signal(client, secret="wrong").status_code == 401
    assert _signal(client, t=int(time.time()) - 600).status_code == 401  # stale
    raw = b'{"v":1}'
    res = client.post("/crm/v1/signals", content=raw)  # no header
    assert res.status_code in (401, 422)
    db = setup()
    assert db.query(EvDelivery).count() == 0
    db.close()
    assert net.requests == []


def test_signal_for_unmapped_company_is_401(client, admin, net):
    assert _signal(client).status_code == 401
    assert net.requests == []


def test_signal_is_deduped_on_id(client, admin, net):
    _link(client, admin, on_ecohub=True)
    assert _signal(client).status_code == 200
    assert _signal(client).status_code == 200
    assert len(net.to(ECOHUB_URL)) == 1


def test_signal_ecohub_down_is_502_then_send_now_delivers(client, admin, net, setup):
    _link(client, admin, on_ecohub=True)
    net.ecohub_status = 500
    res = _signal(client)
    assert res.status_code == 502
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert rows[0]["status"] == "FAILED" and "EcoHub refused" in rows[0]["lastError"]
    net.ecohub_status = 200
    res = client.post("/events-relay/deliveries/send", headers=admin, json={"ids": [rows[0]["id"]]})
    assert res.json() == {"done": 1, "skipped": 0, "failed": 0}
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert rows[0]["status"] == "SENT" and rows[0]["attempts"] == 2


def test_signal_crm_read_failure_is_recorded_not_forwarded(client, admin, net):
    _link(client, admin, on_ecohub=True)
    net.crm_read_status = 404
    assert _signal(client).status_code == 502
    assert net.to(ECOHUB_URL) == []
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert "event_not_found" in rows[0]["lastError"]


def test_send_now_skips_while_switch_off(client, admin, net):
    _link(client, admin)
    _signal(client)
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert rows[0]["status"] == "HELD"
    res = client.post("/events-relay/deliveries/send", headers=admin, json={"ids": [rows[0]["id"]]})
    assert res.json() == {"done": 0, "skipped": 1, "failed": 0}
    assert net.requests == []


def test_signal_reaches_every_mapped_tenant_but_only_with_its_own_secret(client, admin, net, setup):
    _link(client, admin, on_ecohub=True)
    db = setup()
    default = db.query(Tenant).filter(Tenant.id == DEFAULT_TENANT_ID).one()
    other = Tenant(name="Other", slug="other-events", status_id=default.status_id)
    db.add(other)
    db.flush()
    AppStoreService(db).install(other.id, "events_relay")
    _crm_connection(db, other.id, secret="a-different-crm-install")
    from modules.events_relay.services.company_map_service import CompanyMapService

    CompanyMapService(db).create(other.id, COMPANY, ECOHUB_URL)
    db.commit()
    other_id = other.id
    db.close()
    assert _signal(client).status_code == 200
    db = setup()
    tenants = {d.tenant_id for d in db.query(EvDelivery).all()}
    db.close()
    assert tenants == {DEFAULT_TENANT_ID}  # the other install's secret did not verify
    assert other_id not in tenants


# ── S2: standing ──────────────────────────────────────────────────────────────
def _standing(client, company=COMPANY, code=EVENT, secret=CRM_SECRET):
    path = f"/crm/v1/events/{company}/{code}/standing"
    return client.get(path, headers={signing.HEADER: signing.header_value(secret, path.encode())})


def test_standing_never_carries_bidder_identity(client, admin, net):
    created = _link(client, admin)
    res = _ecohub_call(client, "PUT", created["item"]["id"], "standing", created["ecohubSecret"], {
        "v": 1, "as_of": "2026-12-10T11:00:00+08:00",
        "items": [{"product_code": "P-1", "bids": 7, "lowest_winning_bid": "130.00",
                   "highest_winning_bid": "150", "units_with_winning_bid": "3",
                   "bidder_name": NAME, "bidder_phone": PHONE, "leaders": [{"name": NAME}]}],
    })
    assert res.status_code == 200, res.text
    res = _standing(client)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["v"] == 1 and body["company"] == COMPANY and body["code"] == EVENT
    assert body["as_of"].endswith("Z")
    assert body["items"] == [{"product_code": "P-1", "bids": 7, "lowest_winning_bid": "130.00",
                              "highest_winning_bid": "150.00", "units_with_winning_bid": "3.0000"}]
    assert NAME not in res.text and PHONE not in res.text
    assert net.requests == []  # a standing read sends nothing anywhere


def test_standing_before_any_push_is_empty(client, admin):
    _link(client, admin)
    body = _standing(client).json()
    assert body["items"] == [] and body["as_of"] is None


def test_standing_signature_is_bound_to_the_path(client, admin):
    _link(client, admin)
    path = f"/crm/v1/events/{COMPANY}/OTHER/standing"
    res = client.get(f"/crm/v1/events/{COMPANY}/{EVENT}/standing",
                     headers={signing.HEADER: signing.header_value(CRM_SECRET, path.encode())})
    assert res.status_code == 401
    assert _standing(client, secret="wrong").status_code == 401


def test_ecohub_push_with_wrong_secret_is_401(client, admin):
    created = _link(client, admin)
    res = _ecohub_call(client, "PUT", created["item"]["id"], "standing", "wrong",
                       {"v": 1, "as_of": "2026-12-10T11:00:00+08:00", "items": []})
    assert res.status_code == 401
    res = _ecohub_call(client, "PUT", "no-such-map", "standing", created["ecohubSecret"],
                       {"v": 1, "as_of": "2026-12-10T11:00:00+08:00", "items": []})
    assert res.status_code == 401


# ── wins ──────────────────────────────────────────────────────────────────────
def test_win_is_stored_encrypted_and_held_while_switch_off(client, admin, net, setup):
    created = _link(client, admin)
    res = _ecohub_call(client, "POST", created["item"]["id"], "wins", created["ecohubSecret"],
                       {"v": 1, "wins": [_win()]})
    assert res.status_code == 200, res.text
    assert res.json()["results"][0]["outcome"] == "accepted"
    assert net.requests == []
    db = setup()
    win = db.query(EvWin).one()
    assert PHONE not in win.winner_enc and NAME not in win.winner_enc
    assert win.qty == "1.0000" and win.price == "130.00"
    assert db.query(EvDelivery).one().status == "HELD"
    db.close()


def test_win_forwarded_to_crm_with_wins_key_in_contract_shape(client, admin, net):
    created = _link(client, admin, on_crm=True)
    res = _ecohub_call(client, "POST", created["item"]["id"], "wins", created["ecohubSecret"],
                       {"v": 1, "wins": [_win()]})
    assert res.status_code == 200
    posts = [r for r in net.to(CRM_BASE) if r.url.path.endswith("/wins")]
    assert len(posts) == 1
    assert posts[0].url.path == f"/api/v1/external/connector/v1/events/{COMPANY}/{EVENT}/wins"
    assert posts[0].headers["X-API-Key"] == WINS_KEY
    body = json.loads(posts[0].content)
    assert body == {"v": 1, "wins": [{
        "order_ref": "SO-1", "product_code": "P-1", "qty": "1.0000", "price": "130.00",
        "winner_name": NAME, "winner_phone": PHONE, "status": "won",
        "won_at": "2026-12-10T12:00:00+08:00", "paid_at": None, "lapsed_at": None}]}
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert rows[0]["status"] == "SENT" and rows[0]["orderRef"] == "SO-1"


def test_win_resend_same_state_is_unchanged_and_status_change_resends(client, admin, net):
    created = _link(client, admin, on_crm=True)
    send = lambda w: _ecohub_call(client, "POST", created["item"]["id"], "wins",  # noqa: E731
                                  created["ecohubSecret"], {"v": 1, "wins": [w]})
    send(_win())
    assert send(_win()).json()["results"][0]["outcome"] == "unchanged"
    assert len([r for r in net.requests if r.url.path.endswith("/wins")]) == 1
    res = send(_win(status="lapsed", lapsed_at="2026-12-13T12:00:00+08:00"))
    assert res.json()["results"][0]["outcome"] == "accepted"
    posts = [r for r in net.requests if r.url.path.endswith("/wins")]
    assert len(posts) == 2
    assert json.loads(posts[1].content)["wins"][0]["status"] == "lapsed"


def test_one_bad_win_line_never_fails_the_batch(client, admin, net):
    created = _link(client, admin, on_crm=True)
    res = _ecohub_call(client, "POST", created["item"]["id"], "wins", created["ecohubSecret"], {
        "v": 1, "wins": [_win("SO-1"), _win("SO-2", qty="1.00001"), _win("SO-3", status="paid")]})
    assert res.status_code == 200
    results = res.json()["results"]
    assert [r["outcome"] for r in results] == ["accepted", "rejected", "rejected"]
    assert "paid_at" in results[2]["reason"]
    assert PHONE not in res.text and NAME not in res.text
    posts = [r for r in net.requests if r.url.path.endswith("/wins")]
    assert [w["order_ref"] for w in json.loads(posts[0].content)["wins"]] == ["SO-1"]


def test_wins_are_chunked_at_200_per_call(client, admin, net):
    created = _link(client, admin)
    for start in (0, 150):
        wins = [_win(f"SO-{i}") for i in range(start, start + 150)]
        assert _ecohub_call(client, "POST", created["item"]["id"], "wins",
                            created["ecohubSecret"], {"v": 1, "wins": wins}).status_code == 200
    client.patch(f"/events-relay/companies/{created['item']['id']}", headers=admin, json={"sendWinsToCrm": True})
    ids = [r["id"] for r in client.get("/events-relay/deliveries?pageSize=200", headers=admin).json()["data"]]
    ids += [r["id"] for r in client.get("/events-relay/deliveries?pageSize=200&page=1", headers=admin).json()["data"]]
    res = client.post("/events-relay/deliveries/send", headers=admin, json={"ids": ids})
    assert res.json() == {"done": 300, "skipped": 0, "failed": 0}
    sizes = [len(json.loads(r.content)["wins"]) for r in net.requests if r.url.path.endswith("/wins")]
    assert sizes == [200, 100]


def test_crm_skip_marks_failed_with_reason_and_never_logs_personal_data(client, admin, net, caplog):
    created = _link(client, admin, on_crm=True)
    net.wins_responder = lambda body: httpx.Response(200, json={"v": 1, "results": [
        {"order_ref": "SO-1", "outcome": "skipped", "status": "paid", "reason": "paid to won not allowed"}]})
    with caplog.at_level(logging.DEBUG):
        _ecohub_call(client, "POST", created["item"]["id"], "wins", created["ecohubSecret"],
                     {"v": 1, "wins": [_win()]})
    rows = client.get("/events-relay/deliveries", headers=admin).json()["data"]
    assert rows[0]["status"] == "FAILED" and "skipped" in rows[0]["lastError"]
    assert PHONE not in caplog.text and NAME not in caplog.text
    listing = client.get("/events-relay/deliveries", headers=admin).text
    assert PHONE not in listing and NAME not in listing


def test_crm_wins_429_is_failed_and_retryable(client, admin, net):
    created = _link(client, admin, on_crm=True)
    net.wins_responder = lambda body: httpx.Response(429, json={"code": "rate_limited"})
    _ecohub_call(client, "POST", created["item"]["id"], "wins", created["ecohubSecret"],
                 {"v": 1, "wins": [_win()]})
    row = client.get("/events-relay/deliveries", headers=admin).json()["data"][0]
    assert row["status"] == "FAILED" and "busy" in row["lastError"]
    net.wins_responder = None
    res = client.post("/events-relay/deliveries/send", headers=admin, json={"ids": [row["id"]]})
    assert res.json()["done"] == 1


# ── admin ─────────────────────────────────────────────────────────────────────
def test_company_link_defaults_off_secret_shown_once_and_unique(client, admin):
    created = _link(client, admin)
    item = created["item"]
    assert item["companyCode"] == COMPANY
    assert item["sendToEcohub"] is False and item["sendWinsToCrm"] is False
    assert created["ecohubSecret"].startswith("fxev_")
    listing = client.get("/events-relay/companies", headers=admin)
    assert created["ecohubSecret"] not in listing.text
    res = client.post("/events-relay/companies", headers=admin, json={"companyCode": "srt"})
    assert res.status_code == 409


def test_company_link_rejects_internal_ecohub_address(client, admin):
    res = client.post("/events-relay/companies", headers=admin,
                      json={"companyCode": "X1", "ecohubUrl": "https://127.0.0.1/hook"})
    assert res.status_code == 422
    res = client.post("/events-relay/companies", headers=admin,
                      json={"companyCode": "X2", "ecohubUrl": "http://ecohub.example.test/hook"})
    assert res.status_code == 422


def test_company_link_shows_missing_crm_connection(client, admin, setup):
    db = setup()
    db.query(Connection).filter(Connection.provider == "crm_events").delete()
    db.commit()
    db.close()
    item = _link(client, admin)["item"]
    assert any("Integrations" in p for p in item["problems"])


def test_bulk_delete_removes_links_and_their_rows(client, admin, net, setup):
    a = _link(client, admin)
    b = _link(client, admin, company="MOC")
    _ecohub_call(client, "POST", a["item"]["id"], "wins", a["ecohubSecret"], {"v": 1, "wins": [_win()]})
    res = client.post("/events-relay/companies/bulk-delete", headers=admin,
                      json={"ids": [a["item"]["id"], b["item"]["id"], "missing"]})
    assert res.json() == {"done": 2, "skipped": 1, "failed": 0}
    db = setup()
    assert db.query(EvWin).count() == 0 and db.query(EvDelivery).count() == 0
    db.close()


def test_admin_routes_are_permission_gated(client, setup):
    assert client.get("/events-relay/companies").status_code == 401


def test_rotate_secret_invalidates_the_old_one(client, admin):
    created = _link(client, admin)
    res = client.post(f"/events-relay/companies/{created['item']['id']}/rotate-secret", headers=admin)
    new = res.json()["ecohubSecret"]
    assert new != created["ecohubSecret"]
    payload = {"v": 1, "as_of": "2026-12-10T11:00:00+08:00", "items": []}
    assert _ecohub_call(client, "PUT", created["item"]["id"], "standing", created["ecohubSecret"],
                        payload).status_code == 401
    assert _ecohub_call(client, "PUT", created["item"]["id"], "standing", new, payload).status_code == 200


def test_module_not_installed_refuses_signals(client, admin, net, setup):
    _link(client, admin, on_ecohub=True)
    db = setup()
    AppStoreService(db).deactivate(DEFAULT_TENANT_ID, "events_relay")
    db.close()
    assert _signal(client).status_code == 401
    assert net.requests == []
