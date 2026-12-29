"""ecohub-nextjs #1484: the Jump to step - go back to an earlier step, at most a
set number of times, then continue on "Limit reached"."""
import json

import pytest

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
from app.workflow_engine import registry
from app.workflow_engine.schemas import definition_issues, parse_definition
from modules.omnichannel.models import WorkflowWait
from tests.test_omnichannel_host_call import (  # noqa: F401
    ACTIONS,
    _json_reply,
    host_stream,
    wired,
)


def _node(node_id, type_, config=None, kind="action"):
    return {
        "id": node_id, "kind": kind, "type": type_,
        "config": {"name": node_id, **(config or {})}, "position": {"x": 0, "y": 0},
    }


def _trigger(type_="manual"):
    return _node("t", type_, kind="trigger")


def _jump(node_id, target, limit=3):
    return _node(node_id, "logic.jump", {"targetNodeId": target, "maxJumps": limit})


def _if(node_id, fact=None, value=None):
    tree = None
    if fact:
        tree = {
            "kind": "group", "combinator": "and",
            "rules": [{"kind": "condition", "fact": fact, "operator": "eq", "valueKind": "literal", "value": value}],
        }
    return _node(node_id, "if", {"conditions": tree}, kind="if")


def _doc(nodes, *edges):
    built = []
    for i, edge in enumerate(edges):
        source, target, *port = edge
        built.append({"id": f"e{i}", "source": source, "target": target, **({"sourcePort": port[0]} if port else {})})
    return {"schemaVersion": 2, "nodes": nodes, "edges": built}


@pytest.fixture
def counter(monkeypatch):
    """A step whose output changes on every visit."""
    seen = {"n": 0}

    def run(_db, _tenant, _config, _ctx):
        seen["n"] += 1
        return {"n": seen["n"]}

    registry.get_action("logic.jump")  # core registered before the patch
    monkeypatch.setitem(
        registry._ACTIONS, "test.counter",
        registry.ActionDef(key="test.counter", label="Count", description="", icon="Zap", category="Test", executor=run),
    )
    return seen


def _start(session_factory, doc, payload=None, workspace_id=None):
    from modules.omnichannel.models import WorkflowOwner

    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="Loop", description="", draft_definition_json=doc)
    db.add(wf)
    db.flush()
    if workspace_id:
        db.add(WorkflowOwner(tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, workspace_id=workspace_id, created_by="t"))
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, status=RUN_PENDING,
        definition_snapshot_json=doc, trigger_payload_json=payload or {"triggeredBy": "manual"},
    )
    db.add(run)
    db.commit()
    from app.workflow_engine.executor import run_workflow

    result = run_workflow(db, run.id)
    out = (result.status, result.error, _rows(db, run.id), run.id)
    db.close()
    return out


def _rows(db, run_id):
    rows = (
        db.query(WorkflowRunNode)
        .filter(WorkflowRunNode.run_id == run_id)
        .order_by(WorkflowRunNode.order_index)
        .all()
    )
    return [(r.node_id, r.status, r.output_json) for r in rows]


def _ran(rows):
    return [node for node, status, _ in rows if status == "success"]


def test_jumps_three_times_then_takes_limit_reached_with_the_latest_values(session_factory, counter):
    doc = _doc(
        [_trigger(), _node("count", "test.counter"), _jump("back", "count", 3), _if("end", "nodes.count.n", 4)],
        ("t", "count"), ("count", "back"), ("back", "end", "limit"),
    )
    status, error, rows, _ = _start(session_factory, doc)
    assert status == RUN_SUCCESS, error
    assert _ran(rows) == ["t", "count", "back"] + ["count", "back"] * 3 + ["end"]
    assert rows[-1][2] == {"passed": True}, "the step after reads the fourth visit's value"
    assert [o["jumps"] for n, _, o in rows if n == "back"] == [1, 2, 3, 3]
    assert [o["branch"] for n, _, o in rows if n == "back"] == ["jump", "jump", "jump", "limit"]


def test_the_default_is_three_jumps(session_factory, counter):
    jump = _node("back", "logic.jump", {"targetNodeId": "count"})
    doc = _doc([_trigger(), _node("count", "test.counter"), jump], ("t", "count"), ("count", "back"))
    status, _, _, _ = _start(session_factory, doc)
    assert status == RUN_SUCCESS and counter["n"] == 4


def test_a_merge_with_a_branch_outside_the_loop_runs_on_every_visit(session_factory, counter):
    doc = _doc(
        [_trigger(), _if("gate", "trigger.triggeredBy", "nobody"), _node("side", "test.counter"),
         _node("merge", "test.counter"), _jump("back", "gate", 2)],
        ("t", "gate"), ("t", "side"), ("gate", "merge", "true"), ("side", "merge"), ("merge", "back"),
    )
    status, error, rows, _ = _start(session_factory, doc)
    assert status == RUN_SUCCESS, error
    assert _ran(rows).count("merge") == 3 and _ran(rows).count("side") == 1


