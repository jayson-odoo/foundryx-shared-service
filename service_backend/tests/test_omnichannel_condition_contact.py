"""ecohub-nextjs #1475: a Condition reads the customer's current data when the
step runs. Tags, stage, open/closed, channel, message times and custom fields
are this service's own; the assignee and the host's fields come from the signed
``read_contact`` host call (wire contract section 8)."""
import json
import logging
from datetime import timedelta

import pytest

from app.clock import now
from app.models import DEFAULT_TENANT_ID
from app.models.workflow import (
    RUN_FAILED,
    RUN_PENDING,
    RUN_SUCCESS,
    RUN_WAITING,
    Workflow,
    WorkflowRun,
    WorkflowRunNode,
)
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_conversations import _seed_thread
from tests.test_omnichannel_host_call import BASE, HOST_URL, SECRET, _json_reply, host_stream  # noqa: F401
from tests.test_omnichannel_key_workflows import _key, _new_workspace

READ_CONTACT = {
    "key": "read_contact",
    "label": "Read contact",
    "inputs": [{"key": "contactId", "label": "Contact", "type": "text", "required": True}],
    "outputs": [],
}


def _cond(fact, operator, value=None):
    return {"kind": "condition", "fact": fact, "operator": operator, "valueKind": "literal", "value": value}


def _tree(*rules):
    return {"kind": "group", "combinator": "and", "emptyAware": True, "rules": list(rules)}


def _if(tree, node_id="if1"):
    return {"id": node_id, "kind": "if", "type": "if", "config": {"conditions": tree}, "position": {"x": 0, "y": 0}}


def _trigger():
    return {"id": "t", "kind": "trigger", "type": "omnichannel.message_received", "config": {}, "position": {"x": 0, "y": 0}}


def _doc(*nodes, edges=None):
    ids = [n["id"] for n in nodes]
    edges = edges or [{"id": f"e{i}", "source": a, "target": b} for i, (a, b) in enumerate(zip(ids, ids[1:]))]
    return {"schemaVersion": 1, "nodes": list(nodes), "edges": edges}


def _start(session_factory, ws, doc, contact_id, *, created_by="t", test=False, owned=True, record_id=None):
    from modules.omnichannel.models import WorkflowOwner

    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="Decide", description="", draft_definition_json=doc)
    db.add(wf)
    db.flush()
    if owned:
        db.add(WorkflowOwner(tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, workspace_id=ws, created_by=created_by))
    omni = {"contactId": contact_id, "workspaceId": ws} if contact_id else {"workspaceId": ws}
    payload = {"triggeredBy": "event", "omnichannel": omni}
    if record_id:
        payload["recordId"] = record_id
    if test:
        payload["_workflowTest"] = {"sandboxOnly": True}
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID,
        workflow_id=wf.id,
        status=RUN_PENDING,
        definition_snapshot_json=doc,
        trigger_payload_json=payload,
    )
    db.add(run)
    db.commit()
    from app.workflow_engine.executor import run_workflow

    run_id = run.id
    result = run_workflow(db, run_id)
    status, error = result.status, result.error
    nodes = {n.node_id: n for n in db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run_id).all()}
    out = {k: (n.status, n.output_json, n.error) for k, n in nodes.items()}
    db.close()
    return status, error, out, run_id


def _passed(session_factory, ws, tree, contact_id, **kw):
    status, error, nodes, _ = _start(session_factory, ws, _doc(_trigger(), _if(tree)), contact_id, **kw)
    assert status == RUN_SUCCESS, error
    return nodes["if1"][1]["passed"]


def _edit(session_factory, contact_id, **values):
    from modules.omnichannel.models import Contact

    db = session_factory()
    contact = db.query(Contact).filter(Contact.id == contact_id).one()
    for key, value in values.items():
        setattr(contact, key, value)
    db.commit()
    db.close()


