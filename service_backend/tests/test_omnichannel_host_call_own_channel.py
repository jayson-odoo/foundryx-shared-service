"""#540: a run that writes to the contact itself moves its later host calls to
that conversation: a sent message, or the reply to a question it asked.

Every contact here wrote on OLD before the run started, so OLD is the answer
when the run's own message is not counted.
"""
import json
from datetime import timedelta

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_SUCCESS, RUN_WAITING, WorkflowRun
from modules.omnichannel.models import ConversationMessage, WhatsappTemplate
from modules.omnichannel.services import workflow_waits as waits
from modules.omnichannel.services.message_service import MessageService
from tests.test_omnichannel_api_gateway import _now, _seed_open_contact
from tests.test_omnichannel_assign_to import _answer, _declared
from tests.test_omnichannel_condition_contact import READ_CONTACT
from tests.test_omnichannel_host_call import _json_reply, host_stream  # noqa: F401 - fixture
from tests.test_omnichannel_host_call_channel import (  # noqa: F401 - fixture
    HOUR,
    WorkerDied,
    _action,
    _doc,
    _inputs,
    _message,
    _pending_run,
    _register,
    _steps,
    _work,
    world,
)
from tests.test_omnichannel_host_field_update_call import KEY, UPDATE
from tests.test_omnichannel_webhooks import _process, _wa_payload

TAG = "omnichannel.contact_tag_added"


@pytest.fixture
def chat(session_factory, world):  # noqa: F811
    db = session_factory()
    template = WhatsappTemplate(
        tenant_id=DEFAULT_TENANT_ID, channel_id=world["new"], name="hello", language="en",
        category="UTILITY", status="APPROVED", components_json=[{"type": "BODY", "text": "Hello"}],
    )
    db.add(template)
    db.commit()
    template_id = template.id
    db.close()
    _message(session_factory, world, world["old"], _now() - HOUR)
    return {**world, "template": template_id}


def _send(chat, node_id="send", **config):
    return _action(node_id, "omnichannel.send_message", **{
        "workspaceId": chat["ws"], "mode": "template", "templateId": chat["template"],
        "channelId": chat["new"], **config,
    })


def _ask(chat, **config):
    return _action("ask", "omnichannel.ask_question", **{
        "workspaceId": chat["ws"], "mode": "text", "message": "What is your budget?", "answerType": "text",
        "retryLimit": "0", "timeoutValue": "1", "timeoutUnit": "hours", **config,
    })


def _wait():
    return {"id": "w", "kind": "action", "type": "omnichannel.wait",
            "config": {"waitValue": "1", "waitUnit": "minutes"}, "position": {"x": 0, "y": 0}}


def _condition():
    tree = {"kind": "group", "combinator": "and", "emptyAware": True, "rules": [
        {"kind": "condition", "fact": "contact.assigned", "operator": "is_true", "valueKind": "literal", "value": None},
    ]}
    return {"id": "if1", "kind": "if", "type": "if", "config": {"conditions": tree}, "position": {"x": 0, "y": 0}}


def _reply(session_factory, channel, text="12000", wamid="wamid.own1"):
    _process(session_factory, channel, _wa_payload(wamid=wamid, from_="60123456789", text=text))


def _sweep(session_factory, after=timedelta(hours=2)):
    db = session_factory()
    waits.sweep_due_waits(db, now=_now() + after)
    db.close()


def _status(session_factory, run_id):
    db = session_factory()
    run = db.query(WorkflowRun).filter(WorkflowRun.id == run_id).one()
    out = (run.status, run.error)
    db.close()
    return out


def _channels(calls):
    return {action: given.get("channelId") for action, given in _inputs(calls).items()}


def _set_failed(session_factory, chat):
    db = session_factory()
    changed = (
        db.query(ConversationMessage)
        .filter(ConversationMessage.channel_id == chat["new"], ConversationMessage.sender_type == "AGENT")
        .update({"delivery_status": "FAILED"})
    )
    db.commit()
    db.close()
    assert changed == 1


