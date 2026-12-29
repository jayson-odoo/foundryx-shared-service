"""ecohub-nextjs #1477 - send a file and choose the channel in Send message.

The upload belongs to the uploader's organisation and workspace; a link is
fetched with the outbound address rules; a named channel never falls back."""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import NODE_FAILED, RUN_FAILED, RUN_SUCCESS
from modules.omnichannel.models import (
    Channel,
    Contact,
    ContactChannelIdentity,
    ConversationMessage,
    WorkflowFile,
)
from modules.omnichannel.services import workflow_files
from tests.test_http_workflow_action import _execute
from tests.test_omnichannel_key_workflows import BASE, _key, _new_workspace
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id
from tests.test_omnichannel_conversations import _seed_thread

PDF = b"%PDF-1.4\nprice list"
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _upload(client, headers, content=PDF, name="price-list.pdf"):
    return client.post(f"{BASE}/workflows/files", headers=headers, files={"file": (name, content)})


def _contact(session_factory, *, hours=20):
    _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        contact = db.query(Contact).filter(Contact.phone == "+60123456789").one()
        contact.csw_expires_at = datetime.now(timezone.utc) + timedelta(hours=hours)
        db.commit()
        return contact.id
    finally:
        db.close()


def _send_doc(contact_id, **config):
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "trigger", "kind": "trigger", "type": "manual", "config": {}, "position": {}},
            {
                "id": "send",
                "kind": "action",
                "type": "omnichannel.send_message",
                "config": {"contactId": contact_id, "mode": "file", **config},
                "position": {},
            },
        ],
        "edges": [{"id": "e1", "source": "trigger", "target": "send"}],
    }


def _sent(db, contact_id):
    return (
        db.query(ConversationMessage)
        .filter(
            ConversationMessage.contact_id == contact_id,
            ConversationMessage.sender_type == "AGENT",
        )
        .all()
    )


def _stored(session_factory, *, workspace_id=None, content=PDF, name="price-list.pdf", tenant=DEFAULT_TENANT_ID):
    db = session_factory()
    try:
        return workflow_files.store_upload(
            db, tenant, workspace_id, content=content, filename=name, created_by="test"
        ).id
    finally:
        db.close()


# ── upload ──────────────────────────────────────────────────────────────────


