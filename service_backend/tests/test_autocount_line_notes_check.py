"""Plan 73 B2: the release guard ``python -m modules.autocount.write_back.admin check-line-notes``.

For every active company with a write connection (all tenants) the line notes source is resolved exactly as a write
resolves it (``WriteFrame._line_notes_source``) and one tiny read-only probe runs through it. One line per company:
its id and OK / NO_CONNECTION / HOST_REFUSED / HOST_NOT_FOUND / CONNECT / QUERY / READ_FAILED, never a host, database name, value or credential. Exit 0 when all OK or
no company can write; 1 otherwise. The deploy runs it in the NEW backend container before the swap.
"""
from __future__ import annotations

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount.write_back import admin
from modules.autocount.write_back.frame import WriteFrame
from modules.autocount.write_back.line_notes import SqlDocDb
from tests.test_autocount_write_back_operations import OpHarness, World, db, h  # noqa: F401
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

REAL_SOURCE = WriteFrame._line_notes_source  # the conftest default patches the class per test; keep the real one
SECRET_HOST = "db-secret-host.internal"


@pytest.fixture(autouse=True)
def _session_factory(h, monkeypatch):
    """The CLI opens its own session: hand it the test one."""
    monkeypatch.setattr(WriteFrame, "_line_notes_source", REAL_SOURCE)
    import app.database as database

    class _Session:
        def __enter__(self):
            return h.db

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(database, "SessionLocal", lambda: _Session())


def _sql_conn(h, name="Own source"):
    conn = Connection(tenant_id=DEFAULT_TENANT_ID, provider="sql_database", type="database", name=name,
                      config_json={"dbType": "mssql", "host": SECRET_HOST, "database": "AED_SECRET"},
                      credentials_json=encrypt_secret({"password": "pw-secret-1"}), is_active=True)
    h.db.add(conn)
    h.db.commit()
    return conn


def _company(h, *, write=True, notes_id=None, source_id=None):
    h.company.write_connection_id = h.conn.id if write else None
    h.company.line_notes_connection_id = notes_id
    if source_id is not None:
        h.company.connection_id = source_id
    h.db.commit()


def test_no_write_enabled_company_exits_0(h, capsys):
    _company(h, write=False)
    assert admin.main(["check-line-notes"]) == 0


def test_a_write_company_without_a_source_is_no_connection_but_exit_0(h, capsys):
    _company(h, notes_id=None)  # its own source connection is the hapi one: legacy mode, a warning only
    assert admin.main(["check-line-notes"]) == 0
    out = capsys.readouterr().out
    assert f"{h.company.id} NO_CONNECTION" in out


def test_a_probe_that_raises_is_read_failed_and_exit_1(h, monkeypatch, capsys):
    _company(h, notes_id=_sql_conn(h).id)

    def boom(self):
        raise RuntimeError(f"cannot reach {SECRET_HOST}")

    monkeypatch.setattr(SqlDocDb, "probe", boom)
    assert admin.main(["check-line-notes"]) == 1
    out = capsys.readouterr().out
    assert f"{h.company.id} READ_FAILED" in out
    assert SECRET_HOST not in out and "AED_SECRET" not in out and "pw-secret-1" not in out


def test_a_probe_that_answers_false_is_read_failed(h, monkeypatch, capsys):
    _company(h, notes_id=_sql_conn(h).id)
    monkeypatch.setattr(SqlDocDb, "probe", lambda self: False)
    assert admin.main(["check-line-notes"]) == 1


def test_an_ok_probe_is_exit_0_and_prints_ok_without_the_connection_config(h, monkeypatch, capsys):
    _company(h, notes_id=_sql_conn(h).id)
    monkeypatch.setattr(SqlDocDb, "probe", lambda self: True)
    assert admin.main(["check-line-notes"]) == 0
    out = capsys.readouterr().out
    assert f"{h.company.id} OK" in out
    assert SECRET_HOST not in out and "AED_SECRET" not in out and "pw-secret-1" not in out


def test_an_inactive_company_is_not_checked(h, capsys):
    _company(h)
    h.company.is_active = False
    h.db.commit()
    assert admin.main(["check-line-notes"]) == 0