# -- a message the run sent ------------------------------------------------------
def test_after_a_send_both_actions_name_its_channel(session_factory, chat, host_stream):
    calls, state = host_stream
    state["responses"] = [_answer(), _json_reply({"result": {}})]
    run_id = _pending_run(session_factory, chat, _doc(TAG, _send(chat), *_steps(chat)))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["new"], "update_field": chat["new"]}


def test_after_a_send_a_condition_reads_its_channel(session_factory, chat, host_stream):
    calls, state = host_stream
    state["responses"] = [_json_reply({"result": {"assigned": True, "fields": {}}})]
    run_id = _pending_run(session_factory, chat, _doc(TAG, _send(chat), _condition()))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"read_contact": chat["new"]}


def test_the_latest_send_wins(session_factory, chat, host_stream):
    calls, state = host_stream
    state["responses"] = [_answer()]
    steps = [_send(chat, "s1"), _send(chat, "s2", channelId=chat["old"]), _send(chat, "s3"), _steps(chat)[0]]
    run_id = _pending_run(session_factory, chat, _doc(TAG, *steps))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["new"]}


def test_a_send_to_another_contact_does_not_count(session_factory, chat, host_stream):
    calls, state = host_stream
    someone = _seed_open_contact(session_factory, chat["ws"], phone="+60129999999")
    state["responses"] = [_answer()]
    run_id = _pending_run(
        session_factory, chat, _doc(TAG, _send(chat, contactId=someone), _steps(chat)[0])
    )
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"]}


def test_a_refused_send_does_not_count(session_factory, chat, host_stream):
    """The step takes its Failed path, and the next step is on that path."""
    calls, state = host_stream
    state["responses"] = [_answer()]
    doc = _doc(TAG, _send(chat, templateId="no-such-template"), _steps(chat)[0])
    doc["edges"][1]["sourcePort"] = "failed"
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"]}


def test_a_send_that_failed_at_once_does_not_count(session_factory, chat, host_stream, monkeypatch):
    calls, state = host_stream
    send = MessageService.send_message

    def fails(self, *args, **kwargs):
        return send(self, *args, **kwargs).model_copy(update={"deliveryStatus": "FAILED"})

    monkeypatch.setattr(MessageService, "send_message", fails)
    state["responses"] = [_answer()]
    run_id = _pending_run(session_factory, chat, _doc(TAG, _send(chat), _steps(chat)[0]))
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"]}


