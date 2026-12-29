"""#540: a signed host call names the channel of the contact's latest message
when the trigger names none.

"Latest" is the latest one when the run started. That moment is stored on the
run, so a second try of a step, and a step after a waiting time, name the same
conversation as the first.
"""
import json
from datetime import timedelta

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.tenant import Tenant
from app.models.workflow import RUN_PENDING, RUN_SUCCESS, RUN_WAITING, Workflow, WorkflowRun
from app.workflow_engine.executor import resume_run, run_workflow
from modules.omnichannel.models import Channel, Contact, ContactField, ConversationMessage, WorkflowOwner
from modules.omnichannel.services import lifecycle_service
from modules.omnichannel.services.contact_profile_service import ContactProfileService
from tests.test_omnichannel_api_gateway import _default_workspace_id, _now, _seed_channel, _seed_open_contact
from tests.test_omnichannel_assign_to import BASE, LIVE_SECRET, LIVE_URL, _answer, _declared, _last_run, _live
from tests.test_omnichannel_condition_contact import READ_CONTACT
from tests.test_omnichannel_host_call import _json_reply, host_stream  # noqa: F401 - fixture
from tests.test_omnichannel_host_field_update_call import HOOK_URL, KEY, UPDATE
from tests.test_omnichannel_key_workflows import _key, _new_workspace

HOUR = timedelta(hours=1)


class WorkerDied(BaseException):
    """Not an Exception: nothing in the engine catches it, like a killed worker."""


def _register(client, hdr, *actions):
    body = {"url": LIVE_URL, "secret": LIVE_SECRET, "actions": list(actions)}
    res = client.put(f"{BASE}/host-connection", json=body, headers=hdr)
    assert res.status_code == 200, res.text


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, hdr = _key(client, ws, "production")
    _register(client, hdr, *_declared(), UPDATE, READ_CONTACT)
    return {
        "ws": ws,
        "hdr": hdr,
        "old": _seed_channel(session_factory, ws, phone_number_id="pn-old"),
        "new": _seed_channel(session_factory, ws, phone_number_id="pn-new"),
        "contact": _seed_open_contact(session_factory, ws),
    }


def _message(session_factory, world, channel, at, contact=None, message_id=None):
    db = session_factory()
    row = ConversationMessage(
        tenant_id=DEFAULT_TENANT_ID, contact_id=contact or world["contact"], channel_id=channel,
        sender_type="CONTACT", body="hi", created_at=at,
    )
    if message_id:
        row.id = message_id
    db.add(row)
    db.commit()
    db.close()


def _write_on_both(session_factory, world):
    _message(session_factory, world, world["old"], _now() - 2 * HOUR)
    _message(session_factory, world, world["new"], _now() - HOUR)


def _action(node_id, type_, **config):
    return {"id": node_id, "kind": "action", "type": type_, "position": {"x": 0, "y": 0},
            "config": {"contactId": "{{ trigger.contact.id }}", **config}}


def _steps(world):
    return [
        _action("assign", "omnichannel.assign_to", mode="user", staffId="user_a"),
        _action("set", "omnichannel.update_field", workspaceId=world["ws"], fieldKey=KEY, value="12000"),
    ]


def _doc(trigger, *steps, serialized=False, **config):
    nodes = [{"id": "t", "kind": "trigger", "type": trigger, "config": config, "position": {"x": 0, "y": 0}}, *steps]
    ids = [n["id"] for n in nodes]
    doc = {
        "schemaVersion": 1, "nodes": nodes,
        "edges": [{"id": f"e{i}", "source": a, "target": b} for i, (a, b) in enumerate(zip(ids, ids[1:]))],
    }
    if serialized:
        doc["execution"] = {"mode": "serialized", "correlationKey": "{{trigger.contact.id}}"}
    return doc


def _answers():
    return [_answer(), _json_reply({"result": {}})]


def _inputs(calls):
    """action -> input of every signed call."""
    sent = [json.loads(c["content"]) for c in calls]
    return {body["action"]: body["input"] for body in sent}


def _pending_run(session_factory, world, doc, **event):
    """A committed run as a worker finds it. The trigger names no channel unless
    `event` does."""
    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="Host", description="", draft_definition_json=doc)
    db.add(wf)
    db.flush()
    db.add(WorkflowOwner(tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, workspace_id=world["ws"], created_by="t"))
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, status=RUN_PENDING, definition_snapshot_json=doc,
        trigger_payload_json={"triggeredBy": "event", "eventData": {"contact.id": world["contact"], **event}},
    )
    db.add(run)
    db.commit()
    run_id = run.id
    db.close()
    return run_id


def _work(session_factory, run_id):
    db = session_factory()
    try:
        run = run_workflow(db, run_id)
        return run.status, run.error
    finally:
        db.close()


