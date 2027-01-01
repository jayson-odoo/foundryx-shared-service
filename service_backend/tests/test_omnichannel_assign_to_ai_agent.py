"""#549: "Assign to" can give a chat to an AI agent of the host app.

The way is offered only by a host that declares `assign_ai_agent` with the
input `alsoFromPerson`. The host decides; a "no" is a normal answer.
"""
import json
from datetime import timedelta

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_FAILED, RUN_SUCCESS
from modules.omnichannel.models import Contact, ConversationMessage
from modules.omnichannel.services.host_assign import omnichannel_assign_to
from tests.test_omnichannel_api_gateway import _default_workspace_id, _now, _seed_channel, _seed_open_contact
from tests.test_omnichannel_assign_to import (
    BASE, _answer, _declared, _doc, _last_run, _live, _publish, _say,
)
from tests.test_omnichannel_host_call import _json_reply, host_stream  # noqa: F401 - fixture
from tests.test_omnichannel_host_call_channel import (
    WorkerDied, _action, _message, _pending_run, _register, _work,
)
from tests.test_omnichannel_host_call_channel import _doc as _steps_doc
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace

WAY = "ai_agent"
NOT_SUPPORTED = "does not support giving a chat to an AI agent"
AGENT = {"mode": WAY, "agentId": "agent_1", "staffIds": []}


def _ai_action(*, also=True, message=False):
    keys = ["contactId", "channelId", "agentId"]
    keys += ["alsoFromPerson"] if also else []
    keys += ["triggerMessageId"] if message else []
    return {
        "key": "assign_ai_agent",
        "label": "Give to an AI agent",
        "inputs": [
            {"key": k, "label": k, "type": "boolean" if k == "alsoFromPerson" else "text"} for k in keys
        ],
        "outputs": [{"key": "assigned", "label": "Assigned", "type": "boolean"}],
    }


def _yes(**over):
    return _json_reply({"result": {
        "assigned": True, "reason": "", "agentId": "agent_1", "agentName": "Sales helper", **over,
    }})


def _no(**over):
    return _yes(**{"assigned": False, "reason": "person_has_chat", **over})


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-agent")
    _, hdr = _key(client, ws, "production")
    _register(client, hdr, *_declared(), _ai_action())
    return {"ws": ws, "hdr": hdr, "channel": channel, "contact": _seed_open_contact(session_factory, ws)}


def _step(client, hdr):
    nodes = client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["nodes"]
    return next((n for n in nodes if n["type"] == "omnichannel.assign_to"), None)


def _ways(step):
    return [o["value"] for f in step["fields"] if f["key"] == "mode" for o in f["options"]]


def _run_agent(client, session_factory, world, host_stream, reply, **config):
    calls, state = host_stream
    wf_id = _live(client, world["hdr"], _doc(**{**AGENT, **config}))
    state["responses"] = [reply]
    _say(session_factory, world["channel"], "wamid.agent1")
    return calls, _last_run(session_factory, wf_id)


# -- where the way is offered -----------------------------------------------------
def test_the_way_is_offered_when_the_host_declares_it(client, world):
    step = _step(client, world["hdr"])
    assert _ways(step) == ["user", "round_robin", "least_open", "lead_owner", "unassign", WAY]
    fields = {f["key"]: f for f in step["fields"]}
    shown = {"field": "mode", "value": WAY}
    assert (fields["agentId"]["type"], fields["agentId"]["required"]) == ("hostAiAgent", True)
    assert fields["agentId"]["mergeable"] is False
    assert fields["agentId"]["showWhen"] == shown and fields["alsoFromPerson"]["showWhen"] == shown
    assert fields["alsoFromPerson"]["type"] == "boolean"
    assert fields["alsoFromPerson"]["label"] == "Also when a person has this chat"
    assert not fields["alsoFromPerson"].get("default")
    assert [o["key"] for o in step["outputs"]] == [
        "staffId", "staffName", "assigned", "changed", "skippedStaff", "agentName", "whyNot",
    ]


