"""Test fixtures: isolated in-memory SQLite + seeded default tenant/users.

Template-DB pattern (suite-speed PR, 2026-09): building the seeded schema
(``create_all`` x4 metadata bases + 7 seeders + module install) from scratch
for every single test dominated the suite's wall time (~3s/test). Instead,
each ``*_session_factory`` fixture is split in two:

- a SESSION-scoped ``_..._template`` fixture builds the seeded database
  exactly ONCE (same code path as before) and captures it as raw bytes via
  ``sqlite3.Connection.serialize()`` - one blob for the ``main`` database and
  one per ATTACHed schema database (``omni``, ``meetings``, ...);
- the function-scoped, publicly-named fixture (``session_factory`` etc, same
  name/signature every test already uses) creates a FRESH in-memory engine,
  ATTACHes the same schema names, then instant-copies the template in with
  ``sqlite3.Connection.deserialize()`` - a byte copy, not a re-run of DDL +
  seed queries.

``Connection.backup()`` only ever targets the destination's "main" database,
so it cannot fill a non-main ATTACHed schema from a live connection; the
serialize/deserialize pair supports an explicit ``name=`` on BOTH sides,
which is why it (not ``backup()``) drives this pattern. Isolation is
unchanged: every test still gets a private, pristine, fully-seeded SQLite
database - just built by copying bytes instead of executing SQL.
"""
import os

# FOSS-29: Settings defaults ENVIRONMENT to "production". The suite runs as a
# development host, set explicitly here before app.config is first imported
# (pydantic-settings reads the process environment ahead of any .env file).
os.environ["ENVIRONMENT"] = "development"

import bcrypt

# Password hashing at bcrypt's lowest work factor, set before the app is
# imported so the login's dummy hash gets it too. The production factor (12) is
# slow on purpose, ~0.3 s for every hash and every login, and was over a third
# of the suite's CPU time. test_suite_speed.py pins the real factor.
REAL_GENSALT = bcrypt.gensalt
bcrypt.gensalt = lambda rounds=4, prefix=b"2b": REAL_GENSALT(4, prefix)

import re
import socket

# Host names nobody can own (RFC 2606) get the answer DNS gives them, "no such
# name", without asking DNS. The app checks the host before every outgoing call,
# so a test on ``crm.example.test`` waited for a real lookup each time (one file
# spent 31 of 33 s there). A test that wants an address still patches
# ``socket.getaddrinfo`` itself.
_NOBODYS_HOST_RE = re.compile(
    r"(\.(test|example|invalid)|\.example\.(com|net|org))\.?$", re.IGNORECASE
)
_REAL_GETADDRINFO = socket.getaddrinfo


def _getaddrinfo_without_reserved_names(host, *args, **kwargs):
    name = host.decode("ascii", "replace") if isinstance(host, (bytes, bytearray)) else host
    if (
        isinstance(name, str)
        and _NOBODYS_HOST_RE.search(name)
        and not name.lower().startswith("www.example.")
    ):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return _REAL_GETADDRINFO(host, *args, **kwargs)


socket.getaddrinfo = _getaddrinfo_without_reserved_names

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.sql import func

from app.database import Base, get_db
from app.main import app
from app.models import (
    DEFAULT_TENANT_ID,
    Role,
    User,
    UserStatus,
)
from app.config import settings
from app.seed import (
    PLATFORM_ADMIN_EMAIL,
    seed_default_tenant,
    seed_permissions,
    seed_platform_admin,
    seed_platform_operator,
    seed_platform_tenant,
    seed_statuses,
    seed_tenant_transitions,
    tenant_admin_grant,
)
from app.security import hash_password

# Tests run the omnichannel adapter in DEV mode (no live Meta Graph calls), even
# when META_* is set in a local .env - blank the Meta config for the test process.
settings.meta_app_id = ""
settings.meta_app_secret = ""
# No dispatcher thread under tests - outbox tests drive dispatch_pending()
# directly against the test session (the thread would hit the real DATABASE_URL).
settings.email_dispatcher_enabled = False
# No startup orphan sweep under tests either - ``TestClient(app)`` would open
# ``SessionLocal()`` against the real DATABASE_URL; the sweep's own tests force
# the flag per case and drive ``JobService`` against the test session.
settings.background_job_orphan_sweep_on_startup = False
# Nor the module schema drift guard at API / Celery start (issue #89) - it would
# inspect the real DATABASE_URL (CI: an unreachable postgresql:// URL). Its own
# tests force the flag per case against fakes.
from app.module_platform import drift_guard as _drift_guard  # noqa: E402

_drift_guard.STARTUP_GUARD_ENABLED = False
# Tests must not pick up a platform SMTP connection from the local .env.
settings.platform_smtp_host = ""
# Nor a real LLM key: with no platform LLM connection seeded, the deterministic
# stub adapter answers (AC-BI-12) - the routine suite stays offline and free
# even on a machine whose .env carries a live provider key.
settings.platform_llm_api_key = ""
settings.grill_api_key = ""
# Workflow runs execute inline under tests (no Celery worker / Redis broker).
settings.celery_task_always_eager = True

ACTIVE_EMAIL = "demo@example.com"
ACTIVE_PASSWORD = "demo1234"
INACTIVE_EMAIL = "inactive@example.com"
INACTIVE_PASSWORD = "inactive1234"
PLATFORM_EMAIL = PLATFORM_ADMIN_EMAIL
# Test-only credential for the in-memory DB (seeding itself has no literals).
PLATFORM_PASSWORD = "platform1234"


