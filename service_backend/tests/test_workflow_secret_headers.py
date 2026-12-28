"""ecohub-nextjs #1486 - secret headers, form and XML bodies, HEAD."""
import json

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_FAILED, RUN_SUCCESS, WorkflowSecret
from app.workflow_engine import secret_headers
from tests.test_http_workflow_action import _execute, _FakeStream, fake_http  # noqa: F401
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id
from tests.test_omnichannel_key_workflows import BASE, _key, _new_workspace

SECRET = "Bearer s3cr3t+token/abc=="
TOKEN = "s3cr3t+token/abc=="
HOST = "example.com"


@pytest.fixture(autouse=True)
def public_hosts(monkeypatch):
    from app.workflow_engine.actions import http_actions

    monkeypatch.setattr(http_actions, "assert_deliverable", lambda url: None)


def _stored(session_factory, *, scope=None, tenant=DEFAULT_TENANT_ID, value=SECRET, host=HOST):
    db = session_factory()
    try:
        return secret_headers.create(db, tenant, scope, {"value": value, "host": host}, created_by="t").id
    finally:
        db.close()


def _doc(secret_id=None, *, url=f"https://{HOST}/hook", method="POST", **config):
    headers = [{"key": "Authorization", "value": "", "secretId": secret_id}] if secret_id else []
    return {
        "schemaVersion": 2,
        "nodes": [
            {"id": "trigger", "kind": "trigger", "type": "manual", "config": {}, "position": {}},
            {
                "id": "http_1",
                "kind": "action",
                "type": "http.request",
                "config": {"method": method, "url": url, "headers": headers, **config},
                "position": {},
            },
        ],
        "edges": [{"id": "e1", "source": "trigger", "target": "http_1"}],
    }


def _trace(run, nodes):
    """Everything the run history keeps."""
    return json.dumps(
        [run.error, run.trigger_payload_json, run.definition_snapshot_json]
        + [[n.input_json, n.output_json, n.error] for n in nodes.values()]
    )


def _run(session_factory, doc):
    db = session_factory()
    return _execute(db, doc)


def test_a_secret_header_is_sent_and_stored_encrypted(session_factory, fake_http):  # noqa: F811
    calls, _ = fake_http
    secret_id = _stored(session_factory)
    run, nodes = _run(session_factory, _doc(secret_id))
    assert run.status == RUN_SUCCESS, run.error
    assert calls[0]["headers"]["Authorization"] == SECRET
    assert TOKEN not in _trace(run, nodes)
    db = session_factory()
    assert TOKEN not in db.query(WorkflowSecret).one().value_encrypted
    db.close()


def test_replacing_takes_effect_on_the_next_run(session_factory, fake_http):  # noqa: F811
    calls, _ = fake_http
    secret_id = _stored(session_factory)
    db = session_factory()
    secret_headers.replace(db, DEFAULT_TENANT_ID, None, secret_id, {"value": "new-value", "host": HOST})
    db.close()
    _run(session_factory, _doc(secret_id))
    assert calls[0]["headers"]["Authorization"] == "new-value"


@pytest.mark.parametrize("status", [200, 500])
def test_an_echoed_secret_never_reaches_the_run_history(session_factory, fake_http, status):  # noqa: F811
    _, state = fake_http
    echo = {"auth": SECRET, "token": TOKEN, TOKEN: "key", "list": [SECRET]}
    body = json.dumps(echo).replace("/", "\\/").replace("+", "\\u002b").encode()
    state["responses"] = [_FakeStream(status_code=status, headers={"content-type": "application/json"}, body=body)]
    run, nodes = _run(session_factory, _doc(_stored(session_factory)))
    assert "s3cr3t" not in _trace(run, nodes)
    assert "***" in _trace(run, nodes)


def test_a_cut_response_does_not_keep_half_a_secret(session_factory, fake_http):  # noqa: F811
    from app.workflow_engine.actions import http_actions

    _, state = fake_http
    filler = b"x" * (http_actions.MAX_RESPONSE_BYTES - 8)
    state["responses"] = [
        _FakeStream(headers={"content-type": "text/plain"}, body=filler + TOKEN.encode())
    ]
    run, nodes = _run(session_factory, _doc(_stored(session_factory)))
    assert "s3cr3t" not in _trace(run, nodes)


def test_a_transport_error_carries_no_detail(session_factory, fake_http):  # noqa: F811
    _, state = fake_http
    state["raise"] = httpx.LocalProtocolError(f"illegal header value b'{SECRET}'")
    run, nodes = _run(session_factory, _doc(_stored(session_factory)))
    assert run.status == RUN_FAILED
    assert run.error == "Node failed: Request failed: LocalProtocolError"


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.net/hook",
        "https://example.com.evil.net/hook",
        "https://example.com@evil.net/hook",
        "https://evil.net/?h=example.com",
    ],
)
def test_a_secret_is_not_sent_to_another_host(session_factory, fake_http, url):  # noqa: F811
    calls, _ = fake_http
    run, nodes = _run(session_factory, _doc(_stored(session_factory), url=url))
    assert run.status == RUN_FAILED
    assert "another host" in run.error
    assert calls == []