def _tag(session_factory, ws, contact_id, name="VIP"):
    from modules.omnichannel.models import ContactTag, ContactTagLink

    db = session_factory()
    tag = ContactTag(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, name=name)
    db.add(tag)
    db.flush()
    db.add(ContactTagLink(tenant_id=DEFAULT_TENANT_ID, contact_id=contact_id, tag_id=tag.id))
    db.commit()
    tag_id = tag.id
    db.close()
    return tag_id


@pytest.fixture
def chat(session_factory):
    ws = _default_workspace_id(session_factory)
    contact_id = _seed_thread(session_factory, messages=[])
    return ws, contact_id


# -- this service's own values -------------------------------------------------
def test_tag_stage_status_custom_field_and_message_times(session_factory, chat):
    from modules.omnichannel.models import ContactField
    from modules.omnichannel.services import lifecycle_service
    from app.models.status import Status as CoreStatus

    ws, cid = chat
    tag_id = _tag(session_factory, ws, cid)
    db = session_factory()
    db.add(ContactField(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, key="budget", label="Budget", type="number"))
    stage = CoreStatus(
        tenant_id=DEFAULT_TENANT_ID, entity_type=lifecycle_service.ENTITY_TYPE, scope_id=ws,
        key="hot", label="Hot", category="ACTIVE", color="#000000", sort_order=1,
    )
    db.add(stage)
    db.commit()
    stage_id = stage.id
    db.close()
    _edit(
        session_factory, cid,
        lifecycle_status_id=stage_id,
        custom_fields_json={"budget": 12000},
        last_incoming_message_at=now() - timedelta(hours=3),
        last_agent_message_at=now() - timedelta(minutes=5),
    )
    yes = [
        _cond("contact.tags", "contains_any", [tag_id]),
        _cond("contact.stage", "eq", stage_id),
        _cond("contact.status", "eq", "OPEN"),
        _cond("contact.field.budget", "gt", 10000),
        _cond("contact.lastMessageAt", "older_than", {"amount": 2, "unit": "hours"}),
        _cond("contact.lastReplyAt", "newer_than", {"amount": 1, "unit": "hours"}),
    ]
    assert _passed(session_factory, ws, _tree(*yes), cid) is True
    for no in (
        _cond("contact.tags", "not_contains", [tag_id]),
        _cond("contact.status", "eq", "CLOSED"),
        _cond("contact.field.budget", "lt", 100),
        _cond("contact.lastMessageAt", "newer_than", {"amount": 2, "unit": "hours"}),
    ):
        assert _passed(session_factory, ws, _tree(no), cid) is False, no


def test_the_channel_of_the_chat(session_factory):
    from modules.omnichannel.models import Channel

    ws = _default_workspace_id(session_factory)
    cid = _seed_thread(session_factory, messages=[{"sender": "CONTACT", "body": "hi"}])
    db = session_factory()
    channel_id = db.query(Channel.id).filter(Channel.workspace_id == ws).first()[0]
    db.close()
    assert _passed(session_factory, ws, _tree(_cond("contact.channelId", "eq", channel_id)), cid) is True
    assert _passed(session_factory, ws, _tree(_cond("contact.channelId", "eq", "other")), cid) is False


def test_a_tag_added_during_a_wait_is_seen_after_it(session_factory, chat):
    from modules.omnichannel.models import ContactTag
    from app.workflow_engine.executor import resume_run

    ws, cid = chat
    db = session_factory()
    tag = ContactTag(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, name="Paid")
    db.add(tag)
    db.commit()
    tag_id = tag.id
    db.close()
    wait = {
        "id": "w", "kind": "action", "type": "omnichannel.wait",
        "config": {"waitValue": "1", "waitUnit": "minutes"}, "position": {"x": 0, "y": 0},
    }
    doc = _doc(_trigger(), wait, _if(_tree(_cond("contact.tags", "contains_any", [tag_id]))))
    doc["execution"] = {"mode": "serialized", "correlationKey": "{{trigger.contact.id}}"}
    status, error, _, run_id = _start(session_factory, ws, doc, cid)
    assert status == RUN_WAITING, error

    from modules.omnichannel.models import ContactTagLink

    db = session_factory()
    db.add(ContactTagLink(tenant_id=DEFAULT_TENANT_ID, contact_id=cid, tag_id=tag_id))
    db.commit()
    resume_run(db, run_id, DEFAULT_TENANT_ID, node_id="w", output={"resumedAt": now().isoformat()})
    node = db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run_id, WorkflowRunNode.node_id == "if1").one()
    assert node.output_json == {"passed": True}
    db.close()


