"""Ideation bootstrap - the App-Store module contract (plan 08 §4).

``install`` is GLOBAL and idempotent (schema + tables + permission-catalog sync);
the per-tenant hooks (``install_tenant`` / ``update_tenant`` / ``uninstall_tenant``)
are driven by AppStoreService when a tenant installs/updates/uninstalls. Permission
GRANTS are the store's concern (it grants the module keys to the tenant's roles).

Slice 1 scaffold: schema + (currently empty) tables + permission CSV. Idea status
entity, IntakeDefinition registry, capabilities and per-tenant seeds are filled by
later slices - the hooks are wired now so the module contract is complete.
"""
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.repositories.permission_repository import PermissionRepository
from app.services.permission_service import load_csv

from . import models  # noqa: F401 - register module tables on IdeationBase.metadata
from .db import IDEATION_SCHEMA, IdeationBase

MODULE_NAME = "ideation"
MODULE_CSV = Path(__file__).resolve().parent / "permissions" / "permissions.csv"

PROMOTE_PERMISSION = "ideation.business_requirements.promote"
SEND_TO_BUILD_PERMISSION = "ideation.business_requirements.send_to_build"
UPVOTE_PERMISSION = "ideation.ideas.upvote"
COMMENT_PERMISSION = "ideation.ideas.comment"


def register_capabilities() -> None:
    """Boot-time capability registration (plan sprint-3/10 D5). Idempotent.

    Ideation provides ``contact.erase_cleanup@1``: when omnichannel erases a
    contact, the idea's submitter link is cleared (the idea stays). It consumes
    omnichannel's ``messaging.send@1`` for submitter notifications."""
    from app.module_platform import CapabilityDef, register_capability

    from .services.contact_cleanup import detach_submitter

    register_capability(
        CapabilityDef(
            key="contact.erase_cleanup",
            version=1,
            provider_module=MODULE_NAME,
            handler=detach_submitter,
        )
    )


