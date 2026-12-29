"""ecohub-nextjs #1472: a note saved by an Add comment step is sent to the host
app as `message.note`."""
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_SUCCESS
from modules.omnichannel.models import Contact, ConversationMessage, WebhookDelivery
from modules.omnichannel.services.workflow_actions import omnichannel_add_comment
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id, _mint, _seed_channel
from tests.test_omnichannel_webhooks import _process, _wa_payload
from tests.test_omnichannel_workflow_parity_triggers import _runs_for
from tests.test_omnichannel_workflow_waits import _publish_doc

BASE = "/api/v1/omnichannel"
PHONE = "60111555666"


@pytest.fixture(autouse=True)
def _no_posts(monkeypatch):
    """Delivery rows are read from the database; nothing is POSTed."""
    from modules.omnichannel import worker

    monkeypatch.setattr(worker.deliver_webhook, "delay", lambda *_a, **_k: None)


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-note")
    headers = {"Authorization": f"Bearer {_mint(client, ws).json()['fullKey']}"}
    res = client.post(
        f"{BASE}/webhooks",
        json={"name": "notes", "url": "https://hooks.example.com/notes", "events": ["message.note"]},
        headers=headers,
    )
    assert res.status_code == 201, res.text
    _say(session_factory, channel, "wamid.n1", "hello")
    db = session_factory()
    contact_id = db.query(Contact).filter(Contact.phone.like(f"%{PHONE}")).one().id
    db.close()
    return {"ws": ws, "channel": channel, "contact": contact_id, "key": headers}


def _say(session_factory, channel_id, wamid, text):
    _process(session_factory, channel_id, _wa_payload(wamid=wamid, from_=PHONE, text=text))


def _notes(session_factory):
    db = session_factory()
    rows = (
        db.query(WebhookDelivery)
        .filter(WebhookDelivery.event_type == "message.note")
        .order_by(WebhookDelivery.created_at)
        .all()
    )
    out = [(row.event_id, dict(row.payload_json)) for row in rows]
    db.close()
    return out


def _comment(session_factory, world, ctx):
    db = session_factory()
    out = omnichannel_add_comment(
        db, DEFAULT_TENANT_ID, {"contactId": world["contact"], "body": "Call back Friday"}, ctx
    )
    db.close()
    return out["messageId"]


def test_a_workflow_note_is_sent_once_with_the_run_and_its_channel(session_factory, world):
    doc = {
        "nodes": [
            {"id": "trg", "kind": "trigger", "type": "omnichannel.message_received",
             "config": {"keywordContains": "visit"}},
            {"id": "note_1", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}", "body": "Asked for a visit."}},
        ],
        "edges": [{"id": "e1", "source": "trg", "target": "note_1"}],
    }
    db = session_factory()
    wf_id = _publish_doc(db, doc, name="Site visit follow up").id
    db.close()

    _say(session_factory, world["channel"], "wamid.n2", "a site visit please")

    db = session_factory()
    [run] = _runs_for(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    run_id = run.id
    note = db.query(ConversationMessage).filter(ConversationMessage.sender_type == "SYSTEM").one()
    note_id = note.id
    db.close()

    [(event_id, envelope)] = _notes(session_factory)
    assert event_id == envelope["id"] == f"{note_id}:note"
    assert envelope["type"] == "message.note"
    assert envelope["workspaceId"] == world["ws"]
    assert envelope["channelId"] == world["channel"]
    data = envelope["data"]
    assert set(data) == {"message", "source", "workflow"}  # no data.contact
    assert data["source"] == "workflow"
    assert data["workflow"] == {"id": wf_id, "name": "Site visit follow up", "runId": run_id}
    message = data["message"]
    assert message["id"] == note_id
    assert message["contactId"] == world["contact"]
    assert message["senderType"] == "SYSTEM"
    assert message["body"] == "Asked for a visit."
    assert message["channelId"] is None


@pytest.mark.parametrize(
    "ctx",
    [
        {},
        {"trigger.channel.id": "no-such-channel"},
    ],
)
def test_a_run_with_no_channel_sends_a_null_channel(session_factory, world, ctx):
    _comment(session_factory, world, ctx)
    [(_, envelope)] = _notes(session_factory)
    assert envelope["channelId"] is None


def test_a_conversation_trigger_channel_is_used_only_for_its_own_contact(session_factory, world):
    _comment(session_factory, world, {"trigger.channelId": world["channel"]})
    _comment(
        session_factory,
        world,
        {"trigger.contact.id": "someone-else", "trigger.channel.id": world["channel"]},
    )
    assert [e["channelId"] for _, e in _notes(session_factory)] == [world["channel"], None]


def test_a_sandbox_run_staff_and_api_notes_send_nothing(client, session_factory, world):
    _comment(session_factory, world, {"_workflow.sandboxOnly": True})
    res = client.post(
        f"/omnichannel/contacts/{world['contact']}/notes",
        headers=_auth(client),
        json={"body": "by staff"},
    )
    assert res.status_code < 300, res.text
    res = client.post(
        f"{BASE}/contacts/{world['contact']}/comments", headers=world["key"], json={"body": "by api"}
    )
    assert res.status_code == 201, res.text
    assert _notes(session_factory) == []


def test_a_failure_while_sending_keeps_the_step_successful(session_factory, world, monkeypatch):
    from modules.omnichannel.services import webhook_delivery

    def _boom(*_a, **_k):
        raise RuntimeError("no payload")

    monkeypatch.setattr(webhook_delivery, "consumer_message_payload", _boom)
    assert _comment(session_factory, world, {})
    assert _notes(session_factory) == []
