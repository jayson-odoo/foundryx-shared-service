"""Omnichannel module models - all live in the ``app_omnichannel`` schema.

Every tenant-scoped table carries ``tenant_id`` (FK core ``tenants``) and, where
workspace-scoped, ``workspace_id``. Datetimes are tz-aware UTC (CLAUDE.md rule).
Contacts/messages/identities/templates/quick_replies tables are created here
(schema is owned by plan 04) but only operated on from plan 05.
"""
import uuid
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.types import JSON
from sqlalchemy.sql import case, false, func, text
from app.models.utc_datetime import UTCDateTime

from .db import OmniBase


def _uuid() -> str:
    return str(uuid.uuid4())


# Full outbound/inbound message-type vocabulary (plan 12 §Locked D3). Slice 1
# sends/receives the media set; INTERACTIVE*/LOCATION/CONTACTS/REACTION land in
# slices 2/3 (the enum is widened now so their rows validate).
MESSAGE_TYPES = (
    "TEXT",
    "IMAGE",
    "VIDEO",
    "AUDIO",
    "VOICE",
    "DOCUMENT",
    "STICKER",
    "INTERACTIVE",
    "INTERACTIVE_REPLY",
    "LOCATION",
    "CONTACTS",
    "REACTION",
    "TEMPLATE",
)
# The media-bearing kinds handled by the upload-by-id pipeline (Slice 1).
MEDIA_MESSAGE_TYPES = ("IMAGE", "VIDEO", "AUDIO", "VOICE", "DOCUMENT", "STICKER")


class Status(OmniBase):
    """Static lookup for workspace/channel/thread state (no transition engine yet)."""

    __tablename__ = "statuses"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    scope = Column(String, nullable=False)  # WORKSPACE | CHANNEL | THREAD
    key = Column(String, nullable=False)  # OPEN | SNOOZED | CLOSED | ACTIVE | ...
    label = Column(String, nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    is_terminal = Column(Boolean, nullable=False, default=False)

    __table_args__ = (UniqueConstraint("tenant_id", "scope", "key", name="uq_status_scope_key"),)


class ClientApp(OmniBase):
    """One consuming application (for example EcoHub) inside a tenant.

    Groups the tenant's workspaces and partner keys: client app -> workspaces
    -> channels. Migration 0032 made one client app per existing workspace
    name (same-name workspaces share one); a dashboard-created workspace gets
    its own, a partner-created one joins the calling key's. Exactly one client
    app per tenant ``is_default`` (the one of the tenant's default workspace):
    the parent of a partner key that has none. A workspace can be re-pointed
    to another client app of the same tenant. No secrets live here (keys stay
    hashed on their own tables). ``status`` DISABLED is enforced only on the
    partner routes. ``slug`` is left NULL (reserved for a later admin API).
    ``allowed_return_origins`` is reserved for a later release and unused.
    """

    __tablename__ = "client_apps"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    slug = Column(String, nullable=True)
    is_default = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    status = Column(String, nullable=False, default="ACTIVE", server_default=text("'ACTIVE'"))
    allowed_return_origins = Column(JSON(none_as_null=True), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("status IN ('ACTIVE', 'DISABLED')", name="ck_client_apps_status"),
        Index("uq_client_apps_tenant_slug", "tenant_id", "slug", unique=True),
        # One client app per normalised name (trimmed, case-insensitive) per
        # tenant: the backfill and the create paths find-or-create by it.
        Index("uq_client_apps_tenant_name", "tenant_id", text("lower(trim(name))"), unique=True),
        Index(
            "uq_client_apps_tenant_default",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_default = true"),
            sqlite_where=text("is_default = 1"),
        ),
    )


class Workspace(OmniBase):
    __tablename__ = "workspaces"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    # The client app this workspace belongs to (migration 0032). Nullable for
    # backward compatibility: an older running version inserts without it; a
    # NULL is resolved by the backfill rule and persisted (`client_app_service`).
    client_app_id = Column(
        String,
        ForeignKey("client_apps.id", name="fk_workspaces_client_app_id"),
        nullable=True,
        index=True,
    )
    name = Column(String, nullable=False)
    status_id = Column(String, ForeignKey("statuses.id"), nullable=True)
    is_default = Column(Boolean, nullable=False, default=False)
    is_trashed = Column(Boolean, nullable=False, default=False)
    # plan sprint-4/31 S2 (D-A5-15) - the `omnichannel.assign_conversation`
    # round-robin mode's cursor (last-assigned member's user id, or NULL). No
    # separate pointer table - one workspace, one cursor.
    round_robin_cursor = Column(String, nullable=True)
    # S7 partner path: the partner's own organisation id (`externalOrgId`).
    # NULL for every dashboard-created workspace. Unique per client app among
    # live rows (partial index, migration 0032; it was per tenant in 0031),
    # which makes the partner PUT idempotent and race-safe.
    external_ref = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_workspaces_client_app_external_ref",
            "client_app_id",
            "external_ref",
            unique=True,
            postgresql_where=text("external_ref IS NOT NULL AND is_trashed = false"),
            sqlite_where=text("external_ref IS NOT NULL AND is_trashed = 0"),
        ),
    )


class WorkspaceMember(OmniBase):
    __tablename__ = "workspace_members"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    user_id = Column(String,nullable=False, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_member"),
    )


class Channel(OmniBase):
    __tablename__ = "channels"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    channel_type = Column(String, nullable=False, default="WHATSAPP")
    name = Column(String, nullable=False)
    credentials_json = Column(Text, nullable=True)  # Fernet-encrypted
    waba_id = Column(String, nullable=True)
    # Service-wide unique among live channels via a PARTIAL unique index (migration
    # 0002, WHERE phone_number_id IS NOT NULL AND is_trashed=false) - inbound
    # routing keys off it (O(1)). index=True mirrors that for the create_all path.
    phone_number_id = Column(String, nullable=True, index=True)
    display_phone_number = Column(String, nullable=True)
    # Plan 32 (A7a, D-A7-3) - the Messenger/Instagram routing key (PAGE_ID / IG
    # account id), byte-for-byte the `phone_number_id` design above: an
    # unauthenticated webhook resolves the OWNING TENANT by this id GLOBALLY
    # (never from the payload's tenant-editable content), so it carries its
    # own service-wide PARTIAL UNIQUE index over live rows (migration 0017).
    # index=True mirrors that for the create_all path.
    external_account_id = Column(String, nullable=True, index=True)
    external_account_name = Column(String, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True)
    status_id = Column(String, ForeignKey("statuses.id"), nullable=True)
    webhook_verify_token = Column(String, nullable=True)
    last_verified_at = Column(UTCDateTime(), nullable=True)
    # ── WABA configuration mirror (plan 06 §2; Meta system-of-record, synced) ──
    business_account_name = Column(String, nullable=True)  # GET /{waba_id}?fields=name
    verified_name = Column(String, nullable=True)  # from fetch_phone_details
    # ── WhatsApp Business Profile mirror (write-through, plan 06 §2) ──
    profile_about = Column(String, nullable=True)
    profile_address = Column(String, nullable=True)
    profile_description = Column(Text, nullable=True)
    profile_email = Column(String, nullable=True)
    profile_vertical = Column(String, nullable=True)  # Meta industry enum value
    profile_website_1 = Column(String, nullable=True)
    profile_website_2 = Column(String, nullable=True)
    profile_picture_url = Column(String, nullable=True)  # display-only (upload BL-108)
    profile_synced_at = Column(UTCDateTime(), nullable=True)
    # Plan 29 (A4, D-A4-12) - a per-channel broadcast pacing tier; NULL falls
    # back to the conservative global default (`settings.
    # omnichannel_broadcast_rate_per_second`). Wired up by S2's chunk pacing;
    # the column ships in S1 so the migration + create_all mirror land once.
    broadcast_rate_per_second = Column(Integer, nullable=True)
    # ── Web chat widget (plan 34 / A7b S1, D-A7B-10/D-A7B-25) ───────────────
    # The 32-char opaque key a customer's public website snippet carries -
    # the ONLY channel-identifying value that leaves the backend on a public
    # surface. NULL on every other channel type. Carries its OWN service-wide
    # PARTIAL UNIQUE index over live rows (migration 0021), byte-for-byte the
    # `phone_number_id`/`external_account_id` design: an unauthenticated
    # loader request resolves the owning tenant by this id GLOBALLY, never
    # from client-supplied content. index=True mirrors that for create_all.
    widget_key = Column(String, nullable=True, index=True)
    # Appearance/greetings/pre-chat toggles/allowed origins - everything a
    # widget needs EXCEPT the secret (which stays in `credentials_json`,
    # Fernet-encrypted, matching every other channel type's credential
    # storage). `JSON(none_as_null=True)` per the house rule.
    widget_config_json = Column(JSON(none_as_null=True), nullable=True)
    # Mass-revocation counter (D-A7B-5/D-A7B-6) - bumped ONLY by "sign out all
    # visitors"; every issued visitor token embeds the epoch it was minted
    # against and is refused once this no longer matches. Rotating the widget
    # SECRET never touches this column, and vice versa.
    widget_token_epoch = Column(Integer, nullable=False, default=0)
    is_trashed = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MetaConnectSession(OmniBase):
    """Plan 32 S3 (A7a, D-A7-15) - a short-lived, single-use, tenant-and-user-
    bound handle for the Messenger/Instagram connect flow. ``POST
    /meta/pages`` exchanges the OAuth code server-side and stores the
    resulting user token HERE, Fernet-encrypted, so it never reaches the
    browser; the opaque ``id`` is what the client actually receives. ``POST
    /meta/connect`` decrypts it, re-derives the page list, provisions the
    channel and stamps ``consumed_at`` (single use). 5-minute TTL
    (``expires_at``); swept on every ``/meta/pages`` call."""

    __tablename__ = "meta_connect_sessions"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    user_id = Column(String, nullable=False)
    channel_type = Column(String, nullable=False)  # FACEBOOK | INSTAGRAM
    credentials_json = Column(Text, nullable=False)  # Fernet-encrypted user token
    consumed_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False, index=True)


