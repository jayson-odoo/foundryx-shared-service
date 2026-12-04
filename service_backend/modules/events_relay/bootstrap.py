"""Events relay bootstrap - the App-Store module contract (plan 08 §4).

``install`` is GLOBAL + idempotent (schema, tables, permission catalog). Grants
are the store's concern (module keys go to the tenant Admin at install), so this
brand-new module needs no grant sweep: no tenant has it installed yet.
"""
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.repositories.permission_repository import PermissionRepository
from app.services.permission_service import load_csv

from . import models  # noqa: F401 - register tables on EventsRelayBase.metadata
from .db import EVENTS_RELAY_SCHEMA, EventsRelayBase

MODULE_NAME = "events_relay"
MODULE_CSV = Path(__file__).resolve().parent / "permissions" / "permissions.csv"


def register_capabilities() -> None:
    return None


def register_engine_entities() -> None:
    """Registers the ``crm_events`` connection provider so the tenant's CRM
    install is configured on the standard integrations screen. Idempotent."""
    from app.integrations import register_provider

    from .provider import CrmEventsProvider

    register_provider(CrmEventsProvider())


def create_schema_and_tables(engine: Engine) -> None:
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{EVENTS_RELAY_SCHEMA}"'))
    EventsRelayBase.metadata.create_all(bind=engine)


def install(engine: Engine, db: Session) -> None:
    create_schema_and_tables(engine)
    PermissionRepository(db).sync(MODULE_NAME, load_csv(MODULE_CSV))


def install_tenant(db: Session, tenant_id: str) -> None:
    """Nothing to seed: a tenant's footprint starts when a person links a company."""
    return None


def update_tenant(db: Session, tenant_id: str, from_version: str) -> None:
    return None


def uninstall_tenant(db: Session, tenant_id: str) -> None:
    """Wipe THIS tenant's rows only (winner personal data included)."""
    for table in reversed(EventsRelayBase.metadata.sorted_tables):
        if "tenant_id" in table.c:
            db.execute(table.delete().where(table.c.tenant_id == tenant_id))
    db.flush()


def tenant_has_data(db: Session, tenant_id: str) -> bool:
    return False