# One SQLite dialect and one compiled-statement cache for every test engine of
# this process. SQLAlchemy keys compiled SQL by dialect object, so a fresh
# engine per test compiled the same statements again in each test (about a
# fifth of the suite's time). Only SQL text is shared, never a connection or a
# row: the schema names are filled in at execution time.
_SHARED_SQL = create_engine("sqlite://", query_cache_size=3000)
with _SHARED_SQL.connect():
    pass  # a dialect learns the server version on its first connection


def _new_test_engine(schema_translate_map):
    """An empty private in-memory SQLite engine with one ATTACHed database per
    schema name in ``schema_translate_map``."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    engine.dialect = _SHARED_SQL.dialect
    engine._compiled_cache = _SHARED_SQL._compiled_cache
    engine = engine.execution_options(schema_translate_map=schema_translate_map)
    with engine.connect() as conn:
        for name in dict.fromkeys(schema_translate_map.values()):
            conn.exec_driver_sql(f"ATTACH ':memory:' AS {name}")
        conn.commit()
    return engine


def _capture_sqlite_databases(engine, names):
    """Serialize each named SQLite database (``"main"`` plus every ATTACHed
    schema name) off ``engine``'s single ``StaticPool`` connection into raw
    bytes - the "build once" half of the template-DB pattern (module
    docstring above). Returns ``{name: bytes}``."""
    raw = engine.raw_connection()
    try:
        conn = raw.dbapi_connection
        return {name: conn.serialize(name=name) for name in names}
    finally:
        raw.close()


def _restore_sqlite_databases(engine, blobs):
    """Instant-copy a captured template (``_capture_sqlite_databases``) onto
    a FRESH engine whose databases (``main`` + the same ATTACHed schema
    names) already exist (empty) - replaces ``create_all`` + seeding with a
    byte copy via ``sqlite3.Connection.deserialize``. ``engine`` must use the
    same ATTACHed names the blobs were captured under."""
    raw = engine.raw_connection()
    try:
        conn = raw.dbapi_connection
        for name, data in blobs.items():
            conn.deserialize(data, name=name)
    finally:
        raw.close()


@pytest.fixture(scope="session", autouse=True)
def _require_sqlite_serialize_support():
    """Fail fast, with a readable message, if this interpreter's ``sqlite3``
    binding lacks ``Connection.serialize``/``deserialize`` (Python 3.11+
    only) - the template-DB pattern above (``_capture_sqlite_databases`` /
    ``_restore_sqlite_databases``) depends on both. Without this guard, a
    missing binding first surfaces as an opaque ``AttributeError`` deep
    inside the first ``*_session_factory`` fixture build."""
    import sqlite3

    if not (
        hasattr(sqlite3.Connection, "serialize")
        and hasattr(sqlite3.Connection, "deserialize")
    ):
        pytest.fail(
            "backend tests need Python 3.11+ with sqlite deserialize support "
            "(sqlite3.Connection.serialize/deserialize) - the template-DB "
            "session_factory fixtures in tests/conftest.py depend on it.",
            pytrace=False,
        )


@pytest.fixture(scope="session", autouse=True)
def _register_storage_locations():
    """Populate the global storage-key location registry once, before any test
    snapshots/clears it. Mirrors app boot (``ensure_core_locations`` +
    ``load_modules``). ``ensure_core_locations`` is ``lazy_once``, so without an
    early full populate a migration test that first triggers it inside a
    clear/restore window would strand core locations for the drift test."""
    from app.storage_migration.core_locations import ensure_all_storage_locations

    ensure_all_storage_locations()
    yield


@pytest.fixture(scope="session", autouse=True)
def _register_deferred_actions():
    """Populate the deferred-actions registry once (sprint-4/23, T5) - the app's
    own lifespan does this too (``TestClient(app)`` triggers it), but a test
    that drives ``PendingActionService`` directly against a bare ``db`` session
    (no HTTP client) needs the registry populated regardless."""
    from app.deferred_actions.handlers import register_deferred_actions

    register_deferred_actions()
    yield


@pytest.fixture(scope="session")
def _session_factory_template():
    """Build the ``session_factory`` seeded database exactly ONCE per pytest
    session and capture it as bytes (see module docstring). Same seed path,
    same schema wiring as before - only WHEN it runs changed."""
    # The omnichannel module uses the `app_omnichannel` schema. SQLite has no
    # native schemas, so ATTACH an in-memory database as `omni` and translate
    # the module schema onto it - keeps module tables isolated from core (the
    # module's `statuses` must not collide with the core `statuses`, plan 07).
    from modules.autocount.db import AUTOCOUNT_SCHEMA, AutocountBase
    from modules.connector.db import CONNECTOR_SCHEMA, ConnectorBase
    from modules.lead_capture.db import LEAD_CAPTURE_SCHEMA
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA
    from modules.planner3d.db import PLANNER3D_SCHEMA
    from modules.meetings.db import MEETINGS_SCHEMA, MeetingsBase
    from modules.omnichannel.db import OMNI_SCHEMA, OmniBase

    schema_translate_map = {
        # The module schema maps onto one attached in-memory db (distinct table
        # names; no collisions) - module tables stay isolated from core's.
        # autocount (sprint-4/13) maps onto the same attached db: its tables are
        # ``ac_``-prefixed, so they cannot collide with omnichannel's.
        # ideation (sprint-4/18) maps onto the same attached db too: its tables
        # are distinct names, and without the mapping ``bootstrap_modules``'s
        # ideation install raises "unknown database app_ideation" mid-suite.
        # meetings (sprint-5 S0) gets its OWN attached db - every module on disk
        # is globally installed by ``bootstrap_modules`` below, so a module whose
        # schema maps nowhere would fail its create_all and land in
        # ERRORED_MODULES for the whole suite.
        OMNI_SCHEMA: "omni",
        AUTOCOUNT_SCHEMA: "omni",
        "app_ideation": "omni",
        MEETINGS_SCHEMA: "meetings",
        CONNECTOR_SCHEMA: "connector",
        LEAD_CAPTURE_SCHEMA: "connector",
        HUB_CONNECTOR_SCHEMA: "connector",
        PLANNER3D_SCHEMA: "connector",
        "app_dashboards": "connector",
    }
    engine = _new_test_engine(schema_translate_map)
    Base.metadata.create_all(bind=engine)
    OmniBase.metadata.create_all(bind=engine)
    AutocountBase.metadata.create_all(bind=engine)
    MeetingsBase.metadata.create_all(bind=engine)
    ConnectorBase.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False
    )

    db = TestingSessionLocal()
    # Statuses + tenants (default + platform) + permission catalogs (core +
    # platform) + the platform operator - same seed path bootstrap_db runs.
    seed_statuses(db)
    seed_tenant_transitions(db)
    seed_default_tenant(db)
    seed_platform_tenant(db)
    seed_permissions(db)
    seed_platform_admin(db)
    seed_platform_operator(db, password=PLATFORM_PASSWORD)
    # Template engine (plan 07): platform-tier system templates - the suite's
    # email flows render through the engine like production.
    from app.template_engine.seed_templates import seed_platform_templates

    seed_platform_templates(db)

    # Default-tenant Admin role holding the core keys (module keys arrive via
    # the App-Store install below - plan 08 §5 grant model).
    admin_role = Role(
        tenant_id=DEFAULT_TENANT_ID,
        name="Admin",
        description="Full system access",
        is_system=True,
    )
    admin_role.permissions = tenant_admin_grant(db, DEFAULT_TENANT_ID)
    db.add(admin_role)
    db.flush()

    demo = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=ACTIVE_EMAIL,
        password=hash_password(ACTIVE_PASSWORD),
        name="Demo User",
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    demo.roles = [admin_role]
    db.add(demo)
    db.add(
        User(
            tenant_id=DEFAULT_TENANT_ID,
            email=INACTIVE_EMAIL,
            password=hash_password(INACTIVE_PASSWORD),
            name="Inactive User",
            status=UserStatus.INACTIVE.value,
        )
    )
    db.commit()

    # Module wiring, the real path (plan 08): catalog sync + global install,
    # then INSTALL omnichannel for the default tenant via the store service -
    # seeds the default workspace and grants the module keys to the Admin role.
    from app.module_loader import bootstrap_modules
    from app.services.app_store_service import AppStoreService

    bootstrap_modules(engine=engine, db=db)
    AppStoreService(db).install(DEFAULT_TENANT_ID, "omnichannel")
    # AutoCount ESB (sprint-4/13) - installed the same real store path, so its
    # permission keys land on the default tenant's Admin role like production.
    AppStoreService(db).install(DEFAULT_TENANT_ID, "autocount")
    db.close()

    blobs = _capture_sqlite_databases(engine, ("main", "omni", "meetings", "connector"))
    engine.dispose()
    return blobs, schema_translate_map


@pytest.fixture
def session_factory(_session_factory_template):
    blobs, schema_translate_map = _session_factory_template
    engine = _new_test_engine(schema_translate_map)
    _restore_sqlite_databases(engine, blobs)
    TestingSessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False
    )

    # Plan 34 (A7b) review round 1, S9 - the public web chat CORS preflight is
    # answered by an ASGI middleware, OUTSIDE FastAPI's dependency system, so
    # `get_db` cannot reach it (it would open the real DATABASE_URL). Same
    # seam and same reason as `routers/ws.py`'s handshake factory. The 60s
    # origin cache is cleared with it so one test's channel never answers for
    # the next test's. Process-global side effect - kept PER TEST, same as
    # before the template-DB split (module docstring).
    from modules.omnichannel.services import webchat_visitor_service as _webchat_visitor

    _webchat_visitor.set_preflight_session_factory(TestingSessionLocal)
    _webchat_visitor.reset_origins_cache()

    # The AutoCount SQL guard reads its server list in a session of its own
    # (a driver thread has no `get_db`): same seam, same reason.
    from modules.autocount.sql_source import host_list as _sql_host_list

    _sql_host_list.set_session_factory(TestingSessionLocal)

    yield TestingSessionLocal

    _sql_host_list.set_session_factory(None)
    _webchat_visitor.set_preflight_session_factory(None)
    _webchat_visitor.reset_origins_cache()
    engine.dispose()


@pytest.fixture(scope="session")
def _ideation_session_factory_template():
    """Build the ``ideation_session_factory`` seeded database exactly ONCE per
    pytest session and capture it as bytes (module docstring). Mirrors
    ``_session_factory_template`` but also schema-translates the ideation
    module's ``app_ideation`` schema onto its own attached in-memory db and
    installs ideation (which ``requires:["omnichannel"]``) for the default
    tenant via the App Store. Ideation tests get a session where the module
    is bootstrapped + installed exactly like production.
    """
    from modules.autocount.db import AUTOCOUNT_SCHEMA, AutocountBase
    from modules.connector.db import CONNECTOR_SCHEMA, ConnectorBase
    from modules.lead_capture.db import LEAD_CAPTURE_SCHEMA
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA
    from modules.planner3d.db import PLANNER3D_SCHEMA
    from modules.ideation.db import IDEATION_SCHEMA, IdeationBase
    from modules.meetings.db import MEETINGS_SCHEMA, MeetingsBase
    from modules.omnichannel.db import OMNI_SCHEMA, OmniBase

    schema_translate_map = {
        # Each module schema maps onto its own attached in-memory db (distinct
        # table names; no collisions) - module tables stay isolated from core's.
        # autocount (sprint-4/13, merged from main) maps onto the `omni` db like
        # the core session_factory does so bootstrap_modules can install it here.
        OMNI_SCHEMA: "omni",
        AUTOCOUNT_SCHEMA: "omni",
        IDEATION_SCHEMA: "ideation",
        MEETINGS_SCHEMA: "meetings",
        CONNECTOR_SCHEMA: "connector",
        LEAD_CAPTURE_SCHEMA: "connector",
        HUB_CONNECTOR_SCHEMA: "connector",
        PLANNER3D_SCHEMA: "connector",
        "app_dashboards": "connector",
    }
    engine = _new_test_engine(schema_translate_map)
    Base.metadata.create_all(bind=engine)
    OmniBase.metadata.create_all(bind=engine)
    AutocountBase.metadata.create_all(bind=engine)
    IdeationBase.metadata.create_all(bind=engine)
    MeetingsBase.metadata.create_all(bind=engine)
    ConnectorBase.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    db = TestingSessionLocal()
    seed_statuses(db)
    seed_tenant_transitions(db)
    seed_default_tenant(db)
    seed_platform_tenant(db)
    seed_permissions(db)
    seed_platform_admin(db)
    seed_platform_operator(db, password=PLATFORM_PASSWORD)
    from app.template_engine.seed_templates import seed_platform_templates

    seed_platform_templates(db)

    admin_role = Role(
        tenant_id=DEFAULT_TENANT_ID,
        name="Admin",
        description="Full system access",
        is_system=True,
    )
    admin_role.permissions = tenant_admin_grant(db, DEFAULT_TENANT_ID)
    db.add(admin_role)
    db.flush()

    demo = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=ACTIVE_EMAIL,
        password=hash_password(ACTIVE_PASSWORD),
        name="Demo User",
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    demo.roles = [admin_role]
    db.add(demo)
    db.commit()

    # Real module wiring: catalog sync + global install for every module, then
    # install omnichannel (dependency) + ideation for the default tenant.
    from app.module_loader import bootstrap_modules
    from app.services.app_store_service import AppStoreService

    bootstrap_modules(engine=engine, db=db)
    store = AppStoreService(db)
    store.install(DEFAULT_TENANT_ID, "omnichannel")
    store.install(DEFAULT_TENANT_ID, "ideation")
    db.close()

    blobs = _capture_sqlite_databases(engine, ("main", "omni", "ideation", "meetings", "connector"))
    engine.dispose()
    return blobs, schema_translate_map


@pytest.fixture
def ideation_session_factory(_ideation_session_factory_template):
    blobs, schema_translate_map = _ideation_session_factory_template
    engine = _new_test_engine(schema_translate_map)
    _restore_sqlite_databases(engine, blobs)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    yield TestingSessionLocal

    engine.dispose()


def _clear_fastapi_callable_caches():
    """Empty FastAPI's per-callable classification caches.

    ``fastapi.dependencies.models`` memoises "is this dependency a generator /
    async generator / coroutine" in module-level ``lru_cache``s (4096 entries
    each, keyed by the callable itself). Every test's ``override_get_db``
    closure lands there and pins that test's sessionmaker -> engine -> whole
    in-memory SQLite database + compiled-statement cache. Across a worker's
    ~3,500 tests that kept ~24M objects alive, so each full GC pass took up
    to ~15 s and landed on whichever test was running (the random 20-240 s
    outliers in CI, SS-CI-TIMEOUT). Looked up by attribute so a FastAPI
    version without these caches is a no-op.
    """
    try:
        from fastapi.dependencies import models as _fastapi_dep_models
    except ImportError:  # pragma: no cover - layout changed upstream
        return
    for value in vars(_fastapi_dep_models).values():
        cache_clear = getattr(value, "cache_clear", None)
        if callable(cache_clear):
            cache_clear()


@pytest.fixture(autouse=True)
def _release_fastapi_callable_caches():
    """Per test: drop the previous test's dependency callables (see above)."""
    yield
    _clear_fastapi_callable_caches()


