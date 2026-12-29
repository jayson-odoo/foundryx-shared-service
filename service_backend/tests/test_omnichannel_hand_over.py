"""ecohub-nextjs #1482: an automation starts another one of the same workspace
for the same customer, with named values; never across workspaces; off and
archived targets fail clearly; loops and fan-out stop."""
from app.models import DEFAULT_TENANT_ID
from app.models.workflow import (
    MAX_RUN_DEPTH,
    RUN_FAILED,
    RUN_SUCCESS,
    Workflow,
    WorkflowRun,
    WorkflowRunNode,
)
from modules.omnichannel.models import Channel, Contact
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_condition_contact import BASE, _start
from tests.test_omnichannel_conversations import _seed_thread
from tests.test_omnichannel_key_workflows import _key, _new_workspace
from tests.test_omnichannel_workflow_waits import _inbound


def _contact(session_factory, ws):
    from modules.omnichannel.models import Contact

    contact_id = _seed_thread(session_factory, messages=[])
    db = session_factory()
    db.get(Contact, contact_id).workspace_id = ws
    db.commit()
    db.close()
    return contact_id


def _node(node_id, node_type, config=None, kind="action"):
    return {"id": node_id, "kind": kind, "type": node_type, "config": config or {}, "position": {"x": 0, "y": 0}}


def _doc(trigger, *steps):
    nodes = [trigger, *steps]
    edges = [
        {"id": f"e{i}", "source": a["id"], "target": b["id"]} for i, (a, b) in enumerate(zip(nodes, nodes[1:]))
    ]
    return {"schemaVersion": 1, "nodes": nodes, "edges": edges}


def _started_by(ws):
    return _node(
        "t",
        "omnichannel.automation_started",
        {"workspaceId": ws, "inputs": [{"key": "reason", "label": "Reason"}]},
        kind="trigger",
    )


def _start_step(target, node_id="go", **config):
    return _node(node_id, "workflow.trigger", {"workflowId": target, **config})


def _note():
    return _node(
        "note",
        "omnichannel.add_comment",
        {"contactId": "{{ trigger.contact.id }}", "body": "Because {{ trigger.input.reason }}"},
    )


def _publish(client, hdr, workflow_id):
    """Publish and switch on: a new automation starts off."""
    r = client.post(f"{BASE}/workflows/{workflow_id}/publish", headers=hdr)
    assert r.status_code == 200, r.text
    on = client.put(f"{BASE}/workflows/{workflow_id}/active", json={"isActive": True}, headers=hdr)
    assert on.status_code == 200, on.text


def _create(client, hdr, doc, name="A", publish=True):
    made = client.post(f"{BASE}/workflows", json={"name": name, "description": "", "draftDefinition": doc}, headers=hdr)
    assert made.status_code == 201, made.text
    workflow_id = made.json()["id"]
    if publish:
        _publish(client, hdr, workflow_id)
    return workflow_id


def _runs(session_factory, workflow_id):
    db = session_factory()
    try:
        return db.query(WorkflowRun).filter(WorkflowRun.workflow_id == workflow_id).all()
    finally:
        db.close()


def _outputs(session_factory, run_id):
    db = session_factory()
    try:
        rows = db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run_id).all()
        return {r.node_id: (r.status, r.output_json, r.error) for r in rows}
    finally:
        db.close()


def _setup(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, hdr = _key(client, ws, "hand-over")
    return ws, hdr, _contact(session_factory, ws)


def test_the_started_automation_gets_the_customer_and_the_value_and_runs_link(client, session_factory):
    from modules.omnichannel.models import ConversationMessage

    ws, hdr, contact = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()), name="Child")
    caller = _doc(
        _node("t", "omnichannel.message_received", kind="trigger"),
        _start_step(child, values=[{"key": "reason", "value": "asked for {{ trigger.contact.id }}"}]),
    )

    # A message event's record is the message, not the customer.
    status, error, nodes, run_id = _start(session_factory, ws, caller, contact, record_id="a-message-id")

    assert status == RUN_SUCCESS, error
    assert nodes["go"][1]["workflowName"] == "Child"
    (run,) = _runs(session_factory, child)
    assert run.status == RUN_SUCCESS, run.error
    assert run.triggered_by_run_id == run_id and nodes["go"][1]["runId"] == run.id
    seen = _outputs(session_factory, run.id)["t"][1]
    assert seen["parentRunId"] == run_id and seen["contact"]["id"] == contact
    assert seen["parentWorkflowName"] == "Decide"
    assert seen["reason"] == f"asked for {contact}"
    db = session_factory()
    bodies = [m.body for m in db.query(ConversationMessage).filter(ConversationMessage.contact_id == contact).all()]
    db.close()
    assert any(f"Because asked for {contact}" in (b or "") for b in bodies), bodies


