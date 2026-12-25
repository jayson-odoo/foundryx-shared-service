"""The platform's Google Forms app as an integration connection: who sees it,
what never leaves the server, that a change works at once, its history, and the
Test button's plain words. No call leaves the sandbox. Fake values only.
"""
from __future__ import annotations

import ast
import inspect
import json
import logging
import subprocess
from pathlib import Path

import httpx
import pytest

from app.config import Settings, settings
from app.models import PLATFORM_TENANT_ID, Connection
from app.models.connection_event import ConnectionEvent
from app.secrets import decrypt_secret
from modules.lead_capture import google_forms_app
from modules.lead_capture.google_forms_app import GoogleFormsApp, GoogleFormsProvider
from modules.lead_capture.google_oauth import TOKEN_URL
from tests.test_impersonation import _make_user
from tests.test_integrations import SMTP_PAYLOAD, _demo_headers, _platform_headers
from tests.test_lead_capture_lc import _gw, _key_with_origins, _wizard
from tests.test_lead_capture_prototype import _fake_realtime, _login, lc, posts  # noqa: F401 - fixtures

URL = "/integrations/connections"
CLIENT_ID = "123456789012-abcdef.apps.googleusercontent.com"
SECRET, KEY = "GOCSPX-very-secret-value", "AIza-picker-key-value"
BODY = {
    "provider": "google_forms",
    "name": "Google Forms",
    "config": {"switch": "on", "clientId": CLIENT_ID},
    "credentials": {"clientSecret": SECRET, "pickerApiKey": KEY},
}


@pytest.fixture
def ops(client, lc):  # noqa: F811
    return _platform_headers(client)


@pytest.fixture
def saved(client, ops):
    res = client.post(URL, json=BODY, headers=ops)
    assert res.status_code == 201, res.text
    return f"{URL}/{res.json()['id']}"


def _channels(client, key) -> list:
    return [c["key"] for c in client.get("/api/v1/lead-capture/channels", headers=_gw(key)).json()["data"]]


# ── who ─────────────────────────────────────────────────────────────────────

def test_only_the_platform_tenant_is_offered_it(client, ops):
    ours = client.get("/integrations/providers", headers=ops).json()
    [card] = [p for p in ours if p["provider"] == "google_forms"]
    assert [(f["key"], f["label"], bool(f.get("secret"))) for f in card["fields"]] == [
        ("switch", "Offer Google Forms", False), ("clientId", "Client ID", False),
        ("clientSecret", "Client secret", True), ("pickerApiKey", "Picker API key", True),
    ]
    origin = settings.frontend_url.rstrip("/")
    assert card["copyValues"] == [
        {"label": "Authorised JavaScript origin", "value": origin},
        {"label": "Authorised redirect URI", "value": f"{origin}/wa-callback"},
    ]
    tenant = client.get("/integrations/providers", headers=_demo_headers(client)).json()
    assert tenant and "google_forms" not in [p["provider"] for p in tenant]


def test_a_tenant_can_neither_make_see_nor_change_it(client, ops, saved, lc):  # noqa: F811
    tenant = _demo_headers(client)
    made = client.post(URL, json=BODY, headers=tenant)
    assert made.status_code == 422 and SECRET not in made.text and KEY not in made.text
    assert "google_forms" not in client.get(URL, headers=tenant).text
    for call in (
        client.get(saved, headers=tenant), client.get(f"{saved}/history", headers=tenant),
        client.patch(saved, json={"name": "Mine"}, headers=tenant), client.delete(saved, headers=tenant),
        client.post(f"{saved}/test", json={}, headers=tenant),
    ):
        assert call.status_code == 404
    with lc() as db:  # and a row that got into a tenant all the same is never used
        db.query(Connection).filter(Connection.provider == "google_forms").one().tenant_id = "default"
        db.commit()
        assert google_forms_app.load(db) is None


# ── at once ─────────────────────────────────────────────────────────────────

