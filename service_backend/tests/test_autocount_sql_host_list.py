"""The AutoCount server list and its switch (AUTOCOUNT-HOSTS-AGAIN).

The saved row decides on every connection; refusing ships off; only a platform
operator sees or edits it; nothing prints a server name. Names are made up.
"""
from __future__ import annotations

import logging
import socket

import pytest
import sqlalchemy as sa

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.models.tenant import PLATFORM_TENANT_ID
from app.secrets import encrypt_secret
from modules.autocount.models import AcCompany, AcEntityConfig
from modules.autocount.sql_provider import SqlDatabaseProvider
from modules.autocount.sql_source import host_guard, host_list
from modules.autocount.sql_source.errors import SqlConnectError, SqlHostNotFound, SqlHostRefused, SqlSourceError
from modules.autocount.sql_source.host_guard import connect_target
from modules.autocount.sql_source.host_list import OFF, ON, RELAY_HOST, SHIPPED, UNREADABLE, load_policy, policy_of
from modules.autocount.sql_source.runtime import SqlSourceRuntime, build_url, open_readonly
from tests.test_autocount_sql_host_guard import REFUSED, _config, _resolver
from tests.test_integrations import _demo_headers, _platform_headers

PRIVATE = "10.20.30.40"
NAME = "sql.example.test"
CREDS = {"password": "fake-password"}
ENTRY = "/integrations/connections"


@pytest.fixture
def dns(monkeypatch):
    mapping = {NAME: [PRIVATE], "db.example.test": ["93.184.215.14"]}
    monkeypatch.setattr(socket, "getaddrinfo", _resolver(mapping))
    monkeypatch.setattr(host_guard, "_looked_at", set())
    return mapping


@pytest.fixture
def db(session_factory):
    session = session_factory()
    yield session
    session.close()


def _entry(db, hosts=RELAY_HOST, refuse=OFF, tenant_id=PLATFORM_TENANT_ID) -> Connection:
    db.query(Connection).filter_by(tenant_id=tenant_id, provider=host_list.SQL_HOSTS_PROVIDER_KEY).delete()
    row = Connection(
        tenant_id=tenant_id, provider=host_list.SQL_HOSTS_PROVIDER_KEY, type=host_list.SQL_HOSTS_CONNECTION_TYPE,
        name=host_list.TITLE, config_json={"hosts": hosts, "refuse": refuse}, credentials_json="",
    )
    db.add(row)
    db.commit()
    return row


def _sql_connection(db, host=PRIVATE, *, name="Main books", used_by="Example Trading", port="1433") -> Connection:
    conn = Connection(
        tenant_id=DEFAULT_TENANT_ID, provider="sql_database", type="erp", name=name,
        config_json=_config(host, port=port), credentials_json=encrypt_secret(CREDS),
    )
    db.add(conn)
    db.flush()
    if used_by:
        db.add(AcCompany(tenant_id=DEFAULT_TENANT_ID, connection_id=conn.id, database_name=name, name=used_by))
    db.commit()
    return conn


def _allow(client, headers, connection_id, server=f"{PRIVATE}:1433"):
    return client.post(f"/autocount/sql-hosts/not-listed/{connection_id}/allow", json={"server": server}, headers=headers)


# -- the switch --------------------------------------------------------------


@pytest.mark.parametrize("host", [PRIVATE, NAME, "127.0.0.1", "localhost"])
def test_refusing_off_saves_and_connects_as_before(db, dns, host):
    _entry(db)
    assert SqlDatabaseProvider().validate_config(_config(host)) is None
    assert build_url(_config(host), CREDS).host == host


def test_no_entry_yet_means_the_relay_name_and_refusing_off(session_factory):
    db = session_factory()
    db.query(Connection).filter_by(provider=host_list.SQL_HOSTS_PROVIDER_KEY).delete()
    db.commit()
    assert load_policy() == SHIPPED
    assert SHIPPED.entries == ("host.docker.internal",) and SHIPPED.refuse is False


def test_refusing_off_connects_by_name_even_when_the_name_does_not_resolve(db, dns):
    _entry(db)
    runtime = SqlSourceRuntime()
    assert runtime.engine_for("c1", _config("later.example.test"), CREDS).url.host == "later.example.test"
    runtime.dispose_all()


