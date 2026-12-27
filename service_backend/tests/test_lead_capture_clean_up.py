"""Lead clean-up (documentation/plans/lead-capture/lead-clean-up-acceptance-criteria.md).

Off until a company turns it on. Then the personal data of a delivered lead goes
after the company's number of days; the row stays, so a lead read again is not
stored twice. A lead that was not delivered is never deleted. Fake data only.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.deferred_actions.registry import list_deferred_actions
from app.models import DEFAULT_TENANT_ID
from app.secrets import decrypt_secret, encrypt_secret
from app.services.app_store_service import AppStoreService
from modules.lead_capture.models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCESS,
    LcDelivery,
    LcLead,
    LcSettings,
    LcSource,
)
from modules.lead_capture.services import clean_up_service, delivery_service

from tests.meetings_helpers import make_tenant
from tests.s14_doc_feed_helpers import auth_headers, limited_user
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


def _install(db, tenant: str) -> None:
    make_tenant(db, tenant, f"Other company {tenant}")
    AppStoreService(db).install(tenant, "lead_capture")
    db.commit()


def _turn_on(db, tenant: str = DEFAULT_TENANT_ID, days: int = 90) -> None:
    clean_up_service.save_setting(db, tenant, enabled=True, days=days, user_id="user-1")


@pytest.fixture
def off(lc):
    """A database where no company touched the setting."""
    session = lc()
    yield session
    session.close()


@pytest.fixture
def db(off):
    _turn_on(off)
    return off


def _seed(
    db, *, n: int, days: float, tenant: str = DEFAULT_TENANT_ID, platform: str = "facebook", push=DELIVERY_SUCCESS, **lead
) -> LcLead:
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
    if push:
        _delivery(db, row, push)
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
        created_at=NOW - timedelta(days=1),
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


def test_nothing_is_cleaned_until_a_company_turns_it_on(off):
    lead = _seed(off, n=1, days=4000)
    assert clean_up_service.run_due(off, now=NOW) == (0, 0, False, 0)
    # A settings row made for another reason leaves it off.
    off.add(LcSettings(tenant_id=DEFAULT_TENANT_ID, allow_shared_pages=True))
    off.commit()
    assert clean_up_service.run_due(off, now=NOW).leads == 0
    assert clean_up_service.count_due(off, now=NOW) == (0, 0, 0)
    off.refresh(lead)
    assert lead.email and lead.purged_at is None


def test_each_company_has_its_own_switch_and_days(db):
    _install(db, TENANT_B)
    _turn_on(db, TENANT_B, days=30)
    mine, theirs = _seed(db, n=1, days=60), _seed(db, n=2, days=60, tenant=TENANT_B)
    third = _seed(db, n=3, days=4000, tenant="tenant-that-never-asked")
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    for row in (mine, theirs, third):
        db.refresh(row)
    assert _is_clean(theirs) and not _is_clean(mine) and not _is_clean(third)


def test_every_platform_tenant_and_kind_of_lead_follows_the_same_rule(db):
    _install(db, TENANT_B)
    _turn_on(db, TENANT_B)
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


def test_deliveries_are_emptied(db):
    lead, young = _seed(db, n=1, days=91), _seed(db, n=2, days=89)
    done, kept = (db.query(LcDelivery.id).filter(LcDelivery.lead_id == x.id).scalar() for x in (lead, young))
    assert clean_up_service.run_due(db, now=NOW).deliveries == 1
    db.expire_all()
    rows = {r.id: r for r in db.query(LcDelivery).all()}
    assert decrypt_secret(rows[done].body_encrypted) == {}
    assert rows[done].status == DELIVERY_SUCCESS and rows[done].last_error is None
    assert "Test User" in decrypt_secret(rows[kept].body_encrypted)["body"]
    with pytest.raises(delivery_service.DeliveryError) as exc:
        delivery_service.redeliver(db, lead.tenant_id, done)
    assert (exc.value.status_code, exc.value.code) == (409, "lead_purged")


# ── Not delivered: never deleted ─────────────────────────


def _undelivered(db) -> dict:
    """One old lead per way of not being delivered."""
    rows = {
        "push waiting": _seed(db, n=5, days=400, push=DELIVERY_PENDING),
        "never pushed": _seed(db, n=1, days=400, push=None),
        "failed": _seed(db, n=3, days=400, push=DELIVERY_FAILED),
        "one receiver missed it": _seed(db, n=4, days=400),
        "still on its way to one receiver": _seed(db, n=6, days=400),
    }
    _delivery(db, rows["one receiver missed it"], DELIVERY_FAILED)
    _delivery(db, rows["still on its way to one receiver"], DELIVERY_PENDING)
    return rows


def test_an_undelivered_lead_is_never_cleaned_by_the_daily_run(db):
    rows = _undelivered(db)
    sent = _seed(db, n=9, days=400)
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    assert clean_up_service.count_due(db, now=NOW).undelivered == 5
    for why, row in rows.items():
        db.refresh(row)
        assert row.purged_at is None and row.email and row.fields_encrypted, why
    db.refresh(sent)
    assert _is_clean(sent)


def test_no_person_can_delete_an_undelivered_lead(client, db):
    """The owner's rule: no button, no action, whatever the caller sends."""
    rows = _undelivered(db)
    headers = _login(client)
    seen = client.get("/lead-capture/clean-up", headers=headers).json()
    assert seen["undelivered"] == 5
    asked = client.post(
        "/api/v1/pending-actions",
        headers=headers,
        json={
            "actionKey": "lead_capture_clean_up.delete_undelivered",
            "entityType": "lead_capture_clean_up",
            "entityId": "undelivered",
            "payload": {"countedAt": "2026-12-22T03:00:00Z", "days": 90},
        },
    )
    assert asked.status_code in (400, 404, 422), asked.text
    assert not [a.key for a in list_deferred_actions() if "clean_up" in a.key]
    for why, row in rows.items():
        db.refresh(row)
        assert row.purged_at is None and row.email and row.fields_encrypted, why


