"""ecohub-nextjs #1476: the Branch step - named paths checked top to bottom,
the first that matches wins, Else otherwise."""
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import (
    RUN_PENDING,
    RUN_SUCCESS,
    Workflow,
    WorkflowRun,
    WorkflowRunNode,
)
from app.workflow_engine.schemas import definition_issues, parse_definition
from tests.test_omnichannel_condition_contact import (  # noqa: F401
    BASE,
    _answer,
    _cond,
    _tree,
    chat,
    host,
)
from tests.test_omnichannel_host_call import host_stream  # noqa: F401
from tests.test_omnichannel_key_workflows import _key, _new_workspace

CITIES = ["Penang", "Johor", "Melaka", "Perak", "Kedah"]


def _path(path_id, name, *rules):
    return {"id": path_id, "name": name, "conditions": _tree(*rules) if rules else None}


def _branch(paths, node_id="b"):
    return {"id": node_id, "kind": "action", "type": "logic.branch", "config": {"paths": paths}, "position": {"x": 0, "y": 0}}


def _step(node_id):
    return {
        "id": node_id, "kind": "if", "type": "if",
        "config": {"name": node_id, "conditions": None}, "position": {"x": 0, "y": 0},
    }


def _doc(branch, ports, trigger_type="manual"):
    trigger = {"id": "t", "kind": "trigger", "type": trigger_type, "config": {}, "position": {"x": 0, "y": 0}}
    steps = [_step(f"after_{port}") for port in ports]
    edges = [{"id": "e", "source": "t", "target": "b"}]
    edges += [{"id": f"e_{p}", "source": "b", "target": f"after_{p}", "sourcePort": p} for p in ports]
    return {"schemaVersion": 1, "nodes": [trigger, branch, *steps], "edges": edges}


def _run(session_factory, doc, payload):
    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="Paths", description="", draft_definition_json=doc)
    db.add(wf)
    db.flush()
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, status=RUN_PENDING,
        definition_snapshot_json=doc, trigger_payload_json=payload,
    )
    db.add(run)
    db.commit()
    from app.workflow_engine.executor import run_workflow

    result = run_workflow(db, run.id)
    status, error = result.status, result.error
    rows = db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == run.id).all()
    nodes = {n.node_id: (n.status, n.output_json) for n in rows}
    db.close()
    return status, error, nodes


def _city_paths():
    return [
        _path(f"p{i}", city, _cond("trigger.input.city", "eq", city)) for i, city in enumerate(CITIES)
    ]


@pytest.mark.parametrize(
    "city,port,name",
    [(city, f"p{i}", city) for i, city in enumerate(CITIES)] + [("Sabah", "else", "Else")],
)
def test_six_messages_take_six_paths(session_factory, city, port, name):
    ports = [f"p{i}" for i in range(5)] + ["else"]
    status, error, nodes = _run(
        session_factory, _doc(_branch(_city_paths()), ports), {"triggeredBy": "manual", "input": {"city": city}}
    )
    assert status == RUN_SUCCESS, error
    assert nodes["b"][1] == {"branch": port, "path": name}
    ran = [p for p in ports if nodes[f"after_{p}"][0] == "success"]
    assert ran == [port]


def test_the_upper_of_two_matching_paths_wins(session_factory):
    paths = [
        _path("low", "Starts with P", _cond("trigger.input.city", "contains", "P")),
        _path("exact", "Penang", _cond("trigger.input.city", "eq", "Penang")),
    ]
    status, _, nodes = _run(
        session_factory, _doc(_branch(paths), ["low", "exact"]),
        {"triggeredBy": "manual", "input": {"city": "Penang"}},
    )
    assert status == RUN_SUCCESS and nodes["b"][1]["branch"] == "low"


def test_an_unconnected_path_simply_ends(session_factory):
    status, error, nodes = _run(
        session_factory, _doc(_branch(_city_paths()), ["else"]),
        {"triggeredBy": "manual", "input": {"city": "Johor"}},
    )
    assert status == RUN_SUCCESS, error
    assert nodes["b"][1]["branch"] == "p1" and nodes["after_else"][0] == "skipped"


def test_a_path_without_a_rule_never_matches(session_factory):
    status, _, nodes = _run(
        session_factory, _doc(_branch([_path("x", "Empty")]), ["x", "else"]), {"triggeredBy": "manual"}
    )
    assert status == RUN_SUCCESS and nodes["b"][1]["branch"] == "else"


@pytest.mark.parametrize(
    "paths,message",
    [
        ([], "at least one path"),
        ([_path("a", "VIP")], 'path "VIP" has no rule'),
        ([_path("a", "", _cond("trigger.input.city", "exists"))], "needs a name"),
        ([_path("else", "X", _cond("trigger.input.city", "exists"))], "read again"),
        (
            [_path("a", "Same", _cond("x", "exists")), _path("b", "same", _cond("x", "exists"))],
            "same name",
        ),
        ([_path(f"p{i}", f"n{i}", _cond("x", "exists")) for i in range(11)], "at most 10"),
    ],
)
def test_check_names_what_is_wrong(paths, message):
    issues = definition_issues(parse_definition(_doc(_branch(paths), [])))
    assert any(message in i for i in issues), issues


def test_a_good_branch_has_no_issue():
    assert definition_issues(parse_definition(_doc(_branch(_city_paths()), ["p0", "else"]))) == []


def test_key_route_offers_checks_and_gates_the_branch(client, session_factory, host):
    _, _, hdr = host
    nodes = client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["nodes"]
    assert "logic.branch" in [n["type"] for n in nodes]

    paths = [_path("a", "Assigned", _cond("contact.assigned", "is_true"))]
    doc = _doc(_branch(paths), [], trigger_type="omnichannel.message_received")
    ok = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=hdr).json()
    assert ok["issues"] == []

    ws = _new_workspace(session_factory, "Plain")
    _, plain = _key(client, ws, "plain-key")
    bad = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": doc}, headers=plain).json()
    assert [(i["nodeId"], i["field"]) for i in bad["issues"]] == [("b", "paths")]


def test_paths_read_the_customer_once(session_factory, host, host_stream):
    from tests.test_omnichannel_condition_contact import _start, _trigger

    ws, cid, _ = host
    calls, state = host_stream
    state["responses"] = [_answer()]
    paths = [
        _path("a", "Johor", _cond("contact.field.ecohub:contact.city", "eq", "Johor")),
        _path("b", "Daniel", _cond("contact.assigneeStaffId", "eq", "user_a")),
    ]
    doc = {
        "schemaVersion": 1,
        "nodes": [_trigger(), _branch(paths)],
        "edges": [{"id": "e", "source": "t", "target": "b"}],
    }
    status, error, nodes, _ = _start(session_factory, ws, doc, cid)
    assert status == RUN_SUCCESS, error
    assert nodes["b"][1] == {"branch": "b", "path": "Daniel"}
    assert len(calls) == 1
