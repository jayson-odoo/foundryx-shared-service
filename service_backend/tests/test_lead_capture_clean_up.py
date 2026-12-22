"""Lead clean-up (documentation/plans/lead-capture/lead-clean-up-acceptance-criteria.md).

Captured personal data goes 90 days after the lead arrived; the row stays, so a
lead read again is not stored twice. Fake data only.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.models import DEFAULT_TENANT_ID
from app.secrets import decrypt_secret, encrypt_secret
from modules.lead_capture.models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCESS,
    LcDelivery,
    LcLead,
    LcSource,
)
from modules.lead_capture.services import clean_up_service, delivery_service

from tests.test_lead_capture_google import GOOGLE_FORM, _create, _google_body, _post
from tests.test_lead_capture_prototype import (  # noqa: F401 - pytest fixtures
    TENANT_B,
    _fake_realtime,
    _key,
    _login,
    _register,
    lc,
    posts,
)

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
SECRETS = ("google.test@example.com", "+60120000001", "Test User")


@pytest.fixture
def db(lc):
    session = lc()
    yield session
    session.close()


def _seed(db, *, n: int, days: float, tenant: str = DEFAULT_TENANT_ID, platform: str = "facebook", **lead) -> LcLead:
    source = db.query(LcSource).filter(LcSource.id == f"src-{tenant}-{platform}").first()
    if source is None:
        source = LcSource(id=f"src-{tenant}-{platform}", tenant_id=tenant, platform=platform, status="LIVE")
        db.add(source)
        db.flush()
    row = LcLead(
        id=f"lead-{n}",
        tenant_id=tenant,
        source_id=source.id,
        platform=platform,
        platform_lead_id=f"p-{n}",
        form_id=lead.pop("form_id", "77"),
        form_name="Fake form",
        received_at=NOW - timedelta(days=days),
        fields_encrypted=encrypt_secret({"fields": {"name": "Test User"}, "answers": []}),
        raw_encrypted=encrypt_secret({"raw": lead.pop("raw", {"id": f"p-{n}"})}),
        attribution_json={"adId": "9"},
        email="google.test@example.com",
        phone_e164="+60120000001",
        **lead,
    )
    db.add(row)
    db.commit()
    return row


def _delivery(db, lead: LcLead, status: str) -> str:
    from modules.lead_capture.models import LcWebhookEndpoint

    ep = db.query(LcWebhookEndpoint).filter(LcWebhookEndpoint.tenant_id == lead.tenant_id).first()
    if ep is None:
        ep = LcWebhookEndpoint(
            tenant_id=lead.tenant_id,
            url="https://consumer.example/leads",
            events_json=["lead.created"],
            secret_encrypted=encrypt_secret({"secret": "whsec_fake"}),
        )
        db.add(ep)
        db.flush()
    row = LcDelivery(
        tenant_id=lead.tenant_id,
        endpoint_id=ep.id,
        lead_id=lead.id,
        event="lead.created",
        body_encrypted=encrypt_secret({"body": json.dumps({"name": "Test User"})}),
        status=status,
        next_at=NOW if status == DELIVERY_PENDING else None,
    )
    db.add(row)
    db.commit()
    return row.id


def _is_clean(lead: LcLead) -> bool:
    return (lead.fields_encrypted, lead.raw_encrypted, lead.email, lead.phone_e164) == (None, None, None, None)


# ── B1: what is due ─────────────────────────────────────────────────────────

def test_a_lead_is_cleaned_at_91_days_and_kept_at_89(db):
    old, young = _seed(db, n=1, days=91), _seed(db, n=2, days=89)
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    db.refresh(old), db.refresh(young)
    assert _is_clean(old) and old.purged_at == NOW
    assert young.purged_at is None and decrypt_secret(young.fields_encrypted)["fields"]["name"] == "Test User"


def test_every_platform_tenant_and_kind_of_lead_has_the_same_90_days(db):
    rows = [
        _seed(db, n=1, days=91),
        _seed(db, n=2, days=91, platform="google", is_test=True),
        _seed(db, n=3, days=91, tenant=TENANT_B),
        _seed(db, n=4, days=90),
    ]
    assert clean_up_service.run_due(db, now=NOW).leads == 4
    for row in rows:
        db.refresh(row)
        assert _is_clean(row)


# ── B2/B3: what goes and what stays ─────────────────────────────────────────

def test_only_the_named_columns_change(db):
    lead = _seed(db, n=1, days=91)
    named = {"fields_encrypted", "raw_encrypted", "email", "phone_e164", "purged_at"}
    columns = [c.name for c in LcLead.__table__.columns if c.name not in named]
    before = {c: getattr(lead, c) for c in columns}
    clean_up_service.run_due(db, now=NOW)
    db.refresh(lead)
    assert {c: getattr(lead, c) for c in columns} == before


def test_deliveries_are_emptied_and_a_pending_one_fails_unsent(db, posts):
    lead, young = _seed(db, n=1, days=91), _seed(db, n=2, days=89)
    pending, done = _delivery(db, lead, DELIVERY_PENDING), _delivery(db, lead, DELIVERY_SUCCESS)
    kept = _delivery(db, young, DELIVERY_PENDING)
    result = clean_up_service.run_due(db, now=NOW)
    assert result.deliveries == 2
    db.expire_all()
    rows = {r.id: r for r in db.query(LcDelivery).all()}
    assert decrypt_secret(rows[pending].body_encrypted) == decrypt_secret(rows[done].body_encrypted) == {}
    assert rows[pending].status == DELIVERY_FAILED and rows[pending].next_at is None and rows[pending].last_error
    assert rows[done].status == DELIVERY_SUCCESS and rows[done].last_error is None
    assert rows[kept].status == DELIVERY_PENDING and "Test User" in decrypt_secret(rows[kept].body_encrypted)["body"]
    assert delivery_service.dispatch(db, pending) == "skip" and posts == []
    with pytest.raises(delivery_service.DeliveryError) as exc:
        delivery_service.redeliver(db, lead.tenant_id, done)
    assert (exc.value.status_code, exc.value.code) == (409, "lead_purged")


def _age_all(db, days: int) -> None:
    db.query(LcLead).update({"received_at": datetime.now(timezone.utc) - timedelta(days=days)})
    db.commit()


def test_a_cleaned_lead_read_again_is_not_stored_or_pushed_again(client, db, posts):
    headers = _login(client)
    _register(client, _key(client, headers))
    made = _create(client, headers)
    body = _google_body(made["key"])
    assert _post(client, made["url"], body).status_code == 200
    _age_all(db, 91)
    clean_up_service.run_due(db)
    assert _post(client, made["url"], body).status_code == 200
    db.expire_all()
    assert _is_clean(db.query(LcLead).one()) and len(posts) == 1


# ── B4: the pull ────────────────────────────────────────────────────────────

def test_get_leads_leaves_cleaned_leads_out_and_pages_over_the_rest(client, db):
    key = {"Authorization": f"Bearer {_key(client, _login(client))}"}
    for n in range(6):
        lead = _seed(db, n=n, days=80 - n)
        if n % 2:
            lead.received_at = NOW - timedelta(days=100)
    db.commit()
    clean_up_service.run_due(db, now=NOW)
    seen, cursor = [], None
    for _ in range(5):
        params = {"limit": 2, **({"cursor": cursor} if cursor else {})}
        page = client.get("/api/v1/lead-capture/leads", params=params, headers=key).json()
        seen += [row["id"] for row in page["data"]]
        cursor = page["nextCursor"]
        if not page["hasMore"]:
            break
    assert seen == ["lead-0", "lead-2", "lead-4"]


# ── B5: Google Ads questions ────────────────────────────────────────────────

def _questions(client, headers, source_id: str) -> dict:
    res = client.get(f"/lead-capture/sources/{source_id}/forms/{GOOGLE_FORM}/questions", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_a_google_ads_form_keeps_its_questions_but_no_answers(client, db, posts):
    headers = _login(client)
    made = _create(client, headers)
    budget = [{"column_name": "What is your budget?", "string_value": "Under 10k"}]
    _post(client, made["url"], _google_body(made["key"], extra_columns=budget))
    source_id = made["source"]["id"]
    before = _questions(client, headers, source_id)
    assert {"key": "PHONE_NUMBER", "label": "User Phone", "type": "text", "options": []} in before["data"]
    config_before = dict(db.query(LcSource).filter(LcSource.id == source_id).one().config_json or {})

    _age_all(db, 91)
    clean_up_service.run_due(db)
    assert _questions(client, headers, source_id) == before
    db.expire_all()
    config = db.query(LcSource).filter(LcSource.id == source_id).one().config_json
    assert {k: v for k, v in config.items() if k != "formQuestions"} == config_before
    for answer in (*SECRETS, "Under 10k"):
        assert answer not in json.dumps(config)

    # A newer lead's questions win over the kept ones.
    body = _google_body(made["key"], lead_id="newer-lead")
    body["user_column_data"] = body["user_column_data"][:1]
    _post(client, made["url"], body)
    assert [q["key"] for q in _questions(client, headers, source_id)["data"]] == ["FULL_NAME"]


def test_the_newest_cleaned_lead_gives_the_kept_questions(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    for n, days, col in ((1, 120, "OLD"), (2, 95, "NEW"), (3, 110, "MID")):
        raw = {"user_column_data": [{"column_id": col, "column_name": col.title(), "string_value": "x"}]}
        _seed(db, n=n, days=days, platform="google", raw=raw)
    assert clean_up_service.run_due(db, now=NOW).leads == 3
    db.expire_all()
    assert db.query(LcSource).one().config_json["formQuestions"]["77"] == [{"key": "NEW", "label": "New"}]


def test_an_unreadable_google_lead_is_still_cleaned(db):
    lead = _seed(db, n=1, days=91, platform="google")
    lead.raw_encrypted = "not-a-token"
    db.commit()
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    db.refresh(lead)
    assert _is_clean(lead)


# ── B6: batches, twice, the log, the schedule ───────────────────────────────

def test_batches_until_none_is_due_and_twice_is_the_same_as_once(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 2)
    leads = [_seed(db, n=n, days=91 + n) for n in range(5)]
    result = clean_up_service.run_due(db, now=NOW)
    assert (result.leads, result.more) == (5, False)
    again = clean_up_service.run_due(db, now=NOW + timedelta(hours=1))
    assert (again.leads, again.deliveries, again.more) == (0, 0, False)
    for lead in leads:
        db.refresh(lead)
        assert lead.purged_at == NOW


def test_batch_size_is_the_contract_number():
    assert clean_up_service.BATCH_SIZE == 1000 and clean_up_service.KEEP_DAYS == 90


def test_a_run_out_of_time_says_there_is_more(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    _seed(db, n=1, days=91), _seed(db, n=2, days=91)
    first = clean_up_service.run_due(db, now=NOW)
    assert (first.leads, first.more) == (1, True)


def test_a_batch_that_fails_changes_nothing(db, monkeypatch):
    lead = _seed(db, n=1, days=91)
    _delivery(db, lead, DELIVERY_PENDING)

    def boom(*_a, **_k):
        raise RuntimeError("stop")

    monkeypatch.setattr(clean_up_service, "_empty_deliveries", boom)
    with pytest.raises(RuntimeError):
        clean_up_service.run_due(db, now=NOW)
    db.rollback()
    db.refresh(lead)
    assert lead.purged_at is None and lead.email


def test_counting_changes_nothing(db):
    lead = _seed(db, n=1, days=91)
    _delivery(db, lead, DELIVERY_SUCCESS)
    _seed(db, n=2, days=89)
    assert clean_up_service.count_due(db, now=NOW) == (1, 1)
    db.refresh(lead)
    assert lead.purged_at is None and lead.email


def test_the_count_script_prints_the_two_numbers(db, capsys):
    from scripts import lead_clean_up_count

    _seed(db, n=1, days=400)
    lead_clean_up_count.main()
    assert capsys.readouterr().out.splitlines() == ["Leads due: 1", "Deliveries due: 0"]


def test_the_log_holds_counts_only(db, caplog):
    caplog.set_level(logging.DEBUG)
    lead = _seed(db, n=1, days=91, platform="google")
    _delivery(db, lead, DELIVERY_PENDING)
    clean_up_service.run_due(db, now=NOW)
    ours = [r.getMessage() for r in caplog.records if r.name == clean_up_service.logger.name]
    assert ours == ["lead clean-up: 1 leads and 1 deliveries cleaned"]
    for secret in (*SECRETS, lead.id, lead.platform_lead_id):
        assert secret not in caplog.text


def test_it_runs_once_a_day_on_the_scheduler(db, monkeypatch):
    from celery.schedules import crontab

    from app.workflow_engine import worker

    entry = worker.celery_app.conf.beat_schedule["lead-capture-clean-up"]
    assert entry["task"] == "lead_capture.clean_up_due"
    assert isinstance(entry["schedule"], crontab) and len(entry["schedule"].hour) == 1 and len(entry["schedule"].minute) == 1
    _seed(db, n=1, days=400)
    assert worker.lead_capture_clean_up_due() == {"leads": 1, "deliveries": 0}
    # Out of time with leads left: queues itself again instead of waiting a day.
    queued = []
    monkeypatch.setattr(worker.settings, "celery_task_always_eager", False)
    monkeypatch.setattr(worker.lead_capture_clean_up_due, "apply_async", lambda *a, **k: queued.append(k))
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    _seed(db, n=2, days=400), _seed(db, n=3, days=400)
    worker.lead_capture_clean_up_due()
    assert len(queued) == 1