def _refuse_google(request):
    raise AssertionError(f"a test called {request.url.host}: give gemini_provider.TRANSPORT a fake")


GOOGLE_BLOCKED = httpx.MockTransport(_refuse_google)


@pytest.fixture(autouse=True)
def _no_paid_image_calls(monkeypatch):
    """No test reaches Google's paid picture call; a test that needs an answer sets its own fake transport."""
    from app.integrations import gemini_provider

    monkeypatch.setattr(gemini_provider, "TRANSPORT", GOOGLE_BLOCKED)


@pytest.fixture(autouse=True)
def _record_dev_mail(monkeypatch):
    """FOSS-27: stored mail keeps no link token, so record each dev-delivered
    link for ``tests/link_mail.py`` (the way a user receives it)."""
    from app.services.email_service import OutboxEmailService
    from tests import link_mail

    link_mail.DELIVERED.clear()
    original = OutboxEmailService._dev_deliver

    def _record(self, template_key, to_email, link):
        link_mail.DELIVERED.append((to_email, template_key, link))
        return original(self, template_key, to_email, link)

    monkeypatch.setattr(OutboxEmailService, "_dev_deliver", _record)


@pytest.fixture(autouse=True)
def _isolate_reference_guards():
    """Snapshot/restore the process-global reference-guard registry per test.

    omnichannel bootstrap registers the REAL ("team", "conversations") checker at
    app boot. A test that swaps in a fake and "restores" a dummy would replace
    the real checker for the rest of the worker process, so a later
    test_core_team_delete_blocked_by_real_conversations_guard got 204 not 409.
    Restoring in place keeps the defaultdict object identity.
    """
    from app.module_platform import reference_guards as _reference_guards

    snapshot = {k: list(v) for k, v in _reference_guards._GUARDS.items()}
    yield
    _reference_guards._GUARDS.clear()
    _reference_guards._GUARDS.update({k: list(v) for k, v in snapshot.items()})