def test_the_picker_lists_only_this_workspace_s_startable_automations(client, session_factory):
    ws, hdr, _ = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()), name="Child")
    _create(client, hdr, _doc(_started_by(ws), _note()), name="Draft", publish=False)
    other = _new_workspace(session_factory, "Other")
    _, other_hdr = _key(client, other, "other")
    _create(client, other_hdr, _doc(_started_by(other), _note()), name="Theirs")

    catalog = client.get(f"{BASE}/workflows/catalog", headers=hdr).json()

    assert catalog["options"]["automations"] == [{"id": child, "name": "Child"}]
    nodes = {n["type"]: n for n in catalog["nodes"]}
    assert nodes["workflow.trigger"]["label"] == "Trigger another automation"
    assert [f["key"] for f in nodes["workflow.trigger"]["fields"]] == ["workflowId", "values"]
    assert nodes["omnichannel.automation_started"]["label"] == "Started by another automation"


def test_another_workspace_s_automation_is_refused_on_save_publish_and_run(client, session_factory):
    ws, hdr, contact = _setup(client, session_factory)
    other = _new_workspace(session_factory, "Other")
    _, other_hdr = _key(client, other, "other")
    theirs = _create(client, other_hdr, _doc(_started_by(other), _note()), name="Theirs")
    typed_in = _doc(_started_by(ws), _start_step(theirs))

    saved = client.post(f"{BASE}/workflows", json={"name": "X", "description": "", "draftDefinition": typed_in}, headers=hdr)
    assert saved.status_code == 422 and "workflowId is not in this workspace" in saved.text

    mine = _create(client, hdr, _doc(_started_by(ws), _note()), publish=False)
    db = session_factory()
    db.get(Workflow, mine).draft_definition_json = typed_in
    db.commit()
    db.close()
    published = client.post(f"{BASE}/workflows/{mine}/publish", headers=hdr)
    assert published.status_code == 422 and "not in this workspace" in published.text

    status, _, nodes, _ = _start(session_factory, ws, typed_in, contact)
    assert status == RUN_FAILED and "record_not_in_workspace" in nodes["go"][2]
    assert _runs(session_factory, theirs) == []


def test_a_merged_contact_from_another_workspace_is_refused(client, session_factory):
    ws, hdr, _ = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()))
    other = _new_workspace(session_factory, "Other")
    foreign = _contact(session_factory, other)

    status, _, nodes, _ = _start(
        session_factory, ws, _doc(_started_by(ws), _start_step(child, contactId=foreign)), None
    )

    assert status == RUN_FAILED and "record_not_in_workspace" in nodes["go"][2]
    assert _runs(session_factory, child) == []


def test_a_key_may_not_name_a_contact_or_a_payload(client, session_factory):
    ws, hdr, contact = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()))

    for extra in ({"contactId": contact}, {"payload": "{}"}):
        r = client.post(
            f"{BASE}/workflows",
            json={"name": "X", "description": "", "draftDefinition": _doc(_started_by(ws), _start_step(child, **extra))},
            headers=hdr,
        )
        assert r.status_code == 422, r.text


def test_off_and_archived_targets_fail_clearly(client, session_factory):
    ws, hdr, contact = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()), name="Child")
    caller = _doc(_started_by(ws), _start_step(child))

    assert client.put(f"{BASE}/workflows/{child}/active", json={"isActive": False}, headers=hdr).status_code == 200
    status, error, _, _ = _start(session_factory, ws, caller, contact)
    assert status == RUN_FAILED and '"Child" is off' in error

    assert client.delete(f"{BASE}/workflows/{child}", headers=hdr).status_code == 204
    status, error, _, _ = _start(session_factory, ws, caller, contact)
    assert status == RUN_FAILED and '"Child" is archived' in error


