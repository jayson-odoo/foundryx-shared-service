"""Delivered leads and "send again" on the gateway
(documentation/plans/lead-capture/delivered-leads-acceptance-criteria.md). Fake data only."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.models import DEFAULT_TENANT_ID
from app.secrets import encrypt_secret
from app.services.app_store_service import AppStoreService
from modules.lead_capture.models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCESS,
    LcApiAudit,
    LcDelivery,
    LcLead,
    LcSource,
    LcSourceEvent,
    LcWebhookEndpoint,
)
from modules.lead_capture.services import delivery_service, key_service
from tests.meetings_helpers import make_tenant
from tests.test_lead_capture_prototype import (  # noqa: F401 - pytest fixtures
    TENANT_B,
    _fake_realtime,
    lc,
    posts,
)

ROUTE = "/api/v1/lead-capture/delivered-leads"
DAY = datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)
SECRETS = ("ana@example.com", "+60120000001", "Ana Example")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Shop:
    """One company: its leads key, sources, receivers and leads."""

    def __init__(self, factory, tenant: str) -> None:
        self.factory, self.tenant, self.n = factory, tenant, 0
        _row, key = self.run(lambda db: key_service.issue(db, tenant, name="CRM", created_by=None, scope="leads"))
        self.headers = {"Authorization": f"Bearer {key}"}
        self.facebook = self.source("facebook", "Example Page")
        self.google = self.source("google", "Example Ads")

    def run(self, work):
        db = self.factory()
        try:
            out = work(db)
            db.commit()
            return out
        finally:
            db.close()

    def _add(self, row) -> str:
        def work(db):
            db.add(row)
            db.flush()
            return row.id

        return self.run(work)

    def source(self, platform: str, name: str) -> str:
        return self._add(
            LcSource(tenant_id=self.tenant, platform=platform, name=name, status="LIVE", account_ref=f"{self.tenant}-{platform}")
        )

    def receiver(self, *, active: bool = True, events=("lead.created",)) -> str:
        self.n += 1
        return self._add(
            LcWebhookEndpoint(
                tenant_id=self.tenant, url=f"https://crm{self.n}.example.com/leads", events_json=list(events),
                secret_encrypted=encrypt_secret({"secret": "whsec_test"}), active=active,
            )
        )

    def lead(self, source: str = "", *, at: datetime = DAY, platform: str = "", **values) -> str:
        self.n += 1
        source = source or self.facebook
        return self._add(
            LcLead(
                tenant_id=self.tenant, source_id=source, platform=platform or ("google" if source == self.google else "facebook"),
                platform_lead_id=f"p{self.n}", form_id="200", form_name="Brochure", received_at=at,
                fields_encrypted=encrypt_secret({"fields": {"name": SECRETS[2], "email": SECRETS[0]}, "answers": []}),
                email=SECRETS[0], phone_e164=SECRETS[1], **values,
            )
        )

    def delivery(self, lead: str, receiver: str, status: str, **values) -> str:
        return self._add(
            LcDelivery(
                tenant_id=self.tenant, endpoint_id=receiver, lead_id=lead, event="lead.created", status=status,
                body_encrypted=encrypt_secret({"body": json.dumps({"id": "evt-1", "data": {"id": lead}})}), **values,
            )
        )

    def deliveries(self, lead: str) -> dict:
        rows = self.run(
            lambda db: [(r.endpoint_id, r.id, r.status, r.attempt) for r in db.query(LcDelivery).filter(LcDelivery.lead_id == lead)]
        )
        return {endpoint: rest for endpoint, *rest in rows}


@pytest.fixture
def shop(lc):  # noqa: F811
    return Shop(lc, DEFAULT_TENANT_ID)


@pytest.fixture
def other(lc):  # noqa: F811
    db = lc()
    try:
        make_tenant(db, TENANT_B, "Other company")
        AppStoreService(db).install(TENANT_B, "lead_capture")
        db.commit()
    finally:
        db.close()
    return Shop(lc, TENANT_B)


@pytest.fixture
def held(monkeypatch):
    """The worker has not run yet: what was queued stays queued."""
    queued = []
    monkeypatch.setattr(delivery_service, "enqueue", queued.extend)
    return queued


def _list(client, shop, **params):
    res = client.get(ROUTE, headers=shop.headers, params=params)
    assert res.status_code == 200, res.text
    return res.json()


def _ids(client, shop, **params):
    return [r["id"] for r in _list(client, shop, **params)["data"]]


def _again(client, shop, lead: str, status: int = 200):
    res = client.post(f"{ROUTE}/{lead}/send-again", headers=shop.headers)
    assert res.status_code == status, res.text
    return res.json()


# -- the list ------------------------------------------------------------------


def test_the_list_holds_only_the_calling_company(client, shop, other):
    mine = shop.lead()
    shop.delivery(mine, shop.receiver(), DELIVERY_SUCCESS)
    theirs = other.lead()
    other.delivery(theirs, other.receiver(), DELIVERY_FAILED)
    # A planted row of the other company on my lead changes nothing here.
    other.delivery(mine, other.receiver(), DELIVERY_FAILED)

    body = _list(client, shop, tenantId=TENANT_B, tenant_id=TENANT_B)
    assert (body["total"], [r["id"] for r in body["data"]]) == (1, [mine])
    assert body["data"][0]["deliveryStatus"] == "SUCCESS"
    assert _ids(client, shop, source=other.facebook) == []
    assert _ids(client, other) == [theirs]


def test_a_key_is_needed_and_a_leads_key_is_enough(client, shop):
    assert client.get(ROUTE).status_code == 401
    assert client.post(f"{ROUTE}/x/send-again").status_code == 401
    assert _list(client, shop) == {"data": [], "total": 0}


def test_an_item_says_what_the_lead_is_and_how_it_was_sent(client, shop):
    lead = shop.lead()
    sent = _now() - timedelta(hours=1)
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED, last_attempt_at=sent, last_error="HTTP 500", last_code=500, attempt=7)
    [row] = _list(client, shop)["data"]
    assert row.pop("lastAttemptAt")[:16] == sent.isoformat()[:16]
    assert row == {
        "id": lead, "sourceId": shop.facebook, "sourceName": "Example Page", "platform": "facebook", "formId": "200",
        "formName": "Brochure", "name": SECRETS[2], "email": SECRETS[0], "phone": SECRETS[1], "isTest": False,
        "duplicateOf": None, "receivedAt": "2026-12-20T03:00:00Z", "deliveryStatus": "FAILED", "lastError": "HTTP 500",
        "canSendAgain": True,
    }


def test_filters_by_channel_source_and_test_lead(client, shop):
    fb, ads = shop.lead(), shop.lead(shop.google)
    test = shop.lead(is_test=True)
    assert _ids(client, shop, platform="google") == [ads]
    assert set(_ids(client, shop, platform=["google", "facebook"])) == {fb, ads, test}
    assert _ids(client, shop, source=shop.google) == [ads]
    assert _ids(client, shop, source=shop.google, platform="facebook") == []
    assert _ids(client, shop, platform="google_forms") == []
    assert _ids(client, shop, isTest="true") == [test]
    assert _ids(client, shop, search="example ads") == [ads]


def test_filters_by_received_time(client, shop):
    early, late = shop.lead(at=DAY), shop.lead(at=DAY + timedelta(days=2))
    assert _ids(client, shop, receivedFrom="2026-12-21") == [late]
    assert _ids(client, shop, receivedTo="2026-12-20") == [early]  # the whole last day
    assert _ids(client, shop, receivedFrom="2026-12-20T03:00:01Z", receivedTo="2026-12-22T04:00:00Z") == [late]


@pytest.mark.parametrize(
    "params",
    [
        {"receivedFrom": "soon"}, {"receivedTo": "9999-12-31"}, {"receivedFrom": "0001-01-01T00:00:00+14:00"},
        {"status": "LOST"}, {"sort": "secret"}, {"order": "up"}, {"page": -1}, {"pageSize": 201}, {"pageSize": 0},
        {"page": 10**18},
    ],
)
def test_a_wrong_question_is_refused(client, shop, params):
    res = client.get(ROUTE, headers=shop.headers, params=params)
    assert res.status_code == 422, res.text
    assert res.json()["error"]["code"] in ("invalid_date", "invalid_request")


def test_the_state_filter_the_sort_and_the_shown_state_agree(client, shop):
    a, b, gone = shop.receiver(), shop.receiver(), shop.receiver(active=False)
    want = {}
    want[shop.lead()] = "NONE"
    for state, pairs in (
        ("SUCCESS", [(a, DELIVERY_SUCCESS), (b, DELIVERY_SUCCESS)]),
        ("PENDING", [(a, DELIVERY_SUCCESS), (b, DELIVERY_PENDING)]),
        ("FAILED", [(a, DELIVERY_FAILED), (b, DELIVERY_PENDING)]),
        ("SUCCESS", [(a, DELIVERY_SUCCESS), (gone, DELIVERY_FAILED)]),  # that receiver is no longer in use
        ("FAILED", [(gone, DELIVERY_FAILED)]),
    ):
        lead = shop.lead()
        want[lead] = state
        for receiver, status in pairs:
            shop.delivery(lead, receiver, status)
    shown = {r["id"]: r["deliveryStatus"] for r in _list(client, shop)["data"]}
    assert shown == want
    for state in ("NONE", "SUCCESS", "PENDING", "FAILED"):
        assert set(_ids(client, shop, status=state)) == {lead for lead, s in want.items() if s == state}
    assert len(_ids(client, shop, status=["NONE", "FAILED"])) == 3
    order = [r["deliveryStatus"] for r in _list(client, shop, sort="deliveryStatus", order="desc")["data"]]
    assert order == ["FAILED", "FAILED", "PENDING", "SUCCESS", "SUCCESS", "NONE"]


def test_pages_hold_every_lead_once_in_order(client, shop):
    leads = [shop.lead(at=DAY + timedelta(minutes=i // 2)) for i in range(7)]  # pairs share a time
    pages = [_list(client, shop, page=p, pageSize=3, sort="receivedAt", order="asc") for p in range(4)]
    assert [p["total"] for p in pages] == [7] * 4
    seen = [r["id"] for p in pages for r in p["data"]]
    assert len(seen) == 7 and set(seen) == set(leads) and pages[3]["data"] == []
    times = [r["receivedAt"] for p in pages for r in p["data"]]
    assert times == sorted(times)


def test_the_number_of_queries_does_not_grow_with_the_rows(client, shop, session_factory):
    receiver = shop.receiver()
    count = []
    event.listen(session_factory.kw["bind"], "before_cursor_execute", lambda *a: count.append(1))

    def queries() -> int:
        count.clear()
        _list(client, shop, pageSize=50)
        return len(count)

    shop.delivery(shop.lead(), receiver, DELIVERY_SUCCESS)
    queries()
    one = queries()
    for _ in range(12):
        shop.delivery(shop.lead(), receiver, DELIVERY_FAILED)
    assert queries() == one


def test_the_signed_in_list_shows_the_same_state(lc, shop):  # noqa: F811
    from modules.lead_capture.services import staff_list_service

    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_SUCCESS)
    shop.delivery(lead, shop.receiver(active=False), DELIVERY_FAILED)
    untouched = shop.lead()
    page = shop.run(lambda db: staff_list_service.list_leads(db, DEFAULT_TENANT_ID))
    assert {r.id: r.deliveryStatus for r in page.data} == {lead: "SUCCESS", untouched: None}


# -- send again ----------------------------------------------------------------


def test_a_failed_lead_goes_again_only_to_the_receiver_that_missed_it(client, shop, posts):  # noqa: F811
    good, bad = shop.receiver(), shop.receiver()
    lead = shop.lead()
    done = shop.delivery(lead, good, DELIVERY_SUCCESS, attempt=1)
    failed = shop.delivery(lead, bad, DELIVERY_FAILED, attempt=7, last_error="HTTP 500")
    row = _again(client, shop, lead)
    assert [p["headers"]["X-Lead-Capture-Delivery"] for p in posts] == [failed]
    assert json.loads(posts[0]["body"])["data"]["id"] == lead
    assert (row["id"], row["deliveryStatus"], row["lastError"]) == (lead, "SUCCESS", None)
    assert shop.deliveries(lead) == {good: [done, "SUCCESS", 1], bad: [failed, "SUCCESS", 1]}


def test_asking_twice_sends_once(client, shop, posts):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    first = _again(client, shop, lead)
    assert first["canSendAgain"] is False
    assert _again(client, shop, lead) == first
    assert len(posts) == 1


def test_a_lead_on_its_way_is_left_alone(client, shop, held):
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    assert _again(client, shop, lead)["deliveryStatus"] == "PENDING"
    assert _again(client, shop, lead)["deliveryStatus"] == "PENDING"
    assert len(held) == 1
    # An attempt in flight (its claim is a minute ahead) is never doubled.
    flying = shop.lead()
    shop.delivery(flying, shop.receiver(), DELIVERY_PENDING, attempt=1, next_at=_now() + timedelta(seconds=65))
    # The first receiver has not had this lead, so only that one is new.
    _again(client, shop, flying)
    assert sorted(a for _i, _s, a in shop.deliveries(flying).values()) == [0, 1]


def test_a_lead_waiting_hours_for_its_next_try_goes_now(client, shop, posts):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_PENDING, attempt=5, next_at=_now() + timedelta(hours=6))
    assert _list(client, shop)["data"][0]["canSendAgain"] is True
    assert _again(client, shop, lead)["deliveryStatus"] == "SUCCESS"
    assert len(posts) == 1


def test_a_delivered_lead_can_go_again_after_a_minute(client, shop, posts):  # noqa: F811
    lead, receiver = shop.lead(), shop.receiver()
    delivery = shop.delivery(lead, receiver, DELIVERY_SUCCESS, attempt=1, last_attempt_at=_now() - timedelta(minutes=2))
    _again(client, shop, lead)
    assert [p["headers"]["X-Lead-Capture-Delivery"] for p in posts] == [delivery]


def test_a_new_receiver_gets_a_lead_an_old_one_missed(client, shop, posts):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(active=False), DELIVERY_FAILED)
    never = shop.lead()
    shop.receiver(events=("source.updated",))  # does not ask for leads
    receiver = shop.receiver()
    for one in (lead, never):
        assert _again(client, shop, one)["deliveryStatus"] == "SUCCESS"
        assert shop.deliveries(one)[receiver][1] == DELIVERY_SUCCESS
    bodies = [json.loads(p["body"]) for p in posts]
    assert [b["data"]["id"] for b in bodies] == [lead, never]
    assert (bodies[1]["type"], bodies[1]["data"]["fields"]["email"]) == ("lead.created", SECRETS[0])


def test_what_cannot_be_sent_is_refused_and_not_offered(client, shop, other, posts):  # noqa: F811
    theirs = other.lead()
    other.delivery(theirs, other.receiver(), DELIVERY_FAILED)
    for lead in (theirs, "nope"):
        assert _again(client, shop, lead, 404)["error"]["code"] == "lead_not_found"
    lead = shop.lead()
    assert _list(client, shop)["data"][0]["canSendAgain"] is False
    assert _again(client, shop, lead, 409)["error"]["code"] == "no_receiver"
    cleaned = shop.lead(purged_at=_now())
    shop.delivery(cleaned, shop.receiver(), DELIVERY_FAILED)
    row = next(r for r in _list(client, shop)["data"] if r["id"] == cleaned)
    assert row["canSendAgain"] is False and row["name"] is None
    assert _again(client, shop, cleaned, 409)["error"]["code"] == "lead_purged"
    assert posts == [] and other.deliveries(theirs).popitem()[1][1] == DELIVERY_FAILED


def test_sending_again_is_recorded_without_personal_data(client, shop, posts, caplog):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    with caplog.at_level(logging.DEBUG):
        _again(client, shop, lead)
        _again(client, shop, lead)  # sends nothing: no second row
        _list(client, shop, search="ana@example.com")
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.startswith(("modules.", "app.")))
    assert not any(secret in ours for secret in SECRETS)
    history = client.get(f"/api/v1/lead-capture/sources/{shop.facebook}/history", headers=shop.headers).json()["data"]
    assert [(h["action"], h["actor"], h["from"], h["to"]) for h in history] == [
        ("lead_sent_again", {"type": "key", "name": "CRM"}, "FAILED", lead)
    ]
    audits = shop.run(lambda db: [(a.route, a.status_code) for a in db.query(LcApiAudit)])
    assert audits.count(("/delivered-leads/{lead_id}/send-again", 200)) == 2
    assert shop.run(lambda db: db.query(LcSourceEvent).count()) == 1


@pytest.mark.parametrize("path", ["/api/v1/lead-capture/delivered-leads", "/lead-capture/leads"])
def test_the_access_log_never_holds_what_was_searched(caplog, path):
    """A search is often an email or a phone, and the server logs every address (start.sh)."""
    import app.main  # noqa: F401 - the server's own set-up

    log = logging.getLogger("uvicorn.access")
    line = '%s - "%s %s HTTP/%s" %d'
    with caplog.at_level(logging.INFO, logger="uvicorn.access"):
        log.addHandler(caplog.handler)
        try:
            log.info(line, "1.2.3.4:5", "GET", f"{path}?page=0&search=ana%40example.com&sort=email", "1.1", 200)
            log.info(line, "1.2.3.4:5", "GET", "/omnichannel/contacts?search=kept", "1.1", 200)
        finally:
            log.removeHandler(caplog.handler)
    assert "ana%40example.com" not in caplog.text
    assert f"{path}?page=0&search=***&sort=email" in caplog.text
    assert "search=kept" in caplog.text
