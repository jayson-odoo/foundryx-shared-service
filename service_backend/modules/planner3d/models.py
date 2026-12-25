"""Planner 3D models - all in ``app_planner3d``. ``tenant_id`` is a plain
indexed column (no cross-schema FK). Files hold a storage KEY, never a URL."""

from __future__ import annotations
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.types import JSON

from app.models.utc_datetime import UTCDateTime

from .db import Planner3dBase

_JSON = JSON(none_as_null=True)

KIND_MODEL = "model"
KIND_RENDER = "render"
KIND_CONVERT = "convert"
KINDS = (KIND_MODEL, KIND_RENDER, KIND_CONVERT)

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUSES = (STATUS_QUEUED, STATUS_RUNNING, STATUS_SUCCEEDED, STATUS_FAILED, STATUS_CANCELLED)

# Engine of a job. Model jobs run only on the Claude engine inside Shared Service
# (SS-PLANNER3D-REMOVE-GPU-ENGINE: the GPU / TripoSR engine is dropped). Render /
# convert jobs run on the Mac pull worker and carry the ``LEGACY_ENGINE_GPU`` label,
# as do history rows from before the drop (NULL on rows older than the column = gpu).
# ``LEGACY_ENGINE_GPU`` is a history label only: no model job and no setting gets it.
ENGINE_CLAUDE = "claude"
ENGINES = (ENGINE_CLAUDE,)
LEGACY_ENGINE_GPU = "gpu"
# Paid AI room picture of a studio design (DESIGNER-3D-AI-RENDER): run by the background worker, never by the
# pull worker, and never requeued (a second run would pay twice).
ENGINE_GEMINI = "gemini"

DIRECTION_IN = "in"
DIRECTION_OUT = "out"