def test_the_page_decides_what_is_offered_with_no_restart(client, ops, lc):  # noqa: F811
    key, _ = _key_with_origins(client, _login(client))
    assert _channels(client, key) == ["facebook", "google"]  # no connection
    url = f"{URL}/{client.post(URL, json=BODY, headers=ops).json()['id']}"
    assert _channels(client, key) == ["facebook", "google", "google_forms"]
    client.patch(url, json={"config": {"switch": "off"}}, headers=ops)
    assert _channels(client, key) == ["facebook", "google"]
    client.patch(url, json={"config": {"switch": "on"}, "credentials": {"clientSecret": "changed-secret"}}, headers=ops)
    with lc() as db:
        assert google_forms_app.load(db) == GoogleFormsApp(CLIENT_ID, "changed-secret", KEY)
    client.delete(url, headers=ops)
    assert _channels(client, key) == ["facebook", "google"]


@pytest.mark.parametrize("missing", ["clientSecret", "pickerApiKey"])
def test_a_half_filled_app_is_refused_and_never_offered(client, ops, saved, lc, missing):  # noqa: F811
    creds = {k: v for k, v in BODY["credentials"].items() if k != missing}
    label = {"clientSecret": "Client secret", "pickerApiKey": "Picker API key"}[missing]
    client.delete(saved, headers=ops)
    refused = client.post(URL, json={**BODY, "credentials": creds}, headers=ops)
    assert (refused.status_code, refused.json()["detail"]) == (422, f"The {label} is missing.")
    assert refused.json()["fieldErrors"] == {f"credentials.{missing}": f"The {label} is missing."}
    # Made while Off, then switched On without the key.
    made = client.post(URL, json={**BODY, "config": {"switch": "off"}, "credentials": creds}, headers=ops).json()
    url = f"{URL}/{made['id']}"
    refused = client.patch(url, json={"config": BODY["config"]}, headers=ops)
    assert (refused.status_code, refused.json()["detail"]) == (422, f"The {label} is missing.")
    assert refused.json()["fieldErrors"] == {f"credentials.{missing}": f"The {label} is missing."}
    with lc() as db:  # and a row that got there all the same is not offered
        row = db.query(Connection).filter(Connection.provider == "google_forms").one()
        assert row.config_json == {"switch": "off"}
        row.config_json = BODY["config"]
        db.commit()
        assert google_forms_app.load(db) is None
    whole = {"config": BODY["config"], "credentials": {missing: "given-now"}}
    assert client.patch(url, json=whole, headers=ops).status_code == 200


def test_the_page_learns_which_keys_are_saved_never_their_value(client, ops):
    made = client.post(URL, json={**BODY, "config": {"switch": "off"}, "credentials": {}}, headers=ops).json()
    url = f"{URL}/{made['id']}"
    assert client.get(url, headers=ops).json()["savedSecrets"] == []
    res = client.patch(url, json={"credentials": {"clientSecret": SECRET}}, headers=ops)
    assert res.json()["savedSecrets"] == ["clientSecret"] and SECRET not in res.text
    # Another provider says nothing about its own: its page is as before.
    tenant = _demo_headers(client)
    smtp = client.post(URL, json=SMTP_PAYLOAD, headers=tenant).json()
    assert client.get(f"{URL}/{smtp['id']}", headers=tenant).json()["savedSecrets"] is None


def test_practice_is_never_on_production(client, ops, saved, lc, monkeypatch):  # noqa: F811
    assert client.patch(saved, json={"config": {"switch": "practice"}}, headers=ops).status_code == 200
    with lc() as db:
        assert google_forms_app.load(db).simulated
        monkeypatch.setattr(settings, "environment", "production")
        assert google_forms_app.load(db) is None
    assert client.patch(saved, json={"config": {"switch": "practice"}}, headers=ops).status_code == 422
    assert "practice" not in json.dumps(GoogleFormsProvider().fields())


@pytest.mark.parametrize("config", [{}, {"switch": "maybe"}, {"switch": "on"}, {"switch": "on", "clientId": "my client"}])
def test_a_wrong_setting_is_refused_at_save(client, ops, config):
    assert client.post(URL, json={**BODY, "config": config}, headers=ops).status_code == 422


