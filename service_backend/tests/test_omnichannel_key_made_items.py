"""#527 - what was made with an API key, shown and switched off on revoke.

Items are made through the real public routes with a workspace key. The staff
page reads them from `GET /omnichannel/workspaces/{ws}/api-keys/{id}/made-items`
and revokes with `switchOff` / `switchOffUnknown`, on the direct route or through
the deferred action. Fake values only.
"""
import os

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import Workflow
from modules.omnichannel.models import IncomingWebhook, WebhookEndpoint
from tests.test_omnichannel_api_gateway import _auth, _default_workspace_id
from tests.test_omnichannel_incoming_webhook import PHONE, _automation, _post, _secret
from tests.test_omnichannel_incoming_webhook import world  # noqa: F401 - fixture
from tests.test_omnichannel_key_revoke_endpoints import (
    _by,
    _deferred_revoke,
    _foreign_tenant_workspace,
    _insert,
    _key,
    _new_workspace,
    _revoke,
    _revoked,
    _state,
)
from tests.test_omnichannel_partner_workspace_keys import P, mint, org

STAFF = "/omnichannel"
EMPTY = {"outgoingWebhooks": [], "incomingWebhooks": [], "automations": []}


# ── helpers ──────────────────────────────────────────────────────────────────
def _made(client, ws, key_id):
    return client.get(f"{STAFF}/workspaces/{ws}/api-keys/{key_id}/made-items", headers=_auth(client))


def _names(group):
    return {kind: sorted(i["name"] for i in group[kind]) for kind in EMPTY if kind in group}


def _make(client, session_factory, ws, label, *, named=None):
    """A key with one of each: an automation that runs, its address, an endpoint."""
    key_id, hdr = _key(client, ws, f"Key {label}")
    wf = _automation(client, {"hdr": hdr})
    _rename(session_factory, wf, named or f"Automation {label}")
    path, secret = _secret(client, {"hdr": hdr}, wf)
    endpoint = _insert(session_factory, ws=ws, created_by=_by(key_id), name=f"Endpoint {label}")
    return {"key": key_id, "hdr": hdr, "wf": wf, "path": path, "secret": secret, "endpoint": endpoint}


def _rename(session_factory, wf_id, name):
    db = session_factory()
    db.query(Workflow).filter(Workflow.id == wf_id).update({Workflow.name: name})
    db.commit()
    db.close()


def _forget_key(session_factory, wf_id):
    """The address as it was stored before the key was recorded."""
    db = session_factory()
    row = db.query(IncomingWebhook).filter(IncomingWebhook.workflow_id == wf_id).one()
    assert hasattr(row, "created_by"), "incoming_webhooks does not record the key that made the address"
    row.created_by = None
    db.commit()
    db.close()


def _on(session_factory, item):
    """(outgoing webhook, incoming webhook, automation) - True while switched on."""
    db = session_factory()
    try:
        hook = db.query(IncomingWebhook).filter(IncomingWebhook.workflow_id == item["wf"]).one()
        return (
            db.get(WebhookEndpoint, item["endpoint"]).status == "ACTIVE",
            getattr(hook, "disabled_at", None) is None,
            bool(db.get(Workflow, item["wf"]).is_active),
        )
    finally:
        db.close()


ALL_ON, ALL_OFF = (True, True, True), (False, False, False)


def _audit(session_factory, key_id):
    from modules.omnichannel import models

    model = getattr(models, "ApiKeyRevocation", None)
    assert model is not None, "a revoke leaves no audit record"
    db = session_factory()
    try:
        return [
            {
                "tenant": r.tenant_id,
                "workspace": r.workspace_id,
                "actor_kind": r.actor_kind,
                "actor": r.actor_id,
                "choice": r.choice,
                "unknown": r.unknown_choice,
                "items": sorted((i["kind"], i["id"]) for i in r.switched_off_json or []),
            }
            for r in db.query(model).filter(model.api_key_id == key_id).all()
        ]
    finally:
        db.close()