# -- the latest channel, for every trigger that names none ----------------------
def _add_tag(client, session_factory, world):
    tag = client.post(f"{BASE}/contact-tags", json={"name": "vip"}, headers=world["hdr"]).json()["id"]
    res = client.post(f"{BASE}/contacts/id:{world['contact']}/tags", json={"add": [tag]}, headers=world["hdr"])
    assert res.status_code == 200, res.text


def _close(client, session_factory, world):
    res = client.post(f"{BASE}/contacts/id:{world['contact']}/conversation/close", headers=world["hdr"])
    assert res.status_code == 200, res.text


def _change_field(client, session_factory, world):
    db = session_factory()
    contact = db.query(Contact).filter(Contact.id == world["contact"]).one()
    ContactProfileService(db).patch(contact, custom_fields={"plan": "pro"})
    db.commit()
    db.close()


def _change_stage(client, session_factory, world):
    db = session_factory()
    contact = db.query(Contact).filter(Contact.id == world["contact"]).one()
    contact.lifecycle_status_id = lifecycle_service.initial_status_id(db, DEFAULT_TENANT_ID, world["ws"])
    db.commit()
    lifecycle_service.move(db, contact, lifecycle_service.fireable_moves(db, contact)[0].to_status_id)
    db.commit()
    db.close()


@pytest.mark.parametrize(
    "trigger,config,fire",
    [
        ("omnichannel.contact_tag_added", {}, _add_tag),
        ("omnichannel.conversation_closed", {}, _close),
        ("omnichannel.contact_field_changed", {"fieldKey": "plan"}, _change_field),
        ("omnichannel.lifecycle_changed", {}, _change_stage),
    ],
    ids=["tag", "closed", "field", "lifecycle"],
)
def test_both_actions_name_the_channel_of_the_latest_message(
    client, session_factory, world, host_stream, trigger, config, fire
):
    calls, state = host_stream
    db = session_factory()
    db.add(ContactField(tenant_id=DEFAULT_TENANT_ID, workspace_id=world["ws"], key="plan", label="Plan", type="text"))
    db.commit()
    db.close()
    _write_on_both(session_factory, world)
    wf_id = _live(client, world["hdr"], _doc(trigger, *_steps(world), **config))
    state["responses"] = _answers()
    fire(client, session_factory, world)
    status, error, _, _ = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    sent = _inputs(calls)
    assert {k: v.get("channelId") for k, v in sent.items()} == {
        "assign_staff": world["new"], "update_field": world["new"],
    }


def test_a_condition_reads_the_same_conversation(session_factory, world, host_stream):
    """`read_contact` shares the rule, so a condition and the step after it
    never talk about two conversations."""
    calls, state = host_stream
    _write_on_both(session_factory, world)
    tree = {"kind": "group", "combinator": "and", "emptyAware": True, "rules": [
        {"kind": "condition", "fact": "contact.assigned", "operator": "is_true", "valueKind": "literal", "value": None},
    ]}
    node = {"id": "if1", "kind": "if", "type": "if", "config": {"conditions": tree}, "position": {"x": 0, "y": 0}}
    state["responses"] = [_json_reply({"result": {"assigned": True, "fields": {}}})]
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", node))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _inputs(calls)["read_contact"]["channelId"] == world["new"]


# -- unchanged ------------------------------------------------------------------
@pytest.mark.parametrize("named_as", ["channel.id", "channelId"], ids=["message received", "conversation opened"])
def test_a_trigger_that_names_a_channel_keeps_it(session_factory, world, host_stream, named_as):
    calls, state = host_stream
    _write_on_both(session_factory, world)
    state["responses"] = _answers()
    doc = _doc("omnichannel.message_received", *_steps(world))
    run_id = _pending_run(session_factory, world, doc, **{named_as: world["old"]})
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert {k: v["channelId"] for k, v in _inputs(calls).items()} == {
        "assign_staff": world["old"], "update_field": world["old"],
    }


def test_a_contact_without_a_message_has_no_channel(session_factory, world, host_stream):
    calls, state = host_stream
    state["responses"] = _answers()
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", *_steps(world)))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    sent = _inputs(calls)
    assert set(sent) == {"assign_staff", "update_field"}
    assert all("channelId" not in v for v in sent.values())


def test_the_host_action_event_still_names_no_channel(client, session_factory, world, host_stream, monkeypatch):
    import modules.omnichannel.services.host_field_update as hfu
    from modules.omnichannel.services.webhook_service import WebhookService

    monkeypatch.setattr(hfu, "assert_deliverable", lambda url: None)
    calls, state = host_stream
    _register(client, world["hdr"], *_declared())  # update_field is not declared
    db = session_factory()
    WebhookService(db).create_for_workspace(DEFAULT_TENANT_ID, world["ws"], "Events", HOOK_URL, ["host.action"], None)
    db.close()
    _write_on_both(session_factory, world)
    state["responses"] = [_json_reply({"ok": True})]
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", _steps(world)[1]))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    [call] = calls
    occurred_at = json.loads(call["content"])["occurredAt"]
    cid = world["contact"]
    assert call["content"] == (
        f'{{"id":"{run_id}:set","type":"host.action","workspaceId":"{world["ws"]}","channelId":null,'
        f'"occurredAt":"{occurred_at}","data":{{"action":"update_field","contactId":"{cid}",'
        f'"conversationId":"{cid}","fieldKey":"ecohub:lead.budget","value":"12000",'
        f'"clear":false,"runId":"{run_id}"}}}}'
    ).encode()


