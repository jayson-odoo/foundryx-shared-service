"""Ideation module models - all live in the ``app_ideation`` schema.

Slice 2 (AC-A-05..08): the **unified Product** doctrine. There is ONE Product
entity = the core ``public.products`` catalog; ideation does NOT own a products
table. What only a software product needs - a delivery origin + polymorphic
adapters - lives here as 1:N/1:1 EXTENSION tables keyed to ``public.products`` via
normal cross-schema FKs (referenced UNqualified so Postgres resolves them via
search_path and the SQLite test engine's ``schema_translate_map`` maps the module
schema away cleanly - see ``db.py``).

Every tenant-scoped table carries ``tenant_id``. Datetimes are tz-aware UTC.
"""
import uuid

from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.sql import func, text
from sqlalchemy.types import JSON

from app.link_tokens import LinkToken
from app.models.catalog import Product
from app.models.status import Status
from app.models.utc_datetime import UTCDateTime
from modules.omnichannel.models import Contact

from .db import IDEATION_SCHEMA, IdeationBase

# The idea_number sequence (S1, AC-1111/1112) - registered on THIS module's own
# metadata (not just declared in migration 0010) so `bootstrap.
# create_schema_and_tables`'s `IdeationBase.metadata.create_all(engine)` - which
# runs on EVERY boot, including a brand-new Postgres install - actually
# provisions it. The per-module Alembic step (`run_module_migrations`) stamps
# head with NO DDL on the legacy/adopt path when the tables already exist
# (`app/module_platform/migrations.py`), so relying on the migration alone
# would leave a fresh install's sequence missing forever and every confirm
# turn 500ing. Migration 0010 keeps its own `CREATE SEQUENCE IF NOT EXISTS`
# for an already-deployed database that predates this column. A no-op on the
# SQLite test engine (SQLite does not support sequences; `create_all` skips
# them for dialects where `supports_sequences` is False).
IDEA_NUMBER_SEQUENCE = Sequence(
    "ideas_idea_number_seq", schema=IDEATION_SCHEMA, metadata=IdeationBase.metadata
)

# Normal cross-schema FK target = core ``public.products.id``. Reference the core
# COLUMN OBJECT (not a string) so it resolves across the two MetaData objects: a
# bare ``"products.id"`` string would resolve against this module's metadata
# (default schema ``app_ideation``) and fail. On Postgres this emits an
# unqualified ``REFERENCES products(id)`` (search_path → public); on the SQLite
# test engine the module schema is schema-translated onto an attached db and FK
# enforcement is off, so create_all maps cleanly (per db.py note).
_PRODUCT_FK = Product.__table__.c.id
# Core ``public.statuses.id`` - the Idea rides the core status engine (D-A3).
_STATUS_FK = Status.__table__.c.id
# Omnichannel ``app_omnichannel.contacts.id`` - the submitter is a shared-service
# contact copy (D-A4). Column-object FK resolves across the two MetaData objects.
_CONTACT_FK = Contact.__table__.c.id


def _uuid() -> str:
    return str(uuid.uuid4())


class ProductDelivery(IdeationBase):
    """Software-product delivery config (AC-A-06). 1:1 with a ``public.products``
    row (``product_id`` UNIQUE). ``product_domain_base`` is a validated absolute
    origin (e.g. ``https://fe-sorento.foundryx.my``) stored verbatim - the
    embed adapter's allowed-origins/iframe-host setting. It no longer mints
    the public idea-status link (S5 review round 2): that link lives on the
    shared-service frontend (``settings.frontend_url``), not the product's
    own domain - see ``services/sinks.py::mint_idea_link``. Only software
    products get a row; a product without one has no delivery origin yet."""

    __tablename__ = "product_delivery"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    # Normal cross-schema FK into core public.products (referenced UNqualified).
    product_id = Column(String, ForeignKey(_PRODUCT_FK), nullable=False, index=True)
    product_domain_base = Column(String, nullable=True)
    # ``owner/repo`` the BR "Send to build" hand-off files its issue in.
    build_repo = Column(String, nullable=True)
    # The product's look on its feedback board (lane SS-MULTI-PRODUCT-BOARD):
    # one brand colour (``#rrggbb``, shades derived on the frontend) and the
    # board's name. Both null = the shared-service default look.
    board_color = Column(String(7), nullable=True)
    board_name = Column(String(80), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("product_id", name="uq_product_delivery_product"),
    )


