"""ecohub-nextjs #1480: the host app reports assignment and field changes and
the workspace's automations start from them."""
import pytest

from app.models.workflow import Workflow, WorkflowRun, WorkflowRunNode
from modules.omnichannel.models import Contact, ConversationMessage, HostEvent
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_assign_to import _declared
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
PHONE = "60111444333"
CITY = "ecohub:contact.city"


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-events")
    _, hdr = _key(client, ws, "production")
    body = {"url": "https://host.example.com/hooks/live", "secret": "s" * 40, "actions": _declared()}
    assert client.put(f"{BASE}/host-connection", json=body, headers=hdr).status_code == 200
    _process(session_factory, channel, _wa_payload(wamid="wamid.ev", from_=PHONE, text="hi"))
    db = session_factory()
    contact = db.query(Contact).filter(Contact.workspace_id == ws, Contact.phone.contains(PHONE)).one().id
    db.close()
    return {"ws": ws, "hdr": hdr, "contact": contact}


def _automation(client, world, trigger, config, body="{{ trigger.contact.id }}", name="A"):
    doc = {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": trigger, "config": config,
             "position": {"x": 0, "y": 0}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}", "body": body},
             "position": {"x": 0, "y": 160}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "note"}],
    }
    created = _create(client, world["hdr"], name=name, draftDefinition=doc)
    assert created.status_code == 201, created.text
    wf_id = created.json()["id"]
    res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"])
    assert res.status_code == 200, res.text
    client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=world["hdr"])
    return wf_id


def _send(client, world, *, event_id="e-1", kind="conversation.assigned", hdr=None, **over):
    body = {
        "eventId": event_id, "type": kind, "occurredAt": "2026-12-28T03:15:09Z",
        "source": "user", "actor": {"staffId": "user_x", "name": "Mei"},
    }
    if kind == "conversation.assigned":
        body["assignee"] = {"staffId": "user_a", "name": "Daniel"}
    else:
        body["fields"] = [{"key": CITY, "from": "KL", "to": "Penang"}]
    body.update(over)
    return client.post(
        f"{BASE}/contacts/{world['contact']}/events", json=body, headers=hdr or world["hdr"]
    )


def _runs(session_factory, wf_id):
    db = session_factory()
    rows = db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf_id).order_by(WorkflowRun.created_at).all()
    out = [(r.id, r.status, r.depth) for r in rows]
    db.close()
    return out


def _notes(session_factory, world):
    db = session_factory()
    rows = (
        db.query(ConversationMessage)
        .filter(ConversationMessage.contact_id == world["contact"],
                ConversationMessage.sender_type == "SYSTEM")
        .all()
    )
    out = [m.body for m in rows]
    db.close()
    return out


def test_an_assignment_starts_the_automation_once_with_both_people(client, session_factory, world):
    wf = _automation(
        client, world, "omnichannel.conversation_assigned", {},
        body="{{ trigger.assigneeStaffName }}|{{ trigger.previousAssigneeStaffName }}",
    )
    sent = _send(client, world, previousAssignee={"staffId": "user_b", "name": "Aisyah"})
    assert sent.status_code == 202, sent.text
    assert sent.json() == {"accepted": True, "duplicate": False}
    again = _send(client, world)
    assert again.json() == {"accepted": True, "duplicate": True}
    assert len(_runs(session_factory, wf)) == 1
    assert "Daniel|Aisyah" in _notes(session_factory, world)


def test_the_staff_filter_and_only_on_unassign(client, session_factory, world):
    daniel = _automation(client, world, "omnichannel.conversation_assigned",
                         {"assigneeStaffId": "user_a"}, name="Daniel")
    other = _automation(client, world, "omnichannel.conversation_assigned",
                        {"assigneeStaffId": "user_z"}, name="Other")
    unassigned = _automation(client, world, "omnichannel.conversation_assigned",
                             {"onUnassign": True}, name="Unassigned")
    _send(client, world)
    assert [len(_runs(session_factory, w)) for w in (daniel, other, unassigned)] == [1, 0, 0]
    _send(client, world, event_id="e-2", assignee=None,
          previousAssignee={"staffId": "user_a", "name": "Daniel"})
    assert [len(_runs(session_factory, w)) for w in (daniel, other, unassigned)] == [1, 0, 1]


