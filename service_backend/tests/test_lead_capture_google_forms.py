"""Google Forms as a lead source: sign-in, connect, reading, a changed form and
the import of old answers. ``FakeGoogle`` answers the token, user and Forms API
calls; no call leaves the sandbox. Fake data only.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote

import httpx
import pytest
from sqlalchemy.exc import DataError

from app.models import DEFAULT_TENANT_ID, PLATFORM_TENANT_ID, Connection
from app.secrets import decrypt_secret, encrypt_secret
from modules.lead_capture import google_forms, google_forms_app, google_oauth, mapping
from modules.lead_capture.models import LcConnectSession, LcLead, LcSource
from modules.lead_capture.services import (
    backfill_service,
    clean_up_service,
    connect_session_service,
    google_forms_service,
    key_service,
    leadgen_service,
    source_service,
)
from tests.test_lead_capture_lc import ORIGIN, _gw, _key_with_origins, _wizard
from tests.test_lead_capture_prototype import (  # noqa: F401 - pytest fixtures
    TENANT_B,
    _fake_realtime,
    _key,
    _leads,
    _login,
    _second_tenant,
    lc,
    posts,
)

WIZ = "/public/lead-capture/wizard"
GW = "/api/v1/lead-capture"
FORM = "1FAIpQLSd_form-ID_0123456789abcdefghijklmnop"
CLIENT_ID = "123456789012-abcdef.apps.googleusercontent.com"
ACCESS, REFRESH = "ya29.FORMS-access-secret", "1//FORMS-refresh-secret"
ANSWER = "Zyxwv Unique Answer"
Q_NAME, Q_PHONE, Q_WANT, Q_ROW, Q_FILE = "aa01", "aa02", "aa03", "aa04", "aa05"
T0 = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


def _z(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%S.123456789Z")


def _text(*values):
    return {"textAnswers": {"answers": [{"value": v} for v in values]}}


def _response(rid: str, at: datetime, answers=None, **extra) -> dict:
    answers = answers if answers is not None else {Q_NAME: _text(ANSWER), Q_PHONE: _text("+15550100001")}
    return {
        "responseId": rid,
        "createTime": _z(at),
        "lastSubmittedTime": _z(at),
        "answers": {k: {"questionId": k, **v} for k, v in answers.items()},
        **extra,
    }


def _item(title, key, **kind):
    return {"title": title, "questionItem": {"question": {"questionId": key, **(kind or {"textQuestion": {}})}}}


class FakeGoogle:
    def __init__(self):
        self.calls: list = []
        self.scope = f"openid https://www.googleapis.com/auth/userinfo.email {google_forms.FILE_SCOPE}"
        self.title = "Showroom enquiry"
        self.email_collection = "DO_NOT_COLLECT"
        self.items = [
            _item("Your name", Q_NAME),
            _item("Mobile number", Q_PHONE),
            _item("Looking for", Q_WANT, choiceQuestion={"type": "CHECKBOX", "options": [{"value": "Kitchen"}, {"value": "Bath"}, {"isOther": True}]}),
            {
                "title": "Rate us",
                "questionGroupItem": {
                    "questions": [{"questionId": Q_ROW, "rowQuestion": {"title": "Speed"}}],
                    "grid": {"columns": {"type": "RADIO", "options": [{"value": "Good"}, {"value": "Bad"}]}},
                },
            },
            _item("Your plan", Q_FILE, fileUploadQuestion={"folderId": "f"}),
            {"title": "Only words", "textItem": {}},
        ]
        self.responses: list = []
        self.page_size = 100
        self.form_answer = None  # (status, body) override
        self.responses_answer = None
        self.token_answer = None
        self.on_page = None  # called with the page number before it is answered

    def paths(self, end=""):
        return [c.url.path for c in self.calls if c.url.path.endswith(end)]

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url == google_oauth.TOKEN_URL:
            form = parse_qs(request.content.decode())
            assert form["client_id"] == [CLIENT_ID] and form["client_secret"] == ["forms-client-secret"]
            if self.token_answer:
                return httpx.Response(self.token_answer[0], json=self.token_answer[1])
            body = {"access_token": ACCESS, "expires_in": 3599, "scope": self.scope}
            if form["grant_type"] == ["authorization_code"]:
                body["refresh_token"] = REFRESH
            return httpx.Response(200, json=body)
        if url == google_oauth.USERINFO_URL:
            return httpx.Response(200, json={"email": "person@example.com"})
        assert request.headers["authorization"] == f"Bearer {ACCESS}" and ACCESS not in url
        if request.url.path == f"/v1/forms/{FORM}":
            if self.form_answer:
                return httpx.Response(self.form_answer[0], json=self.form_answer[1])
            return httpx.Response(200, json={
                "formId": FORM, "info": {"title": self.title}, "items": self.items,
                "settings": {"emailCollectionType": self.email_collection},
            })
        if request.url.path == f"/v1/forms/{FORM}/responses":
            if self.responses_answer:
                return httpx.Response(self.responses_answer[0], json=self.responses_answer[1])
            rows = self.responses
            wanted = request.url.params.get("filter")
            if wanted:
                since = google_forms.parse_time(unquote(wanted).removeprefix("timestamp >= "))
                rows = [r for r in rows if google_forms.parse_time(r["lastSubmittedTime"]) >= since]
            start = int(request.url.params.get("pageToken") or 0)
            if self.on_page:
                self.on_page(start // self.page_size)
            body = {"responses": rows[start:start + self.page_size]}
            if start + self.page_size < len(rows):
                body["nextPageToken"] = str(start + self.page_size)
            return httpx.Response(200, content=json.dumps(body))  # escaped, as Google sends it
        return httpx.Response(404, json={"error": {"code": 404, "status": "NOT_FOUND"}})


def _save_app(session_factory, switch="on", client_id=CLIENT_ID, secret="forms-client-secret", key="picker-browser-key"):
    """The platform tenant's Google Forms connection, as the page saves it."""
    with session_factory() as db:
        db.query(Connection).filter(Connection.provider == google_forms_app.PROVIDER).delete()
        db.add(
            Connection(
                tenant_id=PLATFORM_TENANT_ID, provider=google_forms_app.PROVIDER, type="google_forms", name="Google Forms",
                config_json={"switch": switch, "clientId": client_id},
                credentials_json=encrypt_secret({"clientSecret": secret, "pickerApiKey": key}),
            )
        )
        db.commit()


@pytest.fixture
def practice(lc):  # noqa: F811
    _save_app(lc, "practice", "", "", "")