class ProductAdapter(IdeationBase):
    """A polymorphic delivery adapter on a software Product (AC-A-07). ``kind`` is
    validated against the code-side adapter-kind registry (``adapters.py``) -
    ``embed_connection`` is Phase-A-wired; ``github``/``agent_runner``/``deploy``
    are registered-but-dormant (Phase C). ``config_json`` holds kind-specific
    settings (e.g. embed ``allowedOrigins``/``product_domain_base``);
    ``credentials_ref`` is an opaque pointer to a secret store (never a plaintext
    secret), nullable for kinds that need none."""

    __tablename__ = "product_adapters"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    product_id = Column(String, ForeignKey(_PRODUCT_FK), nullable=False, index=True)
    kind = Column(String, nullable=False)  # adapter-kind registry key
    config_json = Column(JSON, nullable=True)
    credentials_ref = Column(Text, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class IdeaType(IdeationBase):
    """The ONE catalog of allowed Idea types (``idea`` default, ``issue``).

    Global (not tenant-scoped) module catalog: a new type = a new ROW (seeded via
    ``seed_idea_types`` + migration 0019), never a new code path. ``key`` is the
    stable wire value every caller sends/receives; ``label`` is display only.
    Exactly one row carries ``is_default`` (what a create without ``type`` gets)."""

    __tablename__ = "idea_types"

    key = Column(String, primary_key=True)
    label = Column(String, nullable=False)
    sort_order = Column(Integer, nullable=False, default=0)
    is_default = Column(Boolean, nullable=False, default=False)


_IDEA_TYPE_FK = IdeaType.__table__.c.key


class Idea(IdeationBase):
    """The rawest capture in the pipeline (Idea → BR → FR → delivery), against a
    core Product (AC-A-09). Rides the core **status engine** as a tenant-owned
    entity (``register_status_entity("idea", …)``, D-A3): ``status_id`` is a
    cross-schema FK into ``public.statuses`` and every move goes through
    ``status_machine.transition`` (draft→captured→triaged→linked→building→
    delivered→closed, + duplicate/rejected off-ramps; initial ``draft``).

    ``captured_json`` holds the form_engine answers for the ``ideation``
    IntakeDefinition; ``priority`` is the manual triage ordering. **No
    ``embedding`` column** - dedup is ``pg_trgm`` text-similarity (D-A6);
    shared-service runs no embedding model (D20)."""

    __tablename__ = "ideas"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    # Normal cross-schema FK into core public.products (one Product per Idea).
    product_id = Column(String, ForeignKey(_PRODUCT_FK), nullable=False, index=True)
    # Cross-schema FK into core public.statuses (the status engine's row).
    status_id = Column(String, ForeignKey(_STATUS_FK), nullable=False, index=True)
    intake_definition_key = Column(String, nullable=False, default="ideation")
    # What the submission IS (``idea`` = feature idea, ``issue`` = a problem with
    # the system / complaint) - a key into the ``idea_types`` catalog. Same intake
    # path, same status engine; only the classification differs (SS-IDEA-TYPE).
    type = Column(
        String,
        ForeignKey(_IDEA_TYPE_FK, name="fk_ideas_type_idea_types"),
        nullable=False,
        default="idea",
        server_default="idea",
    )
    # A short (1-8 word) headline the submitter can name the idea (S1,
    # AC-1105) - distinct from ``problem`` (the full statement). Nullable: a
    # pre-lane idea and any draft that never sends one have none; the read/
    # board/detail surfaces fall back to ``problem`` when this is null.
    title = Column(Text, nullable=True)
    problem = Column(Text, nullable=False)
    # First-class segregated intake fields (mirror the captured_json answer keys -
    # problem / proposed_solution / impact / department). Nullable: they fill in as
    # the intake collects them, and operator-authored ideas may omit them. The read
    # serializer returns them camelCase; ``problem`` above is the required headline.
    proposed_solution = Column(Text, nullable=True)
    impact = Column(Text, nullable=True)
    department = Column(String, nullable=True)
    # Canny-style card fields (plan 20, owner ruling 13 Oct). ``problem`` above is
    # shown as "Business problem"; these three complete the card. The UI hides
    # proposed_solution / impact / department (columns + data kept). Intake keys
    # are locked with the CRM: desired_outcome / use_cases / current_workaround.
    desired_outcome = Column(Text, nullable=True)
    use_cases = Column(JSON(none_as_null=True), nullable=True)  # list[str]
    current_workaround = Column(Text, nullable=True)
    raw_text = Column(Text, nullable=False, default="")
    source = Column(String, nullable=False, default="manual")  # whatsapp|voice|manual
    # Cross-schema FK into omnichannel contacts (the synced submitter copy);
    # nullable until the submitter phone is matched/enriched (D-A4).
    submitter_contact_id = Column(
        String, ForeignKey(_CONTACT_FK), nullable=True, index=True
    )
    # Denormalized submitter display name for operator-authored ideas - an
    # in-app create has no contact copy (``submitter_contact_id`` stays NULL), so
    # the operator's name is stored directly here. The read serializer prefers
    # this when set, else derives the name from the linked contact (D-A4).
    submitter_name = Column(String, nullable=True)
    # The submitter's tier (e.g. ``dealer``), stored verbatim, stripped (S1,
    # AC-1115). Nullable - not every intake caller sends one.
    submitter_tier = Column(String, nullable=True)
    # The submitter's CRM (host, e.g. sorento) user id - the ownership link for
    # ``isMine`` / embed ``mine=true`` / own-similar (SS-IDEATION-OWN). Set by
    # the one-shot chatbot create and the embed create (assertion ``sub``).
    # Ownership is this OR the submitter contact's phone - NEVER the name.
    submitter_crm_user_id = Column(String, nullable=True, index=True)
    # Host-supplied idempotency key of a one-shot chatbot create
    # (SS-IDEATION-OWN): a retried ``POST /ideation/intake/ideas`` with the same
    # key returns the SAME idea instead of minting a second one. Unique per
    # tenant (``uq_ideas_tenant_intake_ref``); NULL for every other create path.
    intake_ref = Column(String, nullable=True)
    captured_json = Column(JSON, nullable=True)
    # The formatted sequential idea number (``IDEA-0001``, S1/S5) - minted
    # once by the completion sink, never re-minted. NULL until captured.
    idea_number = Column(String, nullable=True, unique=True)
    # The public status-page credential (S5) - ``secrets.token_urlsafe(24)``,
    # minted once alongside ``idea_number``. The token itself IS the
    # capability; ``GET /public/ideas/{token}`` looks it up with no tenant
    # scoping (AC-1601/1603). NULL until captured.
    # FOSS-27: stored as a hash (lookup) + a Fernet-sealed copy (the link is
    # rebuilt for outbound messages); the plaintext column holds only tokens
    # minted before the migration.
    status_token_legacy = Column("status_token", String, nullable=True, unique=True)
    status_token_hash = Column(String(64), nullable=True, unique=True, index=True)
    status_token_enc = Column(Text, nullable=True)
    status_token = LinkToken("status_token_hash", "status_token_legacy", enc_attr="status_token_enc")
    # Turn-algorithm bookkeeping (S1) - ``{skipped: [...], declined_candidates:
    # [...], pending_candidate: id|None, voted_for: id|None}``. Never holds
    # answers (those stay in ``captured_json``).
    intake_state = Column(JSON(none_as_null=True), nullable=True)
    # Denormalized vote tallies, recomputed from ``idea_votes`` on every vote
    # (the source of truth is one row per voter). ``downvotes`` mirrors the FE
    # Idea shape; Phase A still centres on upvotes (D10).
    upvotes = Column(Integer, nullable=False, default=0)
    downvotes = Column(Integer, nullable=False, default=0)
    priority = Column(Integer, nullable=False, default=0)
    # A console/``--say`` test turn (owner ruling 24 Sep 2026, issue #1179): the
    # ideate lane calls the REAL intake tool on a test turn instead of a fixed
    # placeholder, and marks the row here so it can be verified without ever
    # reaching a real operator surface. False for every real capture. Dedup
    # matching, list/board reads and BR promotion all key off this flag (see
    # ``DedupService.find_duplicate`` / ``IdeaReadService`` / ``_link_ideas``) -
    # a test idea never contaminates the real pipeline in either direction.
    is_test = Column(Boolean, nullable=False, default=False)
    # Merge/unmerge (issue #94, plan section 3.1, D1): a plain indexed column,
    # NO FK - a FK on this hot, pre-existing table would take a lock that hangs
    # a blue/green deploy behind any live connection touching ``ideas`` (the
    # same BL-030 lesson as ``idea_business_requirements.idea_id``, 0008). Set
    # = this idea was merged into the row at that id (never itself a merge
    # target - service-enforced, AC-94-05); ``merged_at`` stamps when.
    merged_into_id = Column(String, nullable=True, index=True)
    merged_at = Column(UTCDateTime(), nullable=True)
    # Idea portal (lane IDEA-PORTAL, Q5): a manager hides an idea carrying
    # internal detail from the signed-in portal. A hidden idea stays visible to
    # managers and to its own submitter; every other portal viewer gets the
    # uniform 404.
    portal_hidden = Column(Boolean, nullable=False, default=False, server_default="false")
    # Q3: the manager-edited one-line "what changed" note on the changelog.
    portal_note = Column(Text, nullable=True)
    # The shared-service staff user who created the idea (operator create or
    # the portal) - the staff ownership link for the portal's "Yours" / "My
    # ideas" (lane IDEA-PORTAL). NULL for WhatsApp / embed / pre-portal rows.
    submitter_user_id = Column(String, nullable=True, index=True)
    # Field-level merge (plan 20, D5) - set on an absorbed child whose merge
    # rewrote survivor fields: ``{field: {"before": ..., "after": ...}}``.
    # Unmerge restores each survivor field still equal to ``after``.
    merge_snapshot_json = Column(JSON(none_as_null=True), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# One-shot create idempotency (SS-IDEATION-OWN): a host ``intake_ref`` maps to at
# most one idea per tenant. NULLs are distinct, so every other path is unaffected.
Index("uq_ideas_tenant_intake_ref", Idea.tenant_id, Idea.intake_ref, unique=True)
# Explicit name so migration 0019 and create_all agree (list filter by type).
Index("ix_ideas_type", Idea.type)


# Same-schema FK target = the Idea above. Reference the column object (the table
# is schema-qualified ``app_ideation.ideas`` so a bare ``"ideas.id"`` string
# would not resolve by table-name key).
_IDEA_FK = Idea.__table__.c.id


class IdeaVote(IdeationBase):
    """One voter's vote on an Idea (AC-A-21 idempotency substrate). At most one
    row per ``(idea_id, voter_id)`` (UNIQUE) so a vote is idempotent and can be
    toggled/switched; ``dir`` is ``up`` | ``down``. ``voter_id`` holds the acting
    principal id - the operator ``users.id`` on the triage surface today; the
    conversational-intake submitter-upvote path (AC-A-21) reconciles onto the
    same table in its own slice. Idea vote tallies are recomputed from these
    rows, so this table is the source of truth for ``upvotes`` / ``downvotes``."""

    __tablename__ = "idea_votes"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    voter_id = Column(String, nullable=False, index=True)
    dir = Column(String, nullable=False)  # 'up' | 'down'
    # Merge/unmerge (D4): NULL = cast on this idea; set = this vote row MOVED
    # here from the merged member idea at that id (unmerge moves it back).
    origin_idea_id = Column(String, nullable=True, index=True)
    # Idea portal voters list (lane IDEA-PORTAL): the display first name and role
    # (Staff / Dealer / Member) stamped by the portal at vote time. NULL on votes
    # cast elsewhere - the portal then falls back to a role-only label.
    voter_name = Column(String, nullable=True)
    voter_role = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("idea_id", "voter_id", name="uq_idea_vote_voter"),
    )


class IdeaComment(IdeationBase):
    """A comment on an Idea (plan 19). Flat storage, one reply level: ``parent_id``
    always points at a TOP-LEVEL comment of the same idea (the service normalises
    a reply-to-reply). ``author_kind`` is ``user`` (operator) | ``embed`` (portal
    user) | ``public`` (status-page visitor); ``author_id`` is the acting
    principal id and NEVER goes on the wire. Delete is soft (``deleted_at``)."""

    __tablename__ = "idea_comments"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    parent_id = Column(String, ForeignKey("idea_comments.id"), nullable=True)
    author_kind = Column(String, nullable=False)  # 'user' | 'embed' | 'public'
    author_id = Column(String, nullable=False)
    author_name = Column(String, nullable=True)
    body = Column(Text, nullable=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    edited_at = Column(UTCDateTime(), nullable=True)
    deleted_at = Column(UTCDateTime(), nullable=True)


_COMMENT_FK = IdeaComment.__table__.c.id


class IdeaCommentLike(IdeationBase):
    """One like on a comment by one portal principal (lane IDEA-PORTAL). At most
    one row per ``(comment_id, liker_id)`` so a like toggles. ``liker_id`` uses
    the portal voter-id namespace (user id / ``embed-user:`` / ``contact:``)."""

    __tablename__ = "idea_comment_likes"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    comment_id = Column(String, ForeignKey(_COMMENT_FK), nullable=False, index=True)
    liker_id = Column(String, nullable=False)
    liker_name = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("comment_id", "liker_id", name="uq_idea_comment_like"),
    )


class IdeaActivity(IdeationBase):
    """The idea portal's status-change history (lane IDEA-PORTAL). One row per
    idea status move, written by the ideation event-bus subscriber for EVERY
    idea (unlike ``idea_status_events``, which only keeps rows for requesters
    with a phone). Backfilled once from ``idea_status_events``;
    ``source_event_id`` is that row's id, so the backfill is idempotent."""

    __tablename__ = "idea_activity"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)  # status_changed
    from_label = Column(String, nullable=True)
    to_label = Column(String, nullable=True)
    to_color = Column(String, nullable=True)
    # Who moved it (the History tab, lane FEEDBACK-SUBSCRIBE). Null on rows
    # written before it was recorded: the record shows "-", never a guess.
    actor_name = Column(String, nullable=True)
    source_event_id = Column(String, nullable=True, unique=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class IdeaAttachment(IdeationBase):
    """A media attachment on an Idea - voice note / image / video / file captured
    over WhatsApp (§5.1 ``attachments[]``, DC-9). Written by the ``create_idea``
    intake when the sorento brain has resolved + durably stored the media (sorento
    snapshots the Respond CDN bytes to R2/S3 and passes a durable ``url``); this
    table only persists the resolved pointer + metadata - shared-service fetches
    nothing.

    ``source_msg_id`` is the originating Respond.io message id; it is the
    **idempotency key** - the same media re-sent across turns (or a retried turn)
    upserts the one row, never duplicates (``UNIQUE(idea_id, source_msg_id)``).
    ``kind`` ∈ ``image|video|file|audio``. ``caption`` is the host-side vision
    description (image) or STT transcript note (audio), stored for the detail UI;
    the idea's textual content already carries it (sorento folds the caption into
    ``message_text``), so this column is display-only."""

    __tablename__ = "idea_attachments"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    # Respond.io message id - idempotency key (see UniqueConstraint below).
    source_msg_id = Column(String, nullable=False)
    kind = Column(String, nullable=False)  # image | video | file | audio
    url = Column(Text, nullable=False)  # durable sorento-stored URL (R2/S3)
    filename = Column(String, nullable=True)
    caption = Column(Text, nullable=True)
    # Operator/embed uploads (plan sprint-5/15): the bytes live in tenant storage
    # under ``storage_key`` (registered as a manifest storage location); a
    # WhatsApp capture leaves all three NULL and keeps its durable ``url``.
    storage_key = Column(String, nullable=True)
    mime = Column(String, nullable=True)
    size_bytes = Column(Integer, nullable=True)
    # Set when the file was attached to a comment (lane FEEDBACK-ATTACH-IMAGE);
    # NULL = a report-level file (every row that existed before the column).
    comment_id = Column(String, ForeignKey("idea_comments.id"), nullable=True, index=True)
    # Small preview of an image (storage key), generated lazily on the first
    # ``?variant=thumb`` read; NULL = not generated (or not an image).
    thumb_key = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "idea_id", "source_msg_id", name="uq_idea_attachment_source_msg"
        ),
    )


