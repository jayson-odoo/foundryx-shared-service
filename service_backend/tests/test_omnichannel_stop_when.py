"""ecohub-nextjs #1479: a run in a chat stops when staff take over."""
import pytest

from app.models.workflow import WorkflowRun
from modules.omnichannel.models import (
    CloseReason,
    Contact,
    ContactRun,
    ConversationMessage,
    WebhookDelivery,
    WorkflowWait,
)
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
PHONE = "60111555666"
ALL_ON = {"stopOnReply": True, "stopOnAssign": True, "stopOnClose": True}


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-stop")
    _, hdr = _key(client, ws, "production")
    _process(session_factory, channel, _wa_payload(wamid="wamid.s0", from_=PHONE, text="hi"))
    db = session_factory()
    found = db.query(Contact).filter(Contact.workspace_id == ws, Contact.phone.contains(PHONE)).one()
    contact, tenant = found.id, found.tenant_id
    reason = CloseReason(tenant_id=tenant, workspace_id=ws, name="Resolved by automation")
    db.add(reason)
    db.commit()
    close = {"contactId": "{{ trigger.contact.id }}", "workspaceId": ws, "closeReasonId": reason.id}
    db.close()
    return {"ws": ws, "hdr": hdr, "contact": contact, "channel": channel, "close": close}


def _ask_automation(client, world, config=ALL_ON, name="Ask", steps=None, trigger="omnichannel.message_received"):
    """message received -> ask a question -> note."""
    nodes = [{"id": "t", "kind": "trigger", "type": trigger, "config": dict(config),
              "position": {"x": 0, "y": 0}}]
    steps = steps or [
        ("ask", "omnichannel.ask_question",
         {"contactId": "{{ trigger.contact.id }}", "mode": "text", "message": "Which day?",
          "answerType": "text", "retryLimit": "1", "timeoutValue": "1", "timeoutUnit": "hours"}),
    ]
    steps = steps + [("note", "omnichannel.add_comment",
                      {"contactId": "{{ trigger.contact.id }}", "body": f"done {name}"})]
    edges, previous = [], "t"
    for i, (node_id, node_type, node_config) in enumerate(steps):
        nodes.append({"id": node_id, "kind": "action", "type": node_type, "config": node_config,
                      "position": {"x": 0, "y": 160 * (i + 1)}})
        edge = {"id": f"e{i}", "source": previous, "target": node_id}
        if previous == "ask":
            edge["sourceHandle"] = "answer"
        edges.append(edge)
        previous = node_id
    definition = {"schemaVersion": 1, "nodes": nodes, "edges": edges}
    if any(node_type == "omnichannel.ask_question" for _, node_type, _ in steps):
        definition["execution"] = {"mode": "serialized", "correlationKey": "{{ trigger.contact.id }}"}
    created = _create(client, world["hdr"], name=name, draftDefinition=definition)
    assert created.status_code == 201, created.text
    wf_id = created.json()["id"]
    res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"])
    assert res.status_code == 200, res.text
    client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=world["hdr"])
    return wf_id


def _says(session_factory, world, wamid="wamid.s1", text="hello"):
    _process(session_factory, world["channel"], _wa_payload(wamid=wamid, from_=PHONE, text=text))


def _runs(session_factory, wf_id):
    db = session_factory()
    rows = db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf_id).order_by(WorkflowRun.created_at).all()
    out = [(r.id, r.status, r.error) for r in rows]
    db.close()
    return out


def _bodies(session_factory, world):
    db = session_factory()
    rows = db.query(ConversationMessage).filter(ConversationMessage.contact_id == world["contact"]).all()
    out = [m.body for m in rows]
    db.close()
    return out


def _reply(client, world, *, automated=None, sender=True, body="Hi, Daniel here"):
    payload = {"to": f"+{PHONE}", "type": "text", "text": {"body": body}}
    if sender:
        payload["sender"] = {"externalId": "user_a", "displayName": "Daniel Lim"}
        if automated is not None:
            payload["sender"]["automated"] = automated
    res = client.post(f"{BASE}/messages", json=payload, headers=world["hdr"])
    assert res.status_code in (200, 201, 202), res.text