@pytest.fixture
def google(monkeypatch, lc):  # noqa: F811
    fake = FakeGoogle()
    _save_app(lc)
    monkeypatch.setattr(
        google_forms.GoogleFormsClient, "_http", lambda self: httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    return fake


@pytest.fixture
def crm(client, lc, posts):  # noqa: F811
    """A product with a key, its allowed origin, and both events subscribed."""
    key, _ = _key_with_origins(client, _login(client))
    res = client.post(
        f"{GW}/webhooks",
        json={"url": "https://consumer.example/leads", "events": ["lead.created", "source.updated"]},
        headers=_gw(key),
    )
    assert res.status_code == 201, res.text
    return key


def _sign_in(client, wiz):
    return client.post(f"{WIZ}/google-forms/login", json={"code": "code-1", "redirectUri": f"{ORIGIN}/cb"}, headers=wiz)


def _connect(client, key, form=FORM, **session) -> dict:
    wiz = _wizard(client, key, channel="google_forms", stopAfter="forms", **session)
    assert _sign_in(client, wiz).status_code == 204
    res = client.post(f"{WIZ}/google-forms/connect", json={"formId": form}, headers=wiz)
    assert res.status_code == 200, res.text
    return res.json()


def _connected_at(session_factory, source_id: str, at: datetime) -> None:
    """Move the connect time (and the cursor) back to ``at``."""
    with session_factory() as db:
        row = db.get(LcSource, source_id)
        row.config_json = {**row.config_json, "joinedAt": at.isoformat()}
        row.cursor_at = at
        db.commit()


def _run(session_factory, source_id: str) -> int:
    with session_factory() as db:
        return backfill_service.backfill_source(db, source_id)


def _row(session_factory, source_id: str) -> LcSource:
    with session_factory() as db:
        row = db.get(LcSource, source_id)
        db.expunge(row)
        return row


def _sent(posts, event: str) -> list:  # noqa: F811
    bodies = [json.loads(p["body"]) for p in posts]
    return [b["data"] for b in bodies if b["type"] == event]


def _changes(posts) -> list:  # noqa: F811
    return [d["change"] for d in _sent(posts, "source.updated")]


# ── the switch and the channel (A1, A2, D7) ─────────────────────────────────

def test_switched_off_everything_is_as_today(client, lc):  # noqa: F811
    """D7: the channel list byte for byte, and no door is open."""
    key, _ = _key_with_origins(client, _login(client))
    assert client.get(f"{GW}/channels", headers=_gw(key)).json() == {
        "data": [
            {"key": "facebook", "label": "Facebook", "setup": "automatic"},
            {"key": "google", "label": "Google Ads", "setup": "guided"},
        ]
    }
    res = client.post(f"{GW}/connect-sessions", json={"returnOrigin": ORIGIN, "channel": "google_forms"}, headers=_gw(key))
    assert res.status_code == 409 and res.json()["error"]["code"] == "channel_unavailable"
    wiz = _wizard(client, key)
    assert client.get(f"{WIZ}/context", headers=wiz).json()["googleFormsLogin"]["available"] is False
    assert _sign_in(client, wiz).json()["error"]["code"] == "channel_unavailable"
    with lc() as db:
        assert google_forms_service.run_due(db) == 0


def test_the_channel_appears_with_the_switch(client, lc, practice):  # noqa: F811
    key = _key(client, _login(client))
    assert client.get(f"{GW}/channels", headers=_gw(key)).json()["data"][-1] == {
        "key": "google_forms", "label": "Google Forms", "setup": "automatic",
    }


def test_the_staff_list_reads_the_same_channels(client, lc, practice):  # noqa: F811
    staff = _login(client)
    keys = lambda: [c["key"] for c in client.get("/lead-capture/channels", headers=staff).json()["data"]]  # noqa: E731
    assert keys() == ["facebook", "google", "google_forms"]
    _save_app(lc, "off")
    assert keys() == ["facebook", "google"]
    assert client.get("/lead-capture/channels").status_code == 401


# ── connect sessions (A3) ───────────────────────────────────────────────────

@pytest.mark.parametrize(
    "body, status, code",
    [
        ({"channel": "tiktok"}, 409, "channel_unavailable"),
        ({"channel": ""}, 409, "channel_unavailable"),
        ({"stopAfter": "fields"}, 422, "invalid_stop_after"),
        ({"stopAfter": ""}, 422, "invalid_stop_after"),
    ],
)
def test_connect_session_refuses_other_values(client, lc, practice, body, status, code):  # noqa: F811
    key, _ = _key_with_origins(client, _login(client))
    res = client.post(f"{GW}/connect-sessions", json={"returnOrigin": ORIGIN, **body}, headers=_gw(key))
    assert (res.status_code, res.json()["error"]["code"]) == (status, code)


def test_the_page_is_told_its_channel_and_where_to_end(client, lc, google):  # noqa: F811
    key, _ = _key_with_origins(client, _login(client))
    ctx = client.get(f"{WIZ}/context", headers=_wizard(client, key, channel="google_forms", stopAfter="forms")).json()
    assert (ctx["channel"], ctx["stopAfter"]) == ("google_forms", "forms")
    assert ctx["googleFormsLogin"] == {
        "available": True, "simulated": False, "clientId": CLIENT_ID,
        "scopes": ["openid", "email", "https://www.googleapis.com/auth/drive.file"],
    }
    plain = client.get(f"{WIZ}/context", headers=_wizard(client, key)).json()
    assert plain["channel"] is None and plain["stopAfter"] is None


def test_staff_can_open_the_page_on_a_channel(client, lc, practice):  # noqa: F811
    res = client.post("/lead-capture/connect-sessions", json={"channel": "google_forms", "stopAfter": "forms"}, headers=_login(client))
    assert res.status_code == 201, res.text
    with lc() as db:
        row = db.query(LcConnectSession).one()
        assert (row.channel, row.stop_after) == ("google_forms", "forms")


# ── sign in and connect (A3, A4, A12) ───────────────────────────────────────

def test_sign_in_gives_the_page_a_short_token_and_keeps_the_rest(client, crm, google, lc):  # noqa: F811
    wiz = _wizard(client, crm)
    early = client.post(f"{WIZ}/google-forms/picker", headers=wiz)
    assert (early.status_code, early.json()["error"]["code"]) == (409, "LOGIN_REQUIRED")
    signed = _sign_in(client, wiz)
    assert signed.status_code == 204 and not signed.content
    res = client.post(f"{WIZ}/google-forms/picker", headers=wiz)
    assert res.json() == {
        "accessToken": ACCESS, "forms": [], "pickerApiKey": "picker-browser-key", "projectNumber": "123456789012",
    }
    assert res.headers["cache-control"] == "no-store" and REFRESH not in res.text
    with lc() as db:
        row = db.query(LcConnectSession).one()
        assert REFRESH not in row.google_forms_encrypted
        assert decrypt_secret(row.google_forms_encrypted)["refreshToken"] == REFRESH
        assert row.google_encrypted is None  # never read as a Google Ads sign-in


def test_sign_in_without_the_file_permission_is_refused(client, crm, google):
    google.scope = "openid email"
    res = _sign_in(client, _wizard(client, crm))
    assert (res.status_code, res.json()["error"]["code"]) == (400, "PERMISSION_DECLINED")


def test_connect_makes_a_live_source(client, crm, google, lc, posts):  # noqa: F811
    source = _connect(client, crm)
    assert source["platform"] == "google_forms" and source["status"] == "LIVE"
    assert (source["pageId"], source["name"], source["formIds"]) == (FORM, "Showroom enquiry", [FORM])
    assert source["accountEmail"] == "person@example.com" and source["problem"] is None
    row = _row(lc, source["id"])
    assert REFRESH not in row.credentials_encrypted and decrypt_secret(row.credentials_encrypted)["googleRefreshToken"] == REFRESH
    assert _changes(posts) == ["connected"]
    listed = client.get(f"{GW}/sources", headers=_gw(crm))
    assert listed.json()["data"][0]["accountEmail"] == "person@example.com" and REFRESH not in listed.text
    test = client.post(f"{GW}/sources/{source['id']}/test-lead", json={"formId": FORM}, headers=_gw(crm))
    assert (test.status_code, test.json()["error"]["code"]) == (409, "not_supported")
    forms = client.get(f"{GW}/sources/{source['id']}/forms", headers=_gw(crm)).json()
    assert forms["formIds"] == [FORM] and [f["name"] for f in forms["data"]] == ["Showroom enquiry"]
    put = client.put(f"{GW}/sources/{source['id']}/forms", json={"formsMode": "all"}, headers=_gw(crm))
    assert (put.status_code, put.json()["error"]["code"]) == (409, "not_supported")


@pytest.mark.parametrize("which", ["form_answer", "responses_answer"])
@pytest.mark.parametrize(
    "answer, status, code",
    [
        ((403, {"error": {"status": "PERMISSION_DENIED"}}), 400, "google_refused"),
        ((404, {}), 400, "google_refused"),
        ((500, {}), 503, "google_unreachable"),
        ((403, {"error": {"details": [{"reason": "SERVICE_DISABLED"}]}}), 503, "google_unreachable"),
        ((401, {}), 409, "LOGIN_REQUIRED"),
    ],
)
def test_a_form_google_refuses_is_not_connected(client, crm, google, lc, which, answer, status, code):  # noqa: F811
    setattr(google, which, answer)
    wiz = _wizard(client, crm)
    _sign_in(client, wiz)
    res = client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=wiz)
    assert (res.status_code, res.json()["error"]["code"]) == (status, code) and res.json()["error"]["message"]
    with lc() as db:
        assert db.query(LcSource).count() == 0
    setattr(google, which, None)  # choose again, same sign-in
    if code != "LOGIN_REQUIRED":
        assert client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=wiz).status_code == 200