class EmbedConnection(IdeationBase):
    """Ideation iframe-embed SSO connection registry (PLAN-ideation-embed-sso §7,
    AC-E-5/12). One row per host application (e.g. sorento) authorised to embed a
    tenant's Ideas workspace. The ``connection_id`` is the shared, non-secret
    handle the host puts in its ``POST /embed/session`` body; ``signing_secret``
    is the HS256 secret BOTH sides hold - stored Fernet-encrypted at rest
    (``signing_secret_ciphertext``, via ``app.secrets.encrypt_secret``), never
    returned plaintext, never logged.

    ``allowed_origins`` is the parent-origin allow-list (the browser origins
    permitted to iframe the page). ``product_id`` optionally scopes the connection
    to a single core Product (nullable = all the tenant's ideas). ``is_active``
    disables a connection without deleting it (rotation / off-boarding).

    Verification (``services/embed.py``) resolves the connection by
    ``connection_id`` from the request body, decrypts the secret, and checks the
    assertion signature + ``aud="ideation-embed"`` + ``iss="sorento"`` + expiry
    against it - a rotated secret invalidates every outstanding assertion for that
    connection (blast radius = one connection)."""

    __tablename__ = "embed_connections"

    # The connection_id IS the primary key (unique handle the host sends).
    connection_id = Column(String, primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    signing_secret_ciphertext = Column(Text, nullable=False)
    allowed_origins = Column(JSON, nullable=False, default=list)
    # Optional scope to one core public.products row; plain nullable id (no FK) so
    # a connection can be registered before any product exists.
    product_id = Column(String, nullable=True, index=True)
    is_active = Column(Boolean, nullable=False, default=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class FeedbackUninstall(IdeationBase):
    """The trace a Feedback uninstall leaves for a tenant: bootstrap's backfill
    (``bootstrap.tenant_has_data``) never reinstalls Feedback for a tenant
    listed here, whatever use (an idea, an embed connection, a live workspace
    key) shows up later. Installing Feedback again removes the row.

    Keyed by ``tenant_id`` and deliberately excluded from ``uninstall_tenant``'s
    per-tenant wipe."""

    __tablename__ = "feedback_uninstalls"

    tenant_id = Column(String, primary_key=True)
    uninstalled_at = Column(UTCDateTime(), nullable=False)


# ── Business Requirement entity (Phase B-i slice 2, AC-BI-15..19) ─────────────


class IdeationArtifactTemplate(IdeationBase):
    """A versioned artifact template keyed by ``template_key`` (Bi-D1/Bi-D2) -
    modelled EXACTLY on core's ``ai_skills`` shape: a movable ``active_version_id``
    label over immutable ``ideation_artifact_template_versions`` rows. A template
    body is a ``form_engine`` ``FormDocument`` (block-doc, not a wide column set).

    ``tenant_id IS NULL`` = the platform tier (the only tier S2 seeds - no
    per-tenant fork yet; tenant customization is deferred). No FK on
    ``active_version_id`` - the version rows FK back to the template, and a mutual
    FK pair deadlocks insert ordering (the ai_skills lesson)."""

    __tablename__ = "ideation_artifact_templates"

    id = Column(String, primary_key=True, default=_uuid)
    # Plain nullable id (no FK): NULL = platform tier. Cross-schema to core is
    # BL-030 (plain indexed column) anyway, and the platform tier has no tenant.
    tenant_id = Column(String, nullable=True, index=True)
    template_key = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False)
    description = Column(Text, nullable=False, default="")
    # The movable ``active`` label (no FK - see class docstring).
    active_version_id = Column(String, nullable=True, index=True)
    is_system = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        # Two-tier uniqueness needs PARTIAL indexes per tier (the ai_skills /
        # BL-065 lesson): a plain unique over a nullable column doesn't constrain
        # the platform (NULL) tier on Postgres.
        Index(
            "uq_ideation_artifact_tmpl_tenant_key",
            "tenant_id",
            "template_key",
            unique=True,
            postgresql_where=Column("tenant_id").isnot(None),
            sqlite_where=Column("tenant_id").isnot(None),
        ),
        Index(
            "uq_ideation_artifact_tmpl_platform_key",
            "template_key",
            unique=True,
            postgresql_where=Column("tenant_id").is_(None),
            sqlite_where=Column("tenant_id").is_(None),
        ),
    )


