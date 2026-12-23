"""FastAPI application factory and router wiring."""
import logging
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.v1 import (
    ai,
    app_store,
    auth,
    avatars,
    branding,
    catalog,
    documents,
    emails,
    forms,
    health,
    impersonation,
    imports,
    integration_logs,
    integrations,
    jobs,
    me,
    permissions,
    platform_ops,
    platform_tenant_branding,
    platform_tenant_modules,
    platform_tenants,
    numbering,
    pending_actions,
    reviews,
    roles,
    rules,
    statuses,
    teams,
    templates,
    terminology,
    users,
    workflows,
)
from app.config import settings
from app.module_loader import load_modules
from app.services.email_dispatcher import start_dispatcher, stop_dispatcher


class _SweepDisabled(Exception):
    """``background_job_orphan_sweep_on_startup`` is off - skip, silently."""


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Module schema drift guard (issue #89, prod 26 Sep 2026): refuse to serve
    # when any installed module's database schema is BEHIND this code (named
    # ModuleSchemaDrift; the gunicorn worker fails to boot, the container never
    # goes healthy, the blue/green swap aborts). A DB AHEAD of this code (the
    # new colour already migrated) only warns. No-op on non-Postgres engines.
    # Runs after start.sh's bootstrap and even when SKIP_MIGRATIONS=1 skipped it.
    from app.database import engine as _engine
    from app.module_platform.drift_guard import run_startup_guard

    run_startup_guard(_engine)
    # Derived / computed status (sprint-4/03) - register the re-eval subscriber
    # on the domain-event bus (idempotent). Child/owner changes auto-advance
    # records along their AUTO edges.
    from app.status_engine.derived import install_derived_status

    install_derived_status()
    # Storage-key location registry (sprint-4/10) - register core scalar/JSON
    # locations so a storage migration finds every asset (idempotent; modules
    # register their own via register_module_boot).
    from app.storage_migration.core_locations import ensure_core_locations
    from app.storage_migration.service import register_storage_migration_handler

    ensure_core_locations()
    # Storage migration is the first background-job type (sprint-4/10 Slice 2).
    register_storage_migration_handler()
    # Deferred actions - the grace-window engine (sprint-4/23, T5). Idempotent;
    # module-provided deferred actions register at their own boot hook.
    from app.deferred_actions.handlers import register_deferred_actions

    register_deferred_actions()
    # Teams capability seam (plan 28 S1, D-A8-3) - idempotent; must also run on
    # the module_loader entry points (API router-load + Celery worker boot) so
    # every process that can resolve `team.resolve@1`/etc. has them registered.
    from app.services.team_capabilities import ensure_team_capabilities

    ensure_team_capabilities()
    # Orphaned-job sweep (fix/job-lease-orphan-sweep, prod 2026-09-07): a job
    # left RUNNING by the previous process (deploy drain, crash) is failed
    # here so the scheduler stops skipping its task forever. Guarded like the
    # other startup hooks - a sweep failure must never keep the app down.
    try:
        from app.database import SessionLocal
        from app.jobs.service import sweep_orphaned_jobs

        if not settings.background_job_orphan_sweep_on_startup:
            raise _SweepDisabled()

        from app.module_loader import run_module_startup_sweeps

        _db = SessionLocal()
        try:
            _swept = sweep_orphaned_jobs(_db)
            # module-owned leftovers of a dead process (e.g. an AutoCount write
            # operation stranded in_progress); each module isolated (D8)
            _module_swept = run_module_startup_sweeps(_db)
        finally:
            _db.close()
        if _swept:
            logging.getLogger("foundryx.jobs").warning(
                "startup orphan sweep failed %d job(s) left running by a previous process", _swept
            )
        for _name, _count in _module_swept.items():
            logging.getLogger("foundryx.jobs").warning(
                "startup sweep: module %s reconciled %d item(s) left by a previous process", _name, _count
            )
    except _SweepDisabled:
        pass
    except Exception:  # noqa: BLE001 - startup must not die on the sweep
        logging.getLogger("foundryx.jobs").exception("startup orphan sweep failed")
    # Email outbox dispatcher (plan 09 §5) - daemon thread, gated by an
    # explicit settings flag (conftest turns it off; tests drive
    # dispatch_pending() directly against their own session).
    if settings.email_dispatcher_enabled:
        start_dispatcher()
    yield
    if settings.email_dispatcher_enabled:
        stop_dispatcher()


# Request URLs (which can carry query secrets) must never reach INFO logs, whatever
# the root level becomes.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Behind Caddy the API lives under a STRIPPED path prefix (`BACKEND_PATH`, e.g.
# `/be`, carried by PUBLIC_BASE_URL). Swagger UI must fetch the spec at
# <prefix>/openapi.json and "Try it out" must call <prefix>/..., but the app
# itself still routes on root paths - so only the docs + `servers` get the
# prefix. NOT `root_path`: that would make request.url.path carry the prefix
# and break the `/api/v1/` prefix checks (api_errors, activity log).
_DOCS_PREFIX = urlparse(settings.public_base_url).path.rstrip("/")

app = FastAPI(
    title="Foundryx Shared Service API",
    debug=settings.debug,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    # FOSS-29: the spec is served by `openapi_spec` below, behind the same gate
    # as the docs pages. `app.openapi()` still builds it in process.
    openapi_url=None,
    servers=[{"url": _DOCS_PREFIX}] if _DOCS_PREFIX else None,
)

_OPENAPI_PATH = "/openapi.json"
# FOSS-29: the API docs and the spec are open only on these environments (a
# developer box, CI, a crew test copy). Production, and any name not listed
# (a typo fails closed), answers 404 as if the routes did not exist. Read per
# request.
_DOCS_ENVIRONMENTS = frozenset({"development", "test", "staging"})


def api_docs_open() -> bool:
    return (settings.environment or "").strip().lower() in _DOCS_ENVIRONMENTS


def _docs_gate() -> None:
    if not api_docs_open():
        raise HTTPException(status_code=404, detail="Not Found")


@app.get(_OPENAPI_PATH, include_in_schema=False)
def openapi_spec() -> JSONResponse:
    _docs_gate()
    return JSONResponse(app.openapi())


@app.get("/docs", include_in_schema=False)
def swagger_ui() -> HTMLResponse:
    _docs_gate()
    return get_swagger_ui_html(
        openapi_url=f"{_DOCS_PREFIX}{_OPENAPI_PATH}", title=f"{app.title} - Swagger UI"
    )


@app.get("/redoc", include_in_schema=False)
def redoc_ui() -> HTMLResponse:
    _docs_gate()
    return get_redoc_html(openapi_url=f"{_DOCS_PREFIX}{_OPENAPI_PATH}", title=f"{app.title} - ReDoc")


# Structured error envelope for the public gateway API (`/api/v1/*`, AC-01-36).
from app.api_errors import install_api_error_handler  # noqa: E402

install_api_error_handler(app)

from app.link_tokens import LinkTokenError  # noqa: E402


async def _link_token_error(request, exc: LinkTokenError):  # noqa: ANN001
    # FOSS-27: a reshown link that cannot be sealed/unsealed fails closed with
    # a plain message, never a plaintext write and never a 500 stack.
    from fastapi.responses import JSONResponse

    return JSONResponse(status_code=503, content={"detail": exc.message})


app.add_exception_handler(LinkTokenError, _link_token_error)

# Every 502 or 504 leaves as 503 with its own body, since the edge in front of the
# backend replaces a 502 or 504 with its own page (app/edge_status.py). Registered
# FIRST, so it is the innermost middleware: the activity log records the 503 the
# caller receives.
from app.edge_status import EdgeStatusMiddleware  # noqa: E402

app.add_middleware(EdgeStatusMiddleware)

# Body size cap for the API-key gateway. Registered BEFORE the activity
# middleware, so it sits just INSIDE it: the activity row of a refused call is
# written with its real 422 answer (the cap swallows the disconnect it handed the
# app, so nothing surfaces as a 500). It stays inside both CORS layers (the 422
# carries CORS headers) and runs before routing and the key dependency. A call
# refused on its declared length has no resolved key yet, so it has no row.
from app.gateway_body_cap import GatewayBodyCapMiddleware  # noqa: E402

app.add_middleware(GatewayBodyCapMiddleware)

# Developer Logs / Integration Activity (sprint-4/12) - logs one inbound_api row
# per public-gateway request (path-prefix scoped, failure-isolated, records
# AFTER the response so it never slows/breaks the observed call).
from app.activity_log.middleware import GatewayActivityMiddleware  # noqa: E402

app.add_middleware(GatewayActivityMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    # Tenant subdomains (plan 07 §6) - <slug>.localhost in dev, prod via env.
    allow_origin_regex=settings.cors_origin_regex or None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Module-registered public CORS prefixes (plan sprint-4/34 review round 1,
# S9). A module that mounts a `"public": true` router whose allowed origins
# are TENANT data - a web chat channel's own `allowedOrigins`, which this
# service's `CORS_ORIGINS` env knows nothing about - registers its prefix +
# an origin resolver at boot (`register_public_cors_prefix`), and this ONE
# generic, pure-ASGI middleware answers the preflight and strips the stray
# `Access-Control-Allow-Credentials` that `CORSMiddleware` stamps on before
# it even checks the origin. Core holds no module path constants; a request
# outside every registered prefix is handed straight down untouched.
#
# Registered AFTER `CORSMiddleware`: `add_middleware` inserts at index 0
# (LIFO), so this ends up OUTSIDE it - the only position from which it can
# short-circuit an `OPTIONS` before `CORSMiddleware` refuses it, and edit the
# header `CORSMiddleware` has already added.
from app.module_platform.public_cors_middleware import PublicCorsMiddleware  # noqa: E402

app.add_middleware(PublicCorsMiddleware)

# Plan 34 - one read-transaction scope per request, so a network seam can end
# the read transaction an earlier threadpool hop of the SAME request began
# (the sync auth dependency reads the user) and never another request's.
# Added last = outermost, so every middleware's own session shares it too.
from app.database import ReadTransactionScopeMiddleware  # noqa: E402

app.add_middleware(ReadTransactionScopeMiddleware)

# Frontend NextAuth calls ${BACKEND_API_URL}/auth/login
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(users.router, prefix="/users", tags=["users"])
app.include_router(roles.router, prefix="/roles", tags=["roles"])
# Teams (plan 28, roadmap A8) - core grouping of tenant users, next to roles.
app.include_router(teams.router, prefix="/teams", tags=["teams"])
app.include_router(permissions.router, prefix="/permissions", tags=["permissions"])
app.include_router(impersonation.router, prefix="/impersonation", tags=["impersonation"])
app.include_router(me.router, prefix="/me", tags=["me"])
# App Store (plan 08): tenant-side storefront + operator override.
app.include_router(app_store.router, prefix="/app-store", tags=["app-store"])
# Integration core (plan 09): connections registry + guided setup.
app.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
# Centralized background jobs + storage migration (sprint-4/10). No prefix - the
# router owns its own paths (/jobs, /storage/migrations).
app.include_router(jobs.router, tags=["jobs"])
# Public payment-webhook receiver (sprint-4/07 Cluster F slice 3) - no auth.
app.include_router(
    integrations.webhooks_router, prefix="/integrations/webhooks", tags=["integrations"]
)
# Status engine (sprint-2/01): graph CRUD + the entity registry.
app.include_router(statuses.router, prefix="/statuses", tags=["statuses"])
app.include_router(statuses.entities_router, prefix="/status-entities", tags=["statuses"])
# Tenant branding (sprint-2/03): own-tenant editor + pre-auth consumption.
app.include_router(branding.router, prefix="/branding", tags=["branding"])
app.include_router(branding.public_router, prefix="/public/branding", tags=["branding"])
# Avatars render in <img> (no Bearer header) - public like branding assets.
app.include_router(avatars.public_router, prefix="/public/avatars", tags=["avatars"])
# Rule engine (sprint-2/02): fact whitelist + rules observability.
app.include_router(rules.facts_router, prefix="/rule-facts", tags=["rules"])
app.include_router(rules.rules_router, prefix="/rules", tags=["rules"])
# Template engine + email log (plan sprint-2/07).
app.include_router(templates.router, prefix="/templates", tags=["templates"])
app.include_router(emails.router, prefix="/emails", tags=["emails"])
# Workflow engine (plan sprint-2/08): the last core engine.
app.include_router(workflows.router, prefix="/workflows", tags=["workflows"])
# Terminology (plan sprint-3/08, F10): per-tenant entity relabeling. Read is
# authenticated-only (the client-cache source); edits gated terminology.manage.
app.include_router(terminology.router, prefix="/terminology", tags=["terminology"])

# Core AI subsystem (Phase B-i slice 1). Agents + skills ride ai_agents.read/
# .manage; traces ride a SEPARATE ai_traces.read (raw prompts/completions).
# LLM connections need no new permission - they ride integrations.read/.manage.
app.include_router(ai.agents_router, prefix="/ai/agents", tags=["ai"])
app.include_router(ai.skills_router, prefix="/ai/skills", tags=["ai"])
app.include_router(ai.traces_router, prefix="/ai/traces", tags=["ai"])

# Numbering engine (sprint-4/07, Cluster F) - read numbering.read, edit .manage.
app.include_router(numbering.router, prefix="/numbering", tags=["numbering"])
# Import engine (plan sprint-3/09, F8): generic bulk import for opt-in lists.
app.include_router(imports.router, prefix="/imports", tags=["imports"])
# Developer Logs / Integration Activity console (sprint-4/12) - read API.
app.include_router(
    integration_logs.router, prefix="/integration-logs", tags=["integration-logs"]
)
# Form engine (plan sprint-3/01): the 5th core engine - capture + the scoped
# submission status machine (one /submissions router for cross-form reads).
# Generic Review/Approval engine (plan sprint-4/06 Part 2): core, horizontal.
app.include_router(reviews.router, prefix="/reviews", tags=["reviews"])

app.include_router(forms.router, prefix="/forms", tags=["forms"])
app.include_router(forms.submissions_router, prefix="/submissions", tags=["forms"])
# Pre-auth public form fill/submit (subdomain tenant in path, uniform 404).
app.include_router(forms.public_router, prefix="/public/forms", tags=["forms"])
# Document management / the Drive (plan sprint-3/04) - folders/files/versions,
# upload, sandboxed serve, trash, types, settings, async ZIP jobs.
app.include_router(documents.router, prefix="/documents", tags=["documents"])

app.include_router(catalog.products_router, prefix="/products", tags=["catalog"])
app.include_router(catalog.categories_router, prefix="/product-categories", tags=["catalog"])
app.include_router(catalog.settings_router, prefix="/settings", tags=["settings"])
# Pre-auth public share surface (plan sprint-3/05) - token self-identifies the
# tenant; uniform 404; own throttle bucket; honeypot; CSP-sandbox serving.
app.include_router(
    documents.public_router, prefix="/public/documents", tags=["documents"]
)
# Platform Console (operator-only - require_platform_permission, plan 07).
app.include_router(platform_tenants.router, prefix="/platform/tenants", tags=["platform"])
app.include_router(
    platform_tenant_modules.router, prefix="/platform/tenants", tags=["platform"]
)
app.include_router(
    platform_tenant_branding.router, prefix="/platform/tenants", tags=["platform"]
)
# Worker liveness (sprint-5/11 S1, AC-11-86) - per-queue Celery freeze
# visibility; reuses the existing tenants.read platform permission (R11).
app.include_router(platform_ops.router, prefix="/platform/ops", tags=["platform"])
app.include_router(health.router, tags=["health"])
# Deferred actions - the grace-window engine (sprint-4/23, T5).
app.include_router(
    pending_actions.router, prefix="/api/v1/pending-actions", tags=["pending-actions"]
)

# Installed App-Store modules (omnichannel, …) hook in via the loader.
load_modules(app)


@app.get("/")
def root() -> dict:
    return {"name": "Foundryx EMS API", "status": "ok"}
