"""#526: a signed request to an incoming webhook starts at most one run."""
import importlib.util
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from modules.omnichannel.db import OmniBase
from modules.omnichannel.models import Contact, IncomingWebhook
from modules.omnichannel.services import incoming_webhooks
from tests.test_omnichannel_incoming_webhook import (  # noqa: F401 - `world` is a fixture
    PHONE,
    _automation,
    _last,
    _post,
    _runs,
    _secret,
    world,
)

NOW = int(time.time())
TABLE = "incoming_webhook_requests"
STARTED = {"accepted": True, "duplicate": False}
REPEAT = {"accepted": True, "duplicate": True}
VERSIONS = Path(incoming_webhooks.__file__).parents[1] / "alembic" / "versions"


@pytest.fixture
def hook(client, world, monkeypatch):  # noqa: F811
    """One published automation, with the clock standing still."""
    monkeypatch.setattr(incoming_webhooks.time, "time", lambda: float(NOW))
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    return {"wf": wf, "path": path, "secret": secret}


def _send(client, hook, event_id, *, at=NOW, body=None):
    return _post(client, hook["path"], hook["secret"], body, event_id=event_id, at=at)


def _order(number):
    return {"customer": {"phone": f"+{PHONE}"}, "items": [{"name": "Sofa"}], "order": number}


# ── repeats ──────────────────────────────────────────────────────────────────


def test_the_same_signed_request_starts_one_run(client, session_factory, world, hook):  # noqa: F811
    first = _send(client, hook, "ev-1")
    assert first.status_code == 202 and first.json() == STARTED, first.text
    run_id = _last(client, world, hook["wf"])["lastRequest"]["runId"]
    again = _send(client, hook, "ev-2")
    assert again.status_code == 202 and again.json() == REPEAT, again.text
    assert _runs(session_factory, hook["wf"]) == 1
    last = _last(client, world, hook["wf"])["lastRequest"]
    assert (last["outcome"], last["runId"]) == ("duplicate", run_id)


def test_a_request_answered_as_a_repeat_is_remembered_too(client, session_factory, hook):
    assert _send(client, hook, "ev-1").json() == STARTED
    assert _send(client, hook, "ev-1", at=NOW + 1).json() == REPEAT
    assert _send(client, hook, "ev-2", at=NOW + 1).json() == REPEAT
    assert _runs(session_factory, hook["wf"]) == 1


@pytest.mark.parametrize("event_id", ["ev-1", "ev-2"])
def test_two_workers_with_the_same_request_start_one_run(
    client, session_factory, monkeypatch, hook, event_id
):
    """The second worker looks before the first one has saved its record."""
    assert _send(client, hook, "ev-1").json() == STARTED
    look, looked = incoming_webhooks._accepted_key, []

    def too_early(*args):
        looked.append(args)
        return None if len(looked) == 1 else look(*args)

    monkeypatch.setattr(incoming_webhooks, "_accepted_key", too_early)
    monkeypatch.setattr(incoming_webhooks.run_stops, "requested_run", _late_run(looked))
    assert _send(client, hook, event_id).json() == REPEAT
    assert len(looked) == 2
    assert _runs(session_factory, hook["wf"]) == 1


def _late_run(looked):
    find = incoming_webhooks.run_stops.requested_run
    return lambda *args: find(*args) if looked else None


def test_different_requests_in_the_same_second_each_start_a_run(client, session_factory, hook):
    assert _send(client, hook, "ev-1", body=_order(1)).json() == STARTED
    assert _send(client, hook, "ev-2", body=_order(2)).json() == STARTED
    assert _runs(session_factory, hook["wf"]) == 2


def test_the_same_body_a_second_later_starts_its_own_run(client, session_factory, hook):
    assert _send(client, hook, "ev-1").json() == STARTED
    assert _send(client, hook, "ev-2", at=NOW + 1).json() == STARTED
    assert _runs(session_factory, hook["wf"]) == 2


def test_a_request_that_started_nothing_can_be_sent_again(client, session_factory, world, hook):  # noqa: F811
    body = {"customer": {"phone": "+60133333333"}}
    assert _send(client, hook, "ev-1", body=body).status_code == 422
    db = session_factory()
    known = db.get(Contact, world["contact"])
    db.add(Contact(tenant_id=known.tenant_id, workspace_id=known.workspace_id,
                   phone="+60133333333", phone_digits="60133333333", status_id=known.status_id))
    db.commit()
    db.close()
    assert _send(client, hook, "ev-1", body=body).json() == STARTED
    assert _runs(session_factory, hook["wf"]) == 1