def test_connecting_the_same_form_again_keeps_the_source(client, crm, google, lc):  # noqa: F811
    first = _connect(client, crm)
    client.put(f"{GW}/sources/{first['id']}/field-map", json={"formId": FORM, "map": {Q_NAME: "name"}}, headers=_gw(crm))
    again = _connect(client, crm)
    assert again["id"] == first["id"] and again["fieldMap"] == {FORM: {Q_NAME: "name"}}
    client.delete(f"{GW}/sources/{first['id']}", headers=_gw(crm))
    gone = _row(lc, first["id"])
    assert gone.credentials_encrypted is None and gone.account_email is None
    third = _connect(client, crm)
    assert third["id"] == first["id"] and third["status"] == "LIVE"


def test_a_link_for_one_source_takes_only_its_form(client, crm, google, lc):  # noqa: F811
    source = _connect(client, crm)
    wiz = _wizard(client, crm, sourceId=source["id"])
    _sign_in(client, wiz)
    res = client.post(f"{WIZ}/google-forms/connect", json={"formId": "another-form"}, headers=wiz)
    assert (res.status_code, res.json()["error"]["code"]) == (409, "wrong_form")
    wrong = client.post(
        f"{GW}/connect-sessions", json={"returnOrigin": ORIGIN, "sourceId": source["id"], "channel": "facebook"}, headers=_gw(crm)
    )
    assert (wrong.status_code, wrong.json()["error"]["code"]) == (409, "wrong_channel")


def test_connect_needs_a_sign_in(client, crm, google):
    res = client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=_wizard(client, crm))
    assert (res.status_code, res.json()["error"]["code"]) == (409, "LOGIN_REQUIRED")


# ── reading (A5, A6, A7, A8) ────────────────────────────────────────────────

@pytest.fixture
def source(client, crm, google, lc, posts):  # noqa: F811
    """A source connected at T0, with the connect event already counted."""
    made = _connect(client, crm)
    _connected_at(lc, made["id"], T0)
    posts.clear()
    return made["id"]


def _three():
    return [_response(f"r{n}", T0 + timedelta(minutes=n)) for n in (1, 2, 3)]


def test_two_overlapping_runs_store_each_answer_once(crm, google, lc, posts, source, monkeypatch):  # noqa: F811
    """D1: the second run starts while the first is between pages (its claim
    looks stale), and both read the same three answers."""
    google.responses, google.page_size = _three(), 2
    monkeypatch.setattr(backfill_service, "STALE_CLAIM", timedelta(0))
    monkeypatch.setattr(google_forms, "PAGE_SIZE", 2)
    inner = []

    def second_run(page):
        if page == 1 and not inner:
            inner.append(None)
            inner[0] = _run(lc, source)

    google.on_page = second_run
    outer = _run(lc, source)
    assert outer + inner[0] == 3
    assert sorted(lead.platform_lead_id for lead in _leads(lc)) == ["r1", "r2", "r3"]
    assert len(_sent(posts, "lead.created")) == 3


def test_a_run_in_flight_is_not_doubled(google, lc, source):  # noqa: F811
    google.responses = _three()
    with lc() as db:
        assert backfill_service._claim(db, source, datetime.now(timezone.utc))
    assert _run(lc, source) == 0 and _leads(lc) == []


def test_a_run_that_dies_before_the_cursor_moves_repeats_nothing(google, lc, posts, source, monkeypatch):  # noqa: F811
    """D2."""
    google.responses = _three()
    finish = backfill_service._finish
    monkeypatch.setattr(backfill_service, "_finish", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("killed")))
    with pytest.raises(RuntimeError):
        _run(lc, source)
    monkeypatch.setattr(backfill_service, "_finish", finish)
    row = _row(lc, source)
    assert len(_leads(lc)) == 3 and row.cursor_at.replace(tzinfo=timezone.utc) == T0
    with lc() as db:  # the dead worker's claim has gone stale
        db.get(LcSource, source).backfill_started_at = None
        db.commit()
    google.responses.append(_response("r4", T0 + timedelta(minutes=4)))
    assert _run(lc, source) == 1
    assert len(_leads(lc)) == 4 and len(_sent(posts, "lead.created")) == 4
    assert _row(lc, source).cursor_at.replace(tzinfo=timezone.utc) > T0