@pytest.mark.parametrize("extra", [[], [_ai_action(also=False)]], ids=["no action", "no alsoFromPerson"])
def test_any_other_host_sees_the_step_as_before(client, world, extra):
    _register(client, world["hdr"], *_declared(), *extra)
    step = _step(client, world["hdr"])
    assert _ways(step) == ["user", "round_robin", "least_open", "lead_owner", "unassign"]
    assert [f["key"] for f in step["fields"]] == ["contactId", "mode", "staffId", "staffIds"]
    assert [o["key"] for o in step["outputs"]] == [
        "staffId", "staffName", "assigned", "changed", "skippedStaff",
    ]
    res = _create(client, world["hdr"], name="Agent", draftDefinition=_doc(**AGENT))
    assert res.status_code == 422, res.text
    error = res.json()["error"]
    assert error["code"] == "invalid_definition" and error["details"]["field"] == "mode"
    assert NOT_SUPPORTED in error["message"]


def test_publish_refuses_the_way_once_the_host_stops_declaring_it(client, world):
    wf_id = _create(client, world["hdr"], name="Agent", draftDefinition=_doc(**AGENT)).json()["id"]
    _register(client, world["hdr"], *_declared(), _ai_action(also=False))
    res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"])
    assert res.status_code == 422, res.text
    assert NOT_SUPPORTED in res.json()["error"]["message"]


def test_publish_wants_an_agent(client, world):
    _, res = _publish(client, world["hdr"], _doc(mode=WAY, agentId="", staffIds=[]))
    assert res.status_code == 422, res.text


def test_another_workspace_is_not_offered_the_way(client, session_factory, world):
    _, other = _key(client, _new_workspace(session_factory), "other")
    _register(client, other, *_declared())
    assert WAY not in _ways(_step(client, other))
    assert _create(client, other, name="Agent", draftDefinition=_doc(**AGENT)).status_code == 422
    assert WAY in _ways(_step(client, world["hdr"]))


# -- the call and its answer --------------------------------------------------------
@pytest.mark.parametrize("stored,sent", [(True, True), (False, False), (None, False), ("", False)])
def test_the_host_is_asked_and_later_steps_read_the_answer(
    client, session_factory, world, host_stream, stored, sent
):
    calls, (status, error, nodes, run_id) = _run_agent(
        client, session_factory, world, host_stream, _yes(), alsoFromPerson=stored
    )
    assert status == RUN_SUCCESS, error
    [call] = calls
    body = json.loads(call["content"])
    db = session_factory()
    contact_id = db.query(Contact).filter(Contact.phone.like("%60111777888")).one().id
    note = db.query(ConversationMessage).filter(ConversationMessage.sender_type == "SYSTEM").one().body
    db.close()
    assert body["action"] == "assign_ai_agent" and body["nodeId"] == "assign"
    assert body["input"] == {
        "contactId": contact_id, "channelId": world["channel"], "agentId": "agent_1", "alsoFromPerson": sent,
    }
    assert call["headers"]["X-Fx-Idempotency-Key"] == f"{run_id}:assign"
    # An agent is nobody of the staff: the person outputs stay empty.
    assert nodes["assign"][1] == {
        "staffId": "", "staffName": "", "assigned": True, "changed": True, "skippedStaff": "",
        "agentName": "Sales helper", "whyNot": "",
    }
    assert note == "||True|True|"


@pytest.mark.parametrize(
    "answer,why",
    [
        ({"why": "A person has this chat."}, "A person has this chat."),
        ({}, "person_has_chat"),
        ({"why": " "}, "person_has_chat"),
        ({"why": None, "reason": None}, "The host gave no reason."),
        ({"why": ["x"], "reason": 7}, "The host gave no reason."),
        ({"why": "w" * 501}, "w" * 500),
    ],
    ids=["sentence", "no sentence", "empty sentence", "nothing", "not text", "too long"],
)
def test_a_no_does_not_fail_the_run(client, session_factory, world, host_stream, answer, why):
    _, (status, error, nodes, _) = _run_agent(client, session_factory, world, host_stream, _no(**answer))
    assert status == RUN_SUCCESS, error
    assert nodes["assign"][1] == {
        "staffId": "", "staffName": "", "assigned": False, "changed": False, "skippedStaff": "",
        "agentName": "Sales helper", "whyNot": why,
    }
    assert nodes["note"][0] == "success"