def test_another_tenant_or_workspace_secret_is_refused(session_factory, fake_http, client):  # noqa: F811
    calls, _ = fake_http
    for secret_id in (
        _stored(session_factory, tenant="another-tenant"),
        _stored(session_factory, scope=_new_workspace(session_factory)),
        "sec_unknown",
    ):
        run, _nodes = _run(session_factory, _doc(secret_id))
        assert run.status == RUN_FAILED
        assert "not available" in run.error
    assert calls == []


def test_a_normal_header_still_works(session_factory, fake_http):  # noqa: F811
    calls, _ = fake_http
    doc = _doc()
    doc["nodes"][1]["config"]["headers"] = [{"key": "X-Note", "value": "{{ trigger.input.who }}"}]
    db = session_factory()
    run, _nodes = _execute(db, doc, payload={"triggeredBy": "manual", "input": {"who": "Sam"}})
    assert run.status == RUN_SUCCESS, run.error
    assert calls[0]["headers"]["X-Note"] == "Sam"


# ── body types and HEAD ─────────────────────────────────────────────────────


def test_form_encoded_and_xml_bodies(session_factory, fake_http):  # noqa: F811
    calls, _ = fake_http
    payload = {"triggeredBy": "manual", "input": {"who": "A&B <x>"}}
    form = _doc(bodyMode="form", formFields=[{"key": "name", "value": "{{ trigger.input.who }}"}, {"key": "", "value": "x"}])
    xml = _doc(bodyMode="xml", body="<name>{{ trigger.input.who }}</name>")
    for doc in (form, xml):
        db = session_factory()
        run, _nodes = _execute(db, doc, payload=payload)
        assert run.status == RUN_SUCCESS, run.error
    assert calls[0]["headers"]["Content-Type"] == "application/x-www-form-urlencoded"
    assert calls[0]["content"] == b"name=A%26B+%3Cx%3E"
    assert calls[1]["headers"]["Content-Type"] == "application/xml; charset=utf-8"
    assert calls[1]["content"] == b"<name>A&amp;B &lt;x&gt;</name>"


def test_head_returns_the_status(session_factory, fake_http):  # noqa: F811
    calls, state = fake_http
    state["responses"] = [_FakeStream(status_code=204, headers={"content-encoding": "br"})]
    run, nodes = _run(session_factory, _doc(method="HEAD"))
    assert run.status == RUN_SUCCESS, run.error
    assert calls[0]["method"] == "HEAD"
    assert nodes["http_1"].output_json["statusCode"] == 204


def test_head_keeps_the_address_rules(session_factory, fake_http, monkeypatch):  # noqa: F811
    from app.services.url_guard import assert_deliverable
    from app.workflow_engine.actions import http_actions

    monkeypatch.setattr(http_actions, "assert_deliverable", assert_deliverable)
    calls, _ = fake_http
    run, _nodes = _run(session_factory, _doc(method="HEAD", url="https://127.0.0.1/x"))
    assert run.status == RUN_FAILED
    assert calls == []


# ── routes and saving ───────────────────────────────────────────────────────


def _post(client, headers, **body):
    return client.post(f"{BASE}/workflows/secrets", headers=headers, json=body)


def test_the_key_route_never_returns_the_value(client, session_factory):
    ws = _default_workspace_id(session_factory)
    _, headers = _key(client, ws)
    res = _post(client, headers, value=SECRET, host="API.Example.com")
    assert res.status_code == 201, res.text
    secret_id = res.json()["secretId"]
    assert res.json() == {"secretId": secret_id, "host": "api.example.com"}
    again = client.put(f"{BASE}/workflows/secrets/{secret_id}", headers=headers, json={"value": "v2", "host": HOST})
    assert again.json() == {"secretId": secret_id, "host": HOST}
    assert client.get(f"{BASE}/workflows/secrets", headers=headers).status_code == 404
    db = session_factory()
    assert db.query(WorkflowSecret).one().scope_id == ws
    db.close()


def test_the_activity_log_keeps_no_secret_body(client, session_factory):
    from app.models.integration_activity import IntegrationActivity

    _, headers = _key(client, _default_workspace_id(session_factory))
    secret_id = _post(client, headers, value=SECRET, host=HOST).json()["secretId"]
    client.put(f"{BASE}/workflows/secrets/{secret_id}", headers=headers, json={"value": SECRET, "host": HOST})
    _post(client, headers, value=f"{TOKEN} ", host=HOST)
    db = session_factory()
    rows = db.query(IntegrationActivity).all()
    assert any("workflows/secrets" in row.operation for row in rows)
    for row in rows:
        stored = json.dumps({c.name: str(getattr(row, c.name)) for c in row.__table__.columns})
        assert "s3cr3t" not in stored
    db.close()


