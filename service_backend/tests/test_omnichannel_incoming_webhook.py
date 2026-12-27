"""ecohub-nextjs #1483: a signed request from another system starts an automation."""
import hashlib
import hmac
import json
import time

import pytest

from app.models.integration_activity import IntegrationActivity
from app.models.workflow import WorkflowRun
from modules.omnichannel.models import Contact, ConversationMessage, IncomingWebhook
from modules.omnichannel.services import incoming_webhooks, key_limits
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
PHONE = "60111999000"


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-hook")
    _, hdr = _key(client, ws, "production")
    _process(session_factory, channel, _wa_payload(wamid="wamid.h0", from_=PHONE, text="hi"))
    db = session_factory()
    contact = db.query(Contact).filter(Contact.workspace_id == ws, Contact.phone.contains(PHONE)).one().id
    db.close()
    return {"ws": ws, "hdr": hdr, "contact": contact}


def _automation(client, world, config=None, publish=True):
    trigger = {
        "contactBy": "phone",
        "contactPath": "customer.phone",
        "inputs": [{"key": "field1", "label": "Product", "path": "items.0.name"}],
        **(config or {}),
    }
    doc = {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": "omnichannel.incoming_webhook",
             "config": trigger, "position": {"x": 0, "y": 0}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}",
                        "body": "wants {{ trigger.input.field1 }}"},
             "position": {"x": 0, "y": 160}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "note"}],
    }
    created = _create(client, world["hdr"], name="From the website", draftDefinition=doc)
    assert created.status_code == 201, created.text
    wf_id = created.json()["id"]
    if publish:
        res = client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"])
        assert res.status_code == 200, res.text
        client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=world["hdr"])
    return wf_id


def _secret(client, world, wf_id):
    res = client.post(f"{BASE}/workflows/{wf_id}/incoming-webhook/secret", headers=world["hdr"])
    assert res.status_code == 200, res.text
    body = res.json()
    return body["url"].split("/api/v1/omnichannel")[1], body["secret"]


def _post(client, path, secret, body=None, *, event_id="ev-1", at=None, raw=None, sign=True):
    if raw is None:
        payload = body if body is not None else {
            "customer": {"phone": f"+{PHONE}"}, "items": [{"name": "Sofa"}]
        }
        raw = json.dumps(payload).encode()
    stamp = str(int(at if at is not None else time.time()))
    headers = {"Content-Type": "application/json", "X-Fx-Timestamp": stamp, "X-Fx-Event-Id": event_id}
    if sign:
        digest = hmac.new(secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        headers["X-Fx-Signature"] = f"sha256={digest}"
    return client.post(f"{BASE}{path}", content=raw, headers=headers)


def _runs(session_factory, wf_id):
    db = session_factory()
    count = db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf_id).count()
    db.close()
    return count


def _last(client, world, wf_id):
    return client.get(f"{BASE}/workflows/{wf_id}/incoming-webhook", headers=world["hdr"]).json()


def test_a_signed_request_starts_one_run_that_uses_the_json(client, session_factory, world):
    wf = _automation(client, world)
    assert _last(client, world, wf) == {"url": None, "secretSet": False, "lastRequest": None}
    path, secret = _secret(client, world, wf)
    res = _post(client, path, secret)
    assert res.status_code == 202 and res.json() == {"accepted": True, "duplicate": False}, res.text
    assert _post(client, path, secret).json() == {"accepted": True, "duplicate": True}
    assert _runs(session_factory, wf) == 1
    db = session_factory()
    bodies = [m.body for m in db.query(ConversationMessage).filter(
        ConversationMessage.contact_id == world["contact"])]
    stored = db.query(IncomingWebhook).one().secret_encrypted
    db.close()
    assert "wants Sofa" in bodies
    assert secret not in stored
    view = _last(client, world, wf)
    assert view["secretSet"] and view["lastRequest"]["outcome"] == "duplicate"
    assert secret not in json.dumps(view)


