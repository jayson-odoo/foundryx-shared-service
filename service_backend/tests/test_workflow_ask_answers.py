"""ecohub-nextjs #1485 - Ask a question: an Invalid path, saved answers, more
answer types, number limits and short timeouts."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import NODE_FAILED, NODE_SKIPPED, RUN_FAILED, RUN_SUCCESS, RUN_WAITING
from modules.omnichannel.models import (
    Contact,
    ContactField,
    ContactTag,
    ContactTagLink,
    ConversationMessage,
    WorkflowWait,
)
from modules.omnichannel.services import workflow_waits as waits
from tests.test_omnichannel_workflow_waits import (
    ASK_CONFIG,
    _ask_doc,
    _inbound,
    _park_via_inbound,
    _run_of,
)


def _config(**extra):
    return {**ASK_CONFIG, "retryLimit": "0", **extra}


def _doc(config=None, *, invalid=False, failed=False):
    doc = _ask_doc(config or _config())
    for port, on in (("invalid", invalid), ("failed", failed)):
        if on:
            doc["nodes"].append(
                {
                    "id": port,
                    "kind": "action",
                    "type": "omnichannel.add_comment",
                    "config": {
                        "name": f"{port} note",
                        "contactId": "{{ trigger.contact.id }}",
                        "body": port + " {{ nodes.ask_1.reason }}{{ nodes.ask_1.error }}",
                    },
                }
            )
            doc["edges"].append(
                {"id": f"e_{port}", "source": "ask_1", "target": port, "sourcePort": port}
            )
    return doc


def _reply(session_factory, channel_id, text, wamid="wamid.s4-2"):
    _inbound(session_factory, channel_id, wamid=wamid, phone="60111222333", text=text)


def _comments(db, contact_id):
    """The bodies the graph's note steps wrote."""
    return [
        m.body
        for m in db.query(ConversationMessage)
        .filter(ConversationMessage.contact_id == contact_id)
        .all()
        if (m.body or "").startswith(("invalid ", "failed ", "No answer", "Saved "))
    ]


def _nodes(run):
    return {n.node_id: n for n in run.nodes}


# ── the Invalid path ────────────────────────────────────────────────────────