def test_a_run_out_of_time_continues_from_the_same_point(google, lc, source, monkeypatch):  # noqa: F811
    google.responses = _three()
    monkeypatch.setattr(google_forms_service, "RUN_BUDGET_SECONDS", -1)
    assert _run(lc, source) == 0
    row = _row(lc, source)
    assert row.cursor_at.replace(tzinfo=timezone.utc) == T0 and row.backfill_last_error == google_forms_service.MORE_WAITING
    monkeypatch.setattr(google_forms_service, "RUN_BUDGET_SECONDS", 60)
    assert _run(lc, source) == 3 and _row(lc, source).backfill_last_error is None


def test_only_answers_after_the_connect_time_are_leads(google, lc, source):  # noqa: F811
    """The ten minutes of overlap never reach behind the connect time, and an
    old answer edited after it stays old."""
    edited = {**_response("old-edited", T0 - timedelta(days=1)), "lastSubmittedTime": _z(T0 + timedelta(minutes=1))}
    google.responses = [_response("old", T0 - timedelta(minutes=5)), edited, _response("new", T0 + timedelta(minutes=1))]
    assert _run(lc, source) == 1
    assert [lead.platform_lead_id for lead in _leads(lc)] == ["new"]


def test_an_edited_answer_stores_nothing_new(google, lc, source):  # noqa: F811
    """A6."""
    google.responses = [_response("r1", T0 + timedelta(minutes=1))]
    assert _run(lc, source) == 1
    google.responses[0]["lastSubmittedTime"] = _z(datetime.now(timezone.utc) + timedelta(minutes=1))
    google.responses[0]["answers"][Q_NAME] = _text("Changed")
    assert _run(lc, source) == 0 and len(_leads(lc)) == 1


def test_a_long_response_id_is_hashed(google, lc, source):  # noqa: F811
    long_id = "x" * 65
    google.responses = [_response(long_id, T0), _response("y" * 64, T0)]
    _run(lc, source)
    assert {lead.platform_lead_id for lead in _leads(lc)} == {hashlib.sha256(long_id.encode()).hexdigest(), "y" * 64}


def test_the_lead_body(client, crm, google, lc, posts, source):  # noqa: F811
    """A7, A8: words not ids in the notes, several values, a grid row, a file
    by name only, and the collected address in the email field."""
    google.email_collection = "VERIFIED"
    google.responses = [
        _response(
            "r1", T0 + timedelta(minutes=1),
            {
                Q_FILE: {"fileUploadAnswers": {"answers": [{"fileId": "secret-file-id", "fileName": "plan.pdf"}]}},
                Q_ROW: _text("Good"),
                Q_WANT: _text("Kitchen", "Bath"),
                Q_NAME: _text("Sample Person"),
                "gone": _text("left over"),
            },
            respondentEmail="lead@example.com",
        )
    ]
    client.put(f"{GW}/sources/{source}/field-map", json={"formId": FORM, "map": {Q_NAME: "name"}}, headers=_gw(crm))
    _run(lc, source)
    [body] = _sent(posts, "lead.created")
    assert (body["platform"], body["pageId"], body["formId"], body["formName"]) == ("google_forms", None, FORM, "Showroom enquiry")
    assert (body["createdAt"], body["isTest"], body["isBackfill"]) == ("2026-12-20T08:01:00.123456Z", False, False)
    assert body["answers"] == [
        {"key": Q_NAME, "label": "Your name", "values": ["Sample Person"]},
        {"key": Q_WANT, "label": "Looking for", "values": ["Kitchen", "Bath"]},
        {"key": Q_ROW, "label": "Rate us - Speed", "values": ["Good"]},
        {"key": Q_FILE, "label": "Your plan", "values": ["plan.pdf"]},
        {"key": "gone", "label": "Untitled question", "values": ["left over"]},
        {"key": "respondent_email", "label": "Email", "values": ["lead@example.com"]},
    ]
    assert body["fields"] == {
        "name": "Sample Person", "phone": None, "email": "lead@example.com",
        "notes": "Looking for: Kitchen, Bath\nRate us - Speed: Good\nYour plan: plan.pdf\nUntitled question: left over",
    }
    pulled = client.get(f"{GW}/leads", headers=_gw(crm)).json()["data"]
    assert pulled == [body]


def test_a_mapped_email_question_wins_over_the_collected_address():
    answers = [
        {"key": "q", "label": "Work email", "values": ["work@example.com"]},
        {"key": "respondent_email", "label": "Email", "values": ["home@example.com"]},
    ]
    fields, _ = mapping.map_answers(answers, {"q": "email"})
    assert fields["email"] == "work@example.com" and fields["notes"] == "Email: home@example.com"
    fields, _ = mapping.map_answers([{**answers[0], "values": []}, answers[1]], {"q": "email"})
    assert fields["email"] is None
    # Another platform's own question of that name stays as today.
    fields, _ = mapping.map_answers([{"key": "respondent_email", "values": ["a@example.com"]}])
    assert fields["email"] is None and fields["notes"] == "respondent_email: a@example.com"


@pytest.mark.parametrize("answer", [(429, {}), (503, {}), (403, {"error": {"details": [{"reason": "RATE_LIMIT_EXCEEDED"}]}})])
def test_a_busy_google_keeps_the_cursor_and_the_source(google, lc, posts, source, answer):  # noqa: F811
    google.responses = _three()
    google.responses_answer = answer
    assert _run(lc, source) == 0
    row = _row(lc, source)
    assert row.status == "LIVE" and row.cursor_at.replace(tzinfo=timezone.utc) == T0 and row.backfill_last_error
    assert _changes(posts) == []
    google.responses_answer = None
    assert _run(lc, source) == 3


def test_a_wrong_server_setting_never_asks_customers_to_sign_in_again(google, lc, posts, source):  # noqa: F811
    google.token_answer = (401, {"error": "invalid_client"})
    assert _run(lc, source) == 0
    assert _row(lc, source).status == "LIVE" and _changes(posts) == []


@pytest.mark.parametrize(
    "answer, status",
    [
        ((400, {"error": "unauthorized_client"}), "NEEDS_RECONNECT"),
        ((400, {"error": "a_word_google_may_choose"}), "NEEDS_RECONNECT"),
        ((401, {"error": "invalid_client"}), "LIVE"),  # a mistyped Client ID: ours to correct
        ((503, {"error": "backend_error"}), "LIVE"),
        ((429, {"error": "rate_limited"}), "LIVE"),
        ((400, {}), "LIVE"),
    ],
)
def test_a_changed_client_id_asks_to_reconnect(google, lc, posts, source, monkeypatch, answer, status):  # noqa: F811
    google.token_answer = answer
    # The same refusal with the client the sign-in was made with asks nobody.
    assert _run(lc, source) == 0 and _row(lc, source).status == "LIVE"
    monkeypatch.setitem(globals(), "CLIENT_ID", "999999999999-other.apps.googleusercontent.com")
    _save_app(lc, client_id=CLIENT_ID)
    assert _run(lc, source) == 0
    assert _row(lc, source).status == status
    assert _changes(posts) == (["needs_reconnect"] if status == "NEEDS_RECONNECT" else [])