class Contact(OmniBase):
    """Consolidated CRM profile + thread metadata (operated on in plan 05)."""

    __tablename__ = "contacts"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    first_name = Column(String, nullable=True)
    last_name = Column(String, nullable=True)
    email = Column(String, nullable=True)
    phone = Column(String, nullable=True, index=True)
    # Normalized digits-only mirror of `phone` (plan 26 S1, D-A2-9) - maintained
    # on every write path that sets `phone` (see `phone.py digits_only`), backed
    # by an index so the within-workspace phone stitch/lookup no longer scans
    # every contact. Deliberately NO unique constraint - phone uniqueness per
    # workspace is service-enforced (S2); a pre-existing tenant may already
    # carry duplicates (a unique index would fail the backfill migration).
    phone_digits = Column(String, nullable=True, index=True)
    avatar_url = Column(String, nullable=True)
    # Descriptive marker only (plan 33 D-A6-3) - NEVER the idempotency key
    # (that is `migration_refs`, below). Nullable/indexed; value e.g.
    # "respondio". Set ONLY on a contact the migration itself CREATED - a
    # pre-existing contact the migration MERGED into keeps its own history
    # honest (it wasn't "migrated in", one of its rows was).
    migrated_from = Column(String, nullable=True, index=True)
    # `none_as_null=True` (house rule) - without it a Python `None` assignment
    # stores a JSON `null` scalar instead of a SQL NULL, which then breaks
    # `jsonb_each`/`jsonb_typeof` on Postgres reads (review round 2, finding
    # B) and confuses `IS NOT NULL` filters the same way plan-02's rule-engine
    # lesson describes.
    custom_fields_json = Column(JSON(none_as_null=True), nullable=True)
    assigned_user_id = Column(String,nullable=True)
    # Federated (embed) assignee - set instead of ``assigned_user_id`` when the
    # thread is assigned by an external agent (plan 11H Slice 1). Plain indexed
    # str, no FK (mirrors ``assigned_user_id`` - external_agent lives in this
    # schema but the no-FK convention keeps the assignee columns symmetric).
    assigned_external_agent_id = Column(String, nullable=True, index=True)
    # A CORE `public.teams` id (plan 28 S2, D-A8-3) - plain indexed String, NO
    # cross-schema FK (the `lifecycle_status_id`/BL-030 pattern). Validated at
    # save through the teams capability (`team_directory.validate_assignable`)
    # and resolved tenant-scoped at read (`team_directory.names`); a foreign or
    # unknown id must never resolve to another tenant's team.
    assigned_team_id = Column(String, nullable=True, index=True)
    status_id = Column(String, ForeignKey("statuses.id"), nullable=True)
    priority = Column(String, nullable=False, default="MEDIUM")
    # ── Contact data model (plan 25 S1/S2) ──────────────────────────────────
    # BCP-47 tag (e.g. "en", "zh-Hans"); ISO-3166 alpha-2 upper-cased.
    language = Column(String, nullable=True)
    country_code = Column(String, nullable=True)
    # Plain indexed column pointing at a CORE `statuses` row - no cross-schema
    # FK (BL-030 pattern, matches `assigned_external_agent_id` above). Set by
    # S2 (the scoped `omnichannel_contact_lifecycle` status entity); stays NULL
    # until that lands, and the wire `lifecycle` field stays null until then.
    lifecycle_status_id = Column(String, nullable=True, index=True)
    csw_expires_at = Column(UTCDateTime(), nullable=True)
    last_incoming_message_at = Column(UTCDateTime(), nullable=True)
    last_message_at = Column(UTCDateTime(), nullable=True)
    # When an agent last opened the thread - unreadCount = inbound newer than
    # this (plan 05; added Phase B, idempotent ALTER in bootstrap.install).
    agent_last_read_at = Column(UTCDateTime(), nullable=True)
    # Plan 27 A3 (D-A3-12): the ONE outbound seam (`MessageService._mark_agent_
    # message`) stamps this on every AGENT send - text/media/structured, NEVER
    # an internal note. Powers the Unreplied filter + Longest-waiting sort +
    # first-agent-reply detection without a per-row correlated subquery.
    last_agent_message_at = Column(UTCDateTime(), nullable=True, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContactChannelIdentity(OmniBase):
    __tablename__ = "contact_channel_identities"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    contact_id = Column(String, ForeignKey("contacts.id"), nullable=False, index=True)
    channel_id = Column(String, ForeignKey("channels.id"), nullable=False, index=True)
    external_user_id = Column(String, nullable=False)
    profile_name = Column(String, nullable=True)
    # Plan 32 (A7a, D-A7-5) - the per-identity messaging window (one contact
    # can now be reachable on three channels with three independent windows,
    # so the window instant moves off the single `contacts.csw_expires_at`
    # column onto the identity it actually belongs to). `contacts.csw_
    # expires_at` keeps being dual-written for WhatsApp only (F4) - these
    # three columns are what every OTHER channel type reads.
    window_expires_at = Column(UTCDateTime(), nullable=True)
    human_agent_expires_at = Column(UTCDateTime(), nullable=True)
    last_inbound_at = Column(UTCDateTime(), nullable=True)
    # Plan 34 (A7b S1, D-A7B-19) - a presence marker ("visitor closed the tab
    # 12 minutes ago"), NOT a window/authorization fact. Meaningless-and-NULL
    # for every other channel type (no backfill). Stamped by S3's outbound/
    # inbound seams; the column ships in S1 so the migration + create_all
    # mirror land once, alongside the three sibling columns above.
    last_seen_at = Column(UTCDateTime(), nullable=True)
    # Plan 34 review round 1 (B3) - values a WEB CHAT visitor typed into the
    # pre-chat form: `{"name"?, "email"?, "phone"?}`, all optional, all
    # UNVERIFIED and all attacker-choosable (the widget key is public page
    # source). They live HERE, on the identity, precisely so they are NOT the
    # contact's `email`/`phone`/`phone_digits` - those are inbound STITCH KEYS
    # (`InboundService._resolve_contact` -> `find_by_phone_in_workspace`), and
    # letting an anonymous internet caller write one let an attacker fuse
    # their own web chat thread onto a victim's future WhatsApp conversation.
    # Read-only on the agent side (`ThreadItem.visitorProfile`); nothing in
    # the codebase ever looks a contact UP by these values.
    visitor_profile_json = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("channel_id", "external_user_id", name="uq_identity_channel_external"),
    )