def test_a_send_that_failed_during_a_wait_does_not_count(session_factory, chat, host_stream):
    calls, state = host_stream
    doc = _doc(TAG, _send(chat), _wait(), _steps(chat)[0], serialized=True)
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    _set_failed(session_factory, chat)
    state["responses"] = [_answer()]
    _sweep(session_factory)
    assert _status(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"]}


def test_a_second_try_after_a_wait_names_the_same_channel(session_factory, chat, host_stream, monkeypatch):
    """Between the two tries the customer writes on OLD and the send is reported
    as failed. Neither may move the second try to another conversation."""
    import app.workflow_engine.actions.http_actions as http_actions
    import app.workflow_engine.serialization as serialization

    calls, state = host_stream
    answer = http_actions.httpx.Client.stream
    doc = _doc(TAG, _send(chat), _wait(), _steps(chat)[0], serialized=True)
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    # The resumed run is left Pending, for a worker to take up.
    monkeypatch.setattr(serialization, "dispatch_persisted_run", lambda *a, **k: None)
    _sweep(session_factory)

    def dies(*args, **kwargs):
        state["responses"] = [None]
        answer(*args, **kwargs)
        raise WorkerDied

    monkeypatch.setattr(http_actions.httpx.Client, "stream", dies)
    with pytest.raises(WorkerDied):
        _work(session_factory, run_id)
    monkeypatch.setattr(http_actions.httpx.Client, "stream", answer)

    _message(session_factory, chat, chat["old"], _now() + timedelta(minutes=1))
    _set_failed(session_factory, chat)
    state["responses"] = [_answer()]
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    first, second = calls
    assert first["headers"]["X-Fx-Idempotency-Key"] == second["headers"]["X-Fx-Idempotency-Key"]
    assert first["content"] == second["content"]
    assert json.loads(first["content"])["input"]["channelId"] == chat["new"]


# -- a trigger that names a channel ----------------------------------------------
@pytest.mark.parametrize("named_as", ["channel.id", "channelId"], ids=["message received", "conversation opened"])
def test_a_trigger_that_names_a_channel_keeps_it_after_a_send(session_factory, chat, host_stream, named_as):
    calls, state = host_stream
    state["responses"] = [_answer(), _json_reply({"result": {}})]
    doc = _doc("omnichannel.message_received", _send(chat), *_steps(chat))
    run_id = _pending_run(session_factory, chat, doc, **{named_as: chat["old"]})
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"], "update_field": chat["old"]}


@pytest.mark.parametrize("written", [True, False], ids=["written to", "not written to"])
def test_another_contact_than_the_triggers(session_factory, chat, host_stream, written):
    """The trigger's channel is not theirs: only the run's own message names one."""
    calls, state = host_stream
    someone = _seed_open_contact(session_factory, chat["ws"], phone="+60129999999")
    _message(session_factory, chat, chat["old"], _now() - HOUR, contact=someone)
    state["responses"] = [_answer()]
    assign = _action("assign", "omnichannel.assign_to", mode="user", staffId="user_a", contactId=someone)
    steps = [_send(chat, contactId=someone), assign] if written else [assign]
    doc = _doc("omnichannel.message_received", *steps)
    run_id = _pending_run(session_factory, chat, doc, **{"channel.id": chat["old"]})
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["new"] if written else None}


# -- a question of the run -------------------------------------------------------
@pytest.mark.parametrize("answered_on", ["new", "old"])
def test_a_saved_answer_and_the_next_step_name_the_channel_of_the_answer(
    session_factory, chat, host_stream, answered_on
):
    calls, state = host_stream
    doc = _doc(TAG, _send(chat), _ask(chat, saveFieldKey=KEY), _steps(chat)[0], serialized=True)
    doc["edges"][2]["sourcePort"] = "answer"
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    state["responses"] = [_json_reply({"result": {}}), _answer()]
    _reply(session_factory, chat[answered_on])
    assert _status(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"update_field": chat[answered_on], "assign_staff": chat[answered_on]}


def test_a_question_the_run_sent_counts_when_nobody_answers(session_factory, chat, host_stream):
    calls, state = host_stream
    ask = _ask(chat, mode="template", templateId=chat["template"], channelId=chat["new"])
    doc = _doc(TAG, ask, _steps(chat)[0], serialized=True)
    doc["edges"][1]["sourcePort"] = "timeout"
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    state["responses"] = [_answer()]
    _sweep(session_factory)
    assert _status(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["new"]}


def test_asking_again_counts_as_a_send(session_factory, chat, host_stream):
    """Asked on NEW, a wrong reply on OLD, asked again on OLD, then silence."""
    calls, state = host_stream
    ask = _ask(chat, mode="template", templateId=chat["template"], channelId=chat["new"],
               answerType="number", retryLimit="1")
    doc = _doc(TAG, ask, _steps(chat)[0], serialized=True)
    doc["edges"][1]["sourcePort"] = "timeout"
    run_id = _pending_run(session_factory, chat, doc)
    assert _work(session_factory, run_id) == (RUN_WAITING, None)
    _reply(session_factory, chat["old"], text="many")
    db = session_factory()
    last = db.query(ConversationMessage).order_by(ConversationMessage.created_at.desc()).first()
    assert (last.sender_type, last.channel_id) == ("AGENT", chat["old"])
    db.close()
    state["responses"] = [_answer()]
    _sweep(session_factory)
    assert _status(session_factory, run_id) == (RUN_SUCCESS, None)
    assert _channels(calls) == {"assign_staff": chat["old"]}