def register_engine_entities() -> None:
    """Boot-time engine registration (plan 11 D9). Idempotent - called by
    ``register_module_boot`` whenever the module is loaded.

    Slice 2 (AC-A-05/A-07): register the ``software`` product-kind and the
    delivery adapter-kind registry. Both registrations are GLOBAL (module-tagged);
    the ``software`` kind is filtered by the active-modules visibility gate at
    every catalog read, so it surfaces (in ``/products/kinds``) only for tenants
    with ideation installed - core ``good`` covers goods.

    Slice 3 (AC-A-10): register the Idea as a **tenant-owned** status entity on
    the core status engine (lifecycle draft→…→closed +duplicate/+rejected). The
    status ROWS + transition graph are seeded as platform defaults in ``install``
    (they need a db session); this only registers the code-side entity.

    The idea-attachment upload key (``idea_attachments.storage_key``) is declared
    in ``manifest.json`` ``storage_locations`` and registered below, so it rides
    the generic storage A->B migration (plan sprint-5/15)."""
    from app.catalog.kinds import ProductKind, register_product_kind
    from app.status_engine.registry import StatusEntity, register_status_entity

    from app.module_loader import discover_manifests
    from app.storage_migration.core_locations import register_module_declared_locations

    from .adapters import registered_adapter_kinds
    from .services.statuses import (
        BR_ENTITY,
        IDEA_ENTITY,
        br_count_records,
        br_migrate_records,
        idea_count_records,
        idea_migrate_records,
    )

    for manifest in discover_manifests():
        if manifest["module_name"] == MODULE_NAME:
            register_module_declared_locations(manifest)
            break

    # Software is the ideation-owned kind - visible only while ideation is active.
    register_product_kind(ProductKind("software", "Software", MODULE_NAME, 3))
    # Populate the adapter-kind registry (embed_connection wired; the rest dormant).
    registered_adapter_kinds()
    # Idea rides the core status engine - tenant-owned, non-scoped (D-A3).
    register_status_entity(
        StatusEntity(
            entity_type=IDEA_ENTITY,
            label="Feedback",
            module=MODULE_NAME,
            count_records=idea_count_records,
            migrate_records=idea_migrate_records,
            record_label_attr="problem",
            required_flags=["is_initial", "is_terminal", "is_archived"],
        )
    )
    # Business Requirement rides the core status engine too - tenant-owned,
    # unscoped (Bi-D3, slice 2). draft → grilling → ready → in-FR → delivered →
    # archived; the draft → ready edge is the S4 promote gate.
    register_status_entity(
        StatusEntity(
            entity_type=BR_ENTITY,
            label="Business Requirement",
            module=MODULE_NAME,
            count_records=br_count_records,
            migrate_records=br_migrate_records,
            record_label_attr="title",
            required_flags=["is_initial", "is_archived"],
            # Platform-owned: the promote gate and the Send-to-build edges are
            # edge-id contracts that only hold on the platform tier, so tenants
            # never fork the BR status set (operators edit it).
            platform_owned=True,
        )
    )
    # Conversational-Intake engine (D18, AC-A-13): register the single ``ideation``
    # IntakeDefinition (form_engine target_schema + completion_rule + sink).
    from .services.intake_definitions import register_ideation_intake

    register_ideation_intake()

    # Grill engine (Phase B-i slice 3, AC-BI-20): register the Idea → BR
    # GrillDefinition (instance one). Adding BR → FR later is a new definition
    # row, not new engine code.
    from .services.grill import register_idea_to_br_grill

    register_idea_to_br_grill()

    # Deferred (grace-window) actions (sprint-4/23, T5 fix round 1, item 15):
    # ideation's own confirm:-gated destructive actions register into the
    # CORE grace-window engine here, the same way any other module extends a
    # shared engine (status/rule/workflow) - never a fork.
    from .deferred_actions import register_ideation_deferred_actions

    register_ideation_deferred_actions()

    # Requester status-update event feed (issue #94, plan section 7.1, S4):
    # ONE subscriber on the CORE CRUD event bus catches every idea
    # status_changed transition from all 7 call sites (and any future one)
    # with no per-call-site code. Idempotent (`register_event_subscriber`
    # dedupes by function identity).
    from app.workflow_engine.entity_events import register_event_subscriber

    from .services.status_events import bus_subscriber

    register_event_subscriber(bus_subscriber)

    # Idea portal activity log (lane IDEA-PORTAL): one row per idea status move.
    from .services.portal import bus_subscriber as portal_bus_subscriber

    register_event_subscriber(portal_bus_subscriber)

    # BR Send to build: the GitHub crew-intake provider joins the core
    # connections registry (type ``scm``). Idempotent.
    from app.integrations import register_provider

    from .github_provider import GitHubProvider

    register_provider(GitHubProvider())


def create_schema_and_tables(engine: Engine) -> None:
    """Create the module schema (Postgres) + the ``pg_trgm`` extension + all
    module tables. Idempotent.

    Order matters on a FRESH Postgres database (review round 2, N2): this
    runs on EVERY boot before the per-module Alembic step
    (``run_module_migrations``), which then just STAMPS head with no DDL once
    the module's tables already exist (the legacy-create_all-adopt path in
    ``app/module_platform/migrations.py``) - so migration 0002's own
    ``CREATE EXTENSION pg_trgm`` never fires on a brand-new install and every
    dedup ``similarity()`` query 500s (the function does not exist). The
    extension is created right after the schema, BEFORE ``create_all`` (same
    spirit as the ``ideas_idea_number_seq`` fix in ``models.py``); the
    trigram INDEX itself needs the ``ideas`` table to exist first, so it is
    added via ``ensure_pg_trgm_index`` right after ``create_all``, same call."""
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{IDEATION_SCHEMA}"'))
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    IdeationBase.metadata.create_all(bind=engine)
    if engine.dialect.name == "postgresql":
        from .services.dedup import ensure_pg_trgm_index

        with engine.begin() as conn:
            ensure_pg_trgm_index(conn)