class ContactField(OmniBase):
    """A per-workspace registered custom field (plan 25 S1). Values live in
    `Contact.custom_fields_json[key]`, validated against this row's `type` on
    every write (`ContactFieldService`). `key` + `type` are immutable after
    create (D6) - enforced in the service, not the DB. Uniqueness (per
    workspace, case-insensitive) is also app-enforced (`func.lower` lookup) -
    no DB constraint, so it stays portable across the SQLite test suite."""

    __tablename__ = "contact_fields"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    key = Column(String, nullable=False)
    label = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    type = Column(String, nullable=False)  # text|list|checkbox|email|number|url|date|time
    options_json = Column(JSON(none_as_null=True), nullable=True)  # `list` type only
    visibility = Column(String, nullable=False, default="always")  # always|hidden
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContactTag(OmniBase):
    """A per-workspace tag (plan 25 S1). Attached to contacts via
    `ContactTagLink`. Name uniqueness (per workspace, case-insensitive) is
    app-enforced, same reasoning as `ContactField.key`."""

    __tablename__ = "contact_tags"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    emoji = Column(String, nullable=True)
    color = Column(String, nullable=True)  # hex
    description = Column(Text, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContactTagLink(OmniBase):
    """A contact <-> tag attachment (plan 25 S1). Replaced wholesale on every
    `tagIds` PATCH (`ContactTagService.replace_links`) - never merged."""

    __tablename__ = "contact_tag_links"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    contact_id = Column(String, ForeignKey("contacts.id"), nullable=False, index=True)
    tag_id = Column(String, ForeignKey("contact_tags.id"), nullable=False, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("contact_id", "tag_id", name="uq_contact_tag_link"),
    )


class ContactSegment(OmniBase):
    """A saved, named filter tree per workspace (plan 26 S1, D-A2-3). Stores
    the EXACT `FilterGroup` shape the Resource shell's filter builder emits
    (`filter_json`, `JSON(none_as_null=True)` per the house rule) - validated
    at save by a dry-run `translate_filter` against
    `services/contact_filters.py`'s whitelisted column map, and applied in SQL
    through the SAME translator at list time (never evaluated in Python over
    fetched rows). Name uniqueness (per workspace, case-insensitive) is a DB
    functional unique index - this is a brand-new table, so (unlike
    `contact_fields`/`contact_tags`) there is no pre-existing-duplicate
    auto-heal to run first."""

    __tablename__ = "contact_segments"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    filter_json = Column(JSON(none_as_null=True), nullable=True)
    created_by_user_id = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TeamAssignmentSetting(OmniBase):
    """Per (workspace, CORE team id) assignment strategy (plan 28 S2, D-A8-3).

    `team_id` is a plain indexed String holding a core `teams.id` - no
    cross-schema FK, same convention as `Contact.assigned_team_id`. Row is
    created lazily on first read/write (`team_assignment_service.
    _get_or_create_settings`), default `strategy="round_robin"`.
    `last_assigned_user_id` is the persisted round-robin cursor (D-A8-8) -
    locked `FOR UPDATE` on Postgres for the duration of a pick (D-A8-9), a
    no-op on the sqlite test path."""

    __tablename__ = "team_assignment_settings"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    team_id = Column(String, nullable=False, index=True)
    strategy = Column(String, nullable=False, default="round_robin")
    last_assigned_user_id = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("workspace_id", "team_id", name="uq_team_assignment_settings_ws_team"),
    )


class CloseReason(OmniBase):
    """A per-workspace close reason (plan 27 A3, S2 - D-A3-3). Referenced by
    `ConversationEvent.close_reason_id` on `closed` events, never stored on
    the thread row (reopening keeps history). Name uniqueness (per workspace,
    case-insensitive) is app-enforced, same convention as `ContactTag.name`/
    `ContactField.key`. A reason referenced by any event cannot be deleted
    (409 `close_reason_in_use`, D-A3-13) - `is_active=false` (Deactivate) is
    the UI answer instead, so history keeps resolving its name forever."""

    __tablename__ = "close_reasons"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class InboxView(OmniBase):
    """A saved inbox view (plan 27 A3, S2 - D-A3-2). NOT a rule-engine tree -
    `filter_json` is a typed `InboxViewFilter` (Pydantic `extra="forbid"`)
    resolved server-side by `inbox_view_service.expand()`. `owner_user_id` is
    always server-resolved (never client input); a personal view (`is_shared`
    false) is editable by its owner with only `conversations.read` (D-A3-11) -
    `inbox_views.manage` is required only for a SHARED view or someone else's.
    `segment_id` is reserved for A2 (`contact_segments`, plan 26) - A2 is now
    merged in, but resolving a saved view through a segment (D-A3-17) is not
    yet implemented (`InboxViewService._validate_filter_ids` still 422s any
    `segmentId`, AC-IVE-18); kept a bare column (no FK - the shipped 0009a
    migration declared it plain) until that follow-up lands."""

    __tablename__ = "inbox_views"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    owner_user_id = Column(String, nullable=False, index=True)
    is_shared = Column(Boolean, nullable=False, default=False)
    filter_json = Column(JSON(none_as_null=True), nullable=True)
    segment_id = Column(String, nullable=True)  # reserved, unused (D-A3-17)
    sort_order = Column(Integer, nullable=False, default=0)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ConversationEvent(OmniBase):
    """Append-only conversation-lifecycle audit trail (plan 27 A3, S1 - roadmap
    D9 `omni_conversation_events`). Every writer inserts on the SAME session
    and unit of work as the mutation that caused it (never a post-commit hook,
    never its own commit) - `services/event_service.py record()` is the ONE
    seam every caller goes through (AC-IVE-02).

    ``event_type`` in {opened, closed, reopened, snoozed, unsnoozed, assigned,
    unassigned, first_agent_reply, lifecycle_changed, comment_added}.
    ``from_value``/``to_value`` are polymorphic per event type (a THREAD status
    id, a core lifecycle status id, a user/external-agent id) - resolved to a
    display label TENANT-SCOPED at read time (never an unscoped lookup, the
    polymorphic stored-id house rule), never branched on in code.
    ``close_reason_id`` FKs to ``close_reasons.id`` (plan 27 A3 slice S2 -
    S1 reserved the column, always NULL until S2's `close_thread`).
    """

    __tablename__ = "conversation_events"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    contact_id = Column(String, ForeignKey("contacts.id"), nullable=False, index=True)
    event_type = Column(String, nullable=False)
    actor_user_id = Column(String, nullable=True)
    actor_external_agent_id = Column(String, nullable=True)
    from_value = Column(String, nullable=True)
    to_value = Column(String, nullable=True)
    # `close_reasons.id` - plan 27 A3 S2. Nullable (only `closed` events set
    # it); the migration ALTERs this FK in for existing deployments.
    close_reason_id = Column(String, ForeignKey("close_reasons.id"), nullable=True)
    note = Column(Text, nullable=True)
    payload_json = Column(JSON(none_as_null=True), nullable=True)
    # Explicit (never server_default) - µs precision so rapid same-second
    # writes (e.g. an assign immediately followed by a status change) still
    # order correctly, matching every other append-only row in this module.
    created_at = Column(UTCDateTime(), nullable=False)

    __table_args__ = (
        Index("ix_conv_events_ws_created", "tenant_id", "workspace_id", "created_at"),
        Index("ix_conv_events_contact_created", "tenant_id", "contact_id", "created_at"),
        Index("ix_conv_events_type_created", "tenant_id", "event_type", "created_at"),
    )