def test_a_push_queued_while_the_run_works_keeps_the_lead(db):
    """Saved between the run picking the lead and emptying it."""
    from sqlalchemy import event

    lead = _seed(db, n=1, days=400)
    engine, picks = db.get_bind(), []

    table = LcDelivery.__table__
    schema = (engine.get_execution_options().get("schema_translate_map") or {}).get(table.schema, table.schema)
    name = f"{schema}.{table.name}" if schema else table.name

    def hook(conn, cursor, statement, *_):
        if picks == [1] and statement.startswith("SELECT") and "lc_lead" in statement:
            picks.append(2)
            conn.exec_driver_sql(f"UPDATE {name} SET status = 'PENDING'")
        elif not picks and "lc_lead" in statement and "LIMIT" in statement:
            picks.append(1)

    event.listen(engine, "before_cursor_execute", hook)
    try:
        assert clean_up_service.run_due(db, now=NOW).leads == 0
    finally:
        event.remove(engine, "before_cursor_execute", hook)
    assert picks == [1, 2]
    db.expire_all()
    assert lead.email and db.query(LcDelivery).one().status == DELIVERY_PENDING


def test_a_company_without_lead_capture_keeps_its_data(db):
    from app.models.module import MODULE_STATUS_INACTIVE, Module, TenantModule

    lead = _seed(db, n=1, days=400)
    state = db.query(TenantModule).join(Module).filter(Module.name == "lead_capture").one()
    state.status = MODULE_STATUS_INACTIVE
    db.commit()
    assert clean_up_service.run_due(db, now=NOW).leads == 0
    db.refresh(lead)
    assert lead.email


# ── The setting over HTTP ───────────────────────────────────────────────────

URL = "/lead-capture/clean-up"


