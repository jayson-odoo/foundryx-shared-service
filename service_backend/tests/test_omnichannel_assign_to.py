"""ecohub-nextjs #1471: the Assign to step and the test-server registration.

The step asks the host app to assign (the host action `assign_staff` with a
`mode`). A workspace key may register its own address on
`/host-connection/this-key`; the automations that key made call it, and once it
is revoked or removed they call nothing at all.
"""
import hashlib
import hmac
import json

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_FAILED, RUN_SUCCESS, Workflow, WorkflowRun, WorkflowRunNode
from modules.omnichannel.models import Contact, ConversationMessage, HostKeyConnection
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id, _seed_channel
from tests.test_omnichannel_host_call import _json_reply, host_stream  # noqa: F401 - fixture
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
LIVE_URL = "https://host.example.com/hooks/live"
TEST_URL = "https://hooks.example.com/hooks/test"
LIVE_SECRET = "l" * 40
TEST_SECRET = "t" * 40
REVOKED = "The key this automation was made with is revoked, so the test server was not called."
REMOVED = "The test server's registration for this automation was removed, so nothing was called."


def _declared(*, mode=True):
    inputs = [
        {"key": "contactId", "label": "Contact", "type": "text", "required": True},
        {"key": "channelId", "label": "Channel", "type": "text"},
        {"key": "staff", "label": "Staff", "type": "text", "required": True},
    ]
    if mode:
        inputs.append({"key": "mode", "label": "Mode", "type": "text", "required": False})
    return [
        {
            "key": "assign_staff",
            "label": "Assign to staff",
            "inputs": inputs,
            # Declared as the host declares them: no `assigned`, no `skipped`.
            "outputs": [
                {"key": "staffId", "label": "Staff id", "type": "text"},
                {"key": "staffName", "label": "Staff name", "type": "text"},
                {"key": "changed", "label": "Changed", "type": "boolean"},
            ],
        }
    ]


def _register(client, hdr, *, this_key=False, mode=True, secret=True):
    body = {"url": TEST_URL if this_key else LIVE_URL, "actions": _declared(mode=mode)}
    if secret:
        body["secret"] = TEST_SECRET if this_key else LIVE_SECRET
    path = "host-connection/this-key" if this_key else "host-connection"
    return client.put(f"{BASE}/{path}", json=body, headers=hdr)


def _answer(staff_id="user_b", name="Aisyah Rahman", **over):
    result = {"staffId": staff_id, "staffName": name, "assigned": bool(staff_id), "changed": True}
    result.update(over)
    return _json_reply({"result": result})


def _doc(**config):
    config = {"contactId": "{{ trigger.contact.id }}", "mode": "round_robin",
              "staffIds": ["user_a", "user_b"], **config}
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": "omnichannel.message_received",
             "config": {}, "position": {"x": 0, "y": 0}},
            {"id": "assign", "kind": "action", "type": "omnichannel.assign_to",
             "config": config, "position": {"x": 0, "y": 160}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {
                 "contactId": "{{ trigger.contact.id }}",
                 "body": "{{ nodes.assign.staffName }}|{{ nodes.assign.staffId }}|"
                         "{{ nodes.assign.assigned }}|{{ nodes.assign.changed }}|"
                         "{{ nodes.assign.skippedStaff }}",
             },
             "position": {"x": 0, "y": 320}},
        ],
        "edges": [
            {"id": "e1", "source": "t", "target": "assign"},
            {"id": "e2", "source": "assign", "target": "note"},
        ],
    }


def _publish(client, hdr, doc, *, name="Assign"):
    created = _create(client, hdr, name=name, draftDefinition=doc)
    assert created.status_code == 201, created.text
    wf_id = created.json()["id"]
    return wf_id, client.post(f"{BASE}/workflows/{wf_id}/publish", headers=hdr)


def _live(client, hdr, doc, **kw):
    wf_id, res = _publish(client, hdr, doc, **kw)
    assert res.status_code == 200, res.text
    res = client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=hdr)
    assert res.status_code == 200, res.text
    return wf_id


def _say(session_factory, channel, wamid, phone="60111777888"):
    _process(session_factory, channel, _wa_payload(wamid=wamid, from_=phone, text="hi"))


