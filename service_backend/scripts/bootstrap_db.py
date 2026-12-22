"""Canonical DB bootstrap - idempotent, re-runnable, zero-touch for on-prem.

  python -m scripts.bootstrap_db

Steps (Postgres):
  1. connect as admin (POSTGRES_ADMIN_URL) and ensure the app role + database
  2. run `alembic upgrade head`
  3. seed the default tenant + roles (demo users only on the non-prod
     SEED_DEMO_USERS opt-in; first operator = scripts.create_platform_operator)

Operators set POSTGRES_ADMIN_URL + DATABASE_URL in .env and run this once; the
same command handles a blank server and a later upgrade. For SQLite the
role/db step is skipped (file is created on connect).
"""
import os

from alembic import command
from alembic.config import Config

from app.config import settings
from app.database import SessionLocal, process_application_name
from app.seed import seed_all

APP_ROLE = "foundryx"
APP_PASSWORD = "foundryx"
APP_DB = "foundryx_service"


def _admin_url() -> str:
    # Default to the local superuser on the maintenance DB.
    user = os.environ.get("USER", "postgres")
    if os.environ.get("CREW_TEST_GUARD") == "1" and "POSTGRES_ADMIN_URL" not in os.environ:
        from scripts.crew_test_guard import crew_url

        return crew_url("postgres").rstrip("/") + "/postgres"
    return os.environ.get(
        "POSTGRES_ADMIN_URL", f"postgresql://{user}@localhost:5432/postgres"
    )


def _guard_crew_test_services() -> None:
    """CREW_TEST_GUARD=1 (set by scripts/test-copy.sh) limits this run to the crew's
    Postgres and Redis. Opt-in: the same script bootstraps production."""
    if os.environ.get("CREW_TEST_GUARD") != "1":
        return
    from scripts.crew_test_guard import CrewTestRefused, assert_crew_test_url

    try:
        for url in (_admin_url(), settings.database_url, settings.redis_url):
            assert_crew_test_url(url)
    except CrewTestRefused as exc:
        raise SystemExit(f"bootstrap refused: {exc}") from exc


def ensure_role_and_db() -> None:
    import psycopg2
    from psycopg2 import sql

    conn = psycopg2.connect(_admin_url())
    conn.autocommit = True  # CREATE DATABASE can't run inside a transaction
    try:
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_ROLE,))
        if not cur.fetchone():
            cur.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(APP_ROLE)),
                (APP_PASSWORD,),
            )
            print(f"created role: {APP_ROLE}")
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (APP_DB,))
        if not cur.fetchone():
            cur.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(
                    sql.Identifier(APP_DB), sql.Identifier(APP_ROLE)
                )
            )
            print(f"created database: {APP_DB}")
        cur.close()
    finally:
        conn.close()


def run_migrations() -> None:
    command.upgrade(Config("alembic.ini"), "head")


def _apply_bootstrap_lock_timeout() -> None:
    """Make every bootstrap DB connection FAIL FAST on a blocked lock instead of
    hanging the whole deploy.

    bootstrap_db runs inside the green API container's startup, gated by the
    blue/green healthcheck, while the OLD (blue) color still serves live traffic
    on the SAME database. A migration or seed that needs a lock a live query
    holds would otherwise wait indefinitely - the green container never reports
    healthy, the deploy times out ("backend_green not healthy after 300s") and
    the swap is aborted. ``lock_timeout`` (libpq ``PGOPTIONS``, read per-
    connection at connect time) turns that silent hang into a fast, NAMED error;
    ``start.sh`` retries so a TRANSIENT lock clears between attempts. It only
    aborts a statement WAITING for a lock - a slow-but-progressing migration is
    untouched. Postgres-only; the app process (gunicorn) is a SEPARATE ``exec``
    and never sees this env.
    """
    if not settings.database_url.startswith("postgresql"):
        return
    lock_timeout = os.environ.get("BOOTSTRAP_LOCK_TIMEOUT", "20s")
    opt = f"-c lock_timeout={lock_timeout}"
    existing = os.environ.get("PGOPTIONS", "").strip()
    os.environ["PGOPTIONS"] = f"{existing} {opt}".strip() if existing else opt