def test_a_sign_in_made_before_the_client_id_changed_is_asked_again(client, crm, google, lc, monkeypatch):  # noqa: F811
    wiz = _wizard(client, crm, channel="google_forms", stopAfter="forms")
    assert _sign_in(client, wiz).status_code == 204
    _save_app(lc, client_id="999999999999-other.apps.googleusercontent.com")
    res = client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=wiz)
    assert res.status_code == 409 and "LOGIN_REQUIRED" in res.text


@pytest.mark.parametrize("became", ["NEEDS_RECONNECT", "DISCONNECTED"])
def test_a_source_that_stops_while_it_is_reconnected_ends_live(client, crm, google, lc, posts, source, monkeypatch, became):  # noqa: F811
    """Its state changes between the page's first look and the lock."""
    with lc() as db:
        assert db.get(LcSource, source).status == "LIVE"
    check = google_forms.GoogleFormsClient.check_answers

    def meanwhile(self, *a, **k):
        with lc() as db:
            db.query(LcSource).filter(LcSource.id == source).update({"status": became})
            db.commit()
        return check(self, *a, **k)

    monkeypatch.setattr(google_forms.GoogleFormsClient, "check_answers", meanwhile)
    assert _connect(client, crm, sourceId=source)["id"] == source
    assert _row(lc, source).status == "LIVE"


@pytest.mark.parametrize(
    "break_it",
    [
        lambda g: setattr(g, "token_answer", (400, {"error": "invalid_grant"})),
        lambda g: setattr(g, "form_answer", (404, {})),
        lambda g: setattr(g, "form_answer", (403, {"error": {"status": "PERMISSION_DENIED"}})),
    ],
)
def test_access_refused_then_reconnected_brings_both_answers_once(client, crm, google, lc, posts, source, break_it):  # noqa: F811
    """D4."""
    google.responses = [_response("r0", T0 + timedelta(minutes=1))]
    assert _run(lc, source) == 1
    cursor = _row(lc, source).cursor_at
    posts.clear()
    break_it(google)
    for _ in range(3):
        assert _run(lc, source) == 0
    row = _row(lc, source)
    assert row.status == "NEEDS_RECONNECT" and row.cursor_at == cursor and row.backfill_last_error
    assert _changes(posts) == ["needs_reconnect"]
    now = datetime.now(timezone.utc)
    google.responses += [_response("r1", now), _response("r2", now)]
    google.token_answer = google.form_answer = None
    assert _connect(client, crm)["id"] == source  # reads at once, from the old cursor
    assert _run(lc, source) == 0
    assert sorted(lead.platform_lead_id for lead in _leads(lc)) == ["r0", "r1", "r2"]
    assert len(_sent(posts, "lead.created")) == 2 and _changes(posts) == ["needs_reconnect", "reconnected"]


def test_the_reconnect_email_names_the_form(google, lc, source, monkeypatch):  # noqa: F811
    from app.services.email_service import OutboxEmailService

    mails = []
    monkeypatch.setattr(OutboxEmailService, "enqueue_raw", lambda self, db, t, to, subject, body, text, **k: mails.append((subject, text)))
    google.form_answer = (404, {})
    _run(lc, source)
    assert mails and mails[0][0] == "Reconnect the Google Form Showroom enquiry" and "Facebook" not in mails[0][1]


def test_the_tick_runs_every_live_form_and_a_failing_one_stops_nobody(client, crm, google, lc, posts, source, monkeypatch):  # noqa: F811
    with lc() as db:  # a second source whose stored sign-in is unreadable
        db.add(LcSource(tenant_id=DEFAULT_TENANT_ID, platform="google_forms", name="Broken", status="LIVE",
                        account_ref="broken", credentials_encrypted="nonsense", created_at=T0 - timedelta(days=9)))
        db.add(LcSource(tenant_id=DEFAULT_TENANT_ID, platform="google_forms", name="Away", status="NEEDS_RECONNECT", account_ref="away"))
        db.commit()
    google.responses = _three()
    with lc() as db:
        assert google_forms_service.run_due(db) == 2
    assert len(_leads(lc)) == 3
    with lc() as db:
        assert db.query(LcSource).filter(LcSource.account_ref == "broken").one().status == "NEEDS_RECONNECT"


def test_run_now_uses_the_same_route(client, crm, google, lc, source):  # noqa: F811
    google.responses = _three()
    res = client.post(f"{GW}/sources/{source}/backfill", headers=_gw(crm))
    assert res.status_code == 202 and len(_leads(lc)) == 3
    assert client.post(f"{GW}/sources/{source}/backfill", headers=_gw(crm)).json()["error"]["code"] == "backfill_cooldown"


# ── questions and a form that changed (A9, A10) ─────────────────────────────

def test_questions_are_the_live_form(client, crm, google, source):
    google.email_collection = "RESPONDER_INPUT"
    res = client.get(f"{GW}/sources/{source}/forms/{FORM}/questions", headers=_gw(crm)).json()
    assert res["formId"] == FORM and res["formName"] == "Showroom enquiry"
    assert [(q["key"], q["label"], q["type"]) for q in res["data"]] == [
        (Q_NAME, "Your name", "text"), (Q_PHONE, "Mobile number", "text"), (Q_WANT, "Looking for", "checkbox"),
        (Q_ROW, "Rate us - Speed", "radio"), (Q_FILE, "Your plan", "file"), ("respondent_email", "Email", "email"),
    ]
    assert res["data"][2]["options"] == [{"key": "Kitchen", "value": "Kitchen"}, {"key": "Bath", "value": "Bath"}]
    other = client.get(f"{GW}/sources/{source}/forms/another-form/questions", headers=_gw(crm))
    assert (other.status_code, other.json()["error"]["code"]) == (404, "form_not_found")