def test_two_automations_that_start_each_other_stop_at_the_depth_limit(client, session_factory):
    ws, hdr, contact = _setup(client, session_factory)
    first = _create(client, hdr, _doc(_started_by(ws), _note()), name="First", publish=False)
    second = _create(client, hdr, _doc(_started_by(ws), _start_step(first)), name="Second")
    patched = client.patch(
        f"{BASE}/workflows/{first}", json={"draftDefinition": _doc(_started_by(ws), _start_step(second))}, headers=hdr
    )
    assert patched.status_code == 200, patched.text
    _publish(client, hdr, first)

    _start(session_factory, ws, _doc(_started_by(ws), _start_step(first)), contact)

    runs = _runs(session_factory, first) + _runs(session_factory, second)
    assert sorted(r.depth for r in runs) == list(range(1, MAX_RUN_DEPTH + 1))
    deepest = max(runs, key=lambda r: r.depth)
    assert deepest.status == RUN_FAILED and "depth limit" in deepest.error


def test_one_chain_cannot_start_runs_without_end(client, session_factory):
    from modules.omnichannel.services.hand_over import MAX_CHAIN_RUNS

    ws, hdr, contact = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()))
    steps = [_start_step(child, node_id=f"go{i}") for i in range(MAX_CHAIN_RUNS + 3)]

    status, error, _, _ = _start(session_factory, ws, _doc(_started_by(ws), *steps), contact)

    assert status == RUN_FAILED and "Too many automations" in error
    assert len(_runs(session_factory, child)) == MAX_CHAIN_RUNS - 1


def test_a_staff_workflow_is_not_held_to_a_workspace_or_a_chain_limit(client, session_factory):
    ws, hdr, contact = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()))
    steps = [_start_step(child, node_id=f"go{i}") for i in range(30)]
    trigger = _node("t", "manual", kind="trigger")

    status, error, _, _ = _start(
        session_factory, ws, _doc(trigger, *[{**s, "config": {**s["config"], "contactId": contact}} for s in steps]), None, owned=False
    )

    assert status == RUN_SUCCESS, error
    runs = _runs(session_factory, child)
    assert len(runs) == 30
    # The workspace key that reads these runs never learns a staff automation's name.
    assert not _outputs(session_factory, runs[0].id)["t"][1].get("parentWorkflowName")


def test_a_real_incoming_message_branches_then_hands_over_and_jumps(client, session_factory):
    """The whole path with a real inbound message: Branch on its text, start
    another automation with a value, and repeat it once with Jump to."""
    from modules.omnichannel.models import ConversationMessage

    ws, hdr, _ = _setup(client, session_factory)
    child = _create(client, hdr, _doc(_started_by(ws), _note()), name="Child")
    message = "{{ trigger.message.text }}"
    paths = [
        {
            "id": "p1",
            "name": "Price",
            "conditions": {
                "kind": "group",
                "combinator": "and",
                "emptyAware": True,
                "rules": [
                    {"kind": "condition", "fact": "trigger.message.text", "operator": "contains",
                     "valueKind": "literal", "value": "price"}
                ],
            },
        }
    ]
    caller = {
        "schemaVersion": 1,
        "nodes": [
            _node("t", "omnichannel.message_received", kind="trigger"),
            _node("b", "logic.branch", {"paths": paths}),
            _start_step(child, values=[{"key": "reason", "value": message}]),
            _node("j", "logic.jump", {"targetNodeId": "go", "maxJumps": 1}),
        ],
        "edges": [
            {"id": "1", "source": "t", "target": "b"},
            {"id": "2", "source": "b", "target": "go", "sourcePort": "p1"},
            {"id": "3", "source": "go", "target": "j"},
        ],
    }
    mine = _create(client, hdr, caller, name="Caller")
    db = session_factory()
    channel_id = db.query(Channel).filter(Channel.workspace_id == ws).first().id
    db.close()

    _inbound(session_factory, channel_id, wamid="wamid.hand-over", phone="60155500011", text="what is the price?")

    (run,) = _runs(session_factory, mine)
    assert run.status == RUN_SUCCESS, run.error
    children = _runs(session_factory, child)
    assert [r.status for r in children] == [RUN_SUCCESS, RUN_SUCCESS], [r.error for r in children]
    db = session_factory()
    contact = db.query(Contact).filter(Contact.phone == "+60155500011").one().id
    bodies = [m.body for m in db.query(ConversationMessage).filter(ConversationMessage.contact_id == contact).all()]
    db.close()
    assert bodies.count("Because what is the price?") == 2, bodies
    assert _outputs(session_factory, children[0].id)["t"][1]["channel"]["id"] == channel_id