def test_google_ads_settings_are_never_used(lc, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "google_ads_client_id", "ads-client")
    monkeypatch.setattr(settings, "google_ads_client_secret", "ads-secret")
    with lc() as db:
        assert google_forms_app.load(db) is None


# ── secrets ─────────────────────────────────────────────────────────────────

def test_no_secret_in_any_answer_log_line_or_error(client, ops, lc, monkeypatch, caplog):  # noqa: F811
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(
        GoogleFormsProvider, "_http",
        lambda self: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": f"{SECRET} {KEY}"}))),
    )
    seen = []

    def call(method, url, **kw):
        res = client.request(method, url, headers=ops, **kw)
        seen.append(res.text)
        return res

    url = f"{URL}/{call('POST', URL, json=BODY).json()['id']}"
    call("POST", f"{url}/test", json={})
    call("PATCH", url, json={"credentials": {"clientSecret": SECRET + "2", "pickerApiKey": KEY + "2"}})
    # Mistakes that carry a secret: in the wrong place, of the wrong kind.
    assert call("PATCH", url, json={"config": {"clientSecret": SECRET}}).status_code == 422
    assert call("POST", URL, json={**BODY, "config": {**BODY["config"], "pickerApiKey": KEY}}).status_code in (409, 422)
    assert call("PATCH", url, json={"credentials": {"clientSecret": [SECRET]}}).status_code == 422
    assert call("PATCH", url, json={"credentials": SECRET}).status_code == 422
    for path in (url, f"{url}/history", URL, "/integrations/providers", f"{URL}/export?columns=name,provider,lastError"):
        assert call("GET", path).status_code == 200
    key, _ = _key_with_origins(client, _login(client))
    seen.append(client.get("/public/lead-capture/wizard/context", headers=_wizard(client, key)).text)
    logged = "\n".join(f"{r.getMessage()} {r.exc_text or ''} {r.args}" for r in caplog.records)
    with lc() as db:
        row = db.query(Connection).filter(Connection.provider == "google_forms").one()
        assert decrypt_secret(row.credentials_json) == {"clientSecret": SECRET + "2", "pickerApiKey": KEY + "2"}
        stored = f"{row.credentials_json} {row.config_json} {[e.fields_json for e in db.query(ConnectionEvent)]}"
        logged += repr(google_forms_app.load(db))
    for secret in (SECRET, KEY):
        assert secret not in "\n".join(seen) and secret not in logged and secret not in stored


def test_no_setting_name_in_code_or_deploy_files():
    """Every value lives in the database: no variable to set for it."""
    assert not [n for n in Settings.model_fields if "google_forms" in n or "picker" in n]
    root = Path(__file__).resolve().parents[2]
    names = ["GOOGLE_" + "FORMS_", "GOOGLE_" + "PICKER_", "LEAD_CAPTURE_" + "GOOGLE_FORMS"]
    found = subprocess.run(
        ["git", "grep", "--untracked", "-n", "-E", "|".join(rf"\b{n}" for n in names), "--", ".", ":!documentation"],
        cwd=root, capture_output=True, text=True,
    ).stdout
    assert found == ""


# ── history ─────────────────────────────────────────────────────────────────

def test_history_says_who_changed_which_field_and_never_the_value(client, ops, saved, lc):  # noqa: F811
    client.patch(saved, json={"config": {"switch": "off", "clientId": CLIENT_ID}, "credentials": {"clientSecret": "new-value"}}, headers=ops)
    client.patch(saved, json={"config": {"switch": "off"}, "credentials": {"clientSecret": "new-value", "pickerApiKey": ""}}, headers=ops)
    res = client.get(f"{saved}/history", headers=ops)
    rows = res.json()["data"]
    assert [(r["action"], r["fields"]) for r in rows] == [("changed", ["Offer Google Forms", "Client secret"]), ("connected", [])]
    assert all(r["who"] and r["at"].endswith("Z") for r in rows)
    assert "new-value" not in res.text and CLIENT_ID not in res.text
    client.delete(saved, headers=ops)
    with lc() as db:  # the trail outlives the connection
        last = db.query(ConnectionEvent).order_by(ConnectionEvent.created_at.desc()).first()
        assert last.action == "disconnected" and last.actor_user_id and last.tenant_id == PLATFORM_TENANT_ID