def _waiting(session_factory, client, world, **kwargs):
    wf = _ask_automation(client, world, **kwargs)
    _says(session_factory, world)
    (run_id, status, _), = _runs(session_factory, wf)
    assert status == "waiting"
    return wf, run_id


def test_a_colleagues_reply_stops_the_waiting_run_and_the_answer_is_ordinary(client, session_factory, world):
    wf, _ = _waiting(session_factory, client, world)
    _reply(client, world)
    (_, status, error), = _runs(session_factory, wf)
    assert (status, error) == ("cancelled", "Stopped because Daniel Lim replied")
    db = session_factory()
    assert db.query(WorkflowWait).count() == 0
    db.close()
    _says(session_factory, world, wamid="wamid.s2", text="Friday")
    assert "done Ask" not in _bodies(session_factory, world)
    # Treated as a normal message: it starts the automation again.
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["cancelled", "waiting"]


@pytest.mark.parametrize("kwargs", [{"automated": True}, {"sender": False}])
def test_an_automatic_or_unnamed_send_is_not_a_reply(client, session_factory, world, kwargs):
    wf, _ = _waiting(session_factory, client, world)
    _reply(client, world, **kwargs)
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["waiting"]


def test_a_definition_without_the_setting_keeps_waiting(client, session_factory, world):
    wf, _ = _waiting(session_factory, client, world, config={})
    _reply(client, world)
    client.post(f"{BASE}/contacts/{world['contact']}/conversation/close", headers=world["hdr"])
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["waiting"]


def test_closing_the_chat_stops_and_names_who(client, session_factory, world):
    wf, _ = _waiting(session_factory, client, world)
    res = client.post(
        f"{BASE}/contacts/{world['contact']}/conversation/close",
        json={"actor": {"type": "user", "staffId": "user_a", "name": "Daniel Lim"}},
        headers=world["hdr"],
    )
    assert res.status_code == 200, res.text
    (_, status, error), = _runs(session_factory, wf)
    assert (status, error) == ("cancelled", "Stopped because Daniel Lim closed the chat")


def test_the_hosts_assignment_stops_only_when_a_person_made_it(client, session_factory, world):
    wf, run_id = _waiting(session_factory, client, world)

    def assign(event_id, source, staff, **extra):
        return client.post(
            f"{BASE}/contacts/{world['contact']}/events",
            json={"eventId": event_id, "type": "conversation.assigned",
                  "occurredAt": "2026-12-28T03:15:09Z", "source": source,
                  "actor": {"staffId": "user_x", "name": "Mei"},
                  "assignee": {"staffId": staff, "name": staff}, **extra},
            headers=world["hdr"],
        )

    assert assign("a-1", "system", "user_a").status_code == 202
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["waiting"]
    assert assign("a-2", "user", "user_b").status_code == 202
    (_, status, error), = _runs(session_factory, wf)
    assert (status, error) == ("cancelled", "Stopped because Mei assigned the chat")


def test_a_close_step_does_not_stop_its_own_run(client, session_factory, world):
    wf = _ask_automation(
        client, world, name="Closer",
        steps=[("close", "omnichannel.close_conversation", world["close"])],
    )
    _says(session_factory, world)
    (_, status, error), = _runs(session_factory, wf)
    assert (status, error) == ("success", None)
    assert "done Closer" in _bodies(session_factory, world)


def test_another_automations_close_step_stops_the_waiting_one(client, session_factory, world):
    wf, _ = _waiting(session_factory, client, world)
    closer = _ask_automation(
        client, world, name="Closer", trigger="omnichannel.contact_tag_added",
        steps=[("close", "omnichannel.close_conversation", world["close"])],
    )
    tag = client.post(f"{BASE}/contact-tags", json={"name": "Done"}, headers=world["hdr"]).json()
    client.post(f"{BASE}/contacts/{world['contact']}/tags", json={"add": [tag["id"]]}, headers=world["hdr"])
    assert [s for _, s, _ in _runs(session_factory, closer)] == ["success"]
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["cancelled"]