def install(engine: Engine, db: Session) -> None:
    """Global install (plan 08 §4): schema + tables + permission catalog sync.

    Runs at every bootstrap (idempotent). Per-tenant seeding happens in
    ``install_tenant`` when a tenant actually installs the module.
    """
    create_schema_and_tables(engine)
    # Idea type catalog (SS-IDEA-TYPE): seed the rows (insert-if-missing), then on
    # Postgres apply the idempotent column/FK/index DDL - create_all never ALTERs
    # the pre-existing ``ideas`` table and a legacy create_all DB only gets the
    # Alembic stamp path, so install() carries the same DDL as migration 0019.
    from .services.idea_types import seed_idea_types, upgrade_idea_type_sql

    seed_idea_types(db)
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            for stmt in upgrade_idea_type_sql(IDEATION_SCHEMA):
                conn.execute(text(stmt))
    created_permissions = PermissionRepository(db).sync(MODULE_NAME, load_csv(MODULE_CSV))
    # Existing tenants: every role holding `.promote` gets `.send_to_build` -
    # ONE-SHOT, only when the permission row is created by this very sync (install
    # runs at every boot; a later deliberate removal must be respected).
    if SEND_TO_BUILD_PERMISSION in created_permissions:
        sweep_send_to_build_grants(db)
        # Commit right away: a later seed failure must not lose the one-shot grant.
        db.commit()
    # Plan 19 (AC-19-11): every role holding `.upvote` gets `.comment` - the same
    # one-shot, created-by-this-sync-only rule.
    if COMMENT_PERMISSION in created_permissions:
        _sweep_grant(db, UPVOTE_PERMISSION, COMMENT_PERMISSION)
        db.commit()
    # Idea status set + transition graph as platform defaults (AC-A-10, D-A3).
    # Two-tier: every tenant uses these until it forks the set. Idempotent.
    from .services.br_templates import seed_br_template
    from .services.statuses import seed_br_statuses, seed_idea_statuses

    seed_idea_statuses(db)
    # Business Requirement status set + graph + the platform-tier BR template
    # (Phase B-i slice 2, AC-BI-15/16). Idempotent + insert-if-missing.
    seed_br_statuses(db)
    seed_br_template(db)
    # The platform-tier grill-me-business skill (Phase B-i slice 3, AC-BI-28).
    # Insert-if-missing - an operator's edits survive a reseed.
    from .services.grill_seed import seed_grill_skill

    seed_grill_skill(db)


def sweep_send_to_build_grants(db: Session) -> None:
    """Grant ``send_to_build`` to every role (every tenant) that already holds
    ``promote``."""
    _sweep_grant(db, PROMOTE_PERMISSION, SEND_TO_BUILD_PERMISSION)


def _sweep_grant(db: Session, holder_key: str, new_key: str) -> None:
    """Grant ``new_key`` to every role (every tenant) that already holds
    ``holder_key``. Idempotent: one ``role_permissions`` row per role, stamped with
    the role's OWN tenant_id. No commit - the caller owns the transaction."""
    from sqlalchemy import select

    from app.models import Role
    from app.models.permission import Permission, role_permissions

    ids = {
        key: pid
        for key, pid in db.execute(
            select(Permission.key, Permission.id).where(
                Permission.key.in_([holder_key, new_key])
            )
        )
    }
    holder_id = ids.get(holder_key)
    new_id = ids.get(new_key)
    if holder_id is None or new_id is None:
        return
    holders = db.execute(
        select(Role.id, Role.tenant_id)
        .join(role_permissions, role_permissions.c.role_id == Role.id)
        .where(role_permissions.c.permission_id == holder_id)
    ).all()
    already = {
        r[0]
        for r in db.execute(
            select(role_permissions.c.role_id).where(
                role_permissions.c.permission_id == new_id
            )
        )
    }
    rows = [
        {"role_id": role_id, "permission_id": new_id, "tenant_id": tenant_id}
        for role_id, tenant_id in holders
        if role_id not in already
    ]
    if rows:
        db.execute(role_permissions.insert(), rows)
    db.flush()