class ConversationMessage(OmniBase):
    __tablename__ = "conversation_messages"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    contact_id = Column(String, ForeignKey("contacts.id"), nullable=False, index=True)
    # Nullable: SYSTEM internal notes belong to the thread, not a channel.
    channel_id = Column(String, ForeignKey("channels.id"), nullable=True, index=True)
    sender_type = Column(String, nullable=False)  # AGENT | CONTACT | SYSTEM
    sender_id = Column(String, nullable=True)
    # Federated (embed) sender - set instead of ``sender_id`` when the message is
    # sent by an external agent (plan 11H Slice 1). The conversation mapper
    # resolves display name/avatar from whichever column is set.
    sender_external_agent_id = Column(String, nullable=True, index=True)
    message_type = Column(String, nullable=False, default="TEXT")
    body = Column(Text, nullable=True)
    # LEGACY (plan 04/05): full public URL of an inbound media blob. Deprecated by
    # plan 12 - new media rides ``media_key`` (served via the blob endpoint). Kept
    # so pre-plan-12 rows stay valid; the wire ``mediaUrl`` prefers ``media_key``.
    media_url = Column(String, nullable=True)
    # ── Rich media (plan 12 §Locked D3): storage KEY (never a presigned URL) +
    # sniffed metadata. The wire ``mediaUrl`` is a @property off ``media_key``. ──
    media_key = Column(String, nullable=True)
    media_mime = Column(String, nullable=True)
    media_filename = Column(String, nullable=True)
    media_size = Column(Integer, nullable=True)
    # Structured payload for non-text types (interactive/location/contacts/
    # reaction definitions - slices 2/3). JSON(none_as_null) per the house rule.
    payload_json = Column(JSON(none_as_null=True), nullable=True)
    # Normalised Meta ad-click referral of an inbound first message
    # (`adapters/referral.py`; Lead Capture plan 64 D10 / L6). NULL on every
    # other row; never backfilled - Meta sent nothing on past messages.
    referral_json = Column(JSON(none_as_null=True), nullable=True)
    external_message_id = Column(String, nullable=True, index=True)
    delivery_status = Column(String, nullable=True)  # QUEUED | SENT | DELIVERED | READ | FAILED
    error_code = Column(String, nullable=True)
    error_message = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    # Descriptive marker only (plan 33 D-A6-3, S3+) - a migrated history row's
    # `external_message_id` stays NULL (the GLOBAL wamid-dedupe unique, above,
    # must never be overloaded with a source id); this column is what makes a
    # migrated row self-describing without a join. Added in S2's migration
    # alongside `contacts.migrated_from` (both land together, AC-MIG-18) even
    # though S2 itself never writes a message row (S3 does).
    migrated_from = Column(String, nullable=True, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    @property
    def media_url_wire(self) -> Optional[str]:
        """The URL the frontend renders (plan 12 D3/D8). A stored ``media_key``
        resolves to the authed blob-fetch endpoint (relative path - the agent's
        browser fetches it with the Bearer via ``apiFetchBlob``); otherwise fall
        back to the legacy stored ``media_url``. No presigned URL is ever
        persisted (it would expire)."""
        if self.media_key:
            return f"/omnichannel/media/{self.id}"
        return self.media_url

    __table_args__ = (
        UniqueConstraint("external_message_id", name="uq_message_external_id"),
    )


class MessageReaction(OmniBase):
    """A reaction (emoji) on a message - plan 12 Slice 3 (AC-12-19).

    Never a message row: reactions upsert here keyed to the target message +
    the reactor, so re-reacting replaces and an empty emoji deletes. ``reactor``
    is the stable id of who reacted - the contact's wa id/phone for CONTACT,
    the user id for AGENT - so ``UNIQUE(target_message_id, reactor)`` holds one
    reaction per party per message.
    """

    __tablename__ = "message_reactions"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, nullable=True, index=True)  # WS realtime room
    target_message_id = Column(
        String, ForeignKey("conversation_messages.id"), nullable=False, index=True
    )
    reactor_type = Column(String, nullable=False)  # CONTACT | AGENT
    reactor = Column(String, nullable=False)  # wa id/phone (contact) or user id (agent)
    emoji = Column(String, nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("target_message_id", "reactor", name="uq_reaction_target_reactor"),
    )


class WhatsappTemplate(OmniBase):
    __tablename__ = "whatsapp_templates"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    channel_id = Column(String, ForeignKey("channels.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    language = Column(String, nullable=True)
    category = Column(String, nullable=True)
    components_json = Column(JSON, nullable=True)
    status = Column(String, nullable=True)
    synced_at = Column(UTCDateTime(), nullable=True)
    # ── Template management (plan 07 §2) ──
    meta_template_id = Column(String, nullable=True)  # Meta message_template_id / hsm_id
    quality = Column(String, nullable=True)  # GREEN/YELLOW/RED
    rejected_reason = Column(String, nullable=True)
    last_synced_at = Column(UTCDateTime(), nullable=True)
    media_sample_key = Column(String, nullable=True)  # storage key for a draft media-header sample
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class Broadcast(OmniBase):
    """A named, scheduled-or-immediate one-way send of ONE approved WhatsApp
    template to a resolved audience on ONE channel (plan 29, roadmap A4).

    The audience is stored as CONFIGURATION only (D-A4-2) - `audience_kind`
    picks exactly one of `audience_segment_id` / `audience_filter_json` /
    `audience_contact_ids_json`; it is snapshotted into `BroadcastRecipient`
    rows only at SEND time (S2). Lifecycle rides the module's lightweight
    `statuses` table under the NEW scope `BROADCAST` (D-A4-3), not the core
    status engine - `status_id` is machine-driven, never tenant-edited.
    Counts are denormalized (D-A4-11), recomputed set-based from a live
    aggregate over `broadcast_recipients`. `job_id`/`created_by_user_id` are
    plain indexed columns pointing at CORE rows (`background_jobs`, `users`) -
    no cross-schema FK (the BL-030 pattern)."""

    __tablename__ = "broadcasts"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    labels_json = Column(JSON(none_as_null=True), nullable=True)  # string[] (D-A4-21)

    # Plain indexed column pointing at `channels.id` - no FK (BL-030). A
    # channel hard-delete must not be blocked by a historical broadcast.
    channel_id = Column(String, nullable=False, index=True)

    # ── audience CONFIGURATION (D-A4-2) - exactly one branch is populated ──
    audience_kind = Column(String, nullable=False)  # segment | filter | contacts
    # Plain indexed column pointing at `contact_segments.id` - no FK (BL-030).
    # A segment delete must not be blocked by a historical broadcast.
    audience_segment_id = Column(String, nullable=True, index=True)
    audience_filter_json = Column(JSON(none_as_null=True), nullable=True)
    audience_contact_ids_json = Column(JSON(none_as_null=True), nullable=True)

    # Plain indexed column pointing at `whatsapp_templates.id` - no FK
    # (BL-030). A template delete must not be blocked by a historical
    # broadcast; `template_name`/`template_language` below are denormalized
    # for exactly this reason.
    template_id = Column(String, nullable=False, index=True)
    # Denormalized at save (the template row may change/disappear later; the
    # list must not join it) - mirrors the `WorkspaceItem`/`ChannelItem`
    # denormalization convention already used across this module.
    template_name = Column(String, nullable=False)
    template_language = Column(String, nullable=True)

    # Structured {header:[], body:[], buttons:[]} TemplateBinding slots
    # (D-A4-4) - never a merge-string; anti-SSTI by construction.
    bindings_json = Column(JSON(none_as_null=True), nullable=True)

    status_id = Column(String, ForeignKey("statuses.id"), nullable=False, index=True)
    scheduled_at = Column(UTCDateTime(), nullable=True)
    started_at = Column(UTCDateTime(), nullable=True)
    finished_at = Column(UTCDateTime(), nullable=True)

    total_count = Column(Integer, nullable=False, default=0)
    sent_count = Column(Integer, nullable=False, default=0)
    delivered_count = Column(Integer, nullable=False, default=0)
    read_count = Column(Integer, nullable=False, default=0)
    failed_count = Column(Integer, nullable=False, default=0)
    skipped_count = Column(Integer, nullable=False, default=0)

    job_id = Column(String, nullable=True)  # public.background_jobs.id (S2)
    error = Column(Text, nullable=True)
    created_by_user_id = Column(String, nullable=True)  # public.users.id, no FK

    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "ix_broadcasts_tenant_ws_status_scheduled",
            "tenant_id", "workspace_id", "status_id", "scheduled_at",
        ),
    )


