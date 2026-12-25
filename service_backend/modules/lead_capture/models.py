"""Lead Capture models - all in ``app_lead_capture`` (plan 64 section 4).

Every table carries ``tenant_id`` as a plain indexed column (no cross-schema FK,
BL-030). Leads are personal data: the answers (``fields_encrypted``), the raw
platform payload (``raw_encrypted``) and every delivery body
(``body_encrypted``) are Fernet-encrypted with core ``app/secrets.py``
(AC-64-55); only ``email`` / ``phone_e164`` stay plain for duplicate checks and
search. Page tokens and endpoint secrets are Fernet too; gateway keys are
stored as a sha256 hash only.
"""

from __future__ import annotations
import uuid

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.sql import func
from sqlalchemy.types import JSON

from app.models.utc_datetime import UTCDateTime

from .db import LeadCaptureBase

_JSON = JSON(none_as_null=True)

SOURCE_DRAFT = "DRAFT"
SOURCE_WAITING_FOR_TEST = "WAITING_FOR_TEST"
SOURCE_LIVE = "LIVE"
SOURCE_NEEDS_RECONNECT = "NEEDS_RECONNECT"
SOURCE_DISCONNECTED = "DISCONNECTED"
# States that receive and deliver leads (AC-64-16: a source waiting for its
# test lead already routes; the first test lead flips it to LIVE).
SOURCE_ROUTING_STATES = (SOURCE_WAITING_FOR_TEST, SOURCE_LIVE)

PLATFORM_FACEBOOK = "facebook"
# Google Ads lead form, guided path (card 68a): Google POSTs to our inbound URL.
PLATFORM_GOOGLE = "google"
# One Google Form (its answers are read every few minutes).
PLATFORM_GOOGLE_FORMS = "google_forms"
MODE_GUIDED = "guided"

DELIVERY_PENDING = "PENDING"
DELIVERY_SUCCESS = "SUCCESS"
DELIVERY_FAILED = "FAILED"


def _uuid() -> str:
    return str(uuid.uuid4())


def _created() -> Column:
    return Column(UTCDateTime(), server_default=func.now(), nullable=False)