@pytest.fixture(autouse=True)
def _reset_activity_volume_guard():
    """Reset the per-process activity volume guard window before each test.

    The guard stamps its window from ``time.monotonic()``. A test that fakes that
    clock forward leaves the window start in the future once the real clock is
    back, so the window never rolls and the count climbs to the cap; after that
    every ``ActivityLogService.record`` silently drops its row for whichever
    later test shares the worker. Starting each test from the module's own
    initial state keeps the tests independent of each other.
    """
    import app.activity_log.service as _activity_service

    _activity_service._guard_window_start = 0.0
    _activity_service._guard_window_count = 0
    yield


@pytest.fixture(autouse=True)
def _autocount_write_mode_default_real(request, monkeypatch):
    """SS-AUTOCOUNT-SIMULATE: off production a company with no write-mode setting is SIMULATED. The write-back
    suites predate that default and drive their own fake vendor through injected factories against a test-book
    company, i.e. the explicit ``real`` setting an admin would give a db3 company. So suite-wide the no-setting
    default reads ``real``; a test marked ``simulate_default`` keeps the true default (the simulate suite)."""
    if request.node.get_closest_marker("simulate_default") is not None:
        yield
        return
    from modules.autocount.write_back import simulate as _simulate

    monkeypatch.setattr(_simulate, "default_mode", lambda: _simulate.REAL)
    yield


