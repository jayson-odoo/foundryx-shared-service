"""First platform operator CLI (SS-SEED-PROD-GATE).

Prod boots seed no users, so the first operator is created once, explicitly,
with ``python -m scripts.create_platform_operator <email>``. The password comes
from ``PLATFORM_OPERATOR_PASSWORD`` or an interactive prompt (never a literal),
and the command refuses when the platform tenant already has a user.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.seed as seed
from app.database import Base
from app.models import PLATFORM_TENANT_ID, User
from app.security import verify_password
from scripts import create_platform_operator as cli

GOOD = "Str0ng-Operator!"


@pytest.fixture
def factory():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    Factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    db = Factory()
    # Reference data a real boot (bootstrap_db) already seeded.
    seed.seed_statuses(db)
    seed.seed_tenant_transitions(db)
    seed.seed_platform_tenant(db)
    seed.seed_permissions(db)
    seed.seed_platform_admin(db)
    db.commit()
    db.close()
    return Factory


def _operators(factory):
    db = factory()
    try:
        return db.query(User).filter(User.tenant_id == PLATFORM_TENANT_ID).all()
    finally:
        db.close()


def test_creates_operator_from_env_password(factory, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    code = cli.main(["Ops@Example.com", "--name", "Ops"], session_factory=factory)
    assert code == 0
    [op] = _operators(factory)
    assert op.email == "ops@example.com"
    assert op.name == "Ops"
    assert verify_password(GOOD, op.password)
    assert [r.name for r in op.roles] == [seed.PLATFORM_ADMIN_ROLE]


def test_prompts_when_env_unset(factory, monkeypatch):
    monkeypatch.delenv("PLATFORM_OPERATOR_PASSWORD", raising=False)
    answers = iter([GOOD, GOOD])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["ops@example.com"], session_factory=factory) == 0
    [op] = _operators(factory)
    assert verify_password(GOOD, op.password)


def test_prompt_mismatch_refuses(factory, monkeypatch):
    monkeypatch.delenv("PLATFORM_OPERATOR_PASSWORD", raising=False)
    answers = iter([GOOD, GOOD + "x"])
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": next(answers))
    assert cli.main(["ops@example.com"], session_factory=factory) != 0
    assert _operators(factory) == []


@pytest.mark.parametrize("bad", ["no-at-sign", "ops@localhost", "o ps@example.com", "ops@example.test"])
def test_invalid_email_refuses(factory, monkeypatch, bad):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    assert cli.main([bad], session_factory=factory) != 0
    assert _operators(factory) == []


def test_weak_password_refuses(factory, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", "short")
    assert cli.main(["ops@example.com"], session_factory=factory) != 0
    assert _operators(factory) == []


def test_refuses_when_an_operator_exists(factory, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    assert cli.main(["first@example.com"], session_factory=factory) == 0
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", "An0ther-Pass!")
    assert cli.main(["second@example.com"], session_factory=factory) != 0
    [op] = _operators(factory)
    assert op.email == "first@example.com"
    assert verify_password(GOOD, op.password)


def test_no_password_literal_in_cli_module():
    import inspect

    source = inspect.getsource(cli)
    assert "getpass" in source
    assert "PLATFORM_OPERATOR_PASSWORD" in source


def test_refuses_before_prompting_when_operator_exists(factory, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    assert cli.main(["first@example.com"], session_factory=factory) == 0
    monkeypatch.delenv("PLATFORM_OPERATOR_PASSWORD")

    def _no_prompt(prompt=""):
        raise AssertionError("prompted although an operator exists")

    monkeypatch.setattr(cli.getpass, "getpass", _no_prompt)
    assert cli.main(["second@example.com"], session_factory=factory) != 0


def test_dev_seed_leaves_cli_operator_alone(factory, monkeypatch):
    from app.config import settings

    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    assert cli.main(["first@example.com"], session_factory=factory) == 0
    monkeypatch.setattr(settings, "seed_demo_users", True)
    monkeypatch.setattr(settings, "environment", "development")
    monkeypatch.setattr(settings, "seed_demo_password", "Dev-Seed-Pass-1")
    monkeypatch.setattr(settings, "seed_platform_admin_password", "Dev-Op-Pass-2")
    monkeypatch.setattr(settings, "platform_smtp_host", "")
    monkeypatch.setattr(settings, "platform_llm_api_key", "")
    db = factory()
    try:
        seed.seed_all(db)
    finally:
        db.close()
    [op] = _operators(factory)
    assert op.email == "first@example.com"
    assert verify_password(GOOD, op.password)


# ── s10: on Postgres the platform tenant lock failed with "FOR UPDATE cannot
# be applied to the nullable side of an outer join". Tenant.status is a
# joined-eager relationship (LEFT OUTER JOIN statuses), so the lock must name
# the tenants table only. SQLite drops FOR UPDATE, hence the two tests below:
# the SQL as Postgres would get it (always runs) and a real Postgres run
# (TEST_POSTGRES_URL, like test_autocount_write_back_po_lock; CI has none). ──

import os  # noqa: E402

from sqlalchemy import event  # noqa: E402
from sqlalchemy.dialects import postgresql  # noqa: E402

PG_URL = os.environ.get("TEST_POSTGRES_URL")


def test_every_lock_over_an_outer_join_names_its_table(factory, monkeypatch):
    monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
    locks = []

    def wrapped():
        db = factory()

        @event.listens_for(db, "do_orm_execute")
        def _record(state):
            if state.is_select:
                sql = " ".join(str(state.statement.compile(dialect=postgresql.dialect())).split())
                if "FOR UPDATE" in sql:
                    locks.append(sql)

        return db

    assert cli.main(["ops@example.com"], session_factory=wrapped) == 0
    assert locks, "the platform tenant is locked before the operator check"
    for sql in locks:
        if "OUTER JOIN" in sql:
            assert sql.endswith("FOR UPDATE OF tenants"), sql


@pytest.mark.skipif(not PG_URL, reason="TEST_POSTGRES_URL unset (CI has no Postgres)")
def test_creates_the_first_operator_on_postgres(monkeypatch):
    engine = create_engine(PG_URL)
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        Factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        db = Factory()
        seed.seed_statuses(db)
        seed.seed_tenant_transitions(db)
        seed.seed_platform_tenant(db)
        seed.seed_permissions(db)
        seed.seed_platform_admin(db)
        db.commit()
        db.close()
        monkeypatch.setenv("PLATFORM_OPERATOR_PASSWORD", GOOD)
        assert cli.main(["ops@example.com"], session_factory=Factory) == 0
        assert [op.email for op in _operators(Factory)] == ["ops@example.com"]
        assert cli.main(["second@example.com"], session_factory=Factory) == 1
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()