def test_the_chat_lists_running_automations_and_stop_ends_one(client, session_factory, world):
    wf, run_id = _waiting(session_factory, client, world, config={})
    url = f"{BASE}/contacts/{world['contact']}/runs"
    data = client.get(url, headers=world["hdr"]).json()["data"]
    assert [(r["runId"], r["workflowName"], r["status"], r["waitingOn"]) for r in data] == [
        (run_id, "Ask", "waiting", "question")
    ]
    staff = {"staffId": "user_a", "staffName": "Daniel Lim"}
    assert client.post(f"{url}/{run_id}/stop", json={}, headers=world["hdr"]).status_code == 422
    stopped = client.post(f"{url}/{run_id}/stop", json=staff, headers=world["hdr"])
    assert stopped.json() == {"runId": run_id, "status": "cancelled"}
    assert client.post(f"{url}/{run_id}/stop", json=staff, headers=world["hdr"]).json()["status"] == "cancelled"
    assert _runs(session_factory, wf)[0][2] == "Stopped by Daniel Lim"
    assert client.get(url, headers=world["hdr"]).json()["data"] == []


def test_nobody_outside_the_workspace_can_list_or_stop(client, session_factory, world):
    wf, run_id = _waiting(session_factory, client, world, config={})
    other_ws = _new_workspace(session_factory, "Other stop")
    _, other = _key(client, other_ws, "other")
    url = f"{BASE}/contacts/{world['contact']}/runs"
    assert client.get(url, headers=other).status_code == 404
    staff = {"staffId": "u", "staffName": "Eve"}
    assert client.post(f"{url}/{run_id}/stop", json=staff, headers=other).status_code == 404
    assert client.post(f"{url}/not-a-run/stop", json=staff, headers=world["hdr"]).status_code == 404
    assert [s for _, s, _ in _runs(session_factory, wf)] == ["waiting"]


def test_a_pause_and_its_end_are_sent_to_a_subscribed_endpoint(client, session_factory, world):
    res = client.post(
        f"{BASE}/webhooks",
        json={"name": "runs", "url": "https://hooks.example.com/runs", "events": ["automation.run"]},
        headers=world["hdr"],
    )
    assert res.status_code in (200, 201), res.text
    _, run_id = _waiting(session_factory, client, world)
    _reply(client, world)
    db = session_factory()
    rows = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.event_type == "automation.run")
        .order_by(WebhookDelivery.created_at)
        .all()
    )
    sent = [(r.payload_json["id"], r.payload_json["data"]["run"]) for r in rows]
    db.close()
    assert [i for i, _ in sent] == [f"{run_id}:waiting", f"{run_id}:ended"]
    assert sent[0][1]["waitingOn"] == "question"
    assert (sent[1][1]["status"], sent[1][1]["reason"]) == ("cancelled", "Stopped because Daniel Lim replied")


def test_new_triggers_offer_stop_when_on(client, world):
    nodes = client.get(f"{BASE}/workflows/catalog", headers=world["hdr"]).json()["nodes"]
    for node in nodes:
        keys = {f["key"] for f in node["fields"] if f.get("default") is True}
        wanted = node["kind"] == "trigger" and node["type"] != "omnichannel.broadcast_completed"
        assert keys == ({"stopOnReply", "stopOnAssign", "stopOnClose"} if wanted else set()), node["type"]


def test_erasing_the_contact_removes_its_run_rows(client, session_factory, world):
    _waiting(session_factory, client, world)
    assert client.delete(f"{BASE}/contacts/{world['contact']}", headers=world["hdr"]).status_code == 200
    db = session_factory()
    assert db.query(ContactRun).count() == 0
    db.close()