# ── the list ─────────────────────────────────────────────────────────────────
def test_the_list_names_what_the_key_made(client, session_factory):
    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    res = _made(client, ws, a["key"])
    assert res.status_code == 200, res.text
    body = res.json()
    assert _names(body) == {
        "outgoingWebhooks": ["Endpoint A"],
        "incomingWebhooks": ["Automation A"],
        "automations": ["Automation A"],
    }
    assert all(i["isOn"] is True for kind in EMPTY for i in body[kind])
    assert a["secret"] not in res.text and a["path"] not in res.text


def test_a_key_that_made_nothing_has_empty_lists(client, session_factory):
    ws = _default_workspace_id(session_factory)
    key_id, _ = _key(client, ws, "Unused")
    res = _made(client, ws, key_id)
    assert res.status_code == 200, res.text
    body = res.json()
    assert _names(body) == EMPTY
    assert body["unknownKey"] == {"outgoingWebhooks": [], "incomingWebhooks": []}


def test_the_list_leaves_out_other_keys_workspaces_and_tenants(client, session_factory):
    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    _make(client, session_factory, ws, "B")
    sibling = _new_workspace(session_factory, "Sibling")
    _make(client, session_factory, sibling, "C")
    foreign_tenant, foreign_ws = _foreign_tenant_workspace(session_factory)
    _insert(session_factory, ws=foreign_ws, tenant_id=foreign_tenant, created_by=_by(a["key"]), name="Foreign")

    res = _made(client, ws, a["key"])
    assert res.status_code == 200, res.text
    assert "A" in res.text and not any(n in res.text for n in ("Key B", "Automation B", "Endpoint B",
                                                               "Automation C", "Endpoint C", "Foreign"))
    assert _made(client, sibling, a["key"]).status_code == 404
    assert _made(client, foreign_ws, a["key"]).status_code == 404


def test_items_without_a_recorded_key_are_listed_apart(client, session_factory):
    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    b = _make(client, session_factory, ws, "B", named="Older automation")
    _forget_key(session_factory, b["wf"])
    _insert(session_factory, ws=ws, created_by=None, name="Older endpoint")

    body = _made(client, ws, a["key"]).json()
    assert _names(body)["incomingWebhooks"] == ["Automation A"]
    assert _names(body["unknownKey"]) == {
        "outgoingWebhooks": ["Older endpoint"],
        "incomingWebhooks": ["Older automation"],
    }


# ── the choice ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("route", ["direct", "deferred"])
def test_switch_off_stops_all_three_of_this_key_only(client, session_factory, world, route):  # noqa: F811
    ws = world["ws"]
    a = _make(client, session_factory, ws, "A")
    b = _make(client, session_factory, ws, "B")
    sibling = _make(client, session_factory, _new_workspace(session_factory, "Sibling"), "C")
    assert _on(session_factory, a) == ALL_ON  # control
    assert _post(client, a["path"], a["secret"]).status_code == 202  # control

    if route == "direct":
        assert _revoke(client, ws, a["key"], {"switchOff": True}).status_code == 200
    else:
        assert _deferred_revoke(client, session_factory, a["key"], {"switchOff": True})[1] == "committed"

    assert _revoked(session_factory, a["key"])
    assert _on(session_factory, a) == ALL_OFF
    assert _on(session_factory, b) == ALL_ON and _on(session_factory, sibling) == ALL_ON
    assert _post(client, a["path"], a["secret"], event_id="ev-2").status_code == 404


def test_keep_leaves_everything_on(client, session_factory, world):  # noqa: F811
    a = _make(client, session_factory, world["ws"], "A")
    assert _revoke(client, world["ws"], a["key"], {"switchOff": False}).status_code == 200
    assert _revoked(session_factory, a["key"])
    assert _on(session_factory, a) == ALL_ON
    assert _post(client, a["path"], a["secret"]).status_code == 202


def test_an_address_switched_off_stays_off_when_its_automation_runs_again(client, session_factory, world):  # noqa: F811
    a = _make(client, session_factory, world["ws"], "A")
    _revoke(client, world["ws"], a["key"], {"switchOff": True})
    _, hdr = _key(client, world["ws"], "New")
    url = f"/api/v1/omnichannel/workflows/{a['wf']}"
    assert client.put(f"{url}/active", json={"isActive": True}, headers=hdr).status_code == 200
    assert _post(client, a["path"], a["secret"]).status_code == 404
    # A new secret made with a live key switches the same address on again.
    path, secret = _secret(client, {"hdr": hdr}, a["wf"])
    assert path == a["path"]
    assert _post(client, path, secret, {"customer": {"phone": PHONE}}).status_code == 202


