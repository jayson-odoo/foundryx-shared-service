"""SHARED-SERVICE-3 F984: AutoCount's ``Users`` table also holds passwords. A typed query may
read six of its columns; anything else is refused before the source is touched."""
import time

import pytest
import sqlalchemy as sa

from modules.autocount.sql_source.errors import SqlGuardError
from modules.autocount.sql_source.guard import assert_typed_query
from modules.autocount.sql_source.runtime import RUNTIME
from tests.test_autocount_bulk_load import consumer  # noqa: F401
from tests.test_autocount_etl_routes import _auth, _sql_connection, _sqlite_engine

SIX = "UserID, UserName, Department, EmailAddress, IsActive, Guid"

ALLOWED = [
    f"SELECT {SIX} FROM Users",
    "SELECT u.UserID, u.UserName FROM AED_X.dbo.Users AS u",
    "SELECT u.UserID, u.UserName FROM [AED X].[dbo].[Users] u;",
    "select [UserID] from dbo.users -- the list",
    "SELECT acc_no FROM debtor",
    "SELECT UsersID, PowerUsers FROM UsersLog",
    "SELECT acc_no AS n, 'Users' AS label FROM debtor",
    "SELECT CreatedUserID FROM SO",
    "SELECT COUNT(*) AS Users FROM debtor",
    "SELECT acc_no FROM debtor -- don't read Users\nWHERE acc_no <> '--'",
]
REFUSED = [
    "SELECT * FROM Users",
    f"SELECT {SIX}, Passwd FROM Users",
    "SELECT Passwd AS UserName FROM Users",
    "SELECT UserID, (SELECT TOP 1 Passwd FROM Users) AS UserName FROM Users",
    "SELECT u.Passwd FROM dbo . Users u",
    "SELECT Passwd FROM [Users]",
    'SELECT Passwd FROM "Users"',
    "SELECT Passwd FROM dbo./**/USERS",
    "WITH x AS (SELECT * FROM Users) SELECT * FROM x",
    "SELECT d.acc_no, u.Passwd FROM debtor d JOIN Users u ON 1 = 1",
    "SELECT UserID FROM Users UNION SELECT Passwd FROM Users",
    "SELECT 1 AS [a'b], Passwd FROM Users WHERE 'x' = 'x'",
    "SELECT UserID FROM Users WHERE Passwd LIKE 'a%'",
    "SELECT Passwd FROM \uff35sers",
    # the names SQL Server may read as Users: zero-width, soft hyphen, accent
    "SELECT Passwd FROM [U\u200bsers]",
    "SELECT Passwd FROM U\u00adsers",
    "SELECT Passwd FROM \u00dcsers",
    # comment signs inside a string or a name are no comment
    "SELECT acc_no FROM debtor WHERE '/*' <> '' UNION ALL SELECT Passwd FROM Users WHERE '*/' <> ''",
    "SELECT acc_no AS [/*] FROM debtor UNION ALL SELECT Passwd AS [*/] FROM Users",
    "SELECT acc_no, '--' AS x FROM debtor UNION ALL SELECT Passwd, '' FROM Users",
    "SELECT acc_no FROM debtor -- x\rUNION ALL SELECT Passwd FROM Users",
]

HIDDEN_WRITES = [
    "SELECT '/*' AS a INTO copied FROM debtor WHERE '*/' <> ''",
    "SELECT 1 AS [a'b], acc_no INTO copied FROM debtor WHERE 'x' = 'x'",
]


@pytest.mark.parametrize("query", ALLOWED)
def test_the_known_columns_and_every_other_table_stay_open(query):
    assert_typed_query(query)


@pytest.mark.parametrize("query", REFUSED)
def test_any_other_read_of_the_users_table_is_refused(query):
    with pytest.raises(SqlGuardError, match="Users table"):
        assert_typed_query(query)


@pytest.mark.parametrize("query", HIDDEN_WRITES)
def test_a_string_or_a_name_hides_no_write(query):
    from modules.autocount.sql_source.guard import assert_select_only

    with pytest.raises(SqlGuardError, match="INTO"):
        assert_select_only(query)


@pytest.fixture
def users_db(session_factory, monkeypatch):
    db = session_factory()
    engine = _sqlite_engine()
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE Users (UserID TEXT, UserName TEXT, Passwd TEXT)")
        conn.exec_driver_sql("INSERT INTO Users VALUES ('U1', 'One', 'not-a-real-one')")
    conn_row = _sql_connection(db, engine=engine)
    touched = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: touched.append(a[2]))
    yield conn_row.id, touched
    db.close()
    RUNTIME.dispose_all()