def install_tenant(db: Session, tenant_id: str) -> None:
    """Per-tenant seed (plan 08 §4). Idempotent.

    Later slices seed the tenant's Idea status set + the ``ideation``
    IntakeDefinition binding + register the ``software`` product-kind here
    (AC-A-03). The scaffold slice has no per-tenant artifacts to seed.

    Phase B-i slice 3 (AC-BI-20b): auto-seed the default ``Feedback grill`` agent
    (insert-if-missing) so grilling is zero-config. If no LLM connection resolves
    yet it is seeded connectionless and lights up when a key is later added."""
    from .models import FeedbackUninstall
    from .services.grill_seed import seed_grill_agent

    # Installed again: the earlier uninstall no longer applies.
    db.query(FeedbackUninstall).filter(FeedbackUninstall.tenant_id == tenant_id).delete(
        synchronize_session=False
    )
    seed_grill_agent(db, tenant_id)


def update_tenant(db: Session, tenant_id: str, from_version: str) -> None:
    """Per-tenant data migration between provisioned versions (plan 08 D3).

    All of ideation is 0.1.0 today - nothing to backfill yet."""
    return None


def uninstall_tenant(db: Session, tenant_id: str) -> None:
    """Wipe THIS tenant's rows from every module table (plan 08 §5).

    The module schema and other tenants' rows are untouched - uninstall is
    per-tenant, never global. Core ``public.products``, omnichannel contacts and
    other tenants' rows stay intact (AC-A-03). Reverse dependency order avoids FK
    violations. (No module tables in the scaffold slice - a safe no-op.)"""
    from datetime import datetime, timezone

    from .models import FeedbackUninstall

    for table in reversed(IdeationBase.metadata.sorted_tables):
        if table.name == FeedbackUninstall.__tablename__:
            continue
        if "tenant_id" in table.c:
            db.execute(table.delete().where(table.c.tenant_id == tenant_id))
    # The trace that keeps bootstrap from reinstalling Feedback (tenant_has_data).
    if db.get(FeedbackUninstall, tenant_id) is None:
        db.add(FeedbackUninstall(tenant_id=tenant_id, uninstalled_at=datetime.now(timezone.utc)))
    db.flush()


def tenant_has_data(db: Session, tenant_id: str) -> bool:
    """Backfill detection (loader): a tenant that already uses Feedback but has
    no module row gets an ACTIVE row at bootstrap. Intake and embed did not
    read the module row before the FOSS-24 gate, so such a tenant could use
    them with no row; without this backfill the gate would refuse calls that
    worked. Use = an embed connection, a captured idea, or a live workspace
    API key (not revoked, workspace not trashed), which could call intake.

    Never for a tenant that uninstalled Feedback (``FeedbackUninstall``). A
    tenant with a row (ACTIVE or INACTIVE) is never touched by the loader. The
    grill agent that ``install_tenant`` seeds does not count as use."""
    from modules.omnichannel.models import Workspace, WorkspaceApiKey

    from .models import EmbedConnection, FeedbackUninstall, Idea

    if db.get(FeedbackUninstall, tenant_id) is not None:
        return False
    if db.query(EmbedConnection.connection_id).filter(EmbedConnection.tenant_id == tenant_id).first():
        return True
    if db.query(Idea.id).filter(Idea.tenant_id == tenant_id).first():
        return True
    live_key = (
        db.query(WorkspaceApiKey.id)
        .join(
            Workspace,
            (Workspace.id == WorkspaceApiKey.workspace_id) & (Workspace.tenant_id == tenant_id),
        )
        .filter(
            WorkspaceApiKey.tenant_id == tenant_id,
            WorkspaceApiKey.revoked_at.is_(None),
            Workspace.is_trashed.is_(False),
        )
        .first()
    )
    return live_key is not None