def test_a_reworded_question_still_fills_and_a_removed_one_tells_once(client, crm, google, lc, posts, source):  # noqa: F811
    """D3, and the two ways the problem ends."""
    url = f"{GW}/sources/{source}/field-map"
    client.put(url, json={"formId": FORM, "map": {Q_NAME: "name", Q_PHONE: "phone"}}, headers=_gw(crm))
    google.items[0]["title"] = "Who are you?"
    google.items.append(_item("A new question", "aa09"))
    google.responses = [_response("r1", T0 + timedelta(minutes=1))]
    assert _run(lc, source) == 1
    assert _sent(posts, "lead.created")[0]["fields"]["name"] == ANSWER and _changes(posts) == []

    phone = google.items.pop(1)
    google.responses.append(_response("r2", datetime.now(timezone.utc), {Q_NAME: _text("B")}))
    for _ in range(10):
        _run(lc, source)
    assert _changes(posts) == ["questions_changed"]
    assert _sent(posts, "source.updated")[0]["problem"] == {"code": "question_removed", "questionKeys": [Q_PHONE]}
    assert len(_leads(lc)) == 2  # leads keep arriving
    assert client.get(f"{GW}/sources", headers=_gw(crm)).json()["data"][0]["status"] == "LIVE"

    google.items.insert(1, phone)  # the question comes back
    _run(lc, source)
    assert _changes(posts) == ["questions_changed", "problem_cleared"]

    google.items.pop(1)
    _run(lc, source)
    saved = client.put(url, json={"formId": FORM, "map": {Q_NAME: "name"}}, headers=_gw(crm)).json()
    assert saved["problem"] is None
    _run(lc, source)
    assert _changes(posts) == ["questions_changed", "problem_cleared"] * 2


def test_removing_the_target_field_clears_the_problem(client, crm, google, lc, posts, source):  # noqa: F811
    fields = [{"key": "name", "label": "Name", "type": "name"}, {"key": "mobile", "label": "Mobile", "type": "phone"}]
    client.put(f"{GW}/fields", json=fields, headers=_gw(crm))
    client.put(f"{GW}/sources/{source}/field-map", json={"formId": FORM, "map": {Q_PHONE: "mobile"}}, headers=_gw(crm))
    google.items.pop(1)
    _run(lc, source)
    client.put(f"{GW}/fields", json=fields[:1], headers=_gw(crm))
    assert _changes(posts) == ["questions_changed", "problem_cleared"]


# ── old answers (A11) ───────────────────────────────────────────────────────

def test_import_existing_marks_and_never_repeats(client, crm, google, lc, posts, source, monkeypatch):  # noqa: F811
    """D5: older answers only, marked; asked again, nothing new; a second call
    while one is open is refused."""
    google.responses = [_response(f"old{n}", T0 - timedelta(days=n)) for n in (1, 2, 3)] + [_response("new", T0)]
    google.page_size = 2
    _run(lc, source)
    url = f"{GW}/sources/{source}/import-existing"
    queued = []
    enqueue = google_forms_service.enqueue_import
    monkeypatch.setattr(google_forms_service, "enqueue_import", queued.append)
    res = client.post(url, headers=_gw(crm))
    assert res.status_code == 202 and res.json() == {"sourceId": source} and queued == [source]
    second = client.post(url, headers=_gw(crm))
    assert (second.status_code, second.json()["error"]["code"]) == (429, "backfill_cooldown") and second.headers["retry-after"]
    monkeypatch.setattr(google_forms_service, "enqueue_import", enqueue)
    enqueue(source)
    assert {b["platformLeadId"]: b["isBackfill"] for b in _sent(posts, "lead.created")} == {
        "new": False, "old1": True, "old2": True, "old3": True,
    }
    assert client.post(url, headers=_gw(crm)).status_code == 202  # done, so it may be asked again
    assert _run(lc, source) == 0
    assert len(_leads(lc)) == 4 and len(_sent(posts, "lead.created")) == 4
    flags = {d["platformLeadId"]: d["isBackfill"] for d in client.get(f"{GW}/leads", headers=_gw(crm)).json()["data"]}
    assert flags == {"new": False, "old1": True, "old2": True, "old3": True}


def test_an_import_in_flight_is_not_doubled(google, lc, source):  # noqa: F811
    google.responses = [_response("old", T0 - timedelta(days=1))]
    now = datetime.now(timezone.utc)

    def claim(at):
        with lc() as db:
            db.query(LcSource).filter(LcSource.id == source).update({"import_requested_at": now, "import_started_at": at})
            db.commit()
            return google_forms_service.import_existing(db, source)

    assert claim(now) == 0 and _leads(lc) == []
    assert claim(now - google_forms_service.STALE_CLAIM - timedelta(minutes=1)) == 1  # its worker died


def test_an_interrupted_import_is_finished_by_the_tick(client, crm, google, lc, source):  # noqa: F811
    google.responses = [_response("old", T0 - timedelta(days=1))]
    google.responses_answer = (503, {})
    assert client.post(f"{GW}/sources/{source}/import-existing", headers=_gw(crm)).status_code == 202
    row = _row(lc, source)
    assert _leads(lc) == [] and row.import_requested_at and row.import_started_at is None and row.backfill_last_error
    google.responses_answer = None
    with lc() as db:
        google_forms_service.run_due(db)
    assert [lead.is_backfill for lead in _leads(lc)] == [True] and _row(lc, source).import_requested_at is None


def test_a_cleaned_answer_read_again_is_not_stored_again(client, crm, google, lc, posts, source):  # noqa: F811
    """The clean-up keeps the row, so neither a run nor an import brings a cleaned answer back."""
    google.responses = [_response("old", T0 - timedelta(days=1)), _response("new", T0)]
    url = f"{GW}/sources/{source}/import-existing"
    _run(lc, source)
    assert client.post(url, headers=_gw(crm)).status_code == 202
    assert len(_sent(posts, "lead.created")) == 2
    with lc() as db:
        db.query(LcLead).update({"received_at": datetime.now(timezone.utc) - timedelta(days=91)})
        db.commit()
        clean_up_service.save_setting(db, DEFAULT_TENANT_ID, enabled=True, days=90, user_id="user-1")
        assert clean_up_service.run_due(db).leads == 2
    _connected_at(lc, source, T0)
    assert _run(lc, source) == 0
    assert client.post(url, headers=_gw(crm)).status_code == 202
    with lc() as db:
        rows = db.query(LcLead).all()
        assert len(rows) == 2 and all(r.purged_at and r.raw_encrypted is None and r.email is None for r in rows)
    assert len(_sent(posts, "lead.created")) == 2


def test_import_existing_is_for_google_forms_only(client, crm, lc, practice):  # noqa: F811
    with lc() as db:
        db.add(LcSource(id="fb", tenant_id=DEFAULT_TENANT_ID, platform="facebook", name="Page", status="LIVE", account_ref="1"))
        db.commit()
    res = client.post(f"{GW}/sources/fb/import-existing", headers=_gw(crm))
    assert (res.status_code, res.json()["error"]["code"]) == (409, "not_supported")


# ── tenants and secrets (D6, D9) ────────────────────────────────────────────