_HTTP_RETRY_TEST_FILE_RE = re.compile(r"^test_(autocount_http_|s10_|s11_)")


@pytest.fixture(autouse=True)
def _gentle_autocount_walks_in_tests(monkeypatch):
    """SS-STOCK-BAL-SOOTHE - an open-REST walk may pause between pages (the
    owner-set ``pagePauseSeconds``, default 0 since SS-STOCK-PAGE-PAUSE-CONFIG)
    and stock lookups are cached per process. Suite-wide: no real pause, and
    each test starts with an empty lookup cache. A test that pins the pause
    monkeypatches ``sleep_between_pages`` itself."""
    import modules.autocount.http_source.gentle as gentle

    monkeypatch.setattr(gentle, "sleep_between_pages", lambda seconds, **_kw: True)
    gentle.clear_lookup_cache()
    yield
    gentle.clear_lookup_cache()


@pytest.fixture(autouse=True)
def _no_real_sleep_in_autocount_http_tests(request, monkeypatch):
    """sprint-5/10 S1 review round 1 (should-fix 6) - AC-10-75's bounded
    retry ladder makes a genuine ``time.sleep`` call on a real timeout/5xx;
    several PRE-EXISTING ``test_autocount_http_*`` failure tests never
    monkeypatch it (only ``test_s10_http_retry.py`` did), so they now really
    sleep (~1-5s each) - noticeable machine-wide. Scoped by FILENAME, not a
    blanket suite-wide patch, so a test elsewhere that genuinely wants real
    timing (there are none today, but this stays narrow on principle)."""
    if _HTTP_RETRY_TEST_FILE_RE.match(request.node.fspath.basename):
        monkeypatch.setattr("time.sleep", lambda seconds: None)


# sprint-5/10 confirm-3 N1 - a PUBLIC-looking stub IP for every hostname the
# autocount test files construct a connection/task against
# (``autocount-wrapper.example.com``, ``autocount.example.invalid``, etc). None of these
# resolve for real, and none is meant to - the egress guard
# (``app.services.url_guard``) falls back to "allow" under a resolution
# failure (``strict_dns=False``), so an unstubbed hostname already passed the
# guard, just by way of a REAL ``socket.getaddrinfo`` call reaching out
# first. 8.8.8.8 is definitively public under ``ipaddress`` (unlike, say, the
# TEST-NET-3 range, which the stdlib itself flags ``is_private``).
_PUBLIC_DNS_STUB_IP = "8.8.8.8"


def _stub_getaddrinfo(host, *_args, **_kwargs):
    import socket as _socket_module

    return [(_socket_module.AF_INET, _socket_module.SOCK_STREAM, 6, "", (_PUBLIC_DNS_STUB_IP, 0))]


@pytest.fixture(autouse=True)
def _stub_dns_in_autocount_http_tests(request, monkeypatch):
    """sprint-5/10 confirm-3 N1 - the SAME filename scope as the sleep-stub
    fixture above. ``app.services.url_guard.validate_public_https_url`` (called by
    ``modules.autocount.http_client.assert_autocount_base_url_deliverable``,
    the egress guard every open-REST request re-runs) resolves a non-IP-
    literal ``baseUrl`` host via ``socket.getaddrinfo`` before deciding
    public vs. private - a hostname test host (``autocount-wrapper.example.com``, the
    connection-sizing suite's own ``BASE_URL``) hit a REAL resolver on every
    such test before this fixture existed. Every refusal test in this suite
    uses an IP LITERAL (``169.254.169.254``, ``127.0.0.1``, ``192.168.x.x``)
    so it never calls ``getaddrinfo`` at all and is UNAFFECTED by this stub -
    the guard's own ``ipaddress.ip_address`` branch runs first."""
    if _HTTP_RETRY_TEST_FILE_RE.match(request.node.fspath.basename):
        monkeypatch.setattr("socket.getaddrinfo", _stub_getaddrinfo)