def test_a_very_long_agent_name_is_cut(client, session_factory, world, host_stream):
    _, (status, error, nodes, _) = _run_agent(
        client, session_factory, world, host_stream, _yes(agentName="n" * 501)
    )
    assert status == RUN_SUCCESS, error
    assert nodes["assign"][1]["agentName"] == "n" * 500


@pytest.mark.parametrize(
    "reply,message",
    [
        (lambda: _json_reply({"detail": "agent_not_found"}, 404), "agent_not_found"),
        (lambda: _json_reply({"result": {"agentName": "x"}}), "assigned"),
        (lambda: _json_reply({"result": {"assigned": "yes"}}), "assigned"),
        (lambda: _json_reply([1]), "result"),
    ],
)
def test_a_bad_answer_fails_the_step(client, session_factory, world, host_stream, reply, message):
    _, (status, _, nodes, _) = _run_agent(client, session_factory, world, host_stream, reply())
    assert status == RUN_FAILED
    assert message in (nodes["assign"][2] or "")


def test_a_published_step_fails_when_the_host_stops_declaring_it(client, session_factory, world, host_stream):
    calls, _ = host_stream
    wf_id = _live(client, world["hdr"], _doc(**AGENT))
    _register(client, world["hdr"], *_declared(), _ai_action(also=False))
    _say(session_factory, world["channel"], "wamid.gone")
    status, _, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_FAILED and NOT_SUPPORTED in nodes["assign"][2]
    assert calls == []


@pytest.mark.parametrize("flag", ["_workflow.isTest", "_workflow.sandboxOnly"])
def test_a_test_or_sandbox_run_calls_nobody(client, session_factory, world, host_stream, flag):
    calls, _ = host_stream
    wf_id = _live(client, world["hdr"], _doc(**AGENT))
    db = session_factory()
    out = omnichannel_assign_to(
        db, DEFAULT_TENANT_ID, {"contactId": world["contact"], **AGENT},
        {"_workflow.workflowId": wf_id, flag: True},
    )
    db.close()
    assert calls == []
    assert out == {
        "staffId": "", "staffName": "", "assigned": False, "changed": False, "skippedStaff": "",
        "agentName": "", "whyNot": "", "ok": True, "skipped": True,
    }


# -- a second try ----------------------------------------------------------------------
def test_a_timeout_fails_the_step(client, session_factory, world, host_stream, monkeypatch):
    import app.workflow_engine.actions.http_actions as http_actions

    def late(*args, **kwargs):
        raise httpx.ReadTimeout("late")

    monkeypatch.setattr(http_actions.httpx.Client, "stream", late)
    _, (status, _, nodes, _) = _run_agent(client, session_factory, world, host_stream, None)
    assert status == RUN_FAILED and "ReadTimeout" in nodes["assign"][2]


def test_a_second_try_sends_the_same_request(client, session_factory, world, host_stream, monkeypatch):
    """The host never answers the first try and the run is driven again."""
    import app.workflow_engine.actions.http_actions as http_actions

    calls, state = host_stream
    _register(client, world["hdr"], *_declared(), _ai_action(message=True))
    answer = http_actions.httpx.Client.stream

    def dies(*args, **kwargs):
        state["responses"] = [None]
        answer(*args, **kwargs)
        raise WorkerDied

    run_id = _pending_run(
        session_factory, world,
        _steps_doc("omnichannel.message_received", _give(), serialized=True),
        **{"message.id": "m-start", "channel.id": world["channel"]},
    )
    monkeypatch.setattr(http_actions.httpx.Client, "stream", dies)
    with pytest.raises(WorkerDied):
        _work(session_factory, run_id)
    monkeypatch.setattr(http_actions.httpx.Client, "stream", answer)
    _message(session_factory, world, world["channel"], _now() + timedelta(minutes=1), message_id="m-later")
    state["responses"] = [_yes()]
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    first, second = calls
    assert first["headers"]["X-Fx-Idempotency-Key"] == second["headers"]["X-Fx-Idempotency-Key"]
    assert first["content"] == second["content"]
    assert json.loads(first["content"])["input"]["triggerMessageId"] == "m-start"


# -- the message that started the run -----------------------------------------------------
def _give(**config):
    return _action("assign", "omnichannel.assign_to", mode=WAY, agentId="agent_1", **config)