@pytest.mark.parametrize("host", [PRIVATE, NAME])
def test_refusing_on_stops_save_test_and_connect_until_the_server_is_listed(db, dns, host):
    row = _entry(db, refuse=ON)
    assert SqlDatabaseProvider().validate_config(_config(host)) == REFUSED
    result = SqlDatabaseProvider().test(_config(host), CREDS)
    assert (result.ok, result.message) == (False, REFUSED)
    with pytest.raises(SqlHostRefused):
        SqlSourceRuntime().engine_for("c1", _config(host), CREDS)

    row.config_json = {"hosts": f"{RELAY_HOST}\n{host}:1433", "refuse": ON}
    db.commit()
    assert SqlDatabaseProvider().validate_config(_config(host)) is None
    reached = []

    def factory(config, credentials):
        reached.append(build_url(config, credentials).host)
        return sa.create_engine("sqlite://")

    assert SqlDatabaseProvider().test(_config(host), CREDS, engine_factory=factory).ok
    assert reached == [host]
    assert SqlSourceRuntime().engine_for("c1", _config(host), CREDS).url.host == host
    with pytest.raises(SqlHostRefused):
        build_url(_config(host, port="1434"), CREDS)


def test_a_change_is_followed_by_the_next_connection_in_every_worker(db, dns):
    """Two runtimes stand for two workers; each keeps its engine between calls."""
    row = _entry(db, refuse=OFF)
    workers = [SqlSourceRuntime(), SqlSourceRuntime()]
    for worker in workers:
        worker.engine_for("c1", _config(PRIVATE), CREDS)
    row.config_json = {"hosts": RELAY_HOST, "refuse": ON}
    db.commit()
    for worker in workers:
        with pytest.raises(SqlHostRefused):
            worker.engine_for("c1", _config(PRIVATE), CREDS)
    row.config_json = {"hosts": PRIVATE, "refuse": ON}
    db.commit()
    for worker in workers:
        assert worker.engine_for("c1", _config(PRIVATE), CREDS)
        worker.dispose_all()


def test_an_engine_built_while_refusing_was_off_is_not_served_in_a_resolver_outage(db, dns):
    row = _entry(db, refuse=OFF)
    runtime = SqlSourceRuntime()
    runtime.engine_for("c1", _config(NAME), CREDS)
    row.config_json = {"hosts": RELAY_HOST, "refuse": ON}
    db.commit()
    dns.clear()
    with pytest.raises(SqlHostNotFound):
        runtime.engine_for("c1", _config(NAME), CREDS)
    runtime.dispose_all()


def test_a_list_that_cannot_be_read_refuses_and_says_so(monkeypatch, dns):
    def down():
        raise RuntimeError("no database")

    monkeypatch.setattr(host_list, "_session_factory", down)
    assert load_policy() == UNREADABLE
    with pytest.raises(SqlHostRefused) as err:
        build_url(_config(PRIVATE), CREDS)
    assert err.value.message == host_guard.LIST_UNREADABLE
    assert build_url(_config("db.example.test"), CREDS).host == "93.184.215.14"
    assert build_url(_config(RELAY_HOST), CREDS).host == RELAY_HOST


def _database_down(monkeypatch):
    def down():
        raise RuntimeError("no database")

    monkeypatch.setattr(host_list, "_session_factory", down)


def test_a_saved_off_stays_off_when_the_list_cannot_be_read(db, dns, monkeypatch):
    _entry(db, refuse=OFF)
    assert build_url(_config(PRIVATE), CREDS).host == PRIVATE
    _database_down(monkeypatch)
    assert build_url(_config(PRIVATE), CREDS).host == PRIVATE


def test_a_saved_on_stays_on_with_its_list_when_the_list_cannot_be_read(db, dns, monkeypatch):
    _entry(db, hosts=f"{RELAY_HOST}\n{NAME}", refuse=ON)
    assert build_url(_config(NAME), CREDS).host == NAME
    _database_down(monkeypatch)
    assert build_url(_config(NAME), CREDS).host == NAME
    with pytest.raises(SqlHostRefused) as err:
        build_url(_config(PRIVATE), CREDS)
    assert err.value.message == REFUSED


def test_the_newest_read_is_the_one_kept_and_a_later_read_wins(db, dns, monkeypatch):
    working = host_list._session_factory
    _entry(db, refuse=OFF)
    load_policy()
    _entry(db, refuse=ON)
    load_policy()
    _database_down(monkeypatch)
    assert load_policy() == host_list.HostPolicy((RELAY_HOST,), refuse=True)
    monkeypatch.setattr(host_list, "_session_factory", working)
    _entry(db, refuse=OFF)
    assert load_policy().refuse is False