# plan 13 S2 coder, 2026-09-26 - `s13_` added: `test_s13_schedule_floor_
# overlap.py`'s overlap-guard "fires" test genuinely flips a stock task to
# push and lets `sweep_etl_tasks` claim + fire it for real (unlike every
# OTHER s13 test, which patches `HttpApiClient` directly and never reaches
# a real transport) - without this file in scope, the guard never engaged
# and the fired job's real `HttpApiClient` made a real, ~multi-minute call
# to `autocount-wrapper.example.com`, hanging the run. Same class of incident this
# fixture's own docstring already names for `s10_`/`s11_`.
#
# sprint-5/19 - `s19_` added for the same reason: `test_s19_doc_feed_schedule
# .py`'s beat tests let `sweep_doc_feeds` claim + fire a real doc-feed job
# (eager), whose vendor read reached a real transport - ~45 s per test on CI,
# enough to starve a timing-window test on the same xdist worker.
_LIVE_NETWORK_BLOCK_FILE_RE = re.compile(r"^test_(autocount|s10_|s11_|s13_|s14_|s19_)")


class LiveNetworkAttempted(RuntimeError):
    """A test tried to send an ``httpx`` request over a REAL transport
    (``HTTPTransport``/``AsyncHTTPTransport``) instead of a stub. Raised by
    ``_block_live_network_in_autocount_tests`` below - stub the transport
    (``httpx.MockTransport``, or the ``get_http_transport`` FastAPI
    dependency override) instead."""


@pytest.fixture(autouse=True)
def _block_live_network_in_autocount_tests(request, monkeypatch):
    """sprint-5/10 confirm-4 - lane rule: no test under ``test_autocount*.py``
    / ``test_s10_*.py`` may touch the network (the live wrapper 403s the
    default UA and is slow; several individual s10 files already carried
    their own copy of this guard under the name ``_block_live_network``,
    first added 2026-09-20 after a coordinator finding that an earlier
    revision of a delivery-mode test made a real ~8-minute call to
    ``autocount-wrapper.example.com``). This hoists the SAME guard so every file in the
    glob is covered whether or not it remembered its own copy - a file that
    already defines its own autouse ``_block_live_network`` fixture is left
    alone (this fixture no-ops for it) rather than double-patched.
    Raises the NAMED ``LiveNetworkAttempted`` (rather than a bare
    ``RuntimeError``) so a test can assert on it directly."""
    if not _LIVE_NETWORK_BLOCK_FILE_RE.match(request.node.fspath.basename):
        return
    if "_block_live_network" in request.fixturenames:
        return
    import httpx

    real_send = httpx.Client.send
    real_async_send = httpx.AsyncClient.send

    def guarded_send(self, req, *args, **kwargs):
        if isinstance(self._transport, (httpx.HTTPTransport, httpx.AsyncHTTPTransport)):
            raise LiveNetworkAttempted(
                f"blocked a LIVE network call to {req.url} - stub the "
                "transport (httpx.MockTransport) instead."
            )
        return real_send(self, req, *args, **kwargs)

    async def guarded_async_send(self, req, *args, **kwargs):
        if isinstance(self._transport, (httpx.HTTPTransport, httpx.AsyncHTTPTransport)):
            raise LiveNetworkAttempted(
                f"blocked a LIVE network call to {req.url} - stub the "
                "transport (httpx.MockTransport) instead."
            )
        return await real_async_send(self, req, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "send", guarded_send)
    monkeypatch.setattr(httpx.AsyncClient, "send", guarded_async_send)


@pytest.fixture
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _restore_dependency_overrides():
    """A test that replaces a service on ``app`` never leaves it behind: the
    next file would get a service on a closed test database."""
    before = dict(app.dependency_overrides)
    yield
    app.dependency_overrides.clear()
    app.dependency_overrides.update(before)