def test_unknown_key_items_change_only_when_chosen(client, session_factory):
    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    c, _ = _key(client, ws, "C")
    b = _make(client, session_factory, ws, "B")
    _forget_key(session_factory, b["wf"])
    older = _insert(session_factory, ws=ws, created_by=None, name="Older endpoint")
    sibling = _new_workspace(session_factory, "Sibling")
    elsewhere = _insert(session_factory, ws=sibling, created_by=None, name="Older elsewhere")

    _revoke(client, ws, a["key"], {"switchOff": True})
    assert _on(session_factory, b) == ALL_ON and _state(session_factory, older)["status"] == "ACTIVE"

    _revoke(client, ws, c, {"switchOff": True, "switchOffUnknown": True})
    assert _on(session_factory, b) == (True, False, True)
    assert _state(session_factory, older)["status"] == "DISABLED"
    assert _state(session_factory, elsewhere)["status"] == "ACTIVE"


def test_a_write_under_way_when_its_key_is_revoked_answers_401(client, session_factory):
    from app.api_errors import ApiError
    from modules.omnichannel.services.key_workflows import KeyWorkflowService

    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    _revoke(client, ws, a["key"], {"switchOff": True})
    db = session_factory()
    service, scope = KeyWorkflowService(db), (DEFAULT_TENANT_ID, ws, a["key"])
    for write in (
        lambda: service.new_webhook_secret(*scope, a["wf"]),
        lambda: service.set_active(*scope, a["wf"], True),
        lambda: service.create(*scope, name="Late", description="",
                               definition={"schemaVersion": 1, "nodes": [], "edges": []}),
    ):
        with pytest.raises(ApiError) as refused:
            write()
        assert refused.value.status_code == 401
    assert db.query(Workflow).filter(Workflow.name == "Late").count() == 0
    db.close()
    assert _on(session_factory, a) == ALL_OFF


# ── the audit record ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("route", ["direct", "deferred"])
@pytest.mark.parametrize("switch_off", [True, False])
def test_the_choice_is_in_the_audit_record(client, session_factory, route, switch_off):
    ws = _default_workspace_id(session_factory)
    a = _make(client, session_factory, ws, "A")
    if route == "direct":
        _revoke(client, ws, a["key"], {"switchOff": switch_off})
        _revoke(client, ws, a["key"], {"switchOff": switch_off})  # a repeat adds nothing
    else:
        _deferred_revoke(client, session_factory, a["key"], {"switchOff": switch_off})

    rows = _audit(session_factory, a["key"])
    assert len(rows) == 1, rows
    row = rows[0]
    assert (row["tenant"], row["workspace"], row["actor_kind"]) == (DEFAULT_TENANT_ID, ws, "staff")
    assert row["actor"] and row["choice"] == ("switch_off" if switch_off else "keep")
    assert row["unknown"] is False
    assert [kind for kind, _ in row["items"]] == (
        ["automation", "incoming_webhook", "outgoing_webhook"] if switch_off else []
    )


# ── the partner route keeps its answer ───────────────────────────────────────
def test_partner_revoke_without_a_choice_does_what_it_does_today(client, session_factory):
    hdr, ws = org(client, session_factory, ext="org-made", phone="pn-org-made")
    minted = mint(client, hdr, ws).json()
    key_hdr = {"Authorization": f"Bearer {minted['fullKey']}"}
    wf = _automation(client, {"hdr": key_hdr})
    endpoint = _insert(session_factory, ws=ws, created_by=_by(minted["key"]["id"]))

    res = client.post(f"{P}/workspaces/{ws}/api-keys/{minted['key']['id']}/revoke", headers=hdr)
    assert res.status_code == 200, res.text
    assert set(res.json()) == set(minted["key"]) and res.json()["status"] == "REVOKED"
    assert _state(session_factory, endpoint)["status"] == "DISABLED"
    db = session_factory()
    assert db.get(Workflow, wf).is_active is True
    db.close()