def test_a_remembered_off_counts_for_ten_minutes_then_refuses(db, dns, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(host_list, "_clock", lambda: now[0], raising=False)
    working = host_list._session_factory
    _entry(db, hosts=f"{RELAY_HOST}\n{NAME}", refuse=OFF)
    load_policy()
    _database_down(monkeypatch)
    now[0] += 599
    assert build_url(_config(PRIVATE), CREDS).host == PRIVATE
    now[0] += 1  # a failed read in between does not start the time again
    with pytest.raises(SqlHostRefused) as err:
        build_url(_config(PRIVATE), CREDS)
    assert err.value.message == host_guard.LIST_UNREADABLE
    # Servers on the remembered list, and outside our network, still connect.
    assert build_url(_config(NAME), CREDS).host == NAME
    assert build_url(_config("db.example.test"), CREDS).host == "93.184.215.14"
    # A read that works brings the saved "off" back.
    monkeypatch.setattr(host_list, "_session_factory", working)
    assert build_url(_config(PRIVATE), CREDS).host == PRIVATE


def test_a_remembered_on_has_no_time_limit(db, dns, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(host_list, "_clock", lambda: now[0], raising=False)
    _entry(db, hosts=f"{RELAY_HOST}\n{NAME}", refuse=ON)
    load_policy()
    _database_down(monkeypatch)
    now[0] += 7 * 24 * 3600
    assert build_url(_config(NAME), CREDS).host == NAME
    with pytest.raises(SqlHostRefused) as err:
        build_url(_config(PRIVATE), CREDS)
    assert err.value.message == REFUSED


def _held_engine(monkeypatch, host):
    """An engine a run holds, and the hosts its driver is told to dial."""
    engine = SqlSourceRuntime().engine_for("conn-7", _config(host), CREDS)
    dialled = []

    def dial(*args, **kwargs):
        dialled.append(kwargs)
        raise RuntimeError("no server here")

    monkeypatch.setattr(engine.dialect, "connect", dial)
    return engine, dialled


def _open(engine):
    with open_readonly(engine):
        pass


def test_a_run_in_progress_checks_the_list_again_for_each_new_connection(db, dns, monkeypatch):
    _entry(db, refuse=OFF)
    engine, dialled = _held_engine(monkeypatch, PRIVATE)
    with pytest.raises(SqlConnectError):
        _open(engine)
    assert len(dialled) == 1  # off: the driver dials
    _entry(db, refuse=ON)
    with pytest.raises(SqlHostRefused) as err:
        _open(engine)
    assert err.value.message == REFUSED
    assert len(dialled) == 1


def test_a_run_in_progress_is_held_to_the_ten_minutes_too(db, dns, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(host_list, "_clock", lambda: now[0])
    _entry(db, refuse=OFF)
    engine, dialled = _held_engine(monkeypatch, PRIVATE)
    _database_down(monkeypatch)
    now[0] += 600
    with pytest.raises(SqlHostRefused) as err:
        _open(engine)
    assert err.value.message == host_guard.LIST_UNREADABLE
    assert dialled == []


def test_a_run_in_progress_dials_the_checked_address_once_refusing_is_on(db, dns, monkeypatch):
    _entry(db, refuse=OFF)
    engine, dialled = _held_engine(monkeypatch, "db.example.test")
    _entry(db, refuse=ON)
    with pytest.raises(SqlConnectError):
        _open(engine)
    assert "93.184.215.14" in str(dialled) and "db.example.test" not in str(dialled)


def test_a_slow_older_read_does_not_replace_a_newer_one(db, dns, monkeypatch):
    """Two threads: one reads "off", then the other reads the saved "on" and
    finishes first."""
    _entry(db, refuse=OFF)
    read = host_list.policy_row
    overtaken = []

    def slow(session):
        row = read(session)
        if not overtaken:
            overtaken.append(True)
            _entry(db, refuse=ON)
            assert load_policy().refuse is True
        return row

    monkeypatch.setattr(host_list, "policy_row", slow)
    load_policy()
    _database_down(monkeypatch)
    assert load_policy().refuse is True


def test_a_saved_value_this_code_does_not_know_is_not_replaced_by_an_older_off(db, dns, monkeypatch):
    row = _entry(db, refuse=OFF)
    load_policy()
    row.config_json = {"hosts": RELAY_HOST, "refuse": "maybe"}
    db.commit()
    assert load_policy() == UNREADABLE
    _database_down(monkeypatch)
    assert load_policy() == UNREADABLE


@pytest.mark.parametrize("config", [None, {}, {"hosts": "a"}, {"hosts": None, "refuse": OFF}, {"hosts": "a", "refuse": "maybe"}])
def test_a_saved_value_this_code_does_not_know_refuses(config):
    assert policy_of(config) == UNREADABLE


def test_a_row_planted_in_a_tenant_is_never_read(db, dns):
    _entry(db, refuse=ON)
    _entry(db, hosts=PRIVATE, refuse=OFF, tenant_id=DEFAULT_TENANT_ID)
    with pytest.raises(SqlHostRefused):
        build_url(_config(PRIVATE), CREDS)


def test_an_unlisted_server_is_marked_once_without_its_name(db, dns, caplog):
    _entry(db)
    runtime = SqlSourceRuntime()
    with caplog.at_level(logging.DEBUG):
        runtime.engine_for("conn-7", _config(NAME), CREDS)
        runtime.engine_for("conn-7", _config(NAME), CREDS)
        runtime.engine_for("conn-8", _config("db.example.test"), CREDS)
    marks = [r.getMessage() for r in caplog.records if "not on the list" in r.getMessage()]
    assert len(marks) == 1 and "conn-7" in marks[0]
    assert NAME not in caplog.text and PRIVATE not in caplog.text
    runtime.dispose_all()


def test_bootstrap_adds_the_entry_once_and_never_edits_it(db):
    db.query(Connection).filter_by(provider=host_list.SQL_HOSTS_PROVIDER_KEY).delete()
    assert host_list.seed_policy_row(db) is True
    row = host_list.policy_row(db)
    assert row.tenant_id == PLATFORM_TENANT_ID and policy_of(row.config_json) == SHIPPED
    row.config_json = {"hosts": PRIVATE, "refuse": ON}
    db.commit()
    assert host_list.seed_policy_row(db) is False
    assert policy_of(host_list.policy_row(db).config_json).entries == (PRIVATE,)


def _deploy(session_factory):
    from modules.autocount import bootstrap

    session = session_factory()
    try:
        bootstrap.install(session.get_bind(), session)
    finally:
        session.close()


def test_a_deploy_shortens_the_shipped_name_and_nothing_else(db, session_factory):
    assert host_list.TITLE == "AutoCount servers"
    row = _entry(db, hosts=PRIVATE, refuse=ON)
    row.name = "AutoCount servers inside our network"
    planted = _entry(db, tenant_id=DEFAULT_TENANT_ID)
    planted.name = row.name
    db.commit()
    for _ in range(2):
        _deploy(session_factory)
        db.expire_all()
        assert row.name == "AutoCount servers"
        assert row.config_json == {"hosts": PRIVATE, "refuse": ON}
        assert planted.name == "AutoCount servers inside our network"


def test_a_deploy_keeps_a_name_somebody_typed(db, session_factory):
    row = _entry(db)
    row.name = "AutoCount servers inside our network (HQ)"
    db.commit()
    _deploy(session_factory)
    db.expire_all()
    assert row.name == "AutoCount servers inside our network (HQ)"


# -- the entry on Settings > Integrations ------------------------------------


@pytest.mark.parametrize(
    "hosts,line",
    [("a b", 1), ("sql.example.test:0", 1), ("ok.example.test\n\nx:99999", 3), ("a,b", 1), ("http://a", 1), ("a:", 1), ("[fd00::1", 1), ("a:b:c", 1)],
)
def test_a_malformed_line_is_named_by_number_only(client, db, hosts, line):
    row = _entry(db)
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"hosts": hosts}}, headers=_platform_headers(client))
    assert res.status_code == 422
    assert res.json()["detail"] == f"Line {line} is not a server or server:port."