def test_every_refusal_before_the_signature_looks_the_same(client, session_factory, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    answers = [
        _post(client, path, secret, sign=False),
        _post(client, path, "whsec_wrong"),
        _post(client, path, secret, at=time.time() - 400),
        _post(client, path, secret, at=time.time() + 400),
        _post(client, "/hooks/unknown-address", secret),
    ]
    client.put(f"{BASE}/workflows/{wf}/active", json={"isActive": False}, headers=world["hdr"])
    answers.append(_post(client, path, secret))
    assert {(r.status_code, r.text) for r in answers} == {(answers[0].status_code, answers[0].text)}
    assert answers[0].status_code == 404
    assert _runs(session_factory, wf) == 0


def test_an_unknown_customer_is_refused_recorded_and_not_created(client, session_factory, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    db = session_factory()
    before = db.query(Contact).count()
    db.close()
    res = _post(client, path, secret, {"customer": {"phone": "+60100000000"}})
    assert res.status_code == 422 and res.json()["error"]["code"] == "contact_not_found"
    db = session_factory()
    assert db.query(Contact).count() == before
    db.close()
    assert _runs(session_factory, wf) == 0
    assert _last(client, world, wf)["lastRequest"]["outcome"] == "contact_not_found"


def test_the_request_cannot_reach_another_workspaces_customer(client, session_factory, world):
    wf = _automation(client, world, config={"contactBy": "contactId", "contactPath": "id"})
    path, secret = _secret(client, world, wf)
    other_ws = _new_workspace(session_factory, "Other hook")
    db = session_factory()
    mine = db.query(Contact).filter(Contact.id == world["contact"]).one()
    other = Contact(tenant_id=mine.tenant_id, workspace_id=other_ws, phone="+60122222222",
                    status_id=mine.status_id)
    db.add(other)
    db.commit()
    other_id = other.id
    db.close()
    res = _post(client, path, secret, {"id": other_id, "workspaceId": other_ws})
    assert res.status_code == 422
    assert _runs(session_factory, wf) == 0
    _, other_hdr = _key(client, other_ws, "other")
    assert client.get(f"{BASE}/workflows/{wf}/incoming-webhook", headers=other_hdr).status_code == 404
    assert client.post(f"{BASE}/workflows/{wf}/incoming-webhook/secret", headers=other_hdr).status_code == 404


def test_a_new_secret_stops_the_old_one_and_keeps_the_address(client, world):
    wf = _automation(client, world)
    path, old = _secret(client, world, wf)
    again, new = _secret(client, world, wf)
    assert again == path and new != old
    assert _post(client, path, old).status_code == 404
    assert _post(client, path, new).status_code == 202


def test_bad_bodies_and_limits(client, session_factory, world, monkeypatch):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    assert _post(client, path, secret, raw=b"[1,2]").status_code == 422
    assert _post(client, path, secret, event_id="").status_code == 422
    assert _post(client, path, secret, raw=b"x" * (64 * 1024 + 1)).status_code == 413
    assert _runs(session_factory, wf) == 0

    class Counter:
        count = incoming_webhooks.REQUESTS_PER_MINUTE

        def incr(self, key):
            self.count += 1
            return self.count

        def expire(self, key, seconds):
            return True

    monkeypatch.setattr(key_limits, "get_redis", lambda: Counter())
    refused = _post(client, path, secret)
    assert refused.status_code == 429 and refused.headers["Retry-After"] == "60"


def test_a_trigger_that_cannot_work_is_not_published(client, world):
    wf = _automation(client, world, config={"contactPath": "", "inputs": [{"key": "field1", "label": "A"}]},
                     publish=False)
    res = client.post(f"{BASE}/workflows/{wf}/publish", headers=world["hdr"])
    assert res.status_code == 422, res.text


def test_the_secret_and_the_signed_request_are_not_logged(client, session_factory, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    assert _post(client, path, secret).status_code == 202
    db = session_factory()
    rows = db.query(IntegrationActivity).all()
    logged = json.dumps([[r.operation, r.request_summary_json, r.response_summary_json] for r in rows], default=str)
    db.close()
    assert "incoming-webhook/secret" in logged, "control: the key's call is logged"
    assert secret not in logged and "x-fx-signature" not in logged


def test_odd_input_is_refused_without_an_error(client, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    assert _post(client, path, secret, raw=b'{"a": NaN}').status_code == 422
    assert _post(client, path, secret, raw=b'{"a": "\\ud800"}').status_code == 422
    assert _post(client, path, secret, {"customer": {"phone": "\x00"}}).status_code == 422
    stamp = client.post(f"{BASE}{path}", content=b"{}", headers={"X-Fx-Timestamp": b"\xb2"})
    assert stamp.status_code == 404
    assert client.post(f"{BASE}/hooks/%00", content=b"{}").status_code == 404


def test_erasing_the_contact_drops_the_stored_request(client, session_factory, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    assert _post(client, path, secret).status_code == 202
    assert _post(client, path, secret).json()["duplicate"] is True
    assert client.delete(f"{BASE}/contacts/{world['contact']}", headers=world["hdr"]).status_code == 200
    db = session_factory()
    assert db.query(IncomingWebhook).one().last_body_json is None
    db.close()


def test_a_path_part_that_is_not_a_plain_number_reads_nothing():
    """``"²".isdigit()`` is true and ``int("²")`` raises."""
    from modules.omnichannel.services.incoming_webhooks import value_at

    assert value_at({"a": ["x"]}, "a.0") == "x"
    assert value_at({"a": ["x"]}, "a.²") is None