# Same-schema FK target = the artifact-template above.
_TEMPLATE_FK = IdeationArtifactTemplate.__table__.c.id


class IdeationArtifactTemplateVersion(IdeationBase):
    """IMMUTABLE template body (a ``form_engine`` ``FormDocument`` in ``doc_json``).
    Never updated in place - an edit inserts the next version and the template's
    ``active_version_id`` label moves (Bi-D2). A BR STAMPS ``(template_key,
    version)`` at create so historical BRs render against their own version even
    after the template is edited (AC-BI-16)."""

    __tablename__ = "ideation_artifact_template_versions"

    id = Column(String, primary_key=True, default=_uuid)
    # Intra-schema FK to the owning template (same schema - real FK kept).
    template_id = Column(String, ForeignKey(_TEMPLATE_FK), nullable=False, index=True)
    # Denormalised so version reads stay tenant-scoped without a join (NULL =
    # platform tier, mirrors the parent).
    tenant_id = Column(String, nullable=True, index=True)
    version = Column(Integer, nullable=False)
    # The form_engine block document (validate_form_doc-valid).
    doc_json = Column(JSON(none_as_null=True), nullable=False)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "uq_ideation_artifact_tmpl_ver",
            "template_id",
            "version",
            unique=True,
        ),
    )


class BusinessRequirement(IdeationBase):
    """A Business Requirement (Idea → BR → FR → delivery, AC-BI-15). Rides the
    core status engine as an UNSCOPED, tenant-owned entity
    (``register_status_entity("ideation_business_requirement", …)``, Bi-D3):
    lifecycle ``draft → grilling → ready → in-FR → delivered → archived``,
    initial ``draft``.

    ``answers_json`` holds the ``form_engine`` answers, validated at write against
    the STAMPED template version (``template_key`` + ``template_version``), never
    the current active one (AC-BI-16). Refs to core (``tenant_id`` /
    ``product_id`` / ``status_id`` / ``created_by`` / ``updated_by``) are PLAIN
    INDEXED columns - NO DB ForeignKey (BL-030)."""

    __tablename__ = "business_requirements"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    # Plain indexed cross-schema refs to core (BL-030) - no DB FK.
    product_id = Column(String, nullable=False, index=True)
    status_id = Column(String, nullable=False, index=True)
    # The stamped template identity (AC-BI-16). answers_json is validated against
    # THIS version, resolved by (template_key, template_version).
    template_key = Column(String, nullable=False)
    template_version = Column(Integer, nullable=False)
    title = Column(String, nullable=False, default="")
    answers_json = Column(JSON(none_as_null=True), nullable=True)
    # A test idea (is_test) may promote to a TEST BR (issue #90 W3, owner
    # ruling 26 Sep 2026): mirrors ``Idea.is_test``. Server-derived only (never
    # client input) - all-test ideas promote to True, a manual create or an
    # all-real promote is False, a mixed set is refused 422 before this is
    # ever set. Excluded from the default list (a real BR list never shows a
    # test row); NOT excluded from the status-engine integrity hooks
    # (``br_count_records``/``br_migrate_records``) - a status holding test
    # BRs must still be blocked from deletion. DISCLOSURE: this flag ONLY
    # gates list/count visibility and the promote/link lane - a status move
    # on a test BR still goes through the SAME status_machine.transition as
    # a real one, so it still fires real same-transaction notifications and
    # any entity.status_changed workflow trigger (see
    # BusinessRequirementService.set_status).
    is_test = Column(Boolean, nullable=False, default=False)
    created_by = Column(String, nullable=True, index=True)
    updated_by = Column(String, nullable=True, index=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# Same-schema FK target = the BR above.
_BR_FK = BusinessRequirement.__table__.c.id


class IdeaBusinessRequirement(IdeationBase):
    """Idea ↔ BR many-many join (D4, AC-BI-17). An Idea may feed several BRs and a
    BR may absorb many Ideas. ``business_requirement_id`` keeps its intra-schema FK
    (``business_requirements`` is created in the same migration - no contention),
    but ``idea_id`` is a **plain indexed column, NOT a DB FK**: ``ideas`` is a hot,
    pre-existing table, and adding a FK to it in the 0008 migration takes a
    ``SHARE ROW EXCLUSIVE`` lock that HANGS a blue/green deploy behind any live
    connection touching ``ideas`` (observed: backend_green never healthy). The
    BL-030 rule - references to hot/pre-existing tables are plain indexed columns -
    applies exactly here. ``tenant_id`` is derived from the pair at insert (never a
    static default) and the link is validated tenant-scoped + same-product on
    write, so integrity is enforced in the service layer regardless."""

    __tablename__ = "idea_business_requirements"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, nullable=False, index=True)
    business_requirement_id = Column(
        String, ForeignKey(_BR_FK), nullable=False, index=True
    )
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "idea_id",
            "business_requirement_id",
            name="uq_idea_business_requirement",
        ),
    )