class LcSource(LeadCaptureBase):
    """One connected lead source (a Facebook Page for one tenant). D13: one
    routing (WAITING_FOR_TEST or LIVE) source per (tenant, platform, Page); the cross-tenant rule is applied by the
    connect service under an advisory lock, not by an index."""

    __tablename__ = "lc_source"
    __table_args__ = (
        Index("ix_lc_source_tenant", "tenant_id"),
        Index("ix_lc_source_account", "platform", "account_ref"),
        Index(
            "uq_lc_source_live_account",
            "tenant_id",
            "platform",
            "account_ref",
            unique=True,
            postgresql_where=text("status IN ('WAITING_FOR_TEST', 'LIVE')"),
            sqlite_where=text("status IN ('WAITING_FOR_TEST', 'LIVE')"),
        ),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    platform = Column(String(32), nullable=False)
    mode = Column(String(16), nullable=False, default="auto")
    name = Column(String(200), nullable=False, default="")
    status = Column(String(32), nullable=False, default=SOURCE_DRAFT)
    account_ref = Column(String(64), nullable=True)
    account_name = Column(String(200), nullable=True)
    config_json = Column(_JSON, nullable=True)
    field_map_json = Column(_JSON, nullable=True)
    # Forms whose leads arrived with no field map (AC-64-35 notice data):
    # {formId: {"formId", "formName", "unmappedCount"}}.
    needs_mapping_json = Column(_JSON, nullable=True)
    credentials_encrypted = Column(Text, nullable=True)  # Fernet {"pageToken": ...}
    source_key = Column(String(64), nullable=True, unique=True)
    cursor_at = Column(UTCDateTime(), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = _created()
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    last_lead_at = Column(UTCDateTime(), nullable=True)
    # Backfill job (AC-64-28, migration 0004): last run and its error, shown
    # with the source so the job is never silent.
    backfill_last_run_at = Column(UTCDateTime(), nullable=True)
    backfill_last_error = Column(String(500), nullable=True)
    # Claim of a run in flight (cleared at the end; a claim older than the
    # stale limit is taken over, so a crashed worker never blocks for good).
    backfill_started_at = Column(UTCDateTime(), nullable=True)
    # Migration 0008. Who signed in (null = not known for this platform).
    account_email = Column(String(254), nullable=True)
    # {"code", "questionKeys"}: still receives leads, but needs a person.
    problem_json = Column(_JSON, nullable=True)
    # An import of old answers: asked for (null = none open) and its claim.
    import_requested_at = Column(UTCDateTime(), nullable=True)
    import_started_at = Column(UTCDateTime(), nullable=True)


class LcSourceEvent(LeadCaptureBase):
    """A source's History (AC-64-38, migration 0004): connected, reconnected,
    forms changed, needs reconnect, disconnected - who, on behalf of whom,
    when, old -> new. No token, key or personal data ever lands here."""

    __tablename__ = "lc_source_event"
    __table_args__ = (Index("ix_lc_source_event_source", "tenant_id", "source_id", "created_at"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    source_id = Column(String, ForeignKey("lc_source.id"), nullable=False)
    action = Column(String(32), nullable=False)
    actor_type = Column(String(8), nullable=False)  # user | key | system
    actor_id = Column(String, nullable=True)  # user id or gateway key id
    on_behalf_of_id = Column(String, nullable=True)  # impersonated user, when any
    from_value = Column(String(500), nullable=True)
    to_value = Column(String(500), nullable=True)
    created_at = _created()


class LcSettings(LeadCaptureBase):
    __tablename__ = "lc_settings"

    tenant_id = Column(String, primary_key=True)
    allow_shared_pages = Column(Boolean, nullable=False, default=False)
    # Lead clean-up (clean_up_service): off until a person turns it on.
    clean_up_enabled = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    clean_up_days = Column(Integer, nullable=False, default=90, server_default=text("90"))
    updated_by = Column(String, nullable=True)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class LcCleanUpEvent(LeadCaptureBase):
    """History of the lead clean-up's setting, and of each Run now: who, on
    behalf of whom, when, old -> new. Counts only, never personal data."""

    __tablename__ = "lc_clean_up_event"
    __table_args__ = (Index("ix_lc_clean_up_event_tenant", "tenant_id", "created_at"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    action = Column(String(32), nullable=False)
    actor_id = Column(String, nullable=True)
    on_behalf_of_id = Column(String, nullable=True)  # impersonated user, when any
    from_value = Column(String(100), nullable=True)
    to_value = Column(String(100), nullable=True)
    created_at = _created()


class LcJobRun(LeadCaptureBase):
    """A scheduled task's last run for one company (the Scheduled tasks list)."""

    __tablename__ = "lc_job_run"

    tenant_id = Column(String, primary_key=True)
    job = Column(String(64), primary_key=True)
    last_run_at = Column(UTCDateTime(), nullable=False)
    last_error = Column(String(500), nullable=True)


class LcLead(LeadCaptureBase):
    """One captured lead per (source, platform lead id) - AC-64-27/37."""

    __tablename__ = "lc_lead"
    __table_args__ = (
        UniqueConstraint("source_id", "platform_lead_id", name="uq_lc_lead_source_platform_id"),
        Index("ix_lc_lead_tenant_received", "tenant_id", "received_at", "id"),
        Index("ix_lc_lead_tenant_phone", "tenant_id", "phone_e164"),
        Index("ix_lc_lead_tenant_email", "tenant_id", "email"),
        # The clean-up's due query (migration 20261223_0320).
        Index(
            "ix_lc_lead_tenant_kept",
            "tenant_id",
            "received_at",
            "id",
            postgresql_where=text("purged_at IS NULL"),
            sqlite_where=text("purged_at IS NULL"),
        ),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    source_id = Column(String, ForeignKey("lc_source.id"), nullable=False)
    platform = Column(String(32), nullable=False)
    platform_lead_id = Column(String(64), nullable=False)
    form_id = Column(String(64), nullable=True)
    form_name = Column(String(200), nullable=True)  # migration 0002; null = Meta gave none
    received_at = Column(UTCDateTime(), nullable=False)
    platform_created_at = Column(UTCDateTime(), nullable=True)
    fields_encrypted = Column(Text, nullable=True)  # Fernet {"fields": {...}, "answers": [...]}
    raw_encrypted = Column(Text, nullable=True)  # Fernet {"raw": <platform lead object>}
    attribution_json = Column(_JSON, nullable=True)  # ids only, no personal data
    phone_e164 = Column(String(32), nullable=True)
    email = Column(String(320), nullable=True)
    duplicate_of = Column(String, nullable=True)
    is_test = Column(Boolean, nullable=False, default=False)
    # Brought in by "import existing" (migration 0008).
    is_backfill = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    purged_at = Column(UTCDateTime(), nullable=True)  # personal data deleted (clean_up_service)


class LcConsumerField(LeadCaptureBase):
    """The consumer CRM's own lead fields (AC-64-61), per product (tenant):
    the map targets. None stored = the default targets name/phone/email/notes."""

    __tablename__ = "lc_consumer_field"

    tenant_id = Column(String, primary_key=True)
    key = Column(String(64), primary_key=True)
    label = Column(String(200), nullable=False)
    type = Column(String(16), nullable=False, default="text")
    sort = Column(Integer, nullable=False, default=0)


class LcWebhookEndpoint(LeadCaptureBase):
    __tablename__ = "lc_webhook_endpoint"
    __table_args__ = (Index("ix_lc_webhook_endpoint_tenant", "tenant_id"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    url = Column(String(2048), nullable=False)
    events_json = Column(_JSON, nullable=False, default=list)
    secret_encrypted = Column(Text, nullable=False)  # Fernet {"secret": ...}
    active = Column(Boolean, nullable=False, default=True)
    last_success_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()


class LcDelivery(LeadCaptureBase):
    """One event to one endpoint. ``body_encrypted`` holds the exact JSON body
    (personal data, so Fernet); a redelivery resends it with a new signature."""

    __tablename__ = "lc_delivery"
    __table_args__ = (
        Index("ix_lc_delivery_tenant", "tenant_id"),
        Index("ix_lc_delivery_due", "status", "next_at"),
        Index("ix_lc_delivery_lead", "lead_id"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    endpoint_id = Column(String, ForeignKey("lc_webhook_endpoint.id"), nullable=False)
    lead_id = Column(String, nullable=True)
    event = Column(String(32), nullable=False)
    body_encrypted = Column(Text, nullable=False)
    attempt = Column(Integer, nullable=False, default=0)
    next_at = Column(UTCDateTime(), nullable=True)
    status = Column(String(16), nullable=False, default=DELIVERY_PENDING)
    last_code = Column(Integer, nullable=True)
    last_error = Column(String(500), nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()


class LcApiKey(LeadCaptureBase):
    """Gateway key (D8, AC-64-72): ``fxl_live_`` + secret, returned once; only a
    sha256 hash and an 8-char lookup prefix are stored. Mirrors the omnichannel
    and autocount keys (BL-SS-210 duplication, acknowledged)."""

    __tablename__ = "lc_api_key"
    __table_args__ = (
        Index("ix_lc_api_key_tenant", "tenant_id"),
        Index("ix_lc_api_key_prefix", "key_prefix"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    name = Column(String(200), nullable=False, default="")
    key_prefix = Column(String(16), nullable=False)
    key_hash = Column(String(64), nullable=False)
    key_last4 = Column(String(4), nullable=False, default="")
    created_by = Column(String, nullable=True)
    created_at = _created()
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)
    # Origins a connect session may post back to (AC-64-06, migration 0005):
    # ["https://crm.example.com", ...]; NULL or [] = no connect sessions.
    allowed_origins_json = Column(_JSON, nullable=True)
    # FOSS-28 (migration 0007): "manage" = every gateway route (owner ruling
    # D13: keys, settings); "leads" = every route except /keys and /settings
    # (it still runs sources, fields and webhooks). NULL (a row
    # written before 0007's backfill) reads as "manage".
    scope = Column(String(16), nullable=True, default="manage")


class LcApiAudit(LeadCaptureBase):
    """One row per gateway call: tenant, key, route, status. No payload."""

    __tablename__ = "lc_api_audit"
    __table_args__ = (
        Index("ix_lc_api_audit_tenant", "tenant_id"),
        Index("ix_lc_api_audit_created_at", "created_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    key_id = Column(String, nullable=False)
    method = Column(String(8), nullable=False)
    route = Column(String(200), nullable=False)
    status_code = Column(Integer, nullable=False)
    created_at = _created()


SESSION_KIND_WIZARD = "wizard"  # a hosted wizard URL (AC-64-06)
SESSION_KIND_LOGIN = "login"  # a product's own Facebook login (gateway, no URL)


class LcConnectSession(LeadCaptureBase):
    """A hosted-wizard connect session (AC-64-06/07/20, migration 0005).

    ``wizard``: made by ``POST /connect-sessions`` (gateway key) or by a staff
    user; the URL carries a one-time secret whose sha256 is ``token_hash``.
    Opening it (``redeem``) sets ``consumed_at`` once and hands out a scoped
    ``lead_capture_embed`` token bound to this row.
    ``login``: a product's own wizard exchanged a Facebook code through the
    gateway; ``id`` is the opaque ``loginId`` it passes back on connect.

    ``meta_encrypted`` (Fernet ``{"userToken", "dev"}``) holds the Facebook
    token from the login step; it never leaves the server."""

    __tablename__ = "lc_connect_session"
    __table_args__ = (
        Index("ix_lc_connect_session_tenant", "tenant_id"),
        Index("ix_lc_connect_session_expires", "expires_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    kind = Column(String(16), nullable=False, default=SESSION_KIND_WIZARD)
    key_id = Column(String, nullable=True)
    user_id = Column(String, nullable=True)
    return_origin = Column(String(255), nullable=True)
    source_id = Column(String, nullable=True)  # a source this session works on
    token_hash = Column(String(64), nullable=True, unique=True)
    expires_at = Column(UTCDateTime(), nullable=False)
    consumed_at = Column(UTCDateTime(), nullable=True)
    finished_at = Column(UTCDateTime(), nullable=True)
    meta_encrypted = Column(Text, nullable=True)
    meta_expires_at = Column(UTCDateTime(), nullable=True)
    # Google sign-in (plan 68): Fernet {refreshToken, accessToken, email, dev}.
    google_encrypted = Column(Text, nullable=True)
    google_expires_at = Column(UTCDateTime(), nullable=True)
    # Migration 0008: the channel the page opens on, where it ends, and the
    # Google Forms sign-in (Fernet {refreshToken, accessToken, email, dev}).
    channel = Column(String(32), nullable=True)
    stop_after = Column(String(16), nullable=True)
    google_forms_encrypted = Column(Text, nullable=True)
    google_forms_expires_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()