class BroadcastRecipient(OmniBase):
    """One audience member's send ledger row for a broadcast (plan 29, roadmap
    A4) - materialized ONLY at SEND time (S2's snapshot phase, tested in
    isolation in S1 via `services/broadcast_audience.snapshot_audience`).
    `UNIQUE(broadcast_id, contact_id)` is the idempotency backstop S2's atomic
    per-recipient claim relies on (a resumed/retried snapshot or send never
    double-writes or double-sends). `message_id` is a plain indexed column
    pointing at `conversation_messages.id` (no cross-schema FK, BL-030)."""

    __tablename__ = "broadcast_recipients"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    broadcast_id = Column(String, ForeignKey("broadcasts.id"), nullable=False, index=True)
    # Plain indexed column pointing at `contacts.id` - no FK (BL-030). A
    # contact hard-delete must not be blocked by a historical broadcast.
    contact_id = Column(String, nullable=False, index=True)
    message_id = Column(String, nullable=True, index=True)

    # queued | sent | delivered | read | failed | skipped
    state = Column(String, nullable=False, default="queued")
    # no_identity | duplicate | channel_inactive | cancelled | missing_variable
    skip_reason = Column(String, nullable=True)
    error_code = Column(String, nullable=True)
    error_text = Column(Text, nullable=True)

    attempts = Column(Integer, nullable=False, default=0)
    attempted_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("broadcast_id", "contact_id", name="uq_broadcast_recipient"),
        Index("ix_broadcast_recipients_tenant_broadcast_state", "tenant_id", "broadcast_id", "state"),
    )


class WorkspaceApiKey(OmniBase):
    """Public-gateway API key, issued per workspace (plan sprint-1/01 Slice 3).

    The plaintext key (``fxw_live_…``) is shown ONCE at mint and never stored -
    only its SHA-256 ``key_hash`` (for constant-time verification) and an 8-char
    ``key_prefix`` (indexed O(1) lookup). A key resolves to (tenant, workspace,
    service=omnichannel); multiple active keys per workspace support rotation.
    """

    __tablename__ = "workspace_api_keys"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    name = Column(String, nullable=False)
    key_prefix = Column(String, nullable=False, index=True)  # 8 chars after "fxw_live_"
    key_hash = Column(String, nullable=False)  # sha256 hex (64 chars)
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class PartnerApiKey(OmniBase):
    """Partner API key (``fxp_live_...``), scoped to exactly ONE tenant.

    Sits beside ``WorkspaceApiKey`` and never resolves through the workspace-key
    dependency: it authenticates only ``/api/v1/omnichannel/partner/*``. Same
    storage rules as the workspace key - the plaintext is shown once at mint,
    only the SHA-256 ``key_hash`` and the 8-char ``key_prefix`` are stored.
    ``allowed_return_origins`` is the exact-origin allow-list a hosted connect
    session may return to (NULL = none allowed yet).
    """

    __tablename__ = "partner_api_keys"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    # The client app this key acts for (migration 0032). Nullable like
    # `workspaces.client_app_id`; NULL reads as the tenant's default client app.
    client_app_id = Column(
        String,
        ForeignKey("client_apps.id", name="fk_partner_api_keys_client_app_id"),
        nullable=True,
        index=True,
    )
    name = Column(String, nullable=False)
    key_prefix = Column(String, nullable=False, index=True)  # 8 chars after "fxp_live_"
    key_hash = Column(String, nullable=False)  # sha256 hex (64 chars)
    allowed_return_origins = Column(JSON(none_as_null=True), nullable=True)
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


# Partner connect session lifecycle (FSS-1). OPEN -> AUTHORIZED (callback) ->
# COMPLETED (partner /complete); CANCELLED, FAILED and EXPIRED are terminal.
CONNECT_SESSION_STATUSES = ("OPEN", "AUTHORIZED", "COMPLETED", "FAILED", "CANCELLED", "EXPIRED")


class PartnerConnectSession(OmniBase):
    """A hosted WhatsApp connect started by a partner key for one workspace
    (FSS-1, migration 0033). Scoped by ``tenant_id`` AND ``client_app_id``:
    any active key of that client app may read, complete or cancel it.
    ``partner_key_id`` records the key that created it (its return-origin
    allow-list was checked at create). Only the sha256 of the single-use
    ``state`` is stored. ``credentials_json`` holds the exchanged Meta token,
    Fernet-encrypted, from the callback until the session ends; it is cleared
    on every terminal status. ``return_url`` is the exact URL the callback
    redirects to (never taken from the callback request)."""

    __tablename__ = "partner_connect_sessions"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    client_app_id = Column(
        String,
        ForeignKey("client_apps.id", name="fk_partner_connect_sessions_client_app_id"),
        nullable=False,
        index=True,
    )
    workspace_id = Column(
        String,
        ForeignKey("workspaces.id", name="fk_partner_connect_sessions_workspace_id"),
        nullable=False,
        index=True,
    )
    partner_key_id = Column(String, nullable=False)
    state_hash = Column(String, nullable=False)
    channel_type = Column(String, nullable=False, default="WHATSAPP")
    return_url = Column(Text, nullable=False)
    client_state = Column(String, nullable=True)
    status = Column(String, nullable=False, default="OPEN")
    credentials_json = Column(Text, nullable=True)  # Fernet-encrypted
    result_channel_ids = Column(JSON(none_as_null=True), nullable=True)
    error_code = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False, index=True)
    claimed_at = Column(UTCDateTime(), nullable=True)
    completed_at = Column(UTCDateTime(), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('OPEN', 'AUTHORIZED', 'COMPLETED', 'FAILED', 'CANCELLED', 'EXPIRED')",
            name="ck_partner_connect_sessions_status",
        ),
        Index("uq_partner_connect_sessions_state_hash", "state_hash", unique=True),
    )