# ── Requester status-update event feed (issue #94, plan section 7) ───────────


class IdeaStatusEvent(IdeationBase):
    """One notifiable recipient of an idea status move / merge / unmerge
    (plan section 7.1, S4). Written by the ideation event-bus subscriber
    (``services/status_events.py``); read by the CRM's workspace-key feed
    (``GET /ideation/intake/status-events``) which sends the WhatsApp
    template. Test ideas write ``is_test=True`` rows (double guard: excluded
    from the feed by default, and the CRM contract says never send to a
    requester when ``is_test``).

    ``seq`` is the feed CURSOR - a Postgres ``SERIAL`` primary key, ascending
    in insert (== commit) order; ``id`` is the payload's stable ``event_id``
    the CRM dedupes on (at-least-once delivery)."""

    __tablename__ = "idea_status_events"

    seq = Column(Integer, primary_key=True)
    id = Column(String, nullable=False, unique=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)  # status_changed | merged | unmerged
    is_test = Column(Boolean, nullable=False, default=False)
    payload_json = Column(JSON(none_as_null=True), nullable=True)
    # Review round 2 #B - ONE clock, the database's: `services/status_events.
    # py::_write_event` sets this explicitly to `clock_timestamp()`
    # (Postgres - the real wall clock at INSERT time, unlike `now()` which is
    # FIXED for the whole transaction) or `now()` (SQLite, no
    # `clock_timestamp()`) per row, and refreshes the row to read the
    # DB-computed value back - never a Python `datetime.now()` value on
    # either side of the settle-window comparison. `server_default=func.now()`
    # stays as a defense-in-depth fallback for a hypothetical raw-SQL insert
    # that skips the ORM (never done here).
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_idea_status_events_tenant_seq", "tenant_id", "seq"),
    )


