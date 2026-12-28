"""#537: Update contact field on a host field (`ecohub:...`) in an automation made
with a workspace key.

The host connection of the run is asked when it declares the action
`update_field`; in every other case the signed `host.action` event goes to the
workspace's webhook endpoint, the same request byte for byte as before.
"""
import hashlib
import hmac
import json

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_FAILED, RUN_SUCCESS
from modules.omnichannel.models import Contact
from modules.omnichannel.services.webhook_service import WebhookService
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_assign_to import (
    BASE,
    LIVE_SECRET,
    LIVE_URL,
    TEST_SECRET,
    TEST_URL,
    _last_run,
    _live,
    _revoke,
    _say,
)
from tests.test_omnichannel_condition_contact import _start
from tests.test_omnichannel_host_call import _json_reply, host_stream  # noqa: F401 - fixture
from tests.test_omnichannel_key_workflows import _key

HOOK_URL = "https://hooks.example.com/hooks/events"
KEY = "ecohub:lead.budget"
OTHER = {"key": "create_lead", "label": "Create lead", "inputs": [], "outputs": []}
UPDATE = {"key": "update_field", "label": "Update a field", "inputs": [], "outputs": []}


def _register(client, hdr, *actions, this_key=False):
    path = "host-connection/this-key" if this_key else "host-connection"
    body = {
        "url": TEST_URL if this_key else LIVE_URL,
        "secret": TEST_SECRET if this_key else LIVE_SECRET,
        "actions": list(actions),
    }
    res = client.put(f"{BASE}/{path}", json=body, headers=hdr)
    assert res.status_code == 200, res.text


@pytest.fixture
def world(client, session_factory, monkeypatch):
    import modules.omnichannel.services.host_field_update as hfu

    monkeypatch.setattr(hfu, "assert_deliverable", lambda url: None)
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-field")
    _, live = _key(client, ws, "production")
    test_key_id, test = _key(client, ws, "test server")
    db = session_factory()
    _, hook_secret = WebhookService(db).create_for_workspace(
        DEFAULT_TENANT_ID, ws, "Events", HOOK_URL, ["host.action"], None
    )
    db.close()
    return {
        "ws": ws, "channel": channel, "live": live, "test": test,
        "test_key_id": test_key_id, "hook_secret": hook_secret,
    }


def _doc(ws, **config):
    config = {"contactId": "{{ trigger.contact.id }}", "workspaceId": ws, "fieldKey": KEY,
              "value": "Caf\u00e9 {{ trigger.contact.phone }}", **config}
    nodes = [
        {"id": "t", "kind": "trigger", "type": "omnichannel.message_received",
         "config": {}, "position": {"x": 0, "y": 0}},
        {"id": "set", "kind": "action", "type": "omnichannel.update_field",
         "config": config, "position": {"x": 0, "y": 160}},
    ]
    edges = [{"id": "e1", "source": "t", "target": "set"}]
    return {"schemaVersion": 1, "nodes": nodes, "edges": edges}


def _contact_id(session_factory):
    db = session_factory()
    try:
        return db.query(Contact).filter(Contact.phone.like("%60111777888")).one().id
    finally:
        db.close()


def _signature(secret, call):
    signed = f"{call['headers']['X-Fx-Timestamp']}.".encode() + call["content"]
    return "sha256=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()


