"""Planner 3D bootstrap - the App-Store module contract.

Install: schema + tables + permission catalog sync. The tenant Admin receives
the module keys (``planner3d.jobs.*``, and since S1 ``planner3d.keys.manage`` /
``planner3d.webhooks.manage``) from AppStoreService on
``install`` and again on every ``update`` (``_grant_admin``, idempotent), so a
tenant that already has the module picks up a later-added key on update; there
is no tenant-owned row to backfill in this version.
"""

from __future__ import annotations
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.repositories.permission_repository import PermissionRepository
from app.services.permission_service import load_csv

from . import models  # noqa: F401 - register tables on Planner3dBase.metadata
from .db import PLANNER3D_SCHEMA, Planner3dBase

MODULE_NAME = "planner3d"
MODULE_CSV = Path(__file__).resolve().parent / "permissions" / "permissions.csv"


def register_capabilities() -> None:
    return None


def register_engine_entities() -> None:
    from app.integrations import register_provider

    from .catalogue_provider import PlannerCatalogueProvider
    from .deferred_actions import register_planner3d_deferred_actions
    from .services import picture_service
    from .studio_adapter.image_registry import StudioImageRegistryProvider

    register_planner3d_deferred_actions()
    picture_service.register_job_handler()
    # The public planner's catalogue connection (PLANNER-3D-PUBLIC-S1).
    register_provider(PlannerCatalogueProvider())
    # The designer image's registry sign-in: the operator's and the home workspace only.
    register_provider(StudioImageRegistryProvider())


def create_schema_and_tables(engine: Engine) -> None:
    """Idempotent. Postgres: schema first; tables via create_all (the module
    Alembic baseline adopts them on existing DBs)."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{PLANNER3D_SCHEMA}"'))
    Planner3dBase.metadata.create_all(bind=engine)


SETTINGS_KEY = "planner3d.settings.manage"


def install(engine: Engine, db: Session) -> None:
    from app.models.permission import Permission

    create_schema_and_tables(engine)
    had_settings_key = db.query(Permission.id).filter(Permission.key == SETTINGS_KEY).first() is not None
    PermissionRepository(db).sync(MODULE_NAME, load_csv(MODULE_CSV))
    if not had_settings_key:
        grant_admins(db)


def grant_admins(db: Session) -> int:
    """Grant sweep, run ONCE (the boot that first adds ``planner3d.settings.manage`` to the
    catalog): the Admin role of every tenant that already has the module gets THAT key only
    (a key an Admin had removed on purpose is never handed back). Returns the tenants swept."""
    from app.models import Role
    from app.models.module import Module, TenantModule
    from app.models.permission import Permission

    tenants = [
        t for (t,) in db.query(TenantModule.tenant_id).join(Module, Module.id == TenantModule.module_id)
        .filter(Module.name == MODULE_NAME).all()
    ]
    perm = db.query(Permission).filter(Permission.key == SETTINGS_KEY).first()
    if perm is None:
        return 0
    for tenant_id in tenants:
        admin = db.query(Role).filter(Role.tenant_id == tenant_id, Role.name == "Admin").first()
        if admin is not None and perm not in admin.permissions:
            admin.permissions.append(perm)
    db.flush()
    return len(tenants)


def install_tenant(db: Session, tenant_id: str) -> None:
    return None


def update_tenant(db: Session, tenant_id: str, from_version: str) -> None:
    return None


def uninstall_tenant(db: Session, tenant_id: str) -> None:
    """Wipe ONLY this tenant's rows (never the schema). Stored blobs are NOT
    deleted here and no sweep removes them (BL-SS-372)."""
    for table in reversed(Planner3dBase.metadata.sorted_tables):
        if "tenant_id" in table.c:
            db.execute(table.delete().where(table.c.tenant_id == tenant_id))
    db.flush()


def tenant_has_data(db: Session, tenant_id: str) -> bool:
    return False
