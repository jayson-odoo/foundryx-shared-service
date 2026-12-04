"""PLANNER-3D-PUB-S3 red tests: Save, lead with consent, share link (public design routes).

UAC: documentation/plans/planner3d-public/s3-save-lead-share-acceptance-criteria.md (S3-AC-10..19).
Contract: documentation/planner3d/module-contract.md 5.5 and 7.3.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.config import settings
from app.secrets import decrypt_secret
from tests.conftest import DEFAULT_TENANT_ID
from tests.planner3d_helpers import TENANT_B, err_code, login, p3, staff, worker_token  # noqa: F401
from tests.test_planner3d_public import _company, _connection, _row, crm, dev_env, prod_env  # noqa: F401

from modules.planner3d.models import P3Delivery, P3Design, P3Settings
from modules.planner3d.services import events_service

CODE = "Acme-Bath"
BASE = f"/public/planner3d/{CODE}"
SENTENCE = "I agree to Acme Bathrooms contacting me about this design."


def _payload(**over):
    body = {
        "ref": "K7QX2",
        "person": {"name": "Test Person", "mobile": "+60 12-000 0000", "email": "person@example.com"},
        "consent": {"contact": True},
        "room": {"shape": "rectangle", "widthMm": 2400, "lengthMm": 1800, "heightMm": 2600},
        "lines": [{"lineId": "i1", "productCode": "SMP-VAN-80", "quantity": 1, "zone": None}],
        # The page's own scene shape (service_frontend/lib/planner3d/room.ts `Design`).
        "scene": {
            "room": {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2600},
            "openings": [],
            "items": [{
                "id": "i1", "code": "SMP-VAN-80", "categoryCode": "vanity", "alongMm": 800, "depthMm": 460,
                "heightMm": 850, "mountMm": 0, "x": 400, "z": 230, "rotation": 0, "wall": "north",
            }],
        },
    }
    body.update(over)
    return body


@pytest.fixture
def sent(monkeypatch):
    from app.services import webhook_post

    calls = []

    def fake_post(url, *, content, headers, timeout):
        calls.append({"url": url, "body": content, "headers": headers})
        return webhook_post.PostReply(status_code=200)

    monkeypatch.setattr(events_service, "_post", fake_post)
    monkeypatch.setattr(events_service, "_check_address", lambda url, budget: budget)
    return calls


@pytest.fixture
def planner(client, p3, dev_env):
    _company(p3)
    return p3


def _save(client, body=None, **over):
    return client.post(f"{BASE}/designs", json=body if body is not None else _payload(**over))


def _designs(sf):
    db = sf()
    try:
        return db.query(P3Design).all()
    finally:
        db.close()


# ── S3-AC-10 save ───────────────────────────────────────────────────────────

def test_ac10_save_stores_the_design_and_answers_token_and_link(client, planner):
    res = _save(client)
    assert res.status_code == 201, res.text
    body = res.json()
    assert set(body) == {"designId", "revision", "editToken", "shareUrl"}
    assert body["revision"] == 1
    assert body["designId"].startswith("dsn_") and len(body["designId"]) >= 4 + 22
    assert len(body["editToken"]) >= 22
    assert body["shareUrl"].endswith(f"/p/{CODE}/planner?design={body['designId']}&ref=K7QX2")
    rows = _designs(planner)
    assert len(rows) == 1
    row = rows[0]
    assert row.tenant_id == DEFAULT_TENANT_ID and row.revision == 1 and row.planner_code == "K7QX2"
    assert body["editToken"] not in (row.edit_token_hash or "")
    assert row.consent_json["contact"] is True and row.consent_json["marketing"] is False
    assert row.consent_json["text"] == SENTENCE
    assert row.lines_json == [{"lineId": "i1", "productCode": "SMP-VAN-80", "quantity": 1, "zone": None}]


def test_ac10_share_url_without_ref(client, planner):
    body = _save(client, ref=None).json()
    assert body["shareUrl"].endswith(f"/p/{CODE}/planner?design={body['designId']}")
    assert _designs(planner)[0].planner_code is None


def test_ac10_bad_ref_is_dropped_not_refused(client, planner):
    res = _save(client, ref="bad ref!")
    assert res.status_code == 201
    assert _designs(planner)[0].planner_code is None


# ── S3-AC-16 person data ────────────────────────────────────────────────────

def test_ac16_person_is_encrypted_and_mobile_normalised(client, planner):
    _save(client)
    row = _designs(planner)[0]
    assert "Test Person" not in json.dumps(row.consent_json)
    assert "Test Person" not in (row.person_encrypted or "")
    person = decrypt_secret(row.person_encrypted)
    assert person == {"name": "Test Person", "mobile": "+60120000000", "email": "person@example.com"}


def test_ac16_local_mobile_without_country_code_is_kept_as_typed(client, planner):
    # No default country is assumed (the CRM knows its market); only a "+" number is E.164.
    _save(client, person={"name": "A", "mobile": "012-000 0000", "email": ""})
    person = decrypt_secret(_designs(planner)[0].person_encrypted)
    assert person["mobile"] == "012-000 0000" and person["email"] is None


# ── S3-AC-11 refusals ───────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "over",
    [
        {"consent": {"contact": False}},
        {"consent": {}},
        {"person": {"name": " ", "mobile": "0120000000"}},
        {"person": {"name": "A", "mobile": ""}},
        {"person": {"name": "A", "mobile": "12345"}},
        {"person": {"name": "A", "mobile": "call me maybe"}},
        {"person": {"name": "A", "mobile": "0120000000", "email": "not-an-email"}},
        {"lines": []},
        {"lines": [{"lineId": "i1", "productCode": "SMP-VAN-80", "quantity": 0}]},
        {"room": {"shape": "rectangle", "widthMm": 100, "lengthMm": 1800, "heightMm": 2600}},
        {"scene": {"blob": "x" * (512 * 1024 + 10)}},
    ],
)
def test_ac11_bad_save_is_422_and_stores_nothing(client, planner, over):
    res = _save(client, **over)
    assert res.status_code == 422, res.text
    assert _designs(planner) == []


def test_ac11_consent_refusal_names_the_field(client, planner):
    res = _save(client, consent={"contact": False})
    assert res.json()["error"]["details"]["fields"] == ["consent"]


def test_ac11_malformed_json_is_422(client, planner):
    res = client.post(f"{BASE}/designs", content=b"{nope", headers={"Content-Type": "application/json"})
    assert res.status_code == 422


# ── S3-AC-12 catalogue check ────────────────────────────────────────────────

def test_ac12_unknown_code_is_422_with_the_codes(client, planner):
    res = _save(client, lines=[
        {"lineId": "a", "productCode": "SMP-VAN-80", "quantity": 1},
        {"lineId": "b", "productCode": "GONE-1", "quantity": 1},
        {"lineId": "c", "productCode": "SMP-TAP-01", "quantity": 1},  # no model: not placeable
    ])
    assert res.status_code == 422
    assert err_code(res) == "unavailable_products"
    assert res.json()["error"]["details"]["unavailableCodes"] == ["GONE-1", "SMP-TAP-01"]
    assert _designs(planner) == []


def test_ac12_crm_down_is_503_and_stores_nothing(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["status"] = 500
    res = _save(client)
    assert res.status_code == 503 and err_code(res) == "catalogue_unavailable"
    assert _designs(p3) == []


def test_ac12_crm_codes_checked_against_the_company_catalogue(client, p3, crm, prod_env):
    _company(p3)
    _connection(p3)
    crm["pages"] = lambda offset: [_row(1)] if offset == 0 else []
    ok = _save(client, lines=[{"lineId": "a", "productCode": "P1", "quantity": 2}], scene={"items": [{"code": "P1"}]})
    assert ok.status_code == 201, ok.text
    assert all(c.url.params.get("company") == CODE for c in crm["calls"])


# ── S3-AC-13 save again ─────────────────────────────────────────────────────

def test_ac13_put_with_token_bumps_revision(client, planner):
    first = _save(client).json()
    res = client.put(
        f"{BASE}/designs/{first['designId']}",
        json=_payload(lines=[{"lineId": "i1", "productCode": "SMP-VAN-60", "quantity": 1}], scene={"items": [{"code": "SMP-VAN-60"}]}),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["revision"] == 2 and body["designId"] == first["designId"]
    assert body["editToken"] == first["editToken"]
    row = _designs(planner)[0]
    assert row.revision == 2 and row.lines_json[0]["productCode"] == "SMP-VAN-60"


@pytest.mark.parametrize("token", [None, "wrong-token-0000000000000"])
def test_ac13_put_without_the_right_token_is_404(client, planner, token):
    first = _save(client).json()
    headers = {"X-Planner3d-Edit-Token": token} if token else {}
    res = client.put(f"{BASE}/designs/{first['designId']}", json=_payload(), headers=headers)
    assert res.status_code == 404 and err_code(res) == "not_found"
    assert _designs(planner)[0].revision == 1


def test_ac13_put_under_another_company_is_404(client, planner):
    _company(planner, code="Other-Co", name="Other")
    first = _save(client).json()
    res = client.put(
        f"/public/planner3d/Other-Co/designs/{first['designId']}",
        json=_payload(),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.status_code == 404


# ── S3-AC-14 share link read ────────────────────────────────────────────────

def test_ac14_get_returns_the_scene_never_the_person(client, planner):
    first = _save(client).json()
    res = client.get(f"{BASE}/designs/{first['designId']}")
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"designId", "revision", "ref", "room", "lines", "scene", "savedAt"}
    assert body["ref"] == "K7QX2" and body["revision"] == 1
    assert body["scene"]["items"][0]["code"] == "SMP-VAN-80"
    text = json.dumps(body)
    assert "Test Person" not in text and "person@example.com" not in text and first["editToken"] not in text
    assert body["savedAt"].endswith("Z")


def test_ac14_unknown_and_other_company_design_is_404(client, planner):
    _company(planner, code="Other-Co", name="Other")
    first = _save(client).json()
    assert client.get(f"{BASE}/designs/dsn_nope").status_code == 404
    res = client.get(f"/public/planner3d/Other-Co/designs/{first['designId']}")
    assert res.status_code == 404 and err_code(res) == "not_found"


def test_ac14_other_tenant_design_is_404(client, planner):
    first = _save(client).json()
    db = planner()
    try:
        row = db.query(P3Design).first()
        row.tenant_id = TENANT_B
        db.commit()
    finally:
        db.close()
    assert client.get(f"{BASE}/designs/{first['designId']}").status_code == 404


# ── S3-AC-15 design.saved ───────────────────────────────────────────────────

def _receiver(client, staff_headers, events, url="https://crm.example.test/api/v1/public/planner/events"):
    res = client.post("/planner3d/receivers", json={"url": url, "events": events}, headers=staff_headers)
    assert res.status_code == 201, res.text
    return res.json()


def test_ac15_save_pushes_a_signed_design_saved_event(client, planner, staff, sent):
    receiver = _receiver(client, staff, ["design.saved"])
    _receiver(client, staff, ["model.ready"], url="https://crm.example.test/other")
    first = _save(client).json()
    assert len(sent) == 1
    call = sent[0]
    assert call["headers"]["X-Planner3d-Event"] == "design.saved"
    assert events_service.verify(receiver["secret"], call["headers"]["X-Planner3d-Signature"], call["body"])
    env = json.loads(call["body"])
    assert env["type"] == "design.saved"
    data = env["data"]
    assert data["designId"] == first["designId"] and data["revision"] == 1
    assert data["tenant"] == "default" and data["company"] == CODE and data["plannerCode"] == "K7QX2"
    assert data["shareUrl"] == first["shareUrl"]
    assert data["person"] == {"name": "Test Person", "mobile": "+60120000000", "email": "person@example.com"}
    assert data["consent"]["contact"] is True and data["consent"]["marketing"] is False
    assert data["consent"]["text"] == SENTENCE and data["consent"]["acceptedAt"].endswith("Z")
    assert data["room"] == {"shape": "rectangle", "widthMm": 2400, "lengthMm": 1800, "heightMm": 2600}
    assert data["lines"] == [{"productCode": "SMP-VAN-80", "quantity": 1, "zone": None}]
    assert "editToken" not in call["body"].decode()


def test_ac15_save_again_pushes_revision_2_with_a_new_event_id(client, planner, staff, sent):
    _receiver(client, staff, ["design.saved"])
    first = _save(client).json()
    client.put(
        f"{BASE}/designs/{first['designId']}", json=_payload(),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    envs = [json.loads(c["body"]) for c in sent]
    assert [e["data"]["revision"] for e in envs] == [1, 2]
    assert envs[0]["id"] != envs[1]["id"]


def test_ac15_one_event_id_across_receivers_and_body_encrypted(client, planner, staff, sent):
    _receiver(client, staff, ["design.saved"])
    _receiver(client, staff, ["design.saved"], url="https://crm.example.test/two")
    _save(client)
    db = planner()
    try:
        rows = db.query(P3Delivery).all()
        assert len(rows) == 2 and len({r.event_id for r in rows}) == 1
        assert all("Test Person" not in r.body_encrypted for r in rows)
        assert all(r.event == "design.saved" and r.job_id is None for r in rows)
    finally:
        db.close()


def test_ac15_no_receiver_still_saves(client, planner, sent):
    assert _save(client).status_code == 201
    assert sent == []


# ── S3-AC-17 honeypot ───────────────────────────────────────────────────────

def test_ac17_honeypot_stores_nothing_and_answers_a_normal_shape(client, planner, staff, sent):
    _receiver(client, staff, ["design.saved"])
    res = _save(client, _hp_company="bot")
    assert res.status_code == 201
    body = res.json()
    assert set(body) == {"designId", "revision", "editToken", "shareUrl"}
    assert body["designId"].startswith("dsn_")
    assert _designs(planner) == [] and sent == []
    assert client.get(f"{BASE}/designs/{body['designId']}").status_code == 404


# ── S3-AC-18 limits ─────────────────────────────────────────────────────────

def test_ac18_save_is_limited_per_ip(client, planner, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_save_max_requests", 2)
    codes = [_save(client).status_code for _ in range(3)]
    assert codes == [201, 201, 429]
    assert client.get(f"{BASE}/config").status_code == 200  # reading is a different bucket


def test_ac18_refused_save_counts_too(client, planner, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_save_max_requests", 2)
    _save(client, consent={"contact": False})
    _save(client, consent={"contact": False})
    res = _save(client)
    assert res.status_code == 429 and err_code(res) == "rate_limited"


def test_ac18_daily_tenant_budget(client, planner):
    db = planner()
    try:
        db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).first().public_daily_saves = 1
        db.commit()
    finally:
        db.close()
    assert _save(client).status_code == 201
    res = _save(client)
    assert res.status_code == 429 and err_code(res) == "rate_limited"
    assert len(_designs(planner)) == 1


def test_ac18_yesterdays_saves_do_not_count(client, planner):
    db = planner()
    try:
        db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).first().public_daily_saves = 1
        db.commit()
    finally:
        db.close()
    assert _save(client).status_code == 201
    db = planner()
    try:
        row = db.query(P3Design).first()
        row.created_at = datetime.now(timezone.utc) - timedelta(days=2)
        db.commit()
    finally:
        db.close()
    assert _save(client).status_code == 201


def test_ac18_default_daily_budget_is_200(planner):
    from modules.planner3d.models import DEFAULT_PUBLIC_DAILY_SAVES

    assert DEFAULT_PUBLIC_DAILY_SAVES == 200


# ── S3-AC-19 consent sentence ───────────────────────────────────────────────

def test_ac19_config_carries_the_consent_sentence(client, planner):
    body = client.get(f"{BASE}/config").json()
    assert body["consentText"] == SENTENCE
    assert CODE not in body["consentText"]


def test_ac19_marketing_can_be_sent_and_defaults_false(client, planner):
    _save(client, consent={"contact": True, "marketing": True})
    assert _designs(planner)[0].consent_json["marketing"] is True


# ── uniform 404 also covers the design routes ───────────────────────────────

def test_design_routes_on_an_unknown_company_are_404(client, planner):
    assert client.post("/public/planner3d/nope/designs", json=_payload()).status_code == 404
    assert client.get("/public/planner3d/nope/designs/dsn_x").status_code == 404


# ── review round 1 (reviewer + security review) ─────────────────────────────

def test_r1_oversized_body_is_413_and_never_parsed(client, planner):
    big = b'{"scene": "' + b"x" * (700 * 1024) + b'"}'
    res = client.post(f"{BASE}/designs", content=big, headers={"Content-Type": "application/json"})
    assert res.status_code == 413 and err_code(res) == "body_too_large"
    assert _designs(planner) == []


def test_r1_unknown_company_is_404_before_the_body_is_read(client, planner):
    res = client.post("/public/planner3d/nope/designs", content=b"{nope", headers={"Content-Type": "application/json"})
    assert res.status_code == 404


def test_r1_throttled_ip_is_refused_before_the_body(client, planner, monkeypatch):
    monkeypatch.setattr(settings, "throttle_planner3d_save_max_requests", 1)
    _save(client)
    res = client.post(f"{BASE}/designs", content=b"{nope", headers={"Content-Type": "application/json"})
    assert res.status_code == 429


def test_r1_honeypot_answer_matches_a_real_answer_shape(client, planner):
    real = _save(client).json()
    fake = _save(client, _hp_company="bot").json()
    assert fake["shareUrl"].split("?")[0] == real["shareUrl"].split("?")[0]
    assert fake["shareUrl"].endswith("&ref=K7QX2")


def test_r1_honeypot_with_a_bad_body_is_refused_like_any_bad_body(client, planner):
    res = _save(client, _hp_company="bot", consent={"contact": False})
    assert res.status_code == 422


def test_r1_scene_items_must_be_products_of_the_lines(client, planner):
    res = _save(client, scene={"items": [{"id": "x", "code": "NOT-IN-LINES"}]})
    assert res.status_code == 422
    assert res.json()["error"]["details"]["fields"] == ["scene"]


def test_r1_design_404_reads_like_an_unknown_page(client, planner):
    unknown_company = client.get("/public/planner3d/nope/designs/dsn_x").json()
    unknown_design = client.get(f"{BASE}/designs/dsn_x").json()
    assert unknown_company == unknown_design


def test_r1_consent_sentence_stored_equals_config(client, planner):
    shown = client.get(f"{BASE}/config").json()["consentText"]
    _save(client)
    assert _designs(planner)[0].consent_json["text"] == shown


# ── review round 2 ──────────────────────────────────────────────────────────

def test_r2_honeypot_answers_like_a_real_save_when_a_product_is_gone(client, planner):
    """A bot is refused exactly as a person would be: the honeypot must not tell it apart."""
    lines = [{"lineId": "b", "productCode": "GONE-1", "quantity": 1}]
    real = _save(client, lines=lines, scene=None)
    bot = _save(client, lines=lines, scene=None, _hp_company="bot")
    assert real.status_code == bot.status_code == 422
    assert err_code(bot) == "unavailable_products"
    assert _designs(planner) == []


def test_r2_honeypot_answers_like_a_real_save_over_the_daily_budget(client, planner):
    db = planner()
    try:
        db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).first().public_daily_saves = 1
        db.commit()
    finally:
        db.close()
    assert _save(client).status_code == 201
    bot = _save(client, _hp_company="bot")
    assert bot.status_code == 429 and err_code(bot) == "rate_limited"
    assert len(_designs(planner)) == 1


def test_r2_save_again_checks_the_catalogue_before_locking_the_design(client, planner, monkeypatch):
    """The CRM catalogue call can take seconds: it must not run while the design row is locked."""
    from modules.planner3d.services import design_service

    first = _save(client).json()
    order = []
    real_find, real_check = design_service._find, design_service._check_catalogue
    monkeypatch.setattr(design_service, "_find", lambda *a, **k: order.append(("find", k.get("lock"))) or real_find(*a, **k))
    monkeypatch.setattr(design_service, "_check_catalogue", lambda *a, **k: order.append(("catalogue", None)) or real_check(*a, **k))
    res = client.put(
        f"{BASE}/designs/{first['designId']}", json=_payload(),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.status_code == 200
    assert order.index(("catalogue", None)) < order.index(("find", True))