# -- the webhook event, unchanged ----------------------------------------------
@pytest.mark.parametrize("clear", [False, True], ids=["set", "clear"])
@pytest.mark.parametrize("host", ["none", "undeclared"])
def test_without_the_declared_action_the_webhook_request_is_the_same_bytes(
    client, session_factory, world, host_stream, host, clear
):
    calls, state = host_stream
    if host == "undeclared":
        _register(client, world["live"], OTHER)
    wf_id = _live(client, world["live"], _doc(world["ws"], clear=clear))
    state["responses"] = [_json_reply({"ok": True})]
    _say(session_factory, world["channel"], "wamid.f1")

    status, error, nodes, run_id = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    [call] = calls
    assert (call["method"], call["url"]) == ("POST", HOOK_URL)
    contact_id = _contact_id(session_factory)
    value = "null" if clear else '"Caf\\u00e9 +60111777888"'
    # Written out by hand: key order, separators and escapes are the contract.
    # Only the clock is taken from the request.
    occurred_at = json.loads(call["content"])["occurredAt"]
    body = (
        f'{{"id":"{run_id}:set","type":"host.action","workspaceId":"{world["ws"]}","channelId":null,'
        f'"occurredAt":"{occurred_at}","data":{{"action":"update_field","contactId":"{contact_id}",'
        f'"conversationId":"{contact_id}","fieldKey":"ecohub:lead.budget","value":{value},'
        f'"clear":{"true" if clear else "false"},"runId":"{run_id}"}}}}'
    ).encode()
    assert call["content"] == body
    assert call["headers"] == {
        "User-Agent": "Foundryx-Webhooks/1.0",
        "X-Fx-Event-Id": f"{run_id}:set",
        "X-Fx-Event-Type": "host.action",
        "X-Fx-Timestamp": call["headers"]["X-Fx-Timestamp"],
        "X-Fx-Content-Sha256": hashlib.sha256(body).hexdigest(),
        "X-Fx-Signature": _signature(world["hook_secret"], call),
        "Content-Type": "application/json",
        "Accept-Encoding": "identity",
    }
    assert nodes["set"][1] == {"fieldKey": KEY, "value": None if clear else "Caf\u00e9 +60111777888"}


@pytest.mark.parametrize("actions", [[OTHER], [OTHER, UPDATE]], ids=["undeclared", "declared"])
def test_draft_check_and_publish_accept_a_host_field_in_both_cases(client, world, actions):
    _register(client, world["live"], *actions)
    doc = _doc(world["ws"])
    res = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=world["live"])
    assert res.json()["valid"] is True and res.json()["issues"] == [], res.text
    _live(client, world["live"], doc)


# -- the signed host call ------------------------------------------------------
@pytest.mark.parametrize("clear", [False, True], ids=["set", "clear"])
def test_a_declared_host_gets_the_signed_call_and_the_webhook_gets_nothing(
    client, session_factory, world, host_stream, clear
):
    calls, state = host_stream
    _register(client, world["live"], OTHER, UPDATE)
    wf_id = _live(client, world["live"], _doc(world["ws"], clear=clear))
    state["responses"] = [_json_reply({"result": {}})]
    _say(session_factory, world["channel"], "wamid.f1")

    status, error, nodes, run_id = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    [call] = calls
    assert (call["method"], call["url"]) == ("POST", LIVE_URL)
    value = None if clear else "Caf\u00e9 +60111777888"
    assert json.loads(call["content"]) == {
        "action": "update_field",
        "workspaceId": world["ws"],
        "workflowId": wf_id,
        "runId": run_id,
        "nodeId": "set",
        "input": {
            "contactId": _contact_id(session_factory),
            "channelId": world["channel"],
            "fieldKey": KEY,
            "value": value,
            "clear": clear,
        },
    }
    assert call["headers"]["X-Fx-Idempotency-Key"] == f"{run_id}:set"
    assert call["headers"]["X-Fx-Signature"] == _signature(LIVE_SECRET, call)
    assert nodes["set"][1] == {"fieldKey": KEY, "value": value}


def test_no_transaction_is_open_while_the_host_answers(client, session_factory, world, host_stream, monkeypatch):
    import app.workflow_engine.actions.http_actions as http_actions
    import modules.omnichannel.services.host_field_update as hfu

    ask, stream, seen = hfu._ask_host, http_actions.httpx.Client.stream, []

    def spy(db, *args, **kwargs):
        def answer(*a, **k):
            seen.append(db.in_transaction())
            return stream(*a, **k)

        monkeypatch.setattr(http_actions.httpx.Client, "stream", answer)
        return ask(db, *args, **kwargs)

    monkeypatch.setattr(hfu, "_ask_host", spy)
    _register(client, world["live"], UPDATE)
    wf_id = _live(client, world["live"], _doc(world["ws"]))
    host_stream[1]["responses"] = [_json_reply({"result": {}})]
    _say(session_factory, world["channel"], "wamid.f1")
    assert seen == [False]
    assert _last_run(session_factory, wf_id)[0] == RUN_SUCCESS


def test_a_host_that_declares_it_after_publish_is_called_on_the_next_run(
    client, session_factory, world, host_stream
):
    calls, state = host_stream
    _register(client, world["live"], OTHER)
    wf_id = _live(client, world["live"], _doc(world["ws"]))
    state["responses"] = [_json_reply({"ok": True}), _json_reply({"result": {}})]
    _say(session_factory, world["channel"], "wamid.f1")
    _register(client, world["live"], OTHER, UPDATE)
    _say(session_factory, world["channel"], "wamid.f2")
    assert [c["url"] for c in calls] == [HOOK_URL, LIVE_URL]
    assert _last_run(session_factory, wf_id)[0] == RUN_SUCCESS