# -- whose channel --------------------------------------------------------------
@pytest.mark.parametrize("foreign", ["workspace", "tenant"])
def test_a_channel_of_another_workspace_or_tenant_is_never_sent(session_factory, world, host_stream, foreign):
    calls, state = host_stream
    other = _seed_channel(session_factory, _new_workspace(session_factory), phone_number_id="pn-other")
    if foreign == "tenant":
        db = session_factory()
        status_id = db.query(Tenant.status_id).filter(Tenant.id == DEFAULT_TENANT_ID).scalar()
        db.add(Tenant(id="t-other", name="Other", slug="other", status_id=status_id))
        db.flush()
        db.query(Channel).filter(Channel.id == other).update({"tenant_id": "t-other", "workspace_id": world["ws"]})
        db.commit()
        db.close()
    _message(session_factory, world, other, _now() - HOUR)
    state["responses"] = _answers()
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", *_steps(world)))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert all("channelId" not in v for v in _inputs(calls).values())


def test_a_message_of_another_contact_does_not_count(session_factory, world, host_stream):
    calls, state = host_stream
    someone = _seed_open_contact(session_factory, world["ws"], phone="+60129999999")
    _message(session_factory, world, world["old"], _now() - 2 * HOUR)
    _message(session_factory, world, world["new"], _now() - HOUR, contact=someone)
    state["responses"] = _answers()
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", *_steps(world)))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert {v["channelId"] for v in _inputs(calls).values()} == {world["old"]}


# -- the same value on every try ------------------------------------------------
def test_a_second_try_names_the_same_channel(session_factory, world, host_stream, monkeypatch):
    """The worker dies while the host answers: the claim rolls back to Pending
    and the run is driven again. The customer wrote on another channel between."""
    import app.workflow_engine.actions.http_actions as http_actions

    calls, state = host_stream
    answer = http_actions.httpx.Client.stream

    def dies(*args, **kwargs):
        state["responses"] = [None]
        answer(*args, **kwargs)
        raise WorkerDied

    _message(session_factory, world, world["old"], _now() - HOUR)
    run_id = _pending_run(
        session_factory, world, _doc("omnichannel.contact_tag_added", _steps(world)[0], serialized=True)
    )
    monkeypatch.setattr(http_actions.httpx.Client, "stream", dies)
    with pytest.raises(WorkerDied):
        _work(session_factory, run_id)
    monkeypatch.setattr(http_actions.httpx.Client, "stream", answer)

    _message(session_factory, world, world["new"], _now() + timedelta(minutes=1))
    state["responses"] = [_answer()]
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    first, second = calls
    assert first["headers"]["X-Fx-Idempotency-Key"] == second["headers"]["X-Fx-Idempotency-Key"]
    assert first["content"] == second["content"]
    assert json.loads(first["content"])["input"]["channelId"] == world["old"]


def test_two_messages_of_one_moment_always_give_the_same_channel(session_factory, world, host_stream):
    calls, state = host_stream
    at = _now() - HOUR
    # The one with the higher id is stored last, so row order gives the other.
    _message(session_factory, world, world["old"], at, message_id="m-1")
    _message(session_factory, world, world["new"], at, message_id="m-2")
    state["responses"] = _answers()
    run_id = _pending_run(session_factory, world, _doc("omnichannel.contact_tag_added", *_steps(world)))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert {v["channelId"] for v in _inputs(calls).values()} == {world["new"]}


def test_a_step_after_a_wait_keeps_the_channel_of_the_start(session_factory, world, host_stream):
    calls, state = host_stream
    _message(session_factory, world, world["old"], _now() - HOUR)
    wait = {"id": "w", "kind": "action", "type": "omnichannel.wait",
            "config": {"waitValue": "1", "waitUnit": "minutes"}, "position": {"x": 0, "y": 0}}
    run_id = _pending_run(
        session_factory, world, _doc("omnichannel.contact_tag_added", wait, *_steps(world), serialized=True)
    )
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    _message(session_factory, world, world["new"], _now() + timedelta(minutes=1))
    state["responses"] = _answers()
    db = session_factory()
    run = resume_run(db, run_id, DEFAULT_TENANT_ID, node_id="w", output={"resumedAt": _now().isoformat()})
    assert run.status == RUN_SUCCESS, run.error
    db.close()
    assert {v["channelId"] for v in _inputs(calls).values()} == {world["old"]}