def _last_run(session_factory, wf_id):
    db = session_factory()
    run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.workflow_id == wf_id)
        .order_by(WorkflowRun.started_at.desc())
        .first()
    )
    nodes = {
        n.node_id: (n.status, n.output_json, n.error)
        for n in db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run.id)
    }
    out = (run.status, run.error, nodes, run.id)
    db.close()
    return out


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-assign")
    live_key_id, live = _key(client, ws, "production")
    test_key_id, test = _key(client, ws, "test server")
    assert _register(client, live).status_code == 200
    return {
        "ws": ws, "channel": channel, "live": live, "test": test,
        "live_key_id": live_key_id, "test_key_id": test_key_id,
    }


def _revoke(client, world, key_id):
    res = client.post(
        f"/omnichannel/workspaces/{world['ws']}/api-keys/{key_id}/revoke",
        json={},
        headers=_auth(client),
    )
    assert res.status_code == 200, res.text


# ── the step ─────────────────────────────────────────────────────────────────
def test_the_step_is_offered_only_when_the_host_declares_mode(client, world):
    types = lambda hdr: {n["type"] for n in client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["nodes"]}
    assert "omnichannel.assign_to" in types(world["live"])
    assert _register(client, world["live"], mode=False).status_code == 200
    assert "omnichannel.assign_to" not in types(world["live"])
    # Saving is refused, as it is for a Call Host App action the host lacks.
    res = _create(client, world["live"], name="Assign", draftDefinition=_doc())
    assert res.status_code == 422, res.text
    error = res.json()["error"]
    assert error["code"] == "invalid_definition"
    assert error["details"]["field"] == "mode"


@pytest.mark.parametrize(
    "config,field",
    [
        ({"staffIds": []}, None),
        ({"mode": "user", "staffId": ""}, None),
        ({"staffIds": [f"u{i}" for i in range(51)]}, "staffIds"),
    ],
)
def test_publish_wants_between_one_and_fifty_people(client, world, config, field):
    res = _create(client, world["live"], name="Assign", draftDefinition=_doc(**config))
    if res.status_code == 201:  # a draft may still be incomplete
        res = client.post(f"{BASE}/workflows/{res.json()['id']}/publish", headers=world["live"])
    assert res.status_code == 422, res.text
    if field:
        assert res.json()["error"]["details"]["field"] == field


def test_round_robin_asks_the_host_and_later_steps_read_the_answer(
    client, session_factory, world, host_stream
):
    calls, state = host_stream
    wf_id = _live(client, world["live"], _doc())
    state["responses"] = [_answer(skipped=[{"staffId": "user_a", "staffName": "Daniel Lim"}])]

    _say(session_factory, world["channel"], "wamid.a1")

    status, error, nodes, run_id = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    db = session_factory()
    contact_id = db.query(Contact).filter(Contact.phone.like("%60111777888")).one().id
    db.close()
    [call] = calls
    assert call["url"] == LIVE_URL
    body = json.loads(call["content"])
    assert body == {
        "action": "assign_staff",
        "workspaceId": world["ws"],
        "workflowId": wf_id,
        "runId": run_id,
        "nodeId": "assign",
        # No `staff`, although the host declares it required.
        "input": {
            "contactId": contact_id,
            "channelId": world["channel"],
            "mode": "round_robin",
            "staffIds": ["user_a", "user_b"],
        },
    }
    headers = call["headers"]
    assert headers["X-Fx-Idempotency-Key"] == f"{run_id}:assign"
    signed = f"{headers['X-Fx-Timestamp']}.".encode() + call["content"]
    expected = hmac.new(LIVE_SECRET.encode(), signed, hashlib.sha256).hexdigest()
    assert headers["X-Fx-Signature"] == f"sha256={expected}"
    output = nodes["assign"][1]
    assert output["staffId"] == "user_b"
    assert output["assigned"] is True and output["changed"] is True
    assert output["skippedStaff"] == "Daniel Lim"
    db = session_factory()
    note = db.query(ConversationMessage).filter(ConversationMessage.sender_type == "SYSTEM").one()
    assert note.body == "Aisyah Rahman|user_b|True|True|Daniel Lim"
    db.close()