def test_history_is_paged_searched_filtered_and_sorted_on_the_server(client, ops, saved):  # noqa: F811
    for switch in ("off", "on", "off"):
        client.patch(saved, json={"config": {"switch": switch}}, headers=ops)
    client.patch(saved, json={"credentials": {"clientSecret": "another"}}, headers=ops)

    def ask(**params):
        res = client.get(f"{saved}/history", params=params, headers=ops)
        assert res.status_code == 200, res.text
        body = res.json()
        return [" ".join([r["action"], *r["fields"]]) for r in body["data"]], body["total"], body["page"]

    assert ask(page_size=2) == (["changed Client secret", "changed Offer Google Forms"], 5, 0)
    assert ask(page_size=2, page=2) == (["connected"], 5, 2)
    assert ask(search="client SECRET")[:2] == (["changed Client secret"], 1)
    assert ask(search="connected")[1] == 1 and ask(search="%")[1] == 0
    only = {"kind": "group", "combinator": "and", "rules": [
        {"kind": "condition", "field": "action", "operator": "in", "value": ["connected"]}]}
    assert ask(filter=json.dumps(only))[:2] == (["connected"], 1)
    assert ask(sort_by="at", sort_dir="asc", page_size=1)[0] == ["connected"]
    assert ask(sort_by="who", page_size=200)[1] == 5
    # A column this trail holds no value for: every row is equal, so newest first stays.
    for way in ("asc", "desc"):
        assert ask(sort_by="from", sort_dir=way, page_size=1)[0] == ["changed Client secret"]
    only["rules"][0]["field"] = "fields_json"
    for bad in ({"filter": json.dumps(only)}, {"page_size": 201}, {"page": -1}):
        assert client.get(f"{saved}/history", params=bad, headers=ops).status_code == 422


# ── the Test button ─────────────────────────────────────────────────────────

def _key_error(reason):
    return (400, {"error": {"details": [{"reason": reason}]}})


GOOD_CLIENT, GOOD_KEY = (400, {"error": "invalid_grant"}), (401, {"error": {"status": "UNAUTHENTICATED"}})


