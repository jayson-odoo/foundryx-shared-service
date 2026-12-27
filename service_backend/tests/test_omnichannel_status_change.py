"""ecohub-nextjs #1470: `contact.updated` says which chat was closed or opened.

`data.statusChange` = {status, channelId, source, runId}, only when a change
moves the conversation into or out of closed, and only at payload version 4.
"""
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_SUCCESS
from modules.omnichannel.models import (
    CloseReason,
    Contact,
    WebhookDelivery,
    WebhookEndpoint,
)
from modules.omnichannel.services.workflow_actions import (
    omnichannel_close_conversation,
    omnichannel_open_conversation,
)
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id, _mint, _seed_channel
from tests.test_omnichannel_webhooks import _process, _wa_payload
from tests.test_omnichannel_workflow_parity_triggers import _runs_for
from tests.test_omnichannel_workflow_waits import _publish_doc

BASE = "/api/v1/omnichannel"
HOOK_V3 = "https://hooks.example.com/v3"
HOOK_V4 = "https://hooks.example.com/v4"
PHONE = "60111333444"


@pytest.fixture(autouse=True)
def _no_posts(monkeypatch):
    """Delivery rows are read from the database; nothing is POSTed."""
    from modules.omnichannel import worker

    monkeypatch.setattr(worker.deliver_webhook, "delay", lambda *_a, **_k: None)


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel_a = _seed_channel(session_factory, ws, phone_number_id="pn-a")
    channel_b = _seed_channel(session_factory, ws, phone_number_id="pn-b")
    key = _mint(client, ws).json()["fullKey"]
    headers = {"Authorization": f"Bearer {key}"}
    for url, version in ((HOOK_V3, 3), (HOOK_V4, 4)):
        res = client.post(
            f"{BASE}/webhooks",
            json={
                "name": url,
                "url": url,
                "events": ["contact.updated", "message.inbound"],
                "payloadVersion": version,
            },
            headers=headers,
        )
        assert res.status_code == 201, res.text
    _say(session_factory, channel_a, "wamid.s1", "hello")
    db = session_factory()
    contact_id = db.query(Contact).filter(Contact.phone.like(f"%{PHONE}")).one().id
    reason_id = (
        db.query(CloseReason)
        .filter(CloseReason.workspace_id == ws, CloseReason.is_active.is_(True))
        .first()
        .id
    )
    db.close()
    _forget(session_factory)
    return {
        "ws": ws,
        "a": channel_a,
        "b": channel_b,
        "contact": contact_id,
        "reason": reason_id,
        "key": headers,
    }


def _say(session_factory, channel_id, wamid, text):
    _process(session_factory, channel_id, _wa_payload(wamid=wamid, from_=PHONE, text=text))


def _forget(session_factory):
    db = session_factory()
    db.query(WebhookDelivery).delete()
    db.commit()
    db.close()


def _updates(session_factory, url):
    """The `contact.updated` data bodies queued for one endpoint, oldest first."""
    db = session_factory()
    rows = (
        db.query(WebhookDelivery)
        .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
        .filter(WebhookEndpoint.url == url, WebhookDelivery.event_type == "contact.updated")
        .order_by(WebhookDelivery.created_at)
        .all()
    )
    out = [dict(row.payload_json["data"]) for row in rows]
    db.close()
    return out


def _changes(session_factory):
    return [body.get("statusChange") for body in _updates(session_factory, HOOK_V4)]


def _change(status, source, channel_id=None, run_id=None):
    return {"status": status, "channelId": channel_id, "source": source, "runId": run_id}


def _close_by_api(client, world):
    res = client.post(f"{BASE}/contacts/{world['contact']}/conversation/close", headers=world["key"])
    assert res.status_code == 200, res.text


def test_an_api_close_and_open_name_the_source(client, session_factory, world):
    _close_by_api(client, world)
    client.post(f"{BASE}/contacts/{world['contact']}/conversation/open", headers=world["key"])
    assert _changes(session_factory) == [_change("CLOSED", "api"), _change("OPEN", "api")]


def test_a_staff_close_says_user_and_a_version_3_endpoint_sees_no_new_key(
    client, session_factory, world
):
    res = client.post(
        f"/omnichannel/contacts/{world['contact']}/close",
        headers=_auth(client),
        json={"closeReasonId": world["reason"]},
    )
    assert res.status_code == 200, res.text
    assert _changes(session_factory) == [_change("CLOSED", "user")]
    old = _updates(session_factory, HOOK_V3)
    assert len(old) == 1 and set(old[0]) == {"contact"}