def test_the_setting_is_off_by_default_saved_per_company_and_bounded(client, off):
    headers = _login(client)
    first = client.get(URL, headers=headers).json()
    assert first == {"enabled": False, "days": 90, "due": 0, "undelivered": 0}
    _seed(off, n=1, days=4000), _seed(off, n=2, days=4000, push=None)
    saved = client.put(URL, headers=headers, json={"enabled": True, "days": 120}).json()
    assert (saved["enabled"], saved["days"], saved["due"], saved["undelivered"]) == (True, 120, 1, 1)
    assert client.get(URL, headers=headers).json()["days"] == 120
    assert off.query(LcSettings.tenant_id).all() == [(DEFAULT_TENANT_ID,)]
    for days in (29, 3651, "x", None):
        assert client.put(URL, headers=headers, json={"enabled": True, "days": days}).status_code == 422


def test_the_setting_needs_a_signed_in_person_with_the_right(client, off):
    key = {"Authorization": f"Bearer {_key(client, _login(client))}"}
    body = {"enabled": True, "days": 90}
    assert client.put(URL, json=body).status_code == 401
    assert client.put(URL, headers=key, json=body).status_code == 401
    assert client.put("/api/v1/lead-capture/clean-up", headers=key, json=body).status_code in (404, 405)
    assert off.query(LcSettings).count() == 0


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


def test_the_lead_page_is_told_the_data_is_gone(client, db):
    _seed(db, n=1, days=91), _seed(db, n=2, days=89)
    clean_up_service.run_due(db, now=NOW)
    headers = _login(client)
    told = [client.get(f"/lead-capture/leads/lead-{n}", headers=headers).json()["personalDataDeletedAt"] for n in (1, 2)]
    assert told == ["2026-12-22T03:00:00Z", None]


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
    _register(client, _key(client, headers))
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
    assert db.query(LcSource).one().config_json["formQuestions"]["77"]["questions"] == [{"key": "NEW", "label": "New"}]


def test_kept_questions_leave_the_source_settings_alone(db):
    raw = {"user_column_data": [{"column_id": "A", "column_name": "A?", "string_value": "x"}]}
    _seed(db, n=1, days=91, platform="google", raw=raw)
    source = db.query(LcSource).one()
    other = {"at": "2026-01-01T00:00:00+00:00", "questions": [{"key": "Z", "label": "Z?"}]}
    source.config_json = {"formsMode": "all", "formQuestions": {"88": other}}
    db.commit()
    clean_up_service.run_due(db, now=NOW)
    db.expire_all()
    assert db.query(LcSource).one().config_json == {
        "formsMode": "all",
        "formQuestions": {
            "88": other,
            "77": {"at": (NOW - timedelta(days=91)).isoformat(), "questions": [{"key": "A", "label": "A?"}]},
        },
    }


def test_the_newest_lead_of_one_batch_gives_the_kept_questions(db):
    for n, days, col in ((1, 95, "NEW"), (2, 120, "OLD")):
        raw = {"user_column_data": [{"column_id": col, "column_name": col.title(), "string_value": "x"}]}
        _seed(db, n=n, days=days, platform="google", raw=raw)
    assert clean_up_service.run_due(db, now=NOW).leads == 2
    db.expire_all()
    assert db.query(LcSource).one().config_json["formQuestions"]["77"]["questions"] == [{"key": "NEW", "label": "New"}]


def test_an_older_lead_never_replaces_a_newer_leads_questions(client, db):
    def lead(n, days, col, **kw):
        raw = {"user_column_data": [{"column_id": col, "column_name": col.title(), "string_value": "x"}]}
        return _seed(db, n=n, days=days, platform="google", raw=raw, **kw)

    lead(1, 95, "NEW")
    older = lead(2, 300, "OLD", push=None)
    source_id = db.query(LcSource.id).scalar()
    ask = f"/lead-capture/sources/{source_id}/forms/77/questions"
    headers = _login(client)
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    # The older, undelivered lead is still here: the form keeps the newer list.
    assert [q["key"] for q in client.get(ask, headers=headers).json()["data"]] == ["NEW"]
    _delivery(db, older, DELIVERY_SUCCESS)  # resent and arrived: now it goes too
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    assert [q["key"] for q in client.get(ask, headers=headers).json()["data"]] == ["NEW"]