def test_the_last_wrong_answer_takes_invalid_when_wired(session_factory):
    wf_id, contact_id, channel_id = _park_via_inbound(session_factory, doc=_doc(invalid=True))
    _reply(session_factory, channel_id, "banana")
    db = session_factory()
    run = _run_of(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    out = _nodes(run)["ask_1"].output_json
    assert (out["reason"], out["timedOut"]) == ("invalid", False)
    assert _comments(db, contact_id) == ["invalid invalid"]
    assert _nodes(run)["gaveup"].status == NODE_SKIPPED
    db.close()


def test_without_an_invalid_path_the_last_wrong_answer_takes_timeout(session_factory):
    wf_id, contact_id, channel_id = _park_via_inbound(session_factory, doc=_doc())
    _reply(session_factory, channel_id, "banana")
    db = session_factory()
    run = _run_of(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    out = _nodes(run)["ask_1"].output_json
    assert (out["reason"], out["timedOut"]) == ("invalid", True)
    assert _comments(db, contact_id) == ["No answer (invalid)"]
    db.close()


def test_silence_takes_timeout_even_with_an_invalid_path(session_factory):
    wf_id, contact_id, _ = _park_via_inbound(session_factory, doc=_doc(invalid=True))
    db = session_factory()
    waits.sweep_due_waits(db, now=datetime.now(timezone.utc) + timedelta(hours=2))
    assert _comments(db, contact_id) == ["No answer (timeout)"]
    db.close()


# ── saved answers ───────────────────────────────────────────────────────────


def _field_and_tag(session_factory, field_type="text"):
    from tests.test_omnichannel_api_gateway import _default_workspace_id

    workspace_id = _default_workspace_id(session_factory)
    db = session_factory()
    db.add(
        ContactField(
            tenant_id=DEFAULT_TENANT_ID, workspace_id=workspace_id, key="plan",
            label="Plan", type=field_type, sort_order=1,
        )
    )
    tag = ContactTag(tenant_id=DEFAULT_TENANT_ID, workspace_id=workspace_id, name="Asked")
    db.add(tag)
    db.commit()
    tag_id = tag.id
    db.close()
    return tag_id


def test_a_valid_answer_is_saved_before_the_next_step(session_factory):
    tag_id = _field_and_tag(session_factory)
    config = _config(saveFieldKey="plan", saveTagId=tag_id)
    doc = _doc(config)
    answered = next(n for n in doc["nodes"] if n["id"] == "answered")
    answered["config"]["body"] = "Saved {{ nodes.ask_1.answer }}"
    wf_id, contact_id, channel_id = _park_via_inbound(session_factory, doc=doc)
    _reply(session_factory, channel_id, "2")
    db = session_factory()
    run = _run_of(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    contact = db.query(Contact).filter(Contact.id == contact_id).one()
    assert contact.custom_fields_json["plan"] == "Pro"
    assert [t.tag_id for t in db.query(ContactTagLink).filter(ContactTagLink.contact_id == contact_id)] == [tag_id]
    assert _comments(db, contact_id) == ["Saved Pro"]
    db.close()


def test_the_answer_is_saved_as_text_never_as_a_template(session_factory):
    _field_and_tag(session_factory)
    wf_id, contact_id, channel_id = _park_via_inbound(
        session_factory, doc=_doc(_config(answerType="text", saveFieldKey="plan"))
    )
    _reply(session_factory, channel_id, "{{ trigger.contact.id }}")
    db = session_factory()
    contact = db.query(Contact).filter(Contact.id == contact_id).one()
    assert contact.custom_fields_json["plan"] == "{{ trigger.contact.id }}"
    db.close()


@pytest.mark.parametrize("failed_wired", [True, False])
def test_an_answer_that_cannot_be_saved_fails_the_step(session_factory, failed_wired):
    _field_and_tag(session_factory, field_type="number")
    config = _config(answerType="text", saveFieldKey="plan")
    wf_id, contact_id, channel_id = _park_via_inbound(
        session_factory, doc=_doc(config, failed=failed_wired)
    )
    _reply(session_factory, channel_id, "not a number")
    db = session_factory()
    run = _run_of(db, wf_id)
    assert _nodes(run)["ask_1"].status == NODE_FAILED
    assert _nodes(run)["ask_1"].error
    assert db.query(WorkflowWait).count() == 0
    if failed_wired:
        assert run.status == RUN_SUCCESS, run.error
        assert _comments(db, contact_id)[0].startswith("failed ")
    else:
        assert run.status == RUN_FAILED
        assert run.error.startswith("Node failed: ")
        assert _comments(db, contact_id) == []
    db.close()


# ── answer types and limits ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "answer_type,text,answer",
    [
        ("date", "2027-01-05", "2027-01-05"),
        ("date", "5/1/2027", "2027-01-05"),
        ("date", "5 January 2027", "2027-01-05"),
        ("link", "https://example.com/a?b=1", "https://example.com/a?b=1"),
        ("link", "www.example.com", "https://www.example.com"),
        ("rating", "4", 4),
        ("location", "3.139, 101.6869", "3.139,101.6869"),
        ("location", "https://maps.app.goo.gl/abc123", "https://maps.app.goo.gl/abc123"),
    ],
)
def test_a_correct_answer_is_accepted(answer_type, text, answer):
    ok, out = waits.validate_answer({"answerType": answer_type}, text)
    assert ok, (answer_type, text)
    assert out["answer"] == answer


@pytest.mark.parametrize(
    "answer_type,text",
    [
        ("date", "31/02/2027"),
        ("date", "tomorrow"),
        ("link", "example"),
        ("link", "1.5"),
        ("link", "see https://example.com"),
        ("link", "javascript:alert(1)"),
        ("rating", "0"),
        ("rating", "6"),
        ("rating", "good"),
        ("location", "near the park"),
        ("location", "95, 200"),
        ("number", "nan"),
    ],
)
def test_a_wrong_answer_is_refused(answer_type, text):
    assert waits.validate_answer({"answerType": answer_type}, text) == (False, {})


@pytest.mark.parametrize("text,ok", [("1", False), ("2", True), ("9", True), ("10", False)])
def test_number_limits(text, ok):
    spec = {"answerType": "number", "minValue": 2.0, "maxValue": 9.0}
    assert waits.validate_answer(spec, text)[0] is ok


def test_a_number_outside_the_limits_is_asked_again(session_factory):
    config = _config(answerType="number", minValue="2", maxValue="9", retryLimit="1", retryMessage="2 to 9")
    wf_id, contact_id, channel_id = _park_via_inbound(session_factory, doc=_doc(config))
    _reply(session_factory, channel_id, "40")
    db = session_factory()
    assert _run_of(db, wf_id).status == RUN_WAITING
    assert "2 to 9" in [
        m.body for m in db.query(ConversationMessage).filter(ConversationMessage.sender_type == "AGENT")
    ]
    db.close()


def test_a_shared_whatsapp_location_is_accepted(session_factory):
    wf_id, contact_id, channel_id = _park_via_inbound(
        session_factory, doc=_doc(_config(answerType="location"))
    )
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {
            "metadata": {"phone_number_id": "pn-test"},
            "contacts": [{"wa_id": "60111222333", "profile": {"name": "A"}}],
            "messages": [{
                "from": "60111222333", "id": "wamid.loc", "timestamp": "1700000000",
                "type": "location", "location": {"latitude": 3.139, "longitude": 101.6869},
            }],
        }}]}],
    }
    from tests.test_omnichannel_webhooks import _process

    _process(session_factory, channel_id, payload)
    db = session_factory()
    run = _run_of(db, wf_id)
    assert run.status == RUN_SUCCESS, run.error
    assert _nodes(run)["ask_1"].output_json["answer"] == "3.139,101.6869"
    db.close()