class WebhookEndpoint(OmniBase):
    """A consumer's webhook subscription (plan sprint-1/01 Slice 4, AC-01-22).

    Scope = one CHANNEL (``channel_id`` set), or every channel of its workspace
    (``channel_id`` NULL). A channel can have many endpoints (fan-out to N
    consumer systems). ``secret`` is a Fernet-encrypted signing
    secret (reversible - we HMAC-sign every delivery with it AND reveal it to the
    consumer on create/rotate). ``events`` selects which event types forward.
    Auto-disable: after ``consecutive_failures`` exhausted deliveries reach the
    threshold the status flips to AUTO_DISABLED until re-enabled.
    """

    __tablename__ = "webhook_endpoints"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, nullable=False, index=True)
    channel_id = Column(String, nullable=True, index=True)  # NULL = all channels
    name = Column(String, nullable=False)
    url = Column(String, nullable=False)
    secret_encrypted = Column(Text, nullable=False)  # Fernet(signing secret)
    events_json = Column(JSON, nullable=False, default=list)  # ["message.inbound", …]
    status = Column(String, nullable=False, default="ACTIVE")  # ACTIVE|DISABLED|AUTO_DISABLED
    consecutive_failures = Column(Integer, nullable=False, default=0)
    disabled_at = Column(UTCDateTime(), nullable=True)
    disabled_reason = Column(String, nullable=True)
    last_success_at = Column(UTCDateTime(), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Payload version of this endpoint's deliveries; NULL = version 1, the
    # payloads as they were before versioning (services/payload_version.py).
    payload_version = Column(Integer, nullable=True)


class WorkflowOwner(OmniBase):
    """Plan 38 gap 7: which workspace owns a workflow built through an API key.

    A key reaches a workflow only through a row here. ``workflow_id`` is a plain
    indexed column (soft ref to core ``public.workflows.id``): a module never
    adds a foreign key into a core table. Workflows without a row stay
    dashboard-only. Reads join the core table on the same ``tenant_id``.
    """

    __tablename__ = "workflow_owners"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workflow_id = Column(String, nullable=False, unique=True, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    created_by = Column(String, nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class WorkflowFile(OmniBase):
    """A file uploaded for a Send message step (ecohub-nextjs #1477). A NULL
    ``workspace_id`` is a dashboard upload, usable across the organisation."""

    __tablename__ = "workflow_files"

    id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, nullable=True, index=True)
    storage_key = Column(String, nullable=False)
    name = Column(String, nullable=False)
    mime_type = Column(String, nullable=False)
    size_bytes = Column(Integer, nullable=False)
    kind = Column(String, nullable=False)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    checked_at = Column(UTCDateTime(), nullable=True)


class HostConnection(OmniBase):
    """The host app a workspace's workflows may call (the signed host step).

    One row per workspace. ``url`` is the single https endpoint every signed
    call is POSTed to; ``secret_encrypted`` is the Fernet-encrypted per-workspace
    signing secret (never returned by any route); ``actions_json`` is the list
    of typed actions the host declares (key, label, typed inputs and outputs).
    """

    __tablename__ = "host_connections"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, unique=True)
    url = Column(String, nullable=False)
    secret_encrypted = Column(Text, nullable=False)
    actions_json = Column(JSON(none_as_null=True), nullable=False, default=list)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ContactRun(OmniBase):
    """Which chat a key-built workflow's run belongs to (ecohub-nextjs #1479),
    for the chat's running list and for stopping it. ``run_id`` and
    ``workflow_id`` are core row ids held as plain columns, resolved with the
    tenant; ``contact_id`` is a soft ref and a contact erase removes the rows."""

    __tablename__ = "contact_runs"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False)
    contact_id = Column(String, nullable=False)
    run_id = Column(String, nullable=False, unique=True)
    workflow_id = Column(String, nullable=False)
    stop_reason = Column(Text, nullable=True)
    # A shortcut's `requestId` or a webhook event id's hash: unique, so a
    # repeat starts nothing.
    request_id = Column(String(64), nullable=True)
    # True from the run's first pause until its end is reported.
    paused = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_contact_runs_contact", "tenant_id", "contact_id"),
        UniqueConstraint("tenant_id", "workflow_id", "request_id", name="uq_contact_runs_request"),
    )


class IncomingWebhook(OmniBase):
    """One key-built workflow's address for another system (ecohub-nextjs
    #1483). The secret is Fernet-encrypted and never read back out. The last
    signed request is kept for the editor; a contact erase clears it."""

    __tablename__ = "incoming_webhooks"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False)
    workflow_id = Column(String, nullable=False)
    hook_id = Column(String(64), nullable=False, unique=True)
    secret_encrypted = Column(Text, nullable=False)
    last_received_at = Column(UTCDateTime(), nullable=True)
    last_outcome = Column(String(32), nullable=True)
    last_body_json = Column(JSON(none_as_null=True), nullable=True)
    last_run_id = Column(String, nullable=True)
    last_contact_id = Column(String, nullable=True)
    # `apikey:<id>` of the key that last made the secret; NULL = made before
    # the key was recorded.
    created_by = Column(String, nullable=True)
    # Set when the address was switched off; a new secret clears it.
    disabled_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "workflow_id", name="uq_incoming_webhooks_workflow"),
    )


class IncomingWebhookRequest(OmniBase):
    """A signed request an address has accepted (#526), kept until its time
    window has passed so that it starts at most one run. ``request_hash`` is
    the hash of its signature and ``request_key`` the hash of its event id;
    nothing from the body is kept."""

    __tablename__ = "incoming_webhook_requests"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    webhook_id = Column(String, ForeignKey("incoming_webhooks.id"), nullable=False)
    request_hash = Column(String(64), nullable=False)
    request_key = Column(String(64), nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("webhook_id", "request_hash", name="uq_incoming_webhook_requests_hash"),
    )


class HostEvent(OmniBase):
    """A change the host app reported (ecohub-nextjs #1480), kept so a repeat of
    its ``event_id`` does nothing. ``contact_id`` is a soft ref; a contact
    erase removes its rows."""

    __tablename__ = "host_events"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False)
    event_id = Column(String(64), nullable=False)
    contact_id = Column(String, nullable=False, index=True)
    type = Column(String(32), nullable=False)
    payload_json = Column(JSON(none_as_null=True), nullable=True)
    occurred_at = Column(UTCDateTime(), nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_id", "event_id", name="uq_host_events_event"),
    )


