"""ecohub-nextjs #1478 - Send message, Ask a question and HTTP request have a
Failed path. With nothing connected to it the run fails as before; a graph
published before the change behaves the same."""
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.models.workflow import (
    NODE_FAILED,
    NODE_SKIPPED,
    NODE_SUCCESS,
    RUN_FAILED,
    RUN_SUCCESS,
)
from modules.omnichannel.models import Contact, ConversationMessage, WorkflowWait
from tests.test_http_workflow_action import _execute, _FakeStream, fake_http  # noqa: F401
from tests.test_omnichannel_conversations import _seed_thread


def _contact_id(session_factory, *, window_open: bool) -> str:
    _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        contact = db.query(Contact).filter(Contact.phone == "+60123456789").one()
        hours = 20 if window_open else -2
        contact.csw_expires_at = datetime.now(timezone.utc) + timedelta(hours=hours)
        db.commit()
        return contact.id
    finally:
        db.close()


def _doc(step_type, config, *, ports=("out", "failed")):
    """trigger -> step -> one comment per port."""
    nodes = [
        {"id": "trigger", "kind": "trigger", "type": "manual", "config": {}, "position": {}},
        {"id": "step", "kind": "action", "type": step_type, "config": config, "position": {}},
    ]
    edges = [{"id": "e0", "source": "trigger", "target": "step"}]
    for port in ports:
        nodes.append(
            {
                "id": f"on_{port}",
                "kind": "action",
                "type": "omnichannel.add_comment",
                "config": {
                    "contactId": config.get("contactId") or "{{ trigger.input.contactId }}",
                    "body": f"{port}: {{{{ nodes.step.error }}}}{{{{ nodes.step.statusCode }}}}",
                },
                "position": {},
            }
        )
        edges.append({"id": f"e_{port}", "source": "step", "target": f"on_{port}", "sourcePort": port})
    return {"schemaVersion": 2, "nodes": nodes, "edges": edges}


def _send_doc(contact_id, **kwargs):
    return _doc(
        "omnichannel.send_message",
        {"contactId": contact_id, "mode": "text", "message": "Hello"},
        **kwargs,
    )


def _notes(db, contact_id):
    rows = db.query(ConversationMessage).filter(
        ConversationMessage.contact_id == contact_id,
        ConversationMessage.sender_type == "SYSTEM",
    )
    return [row.body for row in rows]


def _sent(db, contact_id):
    return (
        db.query(ConversationMessage)
        .filter(
            ConversationMessage.contact_id == contact_id,
            ConversationMessage.sender_type == "AGENT",
        )
        .count()
    )


def test_send_after_the_window_takes_the_failed_path_with_the_reason(session_factory):
    contact_id = _contact_id(session_factory, window_open=False)
    db = session_factory()
    run, nodes = _execute(db, _send_doc(contact_id))

    assert run.status == RUN_SUCCESS and run.error is None
    assert nodes["step"].status == NODE_FAILED
    assert nodes["step"].error
    assert nodes["step"].output_json == {"failed": True, "error": nodes["step"].error}
    assert nodes["on_failed"].status == NODE_SUCCESS
    assert nodes["on_out"].status == NODE_SKIPPED
    assert _notes(db, contact_id) == [f"failed: {nodes['step'].error}"]
    # Never repeated: nothing was sent and the step ran once.
    assert _sent(db, contact_id) == 0


def test_send_with_nothing_on_failed_fails_the_run_as_before(session_factory):
    contact_id = _contact_id(session_factory, window_open=False)
    db = session_factory()
    run, nodes = _execute(db, _send_doc(contact_id, ports=("out",)))

    assert run.status == RUN_FAILED
    assert run.error == f"Node failed: {nodes['step'].error}"
    assert nodes["step"].status == NODE_FAILED
    assert nodes["step"].output_json is None
    assert nodes["on_out"].status == NODE_SKIPPED


def test_a_successful_send_keeps_the_out_path_and_skips_failed(session_factory):
    contact_id = _contact_id(session_factory, window_open=True)
    db = session_factory()
    run, nodes = _execute(db, _send_doc(contact_id))

    assert run.status == RUN_SUCCESS
    assert nodes["step"].status == NODE_SUCCESS
    assert nodes["on_out"].status == NODE_SUCCESS
    assert nodes["on_failed"].status == NODE_SKIPPED
    assert _sent(db, contact_id) == 1


def test_a_refused_question_takes_failed_and_leaves_no_wait(session_factory):
    contact_id = _contact_id(session_factory, window_open=False)
    doc = _doc(
        "omnichannel.ask_question",
        {
            "contactId": contact_id, "mode": "text", "message": "Which plan?",
            "answerType": "text", "timeoutValue": "1", "timeoutUnit": "hours",
        },
        ports=("answer", "timeout", "failed"),
    )
    db = session_factory()
    run, nodes = _execute(db, doc)

    assert run.status == RUN_SUCCESS
    assert nodes["step"].status == NODE_FAILED
    assert nodes["on_failed"].status == NODE_SUCCESS
    assert nodes["on_answer"].status == NODE_SKIPPED
    assert nodes["on_timeout"].status == NODE_SKIPPED
    assert db.query(WorkflowWait).count() == 0


@pytest.mark.parametrize("answer", ["404", "timeout"])
def test_http_refusals_take_the_failed_path(session_factory, fake_http, answer):  # noqa: F811
    calls, state = fake_http
    if answer == "404":
        state["responses"] = [
            _FakeStream(status_code=404, headers={"content-type": "text/plain"}, body=b"gone")
        ]
    else:
        state["raise"] = httpx.ReadTimeout("timed out")
    contact_id = _contact_id(session_factory, window_open=True)
    doc = _doc("http.request", {"method": "GET", "url": "https://api.example.com/x"})
    for node in doc["nodes"]:
        if node["type"] == "omnichannel.add_comment":
            node["config"]["contactId"] = contact_id
    db = session_factory()
    run, nodes = _execute(db, doc)

    assert run.status == RUN_SUCCESS
    assert nodes["step"].status == NODE_FAILED
    assert nodes["on_failed"].status == NODE_SUCCESS
    assert nodes["on_out"].status == NODE_SKIPPED
    output = nodes["step"].output_json
    assert output["failed"] is True and output["error"]
    if answer == "404":
        assert output["statusCode"] == 404 and output["body"] == "gone"
        assert _notes(db, contact_id)[0].endswith("404")
    else:
        assert "statusCode" not in output
    assert len(calls) == 1  # never repeated on its own


def test_http_with_nothing_on_failed_fails_the_run_as_before(session_factory, fake_http):  # noqa: F811
    _, state = fake_http
    state["responses"] = [_FakeStream(status_code=404, headers={"content-type": "text/plain"})]
    doc = _doc("http.request", {"method": "GET", "url": "https://api.example.com/x"}, ports=())
    db = session_factory()
    run, nodes = _execute(db, doc)

    assert run.status == RUN_FAILED
    assert run.error == "Node failed: Request returned status 404."
    assert nodes["step"].output_json is None


def test_a_step_without_a_failed_path_ignores_an_edge_named_failed(session_factory):
    """Only the three listed steps branch on failure."""
    contact_id = _contact_id(session_factory, window_open=True)
    doc = _doc(
        "omnichannel.add_comment",
        {"contactId": contact_id, "body": ""},
        ports=("failed",),
    )
    db = session_factory()
    run, nodes = _execute(db, doc)

    assert run.status == RUN_FAILED
    assert nodes["on_failed"].status == NODE_SKIPPED