@pytest.mark.parametrize(
    "sent",
    [{"content": b"[1]"}, {"content": b"not json"}, {"data": {"reason": "rotation"}},
     {"json": {"switchOff": "yes", "pauseEndpoints": False}}],
)
def test_partner_revoke_accepts_any_other_body_as_before(client, session_factory, sent):
    hdr, ws = org(client, session_factory, ext="org-made", phone="pn-org-made")
    key_id = mint(client, hdr, ws).json()["key"]["id"]
    endpoint = _insert(session_factory, ws=ws, created_by=_by(key_id))
    res = client.post(f"{P}/workspaces/{ws}/api-keys/{key_id}/revoke", headers=hdr, **sent)
    assert res.status_code == 200, res.text
    assert _state(session_factory, endpoint)["status"] == "DISABLED"
    assert [r["choice"] for r in _audit(session_factory, key_id)] == ["pause_webhooks"]


def test_partner_revoke_can_switch_everything_off(client, session_factory):
    hdr, ws = org(client, session_factory, ext="org-made", phone="pn-org-made")
    minted = mint(client, hdr, ws).json()
    wf = _automation(client, {"hdr": {"Authorization": f"Bearer {minted['fullKey']}"}})
    key_id = minted["key"]["id"]
    res = client.post(
        f"{P}/workspaces/{ws}/api-keys/{key_id}/revoke", json={"switchOff": True}, headers=hdr
    )
    assert res.status_code == 200 and set(res.json()) == set(minted["key"]), res.text
    db = session_factory()
    active = db.get(Workflow, wf).is_active
    db.close()
    assert active is False
    assert [(r["actor_kind"], r["choice"]) for r in _audit(session_factory, key_id)] == [
        ("partner_key", "switch_off")
    ]


# ── the migration, on a real Postgres ────────────────────────────────────────
PG_URL = os.environ.get("TEST_POSTGRES_URL")
BEFORE = "20261228_0500_omni_hook_requests"


@pytest.fixture
def scratch_pg():
    """An empty database of its own on the test Postgres, dropped afterwards."""
    import uuid

    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    name = f"t527_{uuid.uuid4().hex[:10]}"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(make_url(PG_URL).set(database=name))
    yield engine
    engine.dispose()
    with admin.connect() as c:
        c.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    admin.dispose()


def _schema(engine):
    import sqlalchemy as sa

    insp = sa.inspect(engine)
    cols = {c["name"] for c in insp.get_columns("incoming_webhooks", schema="app_omnichannel")}
    return {
        "created_by": "created_by" in cols,
        "disabled_at": "disabled_at" in cols,
        "audit table": "api_key_revocations" in insp.get_table_names(schema="app_omnichannel"),
    }


@pytest.mark.skipif(not PG_URL, reason="TEST_POSTGRES_URL unset (CI has no Postgres)")
@pytest.mark.parametrize("start", ["empty", "upgraded"])
def test_the_migration_on_an_empty_and_an_upgraded_database(scratch_pg, monkeypatch, start):
    from alembic import command
    from sqlalchemy import text

    from app.module_platform.migrations import run_module_migrations

    if start == "upgraded":
        upgrade = command.upgrade
        with monkeypatch.context() as m:
            m.setattr(command, "upgrade", lambda cfg, _rev: upgrade(cfg, BEFORE))
            run_module_migrations(scratch_pg, "omnichannel")
        with scratch_pg.begin() as c:
            c.execute(text(
                "INSERT INTO app_omnichannel.workspaces (id, tenant_id, name, is_default, is_trashed) VALUES ('w', 't', 'W', false, false)"))
            c.execute(text(
                "INSERT INTO app_omnichannel.incoming_webhooks"
                " (id, tenant_id, workspace_id, workflow_id, hook_id, secret_encrypted)"
                " VALUES ('h', 't', 'w', 'f', 'hook', 'x')"))
    run_module_migrations(scratch_pg, "omnichannel")
    assert _schema(scratch_pg) == {"created_by": True, "disabled_at": True, "audit table": True}
    if start == "upgraded":
        with scratch_pg.connect() as c:
            row = c.execute(text(
                "SELECT created_by, disabled_at FROM app_omnichannel.incoming_webhooks WHERE id = 'h'")).one()
        assert tuple(row) == (None, None)