@pytest.fixture(scope="session")
def _meetings_session_factory_template():
    """Build the ``meetings_session_factory`` seeded database exactly ONCE per
    pytest session and capture it as bytes (module docstring). Mirrors
    ``_ideation_session_factory_template``: every module schema maps onto its
    own attached in-memory db, ``bootstrap_modules`` runs the real global
    install for all of them, and the App Store then installs ``meetings`` for
    the default tenant - so a meetings test gets the same wiring production
    has (permission grants included).
    """
    from modules.autocount.db import AUTOCOUNT_SCHEMA, AutocountBase
    from modules.connector.db import CONNECTOR_SCHEMA, ConnectorBase
    from modules.lead_capture.db import LEAD_CAPTURE_SCHEMA
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA
    from modules.planner3d.db import PLANNER3D_SCHEMA
    from modules.ideation.db import IDEATION_SCHEMA, IdeationBase
    from modules.meetings.db import MEETINGS_SCHEMA, MeetingsBase
    from modules.omnichannel.db import OMNI_SCHEMA, OmniBase

    schema_translate_map = {
        # Every module on disk is globally installed by ``bootstrap_modules``
        # below, so every module schema needs somewhere to live here - one whose
        # schema maps nowhere lands in ERRORED_MODULES and pollutes the run.
        OMNI_SCHEMA: "omni",
        AUTOCOUNT_SCHEMA: "omni",
        IDEATION_SCHEMA: "ideation",
        MEETINGS_SCHEMA: "meetings",
        CONNECTOR_SCHEMA: "connector",
        LEAD_CAPTURE_SCHEMA: "connector",
        HUB_CONNECTOR_SCHEMA: "connector",
        PLANNER3D_SCHEMA: "connector",
        "app_dashboards": "connector",
    }
    engine = _new_test_engine(schema_translate_map)
    Base.metadata.create_all(bind=engine)
    OmniBase.metadata.create_all(bind=engine)
    AutocountBase.metadata.create_all(bind=engine)
    IdeationBase.metadata.create_all(bind=engine)
    MeetingsBase.metadata.create_all(bind=engine)
    ConnectorBase.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    db = TestingSessionLocal()
    seed_statuses(db)
    seed_tenant_transitions(db)
    seed_default_tenant(db)
    seed_platform_tenant(db)
    seed_permissions(db)
    seed_platform_admin(db)
    seed_platform_operator(db, password=PLATFORM_PASSWORD)
    from app.template_engine.seed_templates import seed_platform_templates

    seed_platform_templates(db)

    admin_role = Role(
        tenant_id=DEFAULT_TENANT_ID,
        name="Admin",
        description="Full system access",
        is_system=True,
    )
    admin_role.permissions = tenant_admin_grant(db, DEFAULT_TENANT_ID)
    db.add(admin_role)
    db.flush()

    demo = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=ACTIVE_EMAIL,
        password=hash_password(ACTIVE_PASSWORD),
        name="Demo User",
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    demo.roles = [admin_role]
    db.add(demo)
    db.commit()

    from app.module_loader import bootstrap_modules
    from app.services.app_store_service import AppStoreService

    bootstrap_modules(engine=engine, db=db)
    AppStoreService(db).install(DEFAULT_TENANT_ID, "meetings")
    db.close()

    blobs = _capture_sqlite_databases(engine, ("main", "omni", "ideation", "meetings", "connector"))
    engine.dispose()
    return blobs, schema_translate_map


@pytest.fixture
def meetings_session_factory(_meetings_session_factory_template):
    blobs, schema_translate_map = _meetings_session_factory_template
    engine = _new_test_engine(schema_translate_map)
    _restore_sqlite_databases(engine, blobs)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    yield TestingSessionLocal

    engine.dispose()


# --- Claude connector (plan sprint-4/19) -------------------------------------


@pytest.fixture(scope="session")
def _connector_session_factory_template():
    """Build the ``connector_session_factory`` seeded database exactly ONCE per
    pytest session (module docstring): the connector module installed for the
    default tenant, mirroring ``_ideation_session_factory_template``."""
    from modules.autocount.db import AUTOCOUNT_SCHEMA, AutocountBase
    from modules.connector.db import CONNECTOR_SCHEMA, ConnectorBase
    from modules.lead_capture.db import LEAD_CAPTURE_SCHEMA
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA
    from modules.planner3d.db import PLANNER3D_SCHEMA
    from modules.ideation.db import IDEATION_SCHEMA, IdeationBase
    from modules.meetings.db import MEETINGS_SCHEMA, MeetingsBase
    from modules.omnichannel.db import OMNI_SCHEMA, OmniBase

    schema_translate_map = {
        OMNI_SCHEMA: "omni",
        AUTOCOUNT_SCHEMA: "omni",
        IDEATION_SCHEMA: "ideation",
        MEETINGS_SCHEMA: "meetings",
        CONNECTOR_SCHEMA: "connector",
        LEAD_CAPTURE_SCHEMA: "connector",
        HUB_CONNECTOR_SCHEMA: "connector",
        PLANNER3D_SCHEMA: "connector",
        "app_dashboards": "connector",
    }
    engine = _new_test_engine(schema_translate_map)
    Base.metadata.create_all(bind=engine)
    OmniBase.metadata.create_all(bind=engine)
    AutocountBase.metadata.create_all(bind=engine)
    IdeationBase.metadata.create_all(bind=engine)
    MeetingsBase.metadata.create_all(bind=engine)
    ConnectorBase.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    db = TestingSessionLocal()
    seed_statuses(db)
    seed_tenant_transitions(db)
    seed_default_tenant(db)
    seed_platform_tenant(db)
    seed_permissions(db)
    seed_platform_admin(db)
    seed_platform_operator(db, password=PLATFORM_PASSWORD)
    from app.template_engine.seed_templates import seed_platform_templates

    seed_platform_templates(db)

    admin_role = Role(
        tenant_id=DEFAULT_TENANT_ID,
        name="Admin",
        description="Full system access",
        is_system=True,
    )
    admin_role.permissions = tenant_admin_grant(db, DEFAULT_TENANT_ID)
    db.add(admin_role)
    db.flush()
    demo = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=ACTIVE_EMAIL,
        password=hash_password(ACTIVE_PASSWORD),
        name="Demo User",
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    demo.roles = [admin_role]
    db.add(demo)
    db.commit()

    from app.module_loader import bootstrap_modules
    from app.services.app_store_service import AppStoreService

    bootstrap_modules(engine=engine, db=db)
    AppStoreService(db).install(DEFAULT_TENANT_ID, "connector")
    db.close()

    blobs = _capture_sqlite_databases(engine, ("main", "omni", "ideation", "meetings", "connector"))
    engine.dispose()
    return blobs, schema_translate_map