@pytest.mark.parametrize("hosts", ["", "sql.example.test", "SQL.example.test:1433", "10.20.30.40", "fd00::1", "[fd00::1]:1433", " a \n\n b:1 "])
def test_a_well_formed_list_is_saved(client, db, hosts):
    row = _entry(db)
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"hosts": hosts}}, headers=_platform_headers(client))
    assert res.status_code == 200, res.text


def test_a_tenant_admin_never_sees_or_changes_the_entry(client, db, dns):
    row, conn = _entry(db), _sql_connection(db)
    h = _demo_headers(client)
    providers = client.get("/integrations/providers", headers=h).json()
    assert host_list.SQL_HOSTS_PROVIDER_KEY not in [p["provider"] for p in providers]
    listed = client.get(ENTRY, headers=h).json()
    assert row.id not in str(listed)
    body = {"config": {"hosts": PRIVATE, "refuse": OFF}}
    calls = [
        client.get(f"{ENTRY}/{row.id}", headers=h),
        client.get(f"{ENTRY}/{row.id}/history", headers=h),
        client.patch(f"{ENTRY}/{row.id}", json=body, headers=h),
        client.post(f"{ENTRY}/{row.id}/test", json={}, headers=h),
        client.delete(f"{ENTRY}/{row.id}", headers=h),
        client.get("/autocount/sql-hosts/not-listed", headers=h),
        _allow(client, h, conn.id),
    ]
    assert [r.status_code for r in calls] == [404, 404, 404, 404, 404, 403, 403]
    created = client.post(ENTRY, json={"provider": host_list.SQL_HOSTS_PROVIDER_KEY, "name": "x", "credentials": {}, **body}, headers=h)
    assert created.status_code == 422 and "Unknown provider" in created.json()["detail"]
    assert client.get("/autocount/sql-hosts/not-listed").status_code == 401
    db.refresh(row)
    assert policy_of(row.config_json) == SHIPPED