def test_the_run_stops_at_the_total_step_limit(session_factory, counter, monkeypatch):
    from app.workflow_engine import executor

    monkeypatch.setattr(executor, "MAX_RUN_STEPS", 7)
    doc = _doc(
        [_trigger(), _node("count", "test.counter"), _jump("inner", "count", 10), _jump("outer", "count", 10)],
        ("t", "count"), ("count", "inner"), ("inner", "outer", "limit"),
    )
    status, error, rows, _ = _start(session_factory, doc)
    assert status == RUN_FAILED
    assert "limit of 7 steps" in error
    assert len(_ran(rows)) == 7


@pytest.mark.parametrize(
    "config,message",
    [
        ({"targetNodeId": "t"}, "cannot jump to the trigger"),
        ({"targetNodeId": "back"}, "cannot jump to itself"),
        ({"targetNodeId": "gone"}, "removed"),
        ({"targetNodeId": ""}, "choose the step"),
        ({"targetNodeId": "after"}, "earlier step"),
        ({"targetNodeId": "count", "maxJumps": 0}, "1 to 10"),
        ({"targetNodeId": "count", "maxJumps": 11}, "1 to 10"),
        ({"targetNodeId": "count", "maxJumps": "many"}, "1 to 10"),
    ],
)
def test_check_refuses_a_jump_that_cannot_work(config, message):
    doc = _doc(
        [_trigger(), _if("count"), _node("back", "logic.jump", config), _if("after")],
        ("t", "count"), ("count", "back", "true"), ("back", "after", "limit"),
    )
    issues = definition_issues(parse_definition(doc))
    assert any(message in i for i in issues), issues


def test_a_good_jump_has_no_issue():
    doc = _doc([_trigger(), _if("count"), _jump("back", "count")], ("t", "count"), ("count", "back", "true"))
    assert definition_issues(parse_definition(doc)) == []


def test_each_visit_of_a_host_step_has_its_own_key(session_factory, wired, host_stream):
    ws, _ = wired
    calls, state = host_stream
    state["responses"] = [_json_reply({"result": {"staffName": "A"}}), _json_reply({"result": {"staffName": "B"}})]
    step = _node("h", "omnichannel.host_call", {"action": "assign_staff", "inputs": [{"key": "leadId", "value": "l1"}]})
    doc = _doc([_trigger("omnichannel.message_received"), step, _jump("back", "h", 1)], ("t", "h"), ("h", "back"))
    status, error, _, run_id = _start(
        session_factory, doc, {"triggeredBy": "event", "omnichannel": {"workspaceId": ws}}, workspace_id=ws
    )
    assert status == RUN_SUCCESS, error
    assert [c["headers"]["X-Fx-Idempotency-Key"] for c in calls] == [f"{run_id}:h", f"{run_id}:h:2"]
    assert [json.loads(c["content"])["nodeId"] for c in calls] == ["h", "h"]


def test_the_run_detail_numbers_each_visit(client, session_factory, counter):
    from app.schemas.workflow import run_node_items

    doc = _doc([_trigger(), _node("count", "test.counter"), _jump("back", "count", 1)], ("t", "count"), ("count", "back"))
    _, _, _, run_id = _start(session_factory, doc)
    db = session_factory()
    run = db.query(WorkflowRun).filter(WorkflowRun.id == run_id).one()
    items = run_node_items(run.nodes)
    assert [(i.node_id, i.visit) for i in items] == [("t", 1), ("count", 1), ("back", 1), ("count", 2), ("back", 2)]
    db.close()


def test_a_menu_that_jumps_back_asks_again_and_leaves_no_open_question(session_factory):
    from tests.test_omnichannel_workflow_waits import (
        ASK_CONFIG,
        _ask_doc,
        _inbound,
        _park_via_inbound,
        _run_of,
    )

    ask = {**ASK_CONFIG, "choices": ["Menu", "Done"]}
    doc = _ask_doc(ask, tail=False)
    doc["nodes"] += [
        {"id": "back", "kind": "action", "type": "logic.jump", "config": {"targetNodeId": "ask_1", "maxJumps": 3}},
        {"id": "end", "kind": "action", "type": "omnichannel.add_comment",
         "config": {"contactId": "{{ trigger.contact.id }}", "body": "Too many, last was {{ nodes.ask_1.answer }}"}},
    ]
    doc["edges"] += [
        {"id": "e2", "source": "ask_1", "target": "back", "sourcePort": "answer"},
        {"id": "e3", "source": "back", "target": "end", "sourcePort": "limit"},
    ]
    wf_id, _, channel_id = _park_via_inbound(session_factory, doc=doc)
    for i in range(4):
        _inbound(session_factory, channel_id, wamid=f"wamid.jump-{i}", text="Menu")
        db = session_factory()
        run = _run_of(db, wf_id)
        open_waits = db.query(WorkflowWait).count()
        assert (run.status, open_waits) == ((RUN_WAITING, 1) if i < 3 else (RUN_SUCCESS, 0)), run.error
        db.close()
    db = session_factory()
    ran = _ran(_rows(db, _run_of(db, wf_id).id))
    assert ran == ["trg"] + ["ask_1", "back"] * 4 + ["end"]
    db.close()