def _uuid() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class P3Job(Planner3dBase):
    __tablename__ = "p3_job"
    __table_args__ = (
        Index("ix_p3_job_tenant_created", "tenant_id", "created_at"),
        Index("ix_p3_job_queue", "status", "kind", "created_at"),
        # One live Idempotency-Key per tenant (S1, contract 3.7). The column is
        # cleared when its 24 hour window has passed, so the key can be reused.
        Index("uq_p3_job_idempotency", "tenant_id", "idempotency_ref", unique=True),
        # PLANNER-3D-PUB-S5: renders of one saved design (per-design budget, public reads).
        Index("ix_p3_job_design", "tenant_id", "design_id"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    kind = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, default=STATUS_QUEUED)
    engine = Column(String(32), nullable=True)
    params_json = Column(_JSON, nullable=True)
    error_code = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    progress = Column(Integer, nullable=False, default=0)
    gpu_seconds = Column(Float, nullable=True)
    peak_rss_mb = Column(Integer, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    worker_name = Column(String(100), nullable=True)
    claimed_at = Column(UTCDateTime(), nullable=True)
    heartbeat_at = Column(UTCDateTime(), nullable=True)
    approved_candidate = Column(String(64), nullable=True)
    source_job_id = Column(String, nullable=True)
    created_by_user_id = Column(String, nullable=True)
    # S1 gateway: the key that submitted the job, the consumer's Idempotency-Key and
    # the sha256 of the submitted body (contract 3.7). NULL for staff jobs.
    api_key_id = Column(String, nullable=True)
    idempotency_ref = Column(String(128), nullable=True)
    request_hash = Column(String(64), nullable=True)
    # US$ the job spent (SS-PLANNER3D-JOBS-LIST adds the column; a Claude job run in
    # Shared Service writes its FULL spend here as each API call returns, failed
    # versions included). ``usage_json``: tokens / calls / model of that spend.
    # PLANNER-3D-PUB-S5: a render of a saved design names the design, the revision it drew
    # and the captured view (contract 3.4 / 3.5 ``designId``); NULL on every other job.
    design_id = Column(String(64), nullable=True)
    design_revision = Column(Integer, nullable=True)
    view = Column(String(16), nullable=True)
    cost_usd = Column(Float, nullable=True)
    usage_json = Column(_JSON, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)
    started_at = Column(UTCDateTime(), nullable=True)
    finished_at = Column(UTCDateTime(), nullable=True)


class P3JobFile(Planner3dBase):
    __tablename__ = "p3_job_file"
    __table_args__ = (
        UniqueConstraint("job_id", "direction", "name", name="uq_p3_job_file_name"),
        Index("ix_p3_job_file_job", "tenant_id", "job_id"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    job_id = Column(String, ForeignKey("p3_job.id"), nullable=False)
    direction = Column(String(3), nullable=False)
    role = Column(String(32), nullable=False)
    name = Column(String(100), nullable=False)
    mime = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    storage_key = Column(String(500), nullable=False)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


# ── S1 gateway (lane PLANNER-3D-S1) ─────────────────────────────────────────

DELIVERY_PENDING = "PENDING"
DELIVERY_SUCCESS = "SUCCESS"
DELIVERY_FAILED = "FAILED"


class P3ApiKey(Planner3dBase):
    """Tenant gateway key (contract 2.1): ``fx3_live_`` + secret, shown once; only a
    sha256 hash and an 8-character lookup prefix are stored. Repeats the lead-capture
    key table (cross-module reads are not allowed, BL-SS-210)."""

    __tablename__ = "p3_api_key"
    __table_args__ = (
        Index("ix_p3_api_key_tenant", "tenant_id"),
        Index("ix_p3_api_key_prefix", "key_prefix"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    name = Column(String(200), nullable=False, default="")
    key_prefix = Column(String(16), nullable=False)
    key_hash = Column(String(64), nullable=False)
    key_last4 = Column(String(4), nullable=False, default="")
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)


class P3ApiAudit(Planner3dBase):
    """One row per gateway call whose key resolved: tenant, key, route, status. No payload."""

    __tablename__ = "p3_api_audit"
    __table_args__ = (
        Index("ix_p3_api_audit_tenant", "tenant_id"),
        Index("ix_p3_api_audit_created_at", "created_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    key_id = Column(String, nullable=False)
    method = Column(String(8), nullable=False)
    route = Column(String(200), nullable=False)
    status_code = Column(Integer, nullable=False)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3Upload(Planner3dBase):
    """An input image sent with ``POST /uploads`` (contract 3.2). ``used_at`` is set when
    a job takes it; an unused upload is removed after ``expires_at``."""

    __tablename__ = "p3_upload"
    __table_args__ = (
        Index("ix_p3_upload_tenant", "tenant_id"),
        Index("ix_p3_upload_expiry", "used_at", "expires_at"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False)
    api_key_id = Column(String, nullable=True)
    mime = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    storage_key = Column(String(500), nullable=False)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False)
    used_at = Column(UTCDateTime(), nullable=True)


class P3Receiver(Planner3dBase):
    """A tenant's webhook receiver (contract 5.1). The signing secret is Fernet-encrypted."""

    __tablename__ = "p3_receiver"
    __table_args__ = (Index("ix_p3_receiver_tenant", "tenant_id"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    url = Column(String(2048), nullable=False)
    events_json = Column(_JSON, nullable=False, default=list)
    secret_encrypted = Column(Text, nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    last_success_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3Delivery(Planner3dBase):
    """One event to one receiver (contract 5.2-5.4). ``body_encrypted`` holds the exact
    JSON body; a retry resends it with a new signature."""

    __tablename__ = "p3_delivery"
    __table_args__ = (
        Index("ix_p3_delivery_tenant", "tenant_id"),
        Index("ix_p3_delivery_due", "status", "next_at"),
        Index("ix_p3_delivery_job", "job_id"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    receiver_id = Column(String, ForeignKey("p3_receiver.id"), nullable=False)
    job_id = Column(String, nullable=True)
    event_id = Column(String(64), nullable=False)
    event = Column(String(40), nullable=False)
    body_encrypted = Column(Text, nullable=False)
    attempt = Column(Integer, nullable=False, default=0)
    next_at = Column(UTCDateTime(), nullable=True)
    status = Column(String(16), nullable=False, default=DELIVERY_PENDING)
    last_code = Column(Integer, nullable=True)
    last_error = Column(String(500), nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


# ── Claude engine in Shared Service (SS-PLANNER3D-CLAUDE-WORKER) ────────────

DEFAULT_JOB_CAP_USD = 2.0
DEFAULT_MONTHLY_CAP_USD = 50.0
# PLANNER-3D-PUB-S3 (contract 4, 7.3): Saves (so leads) one tenant's public planner accepts per
# UTC day, all its companies together.
DEFAULT_PUBLIC_DAILY_SAVES = 200
DEFAULT_STUDIO_DAILY_STARTS = 200
DEFAULT_STUDIO_HOURLY_STARTS = 30
DEFAULT_PUBLIC_RENDERS_PER_DESIGN = 3
DEFAULT_PUBLIC_DAILY_RENDERS = 20


class P3Settings(Planner3dBase):
    """One row per tenant, created on the first save; no row = the defaults
    (engine claude, US$2 per job, US$50 per calendar month UTC, no connection).
    The Anthropic key itself stays in the core ``connections`` row (Fernet);
    only that row's id is kept here."""

    __tablename__ = "p3_settings"

    tenant_id = Column(String, primary_key=True)
    model_engine = Column(String(16), nullable=False, default=ENGINE_CLAUDE)
    anthropic_connection_id = Column(String, nullable=True)
    job_cap_usd = Column(Float, nullable=False, default=DEFAULT_JOB_CAP_USD)
    monthly_cap_usd = Column(Float, nullable=False, default=DEFAULT_MONTHLY_CAP_USD)
    # PLANNER-3D-PUBLIC-S1: the public bathroom planner page. OFF until staff turn it on.
    public_planner_enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    # PLANNER-3D-PUB-S3: daily Save budget of the public planner (contract 4).
    public_daily_saves = Column(
        Integer, nullable=False, default=DEFAULT_PUBLIC_DAILY_SAVES, server_default=str(DEFAULT_PUBLIC_DAILY_SAVES)
    )
    # PLANNER-3D-PUB-S5: render budgets of the public planner (contract 4) and the staff-only
    # test-tenant switch that shows Render with the stub engine (contract 6.3).
    public_renders_per_design = Column(
        Integer, nullable=False, default=DEFAULT_PUBLIC_RENDERS_PER_DESIGN,
        server_default=str(DEFAULT_PUBLIC_RENDERS_PER_DESIGN),
    )
    public_daily_renders = Column(
        Integer, nullable=False, default=DEFAULT_PUBLIC_DAILY_RENDERS, server_default=str(DEFAULT_PUBLIC_DAILY_RENDERS)
    )
    stub_renders_on_public_page = Column(Boolean, nullable=False, default=False, server_default="false")
    # DESIGNER-3D-FINISH S2: the designer studio, for CRM users and for guests. Both OFF until staff turn
    # them on; neither follows ``public_planner_enabled``.
    studio_staff_enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    studio_public_enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    # Designs the public designer page may start per UTC day, all companies together (BL-SS-384).
    studio_daily_starts = Column(
        Integer, nullable=False, default=DEFAULT_STUDIO_DAILY_STARTS, server_default=str(DEFAULT_STUDIO_DAILY_STARTS)
    )
    # The same per hour and connection: a showroom's devices share one (crew s49).
    studio_hourly_starts = Column(
        Integer, nullable=False, default=DEFAULT_STUDIO_HOURLY_STARTS, server_default=str(DEFAULT_STUDIO_HOURLY_STARTS)
    )
    # DESIGNER-3D-AI-RENDER: paid AI room pictures in the studio, OFF until staff turn them on, and the core
    # ``connections`` row (provider gemini) that holds the key.
    studio_pictures_enabled = Column(Boolean, nullable=False, default=False, server_default="false")
    gemini_connection_id = Column(String, nullable=True)
    updated_by = Column(String, nullable=True)
    updated_at = Column(UTCDateTime(), default=_now, onupdate=_now, nullable=False)


class P3SettingsEvent(Planner3dBase):
    """Who turned the paid AI room pictures on or off, or changed their connection (append-only, like the core
    ``connection_events``). Shown as is: "On" / "Off" or the connection's name then, never a key or an id.
    ``who`` = the real person's name then; ``on_behalf_of`` = the colleague they acted as, when they did."""

    __tablename__ = "p3_settings_event"
    __table_args__ = (Index("ix_p3_settings_event_tenant_created", "tenant_id", "created_at"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    action = Column(String(64), nullable=False)
    old_value = Column(String, nullable=True)
    new_value = Column(String, nullable=True)
    # Link targets of the two names above, only for a row about a connection (never shown).
    old_connection_id = Column(String, nullable=True)
    new_connection_id = Column(String, nullable=True)
    who = Column(String(300), nullable=True)
    on_behalf_of = Column(String(300), nullable=True)
    actor_user_id = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3JobRun(Planner3dBase):
    """Last run of each 3D Planner scheduled task (owner standing rule: every background
    job is listed with last run, last error and Run now). Platform-wide ticks, one row each;
    ``last_error`` is a plain fixed sentence, never exception text (it is shown to every tenant)."""

    __tablename__ = "p3_job_run"

    job = Column(String(64), primary_key=True)
    last_run_at = Column(UTCDateTime(), nullable=True)
    last_error = Column(String(500), nullable=True)


# ── Public planner (PLANNER-3D-PUBLIC-S1, contract 7.1) ─────────────────────

COMPANY_CODE_MAX = 32


class P3Company(Planner3dBase):
    """A CRM company code that names a public planner page (``/p/<code>/planner``).

    ``code`` is kept as the CRM spells it; ``code_lookup`` (trimmed, lower case) is unique
    across SS, so the code alone finds the tenant. Only a platform operator registers,
    changes or removes a code (contract 7.1, 8); tenant staff set the active flag and the
    display name."""

    __tablename__ = "p3_company"
    __table_args__ = (
        UniqueConstraint("code_lookup", name="uq_p3_company_code_lookup"),
        Index("ix_p3_company_tenant", "tenant_id"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    code = Column(String(COMPANY_CODE_MAX), nullable=False)
    code_lookup = Column(String(COMPANY_CODE_MAX), nullable=False)
    display_name = Column(String(200), nullable=True)
    active = Column(Boolean, nullable=False, default=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3Design(Planner3dBase):
    """A design saved from the public planner (PLANNER-3D-PUB-S3, contract 5.5 and 7.3).

    ``id`` is ``dsn_`` + 128 random bits (the share link needs nothing else). Only the
    edit token's sha256 is kept. ``person_encrypted`` is the Fernet-encrypted name /
    mobile / email the customer typed: never a plain column, never returned by a
    public route, never logged. ``consent_json`` holds the ticks and the exact sentence
    shown. Lines and scene hold product codes and positions only, never a price."""

    __tablename__ = "p3_design"
    __table_args__ = (
        Index("ix_p3_design_tenant_created", "tenant_id", "created_at"),
        Index("ix_p3_design_company", "company_id"),
    )

    id = Column(String(64), primary_key=True)
    tenant_id = Column(String, nullable=False)
    company_id = Column(String, ForeignKey("p3_company.id"), nullable=False)
    revision = Column(Integer, nullable=False, default=1)
    edit_token_hash = Column(String(64), nullable=False)
    planner_code = Column(String(64), nullable=True)
    person_encrypted = Column(Text, nullable=False)
    consent_json = Column(_JSON, nullable=False)
    room_json = Column(_JSON, nullable=False)
    lines_json = Column(_JSON, nullable=False)
    scene_json = Column(_JSON, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)
    saved_at = Column(UTCDateTime(), default=_now, nullable=False)


ENGINE_STUB = "stub"
CAPTURE_VIEWS = ("hero", "top", "current")
CAPTURE_ROLES = ("scene", "depth", "mask")


class P3DesignCapture(Planner3dBase):
    """One capture PNG of a saved revision (PLANNER-3D-PUB-S5, contract 3.4 / 7.3): per view
    (hero, top, current) the plain scene, the depth picture and the mask (one flat colour per
    line). A render job copies them as its inputs. Only the newest revision's captures are
    kept: Save again replaces them. ``mask_colours_json`` (on the mask row) maps lineId to
    the colour that marks it."""

    __tablename__ = "p3_design_capture"
    __table_args__ = (
        Index("ix_p3_design_capture_design", "tenant_id", "design_id", "revision"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    design_id = Column(String(64), ForeignKey("p3_design.id"), nullable=False)
    revision = Column(Integer, nullable=False)
    view = Column(String(16), nullable=False)
    role = Column(String(16), nullable=False)
    mime = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    width = Column(Integer, nullable=False)
    height = Column(Integer, nullable=False)
    storage_key = Column(String(500), nullable=False)
    mask_colours_json = Column(_JSON, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3StudioTicket(Planner3dBase):
    """A one-time designer studio launch ticket (ECOHUB-DESIGNER-FORK, plan planner3d-studio s1 D2).

    The CRM asks for one with its gateway key for one of its users; the EDS copy trades it
    once for a studio token. Only the ticket's sha256 is kept. ``used_at`` set = spent."""

    __tablename__ = "p3_studio_ticket"
    __table_args__ = (
        UniqueConstraint("ticket_hash", name="uq_p3_studio_ticket_hash"),
        Index("ix_p3_studio_ticket_tenant", "tenant_id", "created_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    company_id = Column(String, ForeignKey("p3_company.id"), nullable=False)
    ticket_hash = Column(String(64), nullable=False)
    user_ref = Column(String(100), nullable=False)
    user_name = Column(String(200), nullable=False)
    role = Column(String(20), nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False)
    used_at = Column(UTCDateTime(), nullable=True)
    # The CRM lead the designer was opened from ({id, code, customer}; slice 3 D1), or None.
    lead_json = Column(_JSON, nullable=True)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3StudioDesign(Planner3dBase):
    """A design made in the designer studio (EDS copy). ``draft_json`` is the EDS design
    document as sent; SS reads only its MEP points' product codes (pricing). Scope is the
    tenant and the company code: every salesperson of the company sees it (plan D7)."""

    __tablename__ = "p3_studio_design"
    __table_args__ = (Index("ix_p3_studio_design_scope", "tenant_id", "company_id", "updated_at"),)

    id = Column(String(64), primary_key=True)
    tenant_id = Column(String, nullable=False)
    company_id = Column(String, ForeignKey("p3_company.id"), nullable=False)
    name = Column(String(120), nullable=False)
    lead_ref = Column(String(100), nullable=True)
    draft_json = Column(_JSON, nullable=False)
    draft_version = Column(Integer, nullable=False, default=1)
    version_count = Column(Integer, nullable=False, default=0)
    # The CRM quotation the last Send answered (``studio_adapter/quotations.py``); NULL = never sent.
    quotation_json = Column(_JSON, nullable=True)
    # Made by a visitor of the public designer page; the salesperson code on that visitor's link.
    guest = Column(Boolean, nullable=False, default=False, server_default="false")
    planner_code = Column(String(64), nullable=True)
    # The visitor's details once sent (Fernet) and their consent; NULL = not sent. Never logged, never in a studio answer.
    person_encrypted = Column(Text, nullable=True)
    consent_json = Column(_JSON, nullable=True)
    # A guest design linked to its lead: ``{version, name, draftVersion}`` the visitor keeps seeing (``designs.hand_over``).
    handover_json = Column(_JSON, nullable=True)
    created_by_ref = Column(String(100), nullable=False)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)
    updated_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3StudioDesignVersion(Planner3dBase):
    """A frozen copy of a studio design's draft (``POST .../versions``)."""

    __tablename__ = "p3_studio_design_version"
    __table_args__ = (UniqueConstraint("design_id", "version", name="uq_p3_studio_design_version"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    design_id = Column(String(64), ForeignKey("p3_studio_design.id"), nullable=False)
    version = Column(Integer, nullable=False)
    label = Column(String(120), nullable=False)
    draft_json = Column(_JSON, nullable=False)
    created_by_name = Column(String(200), nullable=False)
    created_at = Column(UTCDateTime(), default=_now, nullable=False)


class P3StudioLead(Planner3dBase):
    """A CRM lead the studio has been opened from (ECOHUB-DESIGNER-FORK, plan planner3d-studio s3 D3).

    Only what the CRM put on a ticket: the studio's lead picker and lead label read these; no CRM
    read API. One row per (company, CRM lead id), refreshed on every ticket."""

    __tablename__ = "p3_studio_lead"
    __table_args__ = (
        UniqueConstraint("company_id", "lead_id", name="uq_p3_studio_lead_company_lead"),
        Index("ix_p3_studio_lead_company_seen", "company_id", "seen_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    company_id = Column(String, ForeignKey("p3_company.id"), nullable=False)
    lead_id = Column(String(64), nullable=False)
    code = Column(String(64), nullable=True)
    customer = Column(String(200), nullable=True)
    seen_at = Column(UTCDateTime(), default=_now, nullable=False)