def _name_bootstrap_sessions() -> None:
    """Plan 34 - name every libpq connection this bootstrap opens (the role/db
    probe, core Alembic, every module's Alembic engine - none of which pass
    connect_args) through ``PGAPPNAME``, so the DEPLOY.md lock report shows
    ``foundryx-bootstrap_db`` for a waiting migration instead of an empty
    name. An operator's own ``PGAPPNAME`` wins. Postgres-only."""
    if not settings.database_url.startswith("postgresql"):
        return
    os.environ.setdefault("PGAPPNAME", process_application_name())


def main() -> None:
    # First thing: bound how long any bootstrap statement will WAIT for a lock,
    # so a lock held by the still-live blue color can't hang the deploy (300s).
    _guard_crew_test_services()
    _apply_bootstrap_lock_timeout()
    _name_bootstrap_sessions()
    if settings.database_url.startswith("postgresql"):
        ensure_role_and_db()
    run_migrations()
    db = SessionLocal()
    try:
        seed_all(db)
    finally:
        db.close()

    # Install/seed App-Store modules (omnichannel, …) - schema, tables, perms.
    from app.module_loader import bootstrap_modules

    bootstrap_modules()

    # Install the first Service (omnichannel) for the built-in default tenant so
    # the platform is usable out of the box (inbox + demo). Idempotent - skips if
    # already installed. Other tenants install via the App Store. (Slice 2 §2.1)
    from app.models.tenant import DEFAULT_TENANT_ID
    from app.services.app_store_service import AlreadyInstalled, AppStoreService

    db = SessionLocal()
    try:
        AppStoreService(db).install(DEFAULT_TENANT_ID, "omnichannel")
    except AlreadyInstalled:
        pass
    finally:
        db.close()

    # Grant sweep AFTER module perms are synced (DoD gate #4): the seed_all
    # sweep above runs BEFORE the module CSVs load, so every tenant's Admin
    # would miss freshly-synced installed-module keys (e.g. api_keys.*). Re-run
    # tenant_admin_grant now that the catalog is complete. Idempotent.
    from app.seed import sweep_tenant_admin_grants

    db = SessionLocal()
    try:
        sweep_tenant_admin_grants(db)
        db.commit()
    finally:
        db.close()

    # Seed the ideation grill skill + per-tenant "Ideation grill" agent for every
    # tenant with ideation ACTIVE (Phase B-i S3, AC-BI-20b). Like the grant sweep
    # above, this reaches tenants that got ideation via the backfill path (which
    # doesn't run install_tenant) - e.g. the demo tenant on a fresh bootstrap.
    # Idempotent (insert-if-missing). Best-effort: never fail bootstrap.
    try:
        from scripts.seed_ideation_grill_agent import seed_all_grill_agents

        db = SessionLocal()
        try:
            count = seed_all_grill_agents(db)
            print(f"ideation: grill agent seeded for {count} tenant(s)")
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - ideation may be absent/errored
        print(f"ideation grill seed skipped: {exc}")

    # DEV-only demo inbox (plan 05) - never seeds in prod.
    if settings.environment == "development":
        from app.models.tenant import DEFAULT_TENANT_ID
        from modules.omnichannel.bootstrap import seed_demo_conversations
        from modules.omnichannel.services.seed_demo_workflow import (
            seed_demo_ai_workflow,
            seed_demo_progress_workflow,
        )

        db = SessionLocal()
        try:
            seed_demo_conversations(db, DEFAULT_TENANT_ID)
            print("omnichannel: demo conversations seeded")
            seed_demo_ai_workflow(db, DEFAULT_TENANT_ID)
            print("omnichannel: demo AI workflow seeded")
            seed_demo_progress_workflow(db, DEFAULT_TENANT_ID)
            print("omnichannel: demo progress-update workflow seeded")
        finally:
            db.close()

    # Never report success over a stale module schema (issue #89): the same
    # guard the API runs at start, so "bootstrap complete" implies every
    # installed module is at its code head. No-op on non-Postgres.
    from app.database import engine as _engine
    from app.module_platform.drift_guard import check_module_schema_drift

    check_module_schema_drift(_engine)

    print("bootstrap complete: migrated + seeded + modules")


if __name__ == "__main__":
    main()
