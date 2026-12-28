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
from app.models.workflow import RUN_SUCCESS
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
    _say,
)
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


def _doc(ws, *, failed=False, **config):
    config = {"contactId": "{{ trigger.contact.id }}", "workspaceId": ws, "fieldKey": KEY,
              "value": "Caf\u00e9 {{ trigger.contact.phone }}", **config}
    nodes = [
        {"id": "t", "kind": "trigger", "type": "omnichannel.message_received",
         "config": {}, "position": {"x": 0, "y": 0}},
        {"id": "set", "kind": "action", "type": "omnichannel.update_field",
         "config": config, "position": {"x": 0, "y": 160}},
    ]
    edges = [{"id": "e1", "source": "t", "target": "set"}]
    if failed:
        nodes.append({"id": "note", "kind": "action", "type": "omnichannel.add_comment",
                      "config": {"contactId": "{{ trigger.contact.id }}", "body": "{{ nodes.set.error }}"},
                      "position": {"x": 0, "y": 320}})
        edges.append({"id": "e2", "source": "set", "target": "note", "sourcePort": "failed"})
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