def test_an_operator_needs_the_right_for_the_routes(client, db, session_factory):
    from app.dependencies import require_platform_permission
    from modules.autocount.routers import sql_hosts

    assert sql_hosts.MANAGE == "integrations.manage"
    for route in sql_hosts.router.routes:
        guards = [d.call.__qualname__ for d in route.dependant.dependencies]
        assert any(q.startswith(require_platform_permission.__name__) for q in guards), route.path


def test_the_not_listed_rows_and_allow(client, db, dns):
    row = _entry(db)
    used = _sql_connection(db)
    _sql_connection(db, name="Old books", used_by=None, host="gone.example.test")
    _sql_connection(db, name="Hosted books", host="db.example.test")
    h = _platform_headers(client)
    rows = client.get("/autocount/sql-hosts/not-listed", headers=h).json()
    by_name = {r["connectionName"]: r for r in rows}
    assert set(by_name) == {"Main books", "Old books"}
    main = by_name["Main books"]
    assert main["companies"] == ["Example Trading"] and main["server"] == f"{PRIVATE}:1433"
    assert main["inUse"] is True and main["reason"] == "internal" and main["workspace"]
    assert by_name["Old books"]["inUse"] is False and by_name["Old books"]["reason"] == "not_found"

    assert _allow(client, h, used.id).status_code == 204
    assert _allow(client, h, used.id).status_code == 204
    db.refresh(row)
    assert row.config_json == {"hosts": f"{RELAY_HOST}\n{PRIVATE}:1433", "refuse": OFF}
    rows = client.get("/autocount/sql-hosts/not-listed", headers=h).json()
    assert [r["connectionName"] for r in rows] == ["Old books"]
    history = client.get(f"{ENTRY}/{row.id}/history", headers=h).json()["data"]
    assert len(history) == 1 and history[0]["fields"] == ["Allowed servers"] and history[0]["who"]
    assert PRIVATE not in str(history)


def test_the_not_listed_rows_take_the_same_number_of_queries_however_many_there_are(client, db, dns):
    _entry(db)
    h = _platform_headers(client)
    engine, count = db.get_bind(), []

    def counted(*_args):
        count.append(1)

    def read(expected):
        count.clear()
        sa.event.listen(engine, "before_cursor_execute", counted)
        try:
            res = client.get("/autocount/sql-hosts/not-listed", headers=h)
        finally:
            sa.event.remove(engine, "before_cursor_execute", counted)
        assert len(res.json()) == expected
        return len(count)

    _sql_connection(db, name="Books 0", used_by="Example 0")
    one = read(1)
    for i in range(1, 13):
        _sql_connection(db, name=f"Books {i}", used_by=f"Example {i}", host=f"10.20.31.{i}")
    assert one > 0 and read(13) == one


def test_allow_takes_only_an_accounting_database_connection(client, db, dns):
    row = _entry(db)
    h = _platform_headers(client)
    for wrong in (row.id, "missing"):
        assert _allow(client, h, wrong).status_code == 404