# ── seconds ─────────────────────────────────────────────────────────────────


def test_a_timeout_in_seconds_gets_its_own_timer(session_factory, monkeypatch):
    timers = []
    monkeypatch.setattr(waits, "schedule_wait_deadline", lambda *a: timers.append(a))
    wf_id, contact_id, _ = _park_via_inbound(
        session_factory, doc=_doc(_config(timeoutValue="30", timeoutUnit="seconds"))
    )
    db = session_factory()
    wait = db.query(WorkflowWait).one()
    assert timers == [(wait.id, DEFAULT_TENANT_ID, wait.deadline_at)]
    due = wait.deadline_at + timedelta(seconds=1)
    assert waits.sweep_due_waits(db, now=due - timedelta(seconds=5), only=(wait.id, DEFAULT_TENANT_ID))["resumed"] == 0
    assert waits.sweep_due_waits(db, now=due, only=(wait.id, "another-tenant"))["resumed"] == 0
    assert waits.sweep_due_waits(db, now=due, only=(wait.id, DEFAULT_TENANT_ID))["resumed"] == 1
    assert _comments(db, contact_id) == ["No answer (timeout)"]
    db.close()


def test_a_timeout_under_thirty_seconds_is_refused(session_factory):
    wf_id, _, _ = _park_via_inbound(
        session_factory, doc=_doc(_config(timeoutValue="10", timeoutUnit="seconds"))
    )
    db = session_factory()
    run = _run_of(db, wf_id)
    assert run.status == RUN_FAILED
    assert "at least 30 seconds" in run.error
    assert db.query(WorkflowWait).count() == 0
    db.close()


def test_the_own_timer_is_only_for_short_waits(monkeypatch):
    from app.config import settings
    from app.workflow_engine import worker

    queued = []
    monkeypatch.setattr(settings, "celery_task_always_eager", False)
    monkeypatch.setattr(
        worker.omnichannel_wait_deadline_task, "apply_async", lambda **kw: queued.append(kw)
    )
    now = datetime.now(timezone.utc)
    waits.schedule_wait_deadline("w1", "t1", now + timedelta(seconds=30))
    waits.schedule_wait_deadline("w2", "t1", now + timedelta(days=2))
    assert [q["args"] for q in queued] == [["w1", "t1"]]
    assert queued[0]["eta"] >= now + timedelta(seconds=30)