def test_the_probe_statements_are_two_tiny_selects():
    from modules.autocount.write_back import line_notes as ln

    assert str(ln._PROBE_HEADER) == "SELECT TOP 1 DocKey FROM PO"
    assert str(ln._PROBE_ROWS) == "SELECT TOP 1 DtlKey FROM PODTL"


# -- AUTOCOUNT-HOSTS-AGAIN: the release that #452 stopped, and the word that says why --------------------------------

PRIVATE = "10.20.30.40"


@pytest.fixture
def source(h, monkeypatch):
    """The company's own source is a SQL connection; the driver is a local file database with the two tables."""
    import socket

    import sqlalchemy as sa

    from modules.autocount.sql_source.runtime import RUNTIME
    from modules.autocount.write_back import line_notes as ln
    from tests.test_autocount_sql_host_guard import _resolver

    names: dict = {}
    monkeypatch.setattr(socket, "getaddrinfo", _resolver(names))
    real = sa.create_engine
    state = {"tables": True, "answers": True}

    def fake(url, **_kwargs):
        engine = real("sqlite://", poolclass=sa.pool.StaticPool, connect_args={"check_same_thread": False})
        if not state["answers"]:
            def refuse(*_a, **_k):
                raise sa.exc.OperationalError("connect", {}, Exception(f"no answer from {url.host}"))

            monkeypatch.setattr(engine, "connect", refuse)
        elif state["tables"]:
            with engine.begin() as conn:
                conn.exec_driver_sql("CREATE TABLE PO (DocKey INTEGER)")
                conn.exec_driver_sql("CREATE TABLE PODTL (DtlKey INTEGER)")
        return engine

    monkeypatch.setattr(sa, "create_engine", fake)
    monkeypatch.setattr(ln, "_PROBE_HEADER", sa.text("SELECT DocKey FROM PO LIMIT 1"))
    monkeypatch.setattr(ln, "_PROBE_ROWS", sa.text("SELECT DtlKey FROM PODTL LIMIT 1"))

    def build(host, *, refuse=False):
        from tests.test_autocount_sql_host_list import _entry

        _entry(h.db, refuse="on" if refuse else "off")
        conn = _sql_conn(h)
        conn.config_json = {"dbType": "mssql", "host": host, "port": "1433", "database": "AED_SECRET", "username": "ro"}
        _company(h, source_id=conn.id)
        return state, names

    yield build
    RUNTIME.dispose_all()


def _code(h, capsys):
    exit_code = admin.main(["check-line-notes"])
    out = capsys.readouterr()
    text = out.out + out.err
    assert SECRET_HOST not in text and PRIVATE not in text and "AED_SECRET" not in text
    return exit_code, out.out.split()[-1]


@pytest.mark.parametrize("entry", ["saved, refusing off", "not there yet"])
def test_the_failed_release_replayed_passes_as_shipped(h, source, capsys, entry):
    """A writing company saved with a private address nobody listed: #452 stopped the release here."""
    source(PRIVATE)
    if entry == "not there yet":
        h.db.query(Connection).filter_by(provider="autocount_sql_hosts").delete()
        h.db.commit()
    assert _code(h, capsys) == (0, "OK")


def test_the_same_release_fails_with_its_reason_when_refusing_is_on(h, source, capsys):
    source(PRIVATE, refuse=True)
    assert _code(h, capsys) == (1, "HOST_REFUSED")


@pytest.mark.parametrize("refuse", [True, False])
def test_a_server_name_that_does_not_resolve(h, source, capsys, refuse):
    state, _names = source(SECRET_HOST, refuse=refuse)
    state["answers"] = False
    assert _code(h, capsys) == (1, "HOST_NOT_FOUND")


def test_a_server_that_does_not_answer(h, source, capsys):
    state, names = source(SECRET_HOST)
    names[SECRET_HOST] = [PRIVATE]
    state["answers"] = False
    assert _code(h, capsys) == (1, "CONNECT")


def test_a_database_without_the_tables(h, source, capsys):
    state, _names = source(PRIVATE)
    state["tables"] = False
    assert _code(h, capsys) == (1, "QUERY")


def test_a_check_that_cannot_start_prints_the_error_class_only(h, monkeypatch, capsys):
    def boom(_db):
        raise RuntimeError(f"cannot reach {SECRET_HOST}")

    monkeypatch.setattr(admin, "check_line_notes", boom)
    assert _code(h, capsys) == (1, "RuntimeError")
