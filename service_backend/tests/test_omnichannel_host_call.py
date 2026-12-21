"""The signed host step (`omnichannel.host_call`): the host connection routes,
the publish gate for declared actions, and the signed request a run sends.

Source: ECN-425 part ss-host-step - a workflow node that calls the owning host
app with a signed request (per-workspace secret, timestamp, body hash) and typed
host-declared actions whose results later steps can use.
"""
import hashlib
import hmac
import json
import uuid

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_PENDING, Workflow, WorkflowRun, WorkflowRunNode
from tests.test_http_workflow_action import _FakeStream
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_key_workflows import _key, _new_workspace

BASE = "/api/v1/omnichannel"
SECRET = "s" * 40
HOST_URL = "https://host.example.com/hooks/workflows"
ACTIONS = [
    {
        "key": "create_lead",
        "label": "Create lead and link chat",
        "inputs": [
            {"key": "name", "label": "Name", "type": "text", "required": True},
            {"key": "budget", "label": "Budget", "type": "number"},
        ],
        "outputs": [{"key": "leadId", "label": "Lead", "type": "text"}, {"key": "score", "type": "number"}],
    },
    {
        "key": "assign_staff",
        "label": "Assign to staff",
        "inputs": [{"key": "leadId", "label": "Lead", "type": "text", "required": True}],
        "outputs": [{"key": "staffName", "label": "Staff", "type": "text"}],
    },
]


def _put(client, hdr, **over):
    body = {"url": HOST_URL, "secret": SECRET, "actions": ACTIONS, **over}
    return client.put(f"{BASE}/host-connection", json=body, headers=hdr)


def _node(node_id, type_, config):
    return {"id": node_id, "kind": "action", "type": type_, "config": config, "position": {"x": 0, "y": 0}}


def _trigger():
    return {"id": "t", "kind": "trigger", "type": "omnichannel.message_received", "config": {}, "position": {"x": 0, "y": 0}}


def _chain_doc():
    return {
        "schemaVersion": 2,
        "nodes": [
            _trigger(),
            _node("h1", "omnichannel.host_call", {
                "action": "create_lead",
                "inputs": [{"key": "name", "value": "{{ trigger.contact.name }}"}, {"key": "budget", "value": "1500.5"}],
            }),
            _node("h2", "omnichannel.host_call", {
                "action": "assign_staff",
                "inputs": [{"key": "leadId", "value": "{{ nodes.h1.result.leadId }}"}],
            }),
        ],
        "edges": [{"id": "e1", "source": "t", "target": "h1"}, {"id": "e2", "source": "h1", "target": "h2"}],
    }


@pytest.fixture
def wired(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, hdr = _key(client, ws, "host-key")
    assert _put(client, hdr).status_code == 200
    return ws, hdr


@pytest.fixture
def host_stream(monkeypatch):
    """Fake the guarded HTTP client under the shared request reader; the signing
    and body building above it stay real."""
    import app.workflow_engine.actions.http_actions as http_actions

    calls = []
    state = {"responses": []}

    def fake_stream(_client, method, url, *, headers=None, content=None):
        calls.append({"method": method, "url": url, "headers": dict(headers or {}), "content": content})
        return state["responses"].pop(0)

    monkeypatch.setattr(http_actions.httpx.Client, "stream", fake_stream)
    return calls, state


def _json_reply(payload, status_code=200):
    return _FakeStream(
        status_code=status_code,
        headers={"content-type": "application/json"},
        body=json.dumps(payload).encode(),
    )


def _run(session_factory, ws, doc, name="Ada"):
    from modules.omnichannel.models import WorkflowOwner

    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="Host", description="", draft_definition_json=doc)
    db.add(wf)
    db.flush()
    db.add(WorkflowOwner(tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, workspace_id=ws, created_by="t"))
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID,
        workflow_id=wf.id,
        status=RUN_PENDING,
        definition_snapshot_json=doc,
        trigger_payload_json={"triggeredBy": "event", "omnichannel": {"contactName": name, "workspaceId": ws}},
    )
    db.add(run)
    db.commit()
    from app.workflow_engine.executor import run_workflow

    result = run_workflow(db, run.id)
    nodes = {n.node_id: n for n in db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run.id).all()}
    return result, nodes, run.id


# -- the connection routes -----------------------------------------------------
def test_connection_is_stored_per_workspace_and_never_returns_the_secret(client, session_factory, wired):
    ws, hdr = wired
    got = client.get(f"{BASE}/host-connection", headers=hdr)
    assert got.status_code == 200
    assert got.json()["workspaceId"] == ws and got.json()["url"] == HOST_URL
    assert [a["key"] for a in got.json()["actions"]] == ["create_lead", "assign_staff"]
    assert SECRET not in got.text and "secret" not in got.json()

    other_ws = _new_workspace(session_factory, "Other")
    _, other_hdr = _key(client, other_ws, "other-key")
    assert client.get(f"{BASE}/host-connection", headers=other_hdr).status_code == 404

    # A replace without a secret keeps the stored one; the first PUT needs it.
    assert _put(client, hdr, secret=None, actions=ACTIONS[:1]).status_code == 200
    assert _put(client, other_hdr, secret=None).status_code == 422

    assert client.delete(f"{BASE}/host-connection", headers=hdr).status_code == 204
    assert client.get(f"{BASE}/host-connection", headers=hdr).status_code == 404