class HostKeyConnection(OmniBase):
    """A host connection that one workspace API key registered for itself, so a
    test server can receive the calls of the automations made with its key
    without taking over the workspace's ``host_connections`` row.

    Removing it keeps the row (``removed_at``) with the address and secret wiped:
    the automations that key made must then call nothing, never the workspace's
    address. One row per key; ``api_key_id`` is a soft ref to
    ``workspace_api_keys.id``.
    """

    __tablename__ = "host_key_connections"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    api_key_id = Column(String, nullable=False, unique=True)
    url = Column(String, nullable=True)
    secret_encrypted = Column(Text, nullable=True)
    actions_json = Column(JSON(none_as_null=True), nullable=True)
    removed_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WorkspaceWorkflowSettings(OmniBase):
    """Run retention of the workflows one workspace owns, set through its API key.

    One row per workspace, so one organisation's value never deletes another
    organisation's runs when a tenant holds several workspaces. No row means the
    tenant-wide window applies. ``tenant_id`` is stored beside the workspace so
    the nightly prune can group scopes without a join.
    """

    __tablename__ = "workspace_workflow_settings"

    workspace_id = Column(String, ForeignKey("workspaces.id"), primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    run_retention_days = Column(Integer, nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class WebhookDelivery(OmniBase):
    """One durable delivery attempt-set for an event → endpoint (AC-01-24).

    The outbox row is the source of truth: created PENDING, POSTed with backoff
    retries, marked SUCCESS on 2xx or FAILED (dead-letter, attempts preserved)
    on exhaustion. ``event_id`` is the consumer's dedup key (at-least-once).
    """

    __tablename__ = "webhook_deliveries"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    endpoint_id = Column(String, nullable=False, index=True)
    event_id = Column(String, nullable=False)  # stable dedup key
    event_type = Column(String, nullable=False)
    payload_json = Column(JSON, nullable=False)  # the full signed envelope
    status = Column(String, nullable=False, default="PENDING")  # PENDING|SUCCESS|FAILED
    attempt_count = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(UTCDateTime(), nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    response_status = Column(Integer, nullable=True)
    response_ms = Column(Integer, nullable=True)
    error = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
        # Delivery history newest first for one endpoint (the key-callable
        # `GET /api/v1/omnichannel/webhooks/{id}/deliveries`). Built
        # CONCURRENTLY by `0030_omni_delivery_history_ix`.
        Index("ix_webhook_deliveries_endpoint_created", "endpoint_id", "created_at"),
    )


class QuickReply(OmniBase):
    __tablename__ = "quick_replies"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String,nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    # Stored as typed. One per workspace, letter case and one leading `/`
    # ignored (`has_shortcut`): the Postgres-only unique index
    # `uq_quick_replies_workspace_shortcut` (module Alembic 20261228_0700).
    shortcut = Column(String, nullable=True)
    # True on a row whose shortcut was already used twice when the index came:
    # the index leaves it out until it gets another shortcut.
    shortcut_duplicate = Column(Boolean, server_default=false(), default=False, nullable=False)
    body = Column(Text, nullable=False)
    created_by = Column(String,nullable=True)
    # Opaque text of the host system that made the row with a workspace key.
    created_by_ref = Column(String(100), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    @classmethod
    def has_shortcut(cls, shortcut: str):
        """Filter: the row's shortcut is this one by the unique index's rule."""
        stored = case(
            (func.substr(cls.shortcut, 1, 1) == "/", func.substr(cls.shortcut, 2)),
            else_=cls.shortcut,
        )
        return func.lower(stored) == func.lower(shortcut.removeprefix("/"))


class OmnichannelSettings(OmniBase):
    """Per-workspace media caps (plan 12 §Locked D12/AC-12-12).

    ``workspace_id`` NULL = the tenant-wide default (resolved when a workspace has
    no row of its own). Per-type max-size overrides are clamped to Meta's hard
    ceilings at enforcement; NULL = use the Meta ceiling. Accepted mimes are fixed
    (Meta's set) and never tenant-configurable - the sniff-gate is the security
    boundary, not this table.
    """

    __tablename__ = "omnichannel_settings"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, nullable=True, index=True)  # NULL = tenant default
    image_max_bytes = Column(Integer, nullable=True)
    video_max_bytes = Column(Integer, nullable=True)
    audio_max_bytes = Column(Integer, nullable=True)
    document_max_bytes = Column(Integer, nullable=True)
    sticker_max_bytes = Column(Integer, nullable=True)
    # Business hours (plan sprint-4/31 S5, D-A5-13/F6) - the SAME per-workspace
    # + tenant-default (workspace_id NULL) row this table already uses for
    # media caps; two new columns, not a new table (D-A5-13's "waste"
    # rationale). Shape: `{"mon": [{"from": "09:00", "to": "18:00"}], ...}`.
    business_hours_json = Column(JSON(none_as_null=True), nullable=True)
    business_timezone = Column(String, nullable=True)
    # S12 (2026-11-18, decision D3) - per-number WhatsApp window enforcement,
    # opt-in. True: free-form on a WhatsApp number needs THAT number's open
    # window (`contact_channel_identities.window_expires_at`). NULL/False:
    # today's contact-level `contacts.csw_expires_at`. A workspace row's NULL
    # falls back to the tenant default row (`workspace_id` NULL). Read only by
    # `messaging_policy` (via `MediaSettingsService.strict_number_window`).
    strict_number_window = Column(Boolean, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_id", name="uq_omnichannel_settings_ws"),
    )


class ExternalAgent(OmniBase):
    """Federated (embed) agent identity - plan 11H Slice 1 (AC-11H-01/02/03).

    A consumer (EMS) embeds the conversation UI as a chromeless iframe; its
    agents have NO shared-service login. On ``/embed/session`` we provision-or-load
    an external agent keyed by ``(connection_id, sub)`` - the connection is the
    consumer link, ``sub`` the consumer's agent id. ``(connection_id, sub)`` keeps
    two consumers whose agents share a ``sub`` value ("u-1") strictly distinct
    (cross-consumer isolation). No password, no login - provisioned on first use,
    name/email/avatar refreshed on later assertions.
    """

    __tablename__ = "external_agent"

    id = Column(String, primary_key=True, default=_uuid)
    # Derivable from the connection, but stored so display-name/avatar resolution
    # stays tenant-scoped (the polymorphic-target_id rule - never resolve a stored
    # id unscoped).
    tenant_id = Column(String, nullable=False, index=True)
    connection_id = Column(String, nullable=False, index=True)
    sub = Column(String, nullable=False)
    name = Column(String, nullable=False)
    email = Column(String, nullable=True)
    avatar_url = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("connection_id", "sub", name="uq_external_agent_conn_sub"),
    )


class WorkflowContactFire(OmniBase):
    """Trigger-once-per-contact claim (plan sprint-4/31, D-A5-4). One row per
    (tenant, workflow, contact) that has ALREADY fired a
    `triggerOncePerContact` trigger for that workflow - a later matching event
    for the same pair creates NO run. The unique constraint is the race-free
    claim: two concurrent events insert-race to a single winner (a losing
    `IntegrityError` is caught by `workflow_fire_store.claim_fire`, never
    surfaced as a request error, AC-WFP-15). Survives unpublish/republish
    (never touched by either); wiped by `uninstall_tenant`'s generic per-table
    tenant sweep and by the `workflow` `deleted` event subscriber below."""

    __tablename__ = "workflow_contact_fires"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workflow_id = Column(String, nullable=False, index=True)
    contact_id = Column(String, nullable=False, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "workflow_id", "contact_id", name="uq_workflow_contact_fire"
        ),
    )


class MigrationRef(OmniBase):
    """respond.io migration idempotency index (plan 33 S2, D-A6-3, §5.3).

    ``(source external id) -> (Foundryx local id)`` per entity type. THE ONLY
    idempotency key - a re-run skips every external id already present here
    (``MigrationRefRepository.already_migrated``). Marker columns
    (``contacts.migrated_from``, ``conversation_messages.migrated_from``) are
    descriptive only, never consulted for skip-on-rerun logic.

    ``entity_type`` in {contact, message, identity, tag, field, quick_reply,
    user, channel, event} (plan §5.3) - S2 only ever writes "contact"; later
    slices add the rest without a schema change.
    """

    __tablename__ = "migration_refs"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False, index=True)
    source = Column(String, nullable=False)  # "respondio" (S5 CSV mode reuses "respondio" too)
    entity_type = Column(String, nullable=False)
    external_id = Column(String, nullable=False)  # stringified vendor id
    local_id = Column(String, nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "workspace_id", "source", "entity_type", "external_id",
            name="uq_migration_refs_external",
        ),
        Index(
            "ix_migration_refs_local",
            "tenant_id", "workspace_id", "source", "entity_type", "local_id",
        ),
    )


class MigrationSync(OmniBase):
    """Continuous respond.io sync for one workspace (plan 52, lane
    SS-MIGRATION-SYNC). ONE row per (tenant, workspace); the ticks are
    ``background_jobs`` of type ``omnichannel.respondio_sync``. The mapping is
    NOT stored here: each tick reads it from the newest DONE real API run of
    the workspace (D2). ``webhook_secret_enc`` is Fernet-encrypted (D6)."""

    __tablename__ = "migration_syncs"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=False)
    status = Column(String, nullable=False, default="active")  # active|paused|stopping|stopped
    paused_reason = Column(String, nullable=True)
    interval_minutes = Column(Integer, nullable=False, default=15)
    full_sweep_hours = Column(Integer, nullable=False, default=6)
    webhook_secret_enc = Column(Text, nullable=False)
    created_by_user_id = Column(String, nullable=True)
    last_sync_at = Column(UTCDateTime(), nullable=True)
    next_sync_at = Column(UTCDateTime(), nullable=True, index=True)
    last_full_sweep_at = Column(UTCDateTime(), nullable=True)
    running_job_id = Column(String, nullable=True)
    last_error = Column(Text, nullable=True)
    last_result_json = Column(JSON(none_as_null=True), nullable=True)
    totals_json = Column(JSON(none_as_null=True), nullable=True)
    source_contact_count = Column(Integer, nullable=True)
    stopped_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "workspace_id", name="uq_migration_syncs_workspace"),
    )