# ── the stored records ───────────────────────────────────────────────────────


def test_the_database_keeps_one_record_for_each_request(client, session_factory, hook):
    assert _send(client, hook, "ev-1").json() == STARTED
    table = OmniBase.metadata.tables[f"app_omnichannel.{TABLE}"]
    db = session_factory()
    row = dict(db.execute(sa.select(table)).mappings().one())
    with pytest.raises(IntegrityError):
        db.execute(table.insert().values(**{**row, "id": "another"}))
    db.rollback()
    db.close()


def test_records_are_removed_after_the_time_window(client, session_factory, monkeypatch, hook):
    from app.workflow_engine.worker import omnichannel_wait_sweep_task

    # The sweep task reads the real clock, so this test signs with it too: `NOW`
    # was taken at import, which a full run is long past. `datetime` is used
    # because the fixture has frozen `time.time`.
    now = int(datetime.now(timezone.utc).timestamp())
    monkeypatch.setattr(incoming_webhooks.time, "time", lambda: float(now))
    # Signed five minutes ahead: accepted for ten minutes from now.
    assert _send(client, hook, "ev-1", at=now + 300).json() == STARTED
    db = session_factory()
    start = datetime.fromtimestamp(now, timezone.utc)
    assert incoming_webhooks.sweep_requests(db, now=start + timedelta(seconds=600)) == 0
    db.close()
    assert _send(client, hook, "ev-2", at=now + 300).json() == REPEAT

    monkeypatch.setattr("app.database.SessionLocal", session_factory)
    omnichannel_wait_sweep_task()  # the real clock is before the window's end
    db = session_factory()
    table = OmniBase.metadata.tables[f"app_omnichannel.{TABLE}"]
    count = sa.select(sa.func.count()).select_from(table)
    assert db.execute(count).scalar() == 1
    db.execute(table.update().values(expires_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    db.commit()
    omnichannel_wait_sweep_task()
    assert db.execute(count).scalar() == 0
    db.close()
    assert _runs(session_factory, hook["wf"]) == 1


# ── the migration ────────────────────────────────────────────────────────────


def _migration(needle):
    """The module migration that creates ``needle``."""
    found = [p for p in sorted(VERSIONS.glob("*.py")) if f'TABLE = "{needle}"' in p.read_text()]
    assert len(found) == 1, f"no migration creates {needle}"
    spec = importlib.util.spec_from_file_location(found[0].stem, found[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _upgrade(connection, needle):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    with Operations.context(MigrationContext.configure(connection)):
        _migration(needle).upgrade()


@pytest.mark.parametrize("rows", [0, 1], ids=["empty", "upgraded"])
def test_the_migration_adds_the_table(rows):
    engine = sa.create_engine("sqlite://", poolclass=sa.pool.StaticPool)
    with engine.connect() as conn:
        conn.execute(sa.text("ATTACH ':memory:' AS app_omnichannel"))
        conn.execute(sa.text("CREATE TABLE app_omnichannel.workspaces (id VARCHAR PRIMARY KEY)"))
        _upgrade(conn, "incoming_webhooks")
        hooks = IncomingWebhook.__table__
        if rows:
            conn.execute(hooks.insert().values(
                id="w1", tenant_id="t", workspace_id="ws", workflow_id="wf", hook_id="h", secret_encrypted="x"))
        _upgrade(conn, TABLE)
        _upgrade(conn, TABLE)  # a database that already has the table is left alone
        model = OmniBase.metadata.tables[f"app_omnichannel.{TABLE}"]
        inspector = sa.inspect(conn)
        made = {c["name"] for c in inspector.get_columns(TABLE, schema="app_omnichannel")}
        assert made == {c.name for c in model.columns}
        unique = {tuple(u["column_names"]) for u in inspector.get_unique_constraints(TABLE, schema="app_omnichannel")}
        assert ("webhook_id", "request_hash") in unique
        assert conn.execute(sa.select(sa.func.count()).select_from(hooks)).scalar() == rows


def test_the_module_has_one_migration_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config()
    cfg.set_main_option("script_location", str(VERSIONS.parent))
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1
