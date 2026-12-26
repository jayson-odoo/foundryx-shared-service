"""Delivered leads and "send again" on the gateway
(documentation/plans/lead-capture/delivered-leads-acceptance-criteria.md). Fake data only."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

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


def _again(client, shop, lead: str, status: int = 200, **params):
    res = client.post(f"{ROUTE}/{lead}/send-again", headers=shop.headers, params=params)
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
    assert _ids(client, shop, sourceIds=other.facebook) == []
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
        "canResend": True,
    }


def test_filters_by_channel_source_and_test_lead(client, shop):
    fb, ads = shop.lead(), shop.lead(shop.google)
    test = shop.lead(is_test=True)
    assert _ids(client, shop, platform="google") == [ads]
    assert set(_ids(client, shop, platform=["google", "facebook"])) == {fb, ads, test}
    assert _ids(client, shop, sourceIds=shop.google) == [ads]
    assert _ids(client, shop, sourceIds=shop.google, platform="facebook") == []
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
        ("RETRYING", [(a, DELIVERY_PENDING), (b, "RETRYING")]),
        ("FAILED", [(a, DELIVERY_FAILED), (b, "RETRYING")]),
        ("SUCCESS", [(a, DELIVERY_SUCCESS), (gone, DELIVERY_FAILED)]),  # that receiver is no longer in use
        ("FAILED", [(gone, DELIVERY_FAILED)]),
    ):
        lead = shop.lead()
        want[lead] = state
        for receiver, status in pairs:
            if status == "RETRYING":  # tried, and waiting for its next try
                shop.delivery(lead, receiver, DELIVERY_PENDING, attempt=1, last_error="HTTP 500")
            else:
                shop.delivery(lead, receiver, status)
    shown = {r["id"]: r["deliveryStatus"] for r in _list(client, shop)["data"]}
    assert shown == want
    for state in ("NONE", "SUCCESS", "PENDING", "RETRYING", "FAILED"):
        assert set(_ids(client, shop, status=state)) == {lead for lead, s in want.items() if s == state}
    assert len(_ids(client, shop, status=["NONE", "FAILED"])) == 3
    order = [r["deliveryStatus"] for r in _list(client, shop, sort="deliveryStatus", order="desc")["data"]]
    assert order == ["FAILED", "FAILED", "RETRYING", "PENDING", "SUCCESS", "SUCCESS", "NONE"]


@pytest.mark.parametrize("column", ["lastAttemptAt", "lastError"])
def test_last_sent_and_reason_sort_by_what_they_show(client, shop, column):
    a, b, gone = shop.receiver(), shop.receiver(), shop.receiver(active=False)
    shop.lead()  # never sent
    for deliveries in (
        [(a, DELIVERY_SUCCESS, 1, None)],
        [(a, DELIVERY_FAILED, 6, "HTTP 500"), (b, DELIVERY_FAILED, 5, "HTTP 404")],
        [(a, DELIVERY_FAILED, 9, "HTTP 503"), (b, DELIVERY_PENDING, 2, "HTTP 400")],  # the failed one's reason
        [(a, DELIVERY_SUCCESS, 8, None), (gone, DELIVERY_FAILED, 0, "Gone")],  # not in use: counts for nothing
        [(a, DELIVERY_PENDING, None, None), (gone, DELIVERY_FAILED, 0, "Gone")],
        [(gone, DELIVERY_FAILED, 4, "Refused")],  # nobody else has it
    ):
        lead = shop.lead()
        for receiver, status, ago, error in deliveries:
            at = None if ago is None else DAY - timedelta(hours=ago)
            shop.delivery(lead, receiver, status, last_attempt_at=at, last_error=error)
    shown = [r[column] for r in _list(client, shop)["data"]]
    values = sorted(v for v in shown if v is not None)
    assert len(values) == {"lastAttemptAt": 5, "lastError": 3}[column]
    empty = [None] * (len(shown) - len(values))
    for order, want in (("asc", values), ("desc", values[::-1])):  # nothing to show = last, both ways
        pages = [_list(client, shop, sort=column, order=order, page=p, pageSize=2)["data"] for p in range(4)]
        assert [r[column] for page in pages for r in page] == want + empty
        assert len({r["id"] for page in pages for r in page}) == 7


def test_pages_hold_every_lead_once_in_order(client, shop):
    leads = [shop.lead(at=DAY + timedelta(minutes=i // 2)) for i in range(7)]  # pairs share a time
    pages = [_list(client, shop, page=p, pageSize=3, sort="receivedAt", order="asc") for p in range(4)]
    assert [p["total"] for p in pages] == [7] * 4
    seen = [r["id"] for p in pages for r in p["data"]]
    assert len(seen) == 7 and set(seen) == set(leads) and pages[3]["data"] == []
    times = [r["receivedAt"] for p in pages for r in p["data"]]
    assert times == sorted(times)


@pytest.mark.parametrize("sort", ["receivedAt", "sourceName", "email", "deliveryStatus", "lastAttemptAt", "lastError"])
def test_leads_with_the_same_value_have_one_fixed_order(client, shop, session_factory, sort):
    """Else a page could repeat one lead and skip another. SQLite happens to
    read by id, so the statement is what is checked."""
    sent = []
    event.listen(session_factory.kw["bind"], "before_cursor_execute", lambda c, cur, statement, *a: sent.append(statement))
    _list(client, shop, sort=sort)
    (paged,) = [q for q in sent if "LIMIT" in q and "ORDER BY" in q and "lc_lead" in q]
    order = paged.rsplit("ORDER BY", 1)[1].split("LIMIT")[0]
    assert order.strip().endswith("lc_lead.id ASC")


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
    untouched, waiting = shop.lead(), shop.lead()
    shop.delivery(waiting, shop.receiver(), DELIVERY_PENDING, attempt=1, last_error="HTTP 500")
    page = shop.run(lambda db: staff_list_service.list_leads(db, DEFAULT_TENANT_ID))
    assert {r.id: r.deliveryStatus for r in page.data} == {lead: "SUCCESS", untouched: None, waiting: "PENDING"}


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
    assert first["canResend"] is False
    assert _again(client, shop, lead) == first
    assert len(posts) == 1


def test_a_lead_on_its_way_is_left_alone(client, shop, held):
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    assert _again(client, shop, lead)["deliveryStatus"] == "PENDING"
    assert _again(client, shop, lead)["deliveryStatus"] == "PENDING"
    assert len(held) == 1
    # A lead on its way goes nowhere else either.
    shop.receiver()
    assert _again(client, shop, lead)["canResend"] is False
    assert len(held) == 1


@pytest.mark.parametrize("error", [None, "HTTP 500"])
def test_an_attempt_in_flight_is_never_doubled(client, shop, held, error):
    started = _now() - timedelta(seconds=3)
    claim = timedelta(seconds=delivery_service.DELIVERY_DEADLINE_SECONDS + delivery_service.CLAIM_MARGIN_SECONDS)
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_PENDING, attempt=1, last_error=error, last_attempt_at=started, next_at=started + claim)
    row = _again(client, shop, lead)
    assert (row["deliveryStatus"], row["canResend"], held) == ("RETRYING" if error else "PENDING", False, [])


@pytest.mark.parametrize("wait", [timedelta(seconds=55), timedelta(hours=6)])
def test_a_retrying_lead_is_tried_at_once(client, shop, posts, wait):  # noqa: F811
    lead = shop.lead()
    shop.delivery(
        lead, shop.receiver(), DELIVERY_PENDING, attempt=1, last_error="HTTP 500",
        last_attempt_at=_now() - timedelta(seconds=5), next_at=_now() + wait,
    )
    [row] = _list(client, shop)["data"]
    assert (row["deliveryStatus"], row["canResend"], row["lastError"]) == ("RETRYING", True, "HTTP 500")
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
    shop.receiver(events=("source.updated",))  # does not ask for leads
    receiver = shop.receiver()
    assert _again(client, shop, lead)["deliveryStatus"] == "SUCCESS"
    assert shop.deliveries(lead)[receiver][1] == DELIVERY_SUCCESS
    [body] = [json.loads(p["body"]) for p in posts]
    assert (body["type"], body["data"]["id"], body["data"]["fields"]["email"]) == ("lead.created", lead, SECRETS[0])


def test_a_lead_never_sent_cannot_be_sent_again(client, shop, posts):  # noqa: F811
    lead = shop.lead()
    shop.receiver()
    [row] = _list(client, shop)["data"]
    assert (row["deliveryStatus"], row["canResend"]) == ("NONE", False)
    assert _again(client, shop, lead, 409)["error"]["code"] == "never_sent"
    assert posts == []


# -- a source that moved to another company of the host -------------------------


def _from(source: str, at: datetime) -> str:
    return f"{source}~{at.strftime('%Y-%m-%dT%H:%M:%SZ')}"


def test_a_source_with_a_time_counts_only_its_leads_since(client, shop):
    before, at, after = (shop.lead(at=DAY + timedelta(seconds=n)) for n in (-1, 0, 1))
    ads = shop.lead(shop.google, at=DAY - timedelta(days=9))
    body = _list(client, shop, sourceIds=_from(shop.facebook, DAY))
    assert (body["total"], {r["id"] for r in body["data"]}) == (2, {at, after})
    # Another source without a time keeps all of its leads.
    assert set(_ids(client, shop, sourceIds=[_from(shop.facebook, DAY), shop.google])) == {at, after, ads}
    assert set(_ids(client, shop, sourceIds=f"{_from(shop.facebook, DAY)},{shop.google}")) == {at, after, ads}
    # The other filters still apply, and an offset is the same moment.
    assert _ids(client, shop, sourceIds=_from(shop.facebook, DAY), receivedTo="2026-12-20T03:00:01Z") == [at]
    assert set(_ids(client, shop, sourceIds=f"{shop.facebook}~2026-12-20T11:00:00+08:00")) == {at, after}
    assert before not in _ids(client, shop, sourceIds=_from(shop.facebook, DAY), status="NONE")


def test_send_again_keeps_to_the_sources_and_their_time(client, shop, posts):  # noqa: F811
    receiver = shop.receiver()
    old, new = shop.lead(at=DAY - timedelta(seconds=1)), shop.lead(at=DAY)
    for lead in (old, new):
        shop.delivery(lead, receiver, DELIVERY_FAILED)
    unknown = _again(client, shop, "nope", 404)
    for sources in (_from(shop.facebook, DAY), shop.google, "", "someone-elses"):
        assert _again(client, shop, old, 404, sourceIds=sources) == unknown
    assert posts == [] and shop.deliveries(old)[receiver][1] == DELIVERY_FAILED
    assert _again(client, shop, new, sourceIds=[shop.google, _from(shop.facebook, DAY)])["deliveryStatus"] == "SUCCESS"


def test_no_source_at_all_is_not_every_source(client, shop, other):
    shop.lead()
    for sources in ("", ",", other.facebook, _from(other.facebook, DAY)):
        assert _list(client, shop, sourceIds=sources) == {"data": [], "total": 0}


@pytest.mark.parametrize(
    "time", ["", "soon", "2026-12-26", "2026-12-26T02:15:00", "2026-13-26T02:15:00Z", "0001-01-01T00:00:00+14:00", "2026-12-26T02:15:00Z~x"]
)
def test_a_bad_source_time_is_refused_never_ignored(client, shop, posts, time):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    params = {"sourceIds": [shop.google, f"{shop.facebook}~{time}"]}
    res = client.get(ROUTE, headers=shop.headers, params=params)
    assert (res.status_code, res.json()["error"]["code"]) == (400, "invalid_source_time")
    assert _again(client, shop, lead, 400, **params)["error"]["code"] == "invalid_source_time"
    assert posts == []


def test_at_most_100_sources(client, shop, posts):  # noqa: F811
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    fine = [shop.facebook, *(f"s{i}" for i in range(99))]
    assert _ids(client, shop, sourceIds=fine) == [lead]
    for sources in ([*fine, "one-more"], ",".join([*fine, "one-more"])):
        res = client.get(ROUTE, headers=shop.headers, params={"sourceIds": sources})
        assert (res.status_code, res.json()["error"]["code"]) == (400, "too_many_sources")
        assert _again(client, shop, lead, 400, sourceIds=sources)["error"]["code"] == "too_many_sources"
    assert posts == []


def test_what_cannot_be_sent_is_refused_and_not_offered(client, shop, other, posts):  # noqa: F811
    theirs = other.lead()
    other.delivery(theirs, other.receiver(), DELIVERY_FAILED)
    for lead in (theirs, "nope"):
        assert _again(client, shop, lead, 404)["error"]["code"] == "lead_not_found"
    lead = shop.lead()
    assert _list(client, shop)["data"][0]["canResend"] is False
    assert _again(client, shop, lead, 409)["error"]["code"] == "no_receiver"
    cleaned = shop.lead(purged_at=_now())
    shop.delivery(cleaned, shop.receiver(), DELIVERY_FAILED)
    row = next(r for r in _list(client, shop)["data"] if r["id"] == cleaned)
    assert row["canResend"] is False and row["name"] is None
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


@pytest.mark.parametrize(
    "address",
    [
        "/api/v1/lead-capture/delivered-leads?%73earch=ana%40example.com&page=0",
        "/api/v1/lead%2Dcapture/delivered-leads?page=0&search=ana%40example.com",
        "/api/v1/%6cead-capture/delivered-leads?page=0&s%65arch=ana%40example.com",
        "/api/v1/lead-capture/delivered-leads?search=ana%40example.com&search=ana%40example.com",
    ],
)
def test_an_encoded_address_does_not_get_a_search_into_the_log(address):
    """The server logs the address as it came; the route reads it decoded."""
    from modules.lead_capture.access_log import HideLeadSearch

    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s", ("GET", address), None)
    HideLeadSearch().filter(record)
    assert "ana" not in record.getMessage() and "***" in record.getMessage()


def test_send_again_locks_the_lead_and_its_deliveries_before_it_decides(client, shop, held):
    """Else the retry worker can claim a delivery between the decision and the
    new try, and the lead goes twice. SQLite has no row locks, so the order of
    the statements is what is checked."""
    lead = shop.lead()
    shop.delivery(lead, shop.receiver(), DELIVERY_FAILED)
    reads = []

    def note(state):
        if state.is_select and state.bind_mapper is not None:
            reads.append((state.bind_mapper.class_, state.statement._for_update_arg is not None))

    event.listen(Session, "do_orm_execute", note)
    try:
        assert client.post(f"{ROUTE}/{lead}/send-again", headers=shop.headers).status_code == 200
    finally:
        event.remove(Session, "do_orm_execute", note)
    ours = [read for read in reads if read[0] in (LcLead, LcDelivery)]
    assert ours[:2] == [(LcLead, True), (LcDelivery, True)]


@pytest.mark.parametrize("query", ["search=a%00b", "sourceIds=%00", "platform=%00", "receivedFrom=%00"])
def test_a_nul_character_is_a_bad_request(client, shop, query):
    """PostgreSQL refuses it in any text, which would answer 500."""
    assert client.get(f"{ROUTE}?{query}", headers=shop.headers).status_code == 400


def test_a_nul_character_in_the_lead_id_is_a_bad_request(client, shop):
    assert client.post(f"{ROUTE}/a%00b/send-again", headers=shop.headers).status_code == 400