def test_the_switch_cannot_go_on_while_a_connection_in_use_is_not_listed(client, db, dns):
    row, conn = _entry(db), _sql_connection(db)
    h = _platform_headers(client)
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": ON}}, headers=h)
    assert res.status_code == 409
    assert '"Main books" (Example Trading)' in res.json()["detail"] and PRIVATE not in res.text
    db.refresh(row)
    assert policy_of(row.config_json).refuse is False
    assert client.get(f"{ENTRY}/{row.id}/history", headers=h).json()["data"] == []

    _allow(client, h, conn.id)
    assert client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": ON}}, headers=h).status_code == 200
    # While it is on, taking that server off again is refused the same way.
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"hosts": RELAY_HOST}}, headers=h)
    assert res.status_code == 409 and "Main books" in res.json()["detail"]
    # Turning it off always works.
    assert client.patch(f"{ENTRY}/{row.id}", json={"config": {"hosts": RELAY_HOST, "refuse": OFF}}, headers=h).status_code == 200


@pytest.mark.parametrize("where", ["line_notes_connection_id", "task"])
def test_a_line_notes_or_task_connection_is_in_use_too(client, db, dns, where):
    row = _entry(db)
    conn = _sql_connection(db, used_by=None)
    company = AcCompany(tenant_id=DEFAULT_TENANT_ID, connection_id="another", database_name="AED_X", name="Example Trading")
    db.add(company)
    db.flush()
    if where == "task":
        db.add(AcEntityConfig(tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type="customer",
                              source_config={"connectionId": conn.id}))
    else:
        setattr(company, where, conn.id)
    db.commit()
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": ON}}, headers=_platform_headers(client))
    assert res.status_code == 409 and "Example Trading" in res.json()["detail"]


def test_an_unused_connection_does_not_hold_the_switch(client, db, dns):
    row = _entry(db)
    _sql_connection(db, used_by=None)
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": ON}}, headers=_platform_headers(client))
    assert res.status_code == 200, res.text


def test_a_connection_already_refused_does_not_block_another_edit(client, db, dns):
    row, _conn = _entry(db, refuse=ON), _sql_connection(db)
    res = client.patch(f"{ENTRY}/{row.id}", json={"config": {"hosts": f"{RELAY_HOST}\nother.example.test"}}, headers=_platform_headers(client))
    assert res.status_code == 200, res.text


def test_the_entry_cannot_go_while_refusing_is_on(client, db):
    row = _entry(db, refuse=ON)
    h = _platform_headers(client)
    assert client.delete(f"{ENTRY}/{row.id}", headers=h).status_code == 409
    client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": OFF}}, headers=h)
    assert client.delete(f"{ENTRY}/{row.id}", headers=h).status_code == 204


def test_check_connections_names_what_is_not_listed(client, db, dns):
    row, conn = _entry(db), _sql_connection(db)
    h = _platform_headers(client)
    body = client.post(f"{ENTRY}/{row.id}/test", json={}, headers=h).json()
    assert body["ok"] is False and "Main books" in body["message"] and PRIVATE not in body["message"]
    _allow(client, h, conn.id)
    assert client.post(f"{ENTRY}/{row.id}/test", json={}, headers=h).json()["ok"] is True


# -- nothing prints a server -------------------------------------------------

SECRET_NAME = "made-up-server.example.test"


def test_a_driver_error_reaches_neither_the_log_nor_the_chain(db, dns, monkeypatch, caplog):
    _entry(db)
    runtime = SqlSourceRuntime()
    driver_text = f'server at "{SECRET_NAME}" ({PRIVATE}), port 1433 failed ({PRIVATE}:1433) fd00::5 user ro'

    class Down:
        def connect(self):
            raise sa.exc.OperationalError("connect", {}, Exception(driver_text))

    monkeypatch.setattr(runtime, "engine_for", lambda *a, **k: Down())
    with caplog.at_level(logging.DEBUG):
        try:
            with runtime.readonly_connection("c1", _config(f"{SECRET_NAME}\\A2006"), CREDS):
                raise AssertionError("must not connect")
        except SqlConnectError as exc:
            logging.getLogger("caller").exception("run failed")
            assert SECRET_NAME not in str(exc) and PRIVATE not in str(exc)
    assert "SQL source database error" in caplog.text and "port 1433 failed" in caplog.text
    for value in (SECRET_NAME, PRIVATE, "fd00::5"):
        assert value not in caplog.text