@pytest.mark.parametrize(
    "over",
    [
        {"url": "http://host.example.com/x"},
        {"secret": "short"},
        {"actions": [{"key": "bad key"}]},
        {"actions": [{"key": "a", "inputs": [{"key": "x", "type": "date"}]}]},
        {"actions": [{"key": "a"}, {"key": "a"}]},
    ],
)
def test_connection_refuses_a_bad_body(client, wired, over):
    _, hdr = wired
    r = _put(client, hdr, **over)
    assert r.status_code == 422, r.text


# -- the publish gate and the catalog ----------------------------------------------
def test_catalog_lists_the_step_and_the_declared_actions(client, wired):
    _, hdr = wired
    body = client.get(f"{BASE}/workflows/catalog", headers=hdr).json()
    assert "omnichannel.host_call" in [n["type"] for n in body["nodes"]]
    assert [a["key"] for a in body["options"]["hostActions"]] == ["create_lead", "assign_staff"]


def test_a_draft_must_name_a_declared_action_with_its_required_inputs(client, wired):
    _, hdr = wired

    def check(config):
        doc = {"schemaVersion": 1, "nodes": [_trigger(), _node("h", "omnichannel.host_call", config)], "edges": [{"id": "e", "source": "t", "target": "h"}]}
        body = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=hdr).json()
        return [i["message"] for i in body["issues"]]

    assert check({"action": "create_lead", "inputs": [{"key": "name", "value": "x"}]}) == []
    assert any("does not declare" in m for m in check({"action": "delete_everything"}))
    assert any('"Name" is required' in m for m in check({"action": "create_lead", "inputs": []}))
    assert any('"colour" is not an input' in m
               for m in check({"action": "create_lead", "inputs": [{"key": "name", "value": "x"}, {"key": "colour", "value": "r"}]}))


# -- the run -------------------------------------------------------------------
def test_run_sends_a_signed_request_and_a_later_step_uses_the_result(session_factory, wired, host_stream):
    ws, _ = wired
    calls, state = host_stream
    state["responses"] = [
        _json_reply({"result": {"leadId": "L-9", "score": "7", "ignored": "x"}}),
        _json_reply({"result": {"staffName": "Mei"}}),
    ]
    result, nodes, run_id = _run(session_factory, ws, _chain_doc())
    assert result.status == "success", [(n.node_id, n.error) for n in nodes.values()]

    first = calls[0]
    assert first["method"] == "POST" and first["url"] == HOST_URL
    body = first["content"]
    assert json.loads(body) == {
        "action": "create_lead",
        "workspaceId": ws,
        "workflowId": json.loads(body)["workflowId"],
        "runId": run_id,
        "nodeId": "h1",
        "input": {"name": "Ada", "budget": 1500.5},
    }
    h = first["headers"]
    assert h["X-Fx-Content-Sha256"] == hashlib.sha256(body).hexdigest()
    expected = "sha256=" + hmac.new(
        SECRET.encode(), h["X-Fx-Timestamp"].encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    assert h["X-Fx-Signature"] == expected
    assert h["X-Fx-Idempotency-Key"] == f"{run_id}:h1"

    out = nodes["h1"].output_json
    assert out["result.leadId"] == "L-9" and out["result.score"] == 7
    assert "result.ignored" not in out, "only declared outputs are kept"
    assert json.loads(calls[1]["content"])["input"] == {"leadId": "L-9"}
    assert nodes["h2"].output_json["result.staffName"] == "Mei"


@pytest.mark.parametrize(
    "reply, message",
    [
        (_json_reply({"result": {"score": 1}}), "missing"),
        (_json_reply({"result": {"leadId": "L", "score": "high"}}), "must be a number"),
        (_json_reply({"nope": 1}), "result object"),
        (_json_reply({"error": "no"}, status_code=500), "status 500"),
    ],
)
def test_a_bad_host_answer_fails_the_step(session_factory, wired, host_stream, reply, message):
    ws, _ = wired
    _, state = host_stream
    state["responses"] = [reply]
    result, nodes, _ = _run(session_factory, ws, _chain_doc())
    assert result.status != "success"
    assert message in (nodes["h1"].error or "")


def test_the_run_refuses_an_action_the_host_does_not_declare_and_a_missing_input(session_factory, wired, host_stream):
    ws, _ = wired
    calls, _ = host_stream
    undeclared = _chain_doc()
    undeclared["nodes"][1]["config"]["action"] = "drop_table"
    _, nodes, _ = _run(session_factory, ws, undeclared)
    assert "does not declare" in nodes["h1"].error

    blank = _chain_doc()
    blank["nodes"][1]["config"]["inputs"] = [{"key": "name", "value": "{{ trigger.contact.phone }}"}]
    _, nodes, _ = _run(session_factory, ws, blank)
    assert "empty after merging" in nodes["h1"].error
    assert calls == [], "nothing is sent for either"


def test_a_workflow_with_no_owner_workspace_cannot_call_a_host(session_factory, host_stream):
    from modules.omnichannel.services.host_call import omnichannel_host_call
    from modules.omnichannel.services.workflow_actions import ActionError

    db = session_factory()
    ctx = {"_workflow.workflowId": str(uuid.uuid4())}
    with pytest.raises(ActionError, match="workspace key"):
        omnichannel_host_call(db, DEFAULT_TENANT_ID, {"action": "create_lead"}, ctx)