def test_the_test_servers_automation_updates_the_field_on_the_test_server(
    client, session_factory, world, host_stream
):
    calls, state = host_stream
    _register(client, world["live"], UPDATE)
    _register(client, world["test"], UPDATE, this_key=True)
    wf_id = _live(client, world["test"], _doc(world["ws"]))
    state["responses"] = [_json_reply({"result": {}})]
    _say(session_factory, world["channel"], "wamid.f1")
    assert _last_run(session_factory, wf_id)[0] == RUN_SUCCESS
    assert [c["url"] for c in calls] == [TEST_URL]
    assert calls[0]["headers"]["X-Fx-Signature"] == _signature(TEST_SECRET, calls[0])


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
def test_a_revoked_test_key(client, session_factory, world, host_stream, declared):
    """Its host declared the action: the update never moves to the webhook, which
    is another server. Its host did not: the event goes out as before."""
    calls, state = host_stream
    _register(client, world["test"], UPDATE if declared else OTHER, this_key=True)
    wf_id = _live(client, world["test"], _doc(world["ws"]))
    _revoke(client, world, world["test_key_id"])
    state["responses"] = [_json_reply({"ok": True})]
    _say(session_factory, world["channel"], "wamid.f1")
    status, _, nodes, _ = _last_run(session_factory, wf_id)
    if declared:
        assert status == RUN_FAILED and "revoked" in nodes["set"][2]
        assert calls == []
    else:
        assert status == RUN_SUCCESS
        assert [c["url"] for c in calls] == [HOOK_URL]


def test_a_removed_registration_sends_the_event(client, session_factory, world, host_stream):
    """Its actions are gone from the database, so nothing is declared any more."""
    calls, state = host_stream
    _register(client, world["test"], UPDATE, this_key=True)
    wf_id = _live(client, world["test"], _doc(world["ws"]))
    assert client.delete(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 204
    state["responses"] = [_json_reply({"ok": True})]
    _say(session_factory, world["channel"], "wamid.f1")
    assert _last_run(session_factory, wf_id)[0] == RUN_SUCCESS
    assert [c["url"] for c in calls] == [HOOK_URL]


@pytest.mark.parametrize(
    "payload,code,message",
    [
        ({"message": "Lead budget must be a number."}, 422, "Lead budget must be a number."),
        ({"detail": "lead_not_found"}, 404, "lead_not_found"),
        ({"ok": False, "message": "The lead is closed."}, 200, "The lead is closed."),
        ({}, 503, "The host app could not update this field (HTTP 503)."),
        ({"ok": True}, 200, "The host did not answer with a result object."),
    ],
    ids=["message", "detail", "ok-false", "silent", "no-result"],
)
def test_a_refusal_shows_the_hosts_message_and_never_tries_the_webhook(
    client, session_factory, world, host_stream, payload, code, message
):
    calls, state = host_stream
    _register(client, world["live"], UPDATE)
    wf_id = _live(client, world["live"], _doc(world["ws"]))
    state["responses"] = [_json_reply(payload, code), _json_reply({"ok": True})]
    _say(session_factory, world["channel"], "wamid.f1")
    status, _, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_FAILED
    assert nodes["set"][2] == message
    assert [c["url"] for c in calls] == [LIVE_URL]


def test_an_automation_of_the_dashboard_keeps_the_webhook(client, session_factory, world, host_stream):
    """No workspace key made it, so its run has no host connection."""
    calls, state = host_stream
    _register(client, world["live"], UPDATE)
    contact_id = _new_contact(session_factory, world["ws"])
    state["responses"] = [_json_reply({"ok": True})]
    status, error, _, _ = _start(session_factory, world["ws"], _doc(world["ws"]), contact_id, owned=False)
    assert status == RUN_SUCCESS, error
    assert [c["url"] for c in calls] == [HOOK_URL]


def test_a_test_run_calls_nobody(client, session_factory, world, host_stream):
    calls, _ = host_stream
    _register(client, world["live"], UPDATE)
    contact_id = _new_contact(session_factory, world["ws"])
    status, error, nodes, _ = _start(session_factory, world["ws"], _doc(world["ws"]), contact_id, test=True)
    assert status == RUN_SUCCESS, error
    assert nodes["set"][1] == {"fieldKey": KEY, "value": None}
    assert calls == []


def _new_contact(session_factory, ws):
    db = session_factory()
    contact = Contact(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, first_name="Ada")
    db.add(contact)
    db.commit()
    contact_id = contact.id
    db.close()
    return contact_id


# -- Ask a question ------------------------------------------------------------
def _ask_doc(ws):
    return {
        "schemaVersion": 1,
        "execution": {"mode": "serialized", "correlationKey": "{{trigger.contact.id}}"},
        "nodes": [
            {"id": "t", "kind": "trigger", "type": "omnichannel.message_received",
             "config": {}, "position": {"x": 0, "y": 0}},
            {"id": "ask", "kind": "action", "type": "omnichannel.ask_question",
             "config": {"contactId": "{{ trigger.contact.id }}", "workspaceId": ws, "mode": "text",
                        "message": "What is your budget?", "answerType": "text", "retryLimit": "0",
                        "timeoutValue": "1", "timeoutUnit": "hours", "saveFieldKey": KEY},
             "position": {"x": 0, "y": 160}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}", "body": "{{ nodes.ask.error }}"},
             "position": {"x": 0, "y": 320}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "ask"},
                  {"id": "e2", "source": "ask", "target": "note", "sourcePort": "failed"}],
    }


