"""Company service - registering an AutoCount company database and seeding its
per-entity config + mapping rows.

**A company is DISCOVERED, never typed** (AC-13-01/D16). The operator supplies a
connection; we sign in and read ``DatabaseName``/``CompanyName`` back. The
vendor API has no company parameter at all - the server resolves it from the
``AppId`` header - so asking an operator to name the company would be asking for
a value that is silently overridden. Worse, it would let two connections claim
the same company under different labels.

Company identity is therefore ``database_name``, enforced UNIQUE per tenant by
``ac_company``. Core's ``uq_connection_tenant_provider`` was carved out for
``erp`` precisely so this owns it - core keeps zero AutoCount knowledge.
"""
from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Union

from cryptography.fernet import InvalidToken
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.connection import Connection
from app.secrets import decrypt_secret

from ..activity import (
    ACTIVITY_ERROR,
    ACTIVITY_SUCCESS,
    record_activity,
    record_client_calls,
)
from ..client import AutoCountClient, AutoCountError
from ..canonical.masters import LOCKED_MAPPING_SOURCES
from ..http_source.book import billing_link_book, derive_book, identity_scope
from ..http_source.lookups import effective_result_columns
from ..mapping import (
    DEFAULT_MAPPINGS,
    FIELD_REF_TRANSFORMS,
    LINE_FIELD_ALLOWED_TRANSFORMS,
    LINE_FIELD_REF_TRANSFORMS,
    LINE_LIST_FIELDS,
    LIST_TRANSFORMS,
    REF_TRANSFORM_ENTITIES,
    SCOPE_HEADER,
    SCOPE_LINE,
    TRANSFORMS,
    MappingEngine,
    MappingRow,
    profile_for_task,
)
from ..formula import (
    LINE_AGGREGATE_NAMES,
    FormulaError,
    FormulaParseError,
    catalog_payload,
    evaluate_formula,
    parse_formula,
    result_to_json,
    string_literals,
)
from ..doc_feed.constants import FEED_DELIVERY_ORDERS
from ..canonical.documents import (
    BILLING_DOCUMENT_ENTITY_TYPES,
    BILLING_DO_LINKED_ENTITY_TYPES,
    ENTITY_AR_DOCUMENTS,
    ENTITY_AR_KNOCKOFFS,
    ENTITY_AR_OUTSTANDING,
    ENTITY_GL_ACCOUNTS,
    ENTITY_GL_JOURNAL_LINES,
    ENTITY_DEBIT_NOTE,
    ENTITY_INVOICE,
    LINKED_DOCUMENT_ENTITY_TYPES,
    is_document_entity,
    status_values_for,
)
from ..mapping_catalog import (
    SorentoFieldDef,
    accepted_fields,
    accepted_field_names,
    ac_source_fields,
    line_accepted_field_names,
    line_accepted_fields,
    line_required_field_names,
    required_field_names,
    sorento_field_for,
)
from ..models import (
    DELIVERY_MODE_PULL,
    DELIVERY_MODE_PUSH,
    ETL_STATUS_ACTIVE,
    ETL_STATUS_DRAFT,
    ETL_STATUS_PAUSED,
    SINK_IMPL_LOGGING,
    SINK_IMPL_SORENTO,
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_AUTOCOUNT_READ,
    SOURCE_IMPL_SQL_DB,
    SYNC_MODE_SCHEDULED_REVIEW,
    AcCompany,
    AcEntityConfig,
    AcFieldMapping,
)

