"""ecohub-nextjs #1481: a shortcut with a form, run from a chat."""
import pytest

from app.models.workflow import WorkflowRun
from modules.omnichannel.models import Contact, ConversationMessage
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
PHONE = "60111777888"
V4 = {"X-Fx-Api-Version": "4"}
FORM = [
    {"key": "field1", "label": "Amount", "type": "number", "required": True},
    {"key": "field2", "label": "Day", "type": "date", "required": False},
    {"key": "field3", "label": "Urgent", "type": "boolean", "required": False},
    {"key": "field4", "label": "Branch", "type": "list", "required": False, "options": ["KL", "Penang"]},
]


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-short")
    _, hdr = _key(client, ws, "production")
    _process(session_factory, channel, _wa_payload(wamid="wamid.q0", from_=PHONE, text="hi"))
    db = session_factory()
    contact = db.query(Contact).filter(Contact.workspace_id == ws, Contact.phone.contains(PHONE)).one().id
    db.close()
    return {"ws": ws, "hdr": hdr, "contact": contact}


def _shortcut(client, world, name="Send a quote", config=None, publish=True):
    doc = {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": "entity.shortcut",
             "config": {"entityType": "omnichannel_contact", "icon": "FileText",
                        "description": "Sends the quote", "inputs": FORM, **(config or {})},
             "position": {"x": 0, "y": 0}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": world["contact"],
                        "body": "RM {{ trigger.input.field1 }} on {{ trigger.input.field2 }}"},
             "position": {"x": 0, "y": 160}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "note"}],
    }
    created = _create(client, world["hdr"], name=name, draftDefinition=doc)
    assert created.status_code == 201, created.text
    wf_id = created.json()["id"]
    if publish:
        res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"])
        assert res.status_code == 200, res.text
        client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=world["hdr"])
    return wf_id


def _run(client, world, wf_id, inputs, **extra):
    body = {"contact": f"id:{world['contact']}", "inputs": inputs,
            "startedBy": {"staffId": "user_a", "name": "Daniel Lim"}, **extra}
    return client.post(f"{BASE}/workflows/{wf_id}/runs", json=body, headers={**world["hdr"], **V4})


def test_the_list_has_only_published_switched_on_shortcuts_with_their_form(client, world):
    wf = _shortcut(client, world)
    _shortcut(client, world, name="Draft only", publish=False)
    off = _shortcut(client, world, name="Off")
    client.put(f"{BASE}/workflows/{off}/active", json={"isActive": False}, headers=world["hdr"])
    data = client.get(f"{BASE}/workflows/shortcuts", headers=world["hdr"]).json()["data"]
    assert [(d["workflowId"], d["name"], d["icon"], d["description"]) for d in data] == [
        (wf, "Send a quote", "FileText", "Sends the quote")
    ]
    assert data[0]["fields"][0] == {
        "key": "field1", "label": "Amount", "type": "number", "required": True, "options": []
    }
    assert data[0]["fields"][3]["options"] == ["KL", "Penang"]


def test_a_run_uses_the_values_and_says_who_started_it(client, session_factory, world):
    wf = _shortcut(client, world)
    res = _run(client, world, wf, {"field1": "1200.50", "field2": "2026-12-31"}, requestId="r-1")
    assert res.status_code == 202, res.text
    assert res.json()["startedByName"] == "Daniel Lim"
    again = _run(client, world, wf, {"field1": "1200.50"}, requestId="r-1")
    assert again.status_code == 202 and again.json()["id"] == res.json()["id"]
    db = session_factory()
    assert db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf).count() == 1
    bodies = [m.body for m in db.query(ConversationMessage).filter(
        ConversationMessage.contact_id == world["contact"])]
    db.close()
    assert "RM 1200.50 on 2026-12-31" in bodies
    listed = client.get(f"{BASE}/workflows/{wf}/runs", headers={**world["hdr"], **V4}).json()["data"]
    assert listed[0]["startedByName"] == "Daniel Lim"
    old = client.get(f"{BASE}/workflows/{wf}/runs", headers=world["hdr"]).json()["data"]
    assert "startedByName" not in old[0]


@pytest.mark.parametrize(
    "inputs,field",
    [
        ({}, "field1"),
        ({"field1": "  "}, "field1"),
        ({"field1": "twelve"}, "field1"),
        ({"field1": "1", "field2": "31/12/2026"}, "field2"),
        ({"field1": "1", "field3": "yes"}, "field3"),
        ({"field1": "1", "field4": "Ipoh"}, "field4"),
    ],
)
def test_a_bad_value_is_refused_before_anything_runs(client, session_factory, world, inputs, field):
    wf = _shortcut(client, world)
    res = _run(client, world, wf, inputs)
    assert res.status_code == 422, res.text
    assert res.json()["error"]["details"] == {"field": field}
    db = session_factory()
    assert db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf).count() == 0
    db.close()


def test_a_form_that_cannot_work_is_not_published(client, world):
    wf = _shortcut(
        client, world, publish=False,
        config={"inputs": [{"key": "field1", "label": "Branch", "type": "list", "options": []}]},
    )
    res = client.post(f"{BASE}/workflows/{wf}/publish", headers=world["hdr"])
    assert res.status_code == 422 and "needs at least one choice" in res.text


def test_another_workspace_sees_and_runs_nothing(client, session_factory, world):
    wf = _shortcut(client, world)
    other_ws = _new_workspace(session_factory, "Other shortcuts")
    _, other = _key(client, other_ws, "other")
    assert client.get(f"{BASE}/workflows/shortcuts", headers=other).json()["data"] == []
    res = client.post(f"{BASE}/workflows/{wf}/runs", json={"contact": f"id:{world['contact']}"}, headers=other)
    assert res.status_code == 404


def test_two_presses_at_once_start_one_run(client, session_factory, world, monkeypatch):
    """The second press passes the look-up before the first has committed."""
    from modules.omnichannel.services.key_workflows import KeyWorkflowService

    wf = _shortcut(client, world)
    first = _run(client, world, wf, {"field1": "1"}, requestId="r-9")
    real, calls = KeyWorkflowService._requested_run, []

    def late(self, *args):
        calls.append(1)
        return None if len(calls) == 1 else real(self, *args)

    monkeypatch.setattr(KeyWorkflowService, "_requested_run", late)
    second = _run(client, world, wf, {"field1": "1"}, requestId="r-9")
    assert second.status_code == 202, second.text
    assert second.json()["id"] == first.json()["id"] and len(calls) == 2
    db = session_factory()
    assert db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf).count() == 1
    db.close()