@pytest.mark.parametrize(
    "config,sent",
    [
        ({"mode": "user", "staffId": "user_a"}, {"mode": "user", "staff": "user_a"}),
        ({"mode": "least_open"}, {"mode": "least_open", "staffIds": ["user_a", "user_b"]}),
        ({"mode": "lead_owner"}, {"mode": "lead_owner"}),
        ({"mode": "unassign"}, {"mode": "unassign"}),
    ],
)
def test_each_mode_sends_only_what_it_uses(
    client, session_factory, world, host_stream, config, sent
):
    calls, state = host_stream
    wf_id = _live(client, world["live"], _doc(**config))
    state["responses"] = [_answer()]
    _say(session_factory, world["channel"], "wamid.m1")
    assert _last_run(session_factory, wf_id)[0] == RUN_SUCCESS
    given = json.loads(calls[0]["content"])["input"]
    given.pop("contactId")
    given.pop("channelId")
    assert given == sent


def test_nobody_assignable_is_a_successful_step(client, session_factory, world, host_stream):
    _, state = host_stream
    wf_id = _live(client, world["live"], _doc())
    state["responses"] = [_answer("", "", assigned=False, changed=False)]
    _say(session_factory, world["channel"], "wamid.n1")
    status, error, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    assert nodes["assign"][1]["assigned"] is False
    assert nodes["assign"][1]["staffId"] == ""


@pytest.mark.parametrize(
    "reply,message",
    [
        (lambda: _json_reply({"detail": "conversation_not_found"}, 404), "conversation_not_found"),
        (lambda: _json_reply({"detail": "staff_not_eligible"}, 422), "staff_not_eligible"),
        (lambda: _json_reply({}, 503), "503"),
        (lambda: _json_reply({"result": {"staffName": "x"}}), "staffId"),
        (lambda: _json_reply([1]), "result"),
    ],
)
def test_a_bad_answer_fails_the_step(client, session_factory, world, host_stream, reply, message):
    _, state = host_stream
    wf_id = _live(client, world["live"], _doc())
    state["responses"] = [reply()]
    _say(session_factory, world["channel"], "wamid.e1")
    status, _, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_FAILED
    assert message in (nodes["assign"][2] or "")
    assert "note" not in nodes or nodes["note"][0] != "success"


def test_a_test_run_calls_nobody(client, session_factory, world, host_stream):
    from modules.omnichannel.services.host_assign import omnichannel_assign_to

    calls, _ = host_stream
    wf_id = _live(client, world["live"], _doc())
    _say_ctx = {"_workflow.workflowId": wf_id, "_workflow.isTest": True}
    db = session_factory()
    contact = Contact(tenant_id=DEFAULT_TENANT_ID, workspace_id=world["ws"], first_name="Ada")
    db.add(contact)
    db.commit()
    out = omnichannel_assign_to(
        db, DEFAULT_TENANT_ID,
        {"contactId": contact.id, "mode": "user", "staffId": "user_a"}, _say_ctx,
    )
    db.close()
    assert out["assigned"] is False and out["staffId"] == ""
    assert calls == []


# ── testing on a test server ─────────────────────────────────────────────────
def test_this_key_takes_only_that_keys_automations(client, session_factory, world, host_stream):
    calls, state = host_stream
    assert client.get(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 404
    res = _register(client, world["test"], this_key=True)
    assert res.status_code == 200, res.text
    assert "secret" not in json.dumps(res.json()).lower()
    # Another key sees nothing of it, and the workspace's address is unchanged.
    assert client.get(f"{BASE}/host-connection/this-key", headers=world["live"]).status_code == 404
    assert client.get(f"{BASE}/host-connection", headers=world["test"]).json()["url"] == LIVE_URL

    made_on_test = _live(client, world["test"], _doc(), name="On test")
    state["responses"] = [_answer()]
    _say(session_factory, world["channel"], "wamid.t1")
    assert _last_run(session_factory, made_on_test)[0] == RUN_SUCCESS
    assert [c["url"] for c in calls] == [TEST_URL]
    signed = f"{calls[0]['headers']['X-Fx-Timestamp']}.".encode() + calls[0]["content"]
    expected = hmac.new(TEST_SECRET.encode(), signed, hashlib.sha256).hexdigest()
    assert calls[0]["headers"]["X-Fx-Signature"] == f"sha256={expected}"


def test_a_production_automation_keeps_calling_the_workspace_address(
    client, session_factory, world, host_stream
):
    calls, state = host_stream
    assert _register(client, world["test"], this_key=True).status_code == 200
    made_live = _live(client, world["live"], _doc(), name="On production")
    state["responses"] = [_answer()]
    _say(session_factory, world["channel"], "wamid.p1")
    assert _last_run(session_factory, made_live)[0] == RUN_SUCCESS
    assert [c["url"] for c in calls] == [LIVE_URL]


@pytest.mark.parametrize("ending", ["revoked", "removed"])
def test_an_ended_test_registration_calls_nothing(
    client, session_factory, world, host_stream, ending
):
    calls, _ = host_stream
    assert _register(client, world["test"], this_key=True).status_code == 200
    wf_id = _live(client, world["test"], _doc(), name="On test")
    if ending == "revoked":
        _revoke(client, world, world["test_key_id"])
        reason = REVOKED
    else:
        res = client.delete(f"{BASE}/host-connection/this-key", headers=world["test"])
        assert res.status_code == 204, res.text
        reason = REMOVED

    _say(session_factory, world["channel"], "wamid.z1")

    status, error, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_FAILED
    assert nodes["assign"][2] == reason
    assert calls == []
    # Publishing it again is refused by any key of the workspace.
    res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["live"])
    assert res.status_code == 422 and res.json()["error"]["code"] == "invalid_definition", res.text