def test_another_tenants_source_is_unknown_everywhere(client, crm, google, lc, source):  # noqa: F811
    """D6."""
    _second_tenant(lc, False)
    with lc() as db:
        row, other = key_service.issue(db, TENANT_B, name="B", created_by=None)
        connect_session_service.set_key_origins(db, TENANT_B, row.id, [ORIGIN])
    h = _gw(other)
    calls = [
        client.post(f"{GW}/sources/{source}/import-existing", headers=h),
        client.get(f"{GW}/sources/{source}/forms/{FORM}/questions", headers=h),
        client.post(f"{GW}/sources/{source}/test-lead", json={"formId": "1"}, headers=h),
        client.post(f"{GW}/sources/{source}/backfill", headers=h),
        client.get(f"{GW}/sources/{source}/forms", headers=h),
        client.post(f"{GW}/connect-sessions", json={"returnOrigin": ORIGIN, "sourceId": source, "channel": "google_forms"}, headers=h),
    ]
    for res in calls[:1] + calls[2:]:
        assert (res.status_code, res.json()["error"]["code"]) == (404, "source_not_found"), res.text
    assert calls[1].status_code in (404, 422)
    # The same form in another tenant is that tenant's own source.
    assert _connect(client, other)["id"] != source


def test_no_token_or_answer_in_any_log_line_or_answer(client, crm, google, lc, posts, caplog):  # noqa: F811
    """D9: connect, read, a refusal, an import and a crash, at DEBUG level."""
    caplog.set_level(logging.DEBUG)
    source_id = _connect(client, crm)["id"]
    _connected_at(lc, source_id, T0)
    google.responses = [_response("old", T0 - timedelta(days=1)), *_three()]
    _run(lc, source_id)
    client.post(f"{GW}/sources/{source_id}/import-existing", headers=_gw(crm))
    seen = client.get(f"{GW}/sources", headers=_gw(crm)).text
    google.responses_answer = (403, {"error": {"message": f"no {ACCESS} {ANSWER}"}})
    _run(lc, source_id)
    seen += client.get(f"{GW}/sources", headers=_gw(crm)).text + json.dumps(_sent(posts, "source.updated"))
    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''} {r.args}" for r in caplog.records)
    assert len(_leads(lc)) == 4 and "Google does not let this account" in seen
    for secret in (ACCESS, REFRESH, "forms-client-secret", "code-1", ANSWER, "+15550100001"):
        assert secret not in logged and secret not in seen, secret


# ── simulated, with no Google client ────────────────────────────────────────

def test_simulated_end_to_end(client, crm, practice, lc, posts):  # noqa: F811
    wiz = _wizard(client, crm, channel="google_forms")
    _sign_in(client, wiz)
    picker = client.post(f"{WIZ}/google-forms/picker", headers=wiz).json()
    assert picker["accessToken"] is None and picker["pickerApiKey"] is None and len(picker["forms"]) == 2
    form = picker["forms"][0]["id"]
    source = client.post(f"{WIZ}/google-forms/connect", json={"formId": form}, headers=wiz).json()
    done = client.post(f"{WIZ}/finish", headers=wiz).json()
    assert done["signedInAs"] == "signed-in@example.com"
    assert _run(lc, source["id"]) == 1 and _run(lc, source["id"]) == 0
    client.post(f"{GW}/sources/{source['id']}/import-existing", headers=_gw(crm))
    assert sorted(lead.is_backfill for lead in _leads(lc)) == [False, True, True]


def test_sample_answers_never_stand_in_for_a_real_sign_in(client, crm, google, lc, source):  # noqa: F811
    _save_app(lc, "practice", "", "", "")
    assert _run(lc, source) == 0 and _leads(lc) == []


def test_times_with_nine_digits_parse():
    assert google_forms.parse_time("2026-12-20T08:00:00.123456789Z") == datetime(2026, 12, 20, 8, 0, 0, 123456, tzinfo=timezone.utc)
    assert google_forms.parse_time("2026-12-20T08:00:00Z") == T0
    assert google_forms.parse_time("yesterday") is None and google_forms.parse_time(None) is None


def test_every_form_id_google_uses_is_accepted():
    assert google_forms.valid_form_id("1a_B-9") and not google_forms.valid_form_id("a/b") and not google_forms.valid_form_id("")


# ── security review ─────────────────────────────────────────────────────────

def _sessions(session_factory) -> list:
    with session_factory() as db:
        return [s.google_forms_encrypted for s in db.query(LcConnectSession)]


def test_the_sign_in_is_gone_once_the_form_is_connected(client, crm, google, lc):  # noqa: F811
    """The page may not reconnect a source somebody disconnected since."""
    wiz = _wizard(client, crm, channel="google_forms")
    _sign_in(client, wiz)
    made = client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=wiz).json()
    assert _sessions(lc) == [None]
    assert client.post(f"{WIZ}/finish", headers=wiz).status_code == 200
    with lc() as db:
        source_service.disconnect(db, DEFAULT_TENANT_ID, made["id"], actor=source_service.Actor.user(None))
    for call in (
        client.post(f"{WIZ}/google-forms/picker", headers=wiz),
        client.post(f"{WIZ}/google-forms/connect", json={"formId": FORM}, headers=wiz),
        _sign_in(client, wiz),
    ):
        assert (call.status_code, call.json()["error"]["code"]) == (410, "SESSION_EXPIRED")
    assert _row(lc, made["id"]).status == "DISCONNECTED" and _sessions(lc) == [None]