# The three implementations behind the ``EntitySource`` seam an operator may
# pick (AC-22-08, ``autocount_http`` added sprint-5/08 AC-08-12). Anything
# else is a 422 - a silent fallback would sync a customer with the wrong
# strategy and look like it worked.
SOURCE_IMPLS = (SOURCE_IMPL_AUTOCOUNT_READ, SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
from ..http_client import OpenProbeError, probe_open_connection
from ..write_back.auth import MESSAGE as AUTH_INVALID_MESSAGE, AuthConfigInvalid, read_headers as auth_read_headers
from .. import presets, repush_progress
from ..presets import HTTP_ENTITY_TYPES as _PRESET_HTTP_ENTITY_TYPES
from ..provider import PROVIDER_KEY, auth_mode, client_from_connection, is_open_connection
from ..repositories import (
    CompanyRepository,
    ConnectionRepository,
    EntityConfigRepository,
    FieldMappingRepository,
    RowHashRepository,
    TaskIncidentRepository,
    WatermarkRepository,
)
from ..sinks import EntitySink, UnknownSinkImpl, sink_for
from ..sinks_sorento import (
    BRAND_REQUIRED_CONTRACT_VERSION,
    EXTERNAL_USERS_CONTRACT_VERSION,
    CONTRACT_FIELD_ENTITIES,
    CONTRACT_GATED_ENTITIES,
    DOC_FEED_CONTRACT_VERSION,
    doc_feed_contract_version,
    LINKED_DOCUMENTS_CONTRACT_VERSION,
    AR_DOCUMENTS_CONTRACT_VERSION,
    AR_KNOCKOFFS_CONTRACT_VERSION,
    GL_ACCOUNTS_CONTRACT_VERSION,
    GL_JOURNAL_LINES_CONTRACT_VERSION,
    AR_OUTSTANDING_CONTRACT_VERSION,
    BILLING_DOCUMENTS_CONTRACT_VERSION,
    ITEM_CLASSES_CONTRACT_VERSION,
    PAYMENT_TERMS_CONTRACT_VERSION,
    PRODUCT_CODE_WINS_CONTRACT_VERSION,
    STOCK_BALANCES_CONTRACT_VERSION,
    sorento_sink_from_connection,
    sorento_supports_entity,
)
from ..sorento_provider import SORENTO_PROVIDER_KEY
from ..sql_provider import SQL_DATABASE_PROVIDER_KEY
from ..sql_source.errors import SqlProbeFailed
from ..sql_source.probe import probe_current_database, read_profile_name

logger = logging.getLogger("foundryx.autocount")

# Entities a new company is configured for.
#
#     !!  ONLY ENTITIES WITH A CONFIRMED, OBSERVED VENDOR PAYLOAD (AC-14-01).  !!
#
# A config row for an entity with no working vendor route offers an operator a
# sync that silently does nothing. Probed live 2026-07-21: ``Stock``,
# ``StockItem``, ``Item``, ``UOM``, ``StockGroup``, ``StockCategory``,
# ``StockLocation`` and ``StockUOM`` all return HTTP 500 with an EMPTY
# ``Message`` - distinct from the wrong-credential signature ("Stream was not
# readable."), and consistent with the route being absent from this wrapper
# build. They are therefore ABSENT here, not present-and-disabled.
#
# This is a STANDING guard, not a one-off: an entity is added only after its real
# payload has been captured, never designed from inference.
#
# PARITY-PINNED with the frontend's own copy (S4 review S2):
# `AC_API_CAPABLE_ENTITY_TYPES` in `autocount-meta.ts`, drift-checked by
# `tests/test_autocount_entity_parity.py`.
from ..canonical.grn import ENTITY_GOODS_RECEIVED_NOTE  # noqa: E402
from ..canonical.masters import (  # noqa: E402
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_CUSTOMER,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_USER,
    ENTITY_PRODUCT,
    ENTITY_SUPPLIER,
)
from ..envelopes import ENVELOPE_ROW_ARRAY, ENVELOPE_STATUS_DICT  # noqa: E402
from ..sources import INITIAL_LOAD_FULL, INITIAL_LOAD_WINDOWED  # noqa: E402

SEEDED_ENTITIES = (ENTITY_GOODS_RECEIVED_NOTE, ENTITY_SUPPLIER, ENTITY_CUSTOMER)

# ── company source kind (plan sprint-5/01, AC-01-07) ─────────────────────────
# DERIVED from the company's ONE connection's provider at read time - never
# stored, never client-supplied. ``autocount`` → the vendor HTTP API;
# ``sql_database`` → a direct read-only database (every entity is a ``sql_db``
# task locked to that connection). A connection that no longer resolves reads
# as ``api`` so the row stays renderable (the historical default kind).
SOURCE_KIND_API = "api"
SOURCE_KIND_DB = "db"
# sprint-5/08 (AC-08-08): an OPEN (no-auth) ``autocount`` connection - the
# vendor HTTP API exists but carries no credentials at all.
SOURCE_KIND_HTTP = "http"
# The providers a company's source connection may carry - ``_source_connection``
# resolves against exactly these (any other provider is a uniform 404).
SOURCE_PROVIDERS = (PROVIDER_KEY, SQL_DATABASE_PROVIDER_KEY)

# sprint-5/08 (AC-08-12): the six entities the open REST API can extract - a
# `sourceImpl='autocount_http'` switch is only ever offered/accepted for one
# of these (mirrors `SEEDED_ENTITIES`'s "confirmed vendor payload" guard).
# NIT (sprint-5/08 review round 1) - derived from `presets.HTTP_ENTITY_TYPES`
# (the preset registry's OWN key set) rather than hand-duplicated: the two
# used to list the same six entities independently, which is exactly the
# kind of pair a future 7th entity join could add to one and forget the
# other. `test_autocount_entity_parity.py` pins the parity anyway; this
# just makes drift structurally impossible instead of merely tested.
HTTP_CAPABLE_ENTITY_TYPES = _PRESET_HTTP_ENTITY_TYPES

# sprint-5/08 (AC-08-07): the reference-prefix grammar for an open company's
# `database_name` - trimmed, upper-cased, 2..32 chars of A-Z/0-9/_.
REF_PREFIX_PATTERN = re.compile(r"^[A-Z0-9_]{2,32}$")

# ── document prerequisites (AC-01-11, decision Q17) ──────────────────────────
# The masters a document's rows reference and Sorento cannot NULL: a sales
# order needs its customer + products, a purchase order its supplier +
# products. A shipping order (SPO, sprint-5/02) additionally references a
# warehouse (the ship-from location, absent from a plain PO) - review-round
# gap fix: this dict was never given a `shipping_order` entry when the
# entity was added, so an SPO with a missing/inactive master silently never
# got the warning a PO gets for the identical situation. While any is
# missing/inactive the document's rows stay ``retryable`` (never lost), so
# the surface WARNS - it never blocks.
DOCUMENT_PREREQUISITES: Dict[str, Tuple[str, ...]] = {
    "sales_order": (ENTITY_CUSTOMER, "product"),
    "purchase_order": (ENTITY_SUPPLIER, "product"),
    "shipping_order": (ENTITY_SUPPLIER, "product", "warehouse"),
    # AC-CANCEL-PULL - the linked documents reference the same masters as
    # the order they cancel / the consignment they return.
    "cancel_sales_order": (ENTITY_CUSTOMER, "product"),
    "cancel_purchase_order": (ENTITY_SUPPLIER, "product"),
    "consignment": (ENTITY_CUSTOMER, "product"),
    "consignment_return": (ENTITY_CUSTOMER, "product"),
    # Plan 32 - billing documents reference the customer and product masters
    # (both resolved only, never created: an unresolved one lands null with a
    # warning); the AR snapshot needs the customer (unresolved = `failed`).
    **{entity_type: (ENTITY_CUSTOMER, "product") for entity_type in BILLING_DOCUMENT_ENTITY_TYPES},
    ENTITY_AR_OUTSTANDING: (ENTITY_CUSTOMER,),
    # SS-AR-KNOCKOFFS - a knock-off names an invoice / debit note the CRM must
    # already hold (an unknown ref is skipped by the CRM, never held).
    ENTITY_AR_KNOCKOFFS: (ENTITY_INVOICE, ENTITY_DEBIT_NOTE),
    # AR-DOCS-FEED-SS - a match names the billing documents it pays (the CRM
    # stores an unknown one, with a warning).
    ENTITY_AR_DOCUMENTS: (ENTITY_CUSTOMER,) + BILLING_DOCUMENT_ENTITY_TYPES,
    # SS-GL-JOURNALS - a journal line names no master or document.
    ENTITY_GL_JOURNAL_LINES: (),
    # GL-ACCOUNTS-SS - the chart names no master or document.
    ENTITY_GL_ACCOUNTS: (),
}

# AC-CANCEL-PULL - a Sorento push of a linked document with no doc-feed book.
LINKED_DOCUMENT_NO_BOOK_MESSAGE = (
    "This company has no doc-feed book (configure its Delivery Orders feed "
    "first), so cancel and consignment documents cannot be delivered to "
    "Sorento."
)

NOT_API_BACKED_MESSAGE = (
    "This company is connected by database; the AutoCount API is not available."
)


def source_kind(connection: Optional[Connection]) -> str:
    """``'db'`` for a ``sql_database`` connection, ``'http'`` for an OPEN
    (no-auth) ``autocount`` connection (AC-08-08), ``'api'`` otherwise
    (including a deleted connection, AC-01-07)."""
    if connection is not None and connection.provider == SQL_DATABASE_PROVIDER_KEY:
        return SOURCE_KIND_DB
    if is_open_connection(connection):
        return SOURCE_KIND_HTTP
    return SOURCE_KIND_API


@dataclass(frozen=True)
class EntityDefaults:
    """The per-entity seed. Grouped so the three settings that MUST agree
    (envelope, initial-load policy and the cap that policy implies) are chosen
    together rather than defaulted independently."""

    envelope: str
    initial_load: str
    record_cap: int


# A master's first read is UNBOUNDED (AC-14-25), so its cap must cover the whole
# standing set rather than a day's changes. 5000 is a deliberate over-provision:
# hitting the cap fails the run loudly (AC-13-46) rather than truncating, so the
# cost of being too low is a blocked sync and the cost of being too high is one
# larger response.
#
#     !!  UNVERIFIED AGAINST A LARGE DATASET.  !!
# The live demo holds 106 Creditors and 172 Debtors, so nothing here has been
# exercised anywhere near 5000. Whether the wrapper honours a RecordCount that
# large is untested.
MASTER_RECORD_CAP = 5000

ENTITY_DEFAULTS: Dict[str, EntityDefaults] = {
    ENTITY_GOODS_RECEIVED_NOTE: EntityDefaults(
        envelope=ENVELOPE_STATUS_DICT,
        initial_load=INITIAL_LOAD_WINDOWED,
        record_cap=200,
    ),
    ENTITY_SUPPLIER: EntityDefaults(
        envelope=ENVELOPE_ROW_ARRAY,
        initial_load=INITIAL_LOAD_FULL,
        record_cap=MASTER_RECORD_CAP,
    ),
    ENTITY_CUSTOMER: EntityDefaults(
        envelope=ENVELOPE_ROW_ARRAY,
        initial_load=INITIAL_LOAD_FULL,
        record_cap=MASTER_RECORD_CAP,
    ),
}


class AutocountServiceError(Exception):
    """Base - carries an operator-safe message (never a stack trace, never a
    credential)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ConnectionNotFound(AutocountServiceError):
    pass


class CompanyNotFound(AutocountServiceError):
    pass


class CompanyAlreadyExists(AutocountServiceError):
    pass


class LineNotesConnectionInvalid(AutocountServiceError):
    """The chosen line notes connection is not a database connection of this tenant (a 422 with a plain line)."""


class SinkTargetValidationError(AutocountServiceError):
    """A sink-target save rejected PER FIELD - the HTTP layer renders
    ``422 {fieldErrors}`` (the same shape the task editor already consumes), so
    the missing Sorento company code lands on its own input rather than as a
    banner the operator has to map back to a field themselves."""

    def __init__(self, field_errors: Dict[str, str]):
        super().__init__(
            "The push target could not be saved. Fix the highlighted fields."
        )
        self.field_errors = field_errors


CONTRACT_VERSION_UNREADABLE_MESSAGE = (
    "Sorento did not answer its contract version, so nothing was pushed. "
    "Every record is still waiting. Try again once Sorento answers."
)


class ContractVersionUnreadable(AutocountServiceError):
    """The consumer's contract version could not be read for an entity in
    ``CONTRACT_FIELD_ENTITIES`` (SS-SO-CREATED-BY)."""


class EntityConfigNotFound(AutocountServiceError):
    pass


class CompanyNotApiBacked(AutocountServiceError):
    """A vendor-API path was asked to run for a DB company (AC-01-08) - a
    409: the request is well-formed, the COMPANY has no API to reach. Never
    ``ConnectionNotFound`` (the connection exists; it is a database)."""

    def __init__(self, message: str = NOT_API_BACKED_MESSAGE):
        super().__init__(message)


class ConnectionValidationError(AutocountServiceError):
    """A company create rejected ON ITS CONNECTION (AC-01-02) - the probe
    landed on a different database than the connection names, or the source
    could not be opened. Rendered ``422 {fieldErrors: {connectionId}}`` so the
    message sits under the picker the operator is looking at (the
    ``SinkTargetValidationError`` shape).

    ``field`` (sprint-5/08, AC-08-07) lets an open-company create reject on
    ``refPrefix`` instead - every pre-existing call site (positional message
    only) is byte-for-byte unchanged, since it still lands on ``connectionId``.
    """

    def __init__(self, message: str, *, field: str = "connectionId"):
        super().__init__(message)
        self.field_errors = {field: message}


@dataclass(frozen=True)
class DocumentPrerequisite:
    """One configured document entity's prerequisite-master status
    (AC-01-11). ``missing`` = no config row at all; ``inactive`` = a row that
    is not ``active`` or is disabled. Flat + snake_cased so
    ``DocumentPrerequisiteOut.model_validate`` maps it through."""

    entity_type: str
    missing: List[str]
    inactive: List[str]


def document_prerequisites(
    entities: List["EntityState"], *, has_doc_feed_book: bool = True,
    has_delivery_order_book: bool = True,
) -> List[DocumentPrerequisite]:
    """Pure: the prerequisite status of every CONFIGURED document entity, in
    the company's entity order (AC-01-11). Empty when no document entity is
    configured. Runs over the states the detail already loaded - no query.

    AC-CANCEL-PULL (review S2) - a linked document (Cancel SO/PO,
    Consignment, Consignment Return) is filed under the company's doc-feed
    book, so ``has_doc_feed_book=False`` names ``delivery_orders`` as a
    blocker (in ``inactive``: it is a feed to configure, never an entity the
    card's Add button could create)."""
    by_type = {state.entity_type: state for state in entities}
    out: List[DocumentPrerequisite] = []
    for state in entities:
        masters = DOCUMENT_PREREQUISITES.get(state.entity_type)
        if masters is None:
            continue
        missing = [m for m in masters if m not in by_type]
        inactive = [
            m
            for m in masters
            if m in by_type
            and (by_type[m].etl_status != ETL_STATUS_ACTIVE or not by_type[m].enabled)
        ]
        if not has_doc_feed_book and state.entity_type in LINKED_DOCUMENT_ENTITY_TYPES:
            inactive = inactive + [FEED_DELIVERY_ORDERS]
        # Plan 32 (review S2) - an invoice / cash sale line sourced from a DO
        # links under the Delivery Orders feed's OWN book; without it every
        # such document fails mapping by design (D6), so warn up front.
        if not has_delivery_order_book and state.entity_type in BILLING_DO_LINKED_ENTITY_TYPES:
            inactive = inactive + [FEED_DELIVERY_ORDERS]
        out.append(DocumentPrerequisite(state.entity_type, missing, inactive))
    return out


# The first sync of a brand-new company reaches back exactly this far
# (``AcEntityConfig.initial_lookback_days``, default 30). Anything older is
# INVISIBLE until the supervised full initial load lands (D20, slice 3) - which
# is precisely why the value has to be shown to an operator and be adjustable,
# rather than sitting silently in a column nobody can see.
MIN_LOOKBACK_DAYS = 1
MAX_LOOKBACK_DAYS = 3650

# Canonical fields ``replace_mapping`` preserves even though they are NOT in
# the entity's accepted (deliverable-to-Sorento) set (plan 22 S4 review S4).
# Grepped from ``mapping.py``'s ``DEFAULT_MAPPINGS``: every master's ONLY
# non-deliverable row is the watermark ``last_modified`` (``_MASTER_COMMON``);
# GRN carries three more (``last_modified_user_id``/``created_at_source``/
# ``created_user_id``, ``DEFAULT_GRN_MAPPING``) but GRN's accepted set is
# EMPTY (it has no Sorento ingest path yet) - ``replace_mapping`` skips the
# sweep entirely for an entity with no accepted fields at all, so those never
# need listing here (see the guard at the call site).
PRESERVED_CANONICAL_FIELDS = frozenset({"last_modified"})


@dataclass
class EntityState:
    """One configured entity PLUS its live delta state.

    Flat and snake_cased on purpose: ``EntityConfigItem.model_validate`` maps it
    straight through ``from_attributes``, so no hand-written wire mapping can
    drift from the schema.

    The watermark half is what makes a zero-record sync explicable. Without
    ``last_success_at``/``watermark_at`` on the surface, "0 records" is
    indistinguishable from "broken", and ``consecutive_failures``/``last_error``
    were already being recorded and shown to nobody.
    """

    id: str
    entity_type: str
    sync_mode: str
    source_impl: str
    envelope: str
    initial_load: str
    record_cap: int
    initial_lookback_days: int
    enabled: bool
    last_success_at: Optional[datetime] = None
    last_attempt_at: Optional[datetime] = None
    watermark_at: Optional[datetime] = None
    consecutive_failures: int = 0
    last_error: Optional[str] = None
    # The DB-task lifecycle (plan 22 §2.4, ``draft|active|paused``) - surfaced
    # on the entities LIST (not just the task editor) so the Review & Activate
    # tab can warn a `product` task's activation of a missing category/UOM
    # dependency without a second fetch (AC-22-23, FE-only prerequisite chip).
    etl_status: str = ETL_STATUS_DRAFT
    # sprint-5/10 (AC-10-11/17) - the entities LIST's Delivery column needs
    # no per-row fetch either.
    delivery_mode: str = DELIVERY_MODE_PUSH
    # plan 33 (AC-33-12) - the open failure-alert incident, if any.
    open_incident: Optional[Any] = None


@dataclass(frozen=True)
class MappingWriteRow:
    """One row of a mapping-editor save (plan 15 §2, AC-15-41).

    ``sorento_field`` is the Sorento-facing target the operator picked; the
    service maps it back to the stored ``canonical_field`` (they are equal for
    master sink fields). ``scope`` and the required flag are derived
    server-side so the editor cannot invent them.

    ``is_enabled`` (R1, code-review round) mirrors the read-side
    ``MappingRowView.is_enabled`` on the WRITE side too - a backfill/preset
    can seed a fixed-field row `disabled` (its ``source_path`` doesn't match
    a real preview column yet), and the operator must be able to save the
    REST of the draft without that one stale row 422ing the whole save; a
    disabled row's own ``source_path`` is exempt from the S1 preview-column
    gate (it is visibly greyed, not silently accepted as correct). Defaults
    ``True`` - every pre-R1 call site byte-for-byte.
    """

    source_path: str
    transform: str
    sorento_field: str
    # Optional safe transform formula (slice 16). NULL/blank ⇒ the named
    # ``transform`` runs unchanged. Set ⇒ the formula is authoritative.
    formula: Optional[str] = None
    # sprint-5/02 (AC-02-01) - which scope this row targets. Defaulting to
    # ``header`` reproduces every pre-existing call site byte-for-byte (they
    # never touch a document's line catalog at all).
    scope: str = SCOPE_HEADER
    is_enabled: bool = True


@dataclass
class MappingRowView:
    """One projected mapping row (AC-15-40). ``sorento_field`` is ``None`` when
    the stored ``canonical_field`` is not delivered to Sorento (identity /
    watermark provenance like ``last_modified``, or an ``extras`` key) - shown as
    non-delivered rather than hidden.

    Flat + snake_cased so ``MappingRowOut.model_validate`` maps it straight
    through ``from_attributes``."""

    source_path: str
    transform: str
    sorento_field: Optional[str]
    canonical_field: str
    scope: str
    is_required: bool
    is_enabled: bool
    # The row's safe transform formula, if any (slice 16). None ⇒ the named
    # transform is authoritative.
    formula: Optional[str] = None


@dataclass
class MappingView:
    """The mapping-editor payload: the current rows + the two catalogs the
    editor's pickers need (AC-15-40..43)."""

    entity_type: str
    rows: List[MappingRowView]
    sorento_fields: List[SorentoFieldDef]
    ac_fields: List[str]
    # sprint-5/02 (AC-02-02) - a document entity's LINE catalog: the accepted
    # Sorento line targets + the task's persisted ``line_result_columns``.
    # Empty for a non-document entity (master/GRN have no line scope).
    line_sorento_fields: List[SorentoFieldDef] = field(default_factory=list)
    line_ac_fields: List[str] = field(default_factory=list)
    # sprint-5/12 (AC-12-21, D5) - whether a "Reset to preset" action has a
    # preset to apply, answered by ``presets.resolve_preset_rows`` (the SAME
    # resolver the reset itself uses, AC-12-11). Server-derived so the UI
    # never infers it from the entity type.
    has_preset: bool = False


# ── mapping reset preview (sprint-5/12, AC-12-12) ────────────────────────────


@dataclass
class MappingResetRowView:
    """One preset row's diff against the entity's CURRENT header mapping.

    ``change`` is ``added`` (no current row for this canonical field),
    ``changed`` (a current row exists and any of source / transform /
    formula / enabled / required differs) or ``unchanged``.
    ``disabled_reason`` is set ONLY when ``enabled`` is False and names the
    ACTUAL cause (``presets.DISABLED_REASON_*``)."""

    canonical_field: str
    source_path: str
    transform: str
    formula: Optional[str]
    enabled: bool
    is_required: bool
    change: str
    disabled_reason: Optional[str] = None


@dataclass
class MappingResetRemovedRowView:
    """One CURRENT header row the preset does not carry - dropped by the
    reset, named in the preview first (R2's accepted trade)."""

    canonical_field: str
    source_path: str
    transform: str
    formula: Optional[str]


@dataclass
class MappingResetPreviewView:
    """``dry_run=True``'s answer: the exact diff, having written nothing."""

    label: str
    rows: List[MappingResetRowView]
    removed: List[MappingResetRemovedRowView]


MAPPING_RESET_CHANGE_ADDED = "added"
MAPPING_RESET_CHANGE_CHANGED = "changed"
MAPPING_RESET_CHANGE_UNCHANGED = "unchanged"


class MappingPresetNotRegistered(AutocountServiceError):
    """No preset is registered for this (entity, source type) - a 422, never
    a silent no-op (AC-12-10). Unreachable through the UI (the ActionMenu
    item is gated on ``hasPreset``), reachable as a stale-view race."""


#     !!  SF-1 (sprint-5/08 review round 2).  !!
# `brand_contract_gate` is a READ-path advisory probe (the Review & Activate
# banner), never a push - sharing `settings.autocount_sink_timeout_seconds`
# (300s, sized for a 1,000-record ingest batch) would let one slow/dead
# consumer stall a plain task-view GET for 5 minutes. Short and fixed:
# nothing here is retuned per-tenant, unlike the push budget.
BRAND_CONTRACT_GATE_PROBE_TIMEOUT_SECONDS = 5.0


class CompanyService:
    def __init__(self, db: Session):
        self.db = db
        self.companies = CompanyRepository(db)
        self.configs = EntityConfigRepository(db)
        self.mappings = FieldMappingRepository(db)
        self.connections = ConnectionRepository(db)
        # SF-1 - `brand_contract_gate` is read on every brand-task read/save/
        # activate/pause/resume (`_task_view`); memoised per SERVICE INSTANCE
        # (one per request via `Depends`) so a request that reads the same
        # company's gate more than once never re-hits the network twice.
        # Round 3 nit: keyed on (tenant_id, company.id) - `company.id` alone
        # would let a cache hit on ONE service instance leak a cross-tenant
        # gate result if a company id were ever reused/guessed across
        # tenants (the polymorphic-stored-id class of bug).
        self._brand_contract_gate_cache: Dict[
            Tuple[str, str], Optional[Dict[str, Any]]
        ] = {}
        # sprint-5/10 (AC-10-69) - the generalised gate's own cache, keyed
        # additionally on ``entity_type`` (a company may be probed for more
        # than one contract-gated entity in one request).
        self._contract_gate_cache: Dict[
            Tuple[str, str, str], Optional[Dict[str, Any]]
        ] = {}
        # sprint-5/10 S5b review round 5 (N4) - `stock_push_gate_error`'s own
        # cache, the SAME per-service-instance mechanism as the two gates
        # above (keyed on (tenant_id, company.id) - it probes one fixed
        # entity_type internally, never a caller-supplied one).
        self._stock_push_gate_cache: Dict[
            Tuple[str, str], Optional[Dict[str, Any]]
        ] = {}
        # sprint-5/14 (D4) - ``doc_feed_gate_error``'s own cache, additionally
        # keyed on ``feed`` (a company's view reads the gate for all three
        # feeds in one request).
        self._doc_feed_gate_cache: Dict[
            Tuple[str, str, str], Optional[Dict[str, Any]]
        ] = {}
        # S5 (review round 1) - the RAW probe result (``fetch_contract_
        # detail``), memoised per (tenant, company) ALONE - never per
        # entity/feed. ``doc_feed_gate_error`` calls ``_contract_refusal``
        # once per feed (3x for one ``view()``); without this, each call
        # re-hit the network even though every one of them asks the SAME
        # consumer connection the SAME question. ``_contract_refusal``
        # still keys its OWN (cheap, no-network) supported/refused verdict
        # by the caller's own cache (entity-specific), just never re-probes
        # to compute it a second time.
        self._contract_probe_cache: Dict[
            Tuple[str, str], Tuple[str, Optional["SorentoContractInfo"]]
        ] = {}
        self.watermarks = WatermarkRepository(db)

    # ── reads ────────────────────────────────────────────────────────────────

    def list(
        self, tenant_id: str, *, page: int = 0, page_size: int = 25
    ) -> Tuple[List[AcCompany], int]:
        return self.companies.list(tenant_id, page=page, page_size=page_size)

    def get(self, tenant_id: str, company_id: str) -> AcCompany:
        company = self.companies.get(tenant_id, company_id)
        if company is None:
            raise CompanyNotFound("That AutoCount company was not found.")
        return company

    def entity_configs(self, tenant_id: str, company_id: str) -> List[AcEntityConfig]:
        self.get(tenant_id, company_id)  # tenant-scope guard before any read
        return self.configs.list_for_company(tenant_id, company_id)

    def entity_states(self, tenant_id: str, company_id: str) -> List[EntityState]:
        """Configured entities joined with their watermarks - TWO queries total,
        never one per entity (the catalogue is heading for nine-plus rows).

        A missing watermark row is normal: it means this entity has never been
        synced, and the surface must show that as "never", not as an error.
        """
        self.get(tenant_id, company_id)  # tenant-scope guard before any read
        marks = {
            row.entity_type: row
            for row in self.watermarks.list_for_company(tenant_id, company_id)
        }
        open_incidents = TaskIncidentRepository(self.db).open_for_company(
            tenant_id, company_id
        )
        states: List[EntityState] = []
        for config in self.configs.list_for_company(tenant_id, company_id):
            mark = marks.get(config.entity_type)
            states.append(
                EntityState(
                    id=config.id,
                    entity_type=config.entity_type,
                    sync_mode=config.sync_mode,
                    source_impl=config.source_impl,
                    envelope=config.envelope,
                    initial_load=config.initial_load,
                    record_cap=config.record_cap,
                    initial_lookback_days=config.initial_lookback_days,
                    enabled=config.enabled,
                    last_success_at=mark.last_success_at if mark else None,
                    last_attempt_at=mark.last_attempt_at if mark else None,
                    watermark_at=mark.last_modified_at if mark else None,
                    consecutive_failures=(mark.consecutive_failures or 0) if mark else 0,
                    last_error=mark.last_error if mark else None,
                    etl_status=config.etl_status or ETL_STATUS_DRAFT,
                    delivery_mode=config.delivery_mode or DELIVERY_MODE_PUSH,
                    open_incident=open_incidents.get(config.id),
                )
            )
        return states

    # ── entity config edits ──────────────────────────────────────────────────

    def update_entity_config(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        initial_lookback_days: Optional[int] = None,
        source_impl: Optional[str] = None,
    ) -> EntityState:
        """Adjust one entity's sync configuration.

        ``initial_lookback_days`` is writable because the default of 30 days
        silently hides a customer's whole back-catalogue on a newly connected
        company. Changing it does NOT re-fetch anything: it only governs the
        window used when no watermark exists yet, which is why the surface must
        say so rather than implying a backfill. The supervised full initial load
        is D20 / slice 3.

        ``source_impl`` (plan 22, AC-22-08) switches the entity between the
        vendor API path and the direct-DB task. Two rules make the switch safe:

        * the task's ``source_config`` is KEPT either way - switching back to
          the API path must never discard a query somebody built;
        * switching an ACTIVE task to the API path PAUSES it. An active task
          means "scheduled runs push without approval", and the sweep dispatches
          on ``etl_status``; leaving it active under a source that no longer
          runs it would be a task that looks live and does nothing.
        """
        company = self.get(tenant_id, company_id)  # tenant-scope guard before any write
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None:
            raise EntityConfigNotFound(
                f"'{entity_type}' is not configured for sync on this company."
            )
        if source_impl is not None:
            if source_impl not in SOURCE_IMPLS:
                raise AutocountServiceError(
                    f"Unknown source '{source_impl}'. Choose "
                    f"{' or '.join(SOURCE_IMPLS)}."
                )
            # A DB or OPEN (no-auth) company has no vendor SESSION API to
            # switch to (AC-01-08, AC-08-08) - a named 409, checked BEFORE
            # the entity-catalogue guard below so the operator reads the
            # real reason, not a catalogue message.
            if (
                source_impl == SOURCE_IMPL_AUTOCOUNT_READ
                and self.source_kind_for(tenant_id, company) != SOURCE_KIND_API
            ):
                raise CompanyNotApiBacked()
            #     !!  ``autocount_http`` IS OFFERED FOR THE SIX CONFIRMED
            #         HTTP-CAPABLE ENTITIES ONLY (AC-08-12).  !!
            # Every other entity (GRN, supplier, sales_agent, documents...)
            # has no confirmed open-REST payload - a guaranteed dead end,
            # refused by name rather than left to fail mid-run.
            if (
                source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
                and entity_type not in HTTP_CAPABLE_ENTITY_TYPES
            ):
                raise AutocountServiceError(
                    f"'{entity_type}' has no open REST API route - it can "
                    f"only be synced from a database task or the vendor API."
                )
            #     !!  NEVER OFFER "AutoCount API" FOR AN ENTITY WITH NO PROBED
            #         VENDOR PAYLOAD.  !!
            # (Plan 22 S4.) ``SEEDED_ENTITIES`` is exactly the entity catalogue
            # this build has a confirmed, observed vendor route for (see its own
            # docstring above); the S4 masters fan-out entities (product,
            # warehouse, product_category, unit_of_measure, sales_agent) are
            # DB-source only. Switching one to ``autocount_read`` would build the
            # vendor HTTP client with the WRONG vendor entity name (``sync.py``'s
            # ``VENDOR_ENTITIES`` has no entry either) - a guaranteed-to-fail
            # sync the backend must refuse, not just the frontend hide.
            if source_impl == SOURCE_IMPL_AUTOCOUNT_READ and entity_type not in SEEDED_ENTITIES:
                raise AutocountServiceError(
                    f"This build has no working AutoCount API route for "
                    f"'{entity_type}' - it can only be synced from a database task."
                )
            if (
                source_impl == SOURCE_IMPL_AUTOCOUNT_READ
                and config.etl_status == ETL_STATUS_ACTIVE
            ):
                config.etl_status = ETL_STATUS_PAUSED
                config.next_incremental_at = None
                config.next_reconcile_at = None
            config.source_impl = source_impl
        if initial_lookback_days is not None:
            if not (MIN_LOOKBACK_DAYS <= initial_lookback_days <= MAX_LOOKBACK_DAYS):
                raise AutocountServiceError(
                    f"The initial lookback must be between {MIN_LOOKBACK_DAYS} and "
                    f"{MAX_LOOKBACK_DAYS} days."
                )
            config.initial_lookback_days = initial_lookback_days
        self.db.commit()

        return self._entity_state(tenant_id, company_id, entity_type)

    def refetch_entity(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> EntityState:
        """Re-open the first-run window: RESET the entity's watermark so the next
        sync fetches from scratch again (a full/windowed initial load rather than
        a delta from the last high-water mark).

        This is the explicit, deliberate act behind the "Re-fetch history" action
        (AC-15-30): once an entity has synced, its first-run window is spent and
        the lookback box is inert - the ONLY way to widen history again is to drop
        the watermark. Distinct from ``update_entity_config`` precisely so a
        window edit never silently re-fetches and a re-fetch is never mistaken for
        a config tweak.
        """
        self.get(tenant_id, company_id)  # tenant-scope guard before any write
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None:
            raise EntityConfigNotFound(
                f"'{entity_type}' is not configured for sync on this company."
            )
        mark = self.watermarks.get(tenant_id, company_id, entity_type)
        if mark is not None:
            self.watermarks.lock(mark)
            # Clear the delta position and the failure bookkeeping - the next run
            # starts clean. cursor_json (a mid-window resume point) goes too.
            mark.last_modified_at = None
            mark.last_success_at = None
            mark.cursor_json = repush_progress.carry(mark.cursor_json, None)
            mark.consecutive_failures = 0
            mark.last_error = None
        self.db.commit()
        return self._entity_state(tenant_id, company_id, entity_type)

    def _entity_state(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> EntityState:
        for state in self.entity_states(tenant_id, company_id):
            if state.entity_type == entity_type:
                return state
        raise EntityConfigNotFound(
            f"'{entity_type}' is not configured for sync on this company."
        )

    # ── connection resolution ────────────────────────────────────────────────

    def _connection(self, tenant_id: str, connection_id: str) -> Connection:
        """Tenant-scoped connection lookup. NEVER a bare ``get(id)`` - a stored
        id resolved unscoped is the polymorphic-target_id leak class. The query
        itself lives in the repository layer (Router → Service → Repository)."""
        conn = self.connections.get_for_provider(
            tenant_id, connection_id, PROVIDER_KEY
        )
        if conn is None:
            raise ConnectionNotFound("That AutoCount connection was not found.")
        return conn

    def _source_connection(self, tenant_id: str, connection_id: str) -> Connection:
        """The company's SOURCE connection - ``autocount`` OR ``sql_database``
        (plan sprint-5/01 AC-01-01). Tenant-scoped, one query; any other
        provider or another tenant's row is the SAME uniform 404 (never
        reveals which)."""
        conn = self.connections.get_for_providers(
            tenant_id, connection_id, SOURCE_PROVIDERS
        )
        if conn is None:
            raise ConnectionNotFound("That connection was not found.")
        return conn

    def source_kind_map(self, tenant_id: str, companies: List[AcCompany]) -> Dict[str, str]:
        """``{company_id: 'api'|'db'}`` for a PAGE of companies in ONE batched,
        tenant-scoped connection query (AC-01-07) - never one per row. A
        company whose connection is gone reads ``'api'``."""
        by_id = self.connections.get_many(
            tenant_id, [company.connection_id for company in companies]
        )
        return {
            company.id: source_kind(by_id.get(company.connection_id))
            for company in companies
        }

    def source_kind_for(self, tenant_id: str, company: AcCompany) -> str:
        """One company's kind (detail / guards) - tenant-scoped resolution of
        the stored connection id, ``'api'`` when it no longer resolves."""
        return self.source_kind_map(tenant_id, [company])[company.id]

    def _consumer_connection(self, tenant_id: str, connection_id: str) -> Connection:
        """Tenant- AND provider-scoped lookup of the outbound Sorento connection.

        Mirrors ``_connection`` exactly (never a bare ``get(id)`` - a stored
        connection id resolved unscoped is the polymorphic-target_id leak class),
        but pins ``provider='sorento'`` so a company can never be pointed at
        another provider's connection by id."""
        conn = self.connections.get_for_provider(
            tenant_id, connection_id, SORENTO_PROVIDER_KEY
        )
        if conn is None:
            raise ConnectionNotFound("That Sorento connection was not found.")
        return conn

    def sink_for_company(
        self, tenant_id: str, company: AcCompany, entity_type: str
    ) -> EntitySink:
        """Resolve the consumer sink a company delivers to, per entity.

        ``'logging'`` keeps the slice-1 no-op (a legitimate configured default,
        NOT a mock). ``'sorento'`` resolves the company's ``consumer`` connection,
        decrypts its ``apiKey`` (a wrong/rotated ``FERNET_KEY`` yields a CLEAN
        rejection via ``credentials``, never a 500) and builds a per-entity
        ``SorentoSink``. An unknown ``sink_impl`` is a LOUD error - a silent
        fallback to the logging sink would stop delivering to a real consumer
        without anyone noticing.
        """
        impl = company.sink_impl or SINK_IMPL_LOGGING
        if impl == SINK_IMPL_LOGGING:
            # Via the registry (not ``LoggingSink()`` directly) so the sink is
            # swappable the same way the Sorento sink is chosen - one seam.
            return sink_for(SINK_IMPL_LOGGING)
        if impl == SINK_IMPL_SORENTO:
            # S2 (sprint-5/08 review round 1, AC-08-33; generalised plan 13
            # AC-13-06) - every entity in ``CONTRACT_GATED_ENTITIES``
            # (``brand``, ``stock_balance``) is CONTRACT-GATED: whether
            # Sorento accepts it depends on the CONSUMER's own advertised
            # ``/external/contract`` (version >= its own required version
            # AND its own name in ``entities``), so the plain membership
            # check (``sorento_supports_entity(entity_type)``, no kwargs)
            # can never open for it - it needs a LIVE contract read.
            # ``CONTRACT_FIELD_ENTITIES`` read it too, below, for their
            # gated fields. Every other entity makes no network call here.
            gated = entity_type in CONTRACT_GATED_ENTITIES
            if not gated and not sorento_supports_entity(entity_type):
                # Sorento ingests masters only; a document entity (GRN, PO, …)
                # has no ingest endpoint yet. Route it to the logging sink so it
                # stages + logs cleanly instead of raising on a missing ingest
                # path - deliverability, an expected not-yet-built state, not a
                # misconfiguration. (The unknown-impl case below stays LOUD.)
                return sink_for(SINK_IMPL_LOGGING)
            if not company.sink_connection_id:
                raise AutocountServiceError(
                    "This company is set to push to Sorento but has no Sorento "
                    "connection configured. Choose a target connection first."
                )
            conn = self._consumer_connection(tenant_id, company.sink_connection_id)
            sink = sorento_sink_from_connection(
                conn.config_json or {},
                self.credentials(conn),  # clean InvalidToken reject, never 500
                entity_type=entity_type,
                # The per-COMPANY anchor (plan 22 Appendix A6), read off the
                # company and never off the connection: one Sorento connection
                # legitimately serves several AutoCount companies, so anchoring
                # on the connection would cross-post their masters into one
                # Sorento company. A blank one is passed through so SORENTO
                # answers the authoritative COMPANY_ANCHOR_REQUIRED.
                company_code=company.sorento_company_code,
                # sprint-5/14 section 11 (D26) - a branch ingest body carries
                # the top-level `book` the CRM requires on its 2.7 doors,
                # derived from the company's own HTTP source connection. Every
                # other entity's call (and body) stays byte-identical: the
                # kwarg is only passed for a branch.
                **self._book_kwargs(tenant_id, company, entity_type),
            )
            if gated:
                contract = sink.fetch_contract_detail()
                supported = sorento_supports_entity(
                    entity_type,
                    contract_version=(contract.version if contract else None),
                    contract_entities=(contract.entities if contract else None),
                )
                if not supported:
                    # AC-08-33/AC-13-06 - never a 422 from Sorento; a
                    # too-old or unreachable consumer falls back to the
                    # logging sink, exactly the "deliverability" story every
                    # other not-yet-built entity already gets. (Stock's OWN
                    # push-time refusal - never delivering through this
                    # fallback - lives in ``SyncService.auto_push``, D4.)
                    return sink_for(SINK_IMPL_LOGGING)
                # AC-CONSIGN-PULL - the probe just made decides the contract-
                # gated line columns too (consignment `TransferedQty` from
                # 2.9), so the payload never needs a second probe.
                sink.advertised_contract_version = contract.version if contract else None
            elif entity_type in CONTRACT_FIELD_ENTITIES:
                # SS-SO-CREATED-BY - unreadable is a failed run, never a push
                # with `created_by` / `branch_code` silently missing.
                contract = sink.read_contract_detail()
                if contract is None:
                    raise ContractVersionUnreadable(CONTRACT_VERSION_UNREADABLE_MESSAGE)
                sink.advertised_contract_version = contract.version
                sink.omit_line_notes = not settings.autocount_sink_line_notes
            if entity_type in LINKED_DOCUMENT_ENTITY_TYPES and not getattr(sink, "book", None):
                raise AutocountServiceError(LINKED_DOCUMENT_NO_BOOK_MESSAGE)
            return sink
        raise UnknownSinkImpl(
            f"Company '{company.database_name}' is configured with an unknown "
            f"push sink '{impl}'."
        )

    def _book_kwargs(
        self, tenant_id: str, company: AcCompany, entity_type: str
    ) -> Dict[str, Any]:
        """``{"book": <book>}`` for the ``branch`` entity, ``{}`` for every
        other entity (their sink construction and bodies are unchanged).

        The book is derived from the SAME place the branch ``source_ref`` gets
        it (``identity_scope``: the TASK's own HTTP connection), so the body's
        `book` and the refs the verdicts are matched by can never disagree -
        including a DB company whose Branch task reads an HTTP connection, and
        an http company whose branch task points at another book. Only a task
        that has no connection yet (never saved) falls back to the company's
        own open connection. FAIL CLOSED: no derivable book raises a named
        error instead of posting a body the CRM 422s for the whole batch."""
        if entity_type in LINKED_DOCUMENT_ENTITY_TYPES:
            # AC-CANCEL-PULL - the doc-feed-shaped linked documents carry the
            # SAME top-level `book` as this company's DO/GRN feeds (the book
            # their `source_ref` is filed under). An absent book is NOT
            # raised here: `sink_for_company` runs the contract gate first
            # (a consumer below 2.8 must answer CONTRACT_GATE), then fails
            # closed on the missing book (`_require_linked_book`).
            from ..http_source.book import linked_document_book

            book = linked_document_book(self.db, tenant_id, company)
            return {"book": book} if book else {}
        if entity_type != ENTITY_BRANCH:
            return {}
        config = self.configs.get(tenant_id, company.id, ENTITY_BRANCH)
        source_config = config.source_config if config is not None else None
        book = identity_scope(self.db, tenant_id, company, ENTITY_BRANCH, source_config)
        task_has_connection = bool(
            str((source_config or {}).get("connectionId") or "").strip()
        )
        if not book and not task_has_connection:
            conn = self.connections.get_for_provider(
                tenant_id, company.connection_id or "", PROVIDER_KEY
            )
            if conn is not None:
                book = derive_book(str((conn.config_json or {}).get("baseUrl") or "")) or ""
        if not book:
            raise AutocountServiceError(
                "The Branch task's AutoCount connection has no book (its base URL "
                "must end in a book such as /api/db1), so branches cannot be "
                "delivered to Sorento."
            )
        return {"book": book}

    def has_delivery_order_book(self, tenant_id: str, company: AcCompany) -> bool:
        """Plan 32 - whether the company's Delivery Orders feed has a book
        (the one a billing line's DO hop links under, `billing_link_book`)."""
        return bool(billing_link_book(self.db, tenant_id, company, ENTITY_INVOICE))

    def has_doc_feed_book(self, tenant_id: str, company: AcCompany) -> bool:
        """AC-CANCEL-PULL - whether the company has a doc-feed book for its
        linked documents (``document_prerequisites``' warning)."""
        from ..http_source.book import linked_document_book

        return bool(linked_document_book(self.db, tenant_id, company))

    def brand_contract_gate(
        self, tenant_id: str, company: AcCompany
    ) -> Optional[Dict[str, Any]]:
        """The Review & Activate banner's source of truth for a `brand` task
        (sprint-5/08, AC-08-33/AC-08-20 S5) - the SAME live
        ``fetch_contract_detail`` -> ``sorento_supports_entity`` probe
        ``sink_for_company``'s brand branch already runs at push time, read
        here for the READ path so the banner is there the moment the tab
        opens rather than only after the operator clicks Preview/Run.

        ``None`` = nothing to warn about (the company doesn't push to
        Sorento at all, or Sorento already accepts brands) - the caller adds
        no banner. Otherwise ``{"version": <float|None>, "requiredVersion":
        BRAND_REQUIRED_CONTRACT_VERSION}`` - ``version`` is ``None`` only
        when the consumer could not be reached (advisory, never raised).
        """
        if company.sink_impl != SINK_IMPL_SORENTO or not company.sink_connection_id:
            return None
        # SF-1 - memoised per service instance/request: a request that reads
        # this company's gate more than once (e.g. a save followed by the
        # view it returns) must probe the consumer at most once.
        cache_key = (tenant_id, company.id)
        if cache_key in self._brand_contract_gate_cache:
            return self._brand_contract_gate_cache[cache_key]
        result: Optional[Dict[str, Any]]
        try:
            conn = self._consumer_connection(tenant_id, company.sink_connection_id)
            sink = sorento_sink_from_connection(
                conn.config_json or {},
                self.credentials(conn),
                entity_type=ENTITY_BRAND,
                company_code=company.sorento_company_code,
                # SF-1 - the READ-path probe's OWN short budget, never the
                # 300s push timeout (`app/config.py:360`): this sink is
                # never used to push anything.
                timeout=BRAND_CONTRACT_GATE_PROBE_TIMEOUT_SECONDS,
            )
            contract = sink.fetch_contract_detail()
        except Exception:  # noqa: BLE001 - advisory only, never blocks the read
            result = None
        else:
            supported = sorento_supports_entity(
                ENTITY_BRAND,
                contract_version=(contract.version if contract else None),
                contract_entities=(contract.entities if contract else None),
            )
            result = (
                None
                if supported
                else {
                    "version": contract.version if contract else None,
                    "requiredVersion": BRAND_REQUIRED_CONTRACT_VERSION,
                }
            )
        self._brand_contract_gate_cache[cache_key] = result
        return result

    # sprint-5/10 (AC-10-69) - the entities a task view's own generic
    # ``contractGate`` probes, and the version each needs. ``brand``'s own
    # ``brand_contract_gate`` above is UNCHANGED (a regression-control test
    # pins it byte-identical) - this dict/method is the NEW generalisation
    # AC-10-69 itself names ("built by generalising the brand gate, not
    # beside it"), used for every OTHER contract-gated entity.
    _CONTRACT_GATE_REQUIRED_VERSIONS: Dict[str, float] = {
        ENTITY_BRAND: BRAND_REQUIRED_CONTRACT_VERSION,
        ENTITY_PRODUCT: PRODUCT_CODE_WINS_CONTRACT_VERSION,
        # sprint-5/14 section 11 (D26) - branch rides the 2.7 door.
        ENTITY_BRANCH: DOC_FEED_CONTRACT_VERSION,
        # AC-CANCEL-PULL - the four linked documents ride the 2.8 doors.
        **{
            entity_type: LINKED_DOCUMENTS_CONTRACT_VERSION
            for entity_type in LINKED_DOCUMENT_ENTITY_TYPES
        },
        # Plan 32 - billing documents (2.6) and the AR snapshot (2.10).
        **{
            entity_type: BILLING_DOCUMENTS_CONTRACT_VERSION
            for entity_type in BILLING_DOCUMENT_ENTITY_TYPES
        },
        ENTITY_AR_OUTSTANDING: AR_OUTSTANDING_CONTRACT_VERSION,
        # SS-AR-KNOCKOFFS (2.17).
        ENTITY_AR_KNOCKOFFS: AR_KNOCKOFFS_CONTRACT_VERSION,
        # AR-DOCS-FEED-SS (2.26).
        ENTITY_AR_DOCUMENTS: AR_DOCUMENTS_CONTRACT_VERSION,
        # SS-GL-JOURNALS (2.19).
        ENTITY_GL_JOURNAL_LINES: GL_JOURNAL_LINES_CONTRACT_VERSION,
        # GL-ACCOUNTS-SS (2.20).
        ENTITY_GL_ACCOUNTS: GL_ACCOUNTS_CONTRACT_VERSION,
        # Plan 37 - item classes (2.11).
        ENTITY_ITEM_CLASS: ITEM_CLASSES_CONTRACT_VERSION,
        # Plan 60 - payment terms (2.14).
        ENTITY_PAYMENT_TERM: PAYMENT_TERMS_CONTRACT_VERSION,
        # AUTOCOUNT-USERS-SS.
        ENTITY_USER: EXTERNAL_USERS_CONTRACT_VERSION,
    }

    def contract_gate(
        self, tenant_id: str, company: AcCompany, entity_type: str
    ) -> Optional[Dict[str, Any]]:
        """The generic Review & Activate banner's source of truth
        (AC-10-69). ``None`` = nothing to warn about for THIS entity.
        Otherwise ``{"entity", "version": <float|None>, "requiredVersion"}``.

        Unlike ``brand_contract_gate``, a `product` company with NO Sorento
        sink connection at all still answers a banner (``version: None``) -
        "the gateway genuinely cannot see the consumer's contract" is itself
        the thing worth surfacing for an entity whose PUSH-mode activation
        this gate can refuse (AC-10-69's own third bullet); `brand` keeps
        its existing "nothing to warn about" `None` in that case (no push
        refusal exists for it, so a banner with no consumer to name would
        be noise).
        """
        required = self._CONTRACT_GATE_REQUIRED_VERSIONS.get(entity_type)
        if required is None:
            return None
        no_sorento_connection = (
            company.sink_impl != SINK_IMPL_SORENTO or not company.sink_connection_id
        )
        if no_sorento_connection:
            if entity_type == ENTITY_PRODUCT:
                return {"entity": entity_type, "version": None, "requiredVersion": required}
            return None
        cache_key = (tenant_id, company.id, entity_type)
        if cache_key in self._contract_gate_cache:
            return self._contract_gate_cache[cache_key]
        result: Optional[Dict[str, Any]]
        try:
            conn = self._consumer_connection(tenant_id, company.sink_connection_id)
            sink = sorento_sink_from_connection(
                conn.config_json or {},
                self.credentials(conn),
                entity_type=entity_type,
                company_code=company.sorento_company_code,
                # The READ-path probe's OWN short budget, never the push
                # timeout (same reasoning as ``brand_contract_gate``).
                timeout=BRAND_CONTRACT_GATE_PROBE_TIMEOUT_SECONDS,
            )
            contract = sink.fetch_contract_detail()
        except Exception:  # noqa: BLE001 - advisory only, never blocks the read
            result = None
        else:
            version = contract.version if contract else None
            new_enough = version is not None and version >= required
            # The same answer the push gets (F985): a gated entity must also be
            # listed by the consumer, whatever its version.
            listed = entity_type not in CONTRACT_GATED_ENTITIES or sorento_supports_entity(
                entity_type,
                contract_version=version,
                contract_entities=contract.entities if contract else None,
            )
            if new_enough and listed:
                result = None
            else:
                result = {"entity": entity_type, "version": version, "requiredVersion": required}
                if new_enough:
                    result["reason"] = "not_accepted"
        self._contract_gate_cache[cache_key] = result
        return result

    def product_delete_codes_gate(self, tenant_id: str, company: AcCompany) -> bool:
        """sprint-5/10 (AC-10-72) - whether the consumer's contract CONFIRMS
        ``>= PRODUCT_CODE_WINS_CONTRACT_VERSION``, for deciding whether a
        product delete batch may carry ``codes``. Deliberately conservative
        and NOT the same convention as ``contract_gate`` above: no Sorento
        connection, a probe failure, or an unconfirmed/below version ALL
        answer ``False`` - ``codes`` is optional on the wire (contract 2.4),
        so omitting it is always safe, guessing it is not. Uses the SAME
        injectable transport seam ``contract_gate``/``brand_contract_gate``
        do (``sorento_sink_from_connection``, module-level so a test can
        monkeypatch it), never a second probe mechanism.
        """
        if company.sink_impl != SINK_IMPL_SORENTO or not company.sink_connection_id:
            return False
        try:
            conn = self._consumer_connection(tenant_id, company.sink_connection_id)
            sink = sorento_sink_from_connection(
                conn.config_json or {},
                self.credentials(conn),
                entity_type=ENTITY_PRODUCT,
                company_code=company.sorento_company_code,
                timeout=BRAND_CONTRACT_GATE_PROBE_TIMEOUT_SECONDS,
            )
            contract = sink.fetch_contract_detail()
        except Exception:  # noqa: BLE001 - conservative: unprovable = False
            return False
        version = contract.version if contract else None
        return version is not None and version >= PRODUCT_CODE_WINS_CONTRACT_VERSION

    def _contract_refusal(
        self,
        tenant_id: str,
        company: AcCompany,
        *,
        required_version: float,
        entity_name: str,
        cache: Dict[Tuple[str, ...], Optional[Dict[str, Any]]],
        cache_key: Tuple[str, ...],
    ) -> Optional[Dict[str, Any]]:
        """sprint-5/14 (D4) - the refusal gate ``stock_push_gate_error``
        (sprint-5/10 S5b, AC-10-15) already established, generalised so
        ``doc_feed_gate_error`` below can share it byte-for-byte rather than
        cloning the three-way probe/config-fault/version-or-membership
        branch a second time. UNLIKE ``contract_gate`` above (a BANNER: an
        unreachable consumer answers "nothing to warn about" for a
        non-product entity), this is a REFUSAL: an ABSENT Sorento
        connection, a config/credentials fault, or an unreachable/malformed
        probe all refuse, exactly like a too-low version or a missing
        entity name - "never guess a contract we cannot see". ``None`` =
        allowed; otherwise ``{"version": <float|None>, "requiredVersion":
        required_version, "reason"?: "config_error"}``.

        The probe sink is constructed with ``entity_type=ENTITY_PRODUCT``
        (any ``_ENTITY_PATH`` member does) purely because
        ``fetch_contract_detail`` reads ``GET /external/contract``
        unconditionally, never the entity's own ingest path.

        Memoised in the CALLER's own cache dict, keyed on
        ``(tenant_id, company.id)`` per SERVICE INSTANCE (N4, review round
        5) - a request that reads a gate more than once never re-probes the
        network twice. The BUILD phase (resolving the consumer connection,
        decrypting its credentials) and the PROBE phase (the actual network
        call) are caught SEPARATELY: a config/credentials fault
        (``AutocountServiceError``) is never the SAME refusal as an old or
        unreachable contract - conflating the two would tell an operator
        with a perfectly fine, merely-outdated Sorento contract to go fix
        their connection instead, so the config-fault branch carries
        ``"reason": "config_error"`` for the caller's message to key off.
        """
        if cache_key in cache:
            return cache[cache_key]
        status_, contract = self._probe_contract(tenant_id, company)
        result: Optional[Dict[str, Any]]
        if status_ == "config_error":
            result = {
                "version": None, "requiredVersion": required_version,
                "reason": "config_error",
            }
        elif status_ != "ok" or contract is None:
            # ``no_sink`` (no Sorento connection at all) or ``unreachable``/
            # malformed - "never guess a contract we cannot see".
            result = {"version": None, "requiredVersion": required_version}
        else:
            version = contract.version
            entities = contract.entities
            supported = (
                version is not None
                and version >= required_version
                and entity_name in entities
            )
            result = (
                None if supported
                else {"version": version, "requiredVersion": required_version}
            )
        cache[cache_key] = result
        return result

    def _probe_contract(
        self, tenant_id: str, company: AcCompany,
    ) -> Tuple[str, Optional["SorentoContractInfo"]]:
        """S5 (review round 1) - the ONE real network probe per (tenant,
        company) per SERVICE INSTANCE, memoised SEPARATELY from
        ``_contract_refusal``'s own per-entity verdict cache: a company's
        doc-feed view asks this gate once per feed (3x), and every one of
        those calls means the SAME consumer connection answering the SAME
        ``GET /external/contract`` - without this, each feed re-hit the
        network. Returns ``("no_sink" | "config_error" | "unreachable" |
        "ok", contract-or-None)``. The BUILD phase (resolving the consumer
        connection, decrypting its credentials) and the PROBE phase (the
        actual network call) are still caught SEPARATELY (a config/
        credentials fault is never the SAME refusal reason as an old or
        unreachable contract - unchanged from before this cache existed).
        """
        cache_key = (tenant_id, company.id)
        if cache_key in self._contract_probe_cache:
            return self._contract_probe_cache[cache_key]
        result: Tuple[str, Optional["SorentoContractInfo"]]
        if company.sink_impl != SINK_IMPL_SORENTO or not company.sink_connection_id:
            result = ("no_sink", None)
            self._contract_probe_cache[cache_key] = result
            return result
        try:
            conn = self._consumer_connection(tenant_id, company.sink_connection_id)
            sink = sorento_sink_from_connection(
                conn.config_json or {},
                self.credentials(conn),
                entity_type=ENTITY_PRODUCT,
                company_code=company.sorento_company_code,
                timeout=BRAND_CONTRACT_GATE_PROBE_TIMEOUT_SECONDS,
            )
        except AutocountServiceError:
            result = ("config_error", None)
            self._contract_probe_cache[cache_key] = result
            return result
        try:
            contract = sink.fetch_contract_detail()
        except Exception:  # noqa: BLE001 - the PROBE itself, unprovable = refused
            result = ("unreachable", None)
            self._contract_probe_cache[cache_key] = result
            return result
        result = ("ok", contract)
        self._contract_probe_cache[cache_key] = result
        return result

    def stock_push_gate_error(
        self, tenant_id: str, company: AcCompany
    ) -> Optional[Dict[str, Any]]:
        """sprint-5/10 S5b (AC-10-15) - whether ``stock_balance``'s
        ``delivery_mode`` may switch to ``push``. Behaviour byte-identical
        to before the sprint-5/14 ``_contract_refusal`` extraction (D4) -
        this test suite's own regression control pins it."""
        return self._contract_refusal(
            tenant_id, company,
            required_version=STOCK_BALANCES_CONTRACT_VERSION,
            entity_name="stock_balances",
            cache=self._stock_push_gate_cache,
            cache_key=(tenant_id, company.id),
        )

    def doc_feed_gate_error(
        self, tenant_id: str, company: AcCompany, feed: str
    ) -> Optional[Dict[str, Any]]:
        """sprint-5/14 (D4) - whether a doc feed's mode may switch to
        ``dry_run``/``push``: contract >= 2.7 AND the feed's own door name
        (the feed key itself) advertised in ``GET /external/contract``'s
        ``entities``. A blank ``sorento_company_code`` is its OWN
        config-fault branch here (unlike the stock gate, which has no
        anchor-code concept to check) - without it every single push call
        would answer ``COMPANY_ANCHOR_REQUIRED``, so accepting the save
        would store a configuration guaranteed to fail at run time
        (foolproof-UI: never let the UI reach a certain runtime error).
        """
        # Plan 72 - each feed's own floor (project registrations: 2.15).
        required = doc_feed_contract_version(feed)
        if company.sink_impl != SINK_IMPL_SORENTO or not company.sink_connection_id:
            return {"version": None, "requiredVersion": required}
        if not (company.sorento_company_code or "").strip():
            return {
                "version": None, "requiredVersion": required,
                "reason": "config_error",
            }
        return self._contract_refusal(
            tenant_id, company,
            required_version=required,
            entity_name=feed,
            cache=self._doc_feed_gate_cache,
            cache_key=(tenant_id, company.id, feed),
        )

    def set_line_notes_connection(
        self, tenant_id: str, company_id: str, connection_id: Optional[str]
    ) -> AcCompany:
        """Plan 74: set (or clear with None) the company's line notes connection: a ``sql_database`` connection
        resolved WITH the tenant (never a bare id). Anything else changes nothing."""
        company = self.get(tenant_id, company_id)  # tenant-scope guard
        if connection_id is None:
            company.line_notes_connection_id = None
        else:
            conn = self.connections.get_for_provider(tenant_id, connection_id, SQL_DATABASE_PROVIDER_KEY)
            if conn is None:
                raise LineNotesConnectionInvalid("Choose a database connection of this tenant.")
            company.line_notes_connection_id = conn.id
        self.db.commit()
        self.db.refresh(company)
        return company

    def set_sink_target(
        self,
        tenant_id: str,
        company_id: str,
        *,
        sink_impl: str,
        sink_connection_id: Optional[str] = None,
        sorento_company_code: Optional[str] = None,
    ) -> AcCompany:
        """Point a company at a push target (plan 14 hop 2 - the operator wiring).

        Validates the impl against the known set and, for ``'sorento'``, that the
        connection exists and is genuinely a Sorento ``consumer`` connection for
        THIS tenant (tenant- and provider-scoped, never a bare id). Switching to
        ``'logging'`` clears the now-stale push connection id so a later switch
        back can't resurrect a wrong target.

        ``sorento_company_code`` (plan 22 Appendix A6) is REQUIRED with the
        Sorento sink and is a per-field 422 when blank: without it every single
        push call answers ``COMPANY_ANCHOR_REQUIRED``, so accepting the save
        would store a configuration that is guaranteed to fail (the
        foolproof-UI line - never let the UI be configured into a certain
        runtime error).

        Sprint-5/10 S6 (live-replay Finding 0) - a switch to ``'logging'``
        PRESERVES ``sorento_company_code``: the code is the company's public
        PULL identity (``EtlService.set_delivery_mode``'s pull gate, the
        public gateway's ``CompanyRepository.find_by_sorento_company_code``
        resolution both key off it), not a push-sink artifact. Clearing it
        here made a `logging`-sink company permanently unable to enable pull
        at all - not the "banner only, never blocked" behaviour the product
        contract gate already promises for a company with no live Sorento
        connection. The push-target fields (``sink_connection_id``) are the
        only ones a sink switch legitimately owns.
        """
        company = self.get(tenant_id, company_id)  # tenant-scope guard
        # plan 13 review round 2 (S3 fix) - captured BEFORE mutation: the
        # sink-switch invalidation below fires only on a GENUINE change.
        previous_sink_impl = company.sink_impl
        previous_sink_connection_id = company.sink_connection_id
        # plan 13 round-2 review fixes (F2) - normalized (stripped, upper-
        # cased) so a save that only touches case/whitespace never reads as
        # a "changed" code; a genuine code change (same connection, a
        # different downstream Sorento company) still must invalidate.
        previous_sorento_company_code = (
            company.sorento_company_code or ""
        ).strip().upper()
        if sink_impl == SINK_IMPL_LOGGING:
            company.sink_impl = SINK_IMPL_LOGGING
            company.sink_connection_id = None
        elif sink_impl == SINK_IMPL_SORENTO:
            code = (sorento_company_code or "").strip()
            if not sink_connection_id:
                raise AutocountServiceError(
                    "Choose a Sorento connection to push to."
                )
            if not code:
                raise SinkTargetValidationError(
                    {
                        "sorentoCompanyCode": (
                            "Enter the Sorento company code this company "
                            "delivers into."
                        )
                    }
                )
            # Proves the connection exists AND is a Sorento consumer for this
            # tenant - 404 otherwise, never a silently-stored dangling id.
            self._consumer_connection(tenant_id, sink_connection_id)
            company.sink_impl = SINK_IMPL_SORENTO
            company.sink_connection_id = sink_connection_id
            company.sorento_company_code = code
        else:
            raise AutocountServiceError(
                f"Unknown push target '{sink_impl}'. Choose 'logging' or 'sorento'."
            )
        #     !!  A SINK SWITCH MUST NEVER SILENTLY STRAND RECORDS.  !!
        # (plan 13 review round 2, S3 fix.) An `autocount_http` task's own
        # `ac_row_hash` population is a diff baseline against whatever the
        # OLD target already received (D6, changed-only staging) - a
        # record unchanged since then would never restage for the NEW
        # target, which has no idea it exists. Invalidating (the SAME
        # mechanism Re-push uses, `RowHashRepository.invalidate_all` -
        # never a delete: every ref stays KNOWN, so a genuine delete is
        # still correctly derived) every `autocount_http` task's hashes on
        # a genuine `sink_impl`/`sink_connection_id` change forces the
        # next run to re-offer everything to the new target. A brand task
        # still below contract 2.3 keeps its existing logging fallback
        # (plan-08 behaviour, out of scope here) - a LATER contract
        # upgrade is not auto-detected by this method at all (no sink
        # field changed); the runbook step below covers it.
        #
        # plan 13 round-2 review fixes (F2) - a changed `sorento_company_
        # code` ALSO counts as a sink-target change, not only `sink_impl`/
        # `sink_connection_id`: the same connection can host more than one
        # downstream Sorento company, so re-pointing the code alone sends
        # every subsequent push to a DIFFERENT company with no idea what
        # the old one already received - the exact stranding this guard
        # exists to prevent. Compared normalized (stripped, upper-cased)
        # so it never fires on the trivial case/whitespace variants.
        current_sorento_company_code = (
            company.sorento_company_code or ""
        ).strip().upper()
        sink_target_changed = (
            company.sink_impl != previous_sink_impl
            or company.sink_connection_id != previous_sink_connection_id
            or current_sorento_company_code != previous_sorento_company_code
        )
        if sink_target_changed:
            now = datetime.now(timezone.utc)
            stamp = f"repush:{now.isoformat()}"
            hashes_repo = RowHashRepository(self.db)
            for task in self.configs.list_for_company(tenant_id, company_id):
                # An open API task, and a database task without a change column,
                # stores only what changed: its hashes are reset so that the
                # new target gets every record.
                sends_all_again = (
                    task.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP or task.reads_whole_table
                )
                mark = self.watermarks.get(tenant_id, company_id, task.entity_type)
                if mark is not None:
                    if sends_all_again and task.delivery_mode != DELIVERY_MODE_PULL:
                        # A push task that has run sends everything again, so
                        # its page says so - and an earlier "all sent", which
                        # was about the old target, goes.
                        mark.cursor_json = repush_progress.start(mark.cursor_json, now=now)
                    elif task.source_impl == SOURCE_IMPL_SQL_DB:
                        # Nothing is sent again here, so an "all sent" about
                        # the old target has to go.
                        mark.cursor_json = repush_progress.forget(mark.cursor_json)
                if sends_all_again:
                    self.db.flush()  # before the hashes, as a run locks them
                    hashes_repo.invalidate_all(
                        tenant_id, company_id, task.entity_type, stamp=stamp
                    )
        self.db.commit()
        self.db.refresh(company)
        return company

    def update_database_name(
        self, tenant_id: str, company_id: str, database_name: str
    ) -> AcCompany:
        """Rename the source database a company reads from - locked once the
        company has minted state under its CURRENT name (plan 22 S4 review
        B1.d).

        Company identity IS ``database_name`` (module docstring) and every
        master's ``source_ref`` is qualified with it (AC-14-10). A company
        already carrying reconcile state (an ``ac_row_hash`` row) or a
        delivered record (a ``PUSHED`` staged row) has real refs living under
        that qualifier; renaming out from under them mints a DIFFERENT ref
        namespace on the very next run - the sink sees brand-new refs (a
        duplicate "created" wave) and reconcile, finding the OLD refs
        vanished, stages them as deletes. That is exactly the live-verify
        incident this guard closes - a fresh company (no state yet) stays
        freely editable, e.g. to fix a typo before the first sync ever runs.
        """
        company = self.get(tenant_id, company_id)  # tenant-scope guard
        new_name = (database_name or "").strip()
        if not new_name:
            raise AutocountServiceError("Enter a database name.")
        if new_name == company.database_name:
            return company
        if self.companies.has_ref_namespace_state(tenant_id, company_id):
            raise AutocountServiceError(
                f"'{company.database_name}' cannot be renamed - it already has "
                "synced state under this name. Every ref this company has "
                f"staged or pushed is qualified '{company.database_name}:<key>'; "
                "renaming would mint a different namespace on the next run, "
                "causing duplicate creates and reconcile deletes downstream. "
                "Connect a fresh company instead."
            )
        if self.companies.get_by_database_name(tenant_id, new_name) is not None:
            raise AutocountServiceError(
                f"Company '{new_name}' is already connected. Each AutoCount "
                "company can only be registered once per tenant."
            )
        company.database_name = new_name
        self.db.commit()
        self.db.refresh(company)
        return company

    def credentials(
        self, connection: Connection, *, reenter: str = "the AppId and password"
    ) -> Dict[str, Any]:
        """Decrypt a connection's credentials. A wrong/rotated ``FERNET_KEY``
        yields a CLEAN rejection, never a 500 - and the message never echoes any
        ciphertext. ``reenter`` names what the operator must re-enter (a SQL
        connection holds a database password, not an AppId)."""
        if not connection.credentials_json:
            return {}
        try:
            return decrypt_secret(connection.credentials_json)
        except InvalidToken as exc:
            raise AutocountServiceError(
                "This connection's stored credentials can no longer be decrypted. "
                f"Re-enter {reenter}."
            ) from exc

    def client_for(
        self, tenant_id: str, company: AcCompany, *, transport: Any = None
    ) -> AutoCountClient:
        """The vendor SESSION-AUTH HTTP client for a basic-auth API company.
        A DB company has no vendor API at all, and an OPEN (no-auth) company
        has no session to log in to (AC-08-08) - both are refused by NAME
        (``CompanyNotApiBacked``, AC-01-08) before the provider-pinned
        lookup below could misreport either as a missing connection."""
        if self.source_kind_for(tenant_id, company) != SOURCE_KIND_API:
            raise CompanyNotApiBacked()
        conn = self._connection(tenant_id, company.connection_id)
        return client_from_connection(
            conn.config_json or {}, self.credentials(conn), transport=transport
        )

    # ── create (discovery) ───────────────────────────────────────────────────

    def create(
        self,
        tenant_id: str,
        connection_id: str,
        *,
        name: str = "",
        ref_prefix: Optional[str] = None,
        transport: Any = None,
    ) -> AcCompany:
        """Register a company from its connection, branching on the
        connection's PROVIDER and auth mode (plan sprint-5/01 AC-01-01,
        sprint-5/08 AC-08-06): ``sql_database`` derives it from the
        connection itself (``create_from_sql_connection``); an OPEN
        (no-auth) ``autocount`` connection reaches the reference-prefix
        onboarding path (``create_from_open_connection``, AC-08-06) and
        NEVER attempts a vendor login; a ``basic`` ``autocount`` connection
        keeps signing in and discovering the company
        (``create_from_connection``, unchanged). ``ref_prefix`` is only ever
        valid on the open path - given for any other kind it is a 422
        "not applicable" (AC-08-07) rather than silently ignored. One
        tenant-scoped resolution; any other provider / another tenant's row
        = the uniform 404."""
        conn = self._source_connection(tenant_id, connection_id)
        if conn.provider == SQL_DATABASE_PROVIDER_KEY:
            if ref_prefix is not None:
                raise ConnectionValidationError(
                    "A reference prefix only applies to a no-auth API "
                    "connection.",
                    field="refPrefix",
                )
            return self.create_from_sql_connection(tenant_id, conn, name=name)
        if is_open_connection(conn):
            return self.create_from_open_connection(
                tenant_id, conn, name=name, ref_prefix=ref_prefix or "",
                transport=transport,
            )
        if ref_prefix is not None:
            raise ConnectionValidationError(
                "A reference prefix only applies to a no-auth API connection.",
                field="refPrefix",
            )
        return self.create_from_connection(
            tenant_id, connection_id, name=name, transport=transport
        )

    def create_from_sql_connection(
        self, tenant_id: str, conn: Connection, *, name: str = ""
    ) -> AcCompany:
        """A DB company (AC-01-02..06): identity = the connection's
        ``config.database`` (trimmed), VERIFIED by the dialect's live
        current-database probe; ``company_name`` best-effort off
        ``dbo.Profile``; NO API-shaped seeds (every entity is born later as a
        ``sql_db`` task); the same ``discover company`` activity channel.

        Order matters: (1) the connection may hold ONE company; (2) one
        company per database across BOTH kinds - checked before the probe so
        a duplicate never pays a network round-trip; (3) the probe - a
        mismatch or a connect failure is a 422 on ``connectionId`` and
        creates NOTHING; (4) the profile read never fails the create.
        """
        existing_for_conn = self.companies.get_by_connection(tenant_id, conn.id)
        if existing_for_conn is not None:
            raise CompanyAlreadyExists(
                self._already_connected_message(existing_for_conn)
            )

        config = conn.config_json or {}
        database_name = str(config.get("database") or "").strip()
        if not database_name:
            raise ConnectionValidationError(
                "This connection has no database name. Edit the connection first."
            )

        holder = self.companies.get_by_database_name(tenant_id, database_name)
        if holder is not None:
            raise CompanyAlreadyExists(self._already_connected_message(holder))

        credentials = self.credentials(conn, reenter="the database password")
        try:
            probed = probe_current_database(conn.id, config, credentials)
        except SqlProbeFailed as exc:
            self._record_sql_discovery_error(tenant_id, conn.id, exc.message)
            raise ConnectionValidationError(exc.message) from exc
        if probed != database_name:
            message = (
                f"This login lands on '{probed}', but the connection names "
                f"'{database_name}'."
            )
            self._record_sql_discovery_error(tenant_id, conn.id, message)
            raise ConnectionValidationError(message)

        company_name = read_profile_name(conn.id, config, credentials)

        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation="discover company",
            status=ACTIVITY_SUCCESS,
            trace_id=f"acdiscover-{uuid.uuid4()}",
            external_ref=database_name,
            response={
                "databaseName": database_name,
                "companyName": company_name,
                "source": SQL_DATABASE_PROVIDER_KEY,
            },
        )

        company = self.companies.add(
            AcCompany(
                tenant_id=tenant_id,
                connection_id=conn.id,
                database_name=database_name,
                company_name=company_name,
                name=(name or company_name or database_name).strip(),
                is_active=True,
            )
        )
        # Deliberately NO ``seed_company_defaults`` (D13): its rows are the
        # vendor-API shape (``autocount_read`` + vendor-path mappings) and a
        # DB company has no API - the task editor births each entity.
        self.db.commit()
        return company

    @staticmethod
    def _already_connected_message(holder: AcCompany) -> str:
        return (
            f"'{holder.database_name}' is already connected as company "
            f"'{holder.name or holder.database_name}'."
        )

    def _record_sql_discovery_error(
        self, tenant_id: str, connection_id: str, message: str
    ) -> None:
        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation="discover company",
            status=ACTIVITY_ERROR,
            trace_id=f"acdiscover-{uuid.uuid4()}",
            external_ref=connection_id,
            error_message=message,
            request={"source": SQL_DATABASE_PROVIDER_KEY},
        )

    @staticmethod
    def _normalize_ref_prefix(ref_prefix: str) -> str:
        """Trim + upper-case + validate an operator-typed reference prefix
        (AC-08-07): ``^[A-Z0-9_]{2,32}$``. Raised as a per-field 422 on
        ``refPrefix``, never ``connectionId`` - the operator is looking at
        the prefix field when this fails."""
        prefix = (ref_prefix or "").strip().upper()
        if not prefix:
            raise ConnectionValidationError(
                "Enter a reference prefix.", field="refPrefix"
            )
        if not REF_PREFIX_PATTERN.match(prefix):
            raise ConnectionValidationError(
                "The reference prefix must be 2-32 characters: letters, "
                "numbers and underscores only.",
                field="refPrefix",
            )
        return prefix

    @staticmethod
    def _read_auth(conn: Connection) -> Dict[str, str]:
        """The key headers a read of this connection carries (none without a key)."""
        try:
            return auth_read_headers(conn)
        except AuthConfigInvalid:
            raise OpenProbeError(AUTH_INVALID_MESSAGE) from None

    def create_from_open_connection(
        self,
        tenant_id: str,
        conn: Connection,
        *,
        name: str = "",
        ref_prefix: str,
        transport: Any = None,
    ) -> AcCompany:
        """Register an OPEN (no-auth) company (AC-08-06/07).

        There is no login here at all - a no-auth connection has nothing to
        sign in to (D16's "never ask for something we cannot use" extends to
        "never attempt a step that does not exist"). Instead: (1) one
        primary company per connection, unchanged; (2) a reachability probe
        (``GET {baseUrl}/location``) - a connect failure or a non-array body
        is a 422 on ``connectionId`` and creates NOTHING; (3) the operator-
        typed reference prefix becomes ``database_name`` - the column every
        ref minter reads (``mapping.company_qualified_identity``), unique
        per tenant through the existing ``ac_company`` constraint. Mirrors
        ``create_from_sql_connection`` (D13): NO ``seed_company_defaults`` -
        an open company has no vendor-API-shaped entities to seed; every
        HTTP task is born later from the entities list.
        """
        existing_for_conn = self.companies.get_by_connection(tenant_id, conn.id)
        if existing_for_conn is not None:
            raise CompanyAlreadyExists(
                self._already_connected_message(existing_for_conn)
            )

        prefix = self._normalize_ref_prefix(ref_prefix)

        holder = self.companies.get_by_database_name(tenant_id, prefix)
        if holder is not None:
            raise CompanyAlreadyExists(
                f"'{prefix}' is already connected as company "
                f"'{holder.name or holder.database_name}'."
            )

        config = conn.config_json or {}
        base_url = str(config.get("baseUrl") or "").strip()
        trace_id = f"acdiscover-{uuid.uuid4()}"
        try:
            rows = probe_open_connection(
                base_url, transport=transport, headers=self._read_auth(conn)
            )
        except OpenProbeError as exc:
            record_activity(
                self.db,
                tenant_id=tenant_id,
                operation="discover company",
                status=ACTIVITY_ERROR,
                trace_id=trace_id,
                external_ref=conn.id,
                error_message=exc.message,
                request={"source": SOURCE_IMPL_AUTOCOUNT_HTTP},
            )
            raise ConnectionValidationError(exc.message) from exc

        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation="discover company",
            status=ACTIVITY_SUCCESS,
            trace_id=trace_id,
            external_ref=prefix,
            response={
                "databaseName": prefix,
                "companyName": (name or prefix).strip(),
                "source": SOURCE_IMPL_AUTOCOUNT_HTTP,
                "rowCount": len(rows),
            },
        )

        # S13 (sprint-5/08 review round 1, AC-08-07) - the ``get_by_database_
        # name`` pre-check above closes the common race window, but two
        # concurrent creates for the SAME prefix can still both pass it and
        # both reach this ``add()``; only the DB's own unique constraint
        # (``uq_ac_company_tenant_db``) catches that. Mirrors the house
        # pattern (``AuthService.create_user``'s ``IntegrityError`` ->
        # ``EmailAlreadyExists``) - a clean 409 naming the holder, never a
        # raw 500.
        try:
            company = self.companies.add(
                AcCompany(
                    tenant_id=tenant_id,
                    connection_id=conn.id,
                    database_name=prefix,
                    company_name=(name or prefix).strip(),
                    name=(name or prefix).strip(),
                    is_active=True,
                )
            )
            # Deliberately NO ``seed_company_defaults`` (D13) - see the docstring.
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            holder = self.companies.get_by_database_name(tenant_id, prefix)
            holder_name = holder.name or holder.database_name if holder else prefix
            raise CompanyAlreadyExists(
                f"'{prefix}' is already connected as company '{holder_name}'."
            ) from exc
        return company

    def create_from_connection(
        self,
        tenant_id: str,
        connection_id: str,
        *,
        name: str = "",
        transport: Any = None,
    ) -> AcCompany:
        """Sign in, DISCOVER the company, and register it.

        The sign-in is not ceremony: it is the only way to learn which company
        an ``AppId`` selects. Registering without it would let an operator
        create two rows for one company, each with its own watermark - which
        would double-deliver every document.
        """
        conn = self._connection(tenant_id, connection_id)

        existing_for_conn = self.companies.get_by_connection(tenant_id, connection_id)
        if existing_for_conn is not None:
            raise CompanyAlreadyExists(
                f"That connection is already registered as company "
                f"'{existing_for_conn.database_name}'."
            )

        client = client_from_connection(
            conn.config_json or {}, self.credentials(conn), transport=transport
        )
        # ONE trace for the discovery interaction - the HTTP leg and the
        # domain-level outcome below share it.
        trace_id = f"acdiscover-{uuid.uuid4()}"
        try:
            session = client.login()
        except AutoCountError as exc:
            # The real (masked) request/response of the failed login - the leg
            # that previously logged nothing but a message.
            record_client_calls(
                self.db,
                client,
                tenant_id=tenant_id,
                trace_id=trace_id,
                external_ref=connection_id,
            )
            record_activity(
                self.db,
                tenant_id=tenant_id,
                operation="discover company",
                status=ACTIVITY_ERROR,
                trace_id=trace_id,
                error_message=exc.message,
                external_ref=connection_id,
            )
            raise AutocountServiceError(exc.message) from exc
        finally:
            client.close()

        record_client_calls(
            self.db,
            client,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=connection_id,
        )

        database_name = (session.database_name or "").strip()
        if not database_name:
            raise AutocountServiceError(
                "AutoCount signed in but did not report a company database name, so "
                "the company cannot be identified. Check the AppId."
            )

        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation="discover company",
            status=ACTIVITY_SUCCESS,
            trace_id=trace_id,
            external_ref=database_name,
            response={"databaseName": database_name, "companyName": session.company_name},
        )

        if self.companies.get_by_database_name(tenant_id, database_name) is not None:
            raise CompanyAlreadyExists(
                f"Company '{database_name}' is already connected. Each AutoCount "
                f"company may be connected once."
            )

        company = self.companies.add(
            AcCompany(
                tenant_id=tenant_id,
                connection_id=connection_id,
                database_name=database_name,
                company_name=session.company_name or "",
                name=(name or session.company_name or database_name).strip(),
                is_active=True,
            )
        )
        self.seed_company_defaults(tenant_id, company.id)
        self.db.commit()
        return company

    # ── seeding ──────────────────────────────────────────────────────────────

    def seed_company_defaults(self, tenant_id: str, company_id: str) -> None:
        """Seed per-entity config + the DEFAULT mapping rows.

        Seed-if-absent is correct HERE (a brand-new company has nothing to
        preserve) and only here. After this moment the DATABASE is the source of
        truth for mapping: the defaults are never re-applied, so an operator's
        edits are never silently reverted by a deploy.
        """
        # D13 (plan sprint-5/01): a DATABASE company is born EMPTY - the
        # operator adds entities from the entities list, each already
        # `sql_db`. The seeded set (GRN/supplier/customer) exists for a vendor-
        # API company only, so seeding it onto a DB company is always wrong
        # (prod incident 2026-09-06: the App Store Update reseed gave a DB
        # company API-sourced rows, and the entities list hid "Change source"
        # for it - no UI way out). ``update_tenant`` loops EVERY company, so
        # this guard is what keeps every later upgrade from seeding onto a DB
        # company. Tenant-scoped resolution; a company id that does not
        # resolve in this tenant seeds nothing (never seed onto a guess); a
        # company whose CONNECTION no longer resolves reads as 'api'
        # (AC-01-07) and is seeded as before.
        company = self.companies.get(tenant_id, company_id)
        if company is None or self.source_kind_for(tenant_id, company) == SOURCE_KIND_DB:
            return
        for entity_type in SEEDED_ENTITIES:
            defaults = ENTITY_DEFAULTS[entity_type]
            if self.configs.get(tenant_id, company_id, entity_type) is None:
                self.configs.add(
                    AcEntityConfig(
                        tenant_id=tenant_id,
                        company_id=company_id,
                        entity_type=entity_type,
                        # Every entity starts gated: a human sees the first
                        # batches before anything reaches a consumer (plan §9).
                        # Masters especially - they OVERWRITE live data.
                        sync_mode=SYNC_MODE_SCHEDULED_REVIEW,
                        source_impl=SOURCE_IMPL_AUTOCOUNT_READ,
                        envelope=defaults.envelope,
                        initial_load=defaults.initial_load,
                        record_cap=defaults.record_cap,
                    )
                )
            if self.mappings.count(tenant_id, company_id, entity_type) == 0:
                self._seed_mapping_rows(tenant_id, company_id, entity_type)
        self.db.flush()

    def _seed_mapping_rows(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> None:
        rows: Tuple[MappingRow, ...] = DEFAULT_MAPPINGS.get(entity_type, ())
        for order, row in enumerate(rows):
            self.mappings.add(
                AcFieldMapping(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    scope=row.scope,
                    source_path=row.source_path,
                    canonical_field=row.canonical_field,
                    transform=row.transform,
                    is_required=row.is_required,
                    is_enabled=row.is_enabled,
                    sort_order=order,
                )
            )

    def mapping_rows(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> List[MappingRow]:
        """DB rows → engine rows. The DB is the source of truth (D5) - there is
        deliberately NO fallback to ``DEFAULT_MAPPINGS`` here: a company whose
        rows were all deleted must map nothing and say so, not quietly resume
        the built-in behaviour an operator thought they had removed."""
        return [
            MappingRow(
                source_path=row.source_path,
                canonical_field=row.canonical_field,
                transform=row.transform,
                scope=row.scope,
                is_required=row.is_required,
                is_enabled=row.is_enabled,
                formula=row.formula,
            )
            for row in self.mappings.list(tenant_id, company_id, entity_type)
        ]

    # ── mapping editor: read + write (plan 15 §2, AC-15-40..43) ───────────────

    def _require_entity(self, tenant_id: str, company_id: str, entity_type: str):
        """Tenant-scope the company, then confirm the entity is one this company
        is configured for - a 404 otherwise, never a mapping surface for an
        entity that does not exist here."""
        self.get(tenant_id, company_id)  # tenant-scope guard (CompanyNotFound)
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None:
            raise EntityConfigNotFound(
                f"'{entity_type}' is not configured for sync on this company."
            )
        return config

    def _mapping_view(self, tenant_id: str, company_id: str, entity_type: str) -> MappingView:
        rows = [
            MappingRowView(
                source_path=row.source_path,
                transform=row.transform,
                sorento_field=sorento_field_for(entity_type, row.canonical_field, row.scope),
                canonical_field=row.canonical_field,
                scope=row.scope,
                is_required=row.is_required,
                is_enabled=row.is_enabled,
                formula=row.formula,
            )
            for row in self.mappings.list(tenant_id, company_id, entity_type)
        ]
        line_sorento_fields: List[SorentoFieldDef] = []
        line_ac_fields: List[str] = []
        # Header source columns: a SQL-database task's LAST PREVIEW
        # (`result_columns`) is the truth about what the header query returns;
        # the static catalog is the API-path fallback only. Without this a
        # document task's Mapping tab offered NO header columns (the static
        # catalog has none for documents), so no header row and no formula
        # could be authored there - found on the live Sorento company after
        # the sprint-5/02 merge.
        config = self.configs.get(tenant_id, company_id, entity_type)
        header_ac_fields: List[str] = list(ac_source_fields(entity_type))
        if config is not None and config.result_columns:
            # review round 1b - the Mapping tab's source picker sees the
            # configured lookups' own aliases too (AC-10-05's intent),
            # derived through the ONE shared helper - `result_columns` is
            # raw-only as stored.
            header_ac_fields = effective_result_columns(
                config.result_columns,
                config.source_config.get("lookups") if isinstance(config.source_config, dict) else None,
            )
        if is_document_entity(entity_type):
            line_sorento_fields = list(line_accepted_fields(entity_type))
            if config is not None:
                line_ac_fields = [str(c) for c in (config.line_result_columns or [])]
        return MappingView(
            entity_type=entity_type,
            rows=rows,
            sorento_fields=list(accepted_fields(entity_type)),
            ac_fields=header_ac_fields,
            line_sorento_fields=line_sorento_fields,
            line_ac_fields=line_ac_fields,
            has_preset=(
                config is not None and presets.resolve_preset_rows(config) is not None
            ),
        )

    def mapping_view(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> MappingView:
        """The current mapping rows projected AutoCount→Sorento, plus the source
        and target catalogs the editor's pickers need (AC-15-40)."""
        self._require_entity(tenant_id, company_id, entity_type)
        return self._mapping_view(tenant_id, company_id, entity_type)

    # ── reset to preset (sprint-5/12 §2.2, AC-12-10..15) ──────────────────────

    @staticmethod
    def _preset_available_columns(config: AcEntityConfig) -> Optional[List[str]]:
        """What the task's source is PROVEN to return (AC-12-11, D2).

        ``effective_result_columns(result_columns, lookups)`` - byte-identical
        to what the save gate builds ``known_vars`` from and what the Mapping
        tab's source picker offers, so a row the reset enables is exactly a
        row a formula could legally name. ``None`` when the task has never
        previewed clean (``result_columns`` NULL), which ``plan_rows`` reads
        as "nothing proven wrong yet" and enables.
        """
        if config.result_columns is None:
            return None
        lookups = (
            config.source_config.get("lookups")
            if isinstance(config.source_config, dict)
            else None
        )
        return effective_result_columns(config.result_columns, lookups)

    def _mapping_reset_preview(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        label: str,
        planned: List["presets.PlannedRow"],
    ) -> MappingResetPreviewView:
        """The dry-run diff (AC-12-12). Reads only - no INSERT/UPDATE/DELETE
        against ``ac_field_mapping`` (statement-count pinned).

        Diffs on ``canonical_field`` over EVERY header row, not just the
        Sorento-deliverable ones: ``is_discontinued`` is captured but not
        delivered (absent from ``CanonicalProduct.SINK_FIELDS``), and a
        preview that could not see it would report an existing row as
        ``added`` every single time. Provenance rows
        (``PRESERVED_CANONICAL_FIELDS``) are excluded from BOTH sides - the
        apply never deletes them, so they are neither replaced nor removed.
        """
        current: Dict[str, AcFieldMapping] = {}
        for row in self.mappings.list(tenant_id, company_id, entity_type):
            if row.scope != SCOPE_HEADER:
                continue
            if row.canonical_field in PRESERVED_CANONICAL_FIELDS:
                continue
            current[row.canonical_field] = row

        rows: List[MappingResetRowView] = []
        for plan in planned:
            spec = plan.spec
            existing = current.get(spec.canonical_field)
            if existing is None:
                change = MAPPING_RESET_CHANGE_ADDED
            elif (
                existing.source_path == spec.source_path
                and existing.transform == spec.transform
                and (existing.formula or None) == (spec.formula or None)
                and bool(existing.is_enabled) == plan.is_enabled
                and bool(existing.is_required) == plan.is_required
            ):
                change = MAPPING_RESET_CHANGE_UNCHANGED
            else:
                change = MAPPING_RESET_CHANGE_CHANGED
            rows.append(
                MappingResetRowView(
                    canonical_field=spec.canonical_field,
                    source_path=spec.source_path,
                    transform=spec.transform,
                    formula=spec.formula,
                    enabled=plan.is_enabled,
                    is_required=plan.is_required,
                    change=change,
                    disabled_reason=plan.disabled_reason,
                )
            )

        preset_fields = {plan.spec.canonical_field for plan in planned}
        removed = [
            MappingResetRemovedRowView(
                canonical_field=row.canonical_field,
                source_path=row.source_path,
                transform=row.transform,
                formula=row.formula,
            )
            for canonical_field, row in current.items()
            if canonical_field not in preset_fields
        ]
        return MappingResetPreviewView(label=label, rows=rows, removed=removed)

    def reset_mapping_to_preset(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        dry_run: bool,
    ) -> Union[MappingResetPreviewView, MappingView]:
        """Preview (``dry_run=True``) or apply (``dry_run=False``) a WHOLE
        replacement of the entity's HEADER mapping with its registered preset
        (R2/D4 - a replace, never a merge: a merge that keeps customised rows
        cannot fix the rows that are wrong).

        The apply is the seed path, not the save path: it deletes the header
        rows and calls ``presets._seed_rows`` with the SAME
        ``available_columns`` a first save would pass, in ONE transaction (a
        failure mid-way leaves the previous rows intact - nothing is
        committed until the re-seed has succeeded, AC-12-13). Line-scope rows
        and every provenance row survive; nothing on ``ac_entity_config`` is
        written at all (AC-12-14) - lookups live on the Source tab and a
        reset that silently edited them would hide a prerequisite (D3).
        """
        config = self._require_entity(tenant_id, company_id, entity_type)
        resolved = presets.resolve_preset_rows(config)
        if resolved is None:
            raise MappingPresetNotRegistered(
                "No preset is registered for this entity."
            )
        label, fields = resolved
        available_columns = self._preset_available_columns(config)
        planned = presets.plan_rows(
            fields, available_columns, entity_type=entity_type, scope=SCOPE_HEADER
        )

        if dry_run:
            return self._mapping_reset_preview(
                tenant_id, company_id, entity_type, label, planned
            )

        # Everything except the provenance keepers - NOT "the accepted
        # targets" (`replace_mapping`'s own rule): a preset may legitimately
        # carry a captured-but-not-delivered row (`is_discontinued`), and
        # leaving the old one behind would duplicate the canonical field.
        self.mappings.delete_unknown(
            tenant_id,
            company_id,
            entity_type,
            PRESERVED_CANONICAL_FIELDS,
            scope=SCOPE_HEADER,
        )
        # Qualified on purpose: ONE seeder for the first save and the reset
        # (D1), and the module attribute stays patchable by the AC-12-13
        # forced-failure test.
        presets._seed_rows(
            self.db,
            tenant_id,
            company_id,
            entity_type,
            SCOPE_HEADER,
            fields,
            available_columns,
        )
        self.db.flush()
        self.db.commit()
        return self._mapping_view(tenant_id, company_id, entity_type)

    def replace_mapping(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        rows: List[MappingWriteRow],
        line_rows_submitted: bool = False,
    ) -> MappingView:
        """Replace the DELIVERABLE mapping rows for one (company, entity) in ONE
        transaction (AC-15-41), HEADER and LINE scope both (sprint-5/02,
        AC-02-01).

        Split by ``row.scope`` and validated/persisted independently against
        each scope's OWN catalog (``mapping_catalog.SORENTO_FIELDS`` /
        ``SORENTO_LINE_FIELDS``) - the two guard sets share the same shape
        (accepted target / no duplicate / known transform / ref-pairing /
        formula parses) but are never mixed, so a header re-map can never
        even LOOK at a line row's target name.

        !!  A HEADER-ONLY SAVE MUST NEVER TOUCH LINE ROWS (AC-02-01).  !!
        The line-scope block runs when the caller submitted at least one
        ``scope='line'`` row THIS call, OR ``line_rows_submitted=True`` (S7,
        review round): an empty ``rows`` list and an omitted Lines tab both
        arrive as ``line_rows == []`` and are otherwise indistinguishable, but
        they mean opposite things - "the operator cleared every line row and
        saved" (must wipe, symmetric with an empty HEADER submission, which
        already wipes unconditionally) versus "this save never touched line
        scope at all" (must leave existing line rows untouched). The router
        sets the flag from the wire's dedicated ``MappingUpdateRequest.
        lineRows`` field being present (even ``[]``) - NOT from the entity
        type alone (the security re-review catch: an entity-type-only signal
        made every header-only PUT on a document entity wipe its lines,
        because "no lineRows" and "lineRows: []" both read as `rows==[]`
        without a dedicated field to tell them apart).
        """
        config = self._require_entity(tenant_id, company_id, entity_type)

        header_rows = [r for r in rows if getattr(r, "scope", SCOPE_HEADER) != SCOPE_LINE]
        line_rows = [r for r in rows if getattr(r, "scope", SCOPE_HEADER) == SCOPE_LINE]

        self._replace_header_mapping(tenant_id, company_id, entity_type, header_rows, config)
        if (line_rows or line_rows_submitted) and is_document_entity(entity_type):
            self._replace_line_mapping(tenant_id, company_id, entity_type, line_rows, config)

        self.db.commit()
        return self._mapping_view(tenant_id, company_id, entity_type)

    def _replace_header_mapping(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        rows: List[MappingWriteRow],
        config: AcEntityConfig,
    ) -> None:
        """The pre-sprint-5/02 header guard chain (AC-15-42/43 + AC-16-03),
        unchanged, PLUS two sprint-5/02 additions: named-variable formulas
        (AC-02-07/09 - a document header may reference its own raw AC columns
        and the ``lines.*`` aggregates by name) and the ``status`` vocabulary
        literal guard (AC-02-08 - a string literal outside the fixed five
        words is rejected at save time, never a value Sorento would reject
        later as ``errors.status``).

        Foolproof guard, enforced server-side - never advisory:
          * every ``sorento_field`` must be in the accepted set (else 422 naming
            the field) - a target Sorento would reject (``extra="forbid"``) can
            never be stored;
          * each accepted field maps once (no duplicate target);
          * ``source_path`` is non-blank; ``transform`` is a known transform;
          * a row's ``formula``, if present, PARSES - an unknown name/function or
            bad arity is a 422 naming the problem, so a broken formula can never
            reach a sync (AC-16-03).

        Only rows whose canonical field is in the accepted set are replaced -
        provenance/watermark rows (``last_modified``) are PRESERVED, so a re-map
        can never silently break delta sync. This persists to ``ac_field_mapping``
        and is seed-if-absent-safe: ``seed_company_defaults`` only seeds when the
        entity has ZERO rows, so a later ``update_tenant`` never reverts it.

        A STALE row - one whose ``canonical_field`` is neither an accepted
        target nor a preserved provenance field (``PRESERVED_CANONICAL_FIELDS``)
        - is swept here too (S4 review S4): a catalogue that changed shape
        since the row was written otherwise leaves it behind forever, invisible
        to the mapping editor (it only shows/writes accepted targets). Skipped
        entirely for an entity with an EMPTY accepted set (GRN, no Sorento
        ingest path yet) - sweeping there with nothing accepted would wipe its
        whole default mapping instead of pruning stale rows.
        """
        accepted = accepted_field_names(entity_type)
        required = required_field_names(entity_type)
        # The header's own AC source columns + the line aggregates - a
        # header formula may name either (AC-02-07/09). `result_columns` is
        # NULL until the header query has previewed clean at least once.
        # review round 1b - unioned with the configured lookups' own
        # aliases (raw-only storage, aliases derived at read time), so a
        # formula may legitimately name one too.
        known_vars = frozenset(
            effective_result_columns(
                config.result_columns,
                config.source_config.get("lookups") if isinstance(config.source_config, dict) else None,
            )
        ) | LINE_AGGREGATE_NAMES
        seen: set = set()
        clean: List[MappingWriteRow] = []
        for row in rows:
            source_path = (row.source_path or "").strip()
            if not source_path:
                raise AutocountServiceError(
                    "A mapping row is missing its AutoCount source field."
                )
            if row.transform not in TRANSFORMS:
                raise AutocountServiceError(
                    f"'{row.transform}' is not a known transform."
                )
            target = row.sorento_field
            locked_source = LOCKED_MAPPING_SOURCES.get(entity_type, {}).get(target)
            if locked_source is not None and (
                source_path != locked_source
                or row.transform != "string"
                or (row.formula or "").strip()
                or not row.is_enabled
            ):
                raise AutocountServiceError(
                    f"The Sorento field '{target}' is fixed to the AutoCount field "
                    f"'{locked_source}' as plain text and cannot be changed."
                )
            if target not in accepted:
                raise AutocountServiceError(
                    f"'{target}' is not a Sorento field accepted for "
                    f"{entity_type}. Choose one of: {', '.join(sorted(accepted))}."
                )
            if target in seen:
                raise AutocountServiceError(
                    f"The Sorento field '{target}' is mapped more than once."
                )
            seen.add(target)
            #     !!  A LIST TRANSFORM HAS NO HEADER TARGET (sprint-5/06
            #         review S3).  !!
            # A header field is never list-shaped - `string_list` exists
            # ONLY for the line-scope `from_so_numbers` target. Refused
            # outright here, never accepted then silently coerced to a
            # single-entry list.
            if row.transform in LIST_TRANSFORMS:
                raise AutocountServiceError(
                    f"'{row.transform}' cannot be used for '{target}' - it "
                    f"produces a list, which no header field accepts."
                )
            #     !!  A ``ref_*`` TRANSFORM AND ITS FIELD ARE A PAIR.  !!
            # (S5 review BLOCKER 2 - both directions, foolproof server-side.)
            # (a) a ref transform smuggled onto a field it does not mint a
            #     reference for; (b) a ``*_ref`` field saved WITHOUT its ref
            #     transform - a plain/string transform would send the bare
            #     AutoCount code, which Sorento cannot resolve as a reference,
            #     and the row retries forever with no error naming why.
            if row.transform in REF_TRANSFORM_ENTITIES and FIELD_REF_TRANSFORMS.get(target) != row.transform:
                raise AutocountServiceError(
                    f"'{row.transform}' cannot be used for '{target}' - it mints a "
                    f"reference for a different field."
                )
            if target in FIELD_REF_TRANSFORMS and row.transform != FIELD_REF_TRANSFORMS[target]:
                raise AutocountServiceError(
                    f"'{target}' must be mapped with the '{FIELD_REF_TRANSFORMS[target]}' "
                    f"transform - a plain value would send the raw AutoCount code, which "
                    f"Sorento cannot resolve as a reference."
                )
            formula = (row.formula or "").strip() or None
            if formula is not None:
                try:
                    parsed = parse_formula(formula, known_vars)  # save-gate: unknown fn/name → 422
                except FormulaParseError as exc:
                    raise AutocountServiceError(
                        f"The formula for '{target}' is invalid: {exc}"
                    ) from exc
                if target == "status":
                    #     !!  A STATUS FORMULA'S LITERALS ARE THE FIXED VOCABULARY.  !!
                    # (AC-02-08.) Checked on every string literal reachable in
                    # the expression (an `if`/`coalesce` branch, a comparison
                    # operand, ...) - never just the top-level shape. Plan 32:
                    # a billing document's vocabulary is `posted|cancelled`.
                    status_values = status_values_for(entity_type)
                    bad = [
                        lit for lit in string_literals(parsed)
                        if lit not in status_values
                    ]
                    if bad:
                        raise AutocountServiceError(
                            f"'{bad[0]}' is not a recognised document status - use "
                            f"one of {', '.join(status_values)}."
                        )
            clean.append(
                MappingWriteRow(
                    source_path, row.transform, target, formula=formula,
                    is_enabled=row.is_enabled,
                )
            )

        #     !!  A REQUIRED FIELD LEFT UNMAPPED SLIPS THROUGH ACTIVATION.  !!
        # (S5 review SHOULD-FIX 4a.) ``activate_task`` gates only on a
        # successful preview, not on whether every required Sorento field
        # HAS a row - a missing ``status`` on a document (or a missing
        # ``code``/``name``/``is_active`` on a master) previously sailed
        # straight through to an active task. Applies to every ``sql_db``
        # entity, not just documents. Checked ONLY when the operator has
        # actually STARTED mapping (a non-empty save) - an intentional wipe
        # to zero rows is a separate, already-legitimate action (GRN's empty
        # accepted set relies on exactly this: `replace_mapping(..., [])`
        # must stay a no-op sweep, never a spurious 422) and must not be
        # blocked here.
        if rows:
            missing_required = sorted(
                required - {row.sorento_field for row in clean if row.is_enabled}
            )
            if missing_required:
                raise AutocountServiceError(
                    f"The required Sorento field '{missing_required[0]}' is not mapped."
                )

        # Replace only the deliverable HEADER rows; line rows (a different
        # scope entirely) and provenance rows survive (AC-02-01).
        self.mappings.delete_by_canonical(
            tenant_id, company_id, entity_type, accepted, scope=SCOPE_HEADER
        )
        if accepted:
            # S4 review S4: prune any row that is neither about to be
            # recreated (accepted) nor an explicit provenance keeper - a
            # stale leftover from a catalogue that has since changed shape.
            self.mappings.delete_unknown(
                tenant_id, company_id, entity_type,
                accepted | PRESERVED_CANONICAL_FIELDS,
                scope=SCOPE_HEADER,
            )
        for order, row in enumerate(clean):
            self.mappings.add(
                AcFieldMapping(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    scope=SCOPE_HEADER,
                    source_path=row.source_path,
                    canonical_field=row.sorento_field,
                    transform=row.transform,
                    formula=row.formula,
                    is_required=row.sorento_field in required,
                    is_enabled=row.is_enabled,
                    sort_order=order,
                )
            )

    def _replace_line_mapping(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        rows: List[MappingWriteRow],
        config: AcEntityConfig,
    ) -> None:
        """The LINE-scope guard chain (sprint-5/02, AC-02-02/03) - mirrors
        ``_replace_header_mapping`` against the LINE catalog
        (``mapping_catalog.SORENTO_LINE_FIELDS``/``LINE_FIELD_REF_TRANSFORMS``).

        Called whenever the caller's ``replace_mapping`` decided the Lines
        tab was touched THIS save (``line_rows`` non-empty OR
        ``line_rows_submitted=True``, S7) - so ``rows`` CAN be empty here,
        meaning "the operator cleared every line row and saved". That case
        is a pure wipe: the required-fields check below only applies to a
        genuine (non-empty) line mapping attempt, exactly like the header's
        own ``if rows:`` guard - an intentional wipe to zero rows must never
        420 on "status is required".
        """
        if not rows:
            self.mappings.delete_by_canonical(
                tenant_id, company_id, entity_type,
                line_accepted_field_names(entity_type), scope=SCOPE_LINE,
            )
            return

        accepted = line_accepted_field_names(entity_type)
        required = line_required_field_names(entity_type)
        line_columns = config.line_result_columns
        known_vars = frozenset(line_columns or [])
        seen: set = set()
        clean: List[MappingWriteRow] = []
        for row in rows:
            source_path = (row.source_path or "").strip()
            if not source_path:
                raise AutocountServiceError(
                    "A mapping row is missing its AutoCount source field."
                )
            #     !!  S1 (should-fix, AC-02-06) - MIRRORS THE HEADER
            #         PREVIEW-COLUMN CONTRACT.  !!
            # `line_result_columns` is only checked against FORMULA named
            # variables below (`known_vars`) - a plain `source_path` was
            # never validated at all, so a typo'd/renamed line source column
            # saved silently and pushed null forever. Gated on the task
            # having previewed its line query at least once (`line_columns
            # is not None`) - a task that has never previewed yet has no
            # column list to check against (same "test first" convention as
            # `validate_source_config`'s `filterFormula` gate), so it stays
            # permissive rather than rejecting every line row.
            #
            #     !!  R1 (blocker, code-review round) - A DISABLED ROW IS
            #         EXEMPT.  !!
            # A backfill/preset-seeded fixed field whose source_path does
            # not match a real preview column lands `is_enabled=False`
            # (visibly greyed, never silently accepted as correct) - it
            # must NOT block the operator from saving the REST of the
            # draft. An ENABLED row with the exact same unknown source_path
            # still 422s; only the disabled state is exempt.
            if row.is_enabled and line_columns is not None and source_path not in known_vars:
                raise AutocountServiceError(
                    f"'{source_path}' is not among the line query's last "
                    f"preview columns - test the line query again."
                )
            if row.transform not in TRANSFORMS:
                raise AutocountServiceError(
                    f"'{row.transform}' is not a known transform."
                )
            target = row.sorento_field
            if target not in accepted:
                raise AutocountServiceError(
                    f"'{target}' is not a Sorento line field accepted for "
                    f"{entity_type}. Choose one of: {', '.join(sorted(accepted))}."
                )
            if target in seen:
                raise AutocountServiceError(
                    f"The Sorento line field '{target}' is mapped more than once."
                )
            seen.add(target)
            if row.transform in REF_TRANSFORM_ENTITIES and LINE_FIELD_REF_TRANSFORMS.get(target) != row.transform:
                raise AutocountServiceError(
                    f"'{row.transform}' cannot be used for '{target}' - it mints a "
                    f"reference for a different field."
                )
            if target in LINE_FIELD_REF_TRANSFORMS and row.transform != LINE_FIELD_REF_TRANSFORMS[target]:
                raise AutocountServiceError(
                    f"'{target}' must be mapped with the '{LINE_FIELD_REF_TRANSFORMS[target]}' "
                    f"transform - a plain value would send the raw AutoCount code, which "
                    f"Sorento cannot resolve as a reference."
                )
            #     !!  LINE LINKAGE (sprint-5/06, AC-06-11) - NARROW ALLOWED
            #         TRANSFORM SET.  !!
            allowed = LINE_FIELD_ALLOWED_TRANSFORMS.get(target)
            if allowed is not None and row.transform not in allowed:
                raise AutocountServiceError(
                    f"'{target}' does not accept the '{row.transform}' transform - "
                    f"use one of: {', '.join(sorted(allowed))}."
                )
            #     !!  A LIST TRANSFORM AND ITS FIELD ARE A PAIR TOO (review
            #         S3) - THE SAME BOTH-DIRECTIONS LOCK ref_* HAS.  !!
            # `LINE_FIELD_ALLOWED_TRANSFORMS` above already blocks the
            # reverse direction for the fields it names (e.g.
            # `from_so_numbers` may ONLY use `string_list`); this catches a
            # list transform smuggled onto a target `LINE_FIELD_ALLOWED_
            # TRANSFORMS` never mentions at all (`product_name`, a plain
            # line field with no narrow set of its own) - `allowed is None`
            # skips the check above entirely, so nothing else here would
            # ever reject it.
            if row.transform in LIST_TRANSFORMS and target not in LINE_LIST_FIELDS:
                raise AutocountServiceError(
                    f"'{row.transform}' cannot be used for '{target}' - it "
                    f"produces a list, only accepted for: "
                    f"{', '.join(sorted(LINE_LIST_FIELDS))}."
                )
            formula = (row.formula or "").strip() or None
            #     !!  A FORMULA MAY NEVER TARGET A LIST FIELD (AC-06-11).  !!
            # The formula language produces a scalar; `from_so_numbers` is a
            # list, so a formula row targeting it can never produce a value
            # the canonical model would accept.
            if formula is not None and target in LINE_LIST_FIELDS:
                raise AutocountServiceError(
                    f"'{target}' does not accept a formula - it is a list field, "
                    f"not a single value."
                )
            if formula is not None:
                try:
                    parse_formula(formula, known_vars)
                except FormulaParseError as exc:
                    raise AutocountServiceError(
                        f"The formula for '{target}' is invalid: {exc}"
                    ) from exc
            clean.append(
                MappingWriteRow(
                    source_path, row.transform, target, formula=formula,
                    is_enabled=row.is_enabled,
                )
            )

        #     !!  source_ref/product_ref/qty_ordered ARE REQUIRED THE MOMENT
        #         ANY LINE ROW IS SAVED.  !!  (AC-02-03.)
        missing_required = sorted(
            required - {row.sorento_field for row in clean if row.is_enabled}
        )
        if missing_required:
            raise AutocountServiceError(
                f"The required line field '{missing_required[0]}' is not mapped."
            )

        self.mappings.delete_by_canonical(
            tenant_id, company_id, entity_type, accepted, scope=SCOPE_LINE
        )
        if accepted:
            self.mappings.delete_unknown(
                tenant_id, company_id, entity_type, accepted, scope=SCOPE_LINE
            )
        for order, row in enumerate(clean):
            self.mappings.add(
                AcFieldMapping(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    scope=SCOPE_LINE,
                    source_path=row.source_path,
                    canonical_field=row.sorento_field,
                    transform=row.transform,
                    formula=row.formula,
                    is_required=row.sorento_field in required,
                    is_enabled=row.is_enabled,
                    sort_order=order,
                )
            )

    # ── formula catalog + simulators (slice 16, AC-16-13/21/30) ───────────────

    def function_catalog(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> Dict[str, Any]:
        """The formula function/operator/preset/date-token catalog the builder
        consumes (AC-16-13/15). Entity-agnostic content, but tenant/company/entity
        guarded so it shares the mapping editor's auth boundary."""
        self._require_entity(tenant_id, company_id, entity_type)
        return catalog_payload()

    def test_formula(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        formula: str,
        value: Any,
    ) -> Dict[str, Any]:
        """Server-authoritative single-formula eval (AC-16-21) - the parity check
        behind the builder's live client preview. Writes nothing.

        A parse or runtime fault is returned as ``{ok: False, error}`` (named),
        never raised, so the builder shows the failure inline. ``value`` is fed
        RAW (the operator's mock), NOT short-circuited on blank, so the operator
        sees exactly what the evaluator does with their input.
        """
        self._require_entity(tenant_id, company_id, entity_type)
        try:
            output = result_to_json(evaluate_formula(formula, value))
            return {"ok": True, "output": output, "error": None}
        except FormulaError as exc:
            return {"ok": False, "output": None, "error": str(exc)}

    def simulate_mapping(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        record: Dict[str, Any],
        draft_rows: Optional[List[MappingWriteRow]] = None,
        *,
        lines: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Run the REAL MappingEngine over a MOCK AutoCount record → the projected
        Sorento record + per-field results (AC-16-30). Writes NOTHING.

        ``draft_rows`` (optional) lets the operator simulate UNSAVED edits: when
        given, they REPLACE the saved deliverable rows for this run only (parsed
        + guarded exactly like ``replace_mapping``, but never persisted), while
        the saved provenance rows (``last_modified``, identity source) are kept so
        identity still mints. When absent, the saved rows are used as-is.

        ``lines`` (sprint-5/02, AC-02-22) - a document entity's mock line
        records, run through the SAME line rows/aggregates/status formula a
        real sync would (``MappingEngine.project_document`` already reads
        them off the profile's own ``detail_key`` - nesting them there is
        the ONLY wiring this needs). ``None`` previews the header alone,
        exactly as before this parameter existed.
        """
        config = self._require_entity(tenant_id, company_id, entity_type)
        company = self.get(tenant_id, company_id)
        # The live pipeline's per-header line ceiling, per entity (the schema
        # only caps at the largest one): never preview what a run rejects.
        from ..sql_source.source import document_line_cap

        line_cap = document_line_cap(entity_type)
        if lines is not None and len(lines) > line_cap:
            raise AutocountServiceError(
                f"A document can carry at most {line_cap:,} lines; this one has {len(lines):,}."
            )

        if draft_rows is None:
            rows = self.mapping_rows(tenant_id, company_id, entity_type)
        else:
            rows = self._draft_engine_rows(
                tenant_id, company_id, entity_type, draft_rows, config
            )

        engine = MappingEngine(
            rows,
            entity_type=entity_type,
            # As the run reads it: an open REST or database record is flat.
            profile=profile_for_task(entity_type, config.source_impl, config.source_config),
            database_name=identity_scope(
                self.db, tenant_id, company, entity_type, config.source_config
            ),
            # Plan 32 (D6) - the DO-feed book a billing line's DO hop links under.
            link_book=billing_link_book(self.db, tenant_id, company, entity_type),
        )
        mock_record = dict(record)
        if lines is not None and engine.detail_key is not None:
            mock_record[engine.detail_key] = lines
        result = engine.project_document(mock_record)
        # A convenience top-level mirror of the mapped document's `status`
        # (None for a non-document entity, or a rejected record) - the
        # simulate-with-lines caller wants it without reaching into `record`.
        result["status"] = (result.get("record") or {}).get("status")
        return result

    def _draft_engine_rows(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        draft_rows: List[MappingWriteRow],
        config: AcEntityConfig,
    ) -> List[MappingRow]:
        """Build in-memory engine rows from UNSAVED editor rows for a simulate.

        The deliverable rows come from the draft (guarded + formula-parsed, never
        persisted); the saved NON-deliverable rows (provenance/identity, e.g.
        ``last_modified``) are appended so the simulation mints identity and
        advances nothing it shouldn't. Mirrors ``replace_mapping``'s guards so a
        simulate can't preview a mapping the save-gate would reject.

        !!  HEADER AND LINE ROWS VALIDATE AGAINST THEIR OWN CATALOG.  !!
        (Caught in sprint-5/02 S3 live-verify: this used to check EVERY draft
        row - header AND line - against the header-only accepted/required
        sets and stamp every resulting ``MappingRow`` ``scope=SCOPE_HEADER``,
        so a document's line-scope draft (e.g. ``source_ref``/``product_ref``)
        always 422'd "not a Sorento field accepted" the instant the operator
        clicked Simulate with unsaved line edits - the S2 mapping-engine test
        suite never caught it because it only exercises this path with
        ``draft_rows=None``. Mirrors ``replace_mapping``'s header/line split.)

        !!  KNOWN VARIABLES MIRROR THE SAVE GATE (F3/B2, review round).  !!
        Formerly parsed with ``known_vars=None`` for BOTH scopes - unlike
        ``replace_mapping``'s ``_replace_header_mapping``/
        ``_replace_line_mapping``, which build ``known_vars`` from
        ``config.result_columns`` (+ ``LINE_AGGREGATE_NAMES``) and
        ``config.line_result_columns`` respectively - so a draft row carrying
        the seeded ``DEFAULT_STATUS_FORMULA`` (``Cancelled``,
        ``lines.open_count``) or any line-column formula 422'd "Unknown name"
        at Simulate even though the IDENTICAL row saves cleanly via PUT
        mapping. Simulate must accept exactly what the save gate accepts.
        """
        header_draft = [r for r in draft_rows if getattr(r, "scope", SCOPE_HEADER) != SCOPE_LINE]
        line_draft = [r for r in draft_rows if getattr(r, "scope", SCOPE_HEADER) == SCOPE_LINE]
        # review round 1b - mirrors the save gate's own union above.
        header_known_vars = frozenset(
            effective_result_columns(
                config.result_columns,
                config.source_config.get("lookups") if isinstance(config.source_config, dict) else None,
            )
        ) | LINE_AGGREGATE_NAMES
        line_known_vars = frozenset(config.line_result_columns or [])

        engine_rows: List[MappingRow] = []
        engine_rows.extend(
            self._draft_engine_rows_for_scope(
                header_draft,
                scope=SCOPE_HEADER,
                accepted=accepted_field_names(entity_type),
                required=required_field_names(entity_type),
                ref_pairs=FIELD_REF_TRANSFORMS,
                known_vars=header_known_vars,
                check_status_vocabulary=True,
                status_values=status_values_for(entity_type),
            )
        )
        engine_rows.extend(
            self._draft_engine_rows_for_scope(
                line_draft,
                scope=SCOPE_LINE,
                accepted=line_accepted_field_names(entity_type),
                required=line_required_field_names(entity_type),
                ref_pairs=LINE_FIELD_REF_TRANSFORMS,
                known_vars=line_known_vars,
            )
        )

        # Keep the saved NON-deliverable rows (identity/provenance) so the
        # simulated record still correlates and stamps its watermark source -
        # each checked against ITS OWN scope's accepted set.
        header_accepted = accepted_field_names(entity_type)
        line_accepted = line_accepted_field_names(entity_type)
        for saved in self.mapping_rows(tenant_id, company_id, entity_type):
            accepted_for_saved = line_accepted if saved.scope == SCOPE_LINE else header_accepted
            if saved.canonical_field not in accepted_for_saved:
                engine_rows.append(saved)
        return engine_rows

    def _draft_engine_rows_for_scope(
        self,
        draft_rows: List[MappingWriteRow],
        *,
        scope: str,
        accepted: frozenset,
        required: frozenset,
        ref_pairs: Dict[str, str],
        known_vars: frozenset,
        check_status_vocabulary: bool = False,
        status_values: Tuple[str, ...] = (),
    ) -> List[MappingRow]:
        """One scope's slice of ``_draft_engine_rows`` - the guard chain
        shared by header and line, parameterised by which catalog applies.
        ``check_status_vocabulary`` mirrors ``_replace_header_mapping``'s
        status-literal guard (AC-02-08) - header only, a line row can never
        target ``status``."""
        seen: set = set()
        engine_rows: List[MappingRow] = []
        for row in draft_rows:
            source_path = (row.source_path or "").strip()
            if not source_path:
                raise AutocountServiceError(
                    "A mapping row is missing its AutoCount source field."
                )
            if row.transform not in TRANSFORMS:
                raise AutocountServiceError(f"'{row.transform}' is not a known transform.")
            target = row.sorento_field
            if target not in accepted:
                raise AutocountServiceError(
                    f"'{target}' is not a Sorento {scope} field accepted."
                )
            if target in seen:
                raise AutocountServiceError(
                    f"The Sorento {scope} field '{target}' is mapped more than once."
                )
            seen.add(target)
            # Same ref-transform pairing as ``replace_mapping`` (S5 review
            # BLOCKER 2) - a simulate must not preview a mapping the save
            # gate would reject.
            if row.transform in REF_TRANSFORM_ENTITIES and ref_pairs.get(target) != row.transform:
                raise AutocountServiceError(
                    f"'{row.transform}' cannot be used for '{target}' - it mints a "
                    f"reference for a different field."
                )
            if target in ref_pairs and row.transform != ref_pairs[target]:
                raise AutocountServiceError(
                    f"'{target}' must be mapped with the '{ref_pairs[target]}' "
                    f"transform - a plain value would send the raw AutoCount code, which "
                    f"Sorento cannot resolve as a reference."
                )
            formula = (row.formula or "").strip() or None
            if formula is not None:
                try:
                    parsed = parse_formula(formula, known_vars)
                except FormulaParseError as exc:
                    raise AutocountServiceError(
                        f"The formula for '{target}' is invalid: {exc}"
                    ) from exc
                if check_status_vocabulary and target == "status":
                    # Same fixed-vocabulary guard as `_replace_header_mapping`
                    # (AC-02-08) - a simulate must reject the exact literals
                    # the save gate would, never preview a formula that would
                    # 422 the instant it was actually saved.
                    bad = [
                        lit for lit in string_literals(parsed)
                        if lit not in status_values
                    ]
                    if bad:
                        raise AutocountServiceError(
                            f"'{bad[0]}' is not a recognised document status - use "
                            f"one of {', '.join(status_values)}."
                        )
            engine_rows.append(
                MappingRow(
                    source_path=source_path,
                    canonical_field=target,
                    transform=row.transform,
                    scope=scope,
                    is_required=target in required,
                    # Honour the draft's own flag (sprint-5/04 review): a
                    # disabled draft row previews exactly as it saves - absent
                    # from the record - never as if it were enabled. Simulate
                    # writes nothing, so the required-means-enabled gate lives
                    # in the SAVE paths only; a partial draft must still
                    # preview (sprint-5/02 contract).
                    is_enabled=row.is_enabled,
                    formula=formula,
                )
            )
        return engine_rows