def test_call_host_app_follows_the_same_rule(client, session_factory, world, host_stream):
    calls, _ = host_stream
    assert _register(client, world["test"], this_key=True).status_code == 200
    doc = _doc()
    doc["nodes"][1] = {
        "id": "assign", "kind": "action", "type": "omnichannel.host_call",
        "config": {"action": "assign_staff", "inputs": [
            {"key": "contactId", "value": "{{ trigger.contact.id }}"},
            {"key": "staff", "value": "user_a"},
        ]},
        "position": {"x": 0, "y": 160},
    }
    doc["nodes"] = doc["nodes"][:2]
    doc["edges"] = doc["edges"][:1]
    wf_id = _live(client, world["test"], doc, name="Host step")
    client.delete(f"{BASE}/host-connection/this-key", headers=world["test"])
    _say(session_factory, world["channel"], "wamid.h1")
    status, _, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_FAILED and nodes["assign"][2] == REMOVED
    assert calls == []


def test_a_removed_registration_offers_nothing_until_it_is_registered_again(client, session_factory, world):
    assert _register(client, world["test"], this_key=True).status_code == 200
    assert client.delete(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 204
    assert client.get(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 404
    assert client.delete(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 404
    catalog = client.get(f"{BASE}/workflows/catalog", headers=world["test"]).json()
    assert catalog["options"]["hostActions"] == []
    assert "omnichannel.assign_to" not in {n["type"] for n in catalog["nodes"]}
    # The address and secret are gone from the database, not only hidden.
    db = session_factory()
    row = db.query(HostKeyConnection).filter(HostKeyConnection.api_key_id == world["test_key_id"]).one()
    assert (row.url, row.secret_encrypted, row.actions_json) == (None, None, None)
    db.close()
    assert _register(client, world["test"], this_key=True, secret=False).status_code == 422
    assert _register(client, world["test"], this_key=True).status_code == 200
    assert client.get(f"{BASE}/host-connection/this-key", headers=world["test"]).json()["url"] == TEST_URL


def test_a_registration_never_reaches_another_workspace(client, session_factory, world, host_stream):
    calls, _ = host_stream
    other = _new_workspace(session_factory)
    _, other_key = _key(client, other, "other")
    assert _register(client, other_key, this_key=True).status_code == 200
    assert client.get(f"{BASE}/host-connection", headers=other_key).status_code == 404
    catalog = client.get(f"{BASE}/workflows/catalog", headers=world["test"]).json()
    assert {a["key"] for a in catalog["options"]["hostActions"]} == {"assign_staff"}
    assert client.get(f"{BASE}/host-connection/this-key", headers=world["test"]).status_code == 404


def test_this_key_refuses_an_address_that_is_not_https(client, world):
    res = client.put(
        f"{BASE}/host-connection/this-key",
        json={"url": "http://hooks.example.com/x", "secret": TEST_SECRET, "actions": []},
        headers=world["test"],
    )
    assert res.status_code == 422, res.text