@pytest.mark.parametrize(
    "body,field",
    [
        ({"value": "", "host": HOST}, "value"),
        ({"value": f"{TOKEN}\r\nX: 1", "host": HOST}, "value"),
        ({"value": f"{TOKEN}é", "host": HOST}, "value"),
        ({"value": TOKEN, "host": "https://example.com"}, "host"),
        ({"value": TOKEN, "host": "example.com/path"}, "host"),
        ({"value": TOKEN}, "host"),
    ],
)
def test_a_refused_secret_is_not_echoed(client, session_factory, body, field):
    _, headers = _key(client, _default_workspace_id(session_factory))
    res = _post(client, headers, **body)
    assert res.status_code == 422, res.text
    assert res.json()["error"]["details"] == {"field": field}
    assert "s3cr3t" not in res.text
    for raw in (f'"{TOKEN}"', f'{{"value": "{TOKEN}"'):
        bad = client.post(f"{BASE}/workflows/secrets", headers={**headers, "content-type": "application/json"}, content=raw)
        assert bad.status_code == 422 and "s3cr3t" not in bad.text, bad.text


def test_another_workspace_cannot_replace_or_reference(client, session_factory):
    ws = _default_workspace_id(session_factory)
    other = _new_workspace(session_factory)
    _, mine = _key(client, ws)
    _, theirs = _key(client, other, "Other")
    secret_id = _post(client, mine, value=SECRET, host=HOST).json()["secretId"]
    refused = client.put(f"{BASE}/workflows/secrets/{secret_id}", headers=theirs, json={"value": "v", "host": HOST})
    assert refused.status_code == 404

    def create(headers, url=f"https://{HOST}/a"):
        doc = _doc(secret_id, url=url)
        doc["schemaVersion"] = 1
        doc["nodes"][0] = {"id": "trigger", "kind": "trigger", "type": "omnichannel.message_received", "config": {}}
        return client.post(f"{BASE}/workflows", headers=headers, json={"name": "S", "draftDefinition": doc})

    assert create(theirs).status_code == 422
    assert create(mine, url="https://other.example.net/a").status_code == 422
    saved = create(mine)
    assert saved.status_code == 201, saved.text
    assert TOKEN not in saved.text
    # The dashboard cannot borrow a workspace's secret either.
    res = client.post("/workflows", headers=_auth(client), json={"name": "D", "description": "", "draftDefinition": _doc(secret_id)})
    assert res.status_code == 422, res.text


def test_a_key_owned_run_reads_its_workspace_secret(client, session_factory, fake_http):  # noqa: F811
    from modules.omnichannel.services import key_workflows

    ws = _default_workspace_id(session_factory)
    _, headers = _key(client, ws)
    secret_id = _post(client, headers, value=SECRET, host=HOST).json()["secretId"]
    calls, _ = fake_http
    monkey_scope = key_workflows.owner_workspace_of
    db = session_factory()
    run, _nodes = _execute(db, _doc(secret_id))  # not owned: a dashboard workflow
    assert run.status == RUN_FAILED and calls == []
    from modules.omnichannel.models import WorkflowOwner

    db.add(WorkflowOwner(tenant_id=DEFAULT_TENANT_ID, workflow_id=run.workflow_id, workspace_id=ws, created_by="t"))
    db.commit()
    assert monkey_scope(db, DEFAULT_TENANT_ID, run.workflow_id) == ws
    assert secret_headers.scope_of(db, DEFAULT_TENANT_ID, run.workflow_id) == ws
    db.close()


def test_the_dashboard_routes(client, session_factory):
    res = client.post("/workflows/secrets", headers=_auth(client), json={"value": SECRET, "host": HOST})
    assert res.status_code == 201, res.text
    assert "s3cr3t" not in res.text
    put = client.put(f"/workflows/secrets/{res.json()['secretId']}", headers=_auth(client), json={"value": "v", "host": HOST})
    assert put.status_code == 200
    assert client.post("/workflows/secrets", json={"value": "v", "host": HOST}).status_code == 401
    saved = client.post(
        "/workflows", headers=_auth(client),
        json={"name": "D", "description": "", "draftDefinition": _doc(res.json()["secretId"])},
    )
    assert saved.status_code == 201, saved.text


def test_the_dashboard_lists_automations_with_a_readable_token(client, session_factory):
    def create(name, header):
        doc = _doc()
        doc["nodes"][1]["config"]["headers"] = [header]
        res = client.post("/workflows", headers=_auth(client), json={"name": name, "description": "", "draftDefinition": doc})
        assert res.status_code == 201, res.text

    create("Readable", {"key": "X-Api-Key", "value": "abc123"})
    create("Merged", {"key": "Authorization", "value": "Bearer {{ trigger.input.t }}"})
    create("Plain", {"key": "X-Note", "value": "hello"})
    res = client.get("/workflows/readable-tokens", headers=_auth(client))
    assert res.status_code == 200, res.text
    assert [w["name"] for w in res.json()] == ["Readable"]
    assert "abc123" not in res.text


def test_a_reference_with_a_typed_value_is_not_saved(client, session_factory):
    secret = client.post("/workflows/secrets", headers=_auth(client), json={"value": SECRET, "host": HOST}).json()
    doc = _doc(secret["secretId"])
    doc["nodes"][1]["config"]["headers"][0]["value"] = SECRET
    res = client.post("/workflows", headers=_auth(client), json={"name": "D", "description": "", "draftDefinition": doc})
    assert res.status_code == 422, res.text