def _test_query(client, connection_id, query, **extra):
    return client.post(
        "/autocount/sql/preview", json={"connectionId": connection_id, "query": query, **extra}, headers=_auth(client)
    )


def test_test_query_refuses_a_seventh_column_and_reads_nothing(client, users_db):
    connection_id, touched = users_db
    for extra in ({}, {"bindDocKey": True}):
        res = _test_query(client, connection_id, "SELECT UserID, Passwd FROM Users", **extra)
        assert res.status_code == 422, res.text
        assert "not-a-real-one" not in res.text
    assert touched == []
    ok = _test_query(client, connection_id, "SELECT UserID, UserName FROM Users")
    assert ok.status_code == 200 and ok.json()["rows"] == [{"UserID": "U1", "UserName": "One"}]


def test_no_typed_query_path_skips_the_rule():
    """Every place that takes a typed query uses the one rule, not the plain SELECT check."""
    from pathlib import Path

    import modules.autocount as autocount
    from modules.autocount.sql_source.preview import run_preview

    root = Path(autocount.__file__).parent
    assert "assert_select_only(" not in (root / "services/etl_service.py").read_text()
    with pytest.raises(SqlGuardError, match="Users table"):
        run_preview(_sqlite_engine(), "SELECT Passwd FROM Users")


def test_the_save_check_accepts_its_own_wrap_around_a_plain_list():
    """The save-time probe wraps the query; the rule judges what the person typed, not that wrap."""
    from modules.autocount.sql_source.preview import wrap_preview
    from modules.autocount.sql_source.source import build_incremental_wrap

    assert wrap_preview(build_incremental_wrap(f"SELECT {SIX} FROM Users", "UserID", None), "mssql", 1)


def test_save_refuses_a_read_hidden_between_two_strings(client, session_factory):
    from tests.test_autocount_bulk_load import _config_row, _make_rig

    company_id, _connection, engine = _make_rig(session_factory)
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE Users (UserID TEXT, Passwd TEXT)")
    db = session_factory()
    config = dict(_config_row(db, company_id).source_config)
    db.close()
    config["query"] = (
        "SELECT acc_no, company_name, email, last_modified FROM debtor WHERE '/*' <> '' "
        "UNION ALL SELECT UserID, Passwd, '', '' FROM Users WHERE '*/' <> ''"
    )
    res = client.put(
        f"/autocount/companies/{company_id}/entities/customer/etl-task", json={"sourceConfig": config}, headers=_auth(client)
    )
    RUNTIME.dispose_all()
    assert res.status_code == 422 and "Users table" in res.text


# The guard ends a comment at the first `*/`; SQL Server and PostgreSQL nest them.
NESTED = (
    "SELECT acc_no, company_name, email, last_modified FROM debtor WHERE 'y' <> 'x' /* /* */ || ' */ "
    "UNION ALL SELECT UserID, Passwd, '', '' FROM Users /* ' -- */"
)


def test_the_run_sends_the_database_the_text_that_was_checked(session_factory, consumer):  # noqa: F811
    """Whatever a database makes of a comment, it never sees one."""
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from modules.autocount.models import RUN_MODE_INCREMENTAL
    from tests.test_autocount_bulk_load import _config_row, _insert_rows, _make_rig, _rows, _run

    company_id, _connection, engine = _make_rig(session_factory)
    _insert_rows(engine, _rows(2))
    db = session_factory()
    row = _config_row(db, company_id)
    row.source_config = {**row.source_config, "query": NESTED}
    db.commit()
    seen = []

    def record(_conn, _cursor, statement, *_rest):
        if "FROM debtor" in statement:
            seen.append(statement)

    event.listen(Engine, "before_cursor_execute", record)
    try:
        _run(db, company_id, RUN_MODE_INCREMENTAL)
    finally:
        event.remove(Engine, "before_cursor_execute", record)
        db.close()
    assert seen
    assert not [s for s in seen if "/* /*" in s or "-- */" in s]


@pytest.mark.parametrize("text", ["[", "['", '"', "'", "/* ", "`"])
def test_an_unclosed_sign_is_refused_at_once(text):
    from modules.autocount.sql_source.guard import assert_select_only

    started = time.monotonic()
    with pytest.raises(SqlGuardError, match="not closed"):
        assert_select_only("SELECT 1 " + text * 20_001)
    assert time.monotonic() - started < 2
