"""Demo/operator user seeding is gated to non-prod (SS-SEED-PROD-GATE).

``seed_all`` runs on every boot (bootstrap_db via start.sh). It must never
create login accounts unless an explicit non-prod flag is set, must never use
a password literal from the repo, and must leave existing users untouched.
Reference data (tenants, statuses, permissions, roles) keeps seeding as before.
"""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.seed as seed
from app.config import settings
from app.database import Base
from app.models import DEFAULT_TENANT_ID, PLATFORM_TENANT_ID, Role, Tenant, User
from app.security import hash_password, verify_password


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()


@pytest.fixture
def gate(monkeypatch):
    """Restore the seeding settings after each test."""
    for name in (
        "seed_demo_users",
        "seed_demo_password",
        "seed_platform_admin_password",
        "environment",
    ):
        monkeypatch.setattr(settings, name, getattr(settings, name))
    monkeypatch.setattr(settings, "platform_smtp_host", "")
    monkeypatch.setattr(settings, "platform_llm_api_key", "")
    return settings


def test_flag_unset_creates_no_users_but_reference_data_seeds(db, gate):
    gate.seed_demo_users = False
    seed.seed_all(db)

    assert db.query(User).count() == 0
    # Reference data unchanged: tenants + roles (incl. Platform Admin) exist.
    assert db.query(Tenant).filter(Tenant.id == DEFAULT_TENANT_ID).one()
    assert db.query(Tenant).filter(Tenant.id == PLATFORM_TENANT_ID).one()
    assert (
        db.query(Role)
        .filter(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "Admin")
        .one()
    )
    platform_role = (
        db.query(Role)
        .filter(Role.tenant_id == PLATFORM_TENANT_ID, Role.name == seed.PLATFORM_ADMIN_ROLE)
        .one()
    )
    assert platform_role.permissions


def test_flag_is_off_by_default():
    from app.config import Settings

    assert Settings(_env_file=None).seed_demo_users is False


@pytest.mark.parametrize("env", ["production", "prod", "staging", "prd", ""])
def test_non_dev_environment_never_seeds_users_even_with_flag(db, gate, env):
    gate.seed_demo_users = True
    gate.environment = env
    seed.seed_all(db)
    assert db.query(User).count() == 0


def test_flag_set_seeds_users_with_env_passwords(db, gate):
    gate.seed_demo_users = True
    gate.environment = "development"
    gate.seed_demo_password = "env-demo-Pass-1"
    gate.seed_platform_admin_password = "env-op-Pass-2"
    seed.seed_all(db)

    demo_users = db.query(User).filter(User.tenant_id == DEFAULT_TENANT_ID).all()
    assert demo_users
    for user in demo_users:
        assert verify_password("env-demo-Pass-1", user.password)
    operator = db.query(User).filter(User.tenant_id == PLATFORM_TENANT_ID).one()
    assert verify_password("env-op-Pass-2", operator.password)


def test_flag_set_without_env_passwords_generates_random_ones(db, gate, capsys):
    gate.seed_demo_users = True
    gate.environment = "development"
    gate.seed_demo_password = ""
    gate.seed_platform_admin_password = ""
    seed.seed_all(db)

    users = db.query(User).all()
    assert users
    out = capsys.readouterr().out
    for user in users:
        # Never a guessable/repo password: the generated one is printed once.
        assert user.email in out
    # The printed secret is the one that was hashed.
    operator = db.query(User).filter(User.tenant_id == PLATFORM_TENANT_ID).one()
    line = next(l for l in out.splitlines() if operator.email in l)
    assert verify_password(line.rsplit(" ", 1)[-1], operator.password)


def test_no_password_literals_in_seed_module():
    assert not hasattr(seed, "PLATFORM_ADMIN_PASSWORD")
    for row in seed.SEED_USERS:
        # (email, name, roles) - no password column any more.
        assert len(row) == 3


def test_existing_users_untouched_on_reseed(db, gate):
    gate.seed_demo_users = False
    seed.seed_all(db)
    email = seed.SEED_USERS[0][0]
    db.add(
        User(
            tenant_id=DEFAULT_TENANT_ID,
            email=email,
            password=hash_password("Operator-Chosen-9"),
            name="Kept",
            status="active",
        )
    )
    db.commit()

    gate.seed_demo_users = True
    gate.environment = "development"
    gate.seed_demo_password = "env-demo-Pass-1"
    seed.seed_all(db)

    kept = db.query(User).filter(User.email == email).one()
    assert kept.name == "Kept"
    assert verify_password("Operator-Chosen-9", kept.password)