def test_a_run_with_no_contact_says_why(session_factory, chat):
    ws, _ = chat
    status, error, nodes, _ = _start(
        session_factory, ws, _doc(_trigger(), _if(_tree(_cond("contact.status", "eq", "OPEN")))), None
    )
    assert status == RUN_FAILED
    assert "no contact" in nodes["if1"][2]


def test_a_contact_of_another_workspace_is_refused(session_factory, chat):
    from app.workflow_engine.condition_facts import condition_facts

    ws, cid = chat
    other = _new_workspace(session_factory, "Other")
    tree = _tree(_cond("contact.status", "eq", "OPEN"))
    status, _, nodes, _ = _start(session_factory, other, _doc(_trigger(), _if(tree)), cid)
    assert status == RUN_FAILED and "if1" not in nodes

    # The read itself refuses too, whatever started the run.
    _, _, _, run_id = _start(session_factory, other, _doc(_trigger()), None)
    db = session_factory()
    workflow_id = db.query(WorkflowRun.workflow_id).filter(WorkflowRun.id == run_id).scalar()
    ctx = {"trigger.contact.id": cid, "_workflow.workflowId": workflow_id}
    with pytest.raises(Exception, match="outside this workflow's workspace"):
        condition_facts(db, DEFAULT_TENANT_ID, ctx, [tree])
    db.close()


# -- the host's values ---------------------------------------------------------
@pytest.fixture
def host(client, chat):
    ws, cid = chat
    _, hdr = _key(client, ws, "read-key")
    body = {"url": HOST_URL, "secret": SECRET, "actions": [READ_CONTACT]}
    assert client.put(f"{BASE}/host-connection", json=body, headers=hdr).status_code == 200
    return ws, cid, hdr


def _answer(**over):
    result = {
        "assigned": True, "assigneeStaffId": "user_a", "assigneeStaffName": "Daniel Lim",
        "fields": {"ecohub:contact.city": "Penang", "ecohub:lead.budget": 12000},
    }
    result.update(over)
    return _json_reply({"result": result})


def test_assignee_and_host_fields_are_asked_for_once_and_compared(session_factory, host, host_stream):
    ws, cid, _ = host
    calls, state = host_stream
    state["responses"] = [_answer()]
    tree = _tree(
        _cond("contact.assigned", "is_true"),
        _cond("contact.assigneeStaffId", "eq", "user_a"),
        _cond("contact.field.ecohub:contact.city", "eq", "Penang"),
        _cond("contact.field.ecohub:lead.budget", "gt", 10000),
        _cond("contact.field.ecohub:lead.missing", "not_exists"),
    )
    assert _passed(session_factory, ws, tree, cid) is True
    assert len(calls) == 1
    body = json.loads(calls[0]["content"])
    assert body["action"] == "read_contact" and body["nodeId"] == "if1" and body["workspaceId"] == ws
    assert body["input"] == {
        "contactId": cid,
        "fields": ["ecohub:contact.city", "ecohub:lead.budget", "ecohub:lead.missing"],
    }
    assert calls[0]["headers"]["X-Fx-Idempotency-Key"] == f"{body['runId']}:if1"


def test_a_condition_on_own_values_calls_no_host(session_factory, host, host_stream):
    ws, cid, _ = host
    calls, _state = host_stream
    assert _passed(session_factory, ws, _tree(_cond("contact.status", "eq", "OPEN")), cid) is True
    assert calls == []