@pytest.fixture
def connector_session_factory(_connector_session_factory_template):
    """SQLite session factory with the connector module mounted + installed for the
    default tenant (mirrors ``ideation_session_factory``)."""
    blobs, schema_translate_map = _connector_session_factory_template
    engine = _new_test_engine(schema_translate_map)
    _restore_sqlite_databases(engine, blobs)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    yield TestingSessionLocal

    engine.dispose()


@pytest.fixture
def connector_client(connector_session_factory, monkeypatch):
    """HTTPS TestClient (the binding cookie is Secure) with two configured products
    (``acme``, ``beta``, both owned by the default tenant) and public base
    ``https://ss.test``. Env is reset on teardown."""
    from modules.connector import registry
    from modules.connector.services import product_client
    from tests.connector_support import PUBLIC_BASE, make_env

    def override_get_db():
        db = connector_session_factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(settings, "public_base_url", PUBLIC_BASE)
    registry.set_env_for_tests(make_env())
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, base_url="https://testserver") as c:
        c._factory = connector_session_factory
        yield c
    app.dependency_overrides.clear()
    registry.set_env_for_tests(None)
    product_client.TRANSPORT = None


@pytest.fixture
def fake_product(connector_client):
    """Installs an httpx.MockTransport emulating the ``acme`` product."""
    from modules.connector.services import product_client
    from tests.connector_support import FakeProduct

    fp = FakeProduct()
    product_client.TRANSPORT = fp.transport()
    yield fp
    product_client.TRANSPORT = None


def _reset_key_limit_state(module) -> None:
    """Return the key limiter's process-level state to its initial values:
    cached client, warning timers and parsed overrides. Uses the module's own
    `reset_state()` when it has one, else clears the known private names."""
    reset = getattr(module, "reset_state", None)
    if callable(reset):
        reset()
    for name in list(vars(module)):
        if name == "_client" or name.startswith(("_last_warn", "_warned", "_overrides_", "_parsed_")):
            setattr(module, name, None)


@pytest.fixture(autouse=True)
def key_limit_redis(monkeypatch):
    """No test touches a real Redis: the key limiter's client getter
    (`modules.omnichannel.services.key_limits.get_redis`) returns a fresh
    in-memory fakeredis per test, and the limiter's cached client, warning
    timers and parsed overrides start empty. Yields the fake."""
    import fakeredis

    fake = fakeredis.FakeStrictRedis()
    try:
        from modules.omnichannel.services import key_limits
    except ImportError:
        yield fake
        return
    _reset_key_limit_state(key_limits)
    monkeypatch.setattr(key_limits, "get_redis", lambda: fake, raising=False)
    yield fake
    _reset_key_limit_state(key_limits)


@pytest.fixture(autouse=True)
def autocount_server_gate_off():
    """AUTOCOUNT-LOAD-STRATEGY: the one-request-per-server gate and safety
    stop are off unless a test switches them on with its own fakeredis
    (``tests/test_autocount_load_strategy.py``) - no test reaches a real Redis."""
    try:
        from modules.autocount.http_source import server_gate
    except ImportError:
        yield
        return
    server_gate.set_client(False)
    yield
    server_gate.set_client(False)


@pytest.fixture(autouse=True)
def autocount_office_hours_offline(monkeypatch):
    """AUTOCOUNT-LOAD-STRATEGY: no test reads a real Sorento CRM work calendar;
    the read answers "no calendar" (every hour is office hours) unless a test
    puts the real reader back (``tests/test_autocount_office_hours.py``)."""
    try:
        from modules.autocount import office_hours
    except ImportError:
        yield
        return
    office_hours.clear_cache()
    monkeypatch.setattr(
        office_hours, "_fetch", lambda *a, **k: office_hours.CalendarRead(hours=None, error=None),
    )
    yield
    office_hours.clear_cache()


class _EchoDocDb:
    """Plan 73 test default: the AutoCount DB read echoes the document's own header and rows, every row's Further
    Description as the GET carries it (else empty). A test that cares patches ``WriteFrame._line_notes_source``."""

    def read(self, kind, doc):
        from modules.autocount.write_back.line_notes import DB_HEADER_KEYS, DB_ROW_KEYS

        header = {k: doc[k] for k in DB_HEADER_KEYS if k in doc}
        rows = {}
        for row in doc.get("Details") or []:
            stored = {k: row[k] for k in DB_ROW_KEYS if k in row}
            stored["FurtherDescription"] = row.get("FurtherDescription", "")
            rows[row.get("DtlKey")] = stored
        return {"header": header, "rows": rows}

    def read_so_notes(self, doc):
        """SS-FURTHER-DESC-SEND: a sales order's stored Further Description per row, echoed from the GET (else "")."""
        return {row.get("DtlKey"): row.get("FurtherDescription", "") for row in doc.get("Details") or []} or None


@pytest.fixture(autouse=True)
def _default_line_notes_source(monkeypatch):
    if "modules.autocount.write_back.frame" not in __import__("sys").modules:
        # not loaded yet: patch lazily once a test imports it (most autocount tests import it at collection)
        return
    from modules.autocount.write_back.frame import WriteFrame

    monkeypatch.setattr(WriteFrame, "_line_notes_source", lambda self, company: _EchoDocDb(), raising=False)


@pytest.fixture
def no_timeout_resend(monkeypatch):
    """Pin AUTOCOUNT_WRITE_TIMEOUT_RETRIES to 0 for tests about the unknown-outcome path itself: one injected
    timeout must leave the write pending, with no resend that a fake vendor would answer."""
    monkeypatch.setattr(settings, "autocount_write_timeout_retries", 0)