class BrBuild(IdeationBase):
    """One Send-to-build hand-off per BR (``business_requirement_id`` UNIQUE, the
    idempotency anchor: the loser of two concurrent sends hits the unique
    violation). ``state``: ``creating | sent | delivered | failed``. Refs to
    core / the BR are plain indexed columns (BL-030), no DB FK."""

    __tablename__ = "br_builds"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    business_requirement_id = Column(String, nullable=False)
    repo = Column(String, nullable=False)
    state = Column(String, nullable=False, default="creating")
    issue_number = Column(Integer, nullable=True)
    issue_url = Column(Text, nullable=True)
    issue_node_id = Column(String, nullable=True)
    sent_by = Column(String, nullable=True)
    sent_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(
        UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("business_requirement_id", name="uq_br_builds_br"),
    )


class BrBuildEvent(IdeationBase):
    """One Trace entry of a BR's build (``sent`` by a human, ``crew`` progress via
    the write-back key, ``system``). Append-only. ``seq`` is the ordering cursor;
    ``created_at`` is the database clock."""

    __tablename__ = "br_build_events"

    seq = Column(Integer, primary_key=True, autoincrement=True)
    id = Column(String, nullable=False, unique=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    business_requirement_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)  # sent | crew | system
    stage = Column(String(40), nullable=False)
    message = Column(Text, nullable=False)
    pr_url = Column(Text, nullable=True)
    handtest_url = Column(Text, nullable=True)
    status = Column(String, nullable=True)
    actor_user_id = Column(String, nullable=True)
    key_id = Column(String, nullable=True)
    status_moved = Column(Boolean, nullable=False, default=False)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "ix_br_build_events_tenant_br_seq",
            "tenant_id",
            "business_requirement_id",
            "seq",
        ),
    )


