"""ecohub-nextjs #1488: who opened or closed a chat, several lifecycle stages,
and what a close can tell later steps."""
import pytest

from app.models.status import Status as CoreStatus
from app.models.workflow import WorkflowRun
from modules.omnichannel.models import Contact, ConversationMessage
from modules.omnichannel.services import lifecycle_service
from modules.omnichannel.workflow_nodes import _lifecycle_refine
from tests.test_omnichannel_incoming_webhook import BASE, PHONE, world  # noqa: F401
from tests.test_omnichannel_key_workflows import _create


def _doc(trigger_type, config, body="closed"):
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": trigger_type, "config": config,
             "position": {"x": 0, "y": 0}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}", "body": body},
             "position": {"x": 0, "y": 160}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "note"}],
    }


def _live(client, world, doc, name):
    created = _create(client, world["hdr"], name=name, draftDefinition=doc)
    assert created.status_code == 201, created.text
    wf = created.json()["id"]
    assert client.post(f"{BASE}/workflows/{wf}/publish", headers=world["hdr"]).status_code == 200
    client.put(f"{BASE}/workflows/{wf}/active", json={"isActive": True}, headers=world["hdr"])
    return wf


def _runs(session_factory, wf):
    db = session_factory()
    count = db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf).count()
    db.close()
    return count


def _notes(session_factory, contact):
    db = session_factory()
    bodies = [m.body for m in db.query(ConversationMessage).filter(
        ConversationMessage.contact_id == contact, ConversationMessage.sender_type == "SYSTEM")]
    db.close()
    return bodies


def _toggle(client, world, verb, actor=None):
    res = client.post(
        f"{BASE}/contacts/id:{world['contact']}/conversation/{verb}",
        json={"actor": actor} if actor else None, headers=world["hdr"],
    )
    assert res.status_code == 200, res.text


COLLEAGUE = {"type": "user", "staffId": "u1", "name": "Ben"}


@pytest.mark.parametrize("source", ["user", "automation", "customer", "any"])
def test_a_close_starts_only_the_source_it_asks_for(client, session_factory, world, source):
    wf = _live(client, world, _doc("omnichannel.conversation_closed", {"source": source}), source)
    for actor in (COLLEAGUE, {"type": "automation"}, {"type": "customer"}, None):
        _toggle(client, world, "close", actor)
        _toggle(client, world, "open", COLLEAGUE)
    assert _runs(session_factory, wf) == (4 if source == "any" else 1)


def test_an_automations_close_is_not_a_colleagues(client, session_factory, world):
    colleague = _live(client, world, _doc("omnichannel.conversation_closed", {"source": "user"}), "c")
    automation = _live(
        client, world, _doc("omnichannel.conversation_closed", {"source": "automation"}), "a"
    )
    from modules.omnichannel.models import CloseReason

    db = session_factory()
    contact = db.query(Contact).filter(Contact.id == world["contact"]).one()
    reason = CloseReason(tenant_id=contact.tenant_id, workspace_id=world["ws"], name="Done")
    db.add(reason)
    db.commit()
    reason_id = reason.id
    db.close()
    doc = _doc("omnichannel.contact_tag_added", {})
    doc["nodes"][1] = {
        "id": "note", "kind": "action", "type": "omnichannel.close_conversation",
        "config": {"contactId": "{{ trigger.contact.id }}", "workspaceId": world["ws"],
                   "closeReasonId": reason_id},
        "position": {"x": 0, "y": 160},
    }
    _live(client, world, doc, "closer")
    tag = client.post(f"{BASE}/contact-tags", json={"name": "done"}, headers=world["hdr"]).json()["id"]
    res = client.post(
        f"{BASE}/contacts/id:{world['contact']}/tags", json={"add": [tag]}, headers=world["hdr"]
    )
    assert res.status_code == 200, res.text
    assert (_runs(session_factory, colleague), _runs(session_factory, automation)) == (0, 1)


def test_an_inbound_message_opens_as_the_customer(client, session_factory, world):
    from tests.test_omnichannel_webhooks import _process, _wa_payload
    from modules.omnichannel.models import Channel

    wf = _live(client, world, _doc("omnichannel.conversation_opened", {"source": "customer"}), "o")
    _toggle(client, world, "close", COLLEAGUE)
    _toggle(client, world, "open", COLLEAGUE)
    assert _runs(session_factory, wf) == 0
    _toggle(client, world, "close", COLLEAGUE)
    db = session_factory()
    channel = db.query(Channel).filter(Channel.workspace_id == world["ws"]).first().id
    db.close()
    _process(session_factory, channel, _wa_payload(wamid="wamid.h9", from_=PHONE, text="back"))
    assert _runs(session_factory, wf) == 1


def test_a_close_counts_this_chat_only(client, session_factory, world):
    body = (
        "in={{ trigger.incomingMessages }} out={{ trigger.outgoingMessages }} "
        "open={{ trigger.timeToCloseSeconds }} by={{ trigger.source }}"
    )
    _live(client, world, _doc("omnichannel.conversation_closed", {}, body), "facts")
    from modules.omnichannel.models import Channel
    from tests.test_omnichannel_webhooks import _process, _wa_payload

    _toggle(client, world, "close", COLLEAGUE)
    db = session_factory()
    channel = db.query(Channel).filter(Channel.workspace_id == world["ws"]).first().id
    db.close()
    # The message that reopens the chat is part of the new one.
    _process(session_factory, channel, _wa_payload(wamid="wamid.f1", from_=PHONE, text="one"))
    _process(session_factory, channel, _wa_payload(wamid="wamid.f2", from_=PHONE, text="two"))
    _toggle(client, world, "close", COLLEAGUE)
    last = [b for b in _notes(session_factory, world["contact"]) if b.startswith("in=")][-1]
    assert last.startswith("in=2 out=0 open=") and last.endswith("by=user"), last
    assert last.split("open=")[1].split(" ")[0].isdigit()


def test_stages_match_one_several_or_cleared():
    ev = {"record_facts": {}, "extra": {"from_status_id": "a", "to_status_id": "b"}}
    cleared = {"record_facts": {}, "extra": {"from_status_id": "a", "to_status_id": None}}
    assert _lifecycle_refine({"toStageId": "b"}, ev)
    assert _lifecycle_refine({"toStageId": ["x", "b"], "fromStageId": ["a"]}, ev)
    assert not _lifecycle_refine({"toStageId": ["x"]}, ev)
    assert not _lifecycle_refine({"toStageId": ["b"]}, cleared)
    assert _lifecycle_refine({"toStageId": ["__no_stage__"]}, cleared)
    assert _lifecycle_refine({}, cleared)


def test_a_stage_of_another_workspace_is_refused(client, session_factory, world):
    db = session_factory()
    stage = db.query(CoreStatus).filter(
        CoreStatus.entity_type == lifecycle_service.ENTITY_TYPE, CoreStatus.scope_id == world["ws"]
    ).first()
    stage_id = stage.id
    db.close()
    for stages, expected in (([stage_id, "__no_stage__"], 201), ([stage_id, "other"], 422)):
        res = _create(
            client, world["hdr"], name=f"s{expected}",
            draftDefinition=_doc("omnichannel.lifecycle_changed", {"toStageId": stages}),
        )
        assert res.status_code == expected, res.text
