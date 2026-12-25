"""What keeps the suite fast (tests/conftest.py), and that none of it reaches
production or lets one test see another test's rows."""
import bcrypt
from sqlalchemy import Column, Integer, MetaData, Table, event, insert, select
from sqlalchemy.engine.default import CacheStats

from app.security import hash_password, verify_password
from tests.conftest import REAL_GENSALT, _new_test_engine


def test_production_hashes_at_work_factor_12(monkeypatch):
    monkeypatch.setattr(bcrypt, "gensalt", REAL_GENSALT)
    hashed = hash_password("Str0ng!pass")
    assert hashed.startswith("$2b$12$")
    assert verify_password("Str0ng!pass", hashed)


def test_the_suite_hashes_at_the_lowest_work_factor():
    """Red when the conftest setting is lost: each login would cost ~0.3 s again."""
    assert hash_password("Str0ng!pass").startswith("$2b$04$")


def test_a_new_test_engine_reuses_compiled_sql_but_no_rows():
    """Red when each engine compiles for itself: every test would compile the
    same statements again. The schema name still follows each engine's own map."""
    table = Table("speed_probe", MetaData(schema="app_probe"), Column("id", Integer))
    seen = []

    for schema in ("first", "second"):
        engine = _new_test_engine({"app_probe": schema})

        def record(conn, cursor, statement, parameters, context, executemany):
            seen.append((statement, context.cache_hit))

        table.create(engine)
        event.listen(engine, "before_cursor_execute", record)
        with engine.begin() as conn:
            assert conn.execute(select(table)).all() == []
            conn.execute(insert(table).values(id=1))
        engine.dispose()

    (first_sql, first_hit), _, (second_sql, second_hit), _ = seen
    assert "first.speed_probe" in first_sql and "second.speed_probe" in second_sql
    assert first_hit is CacheStats.CACHE_MISS
    assert second_hit is CacheStats.CACHE_HIT