@pytest.mark.parametrize(
    "client_answer, key_answer, ok, words",
    [
        (GOOD_CLIENT, GOOD_KEY, True, "Google accepts"),
        (GOOD_CLIENT, _key_error("API_KEY_SERVICE_BLOCKED"), True, "Google accepts"),  # a key for the picker only
        ((401, {"error": "invalid_client", "error_description": "The OAuth client was not found."}), GOOD_KEY, False, "does not know this Client ID"),
        ((401, {"error": "invalid_client", "error_description": "The provided client secret is invalid."}), GOOD_KEY, False, "Client secret does not belong"),
        ((401, {"error": "unauthorized_client"}), GOOD_KEY, False, "Web application"),
        ((500, {}), GOOD_KEY, False, "no clear answer about the Client ID"),
        (GOOD_CLIENT, _key_error("API_KEY_INVALID"), False, "does not know this Picker API key"),
        (GOOD_CLIENT, _key_error("API_KEY_HTTP_REFERRER_BLOCKED"), False, "Add that address to the key"),
        (GOOD_CLIENT, _key_error("API_KEY_IP_ADDRESS_BLOCKED"), False, "Limit it to websites"),
        (GOOD_CLIENT, _key_error("SERVICE_DISABLED"), False, "Forms API is switched off"),
        (GOOD_CLIENT, (503, {}), False, "no clear answer about the Picker API key"),
    ],
)
def test_the_test_button_says_what_is_wrong(client, ops, saved, monkeypatch, client_answer, key_answer, ok, words):
    calls = []

    def google(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        status, body = client_answer if str(request.url) == TOKEN_URL else key_answer
        return httpx.Response(status, json=body)

    monkeypatch.setattr(GoogleFormsProvider, "_http", lambda self: httpx.Client(transport=httpx.MockTransport(google)))
    res = client.post(f"{saved}/test", json={}, headers=ops).json()
    assert res["ok"] is ok and words in res["message"], res
    assert client.get(saved, headers=ops).json()["status"] == ("ACTIVE" if ok else "ERROR")
    assert all(SECRET not in str(c.url) and KEY not in str(c.url) for c in calls)


def test_the_test_button_with_google_down_or_a_value_missing(client, ops, saved, monkeypatch):
    def down(request):
        raise httpx.ConnectError(f"no route {SECRET}")

    monkeypatch.setattr(GoogleFormsProvider, "_http", lambda self: httpx.Client(transport=httpx.MockTransport(down)))
    assert client.post(f"{saved}/test", json={}, headers=ops).json()["message"] == "Google could not be reached. Try again."
    result = GoogleFormsProvider().test({"switch": "on", "clientId": CLIENT_ID}, {"clientSecret": SECRET})
    assert not result.ok and result.message == "The Picker API key is missing."


def test_the_test_button_with_a_character_google_never_uses():
    result = GoogleFormsProvider().test(
        {"switch": "on", "clientId": CLIENT_ID}, {"clientSecret": SECRET, "pickerApiKey": "AIza\u2011key"}
    )
    assert not result.ok and result.message.startswith("The Picker API key has a character")


def test_history_names_the_real_person_behind_an_impersonation(client, lc):  # noqa: F811
    admin = _demo_headers(client)
    me = client.get("/auth/me", headers=admin).json()["id"]
    target = _make_user(lc, "colleague@example.com", "pw12345678", perm_keys=["integrations.read", "integrations.manage"])
    assert client.post("/impersonation/start", headers=admin, json={"targetUserId": target}).status_code == 200
    as_target = {**admin, "X-Impersonate-User-Id": target}
    made = client.post(URL, json=SMTP_PAYLOAD, headers=as_target)
    assert made.status_code == 201, made.text
    url = f"{URL}/{made.json()['id']}"
    assert client.patch(url, json={"name": "Renamed"}, headers=as_target).status_code == 200
    assert client.delete(url, headers=as_target).status_code == 204
    with lc() as db:
        assert [(e.action, e.actor_user_id) for e in db.query(ConnectionEvent).order_by(ConnectionEvent.created_at)] == [
            ("connected", me), ("changed", me), ("disconnected", me),
        ]


def test_it_can_be_switched_off_from_practice_and_off_keeps_the_keys(client, ops, lc):  # noqa: F811
    """The page asks for the keys only when they are used: On."""
    fields = [p for p in client.get("/integrations/providers", headers=ops).json() if p["provider"] == "google_forms"][0]["fields"]
    assert all(f["showWhen"] == {"field": "switch", "values": ["on"]} for f in fields if f["key"] != "switch")
    made = client.post(URL, json={**BODY, "config": {"switch": "practice"}, "credentials": {}}, headers=ops).json()
    url = f"{URL}/{made['id']}"
    assert client.patch(url, json={"config": {"switch": "off"}}, headers=ops).status_code == 200
    assert client.patch(url, json={"config": {"switch": "on"}}, headers=ops).status_code == 422  # no Client ID yet
    on = {"config": BODY["config"], "credentials": BODY["credentials"]}
    for body in (on, {"config": {"switch": "off"}}, {"config": {"switch": "on"}}):
        assert client.patch(url, json=body, headers=ops).status_code == 200
    with lc() as db:
        app = google_forms_app.load(db)
        assert (app.client_id, app.client_secret, app.picker_api_key) == (CLIENT_ID, SECRET, KEY)


def test_no_message_is_longer_than_twenty_words():
    """Owner rule W16: the longest text on a screen is 20 words."""
    tree = ast.parse(inspect.getsource(google_forms_app))
    docs = {ast.get_docstring(n, clean=False) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef))}
    texts = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert [t for t in texts if t not in docs and len(t.split()) > 20] == []