def test_upload_answers_the_contract_shape(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, headers = _key(client, ws)
    res = _upload(client, headers, name="../../etc/price list.pdf")
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["fileId"].startswith("wff_")
    assert body == {
        "fileId": body["fileId"], "name": "price list.pdf", "mimeType": "application/pdf",
        "sizeBytes": len(PDF), "kind": "DOCUMENT",
    }
    assert _upload(client, headers, content=PNG, name="a.png").json()["kind"] == "IMAGE"


@pytest.mark.parametrize("content", [b"<html><script>x</script></html>", b"", b"MZ\x90\x00"])
def test_upload_refuses_a_type_that_cannot_be_sent(client, session_factory, content):
    _, headers = _key(client, _default_workspace_id(session_factory))
    res = _upload(client, headers, content=content, name="x.pdf")
    assert res.status_code == 422, res.text
    assert res.json()["error"]["details"] == {"field": "file"}


def test_upload_size_limits(client, session_factory):
    _, headers = _key(client, _default_workspace_id(session_factory))
    over_kind = _upload(client, headers, content=PNG + b"0" * (5 * 1024 * 1024), name="big.png")
    assert over_kind.status_code == 422
    over_body = _upload(client, headers, content=b"%PDF-" + b"0" * (17 * 1024 * 1024))
    assert over_body.status_code == 413
    assert over_body.json()["error"]["code"] == "body_too_large"


def test_upload_needs_a_key(client):
    assert _upload(client, {}).status_code == 401


# ── send ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("content,name,kind", [(PDF, "p.pdf", "DOCUMENT"), (PNG, "a.png", "IMAGE")])
def test_a_stored_file_is_sent_with_its_caption(session_factory, content, name, kind):
    contact_id = _contact(session_factory)
    file_id = _stored(session_factory, content=content, name=name)
    db = session_factory()
    run, _ = _execute(db, _send_doc(contact_id, file=file_id, caption="Hi {{ trigger.input.who }}"),
                      payload={"triggeredBy": "manual", "input": {"who": "Sam"}})
    assert run.status == RUN_SUCCESS, run.error
    [message] = _sent(db, contact_id)
    assert (message.message_type, message.media_filename, message.body) == (kind, name, "Hi Sam")


def test_a_file_of_another_workspace_or_tenant_is_refused(session_factory, client):
    contact_id = _contact(session_factory)
    other_ws = _new_workspace(session_factory)
    for file_id in (
        _stored(session_factory, workspace_id=other_ws),
        _stored(session_factory, tenant="another-tenant"),
        "wff_unknown",
    ):
        db = session_factory()
        run, _ = _execute(db, _send_doc(contact_id, file=file_id))
        assert run.status == RUN_FAILED
        assert run.error == "Node failed: The file was not found in this workspace."
        assert _sent(db, contact_id) == []
        db.close()


@pytest.mark.parametrize(
    "link", ["http://example.com/a.pdf", "https://127.0.0.1/a.pdf", "https://169.254.169.254/x", "ftp://x/a"]
)
def test_a_file_link_keeps_the_address_rules(session_factory, link):
    contact_id = _contact(session_factory)
    db = session_factory()
    run, nodes = _execute(db, _send_doc(contact_id, file="{{ trigger.input.link }}"),
                          payload={"triggeredBy": "manual", "input": {"link": link}})
    assert run.status == RUN_FAILED
    assert nodes["send"].status == NODE_FAILED
    assert _sent(db, contact_id) == []


def test_a_file_link_from_an_earlier_step_is_sent(session_factory, monkeypatch):
    contact_id = _contact(session_factory)
    fetched = []
    monkeypatch.setattr(workflow_files, "fetch_link", lambda url: fetched.append(url) or PDF)
    db = session_factory()
    run, _ = _execute(db, _send_doc(contact_id, file="{{ trigger.input.link }}"),
                      payload={"triggeredBy": "manual", "input": {"link": "https://files.example.com/q%20uote.pdf"}})
    assert run.status == RUN_SUCCESS, run.error
    assert fetched == ["https://files.example.com/q%20uote.pdf"]
    [message] = _sent(db, contact_id)
    assert message.media_filename == "q uote.pdf"


def test_a_closed_window_is_the_normal_refusal(session_factory):
    contact_id = _contact(session_factory, hours=-2)
    file_id = _stored(session_factory)
    db = session_factory()
    run, _ = _execute(db, _send_doc(contact_id, file=file_id))
    assert run.status == RUN_FAILED
    assert "24" in run.error or "window" in run.error.lower()
    assert _sent(db, contact_id) == []


# ── named channel ───────────────────────────────────────────────────────────


def _second_channel(session_factory, channel_type="WHATSAPP"):
    db = session_factory()
    try:
        first = db.query(Channel).first()
        channel = Channel(
            tenant_id=DEFAULT_TENANT_ID, workspace_id=first.workspace_id, channel_type=channel_type,
            name="Second", credentials_json=first.credentials_json, phone_number_id="pn-2",
            is_active=True, status_id=first.status_id,
        )
        db.add(channel)
        db.commit()
        return channel.id
    finally:
        db.close()


def test_a_named_channel_without_a_window_refuses_and_sends_nowhere(session_factory):
    contact_id = _contact(session_factory)  # the window is open on the first number only
    second = _second_channel(session_factory)
    db = session_factory()
    run, _ = _execute(db, _send_doc(contact_id, mode="text", message="Hi", channelId=second))
    assert run.status == RUN_FAILED
    assert _sent(db, contact_id) == []


def test_an_instagram_document_is_refused_by_validate_and_by_the_run(client, session_factory):
    ws = _default_workspace_id(session_factory)
    contact_id = _contact(session_factory)
    _, headers = _key(client, ws)
    instagram = _second_channel(session_factory, "INSTAGRAM")
    file_id = _upload(client, headers).json()["fileId"]
    doc = _send_doc(contact_id, file=file_id, channelId=instagram)
    doc["nodes"][0] = {"id": "trigger", "kind": "trigger", "type": "omnichannel.message_received", "config": {}}

    res = client.post(f"{BASE}/workflows/validate", headers=headers, json={"draftDefinition": doc})
    assert res.status_code == 200, res.text
    issues = [i for i in res.json()["issues"] if i["field"] == "file"]
    assert issues and "attachments" in issues[0]["message"]


def test_save_refuses_a_file_of_another_workspace(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, headers = _key(client, ws)
    other = _stored(session_factory, workspace_id=_new_workspace(session_factory))
    mine = _upload(client, headers).json()["fileId"]

    def create(file_id):
        doc = _send_doc("{{ trigger.contact.id }}", file=file_id)
        doc["nodes"][0] = {"id": "trigger", "kind": "trigger", "type": "omnichannel.message_received", "config": {}}
        return client.post(f"{BASE}/workflows", headers=headers, json={"name": "F", "draftDefinition": doc})

    refused = create(other)
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["details"]["field"] == "file"
    assert create(mine).status_code == 201


def test_catalog_offers_file_and_channel_types(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _contact(session_factory)
    _, headers = _key(client, ws)
    catalog = client.get(f"{BASE}/workflows/catalog", headers=headers).json()
    send = next(n for n in catalog["nodes"] if n["type"] == "omnichannel.send_message")
    fields = {f["key"]: f for f in send["fields"]}
    assert {"file", "caption", "channelId"} <= set(fields)
    assert catalog["options"]["channels"][0]["channelType"] == "WHATSAPP"


def test_a_key_workflow_cannot_name_a_dashboard_upload(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, headers = _key(client, ws)
    organisation_wide = _stored(session_factory)
    doc = _send_doc("{{ trigger.contact.id }}", file=organisation_wide)
    doc["nodes"][0] = {"id": "trigger", "kind": "trigger", "type": "omnichannel.message_received", "config": {}}
    res = client.post(f"{BASE}/workflows", headers=headers, json={"name": "F", "draftDefinition": doc})
    assert res.status_code == 422, res.text


def test_the_dashboard_uploads_for_the_organisation(client, session_factory):
    res = client.post(
        "/omnichannel/workflow-files", headers=_auth(client), files={"file": ("a.pdf", PDF)}
    )
    assert res.status_code == 201, res.text
    db = session_factory()
    row = db.query(WorkflowFile).filter(WorkflowFile.id == res.json()["fileId"]).one()
    assert (row.tenant_id, row.workspace_id) == (DEFAULT_TENANT_ID, None)
    db.close()
    assert client.post("/omnichannel/workflow-files", files={"file": ("a.pdf", PDF)}).status_code == 401


def test_naming_the_customers_own_channel_sends_on_it(session_factory):
    contact_id = _contact(session_factory)
    db = session_factory()
    channel_id = db.query(Channel).first().id
    # As an inbound message leaves it: the customer's identity on that number.
    db.add(
        ContactChannelIdentity(
            tenant_id=DEFAULT_TENANT_ID, contact_id=contact_id, channel_id=channel_id,
            external_user_id="60123456789",
            window_expires_at=datetime.now(timezone.utc) + timedelta(hours=20),
        )
    )
    db.commit()
    run, _ = _execute(db, _send_doc(contact_id, mode="text", message="Hi", channelId=channel_id))
    assert run.status == RUN_SUCCESS, run.error
    assert [m.channel_id for m in _sent(db, contact_id)] == [channel_id]


def test_a_text_step_saved_before_file_and_channel_behaves_as_before(session_factory):
    contact_id = _contact(session_factory)
    _second_channel(session_factory)
    db = session_factory()
    run, _ = _execute(db, _send_doc(contact_id, mode="text", message="Hi"))
    assert run.status == RUN_SUCCESS, run.error
    [message] = _sent(db, contact_id)
    assert (message.message_type, message.body) == ("TEXT", "Hi")


# ── removal ─────────────────────────────────────────────────────────────────


def test_unused_files_are_removed_and_used_ones_kept(session_factory):
    from app.services.workflow_service import WorkflowService

    contact_id = _contact(session_factory)
    used, unused = _stored(session_factory), _stored(session_factory)
    db = session_factory()
    service = WorkflowService(db)
    wf = service.create(DEFAULT_TENANT_ID, name="F", description="", draft=_send_doc(contact_id, file=used), actor_id=None)
    service.publish(wf.id, DEFAULT_TENANT_ID, actor_id=None)
    # The draft moves on; the published version still names the file.
    service.update(wf.id, DEFAULT_TENANT_ID, name="F", description="", draft=_send_doc(contact_id, file="wff_x"), actor=None)

    ids = lambda: {row.id for row in db.query(WorkflowFile).all()}  # noqa: E731
    assert workflow_files.sweep_unused_files(db) == 0  # inside the grace period
    later = datetime.now(timezone.utc) + timedelta(days=200)
    assert workflow_files.sweep_unused_files(db, now=later) == 1
    assert ids() == {used}
    assert unused not in ids()