def test_other_changes_carry_no_status_change(client, session_factory, world):
    contact = world["contact"]
    headers = _auth(client)
    for body in ({"priority": "LOW"}, {"status": "SNOOZED"}, {"status": "OPEN"}, {"status": "OPEN"}):
        res = client.patch(f"/omnichannel/contacts/{contact}", headers=headers, json=body)
        assert res.status_code == 200, res.text
    updates = _updates(session_factory, HOOK_V4)
    assert len(updates) == 4
    assert all(set(body) == {"contact"} for body in updates)


def test_a_closed_conversation_that_is_snoozed_counts_as_opened(client, session_factory, world):
    contact = world["contact"]
    headers = _auth(client)
    client.patch(f"/omnichannel/contacts/{contact}", headers=headers, json={"status": "SNOOZED"})
    client.patch(f"/omnichannel/contacts/{contact}", headers=headers, json={"status": "CLOSED"})
    client.patch(f"/omnichannel/contacts/{contact}", headers=headers, json={"status": "SNOOZED"})
    assert _changes(session_factory) == [None, _change("CLOSED", "user"), _change("OPEN", "user")]


def test_a_workflow_step_names_the_trigger_channel_not_the_current_one(session_factory, world):
    """The customer's latest message is on number B; the run was started on A."""
    _say(session_factory, world["b"], "wamid.s2", "on the other number")
    _forget(session_factory)
    ctx = {
        "trigger.contact.id": world["contact"],
        "trigger.channel.id": world["a"],
        "_workflow.runId": "run-1",
    }
    config = {"contactId": "{{ trigger.contact.id }}", "closeReasonId": world["reason"]}
    db = session_factory()
    omnichannel_close_conversation(db, DEFAULT_TENANT_ID, config, ctx)
    # A conversation-opened trigger names its channel `trigger.channelId`.
    ctx = {"trigger.channelId": world["a"], "_workflow.runId": "run-2"}
    omnichannel_open_conversation(db, DEFAULT_TENANT_ID, {"contactId": world["contact"]}, ctx)
    db.close()
    updates = _updates(session_factory, HOOK_V4)
    assert [u["statusChange"] for u in updates] == [
        _change("CLOSED", "workflow", world["a"], "run-1"),
        _change("OPEN", "workflow", world["a"], "run-2"),
    ]
    assert updates[0]["contact"]["channelId"] == world["b"]


def test_a_step_on_another_contact_or_with_a_foreign_channel_names_no_channel(
    session_factory, world
):
    config = {"contactId": world["contact"], "closeReasonId": world["reason"]}
    db = session_factory()
    omnichannel_close_conversation(
        db,
        DEFAULT_TENANT_ID,
        config,
        {"trigger.contact.id": "someone-else", "trigger.channel.id": world["a"]},
    )
    omnichannel_open_conversation(
        db, DEFAULT_TENANT_ID, config, {"trigger.channel.id": "no-such-channel"}
    )
    db.close()
    assert [c["channelId"] for c in _changes(session_factory)] == [None, None]


def test_a_published_close_step_reports_its_run_and_channel(session_factory, world):
    doc = {
        "nodes": [
            {
                "id": "trg",
                "kind": "trigger",
                "type": "omnichannel.message_received",
                "config": {"keywordContains": "bye"},
            },
            {
                "id": "close_1",
                "kind": "action",
                "type": "omnichannel.close_conversation",
                "config": {
                    "workspaceId": world["ws"],
                    "contactId": "{{ trigger.contact.id }}",
                    "closeReasonId": world["reason"],
                },
            },
        ],
        "edges": [{"id": "e1", "source": "trg", "target": "close_1"}],
    }
    db = session_factory()
    wf_id = _publish_doc(db, doc, name="Close on bye").id
    db.close()

    _say(session_factory, world["b"], "wamid.s3", "bye")

    db = session_factory()
    [run] = _runs_for(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    run_id = run.id
    db.close()
    assert _changes(session_factory) == [_change("CLOSED", "workflow", world["b"], run_id)]


def test_a_customer_message_that_reopens_is_told_to_version_4_only(client, session_factory, world):
    _close_by_api(client, world)
    _forget(session_factory)

    _say(session_factory, world["b"], "wamid.s4", "hello again")

    assert _changes(session_factory) == [_change("OPEN", "inbound", world["b"])]
    assert _updates(session_factory, HOOK_V3) == []
    # The next message of the open conversation changes nothing.
    _say(session_factory, world["b"], "wamid.s5", "still here")
    assert len(_updates(session_factory, HOOK_V4)) == 1