@pytest.mark.parametrize("columns", [5, True, 1.5, "text", {"a": 1}, [None, 3, {"column_id": 7}]])
def test_a_malformed_google_lead_is_still_cleaned(db, columns):
    lead = _seed(db, n=1, days=91, platform="google", raw={"user_column_data": columns})
    assert clean_up_service.run_due(db, now=NOW) == (1, 1, False, 0)
    db.refresh(lead)
    assert _is_clean(lead)


def test_one_company_failing_does_not_stop_the_others(db, monkeypatch, caplog):
    _install(db, "a-company-that-fails")
    _turn_on(db, "a-company-that-fails")
    mine = _seed(db, n=1, days=91)
    broken = _seed(db, n=2, days=91, tenant="a-company-that-fails")
    real = clean_up_service.clean_batch

    def batch(session, tenant_id, *a, **k):
        if tenant_id == broken.tenant_id:
            raise RuntimeError("google.test@example.com")
        return real(session, tenant_id, *a, **k)

    monkeypatch.setattr(clean_up_service, "clean_batch", batch)
    result = clean_up_service.run_due(db, now=NOW)
    assert (result.leads, result.failed) == (1, 1)
    db.refresh(mine)
    assert _is_clean(mine) and "google.test" not in caplog.text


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


def test_switching_off_stops_a_run_at_the_next_batch(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    _seed(db, n=1, days=400), _seed(db, n=2, days=400)
    answers = iter([90, None])
    monkeypatch.setattr(clean_up_service, "_days", lambda *_: next(answers))
    assert clean_up_service.run_due(db, now=NOW).leads == 1
    assert db.query(LcLead).filter(LcLead.purged_at.is_(None)).count() == 1


def test_batch_size_is_the_contract_number():
    assert clean_up_service.BATCH_SIZE == 1000 and clean_up_service.DEFAULT_DAYS == 90


def test_redeliver_locks_the_lead_before_it_looks(db, monkeypatch):
    """sqlite drops FOR UPDATE, so the lock is read from the query itself."""
    from sqlalchemy.orm import Query

    _seed(db, n=1, days=400)
    locked, real = [], Query.with_for_update

    def spy(query, *a, **k):
        locked.append(query.column_descriptions[0]["entity"])
        return real(query, *a, **k)

    monkeypatch.setattr(Query, "with_for_update", spy)
    delivery_service.redeliver(db, DEFAULT_TENANT_ID, db.query(LcDelivery.id).scalar())
    assert LcLead in locked


def test_a_run_out_of_time_says_there_is_more(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    _seed(db, n=1, days=91), _seed(db, n=2, days=91)
    first = clean_up_service.run_due(db, now=NOW)
    assert (first.leads, first.more) == (1, True)


def test_a_batch_that_fails_changes_nothing(db, monkeypatch):
    lead = _seed(db, n=1, days=91)

    def boom(*_a, **_k):
        raise RuntimeError("stop")

    monkeypatch.setattr(clean_up_service, "_empty_deliveries", boom)
    result = clean_up_service.run_due(db, now=NOW)
    assert (result.leads, result.failed) == (0, 1)  # said, never "nothing due"
    db.refresh(lead)
    assert lead.purged_at is None and lead.email


def test_counting_changes_nothing(db):
    lead = _seed(db, n=1, days=91)
    _seed(db, n=2, days=89), _seed(db, n=3, days=91, push=None)
    assert clean_up_service.count_due(db, now=NOW) == (1, 1, 1)
    db.refresh(lead)
    assert lead.purged_at is None and lead.email


def test_the_count_script_prints_the_numbers(db, capsys):
    from scripts import lead_clean_up_count

    _seed(db, n=1, days=400)
    lead_clean_up_count.main()
    assert capsys.readouterr().out.splitlines() == ["Leads due: 1", "Deliveries due: 1", "Undelivered, kept: 0"]


def test_the_log_holds_counts_only(db, caplog):
    caplog.set_level(logging.DEBUG)
    lead = _seed(db, n=1, days=91, platform="google")
    clean_up_service.run_due(db, now=NOW)
    ours = [r.getMessage() for r in caplog.records if r.name == clean_up_service.logger.name]
    assert ours == ["lead clean-up: 1 leads and 1 deliveries cleaned, 0 companies failed"]
    for secret in (*SECRETS, lead.id, lead.platform_lead_id):
        assert secret not in caplog.text


def test_it_runs_once_a_day_on_the_scheduler(db, monkeypatch):
    from celery.schedules import crontab

    from app.workflow_engine import worker

    entry = worker.celery_app.conf.beat_schedule["lead-capture-clean-up"]
    assert entry["task"] == "lead_capture.clean_up_due"
    assert isinstance(entry["schedule"], crontab) and len(entry["schedule"].hour) == 1 and len(entry["schedule"].minute) == 1
    _seed(db, n=1, days=400)
    assert worker.lead_capture_clean_up_due() == {"leads": 1, "deliveries": 1, "failed": 0}
    # Out of time with leads left: queues itself again instead of waiting a day.
    queued = []
    monkeypatch.setattr(worker.settings, "celery_task_always_eager", False)
    monkeypatch.setattr(worker.lead_capture_clean_up_due, "apply_async", lambda *a, **k: queued.append(k))
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    _seed(db, n=2, days=400), _seed(db, n=3, days=400)
    worker.lead_capture_clean_up_due()
    assert len(queued) == 1


# -- History of the setting (AC-LCU-16) ----------------------------------------


def _put(client, headers, enabled: bool, days: int) -> None:
    res = client.put("/lead-capture/clean-up", json={"enabled": enabled, "days": days}, headers=headers)
    assert res.status_code == 200, res.text


def _history(client, headers) -> list:
    res = client.get("/lead-capture/clean-up/history", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["data"]


def test_every_change_of_the_setting_is_in_its_history(client, off):
    headers = _login(client)
    assert _history(client, headers) == []
    _put(client, headers, True, 120)
    _put(client, headers, True, 60)
    _put(client, headers, True, 60)  # nothing changed: no row
    _put(client, headers, False, 60)
    rows = _history(client, headers)
    assert [(r["action"], r["from"], r["to"]) for r in rows] == [
        ("Turned off", "On, 60 days", "Off, 60 days"),
        ("Days changed", "On, 120 days", "On, 60 days"),
        ("Turned on", "Off, 90 days", "On, 120 days"),
    ]
    assert all(r["who"] and "@" not in r["who"] and r["at"].endswith("Z") and r["onBehalfOf"] is None for r in rows)


def test_history_names_both_people_while_acting_for_someone(client, off):
    from app.models.user import User

    headers = _login(client)
    me = off.query(User).filter(User.tenant_id == DEFAULT_TENANT_ID).first()
    clean_up_service.save_setting(off, DEFAULT_TENANT_ID, enabled=True, days=90, user_id="gone", on_behalf_of=me.id)
    row = _history(client, headers)[0]
    assert row["who"] == "Removed user" and row["onBehalfOf"] == me.name


def test_history_stays_inside_the_company(client, off):
    _install(off, TENANT_B)
    _turn_on(off, TENANT_B)
    assert _history(client, _login(client)) == []


# -- Scheduled tasks list (AC-LCU-17) ------------------------------------------


def _tasks(client, headers) -> list:
    res = client.get("/lead-capture/scheduled-tasks", headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["data"]


RUN = "/lead-capture/scheduled-tasks/clean-up/run"


def test_the_daily_run_is_on_the_scheduled_tasks_list(client, db):
    headers = _login(client)
    [task] = _tasks(client, headers)
    assert task == {
        "key": "clean-up",
        "name": "Clean-up of old lead data",
        "schedule": "Every day at 19:20 UTC",
        "lastRunAt": None,
        "lastError": None,
        "canRun": True,
        "running": False,
    }
    clean_up_service.run_due(db, now=NOW)
    [task] = _tasks(client, headers)
    assert task["lastRunAt"].endswith("Z") and task["lastError"] is None


def test_the_schedule_text_is_the_real_schedule():
    from app.workflow_engine import worker

    when = worker.celery_app.conf.beat_schedule["lead-capture-clean-up"]["schedule"]
    [hour], [minute] = when.hour, when.minute
    assert clean_up_service.SCHEDULE == f"Every day at {hour:02d}:{minute:02d} UTC"


def test_a_failed_run_shows_its_error_until_a_good_one(client, db, monkeypatch):
    headers = _login(client)
    _install(db, TENANT_B)
    _turn_on(db, TENANT_B)
    real = clean_up_service.clean_batch

    def boom(session, tenant_id, before, now):
        if tenant_id == DEFAULT_TENANT_ID:
            raise RuntimeError("Test User google.test@example.com")
        return real(session, tenant_id, before, now)

    monkeypatch.setattr(clean_up_service, "clean_batch", boom)
    clean_up_service.run_due(db, now=NOW)
    [task] = _tasks(client, headers)
    assert task["lastRunAt"] and task["lastError"] == clean_up_service.FAILED
    assert clean_up_service.list_tasks(db, TENANT_B)[0].lastError is None
    monkeypatch.setattr(clean_up_service, "clean_batch", real)
    clean_up_service.run_due(db, now=NOW)
    assert _tasks(client, headers)[0]["lastError"] is None


def test_a_run_cut_off_by_the_time_limit_shows_an_error(client, db, monkeypatch):
    from celery.exceptions import SoftTimeLimitExceeded

    def cut(*a):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(clean_up_service, "clean_batch", cut)
    with pytest.raises(SoftTimeLimitExceeded):
        clean_up_service.run_due(db, now=NOW)
    assert _tasks(client, _login(client))[0]["lastError"] == clean_up_service.FAILED


def test_run_now_cleans_this_company_only_and_is_in_the_history(client, db):
    _install(db, TENANT_B)
    _turn_on(db, TENANT_B)
    mine, theirs = _seed(db, n=1, days=400), _seed(db, n=2, days=400, tenant=TENANT_B)
    kept = _seed(db, n=3, days=400, push=DELIVERY_FAILED)
    headers = _login(client)
    res = client.post(RUN, headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["data"][0]["lastRunAt"] and res.json()["data"][0]["lastError"] is None
    for row in (mine, theirs, kept):
        db.refresh(row)
    assert _is_clean(mine) and not _is_clean(theirs) and not _is_clean(kept)
    assert (_history(client, headers)[0]["action"], _history(client, headers)[0]["to"]) == ("Run now", "1 lead deleted")
    assert clean_up_service.list_tasks(db, TENANT_B)[0].lastRunAt is None


def test_run_now_is_not_offered_while_it_is_off(client, off):
    lead = _seed(off, n=1, days=400)
    headers = _login(client)
    [task] = _tasks(client, headers)
    assert task["schedule"] == "Off" and task["canRun"] is False
    res = client.post(RUN, headers=headers)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "clean_up_off"
    off.refresh(lead)
    assert not _is_clean(lead)
    assert client.post("/lead-capture/scheduled-tasks/nope/run", headers=headers).status_code == 404


def test_a_big_run_now_goes_on_in_the_background(client, db, monkeypatch):
    from app.workflow_engine import worker

    queued = []
    monkeypatch.setattr(worker.lead_capture_clean_up_due, "apply_async", lambda *a, **k: queued.append(k))
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_NOW_BUDGET_SECONDS", 0)
    _seed(db, n=1, days=400), _seed(db, n=2, days=400)
    assert client.post(RUN, headers=_login(client)).status_code == 200
    assert [k["kwargs"] for k in queued] == [{"tenant_id": DEFAULT_TENANT_ID}]
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 200)
    assert worker.lead_capture_clean_up_due(tenant_id=DEFAULT_TENANT_ID)["leads"] == 1


def test_a_run_that_cleaned_the_last_lead_late_is_done(db, monkeypatch):
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    _seed(db, n=1, days=400)
    assert clean_up_service.run_due(db, now=NOW).more is False


def test_the_lists_need_a_signed_in_person_with_the_right(client, off):
    for url in ("/lead-capture/clean-up/history", "/lead-capture/scheduled-tasks"):
        assert client.get(url).status_code == 401
    assert client.post(RUN).status_code == 401
    from modules.lead_capture.routers import staff

    needs = {
        (route.path, next(iter(route.methods))): route.dependant for route in staff.router.routes if hasattr(route, "dependant")
    }
    called = lambda path, method: [d.call for d in needs[(path, method)].dependencies]  # noqa: E731
    assert staff._MANAGE in called("/scheduled-tasks/{job}/run", "POST")
    assert staff._VIEW in called("/scheduled-tasks", "GET") and staff._VIEW in called("/clean-up/history", "GET")


# -- the number of queries (AC-LCU-20) -----------------------------------------


def _queries(db, call) -> int:
    from sqlalchemy import event

    seen = []
    engine = db.get_bind()
    hook = lambda *a: seen.append(a[2])  # noqa: E731
    db.expire_all()
    event.listen(engine, "before_cursor_execute", hook)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", hook)
    return len(seen)


def test_more_companies_do_not_mean_more_queries(db):
    companies = lambda: clean_up_service._tenants(db)  # noqa: E731
    count = lambda: clean_up_service.count_due(db, now=NOW)  # noqa: E731
    one = _queries(db, companies), _queries(db, count)
    for n, tenant in enumerate(("t-x1", "t-x2", "t-x3")):
        _install(db, tenant)
        _turn_on(db, tenant, days=90 + n)
        _seed(db, n=10 + n, days=400, tenant=tenant)
    assert len(companies()) == 4 and count() == (3, 3, 0)
    assert (_queries(db, companies), _queries(db, count)) == one


def test_more_google_sources_do_not_mean_more_queries(db, monkeypatch):
    def rows(sources: int) -> list:
        out = []
        for n in range(sources):
            source = db.get(LcSource, f"g-{n}") or LcSource(id=f"g-{n}", tenant_id=DEFAULT_TENANT_ID, platform="google", status="LIVE")
            db.add(source)
            db.flush()
            lead = db.get(LcLead, f"lead-{50 + n}") or _seed(db, n=50 + n, days=400, platform="google")
            lead.source_id = source.id
            out.append(lead)
        db.commit()
        return [db.query(LcLead.id, LcLead.source_id, LcLead.form_id, LcLead.platform, LcLead.received_at).filter(LcLead.id == r.id).one() for r in out]

    questions = [{"key": "q", "label": "Q"}]
    monkeypatch.setattr(clean_up_service.form_service, "google_lead_questions", lambda raw: questions)
    first = rows(1)
    one = _queries(db, lambda: clean_up_service._keep_google_questions(db, first))
    three = rows(3)
    assert _queries(db, lambda: clean_up_service._keep_google_questions(db, three)) <= one
    assert all(db.get(LcSource, f"g-{n}").config_json for n in range(3))


# -- who may, and only whom (review of 80011c5d) -------------------------------


def test_someone_who_may_only_look_cannot_change_or_run_it(client, db):
    lead = _seed(db, n=1, days=400)
    limited_user(db, ["lead_capture.view"], email="viewer@example.com")
    viewer = auth_headers(client, "viewer@example.com", "limited1234")
    assert client.get(URL, headers=viewer).json()["enabled"] is True
    assert client.put(URL, headers=viewer, json={"enabled": True, "days": 30}).status_code == 403
    assert client.post(RUN, headers=viewer).status_code == 403
    db.refresh(lead)
    assert not _is_clean(lead) and client.get(URL, headers=viewer).json()["days"] == 90
    limited_user(db, ["users.view"], email="nobody@example.com")
    nobody = auth_headers(client, "nobody@example.com", "limited1234")
    for url in (URL, "/lead-capture/clean-up/history", "/lead-capture/scheduled-tasks"):
        assert client.get(url, headers=nobody).status_code == 403


def test_the_background_part_of_a_run_now_stays_with_its_company(db, monkeypatch):
    from app.workflow_engine import worker

    _install(db, TENANT_B)
    _turn_on(db, TENANT_B)
    mine = [_seed(db, n=n, days=400) for n in (1, 2)]
    theirs = _seed(db, n=3, days=400, tenant=TENANT_B)
    queued = []
    monkeypatch.setattr(worker.settings, "celery_task_always_eager", False)
    monkeypatch.setattr(worker.lead_capture_clean_up_due, "apply_async", lambda *a, **k: queued.append(k["kwargs"]))
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 0)
    worker.lead_capture_clean_up_due(tenant_id=DEFAULT_TENANT_ID)
    assert queued == [{"tenant_id": DEFAULT_TENANT_ID}]
    monkeypatch.setattr(clean_up_service, "RUN_BUDGET_SECONDS", 200)
    worker.lead_capture_clean_up_due(**queued[0])
    for row in (*mine, theirs):
        db.refresh(row)
    assert all(_is_clean(row) for row in mine) and not _is_clean(theirs)


def test_a_suspended_company_keeps_its_data(db):
    from app.models.tenant import Tenant

    _install(db, TENANT_B)
    _turn_on(db, TENANT_B)
    lead = _seed(db, n=1, days=400, tenant=TENANT_B)
    tenant = db.get(Tenant, TENANT_B)
    status = next(s for s in db.query(type(tenant.status)).all() if s.entity_type == tenant.status.entity_type and s.blocks_access)
    tenant.status_id = status.id
    db.commit()
    assert not tenant.signin_allowed
    clean_up_service.run_due(db, now=NOW)
    db.refresh(lead)
    assert not _is_clean(lead) and clean_up_service.count_due(db, now=NOW).leads == 0


def test_history_never_names_someone_of_another_company(client, off):
    from app.models.user import User

    _install(off, TENANT_B)
    off.add(User(id="other-user", tenant_id=TENANT_B, email="other@example.com", name="Other Person", password="x"))
    off.commit()
    clean_up_service.save_setting(off, DEFAULT_TENANT_ID, enabled=True, days=90, user_id="other-user")
    assert _history(client, _login(client))[0]["who"] == "Removed user"


def test_run_now_answers_when_the_queue_is_down(client, db, monkeypatch, caplog):
    from app.workflow_engine import worker

    def down(*a, **k):
        raise ConnectionError("redis://user:secret@queue.example")

    monkeypatch.setattr(worker.lead_capture_clean_up_due, "apply_async", down)
    monkeypatch.setattr(clean_up_service, "BATCH_SIZE", 1)
    monkeypatch.setattr(clean_up_service, "RUN_NOW_BUDGET_SECONDS", 0)
    _seed(db, n=1, days=400), _seed(db, n=2, days=400)
    headers = _login(client)
    assert client.post(RUN, headers=headers).status_code == 200
    assert _history(client, headers)[0]["to"] == "1 lead deleted, more to go"
    assert "secret" not in caplog.text and "ConnectionError" in caplog.text


def test_a_run_now_is_in_the_history_before_it_deletes(client, db, monkeypatch):
    seen = []

    def look(session, *a, **k):
        session.rollback()  # only what is saved counts: the worker may be killed here
        seen.extend((r.action, r.to) for r in clean_up_service.history(session, DEFAULT_TENANT_ID).data[:1])
        return clean_up_service.CleanUpResult(0, 0, False, 0)

    monkeypatch.setattr(clean_up_service, "run_due", look)
    headers = _login(client)
    assert client.post(RUN, headers=headers).status_code == 200
    assert seen == [("Run now", "Started")]
    assert [r["to"] for r in _history(client, headers) if r["action"] == "Run now"] == ["0 leads deleted"]