# -- Call Host App ---------------------------------------------------------------
def _input(key, **extra):
    return {"key": key, "label": key, "type": "text", "required": False, **extra}


def _lead(*inputs):
    return {"key": "create_lead", "label": "Create lead", "inputs": [_input("name"), *inputs], "outputs": []}


def _call(*rows):
    return _action("lead", "omnichannel.host_call", action="create_lead",
                   inputs=[{"key": "name", "value": "Sam"}, *rows])


def _create_lead(client, session_factory, chat, state, inputs, rows=(), before=(), **event):
    _register(client, chat["hdr"], *_declared(), UPDATE, READ_CONTACT, _lead(*inputs))
    state["responses"] = [_json_reply({"result": {}})]
    run_id = _pending_run(session_factory, chat, _doc(TAG, *before, _call(*rows)), **event)
    assert _work(session_factory, run_id) == (RUN_SUCCESS, None)


@pytest.mark.parametrize("rows", [[], [{"key": "channelId", "value": " "}]], ids=["absent", "blank"])
def test_an_empty_declared_channel_is_filled(client, session_factory, chat, host_stream, rows):
    calls, state = host_stream
    _create_lead(client, session_factory, chat, state, [_input("channelId")], rows)
    assert _inputs(calls)["create_lead"] == {"name": "Sam", "channelId": chat["old"]}


def test_a_filled_channel_follows_the_runs_own_message(client, session_factory, chat, host_stream):
    calls, state = host_stream
    _create_lead(client, session_factory, chat, state, [_input("channelId")], before=[_send(chat)])
    assert _channels(calls) == {"create_lead": chat["new"]}


def test_a_filled_channel_is_the_triggers_when_it_names_one(client, session_factory, chat, host_stream):
    calls, state = host_stream
    _create_lead(client, session_factory, chat, state, [_input("channelId")], **{"channel.id": chat["new"]})
    assert _channels(calls) == {"create_lead": chat["new"]}


def test_the_channel_is_of_the_contact_the_author_names(client, session_factory, chat, host_stream):
    calls, state = host_stream
    someone = _seed_open_contact(session_factory, chat["ws"], phone="+60129999999")
    _message(session_factory, chat, chat["new"], _now() - HOUR, contact=someone)
    _create_lead(client, session_factory, chat, state, [_input("contactId"), _input("channelId")],
                 [{"key": "contactId", "value": someone}])
    assert _channels(calls) == {"create_lead": chat["new"]}


@pytest.mark.parametrize(
    "value,sent", [("my-own", "my-own"), ("{{ trigger.nothing }}", None)], ids=["text", "a value that came out empty"]
)
def test_the_authors_own_channel_wins(client, session_factory, chat, host_stream, value, sent):
    calls, state = host_stream
    _create_lead(client, session_factory, chat, state, [_input("channelId")], [{"key": "channelId", "value": value}])
    assert _channels(calls) == {"create_lead": sent}


@pytest.mark.parametrize(
    "inputs", [[], [_input("channelId", type="number")]], ids=["not declared", "not a text"]
)
def test_an_action_without_a_channel_input_gets_nothing(client, session_factory, chat, host_stream, inputs):
    calls, state = host_stream
    _create_lead(client, session_factory, chat, state, inputs)
    assert _inputs(calls)["create_lead"] == {"name": "Sam"}


def test_a_contact_without_a_message_fills_nothing(client, session_factory, chat, host_stream):
    calls, state = host_stream
    someone = _seed_open_contact(session_factory, chat["ws"], phone="+60129999999")
    _create_lead(client, session_factory, chat, state, [_input("channelId")], **{"contact.id": someone})
    assert _inputs(calls)["create_lead"] == {"name": "Sam"}