@pytest.mark.parametrize("refuse", [ON, OFF])
def test_a_refused_or_missing_server_is_in_no_message_or_log(db, dns, caplog, refuse):
    dns[SECRET_NAME] = [PRIVATE]
    _entry(db, refuse=refuse)
    with caplog.at_level(logging.DEBUG):
        for host in (SECRET_NAME, "missing-" + SECRET_NAME):
            try:
                SqlSourceRuntime().engine_for("c1", _config(host), CREDS)
            except SqlSourceError as exc:
                assert SECRET_NAME not in str(exc) and PRIVATE not in str(exc)
    assert SECRET_NAME not in caplog.text and PRIVATE not in caplog.text


def test_a_rename_with_the_list_in_one_save_keeps_the_name(client, db, dns):
    row = _entry(db)
    body = {"name": "Our servers", "config": {"hosts": f"{RELAY_HOST}\nsql.example.test", "refuse": OFF}}
    res = client.patch(f"{ENTRY}/{row.id}", json=body, headers=_platform_headers(client))
    assert res.status_code == 200 and res.json()["name"] == "Our servers"
    db.refresh(row)
    assert row.name == "Our servers"


# One text that a driver reads as two servers, or an address with a scope.
TWO_SERVERS = [
    "93.184.215.14\\,10.20.30.40",
    f"{RELAY_HOST}\\,10.20.30.40",
    "93.184.215.14\\x,10.20.30.40",
    "93.184.215.14,10.20.30.40",
    "2606:4700::1%x,10.20.30.40",
    "good.example.test\n10.20.30.40",
    "good.example.test\u202810.20.30.40",
]


@pytest.mark.parametrize("db_type", ["postgresql", "mssql", "mysql"])
@pytest.mark.parametrize("host", TWO_SERVERS)
def test_a_host_that_is_not_one_server_is_refused_and_never_listed(client, db, dns, host, db_type):
    from modules.autocount.sql_source.host_guard import MALFORMED_HOST, save_error

    row = _entry(db, refuse=ON)
    with pytest.raises(SqlHostRefused):
        connect_target(host, 5432, db_type)
    assert save_error(host, 5432) == MALFORMED_HOST

    _entry(db)
    conn = _sql_connection(db, host)
    h = _platform_headers(client)
    [shown] = client.get("/autocount/sql-hosts/not-listed", headers=h).json()
    assert shown["reason"] == "not_a_server"
    assert shown["server"] == f"{host}:1433"
    assert _allow(client, h, conn.id, shown["server"]).status_code == 409
    row = host_list.policy_row(db)
    db.refresh(row)
    assert policy_of(row.config_json) == SHIPPED
    assert client.patch(f"{ENTRY}/{row.id}", json={"config": {"refuse": ON}}, headers=h).status_code == 409


def test_an_instance_name_still_connects_to_the_checked_address(db, dns):
    _entry(db, refuse=ON)
    assert connect_target("93.184.215.14\\BOOKS_1", 1433, "mssql") == ("93.184.215.14\\BOOKS_1", {})
    assert connect_target("93.184.215.14\\BOOKS_1", 5432, "postgresql")[1] == {"hostaddr": "93.184.215.14"}


def test_allow_takes_only_the_server_the_operator_saw(client, db, dns):
    row, conn = _entry(db), _sql_connection(db)
    conn.config_json = {**conn.config_json, "host": "10.20.30.99"}
    db.commit()
    assert _allow(client, _platform_headers(client), conn.id).status_code == 409
    db.refresh(row)
    assert policy_of(row.config_json) == SHIPPED


def test_a_name_that_is_not_found_cannot_be_allowed(client, db, dns):
    _entry(db)
    conn = _sql_connection(db, "gone.example.test")
    assert _allow(client, _platform_headers(client), conn.id, "gone.example.test:1433").status_code == 409


def test_the_callers_read_ends_before_the_list_is_read(db, monkeypatch):
    """The list needs a pool slot of its own: a full pool must not read as refuse."""
    from modules.autocount.sql_source import host_guard

    order = []
    monkeypatch.setattr(host_guard, "release_read_transactions", lambda: order.append("released"))
    monkeypatch.setattr(host_guard, "load_policy", lambda: order.append("read") or SHIPPED)
    connect_target(PRIVATE, 1433, "mssql")
    assert order == ["released", "read"]