def _sent_input(session_factory, world, host_stream, doc, **event):
    calls, state = host_stream
    state["responses"] = [_yes()]
    run_id = _pending_run(session_factory, world, doc, **event)
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    return json.loads(calls[0]["content"])["input"]


def test_the_host_gets_the_id_its_message_webhook_carries(
    client, session_factory, world, host_stream, monkeypatch
):
    from modules.omnichannel.services import webhook_delivery

    webhook_ids = []

    def keep(_db, _channel, event, _external_id, data, **_kw):
        if event == "message.inbound":
            webhook_ids.append(data()["message"]["id"])

    monkeypatch.setattr(webhook_delivery, "enqueue_event", keep)
    _register(client, world["hdr"], *_declared(), _ai_action(message=True))
    calls, (status, error, _, _) = _run_agent(client, session_factory, world, host_stream, _yes())
    assert status == RUN_SUCCESS, error
    assert [json.loads(calls[0]["content"])["input"]["triggerMessageId"]] == webhook_ids


def test_a_host_that_does_not_declare_the_input_does_not_get_it(session_factory, world, host_stream):
    sent = _sent_input(
        session_factory, world, host_stream, _steps_doc("omnichannel.message_received", _give()),
        **{"message.id": "m-start"},
    )
    assert "triggerMessageId" not in sent


@pytest.mark.parametrize(
    "trigger",
    ["omnichannel.contact_tag_added", "omnichannel.contact_field_changed", "omnichannel.lifecycle_changed"],
)
def test_a_run_no_message_started_names_none(client, session_factory, world, host_stream, trigger):
    _register(client, world["hdr"], *_declared(), _ai_action(message=True))
    _message(session_factory, world, world["channel"], _now() - timedelta(hours=1), message_id="m-old")
    assert "triggerMessageId" not in _sent_input(session_factory, world, host_stream, _steps_doc(trigger, _give()))


def test_another_contacts_message_is_not_named(client, session_factory, world, host_stream):
    _register(client, world["hdr"], *_declared(), _ai_action(message=True))
    db = session_factory()
    other = Contact(tenant_id=DEFAULT_TENANT_ID, workspace_id=world["ws"], first_name="Ben")
    db.add(other)
    db.commit()
    other_id = other.id
    db.close()
    sent = _sent_input(
        session_factory, world, host_stream,
        _steps_doc("omnichannel.message_received", _give(contactId=other_id)),
        **{"message.id": "m-start"},
    )
    assert sent["contactId"] == other_id and "triggerMessageId" not in sent


# -- what was there before -------------------------------------------------------------------
def test_a_step_saved_before_keeps_its_call_and_outputs(client, session_factory, world, host_stream):
    calls, state = host_stream
    _register(client, world["hdr"], *_declared(), _ai_action(message=True))
    wf_id = _live(client, world["hdr"], _doc())
    state["responses"] = [_answer()]
    _say(session_factory, world["channel"], "wamid.before")
    status, error, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    body = json.loads(calls[0]["content"])
    assert body["action"] == "assign_staff"
    assert set(body["input"]) == {"contactId", "channelId", "mode", "staffIds"}
    assert set(nodes["assign"][1]) == {"staffId", "staffName", "assigned", "changed", "skippedStaff"}


def test_the_general_host_call_still_reaches_the_action(client, session_factory, world, host_stream):
    calls, state = host_stream
    catalog = client.get(f"{BASE}/workflows/catalog", headers=world["hdr"]).json()
    assert "assign_ai_agent" in {a["key"] for a in catalog["options"]["hostActions"]}
    doc = _doc()
    doc["nodes"][1].update(type="omnichannel.host_call", config={"action": "assign_ai_agent", "inputs": [
        {"key": "contactId", "value": "{{ trigger.contact.id }}"},
        {"key": "agentId", "value": "agent_1"},
        {"key": "alsoFromPerson", "value": "false"},
    ]})
    doc["nodes"], doc["edges"] = doc["nodes"][:2], doc["edges"][:1]
    wf_id = _live(client, world["hdr"], doc)
    state["responses"] = [_yes()]
    _say(session_factory, world["channel"], "wamid.general")
    status, error, nodes, _ = _last_run(session_factory, wf_id)
    assert status == RUN_SUCCESS, error
    assert nodes["assign"][1]["result.assigned"] is True