class MigrationSyncHint(OmniBase):
    """A webhook-flagged respond.io contact id awaiting the next tick (D5).
    Only the id is ever stored, never the webhook body."""

    __tablename__ = "migration_sync_hints"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    sync_id = Column(String, ForeignKey("migration_syncs.id", ondelete="CASCADE"), nullable=False, index=True)
    external_contact_id = Column(String, nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("sync_id", "external_contact_id", name="uq_migration_sync_hints_contact"),
    )


class ContactErasure(OmniBase):
    """One row per erased contact (plan 58): who erased, when, which contact id
    in which workspace, and how many messages and files went. Ids and counts
    only, never personal data. No foreign key to contacts or workspaces: the
    row outlives the contact. Removed only with the tenant's module data."""

    __tablename__ = "contact_erasures"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    workspace_id = Column(String, nullable=False)
    contact_id = Column(String, nullable=False)
    actor_kind = Column(String, nullable=False)  # staff | api_key
    actor_user_id = Column(String, nullable=True)
    api_key_id = Column(String, nullable=True)
    messages = Column(Integer, nullable=False)
    files = Column(Integer, nullable=False)
    erased_at = Column(UTCDateTime(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "(actor_kind = 'staff' AND actor_user_id IS NOT NULL AND api_key_id IS NULL)"
            " OR (actor_kind = 'api_key' AND api_key_id IS NOT NULL AND actor_user_id IS NULL)",
            name="ck_contact_erasures_actor",
        ),
        Index("ix_contact_erasures_tenant_erased", "tenant_id", "erased_at"),
        Index("ix_contact_erasures_tenant_contact", "tenant_id", "contact_id"),
    )


class ApiKeyRevocation(OmniBase):
    """One row per revoked workspace API key (#527): who revoked it, what they
    chose for the items made with it, and which items were switched off. Kinds
    and ids only. No foreign keys: the row outlives the items it names."""

    __tablename__ = "api_key_revocations"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False)
    workspace_id = Column(String, nullable=False)
    api_key_id = Column(String, nullable=False)
    actor_kind = Column(String, nullable=False)  # staff | partner_key
    actor_id = Column(String, nullable=True)
    # switch_off | keep | pause_webhooks (a request that names no choice)
    choice = Column(String, nullable=False)
    # True when the items without a recorded key were chosen too.
    unknown_choice = Column(Boolean, nullable=False)
    switched_off_json = Column(JSON, nullable=False)  # [{"kind", "id"}]
    revoked_at = Column(UTCDateTime(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "actor_kind IN ('staff', 'partner_key')", name="ck_api_key_revocations_actor"
        ),
        CheckConstraint(
            "choice IN ('switch_off', 'keep', 'pause_webhooks')",
            name="ck_api_key_revocations_choice",
        ),
        Index("ix_api_key_revocations_tenant_revoked", "tenant_id", "revoked_at"),
        Index("ix_api_key_revocations_tenant_key", "tenant_id", "api_key_id"),
    )


class WorkflowWait(OmniBase):
    """A parked workflow run's module-side index (plan sprint-4/31 S4, §5.4).

    Core owns the park itself (`workflow_runs.status='waiting'` +
    `resume_state_json`); THIS row is the omnichannel-specific index from a
    contact (or just a deadline) back to that parked run, plus the answer spec
    and retry counters an Ask-a-question step needs.

    `kind='question'` rows carry `contact_id`/`workspace_id` and are UNIQUE per
    (tenant, contact) - D-A5-9, one open question per contact. `kind='delay'`
    rows (a plain Wait step) carry NEITHER: they have no contact, so their NULL
    `contact_id` never collides with the unique constraint and a plain Wait can
    never block (or be resumed by) an unrelated question.

    `run_id`/`workflow_id` are core `public` row ids held as plain columns
    (BL-030 - no cross-schema FK) and are ALWAYS resolved tenant-scoped.
    """

    __tablename__ = "workflow_waits"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=True, index=True)
    contact_id = Column(String, ForeignKey("contacts.id"), nullable=True)
    run_id = Column(String, nullable=False, index=True)
    workflow_id = Column(String, nullable=False, index=True)
    node_id = Column(String, nullable=False)
    kind = Column(String, nullable=False, default="question")
    # {answerType, choices[], retryLimit, retryMessage, question} - rendered at
    # park time (the run context is not available when an inbound answer lands).
    answer_spec_json = Column(JSON(none_as_null=True), nullable=True)
    retry_count = Column(Integer, nullable=False, default=0)
    deadline_at = Column(UTCDateTime(), nullable=False, index=True)
    is_test = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "contact_id", name="uq_workflow_wait_contact"),
        Index("ix_workflow_waits_due", "tenant_id", "deadline_at"),
    )


class MigrationUpload(OmniBase):
    """Tenant-scoped upload receipt for a migration CSV (plan 33 review round
    1, finding B2). `upload_csv` used to hand the client a raw, unvalidated
    storage key back (`MigrationUploadResult.key`), and `MigrationJobCreate.
    contactsCsvKey`/`snippetsCsvKey` accepted ANY client-supplied string,
    fetched straight off `storage_for_tenant(...).fetch(key)` with no
    ownership or shape check - a client-controlled key is a path-traversal /
    cross-tenant-blob read (the house "tenant-authored storage keys are
    sanitised" rule, and the polymorphic-stored-id class this codebase has
    been bitten by twice already).

    This row is the fix: `upload_csv` persists ITS OWN key here and returns
    an OPAQUE `id`; `MigrationJobCreate` now carries `contactsUploadId`/
    `snippetsUploadId` instead, resolved tenant-scoped (`MigrationService.
    _require_upload`) at job-create time - a foreign or unknown id reads back
    as a uniform 404, exactly like `_require_connection`/`_require_workspace`.
    The RESOLVED `storage_key` is what actually lands in the job's
    `payload_json` (`contactsCsvKey`/`snippetsCsvKey`, unchanged internal
    names) - the phase-processing code (`_process_csv_contacts`,
    `_process_quick_replies_csv`) never changes, only the client-facing
    wire contract does.

    `workspace_id` is nullable - the setup form lets an operator upload a
    CSV before picking a target workspace (informational only; ownership is
    tenant-scoped, never workspace-scoped, at resolve time)."""

    __tablename__ = "migration_uploads"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    workspace_id = Column(String, ForeignKey("workspaces.id"), nullable=True, index=True)
    kind = Column(String, nullable=False)  # "contacts" | "snippets"
    storage_key = Column(String, nullable=False)
    row_count = Column(Integer, nullable=False, default=0)
    headers_json = Column(JSON(none_as_null=True), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class EmbedJti(OmniBase):
    """Single-use ledger for embed assertion ``jti`` values - plan 11H Slice 2
    (AC-11H-05). An assertion may be exchanged at ``/embed/session`` exactly once;
    a replay (same ``jti``) is rejected ``401 replayed``. Rows are retained ≥ the
    assertion TTL (``expires_at`` = the assertion ``exp``) and pruned
    opportunistically once past expiry.
    """

    __tablename__ = "embed_jti"

    jti = Column(String, primary_key=True)
    expires_at = Column(UTCDateTime(), nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