@pytest.mark.parametrize(
    "reply",
    [
        _json_reply({"detail": "nope"}, status_code=503),
        _json_reply({"result": {"fields": {}}}),
        _json_reply({"ok": True}),
    ],
    ids=["down", "no-assigned", "no-result"],
)
def test_no_answer_from_the_host_fails_the_run(session_factory, host, host_stream, reply):
    ws, cid, _ = host
    _calls, state = host_stream
    state["responses"] = [reply]
    status, _, nodes, _ = _start(
        session_factory, ws, _doc(_trigger(), _if(_tree(_cond("contact.assigned", "is_true")))), cid
    )
    assert status == RUN_FAILED
    assert "host" in nodes["if1"][2].lower()


def test_a_test_run_does_not_call_the_host(session_factory, host, host_stream):
    ws, cid, _ = host
    calls, _state = host_stream
    tree = _tree(_cond("contact.assigneeStaffId", "not_exists"))
    assert _passed(session_factory, ws, tree, cid, test=True) is True
    assert calls == []


def test_an_undeclared_host_is_not_guessed(session_factory, chat, host_stream):
    ws, cid = chat
    status, _, nodes, _ = _start(
        session_factory, ws, _doc(_trigger(), _if(_tree(_cond("contact.assigned", "is_false")))), cid
    )
    assert status == RUN_FAILED
    assert "host" in nodes["if1"][2].lower()


def test_no_customer_value_reaches_the_logs(session_factory, host, host_stream, caplog):
    ws, cid, _ = host
    _calls, state = host_stream
    state["responses"] = [_answer(fields={"ecohub:contact.city": "SECRET-CITY"})]
    _edit(session_factory, cid, custom_fields_json={"note": "SECRET-NOTE"})
    with caplog.at_level(logging.DEBUG):
        _start(
            session_factory, ws,
            _doc(_trigger(), _if(_tree(
                _cond("contact.field.ecohub:contact.city", "eq", "x"),
                _cond("contact.field.note", "eq", "y"),
            ))),
            cid,
        )
    assert "SECRET-CITY" not in caplog.text and "SECRET-NOTE" not in caplog.text
    assert "Sarah" not in caplog.text


# -- the builder's side ---------------------------------------------------------
def test_catalog_lists_the_contact_group(client, session_factory, chat, host):
    ws, cid, hdr = host
    tag_id = _tag(session_factory, ws, cid)
    facts = {f["key"]: f for f in client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["options"]["conditionFacts"]}
    assert facts["contact.tags"]["type"] == "list"
    assert {"value": tag_id, "label": "VIP"} in facts["contact.tags"]["options"]
    for key, type_ in {
        "contact.stage": "enum", "contact.status": "enum", "contact.channelId": "enum",
        "contact.lastMessageAt": "date", "contact.lastReplyAt": "date",
        "contact.assigned": "boolean", "contact.assigneeStaffId": "enum",
    }.items():
        assert facts[key]["type"] == type_, key
    actions = client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["options"]["hostActions"]
    assert "read_contact" not in [a["key"] for a in actions]


def test_without_the_host_call_the_assignee_is_not_offered(client, session_factory):
    ws = _new_workspace(session_factory, "Plain")
    _, hdr = _key(client, ws, "plain-key")
    keys = [f["key"] for f in client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["options"]["conditionFacts"]]
    assert "contact.tags" in keys and "contact.assigned" not in keys


def test_a_draft_on_the_assignee_needs_the_declared_host_call(client, host, session_factory):
    _, _, hdr = host
    doc = _doc(_trigger(), _if(_tree(_cond("contact.assigned", "is_true"))))
    assert client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=hdr).json()["issues"] == []
    ws = _new_workspace(session_factory, "Plain")
    _, plain = _key(client, ws, "plain-key")
    issues = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=plain).json()["issues"]
    assert [i["field"] for i in issues] == ["conditions"]
    created = client.post(f"{BASE}/workflows", json={"name": "x", "draftDefinition": doc}, headers=plain)
    assert created.status_code == 422, created.text