class BrBuildKey(IdeationBase):
    """One issued build write-back key (``fxb_live_<32>``): plaintext returned
    ONCE, only sha256 + an 8-char indexed lookup prefix stored. A deliberate
    mirror of ``AcPullApiKey`` (cross-module table reads are forbidden)."""

    __tablename__ = "br_build_keys"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    name = Column(String, nullable=False, default="")
    key_prefix = Column(String, nullable=False, index=True)
    key_hash = Column(String, nullable=False)
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class IdeaContactLink(IdeationBase):
    """A contact's personal feedback link (lane PUBLIC-IDEAS-BOARD): the token
    opens the idea portal for that contact with no login (owner 15 Nov, QD a:
    valid until staff cancel it). ``token`` is ``secrets.token_urlsafe(32)``,
    looked up across tenants (it IS the credential, like ``Idea.status_token``);
    everything it unlocks is then resolved with THIS row's ``tenant_id``.
    ``contact_id`` is a plain indexed column, no FK into the omnichannel module
    (cross-module = no FK; a contact delete must never be blocked by a link).
    At most one live row per contact per product; ``revoked_at`` set = cancelled forever."""

    __tablename__ = "idea_contact_links"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    contact_id = Column(String, nullable=False, index=True)
    # The product whose board this link opens (lane SS-MULTI-PRODUCT-BOARD):
    # the product of the item the link was minted for. The board then shows
    # only that product, in that product's colours. Null = a link minted
    # before products were stamped (or no product): the whole tenant board.
    # Plain indexed column, no FK into core ``public.products`` (a product
    # delete must never be blocked by a link; it resolves to an empty board).
    product_id = Column(String, nullable=True, index=True)
    # FOSS-27: hash for lookup + Fernet-sealed copy (the live link is shown
    # again); ``token_legacy`` = links minted before the migration.
    token_legacy = Column("token", String, nullable=True, unique=True)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    token_enc = Column(Text, nullable=True)
    token = LinkToken("token_hash", "token_legacy", enc_attr="token_enc")
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    revoked_at = Column(UTCDateTime(), nullable=True)

    __table_args__ = (
        # One LIVE link per contact PER PRODUCT, enforced by the database (two
        # concurrent mints cannot both win; the loser re-reads the winner's
        # row). ``coalesce`` so the no-product link is unique too (NULLs are
        # distinct in a plain unique index).
        Index(
            "uq_idea_contact_links_live",
            "tenant_id",
            "contact_id",
            func.coalesce(product_id, ""),
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )


class IdeaFollower(IdeationBase):
    """A contact following a feedback item (lane FEEDBACK-SUBSCRIBE): they get
    the same WhatsApp status update as the submitter, with their own board
    link. The submitter is implicitly followed and never has a row.
    ``contact_id`` is a plain indexed column, no FK into the omnichannel module
    (cross-module = no FK); it is always resolved with THIS row's
    ``tenant_id``. A merged item keeps its rows: the survivor's update reads
    the followers of the survivor AND of its merged children, so unmerge needs
    no bookkeeping. ``added_by_user_id`` set = staff added them."""

    __tablename__ = "idea_followers"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    contact_id = Column(String, nullable=False, index=True)
    added_by_user_id = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("idea_id", "contact_id", name="uq_idea_follower_contact"),
    )