def _ask(client, session_factory, world, state, replies):
    wf_id = _live(client, world["live"], _ask_doc(world["ws"]))
    _say(session_factory, world["channel"], "wamid.q1")
    state["responses"] = replies
    _process_answer(session_factory, world["channel"])
    return wf_id


def _process_answer(session_factory, channel):
    from tests.test_omnichannel_webhooks import _process, _wa_payload

    _process(session_factory, channel, _wa_payload(wamid="wamid.q2", from_="60111777888", text="12000"))


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "undeclared"])
def test_a_saved_answer_takes_the_same_path(client, session_factory, world, host_stream, declared):
    calls, state = host_stream
    _register(client, world["live"], UPDATE if declared else OTHER)
    reply = _json_reply({"result": {}} if declared else {"ok": True})
    wf_id = _ask(client, session_factory, world, state, [reply])
    status, error, _, run_id = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    [call] = calls
    body = json.loads(call["content"])
    if declared:
        assert call["url"] == LIVE_URL
        assert call["headers"]["X-Fx-Idempotency-Key"] == f"{run_id}:ask"
        assert body["input"] == {
            "contactId": _contact_id(session_factory), "channelId": world["channel"],
            "fieldKey": KEY, "value": "12000", "clear": False,
        }
    else:
        assert call["url"] == HOOK_URL
        assert body["data"]["value"] == "12000"


def test_a_refused_answer_takes_the_failed_path_with_the_hosts_message(
    client, session_factory, world, host_stream
):
    calls, state = host_stream
    _register(client, world["live"], UPDATE)
    wf_id = _ask(client, session_factory, world, state, [_json_reply({"message": "Budget is locked."}, 422)])
    status, error, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    assert nodes["ask"][2] == "Budget is locked." and nodes["note"][0] == "success"
    assert [c["url"] for c in calls] == [LIVE_URL]


def test_an_unreachable_host_says_why_on_a_saved_answer(client, session_factory, world, host_stream, monkeypatch):
    import app.workflow_engine.actions.http_actions as http_actions

    _register(client, world["live"], UPDATE)
    wf_id = _live(client, world["live"], _ask_doc(world["ws"]))
    _say(session_factory, world["channel"], "wamid.q1")

    def down(*_args, **_kwargs):
        raise http_actions.httpx.ConnectError("refused")

    monkeypatch.setattr(http_actions.httpx.Client, "stream", down)
    _process_answer(session_factory, world["channel"])
    assert "ConnectError" in _last_run(session_factory, wf_id)[2]["ask"][2]


# -- the builder ---------------------------------------------------------------
def test_update_field_is_not_offered_in_call_host_app(client, world):
    _register(client, world["live"], OTHER, UPDATE)
    options = client.get(f"{BASE}/workflows/catalog", headers=world["live"]).json()["options"]
    assert [a["key"] for a in options["hostActions"]] == ["create_lead"]