def test_the_same_person_again_starts_nothing(client, session_factory, world):
    wf = _automation(client, world, "omnichannel.conversation_assigned", {})
    same = {"staffId": "user_a", "name": "Daniel"}
    assert _send(client, world, assignee=same, previousAssignee=same).status_code == 202
    assert _runs(session_factory, wf) == []


def test_a_field_change_starts_only_that_fields_automation(client, session_factory, world):
    city = _automation(
        client, world, "omnichannel.contact_field_changed", {"fieldKey": CITY},
        body="{{ trigger.fromValue }}>{{ trigger.toValue }}", name="City",
    )
    other = _automation(client, world, "omnichannel.contact_field_changed",
                        {"fieldKey": "ecohub:lead.budget"}, name="Budget")
    assert _send(client, world, kind="contact.field_changed").status_code == 202
    assert len(_runs(session_factory, city)) == 1
    assert _runs(session_factory, other) == []
    assert "KL>Penang" in _notes(session_factory, world)


def test_an_automations_own_change_does_not_start_it_again(client, session_factory, world):
    first = _automation(client, world, "omnichannel.conversation_assigned", {}, name="First")
    _send(client, world)
    (run_id, _, depth), = _runs(session_factory, first)
    second = _automation(client, world, "omnichannel.conversation_assigned", {}, name="Second")
    _send(client, world, event_id="e-2", source="automation", causedBy={"runId": run_id},
          assignee={"staffId": "user_b", "name": "Aisyah"})
    assert len(_runs(session_factory, first)) == 1
    (_, _, next_depth), = _runs(session_factory, second)
    assert next_depth == depth + 1


def test_an_unknown_run_starts_nothing(client, session_factory, world):
    wf = _automation(client, world, "omnichannel.conversation_assigned", {})
    res = _send(client, world, source="automation", causedBy={"runId": "not-a-run"})
    assert res.status_code == 202
    assert _runs(session_factory, wf) == []


def test_our_own_workflows_never_start_from_a_host_event(client, session_factory, world):
    wf = _automation(client, world, "omnichannel.conversation_assigned", {})
    db = session_factory()
    from modules.omnichannel.models import WorkflowOwner

    db.query(WorkflowOwner).filter(WorkflowOwner.workflow_id == wf).delete()
    db.commit()
    db.close()
    assert _send(client, world).status_code == 202
    assert _runs(session_factory, wf) == []


def test_another_workspace_is_refused_and_a_bad_body_is_named(client, session_factory, world):
    other_ws = _new_workspace(session_factory, "Other events")
    _, other = _key(client, other_ws, "other")
    assert _send(client, world, hdr=other).status_code == 404
    assert _send(client, world, source="automation").status_code == 422
    assert client.post(
        f"{BASE}/contacts/{world['contact']}/events",
        json={"eventId": "x", "type": "conversation.assigned",
              "occurredAt": "2026-12-28T03:15:09Z", "source": "user"},
        headers=world["hdr"],
    ).status_code == 422
    db = session_factory()
    assert db.query(HostEvent).count() == 0
    db.close()


def test_a_host_that_assigns_filters_the_trigger_by_its_own_staff(client, world):
    nodes = client.get(f"{BASE}/workflows/catalog", headers=world["hdr"]).json()["nodes"]
    trigger = next(n for n in nodes if n["type"] == "omnichannel.conversation_assigned")
    fields = {f["key"]: f["type"] for f in trigger["fields"]}
    assert fields["assigneeStaffId"] == "hostStaff" and "assigneeUserId" not in fields


def test_erasing_the_contact_removes_its_events(client, session_factory, world):
    _send(client, world)
    assert client.delete(f"{BASE}/contacts/{world['contact']}", headers=world["hdr"]).status_code == 200
    db = session_factory()
    assert db.query(HostEvent).count() == 0
    db.close()
