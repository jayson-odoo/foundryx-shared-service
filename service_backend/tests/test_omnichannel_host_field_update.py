"""`omnichannel.update_field` with a host key (`ecohub:...`) sends a signed
`host.action` call to the workspace's registered endpoint and fails the run with
the host's message.

Source: the captain's pick that Update contact field writes EcoHub's own fields
(ECN-626 card update-field-source); the payload is agreed with ECN-628.
"""
import hashlib
import hmac
import json

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.omnichannel.models import Contact
from modules.omnichannel.services.webhook_service import WebhookService
from modules.omnichannel.services.workflow_actions import ActionError, omnichannel_update_field
from tests.test_http_workflow_action import _FakeStream
from tests.test_omnichannel_conversations import _seed_thread
from tests.test_omnichannel_workflow_parity_actions import _add_field, _default_workspace

HOST_URL = "https://ecohub.example.com/hooks/shared-service"
KEY = "ecohub:lead.budget"


@pytest.fixture
def stream(monkeypatch):
    import app.workflow_engine.actions.http_actions as http_actions
    import modules.omnichannel.services.host_field_update as hfu

    calls, state = [], {"reply": None}
    monkeypatch.setattr(hfu, "assert_deliverable", lambda url: None)

    def fake_stream(_client, method, url, *, headers=None, content=None):
        calls.append({"method": method, "url": url, "headers": dict(headers or {}), "content": content})
        return state["reply"]

    monkeypatch.setattr(http_actions.httpx.Client, "stream", fake_stream)
    return calls, state


def _reply(payload, status=200):
    return _FakeStream(status_code=status, headers={"content-type": "application/json"}, body=json.dumps(payload).encode())


def _setup(session_factory, events=("host.action",)):
    cid = _seed_thread(session_factory, messages=[])
    db = session_factory()
    ws = _default_workspace(db)
    _, secret = WebhookService(db).create_for_workspace(
        DEFAULT_TENANT_ID, ws.id, "EcoHub", HOST_URL, list(events), None
    )
    return db, cid, secret


CTX = {"_workflow.runId": "run-1", "_workflow.nodeId": "n7", "trigger.conversationId": "conv-9", "trigger.contact.name": "Sarah"}


def test_host_key_sends_signed_call_and_waits_for_answer(session_factory, stream):
    calls, state = stream
    state["reply"] = _reply({"ok": True})
    db, cid, secret = _setup(session_factory)
    try:
        out = omnichannel_update_field(
            db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "Budget of {{ trigger.contact.name }}"}, dict(CTX)
        )
        assert out == {"fieldKey": KEY, "value": "Budget of Sarah"}
        assert len(calls) == 1 and calls[0]["method"] == "POST" and calls[0]["url"] == HOST_URL
        body = calls[0]["content"]
        envelope = json.loads(body)
        assert envelope["type"] == "host.action"
        assert envelope["data"] == {
            "action": "update_field",
            "contactId": cid,
            "conversationId": "conv-9",
            "fieldKey": KEY,
            "value": "Budget of Sarah",
            "clear": False,
            "runId": "run-1",
        }
        h = calls[0]["headers"]
        want = "sha256=" + hmac.new(secret.encode(), f"{h['X-Fx-Timestamp']}.".encode() + body, hashlib.sha256).hexdigest()
        assert h["X-Fx-Signature"] == want
        assert h["X-Fx-Event-Id"] == "run-1:n7"
        assert h["X-Fx-Event-Type"] == "host.action"
    finally:
        db.close()


def test_clear_sends_null_value(session_factory, stream):
    calls, state = stream
    state["reply"] = _reply({"ok": True})
    db, cid, _ = _setup(session_factory)
    try:
        out = omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "x", "clear": True}, dict(CTX))
        assert out["value"] is None
        data = json.loads(calls[0]["content"])["data"]
        assert data["clear"] is True and data["value"] is None
    finally:
        db.close()


def test_host_refusal_fails_the_run_with_the_hosts_message(session_factory, stream):
    _, state = stream
    state["reply"] = _reply({"ok": False, "message": "Lead budget must be a number."}, status=422)
    db, cid, _ = _setup(session_factory)
    try:
        with pytest.raises(ActionError, match=r"^Lead budget must be a number\.$"):
            omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "abc"}, dict(CTX))
    finally:
        db.close()


def test_host_error_without_message_fails_with_generic_text(session_factory, stream):
    _, state = stream
    state["reply"] = _FakeStream(status_code=500, headers={"content-type": "text/html"}, body=b"<h1>oops</h1>")
    db, cid, _ = _setup(session_factory)
    try:
        with pytest.raises(ActionError, match="host app could not update"):
            omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "1"}, dict(CTX))
    finally:
        db.close()


def test_no_subscribed_endpoint_fails_and_sends_nothing(session_factory, stream):
    calls, _ = stream
    db, cid, _ = _setup(session_factory, events=("message.inbound",))
    try:
        with pytest.raises(ActionError, match="No host app is registered"):
            omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "1"}, dict(CTX))
        assert calls == []
    finally:
        db.close()


def test_test_run_skips_the_call(session_factory, stream):
    calls, _ = stream
    db, cid, _ = _setup(session_factory)
    try:
        omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": KEY, "value": "1"}, {"_workflow.isTest": True})
        assert calls == []
    finally:
        db.close()


def test_workspace_field_key_is_still_written_locally(session_factory, stream):
    calls, _ = stream
    cid = _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        key = _add_field(db, _default_workspace(db).id, key="budget", ftype="number")
        db.commit()
        omnichannel_update_field(db, DEFAULT_TENANT_ID, {"contactId": cid, "fieldKey": key, "value": "42"}, {})
        assert db.query(Contact).filter(Contact.id == cid).first().custom_fields_json["budget"] == 42
        assert calls == []
    finally:
        db.close()