class IdeaShareLink(IdeationBase):
    """The read-only share link of ONE feedback item (lane FEEDBACK-SUBSCRIBE,
    owner 17 Nov: "a general share link"). The token carries no person: it
    opens the item read-only for anyone; any action asks for the visitor's
    phone first. ``token`` is ``secrets.token_urlsafe(32)``, looked up across
    tenants (it IS the credential); everything else is then resolved with
    THIS row's ``tenant_id``. One live row per item; staff "Stop sharing" sets
    ``revoked_at`` and the next Share mints a fresh token."""

    __tablename__ = "idea_share_links"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, ForeignKey(_IDEA_FK), nullable=False, index=True)
    # FOSS-27: hash for lookup + Fernet-sealed copy (the live link is shown
    # again); ``token_legacy`` = links minted before the migration.
    token_legacy = Column("token", String, nullable=True, unique=True)
    token_hash = Column(String(64), nullable=True, unique=True, index=True)
    token_enc = Column(Text, nullable=True)
    token = LinkToken("token_hash", "token_legacy", enc_attr="token_enc")
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    revoked_at = Column(UTCDateTime(), nullable=True)

    __table_args__ = (
        Index(
            "uq_idea_share_links_live",
            "idea_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
            sqlite_where=text("revoked_at IS NULL"),
        ),
    )


class IdeaPhoneCode(IdeationBase):
    """A WhatsApp code proving a share-link visitor's phone (lane
    FEEDBACK-SUBSCRIBE). SS makes and checks the code; the item's product only
    looks the phone up in its contacts and delivers the code over its own
    WhatsApp template. Same rules as the CRM's own sign-in code: 6 digits,
    hashed (never stored in clear), 10 minutes, 5 tries, single use; a new
    request cancels the phone's earlier codes. ``contact_name`` = the name the
    product answered with, used if SS has to create its contact copy."""

    __tablename__ = "idea_phone_codes"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    phone_digits = Column(String, nullable=False, index=True)
    code_hash = Column(String, nullable=False)
    contact_name = Column(String, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    expires_at = Column(UTCDateTime(), nullable=False)
    used_at = Column(UTCDateTime(), nullable=True)


class IdeaHistory(IdeationBase):
    """A tracked action on a feedback item for its operator History tab (lane
    FEEDBACK-SUBSCRIBE, owner standing rule: who, on behalf of, when, plain
    action, old -> new). Status moves stay in ``idea_activity`` (the History
    read merges them in); this table holds everything else: staff field edits,
    follower added / removed, share link created / stopped. Values are display
    text (names, labels), never ids."""

    __tablename__ = "idea_history"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    idea_id = Column(String, nullable=False, index=True)
    action = Column(String, nullable=False)
    from_value = Column(Text, nullable=True)
    to_value = Column(Text, nullable=True)
    actor_name = Column(String, nullable=True)
    on_behalf_of_name = Column(String, nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