def test_an_abandoned_sign_in_is_deleted_by_the_tick(client, crm, google, lc):  # noqa: F811
    _sign_in(client, _wizard(client, crm, channel="google_forms"))
    with lc() as db:
        google_forms_service.run_due(db)
    assert _sessions(lc) != [None]  # still in use
    with lc() as db:
        db.query(LcConnectSession).update({"google_forms_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)})
        db.commit()
    _save_app(lc, "off")  # also while the channel is off
    with lc() as db:
        google_forms_service.run_due(db)
    assert _sessions(lc) == [None]


@pytest.mark.parametrize("bad", ["a@" + "b" * 400, "a\x00b@example.com"])
def test_an_email_no_column_holds_is_not_one(bad):
    assert mapping.normalise_email(bad) is None


def test_one_answer_the_database_refuses_does_not_stop_the_rest(client, crm, google, lc, posts, source, monkeypatch, caplog):  # noqa: F811
    google.responses = _three()
    refused = google.responses[1]["responseId"]
    store = leadgen_service.store_for_sources

    def pick(db, sources, **kw):
        if kw["platform_lead_id"] == refused:
            raise DataError("insert", {}, Exception(ANSWER))
        return store(db, sources, **kw)

    monkeypatch.setattr(leadgen_service, "store_for_sources", pick)
    before = _row(lc, source).cursor_at
    assert _run(lc, source) == 2
    row = _row(lc, source)
    assert refused not in {lead.platform_lead_id for lead in _leads(lc)}
    assert row.cursor_at > before and "could not be stored" in row.backfill_last_error
    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''}" for r in caplog.records)
    assert refused in logged and ANSWER not in logged


def test_an_answer_with_a_broken_character_arrives_and_can_be_read(client, crm, google, lc, source):  # noqa: F811
    google.responses = _three()
    google.responses[0]["respondentEmail"] = "a\ud800@example.com"
    google.responses[1]["answers"][Q_NAME]["textAnswers"] = {"answers": [{"value": "Half \ud83d one"}]}
    assert _run(lc, source) == 3
    page = client.get(f"{GW}/leads", headers=_gw(crm))
    assert page.status_code == 200 and "Half \ufffd one" in page.text


def test_an_answer_that_cannot_be_encoded_does_not_stop_the_rest(google, lc, source, monkeypatch):  # noqa: F811
    google.responses = _three()
    monkeypatch.setattr(google_forms, "storable", lambda value: value)
    google.responses[1]["respondentEmail"] = "a\ud800@example.com"
    before = _row(lc, source).cursor_at
    assert _run(lc, source) == 2
    assert _row(lc, source).cursor_at > before


@pytest.mark.parametrize("run", ["read_source", "import_existing"])
def test_a_run_with_the_old_sign_in_never_undoes_a_reconnect(client, crm, google, lc, posts, source, monkeypatch, run):  # noqa: F811
    """The refusal of the old sign-in comes after the reconnect."""
    with lc() as db:
        db.query(LcSource).filter(LcSource.id == source).update({"import_requested_at": datetime.now(timezone.utc)})
        db.commit()
    posts.clear()

    refresh = google_forms.GoogleFormsClient.refresh

    def reconnected_meanwhile(self, *_a, **_k):
        monkeypatch.setattr(google_forms.GoogleFormsClient, "refresh", refresh)
        _connect(client, crm)
        raise google_oauth.GoogleError("token_invalid", "over")

    monkeypatch.setattr(google_forms.GoogleFormsClient, "refresh", reconnected_meanwhile)
    with lc() as db:
        assert getattr(google_forms_service, run)(db, source) == 0
    row = _row(lc, source)
    assert row.status == "LIVE" and not row.backfill_last_error and "needs_reconnect" not in _changes(posts)


def test_the_mark_itself_checks_the_sign_in(lc, source):  # noqa: F811
    with lc() as db:
        assert not source_service.mark_needs_reconnect(db, source, credentials="an older sign-in")
        assert db.get(LcSource, source).status == "LIVE"


def test_a_source_saved_without_a_client_id_counts_as_todays(google, lc, source):  # noqa: F811
    with lc() as db:
        db.get(LcSource, source).credentials_encrypted = encrypt_secret({"googleRefreshToken": REFRESH, "dev": False})
        db.commit()
    google.token_answer = (400, {"error": "unauthorized_client"})
    assert _run(lc, source) == 0 and _row(lc, source).status == "LIVE"


def test_a_token_is_not_in_a_repr():
    assert ACCESS not in repr(google_forms_service._Access(ACCESS, False))


# ── on the Scheduled tasks list (last run, last error, Run now) ─────────────

TASKS = "/lead-capture/scheduled-tasks"


def _task(client, headers) -> dict:
    rows = client.get(TASKS, headers=headers).json()["data"]
    return next((t for t in rows if t["key"] == "google-forms"), None)


def _ran_long_ago(session_factory, source_id: str, error=None) -> None:
    with session_factory() as db:
        row = db.get(LcSource, source_id)
        row.backfill_last_run_at, row.backfill_last_error = datetime.now(timezone.utc) - timedelta(minutes=5), error
        db.commit()


def test_without_google_forms_the_task_list_is_as_today(client, lc):  # noqa: F811
    assert [t["key"] for t in client.get(TASKS, headers=_login(client)).json()["data"]] == ["clean-up"]


def test_the_reading_is_on_the_scheduled_tasks_list(client, google, lc, source):  # noqa: F811
    headers = _login(client)
    _run(lc, source)
    task = _task(client, headers)
    assert (task["name"], task["schedule"], task["canRun"]) == ("New answers from Google Forms", "Every 5 minutes", True)
    assert task["lastRunAt"].endswith("Z") and task["lastError"] is None
    google.responses_answer = (503, {})
    _run(lc, source)
    assert _task(client, headers)["lastError"].startswith(f"{google.title}: ")


def test_the_reading_schedule_text_is_the_real_schedule():
    from app.workflow_engine import worker

    assert worker.celery_app.conf.beat_schedule["lead-capture-google-forms-due"]["schedule"] == 300.0
    assert google_forms_service.SCHEDULE == "Every 5 minutes"


def test_run_now_reads_this_companys_forms_only(client, google, lc, source, monkeypatch):  # noqa: F811
    _second_tenant(lc, False)
    with lc() as db:
        db.add(LcSource(id="other", tenant_id=TENANT_B, platform="google_forms", status="LIVE", account_ref="x" * 30))
        db.commit()
    _ran_long_ago(lc, source, error="An old error.")
    queued = []
    monkeypatch.setattr(backfill_service, "enqueue_backfill", queued.append)
    res = client.post(f"{TASKS}/google-forms/run", headers=_login(client))
    assert res.status_code == 200, res.text
    assert queued == [source]
    [task] = [t for t in res.json()["data"] if t["key"] == "google-forms"]
    assert task["running"] is True  # queued, so the old error is not this run's


def test_the_task_shows_nothing_of_another_companys_forms(client, google, lc):  # noqa: F811
    """Company B has a failing form, this one has none."""
    _second_tenant(lc, False)
    with lc() as db:
        db.add(
            LcSource(
                id="other", tenant_id=TENANT_B, platform="google_forms", status="LIVE", account_ref="x" * 30,
                name="Form of company B", backfill_last_run_at=T0, backfill_last_error="A problem of company B.",
            )
        )
        db.commit()
        assert "company B" in google_forms_service.scheduled_task(db, TENANT_B).lastError
    headers = _login(client)
    task = _task(client, headers)
    assert (task["lastRunAt"], task["lastError"], task["canRun"]) == (None, None, False)
    res = client.post(f"{TASKS}/google-forms/run", headers=headers)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "source_not_connected"


def test_run_now_waits_a_minute_between_runs(client, google, lc, source, monkeypatch):  # noqa: F811
    headers = _login(client)
    _run(lc, source)
    queued = []
    monkeypatch.setattr(backfill_service, "enqueue_backfill", queued.append)
    res = client.post(f"{TASKS}/google-forms/run", headers=headers)
    assert res.status_code == 429 and res.json()["detail"]["code"] == "backfill_cooldown" and queued == []


def test_run_now_is_not_offered_while_google_forms_is_off(client, google, lc, source):  # noqa: F811
    headers = _login(client)
    _save_app(lc, "off")
    task = _task(client, headers)
    assert task["schedule"] == "Off" and task["canRun"] is False
    res = client.post(f"{TASKS}/google-forms/run", headers=headers)
    assert res.status_code == 409 and res.json()["detail"]["code"] == "channel_unavailable"
