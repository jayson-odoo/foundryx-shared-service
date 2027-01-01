"""Direct-DB ETL service (plan 22 S1): SQL connections, schema browse, query
preview and the per-(company, entity) task config (AC-22-05/06/11/29/30).

Business logic only - HTTP lives in ``routers/sql.py`` + ``routers/companies.py``,
SQL against OUR database in the repositories, SQL against the SOURCE database
in ``sql_source/``.

Two security invariants every method honours:

* **A ``connectionId`` is a stored polymorphic id.** It is resolved
  tenant- AND provider-scoped on EVERY use (list, schema, preview, task save)
  via ``ConnectionRepository.get_for_provider`` - never a bare get-by-id.
* **Credentials never leave the backend.** Decrypted in memory for the engine
  only; every error that could carry them passes ``sanitize_error``.
"""
from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
import sqlalchemy as sa
from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session

from app.jobs.service import JobService
from app.models.connection import Connection
from app.secrets import decrypt_secret

from .. import repush_progress
from ..activity import (
    ACTIVITY_ERROR,
    ACTIVITY_SUCCESS,
    OPERATION_REPUSH_TASK,
    record_activity,
)
from ..canonical.documents import (
    DOCUMENT_ENTITY_TYPES,
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    LINE_QUERY_DOC_KEY_PARAM,
    LINKED_DOCUMENT_ENTITY_TYPES,
    ORDER_DOCUMENT_ENTITY_TYPES,
    is_document_entity,
    BILLING_DOCUMENT_ENTITY_TYPES,
    AR_SNAPSHOT_ENTITY_TYPES,
)
from ..canonical.grn import ENTITY_GOODS_RECEIVED_NOTE
from ..alerts import resolve_alert_settings, validate_alert_settings
from ..formula import FormulaError, known_filter_variables, parse_formula
from ..canonical.masters import (
    ENTITY_BRAND,
    ENTITY_BRANCH,
    ENTITY_CUSTOMER,
    ENTITY_ITEM_CLASS,
    ENTITY_PAYMENT_TERM,
    ENTITY_PRODUCT,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_SALES_AGENT,
    ENTITY_USER,
    ENTITY_STOCK_BALANCE,
    ENTITY_SUPPLIER,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_WAREHOUSE,
)
from ..models import (
    AcSyncRun,
    DELIVERY_MODE_PULL,
    DELIVERY_MODE_PUSH,
    DELIVERY_MODES,
    ETL_STATUS_ACTIVE,
    ETL_STATUS_DRAFT,
    ETL_STATUS_PAUSED,
    RUN_MODE_MANUAL,
    SINK_IMPL_SORENTO,
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_SQL_DB,
    SYNC_MODE_SCHEDULED_REVIEW,
    AcEntityConfig,
    AcWatermark,
)
from ..repositories import (
    ConnectionRepository,
    DocFingerprintRepository,
    EntityConfigRepository,
    PullSnapshotRepository,
    RowHashRepository,
    StagedRecordRepository,
    SyncJobRepository,
    SyncRunRepository,
    TaskIncidentRepository,
    WatermarkRepository,
)
from ..sources import INITIAL_LOAD_FULL
from ..sql_provider import SQL_DATABASE_PROVIDER_KEY
from ..sql_source.errors import SqlGuardError, SqlSourceError
from ..sql_source.guard import assert_typed_query, normalize_statement, query_binds_param
from ..sql_source.introspect import (
    SCHEMA_CACHE,
    SchemaCache,
    SqlSchemaTree,
    introspect_schema,
)
from ..sql_source.preview import PreviewResult, is_orderable_type, run_preview, wrap_preview
from ..sql_source.runtime import (
    RUNTIME,
    QUERY_TIMEOUT_SECONDS,
    SqlSourceRuntime,
    open_readonly,
    sanitize_error,
    secrets_of,
)
from ..sql_source.source import (
    CURSOR_MARK,
    build_document_header_wrap,
    build_incremental_wrap,
)
from .company_service import (
    HTTP_CAPABLE_ENTITY_TYPES,
    SOURCE_KIND_DB,
    AutocountServiceError,
    CompanyService,
    ConnectionNotFound,
    EntityConfigNotFound,
)
from ..presets import (
    DOCUMENT_PRESETS,
    HTTP_PRESETS,
    seed_document_mapping,
    seed_sql_master_mapping,
    users_task_errors,
    seed_http_preset_mapping,
)
from ..mapping import SCOPE_HEADER, SCOPE_LINE, TransformError
from ..http_source.book import billing_link_book, identity_scope
from ..write_back.auth import AuthConfigInvalid, read_headers as auth_read_headers
from ..http_source.combine import (
    CombineDropError,
    CombineMeasureError,
    apply_combine,
    combine_output_columns,
    validate_combine,
)
from ..http_source.gentle import clean_page_pause
from .page_pause_hint import task_page_run_hint
from ..http_source.client import (
    PREVIEW_REQUEST_TIMEOUT_CEILING_SECONDS,
    connection_sizing,
)
from ..http_source.lookups import effective_result_columns, stored_raw_columns, validate_lookups
from ..http_source.preview import (
    HttpPreviewError,
    HttpPreviewResult,
    run_http_preview,
    validate_http_path,
)
from ..provider import AUTH_NONE, PROVIDER_KEY, auth_mode
from ..sql_source.hashing import compared_columns_for

logger = logging.getLogger("foundryx.autocount")

# ── entity catalogue (plan 22 Scope) ─────────────────────────────────────────
# Canonical keys a DB task may be configured for. Code constants, never a
# tenant-editable key. Documents carry a from-date + a line query (Q20).
# ``ENTITY_SALES_AGENT``/``ENTITY_PRODUCT``/``ENTITY_WAREHOUSE``/
# ``ENTITY_PRODUCT_CATEGORY``/``ENTITY_UNIT_OF_MEASURE``/``ENTITY_SALES_ORDER``/
# ``ENTITY_PURCHASE_ORDER`` are imported (not redefined here, NIT S2 review,
# extended S4/S5) - ``mapping.py``/``mapping_catalog.py``/``sinks_sorento.py``
# need the SAME strings and share this import to avoid a second literal
# drifting from this one.
ETL_ENTITY_TYPES = (
    ENTITY_SUPPLIER,
    ENTITY_CUSTOMER,
    ENTITY_PRODUCT,
    ENTITY_WAREHOUSE,
    ENTITY_PRODUCT_CATEGORY,
    ENTITY_UNIT_OF_MEASURE,
    ENTITY_SALES_AGENT,
    ENTITY_USER,
    ENTITY_SALES_ORDER,
    ENTITY_PURCHASE_ORDER,
    ENTITY_SHIPPING_ORDER,
    ENTITY_GOODS_RECEIVED_NOTE,
    # sprint-5/08 (AC-08-31) - a DB task may feed `brand` too (the open REST
    # API is not the only source), so it joins the DB-extractable catalogue.
    ENTITY_BRAND,
    # sprint-5/10 S5b (AC-10-39) - HTTP-only (no `sql_db` variant exists or
    # is planned, D4), but still needs an entry here: `_require_task_entity`
    # (the generic "may a task be configured for this entity at all" gate)
    # is source-impl-agnostic, and `_update_http_task` runs through it too.
    ENTITY_STOCK_BALANCE,
    # sprint-5/14 section 11 (D23) - HTTP-only master, wired like brand.
    ENTITY_BRANCH,
    # Plan 37 - HTTP-only master, wired like brand.
    ENTITY_ITEM_CLASS,
    # Plan 60 - HTTP-only master, wired like item class.
    ENTITY_PAYMENT_TERM,
    # AC-CANCEL-PULL - Cancel SO / Cancel PO / Consignment / Consignment
    # Return: DB-source documents exactly like SO/PO/SPO (contract 2.8).
) + LINKED_DOCUMENT_ENTITY_TYPES + BILLING_DOCUMENT_ENTITY_TYPES + (
    # Plan 32 - billing documents (contract 2.6) + the AR snapshot (2.10),
    # DB-source documents. SS-AR-KNOCKOFFS - the knock-off record (2.17)
    # rides with the AR snapshot.
) + AR_SNAPSHOT_ENTITY_TYPES

# sprint-5/10 (AC-10-11/15) - entities a task may be switched to ``pull``
# for. ``stock_balance`` joins this set in S5b (a pull-only entity, gated by
# its own contract - it has no consumer ingest path at all yet). A task
# outside this set 422s naming the entity rather than silently accepting a
# mode it can never be served under.
PULL_CAPABLE_ENTITY_TYPES = (ENTITY_PRODUCT, ENTITY_STOCK_BALANCE)

# ── schedule floors (AC-22-12, Q17) ──────────────────────────────────────────
MIN_INCREMENTAL_MINUTES = 1
# plan 13 (AC-13-20, D11, owner ruling R3) - 15 -> 5. The overlap guard
# (`scheduler.py`) already stops a slow walk from stacking, so one lower
# constant is safe for EVERY no-watermark task, not a stock special case.
MIN_INCREMENTAL_MINUTES_NO_WATERMARK = 5
# SS-SO-FAST-QUEUE (owner 8 Nov "go 30s") - a DOCUMENT task with a watermark
# may run every N SECONDS (``incrementalSeconds``, wins over minutes) while
# the dedicated docs queue is on. 15 s = the ETL sweep's beat tick; below it
# more ticks only buy overlap skips (an SO run is 4.7 s p50 / 13 s p90).
MIN_INCREMENTAL_SECONDS = 15
MAX_INCREMENTAL_SECONDS = 3600
MIN_RECONCILE_HOURS = 1
RECONCILE_MODE_INTERVAL = "interval"
RECONCILE_MODE_DAILY_AT = "dailyAt"
RECONCILE_MODES = (RECONCILE_MODE_INTERVAL, RECONCILE_MODE_DAILY_AT)
DEFAULT_INCREMENTAL_MINUTES = 15
# SS-SO-FAST-QUEUE (owner 8 Nov) - a document's edits are what the CRM waits
# on, so a NEW document task starts at the 1-minute floor (Sorento SO already
# runs at 1; Mocha SO was left on the 15 default). Masters keep 15.
DEFAULT_DOCUMENT_INCREMENTAL_MINUTES = 1
DEFAULT_RECONCILE_AT = "02:00"
# SS-SO-FAST-QUEUE - the zone a "Daily at HH:MM" reconcile is read in. Every
# AutoCount customer today is in Malaysia, so a NEW task is written with this
# zone. A task saved before the key existed has NO ``reconcileTimezone`` and
# keeps its historical UTC reading - a deploy never shifts a live schedule by
# 8 h on its own (the owner moves them with
# ``scripts.autocount_reconcile_off_hours``).
DEFAULT_RECONCILE_TIMEZONE = "Asia/Kuala_Lumpur"
LEGACY_RECONCILE_TIMEZONE = "UTC"


def _zone(name: Any):
    """The ``ZoneInfo`` for a stored zone name, or None when blank/unknown."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    text = str(name or "").strip()
    if not text:
        return None
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, ValueError):
        return None

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_QUERY_HEAD = 120

# ── SS-QUIET-HOURS (owner 9 Nov) - per-task off hours ────────────────────────
# Inside ``quietHoursStart <= local time < quietHoursEnd`` (``start > end``
# crosses midnight) a SCHEDULED incremental never runs, so AutoCount sees no
# query; the first tick at the end catches up from the watermark. Reconcile,
# delete-guard and manual Run now are untouched. A task without the keys (or
# with ``quietHoursEnabled`` false / corrupt times) has no window.
QUIET_HOURS_KEYS = (
    "quietHoursEnabled", "quietHoursStart", "quietHoursEnd", "quietHoursTimezone",
)
DEFAULT_QUIET_HOURS_START = "22:00"
DEFAULT_QUIET_HOURS_END = "07:00"
DEFAULT_QUIET_HOURS_TIMEZONE = "Asia/Kuala_Lumpur"


def _quiet_window(source_config: Dict[str, Any]):
    """``(start_minute, end_minute, zone)`` of an ENABLED, well-formed window,
    else None."""
    if not isinstance(source_config, dict) or source_config.get("quietHoursEnabled") is not True:
        return None
    start = str(source_config.get("quietHoursStart") or "")
    end = str(source_config.get("quietHoursEnd") or "")
    if not (_TIME_RE.match(start) and _TIME_RE.match(end)) or start == end:
        return None
    zone = _zone(source_config.get("quietHoursTimezone") or DEFAULT_QUIET_HOURS_TIMEZONE)
    if zone is None:
        zone = _zone(DEFAULT_QUIET_HOURS_TIMEZONE)

    def minute_of(text: str) -> int:
        hour, minute = text.split(":")
        return int(hour) * 60 + int(minute)

    return minute_of(start), minute_of(end), zone


def in_quiet_hours(source_config: Dict[str, Any], at: datetime) -> bool:
    """True when ``at`` falls inside the task's enabled off-hours window."""
    window = _quiet_window(source_config)
    if window is None:
        return False
    start, end, zone = window
    local = at.astimezone(zone)
    minute = local.hour * 60 + local.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def quiet_hours_end(source_config: Dict[str, Any], at: datetime) -> datetime:
    """The UTC instant the window holding ``at`` ends (the next local
    ``quietHoursEnd`` strictly after ``at``). ``at`` itself when there is no
    window."""
    window = _quiet_window(source_config)
    if window is None:
        return at
    _start, end, zone = window
    local = at.astimezone(zone)
    target = local.replace(hour=end // 60, minute=end % 60, second=0, microsecond=0)
    if target <= local:
        target = (target + timedelta(days=1)).replace(hour=end // 60, minute=end % 60)
    return target.astimezone(timezone.utc)


def defer_past_quiet_hours(source_config: Dict[str, Any], at: datetime) -> datetime:
    """``at`` moved to the window end when it lands inside the window."""
    if in_quiet_hours(source_config, at):
        return quiet_hours_end(source_config, at)
    return at


def _with_stored_quiet_hours(
    stored: Optional[Dict[str, Any]], clean: Dict[str, Any]
) -> Dict[str, Any]:
    """A save that did not send the window (an older client) keeps the stored
    one - a task save replaces ``source_config`` wholesale otherwise."""
    if "quietHoursEnabled" in clean or not isinstance(stored, dict):
        return clean
    kept = {k: stored[k] for k in QUIET_HOURS_KEYS if k in stored}
    return {**clean, **kept}


def _validate_quiet_hours(
    raw: Dict[str, Any], cleaned: Dict[str, Any], errors: Dict[str, str]
) -> None:
    """Carried only when sent (an older client / a document feed keeps the
    keys absent = no window). Times are checked whenever the window is on;
    a switched-off window keeps whatever valid times it has."""
    if raw.get("quietHoursEnabled") is None:
        return
    enabled = raw.get("quietHoursEnabled") is True
    start = str(raw.get("quietHoursStart") or "").strip()
    end = str(raw.get("quietHoursEnd") or "").strip()
    zone_name = str(raw.get("quietHoursTimezone") or "").strip() or DEFAULT_QUIET_HOURS_TIMEZONE
    if enabled:
        if not _TIME_RE.match(start):
            errors["quietHoursStart"] = "Enter the start of the off hours as HH:MM."
        if not _TIME_RE.match(end):
            errors["quietHoursEnd"] = "Enter the end of the off hours as HH:MM."
        elif start == end:
            errors["quietHoursEnd"] = "The off hours must end at a different time than they start."
    if _zone(zone_name) is None:
        errors["quietHoursTimezone"] = "Choose a valid time zone."
    cleaned["quietHoursEnabled"] = enabled
    cleaned["quietHoursStart"] = start if _TIME_RE.match(start) else None
    cleaned["quietHoursEnd"] = end if _TIME_RE.match(end) else None
    cleaned["quietHoursTimezone"] = zone_name


class EtlValidationError(AutocountServiceError):
    """A task save rejected per field (AC-22-11) - the HTTP layer renders
    ``422 {fieldErrors}``."""

    def __init__(self, field_errors: Dict[str, str]):
        super().__init__("The task could not be saved. Fix the highlighted fields.")
        self.field_errors = field_errors


@dataclass(frozen=True)
class SqlConnectionView:
    """Flat + snake-free on purpose: the wire names ARE these names."""

    id: str
    name: str
    dialect: str
    database: str


@dataclass(frozen=True)
class SqlSchemaView:
    connection_id: str
    dialect: str
    database: str
    tree: SqlSchemaTree


class EtlStateError(AutocountServiceError):
    """The task is not in a state where this action makes sense (409).

    Deliberately NOT a 422: the request is well-formed, the TASK is simply
    somewhere else (already active, never previewed, a run still in flight).
    ``running_run_id`` is set on the in-flight case so the surface can link
    straight to the run rather than telling the operator to go hunt for it.
    """

    def __init__(self, message: str, *, running_run_id: Optional[str] = None):
        super().__init__(message)
        self.running_run_id = running_run_id


class PreviewUnavailable(AutocountServiceError):
    """The dry run itself failed (a transport / contract fault talking to the
    consumer). The gate must SHOW this and refuse to offer Activate - nobody
    activates blind. Nothing was written either way.

    ``message`` is what the operator reads (the router's 502 ``detail``): the
    generic sentence PLUS what the consumer said (``Consumer said: HTTP <n>
    <snippet>``) or why it could not be reached (``Consumer unreachable:
    <ExcClass>: <text>``). ``status_code`` / ``consumer_detail`` keep the
    parts separately for logs and tests. Prod 2026-09-06: the fixed sentence
    alone left the operator no way to tell a 504 from an unknown SO failure.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        consumer_detail: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.consumer_detail = consumer_detail


class EtlAnchorError(AutocountServiceError):
    """Sorento could not resolve the company anchor (Appendix A6/A7).

    A TASK-level configuration fault carrying its code, never a per-record
    failure - the records are fine, the company wiring is not.
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass
class EtlTaskView:
    company_id: str
    entity_type: str
    etl_status: str
    activated_at: Optional[datetime]
    source_config: Dict[str, Any] = field(default_factory=dict)
    # sprint-5/08 (AC-08-30) - which fetch implementation this task saves as
    # (``sql_db`` | ``autocount_http``). Defaults to ``sql_db`` for a
    # never-configured entity (the editor's own create-time default).
    source_impl: str = SOURCE_IMPL_SQL_DB
    # ── read-only task state (plan 22 S2, all stamped server-side) ───────────
    # The SAVED query's result column names, from the validation preview every
    # PUT runs - so the Mapping tab offers them without re-running the query.
    result_columns: List[str] = field(default_factory=list)
    # The SAVED lineQuery's result columns (sprint-5/02, AC-02-06) - the
    # Mapping tab's Line-fields source picker + save-time gate. Empty until
    # the line query has previewed clean at least once.
    line_result_columns: List[str] = field(default_factory=list)
    # The activate-once gate (AC-22-18). CLEARED by every config save: a
    # preview of a superseded query must never unlock Activate.
    last_preview_at: Optional[datetime] = None
    # The last preview's genuinely-``failed`` count (S5 review SHOULD-FIX 4b) -
    # NOT ``retryable`` (a legitimate dependency-order carry-over stays fine).
    # ``activate_task`` refuses while this is truthy.
    last_preview_failed_count: Optional[int] = None
    last_run_at: Optional[datetime] = None
    last_run_error: Optional[str] = None
    last_run_error_code: Optional[str] = None
    # SS-KNOCKOFFS-NULL-KEY 2b - the last finished run's consumer sends / failed
    # sends (``ac_sync_run.requests`` / ``requests_failed``); None = no run.
    last_run_requests: Optional[int] = None
    last_run_requests_failed: Optional[int] = None
    # ── what still waits (SS-REPUSH-ALL) ─────────────────────────────────────
    # The rows the next pushes take, all of them; 0 for a task that never sends
    # by itself (pull, vendor API).
    waiting_to_send: int = 0
    # ``repush_progress.state_of``; None = no re-push was ever pressed.
    repush: Optional[Dict[str, Any]] = None
    # When sending goes on, set only while it is held back (off hours).
    send_resumes_at: Optional[datetime] = None
    # The last run's own error, set only when it sent none although some wait,
    # or when the read of a re-push failed.
    send_error: Optional[str] = None
    # ── schedule (plan 22 S3, AC-22-12/13) ───────────────────────────────────
    next_incremental_at: Optional[datetime] = None
    next_reconcile_at: Optional[datetime] = None
    # ── continuation (plan sprint-5/03 S1/S4, AC-03-03/21) ───────────────────
    initial_load: Optional[Dict[str, Any]] = None
    # sprint-5/08 (AC-08-33/AC-08-20 S5) - non-null ONLY for a `brand` task on
    # a Sorento-sink company whose consumer does not yet accept brands:
    # ``{"version": <float|None>, "requiredVersion": 2.3}``. Drives the
    # Review & Activate banner ("Consumer contract 2.2 - brands land when 2.3
    # is deployed") without the operator having to run Preview first.
    brand_contract_gate: Optional[Dict[str, Any]] = None
    # AUTOCOUNT-LOAD-STRATEGY s6 - "About N pages per run -> about X min" under
    # the task's own "Pause between pages", from THIS task's last good run.
    page_run_hint: Optional[Dict[str, Any]] = None
    # sprint-5/10 (AC-10-10) - ``push`` (today's behaviour) or ``pull``.
    delivery_mode: str = DELIVERY_MODE_PUSH
    # sprint-5/10 (AC-10-69) - the GENERALISED replacement for
    # ``brand_contract_gate`` above (which stays, untouched, for `brand`):
    # ``{entity, version, requiredVersion}``, non-null whenever THIS
    # entity's own contract gate has something to say. `brand_contract_gate`
    # is folded in by VALUE (never removed from the wire - the frontend type
    # still reads it; its rename is a later slice).
    contract_gate: Optional[Dict[str, Any]] = None
    # plan 13 (AC-13-30) - `stock_balance` ONLY: `null` = Push may be
    # chosen; the existing `stock_push_gate_error` shape when the consumer
    # contract is shut (`{"version", "requiredVersion"}`, `"reason":
    # "config_error"` kept when present); `{"reason": "no_snapshot"}` when
    # the contract is open but the task (created in `pull`) holds no
    # READY, unexpired snapshot to seed a first push from. `null` for
    # every other entity. The Schedule tab reads ONLY this field to decide
    # whether Push is offered - no hardcoded entity list (D18).
    push_gate: Optional[Dict[str, Any]] = None
    # sprint-5/10 review round 4 (SF-4) - the COMBINED, POST-GROUP schema a
    # combine-carrying task's own output rows carry (``groupBy + carry +
    # measures[].alias``, ``http_source.combine.combine_output_columns``);
    # ``[]`` when no combine step is configured. ADDITIVE alongside
    # ``result_columns`` above, never a replacement for it: the Source tab's
    # raw/lookup pickers still need the PRE-combine set, but the Mapping
    # tab's source picker for a combine-carrying task needs THIS one - a
    # combined row never carries its pre-combine raw/lookup columns at all
    # (AC-10-80). Wiring the Mapping tab's picker onto this field is a
    # separate FE slice; this field only makes the schema available.
    combine_output_columns: List[str] = field(default_factory=list)
    # sprint-5/11 (AC-11-23/27) - the id of this task's IN-FLIGHT preview
    # job, if any (``AcEntityConfig.preview_job_id``). Lets a remounted
    # editor re-attach to a running Test/Run-preview job. ``None`` = no
    # preview in flight.
    preview_job_id: Optional[str] = None
    # plan 33 - the failure-alert settings (defaults filled in) + the open
    # incident, if any (AC-33-11/12).
    alert_settings: Dict[str, Any] = field(default_factory=dict)
    open_incident: Optional[Any] = None


@dataclass
class EtlRepushView:
    """``repush_task``'s result (plan sprint-5/07, AC-07-13..19) - deliberately
    NOT an `EtlTaskView`: the route clears change tracking only, it does not
    return the whole task."""

    cleared_count: int
    next_reconcile_at: Optional[datetime]
    status: str


def default_source_config(entity_type: str, *, today: Optional[date] = None) -> Dict[str, Any]:
    """The draft a never-configured entity starts from (the editor is the
    create surface). Documents get today's from-date + a line-query slot +
    the S5 line/ref column slots (all null until the operator picks them)."""
    document = is_document_entity(entity_type)
    return {
        "connectionId": None,
        "query": "",
        "lineQuery": "" if document else None,
        "keyColumns": [],
        "watermarkColumn": None,
        "comparedColumns": [],
        "fromDate": (today or date.today()).isoformat() if document else None,
        "docDateColumn": None,
        # sprint-5/02 (AC-02-11) - a document task's optional header filter,
        # authored ONLY via the AutocountFormulaBuilder (never a free-text
        # field). The three line/ref column pickers this slot used to sit
        # beside (`lineKeyColumn`/`lineProductColumn`/`lineWarehouseColumn`)
        # are GONE - a document's line fields are persisted `ac_field_mapping`
        # rows now (AC-02-01), not source_config picks.
        "filterFormula": None,
        "incrementalMinutes": (
            DEFAULT_DOCUMENT_INCREMENTAL_MINUTES
            if document and entity_type not in AR_SNAPSHOT_ENTITY_TYPES
            else DEFAULT_INCREMENTAL_MINUTES
        ),
        "reconcileMode": RECONCILE_MODE_DAILY_AT,
        "reconcileHours": None,
        "reconcileAt": DEFAULT_RECONCILE_AT,
        "reconcileTimezone": DEFAULT_RECONCILE_TIMEZONE,
        # SS-QUIET-HOURS (owner 9 Nov, card Q1) - a suggested night window,
        # pre-filled but switched off.
        "quietHoursEnabled": False,
        "quietHoursStart": DEFAULT_QUIET_HOURS_START,
        "quietHoursEnd": DEFAULT_QUIET_HOURS_END,
        "quietHoursTimezone": DEFAULT_QUIET_HOURS_TIMEZONE,
    }


def default_http_source_config() -> Dict[str, Any]:
    """The draft an ``autocount_http`` task starts from - the OWN shape
    (sprint-5/08, AC-08-30): never merged onto ``default_source_config``'s
    SQL keys, so a never-saved SQL key (``query``/``keyColumns``/...) never
    round-trips onto an HTTP task's wire config."""
    return {
        "connectionId": None,
        "path": "",
        "keyFields": [],
        "watermarkField": None,
        "comparedFields": [],
        "distinctOf": None,
        "incrementalMinutes": DEFAULT_INCREMENTAL_MINUTES,
        "reconcileMode": RECONCILE_MODE_DAILY_AT,
        "reconcileHours": None,
        "reconcileAt": DEFAULT_RECONCILE_AT,
        "reconcileTimezone": DEFAULT_RECONCILE_TIMEZONE,
        # SS-QUIET-HOURS (owner 9 Nov, card Q1) - a suggested night window,
        # pre-filled but switched off.
        "quietHoursEnabled": False,
        "quietHoursStart": DEFAULT_QUIET_HOURS_START,
        "quietHoursEnd": DEFAULT_QUIET_HOURS_END,
        "quietHoursTimezone": DEFAULT_QUIET_HOURS_TIMEZONE,
    }


def _clean_list(value: Any) -> List[str]:
    if not isinstance(value, (list, tuple)):
        return []
    out: List[str] = []
    for item in value:
        text = str(item or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _normalize_combine_for_demote(combine: Any) -> Optional[Dict[str, Any]]:
    """NIT (iv, review round 4) - the S3 demote comparison below is a
    genuine identity/hash check (AC-10-80), never a literal byte-for-byte
    diff: an OMITTED optional list key (``"round"`` not sent at all) and an
    EXPLICIT empty one (``"round": []``) mean exactly the same thing ("no
    rounding configured") and must never register as a change on their
    own. Drops every key whose value is ``None`` or an empty list before
    comparing, so only a GENUINE combine edit ever demotes."""
    if not isinstance(combine, dict):
        return None
    return {key: value for key, value in combine.items() if value is not None and value != []}


def _stock_push_gate_message(entity_type: str, gate: Dict[str, Any], clause: str) -> str:
    """sprint-5/10 S5b review round 5 (N4) - the ONE place
    ``CompanyService.stock_push_gate_error``'s refusal becomes operator
    copy, shared by `set_delivery_mode` and `activate_task` so the two
    surfaces never drift (``clause`` is what follows "before it can " -
    "push" there, "be activated in push mode" here). ``gate["reason"] ==
    "config_error"`` (the connection's config/credentials could not even be
    CHECKED - a decrypt fault, a missing consumer connection) gets a
    DISTINCT message from an old/unreachable contract - conflating the two
    would tell an operator with a perfectly fine, merely-outdated Sorento
    contract to go fix their connection instead."""
    if gate.get("reason") == "config_error":
        return (
            f"'{entity_type}' cannot {clause} - this company's Sorento "
            f"connection configuration or credentials could not be checked. "
            f"Fix the connection and try again."
        )
    return (
        f"'{entity_type}' needs Sorento contract {gate['requiredVersion']} "
        f"with stock balances advertised before it can {clause}."
    )


def _clean_int(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def seconds_cadence_allowed(entity_type: str, *, has_watermark: bool) -> bool:
    """A seconds cadence needs a document entity the CRM waits on (not the AR
    snapshot), a watermark (a no-watermark walk re-reads everything - 5-min
    floor), and the docs queue (else a 30 s job queues behind stock/product)."""
    from app.config import settings

    return (
        has_watermark
        and is_document_entity(entity_type)
        and entity_type not in AR_SNAPSHOT_ENTITY_TYPES
        and bool((settings.autocount_docs_queue or "").strip())
    )


def validate_schedule(
    raw: Dict[str, Any],
    *,
    has_watermark: bool,
    watermark_noun: str = "column",
    allow_seconds: bool = False,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """The ONE schedule rule set (AC-22-12): incremental floor (1 min with a
    watermark, ``MIN_INCREMENTAL_MINUTES_NO_WATERMARK`` without), reconcile
    ``interval`` (>= ``MIN_RECONCILE_HOURS``) or ``dailyAt`` (``HH:MM`` UTC).

    Shared by the SQL task, the HTTP task and the document feeds (sprint-5/19)
    so a cadence is validated identically wherever it is configured. Returns
    the cleaned ``{incrementalMinutes, reconcileMode, reconcileHours,
    reconcileAt}`` plus a ``fieldErrors`` map.
    """
    errors: Dict[str, str] = {}
    minutes = _clean_int(raw.get("incrementalMinutes"))
    floor = MIN_INCREMENTAL_MINUTES if has_watermark else MIN_INCREMENTAL_MINUTES_NO_WATERMARK
    if minutes is None:
        errors["incrementalMinutes"] = "Enter the incremental interval in minutes."
        minutes = DEFAULT_INCREMENTAL_MINUTES
    elif minutes < floor:
        errors["incrementalMinutes"] = (
            f"At least {floor} minute{'s' if floor != 1 else ''}"
            + (f" without a watermark {watermark_noun}." if not has_watermark else ".")
        )

    mode = str(raw.get("reconcileMode") or "").strip()
    hours: Optional[int] = None
    at: Optional[str] = None
    if mode not in RECONCILE_MODES:
        errors["reconcileMode"] = "Choose how to reconcile: every N hours or daily at a time."
        mode = RECONCILE_MODE_DAILY_AT
    elif mode == RECONCILE_MODE_INTERVAL:
        hours = _clean_int(raw.get("reconcileHours"))
        if hours is None:
            errors["reconcileHours"] = "Enter the reconcile interval in hours."
        elif hours < MIN_RECONCILE_HOURS:
            errors["reconcileHours"] = f"At least {MIN_RECONCILE_HOURS} hour."
    else:
        at = str(raw.get("reconcileAt") or "").strip() or None
        if at is None or not _TIME_RE.match(at):
            errors["reconcileAt"] = "Enter the daily reconcile time as HH:MM."

    cleaned: Dict[str, Any] = {
        "incrementalMinutes": minutes,
        "reconcileMode": mode,
        "reconcileHours": hours,
        "reconcileAt": at,
    }
    # SS-SO-FAST-QUEUE - carried only when sent: a save that never names a
    # zone (an older client, a document feed) keeps the key absent, so the
    # task keeps its legacy UTC reading rather than silently moving.
    seconds = _clean_int(raw.get("incrementalSeconds"))
    if raw.get("incrementalSeconds") not in (None, "") and seconds is None:
        errors["incrementalSeconds"] = "Enter the incremental interval in seconds."
    elif seconds is not None:
        if not allow_seconds:
            errors["incrementalSeconds"] = (
                "Seconds are available only for document tasks with a watermark."
            )
        elif seconds < MIN_INCREMENTAL_SECONDS:
            errors["incrementalSeconds"] = f"At least {MIN_INCREMENTAL_SECONDS} seconds."
        elif seconds > MAX_INCREMENTAL_SECONDS:
            errors["incrementalSeconds"] = f"At most {MAX_INCREMENTAL_SECONDS} seconds."
        else:
            cleaned["incrementalSeconds"] = seconds
    zone_name = str(raw.get("reconcileTimezone") or "").strip()
    if zone_name:
        if _zone(zone_name) is None:
            errors["reconcileTimezone"] = "Choose a valid time zone."
        else:
            cleaned["reconcileTimezone"] = zone_name
    _validate_quiet_hours(raw, cleaned, errors)
    return cleaned, errors


# A document task's row-hash population (`ac_row_hash`) is a diff baseline
# for the *exact* set of headers `query`+`fromDate`+`filterFormula` can ever
# return. Narrowing any of these (or `keyColumns`, which changes what a hash
# row's own identity even means) makes a header that merely fell OUT of the
# new, narrower scope look identical - to the next reconcile's `known -
# current_refs` diff - to one AutoCount genuinely deleted (F1, sprint-5/02
# review round). Schedule-only fields (interval/reconcile timing) never
# change what the task's population IS, so they are deliberately excluded -
# clearing hashes on every save would defeat the whole point of reconcile
# (every save would re-add everything as a fresh "ADD", masking real edits).
POPULATION_DEFINING_KEYS = frozenset(
    {"fromDate", "query", "lineQuery", "keyColumns", "filterFormula"}
)


def validate_source_config(
    entity_type: str,
    raw: Dict[str, Any],
    columns: Optional[Dict[str, str]],
    *,
    line_columns: Optional[Dict[str, str]] = None,
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """Normalise + validate a task's ``source_config`` (AC-22-11/12).

    ``columns`` = ``{name: type}`` from a FRESH preview of ``query`` (None when
    no preview exists - blank query / no connection). Column picks are checked
    against it; a pick with no preview to check against is an error on the
    query, not a silent accept.

    ``line_columns`` (plan 22 S5, documents only) - the SAME shape from a
    FRESH preview of ``lineQuery`` (a sample ``:doc_key`` bound). Accepted for
    call-site compatibility with ``EtlService.update_task`` (which still
    stores it on the task as ``line_result_columns``, AC-02-06); no longer
    used to validate the removed line/ref column pickers (sprint-5/02,
    AC-02-05 - a document's line fields are persisted ``ac_field_mapping``
    rows now, validated by ``CompanyService.replace_mapping``, not here).

    Returns ``(clean, field_errors)``. Pure - no DB, no source. The caller
    (``EtlService.update_task``) resolves the connection, runs both previews
    and guards both queries itself, then merges its own errors in.
    """
    errors: Dict[str, str] = {}
    document = is_document_entity(entity_type)

    connection_id = str(raw.get("connectionId") or "").strip() or None
    query = normalize_statement(str(raw.get("query") or ""))
    line_query_raw = raw.get("lineQuery")
    line_query = normalize_statement(str(line_query_raw or "")) if document else None
    key_columns = _clean_list(raw.get("keyColumns"))
    watermark = str(raw.get("watermarkColumn") or "").strip() or None
    compared = _clean_list(raw.get("comparedColumns"))

    #     !!  BL-SS-087 - THE WATERMARK COLUMN CAN NEVER DOUBLE AS A KEY
    #         COLUMN.  !!
    # A value that is GUARANTEED to change on every update (that is the
    # entire point of a watermark) can never also be part of what makes a
    # row the "same" row - a task saved with keyColumns=["AutoKey",
    # "LastModified"] mints a "new" ref on every reconcile for the same
    # real-world record (the ac_sim ref-drift finding). Checked unconditional
    # of whether the query has ever previewed - this is a pure config-shape
    # defect, not a column-existence question.
    if watermark is not None and watermark in key_columns:
        errors["keyColumns"] = (
            "The watermark column cannot be part of the key - refs would "
            "change on every update."
        )

    # ── columns vs the fresh preview ─────────────────────────────────────────
    picked = bool(key_columns or watermark or compared)
    if picked and columns is None:
        errors["query"] = "Test a query first - the picked columns are checked against its result."
    elif columns is not None:
        missing = [c for c in key_columns if c not in columns]
        if missing:
            errors["keyColumns"] = f"Not in the query result: {', '.join(missing)}."
        if watermark is not None:
            if watermark not in columns:
                errors["watermarkColumn"] = f"'{watermark}' is not in the query result."
            elif not is_orderable_type(columns[watermark]):
                errors["watermarkColumn"] = (
                    f"'{watermark}' is {columns[watermark]} - the watermark must be a "
                    f"date/time or numeric column."
                )
        missing = [c for c in compared if c not in columns]
        if missing:
            errors["comparedColumns"] = f"Not in the query result: {', '.join(missing)}."
    # Compared columns never include a key (a key change is a new record).
    compared = [c for c in compared if c not in key_columns]

    # ── documents: line query + from-date + filter formula (S5, sprint-5/02) ─
    from_date: Optional[str] = None
    doc_date_column: Optional[str] = None
    fingerprint_query: Optional[str] = None
    # Never blank-required (a document with no filter simply stages every
    # header, today's behaviour).
    filter_formula = str(raw.get("filterFormula") or "").strip() or None
    if document and filter_formula:
        #     !!  A FILTER FORMULA MUST PARSE AGAINST WHAT IT WILL RUN OVER.  !!
        # (F2/B3, sprint-5/02 review round - the security review's SHOULD-FIX
        # F2 and the code review's B3.) `evaluate_row_filter` used to fail
        # OPEN silently on any parse error, citing THIS check as the reason
        # it was safe to - except this check never existed, so an
        # unparseable or unknown-variable filter saved clean and silently
        # kept every header, forever, with no visible sign the PO/SPO split
        # (or any other filter) was disabled. Parsed here with the SAME
        # fold-matched known-variable set `evaluate_row_filter` resolves at
        # run time (`known_filter_variables`), so a save-time PASS here is a
        # genuine guarantee the run-time filter can resolve every name it
        # references.
        if columns is None:
            errors["filterFormula"] = (
                "Test a query first - the filter is checked against its result."
            )
        else:
            try:
                parse_formula(filter_formula, known_filter_variables(filter_formula, columns))
            except FormulaError as exc:
                errors["filterFormula"] = str(exc)
    if document:
        raw_from = str(raw.get("fromDate") or "").strip()
        if not raw_from:
            errors["fromDate"] = "A from-date is required for documents."
        else:
            try:
                from_date = date.fromisoformat(raw_from).isoformat()
            except ValueError:
                errors["fromDate"] = "Enter the from-date as YYYY-MM-DD."

        #     !!  A DOCUMENT TASK REQUIRES A HEADER WATERMARK COLUMN.  !!
        # This is the S5 line-change-detection decision: AutoCount stamps a
        # SO/PO header's `LastModified` on ANY line edit (add/change/remove a
        # detail row), so "the header changed" IS "a line may have changed" -
        # reconcile can diff HEADER hashes only and never re-fetch every
        # document's lines to notice a line-only edit. Without a watermark
        # column there is no honest way to detect a line-only change short of
        # re-fetching every document's lines on every run, which defeats the
        # whole point of the per-header line query. Validated here (save-time
        # 422), not discovered at run-time.
        if not watermark:
            errors["watermarkColumn"] = (
                "A watermark column is required for documents - AutoCount "
                "updates a header's LastModified whenever a line changes, "
                "which is how a line-only edit is detected."
            )

        if not line_query:
            errors["lineQuery"] = "A line query is required for documents."
        else:
            try:
                assert_typed_query(line_query)
            except SqlGuardError as exc:
                errors["lineQuery"] = exc.message
            else:
                #     !!  THE LINE QUERY MUST FILTER ON :doc_key.  !!
                # (S5 review BLOCKER 1.) It runs once PER header, bound to
                # that header's key - a query with no such WHERE clause
                # previews and saves clean (SQLAlchemy silently ignores an
                # unused param), then attaches the WHOLE line table to EVERY
                # header at run time. Checked via the same compiler
                # ``sa.text()`` uses at execution, never a substring search.
                if not query_binds_param(line_query, LINE_QUERY_DOC_KEY_PARAM):
                    errors["lineQuery"] = (
                        "The line query must filter on the header's key via "
                        f"WHERE ... = :{LINE_QUERY_DOC_KEY_PARAM} - it runs once "
                        "per header, bound to that header's key, never the "
                        "whole table."
                    )

        # feat/line-fingerprint-sweep - the fingerprint query, same
        # stored-verbatim contract as `query`/`lineQuery` (normalised,
        # SELECT-only guarded). Optional: a document task with no
        # fingerprint query simply never sweeps (the plain watermark path is
        # unaffected) - never required to activate.
        raw_fingerprint = normalize_statement(str(raw.get("fingerprintQuery") or ""))
        if raw_fingerprint:
            try:
                assert_typed_query(raw_fingerprint)
            except SqlGuardError as exc:
                errors["fingerprintQuery"] = exc.message
            else:
                fingerprint_query = raw_fingerprint

        # The from-date floor applies to the document's OWN date column -
        # deliberately separate from `watermarkColumn` (LastModified drives
        # change detection, not how far back the sync looks).
        doc_date_column = str(raw.get("docDateColumn") or "").strip() or None
        if doc_date_column is None:
            errors.setdefault("docDateColumn", "Choose the document's date column.")
        elif columns is not None and doc_date_column not in columns:
            errors.setdefault(
                "docDateColumn", f"'{doc_date_column}' is not in the query result."
            )

    # ── schedule floors (AC-22-12) ───────────────────────────────────────────
    from app.config import settings

    if not (settings.autocount_docs_queue or "").strip():
        # Docs queue rolled back: a stored seconds cadence is dropped on save
        # (the task falls back to its minutes) instead of blocking every save.
        raw = {k: v for k, v in raw.items() if k != "incrementalSeconds"}
    schedule, schedule_errors = validate_schedule(
        raw,
        has_watermark=bool(watermark),
        allow_seconds=seconds_cadence_allowed(entity_type, has_watermark=bool(watermark)),
    )
    errors.update(schedule_errors)
    minutes = schedule["incrementalMinutes"]
    mode = schedule["reconcileMode"]
    hours = schedule["reconcileHours"]
    at = schedule["reconcileAt"]

    clean = {
        "connectionId": connection_id,
        "query": query,
        "lineQuery": line_query if document else None,
        "keyColumns": key_columns,
        "watermarkColumn": watermark,
        "comparedColumns": compared,
        "fromDate": from_date if document else None,
        "docDateColumn": doc_date_column if document else None,
        "filterFormula": filter_formula if document else None,
        "fingerprintQuery": fingerprint_query if document else None,
        "incrementalMinutes": minutes,
        "reconcileMode": mode,
        "reconcileHours": hours,
        "reconcileAt": at,
    }
    if "incrementalSeconds" in schedule:
        clean["incrementalSeconds"] = schedule["incrementalSeconds"]
    if "reconcileTimezone" in schedule:
        clean["reconcileTimezone"] = schedule["reconcileTimezone"]
    for key in QUIET_HOURS_KEYS:
        if key in schedule:
            clean[key] = schedule[key]
    return clean, errors


_PREVIEW_FAILED = (
    "The dry run against the consumer failed, so no prediction is available "
    "and this task cannot be activated yet. Nothing was written - resolve the "
    "consumer error first."
)


def _preview_unavailable(
    exc: BaseException, *, sink: Any, company_id: str, entity_type: str
) -> PreviewUnavailable:
    """Build the operator-facing ``PreviewUnavailable`` for a failed dry run
    and log it (WARNING, one line, with the parts a follow-up needs). The
    wording of the consumer line is ``sinks_sorento.describe_consumer_failure``
    - shared with the approve gate (``SyncService``) so both say the same
    thing. Imported lazily like every other ``sinks_sorento`` use in this
    module."""
    from ..sinks_sorento import describe_consumer_failure

    line, status, detail = describe_consumer_failure(exc, sink=sink)
    logger.warning(
        "autocount preview dry run failed: company_id=%s entity_type=%s status=%s detail=%s",
        company_id, entity_type, status, detail,
    )
    return PreviewUnavailable(
        f"{_PREVIEW_FAILED} {line}", status_code=status, consumer_detail=detail
    )


class EtlService:
    def __init__(
        self,
        db: Session,
        *,
        runtime: SqlSourceRuntime = RUNTIME,
        cache: SchemaCache = SCHEMA_CACHE,
    ):
        self.db = db
        self.runtime = runtime
        self.cache = cache
        self.connections = ConnectionRepository(db)
        self.configs = EntityConfigRepository(db)
        self.companies = CompanyService(db)

    @staticmethod
    def _read_auth(conn: Connection) -> Dict[str, str]:
        """The key headers a read of this connection carries (none without a key)."""
        try:
            return auth_read_headers(conn)
        except AuthConfigInvalid:
            raise EtlValidationError(
                {"connectionId": "The API key settings of this connection are not valid."}
            ) from None

    # ── connections ──────────────────────────────────────────────────────────

    def list_connections(self, tenant_id: str) -> List[SqlConnectionView]:
        return [
            self._connection_view(conn)
            for conn in self.connections.list_for_provider(tenant_id, SQL_DATABASE_PROVIDER_KEY)
        ]

    def _connection(self, tenant_id: str, connection_id: str) -> Connection:
        """Tenant- AND provider-scoped. A stored/posted connection id resolved
        unscoped is the polymorphic-target_id leak class (AC-22-29)."""
        conn = self.connections.get_for_provider(
            tenant_id, connection_id, SQL_DATABASE_PROVIDER_KEY
        )
        if conn is None:
            raise ConnectionNotFound("That SQL connection was not found.")
        return conn

    @staticmethod
    def _connection_view(conn: Connection) -> SqlConnectionView:
        config = conn.config_json or {}
        return SqlConnectionView(
            id=conn.id,
            name=conn.name,
            dialect=str(config.get("dbType", "")),
            database=str(config.get("database", "")),
        )

    @staticmethod
    def _credentials(conn: Connection) -> Dict[str, Any]:
        if not conn.credentials_json:
            return {}
        try:
            return decrypt_secret(conn.credentials_json)
        except InvalidToken as exc:
            raise AutocountServiceError(
                "This connection's stored credentials can no longer be decrypted. "
                "Re-enter the database password."
            ) from exc

    def _engine(self, conn: Connection):
        config = conn.config_json or {}
        credentials = self._credentials(conn)
        return self.runtime.engine_for(conn.id, config, credentials), secrets_of(config, credentials)

    # ── schema (AC-22-05) ────────────────────────────────────────────────────

    def schema(self, tenant_id: str, connection_id: str, *, refresh: bool = False) -> SqlSchemaView:
        conn = self._connection(tenant_id, connection_id)
        engine, secrets = self._engine(conn)
        config = conn.config_json or {}
        database = str(config.get("database", ""))

        def load() -> SqlSchemaTree:
            return introspect_schema(engine, database=database, secrets=secrets)

        # Cache key = the connection id; a rebuilt engine (edited config) is a
        # different fingerprint in the runtime but the same key here - an edit
        # that matters is followed by the editor's Refresh, never per keystroke.
        tree = self.cache.get(f"{tenant_id}:{conn.id}", load, refresh=refresh)
        return SqlSchemaView(
            connection_id=conn.id,
            dialect=str(config.get("dbType", "")),
            database=database,
            tree=tree,
        )

    # ── preview (AC-22-06) ───────────────────────────────────────────────────

    def preview(
        self,
        tenant_id: str,
        connection_id: str,
        query: str,
        *,
        bind_doc_key: bool = False,
        doc_key: Optional[str] = None,
    ) -> PreviewResult:
        """Run a candidate SELECT capped at 100 rows (AC-22-06).

        ``bind_doc_key`` (plan 22 S5) - a document's ``lineQuery`` carries a
        ``:doc_key`` bound param; ``True`` binds ``doc_key`` (even a blank
        sample - never real filtered data at picker-config time - is enough
        to let the query EXECUTE at all so its result COLUMNS can populate
        the line-column pickers). ``False`` runs the query driver-native
        exactly as before - a SEPARATE flag from the value itself, because an
        ordinary header-query preview also carries no ``doc_key`` and must
        NOT be treated as parameterized (a bare `None` would be ambiguous
        between the two).
        """
        conn = self._connection(tenant_id, connection_id)
        # Guard BEFORE anything touches the source (AC-22-03) - and before the
        # engine is even built.
        assert_typed_query(query)
        engine, secrets = self._engine(conn)
        params = {"doc_key": doc_key} if bind_doc_key else None
        try:
            result = run_preview(engine, query, secrets=secrets, params=params)
        except SqlSourceError as exc:
            self._record_preview(tenant_id, conn, query, status=ACTIVITY_ERROR, error=exc.message)
            raise
        self._record_preview(
            tenant_id,
            conn,
            query,
            status=ACTIVITY_SUCCESS,
            latency_ms=result.duration_ms,
            response={"rowCount": result.row_count, "truncated": result.truncated},
        )
        return result

    def _record_preview(
        self,
        tenant_id: str,
        conn: Connection,
        query: str,
        *,
        status: str,
        error: Optional[str] = None,
        latency_ms: Optional[int] = None,
        response: Optional[Dict[str, Any]] = None,
    ) -> None:
        """One Developer-Logs row per preview: dialect, a SANITISED head of the
        SQL (tenant data - never the whole text), outcome. Never raises, and
        sits at a transaction boundary (no pending writes during a preview)."""
        head = normalize_statement(query)[:_QUERY_HEAD]
        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation="sql preview",
            status=status,
            external_ref=conn.id,
            latency_ms=latency_ms,
            error_message=error,
            request={"dialect": str((conn.config_json or {}).get("dbType", "")), "sql": head},
            response=response,
        )

    # ── open REST API (sprint-5/08, AC-08-14/15) ─────────────────────────────

    def list_http_connections(self, tenant_id: str) -> List[Connection]:
        """Every tenant ``autocount`` connection, BOTH auths (AC-08-15) - the
        Source tab's API picker badges each option from this. Tenant-scoped;
        the router projects the wire shape (auth is derived, not a column)."""
        return self.connections.list_for_provider(tenant_id, PROVIDER_KEY)

    def preview_http_columns(
        self, tenant_id: str, connection_id: str, path: str, *, transport: Any = None,
    ) -> List[str]:
        """``POST /autocount/http/preview-columns`` (AC-10-05) - the lookup
        editor's own probe: just the first page's column names against ANY
        endpoint on an open connection, so the editor offers REAL remote
        columns to pick from rather than free text. Reuses the SAME
        connection + path rules the main preview already applies - the
        lookup editor can never reach an endpoint the main path could not.
        """
        conn = self.connections.get_for_provider(tenant_id, connection_id, PROVIDER_KEY)
        if conn is None or auth_mode(conn.config_json or {}) != AUTH_NONE:
            raise EtlValidationError(
                {"connectionId": "Choose an open (no-auth) AutoCount API connection."}
            )
        base_url = str((conn.config_json or {}).get("baseUrl") or "").strip()
        path_error = validate_http_path(path)
        if path_error:
            raise EtlValidationError({"path": path_error})
        # sprint-5/10 confirm-3 S1 - the SAME connection sizing a real run
        # would use (``http_source.client.connection_sizing``), so this
        # probe respects the connection's own ``requestTimeoutSeconds``
        # instead of always building its client at the bare module default.
        # sprint-5/11 (AC-11-29) - clamped to the Cloudflare-safe ceiling:
        # this is the ONE preview surface that stays synchronous (the
        # Lookups editor's inline probe), so a connection configured at the
        # full 100s ``requestTimeoutSeconds`` must never hold this single
        # request open past what Cloudflare itself would cut.
        timeout_seconds = min(
            connection_sizing(conn.config_json or {}).request_timeout_seconds,
            PREVIEW_REQUEST_TIMEOUT_CEILING_SECONDS,
        )
        try:
            result = run_http_preview(
                base_url, path, transport=transport, timeout_seconds=timeout_seconds,
                auth_headers=self._read_auth(conn), tenant_id=conn.tenant_id,
                retry_timeouts=False,
            )
        except HttpPreviewError as exc:
            raise EtlValidationError({exc.field: exc.message}) from exc
        return result.columns

    def validate_http_preview_request(
        self,
        tenant_id: str,
        connection_id: str,
        path: str,
        *,
        lookups: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """sprint-5/11 (AC-11-22) - the structural checks ``preview_http``
        already ran BEFORE touching the network (connection/auth mode, path
        shape, every lookup's own structural rule), split out so the
        preview-job start can 422 BEFORE a ``BackgroundJob`` row ever
        exists, never queued-then-failed. No network call, ever - reused
        (never duplicated) by ``preview_http`` itself below."""
        conn = self.connections.get_for_provider(tenant_id, connection_id, PROVIDER_KEY)
        if conn is None or auth_mode(conn.config_json or {}) != AUTH_NONE:
            raise EtlValidationError(
                {"connectionId": "Choose an open (no-auth) AutoCount API connection."}
            )
        path_error = validate_http_path(path)
        if path_error:
            raise EtlValidationError({"path": path_error})
        # review round 1 blocker 1(b) - every STRUCTURAL lookup rule (path,
        # alias regex, the 5-cap, empty on/fields, a duplicate alias, a
        # forward reference) runs BEFORE a single outbound request, even on
        # a never-previewed task (`source_columns=None`) - the reviewer
        # proved live that a `/../db2/itembypage` lookup path was fetched
        # with no check at all.
        clean_lookups = [dict(item) for item in (lookups or []) if isinstance(item, dict)]
        if clean_lookups:
            lookup_errors = validate_lookups(clean_lookups, None)
            if lookup_errors:
                raise EtlValidationError(lookup_errors)

    def preview_http(
        self,
        tenant_id: str,
        connection_id: str,
        path: str,
        *,
        distinct_of: Optional[List[str]] = None,
        lookups: Optional[List[Dict[str, Any]]] = None,
        combine: Optional[Dict[str, Any]] = None,
        company_id: Optional[str] = None,
        entity_type: Optional[str] = None,
        transport: Any = None,
        # sprint-5/11 review round 2 (item 5, AC-11-40) - threaded straight
        # to ``run_http_preview`` (source/lookup) and fired here for
        # ``combine`` - ``None`` (every caller before this) leaves the
        # sample exactly as it was.
        on_page: Optional[Callable[[str, int, Optional[int]], None]] = None,
    ) -> Tuple[HttpPreviewResult, Optional["EtlTaskView"]]:
        """One page-1 sample against an OPEN connection (AC-08-14).

        ``connectionId`` is tenant- AND provider-scoped and must be a no-auth
        connection - a vendor/SQL id is a 422 naming ``connectionId``, never a
        404 (the id may be perfectly real, just not usable here). When both
        ``company_id``/``entity_type`` are given, a clean result also stamps
        ``result_columns``/``last_preview_at`` on the task, tenant-scoped.

        Returns ``(HttpPreviewResult, EtlTaskView | None)`` - the second
        element is the task AFTER stamping, non-``None`` only when
        ``company_id``/``entity_type`` were both given and the config exists
        (sprint-5/08 review round 7). This is the ONE place the stamped task
        is read back, so the router's response and the caller never drift
        against what actually got committed (a separate GET raced a
        concurrent Save - review round 6's ``reload()`` bug).

        ``transport``, when given, is a FULL ``httpx.Client`` used AS-IS
        (house convention - see ``probe_open_connection``) - production
        never passes one (a real network call); the router injects a stub
        ONLY via the ``get_http_transport`` dependency override, so a test
        exercising the real ``POST /autocount/http/preview`` route never
        reaches ``autocount-wrapper.example.com`` (sprint-5/08 review round 1, B4).

        ``combine`` (sprint-5/10 S5a follow-up, AC-10-82), when given, is
        validated against THIS preview's own sampled columns + lookup
        aliases (mirroring ``lookups`` - a draft never yet saved can still
        be tested), then applied to the lookup-merged sample the SAME order
        the push path runs it in (AC-10-80). The returned ``result.rows``/
        ``columns`` become the COMBINED shape and ``result.combine_funnel``
        carries the generic counters; omitted (``None``) leaves ``result``
        exactly as a plain lookup preview would - no combine block, no
        funnel, the response unchanged.
        """
        # sprint-5/11 (AC-11-22) - the SAME structural gate the preview-job
        # start uses as its own pre-flight (never a second copy of these
        # rules). ``conn`` is re-fetched right after (one extra tenant-scoped
        # read, cheap) rather than threaded back out of the validator, which
        # would otherwise couple its signature to this method's own needs.
        self.validate_http_preview_request(tenant_id, connection_id, path, lookups=lookups)
        conn = self.connections.get_for_provider(tenant_id, connection_id, PROVIDER_KEY)
        base_url = str((conn.config_json or {}).get("baseUrl") or "").strip()
        clean_lookups = [dict(item) for item in (lookups or []) if isinstance(item, dict)]
        # sprint-5/10 confirm-3 S1 - the SAME connection sizing a real run
        # would use (``http_source.client.connection_sizing``); a preview
        # against a connection with a raised ``requestTimeoutSeconds`` used
        # to always time out at the bare module default instead.
        timeout_seconds = connection_sizing(conn.config_json or {}).request_timeout_seconds
        try:
            result = run_http_preview(
                base_url,
                path,
                distinct_of=distinct_of,
                lookups=clean_lookups,
                transport=transport,
                timeout_seconds=timeout_seconds,
                auth_headers=self._read_auth(conn),
                tenant_id=conn.tenant_id,
                on_page=on_page,
            )
        except HttpPreviewError as exc:
            raise EtlValidationError({exc.field: exc.message}) from exc

        # ── combine (sprint-5/10 S5a follow-up, AC-10-82) - runs AFTER every
        # lookup and BEFORE the response is built, mirroring the push path's
        # own stage order (AC-10-80: identity and the row hash both run on
        # the COMBINED rows, so the preview grid must show the same thing a
        # real run would produce, never the pre-combine sample) ───────────
        if combine is not None:
            lookup_alias_names = effective_result_columns([], clean_lookups)
            # review round 3 (AC-10-76) - the ONE place the save-time
            # boolean-type gate for a require/drop formula has real sample
            # DATA to check against (a real task save never does - there is
            # no stored sample, only column names): the SAME sampled rows
            # ``apply_combine`` is about to reduce.
            combine_errors = validate_combine(
                combine, result.raw_columns, lookup_alias_names, sample=result.rows
            )
            if combine_errors:
                raise EtlValidationError(combine_errors)
            rows_in = len(result.rows)
            # review round 3 (S4) - a drop formula that raises at RUNTIME
            # over the sample (never caught by the sample-based type check
            # above, which skips a row a formula merely raised on) must
            # 422 with the failing rule named, never bubble into a bare
            # 500 - the funnel is a preview, not a live run.
            # review round 4 (SF-1) - widened to a numeric measure's own
            # runtime ``TransformError`` (AC-10-76's own "a runtime
            # non-numeric still raises the normal named TransformError"
            # text - the sample-based numeric check can be clean and a
            # DIFFERENT sample row still non-numeric): ``CombineMeasureError``
            # carries the measure's own list index, so this keys the 422 to
            # ``combine.measures[i].source`` exactly like a drop-rule
            # failure keys to ``combine.drop[i].formula`` - never a bare
            # 500 for a preview.
            if on_page is not None:
                on_page("combine", 1, None)
            try:
                combine_result = apply_combine(result.rows, combine)
            except CombineDropError as exc:
                raise EtlValidationError(
                    {f"combine.drop[{exc.index}].formula": str(exc)}
                ) from exc
            except CombineMeasureError as exc:
                raise EtlValidationError(
                    {f"combine.measures[{exc.index}].source": str(exc)}
                ) from exc
            except TransformError as exc:
                # No known call site raises a bare (non-Combine*) TransformError
                # out of `apply_combine` today - kept as a fail-closed 422,
                # never a 500, should one ever be added.
                raise EtlValidationError({"combine": str(exc)}) from exc
            dropped = combine_result.metadata.get("dropped") or {}
            rows_out = len(combine_result.rows)
            # Every dropped bucket is exactly ONE group (drop runs over the
            # GROUPED rows, AC-10-79) - the group count survives regardless
            # of which drop rule (if any) later removed it.
            groups = rows_out + sum(bucket.get("count", 0) for bucket in dropped.values())
            result.combine_funnel = {
                "rowsIn": rows_in,
                "excludedCount": combine_result.metadata.get("excludedCount", 0),
                "groups": groups,
                "droppedByRule": {
                    name: bucket.get("count", 0) for name, bucket in dropped.items()
                },
                "rowsOut": rows_out,
                "roundedCount": combine_result.metadata.get("roundedCount", 0),
            }
            # review round 5 (R5-A) - captured BEFORE `result.columns` is
            # overwritten below: raw + lookup aliases (`result.columns` at
            # this point, unchanged since `run_http_preview`) plus the
            # combine's OWN `computed` alias names (in declared order,
            # de-duplicated) - everything a `groupBy`/`measures[].source`/
            # `require`/`drop` formula may reference, i.e. the pre-GROUP
            # schema, never the post-group `combineOutputColumns` shape.
            pre_combine_columns = list(result.columns)
            for spec in combine.get("computed") or []:
                if not isinstance(spec, dict):
                    continue
                alias = spec.get("alias")
                if alias and alias not in pre_combine_columns:
                    pre_combine_columns.append(str(alias))
            result.pre_combine_columns = pre_combine_columns

            # The combined, POST-GROUP schema - groupBy + carry + measure
            # aliases, in that declared order, de-duplicated. ONE shared
            # helper (review round 3, B1) - the same projection
            # ``HttpApiSource.__init__`` now derives its compared-column
            # set from, so the preview grid, the Mapping tab's picker and
            # the row hash can never drift against one another.
            result.columns = combine_output_columns(combine)
            result.rows = combine_result.rows

        task_view: Optional["EtlTaskView"] = None
        if company_id and entity_type:
            self.companies.get(tenant_id, company_id)  # tenant-scope guard
            config = self.configs.get(tenant_id, company_id, entity_type)
            if config is not None:
                # review round 1b - STORE the raw main-endpoint columns
                # ONLY (never the alias-merged wire shape); every consumer
                # that needs the alias derives it via
                # ``lookups.effective_result_columns`` at read time, so the
                # save-time collision check (``validate_lookups``) always
                # compares against a genuinely raw set with no carve-out.
                config.result_columns = list(result.raw_columns)
                config.last_preview_at = datetime.now(timezone.utc)
                self.db.commit()
                task_view = self._task_view(
                    company_id, entity_type, config, tenant_id=tenant_id
                )
        return result, task_view

    # ── task (AC-22-11) ──────────────────────────────────────────────────────

    def _require_task_entity(self, tenant_id: str, company_id: str, entity_type: str):
        company = self.companies.get(tenant_id, company_id)  # CompanyNotFound
        if entity_type not in ETL_ENTITY_TYPES:
            raise EntityConfigNotFound(
                f"'{entity_type}' is not an entity a database task can extract."
            )
        return company

    def _last_run_sends(
        self, tenant_id: Optional[str], company_id: str, entity_type: str,
    ) -> Dict[str, Optional[int]]:
        """The last FINISHED run's consumer sends / failed sends (one indexed
        read on ``ix_ac_sync_run_finished``); a skipped tick (no outcome) or a
        still-open run is not "the last run"."""
        empty: Dict[str, Optional[int]] = {
            "last_run_requests": None, "last_run_requests_failed": None, "last_run_sent": None,
        }
        if tenant_id is None:
            return empty
        row = (
            self.db.query(
                AcSyncRun.requests, AcSyncRun.requests_failed,
                AcSyncRun.pushed_count, AcSyncRun.deleted_count,
            )
            .filter(
                AcSyncRun.tenant_id == tenant_id,
                AcSyncRun.company_id == company_id,
                AcSyncRun.entity_type == entity_type,
                AcSyncRun.finished_at.isnot(None),
                AcSyncRun.outcome.isnot(None),
            )
            .order_by(AcSyncRun.finished_at.desc())
            .first()
        )
        if row is None:
            return empty
        return {
            "last_run_requests": row[0],
            "last_run_requests_failed": row[1],
            "last_run_sent": int(row[2] or 0) + int(row[3] or 0),
        }

    def _send_status(
        self,
        company_id: str,
        entity_type: str,
        config: Optional[AcEntityConfig],
        *,
        last_run_sent: Optional[int],
        now: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """What still waits, how far the re-push is, and what holds it back."""
        if (
            config is None
            or config.source_impl not in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
            or config.delivery_mode == DELIVERY_MODE_PULL
        ):
            return {}
        from ..sync import AUTOCOUNT_SYNC

        now = now or datetime.now(timezone.utc)
        waiting = StagedRecordRepository(self.db).count_pending_for_entity(
            config.tenant_id, company_id, entity_type, job_type=AUTOCOUNT_SYNC
        )
        watermark = WatermarkRepository(self.db).get(config.tenant_id, company_id, entity_type)
        repush = repush_progress.state_of(
            watermark.cursor_json if watermark is not None else None
        )
        if config.etl_status == ETL_STATUS_DRAFT:
            repush = None  # nothing runs for a draft
        active = config.etl_status == ETL_STATUS_ACTIVE
        # A read that failed after the press; an older error is not about it.
        read_failed = (
            repush is not None
            and repush["state"] == repush_progress.REPUSH_READING
            and config.last_run_at is not None
            and repush["started_at"] is not None
            and config.last_run_at >= repush["started_at"]
        )
        return {
            "waiting_to_send": waiting,
            "repush": repush,
            "send_resumes_at": (
                self._held_back_until(config, now) if active and waiting else None
            ),
            "send_error": (
                config.last_run_error
                if active and (waiting or read_failed) and last_run_sent == 0
                else None
            ),
        }

    def _held_back_until(self, config: AcEntityConfig, now: datetime) -> Optional[datetime]:
        """When the next run is allowed, if it is held back past the task's own
        interval (its off hours, or the CRM's office hours: the sweep parks
        ``next_incremental_at`` there). ``None`` while a run is going."""
        schedule = self._schedule_source_config(config)
        runs = [config.next_reconcile_at]
        if config.next_incremental_at is not None:
            runs.append(
                defer_past_quiet_hours(schedule, max(config.next_incremental_at, now))
            )
        due = min((at for at in runs if at is not None), default=None)
        if due is None or due <= now:
            return None
        open_schedule = {**schedule, "quietHoursEnabled": False}
        usual, _reconcile = self.next_run_times(open_schedule, now=now)
        if not in_quiet_hours(schedule, now) and due <= usual + timedelta(minutes=1):
            return None
        from ..sync import AUTOCOUNT_SYNC

        running = SyncJobRepository(self.db).first_unfinished(
            config.tenant_id, AUTOCOUNT_SYNC, config.company_id, config.entity_type
        )
        return due if running is None else None

    def get_task(self, tenant_id: str, company_id: str, entity_type: str) -> EtlTaskView:
        self._require_task_entity(tenant_id, company_id, entity_type)
        config = self.configs.get(tenant_id, company_id, entity_type)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def _task_view(
        self,
        company_id: str,
        entity_type: str,
        config: Optional[AcEntityConfig],
        *,
        tenant_id: Optional[str] = None,
    ) -> EtlTaskView:
        source_impl = (
            (config.source_impl if config is not None else None) or SOURCE_IMPL_SQL_DB
        )
        # Stored keys win; new keys fall back to the draft defaults so an
        # older document always round-trips whole. An HTTP task starts from
        # its OWN defaults (AC-08-30) - never the SQL shape's keys, so a
        # stray SQL key never round-trips onto an HTTP task's wire config.
        merged = (
            default_http_source_config()
            if source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
            else default_source_config(entity_type)
        )
        if config is not None and isinstance(config.source_config, dict):
            merged.update(config.source_config)
            # SS-SO-FAST-QUEUE (crew browser pass) - a task SAVED before the
            # zone existed runs on UTC (the scheduler reads the stored
            # config), so it must also DISPLAY UTC: never fill the new-task
            # MYT default into a stored config that lacks the key. Only a
            # never-saved draft shows (and on first save stores) MYT.
            if config.source_config and "reconcileTimezone" not in config.source_config:
                merged["reconcileTimezone"] = None
        sends = self._last_run_sends(
            tenant_id or (config.tenant_id if config is not None else None),
            company_id, entity_type,
        )
        last_run_sent = sends.pop("last_run_sent")
        return EtlTaskView(
            company_id=company_id,
            entity_type=entity_type,
            etl_status=(config.etl_status if config is not None else None) or ETL_STATUS_DRAFT,
            activated_at=config.activated_at if config is not None else None,
            source_config=merged,
            source_impl=source_impl,
            # review round 1b - the WIRE resultColumns is the task read
            # shape: stored raw columns + the configured lookups' own
            # aliases (AC-10-05's intent - the Mapping tab's source picker,
            # the key/watermark/compared pickers and the default
            # comparedFields all read THIS, never the bare stored value).
            # ``merged.get('lookups')`` is only ever populated for an HTTP
            # task (the SQL shape's defaults carry no such key).
            result_columns=effective_result_columns(
                config.result_columns if config is not None else None,
                merged.get("lookups"),
            ),
            line_result_columns=[
                str(c)
                for c in ((config.line_result_columns if config is not None else None) or [])
            ],
            last_preview_at=config.last_preview_at if config is not None else None,
            last_preview_failed_count=(
                config.last_preview_failed_count if config is not None else None
            ),
            last_run_at=config.last_run_at if config is not None else None,
            last_run_error=config.last_run_error if config is not None else None,
            last_run_error_code=(
                config.last_run_error_code if config is not None else None
            ),
            **sends,
            **self._send_status(
                company_id, entity_type, config, last_run_sent=last_run_sent
            ),
            next_incremental_at=(
                config.next_incremental_at if config is not None else None
            ),
            next_reconcile_at=(
                config.next_reconcile_at if config is not None else None
            ),
            initial_load=self._initial_load(company_id, entity_type, config),
            brand_contract_gate=self._brand_contract_gate(tenant_id, company_id, entity_type),
            delivery_mode=(
                (config.delivery_mode if config is not None else None) or DELIVERY_MODE_PUSH
            ),
            contract_gate=self._contract_gate(tenant_id, company_id, entity_type),
            push_gate=self._push_gate(tenant_id, company_id, entity_type, config),
            # review round 4 (SF-4) - derived from THIS task's own stored
            # (or draft-default) ``combine``, the SAME helper the save path
            # and the preview route already derive it from - never a second
            # computation that could drift.
            combine_output_columns=combine_output_columns(merged.get("combine")),
            preview_job_id=config.preview_job_id if config is not None else None,
            alert_settings=resolve_alert_settings(
                config.source_config if config is not None else None
            ),
            open_incident=(
                TaskIncidentRepository(self.db).get_open(tenant_id, config.id)
                if config is not None and tenant_id is not None
                else None
            ),
            page_run_hint=(
                task_page_run_hint(self.db, config)
                if config is not None and source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
                else None
            ),
        )

    def _brand_contract_gate(
        self, tenant_id: Optional[str], company_id: str, entity_type: str
    ) -> Optional[Dict[str, Any]]:
        """AC-08-33/AC-08-20 S5 - gated to `brand` only, so the overwhelming
        majority of task-view reads (every other entity) never touch the
        network here. `tenant_id` absent (no call site should ever omit it,
        but the keyword stays optional so an unrelated future caller of
        `_task_view` cannot be forced to thread one through) reads as "not
        provable", same as an unreachable consumer."""
        if entity_type != ENTITY_BRAND or tenant_id is None:
            return None
        try:
            company = self.companies.get(tenant_id, company_id)
        except Exception:  # noqa: BLE001 - advisory only, never blocks the read
            return None
        return self.companies.brand_contract_gate(tenant_id, company)

    def _contract_gate(
        self, tenant_id: Optional[str], company_id: str, entity_type: str
    ) -> Optional[Dict[str, Any]]:
        """sprint-5/10 (AC-10-69) - the GENERALISED probe, gated to the
        entities ``CompanyService.contract_gate`` actually knows about
        (``brand``/``product`` today) so every other entity's task-view read
        never touches the network, same reasoning as ``_brand_contract_gate``
        above."""
        if tenant_id is None:
            return None
        try:
            company = self.companies.get(tenant_id, company_id)
        except Exception:  # noqa: BLE001 - advisory only, never blocks the read
            return None
        return self.companies.contract_gate(tenant_id, company, entity_type)

    def _push_gate(
        self,
        tenant_id: Optional[str],
        company_id: str,
        entity_type: str,
        config: Optional[AcEntityConfig],
    ) -> Optional[Dict[str, Any]]:
        """plan 13 (AC-13-30) - gated to `stock_balance` only, so every
        other entity's task-view read never touches the network here
        (same reasoning as `_brand_contract_gate`/`_contract_gate` above).

        Review round 2 S2 fix: "already pushing" is checked FIRST, before
        the contract probe - a task ALREADY in push mode must keep
        offering the toggle (Pull is ALWAYS a valid rollback) even if the
        consumer contract regresses AFTER the flip. That regression still
        signals through the task's own `contractGate` banner and a
        `CONTRACT_GATE` run failure (`auto_push`'s own refusal, AC-13-06)
        - never through `pushGate`, which exists to gate the FLIP itself,
        not an already-flipped task. Contract, then snapshot, is still the
        ordering for a task NOT yet pushing - the same one
        `set_delivery_mode` enforces (AC-13-31), so the two never disagree
        about which prerequisite is "the" blocker."""
        if entity_type != ENTITY_STOCK_BALANCE or tenant_id is None:
            return None
        if config is not None and config.delivery_mode == DELIVERY_MODE_PUSH:
            return None
        try:
            company = self.companies.get(tenant_id, company_id)
        except Exception:  # noqa: BLE001 - advisory only, never blocks the read
            return None
        gate = self.companies.stock_push_gate_error(tenant_id, company)
        if gate is not None:
            return gate
        if not self._has_ready_snapshot(tenant_id, company_id, entity_type):
            return {"reason": "no_snapshot"}
        return None

    def _has_ready_snapshot(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> bool:
        """Whether at least one READY, unexpired snapshot exists for this
        (company, entity) triple right now - the push gate for stock
        (AC-13-31), never disagreeing with `_seed_baseline_if_empty` about
        whether SOME snapshot to flip from exists (the gate answers "does
        one exist at all"; the seed below picks the latest one - review
        round 2 coordinator ruling, D9 revised). Review round 2 B2 fix: an
        EXISTS-only repository call (`PullSnapshotRepository.has_ready`),
        never a full row union - this is called on EVERY stock task view
        GET, so loading up to ~12k refs per snapshot just to answer a
        boolean turned every GET into an N+1 scaling with extract size."""
        return PullSnapshotRepository(self.db).has_ready(
            tenant_id, company_id, entity_type, datetime.now(timezone.utc)
        )

    def _ready_snapshot_source_refs(
        self, tenant_id: str, company_id: str, entity_type: str, now: datetime
    ) -> Dict[str, str]:
        """plan 13 (AC-13-32, D9) - revised in review round 2, coordinator
        ruling, latest snapshot only. Delegates to `PullSnapshotRepository.
        latest_ready_source_refs` (Service -> Repository layering: a
        service must never hold a raw `self.db.query(...)`) - the SINGLE
        latest-`extracted_at` READY, unexpired snapshot, never the union of
        every ready snapshot. The runbook has the owner Pull + Confirm
        immediately before flipping, so the latest snapshot IS the
        confirmed baseline; an older snapshot's extra refs must never leak
        into the seed. Kept as a thin, tenant-scoped wrapper so
        `_seed_baseline_if_empty` below needs no import of its own."""
        return PullSnapshotRepository(self.db).latest_ready_source_refs(
            tenant_id, company_id, entity_type, now
        )

    def _initial_load(
        self, company_id: str, entity_type: str, config: Optional[AcEntityConfig]
    ) -> Optional[Dict[str, Any]]:
        """The paged pass in progress, if any (plan sprint-5/03, AC-03-21) -
        derived straight from ``AcWatermark.cursor_json["pass"]``, never a
        second source of truth. A task never configured (or a company whose
        watermark row was never created because it has never run) has none.
        """
        if config is None:
            return None
        watermark = WatermarkRepository(self.db).get(config.tenant_id, company_id, entity_type)
        if watermark is None:
            return None
        cursor = watermark.cursor_json if isinstance(watermark.cursor_json, dict) else {}
        pass_state = cursor.get("pass")
        # ``None`` once no pass is OPEN (AC-03-21) - never configured, a
        # guard failure cleared it, or the last one simply completed. The
        # underlying ``cursor_json.pass.complete`` flag is left ``true``
        # rather than removed (``sync.py``'s run loop) so a later run of the
        # SAME mode is provably starting a FRESH pass, not resuming a
        # finished one - this is just the second reader of that one flag.
        if not isinstance(pass_state, dict) or pass_state.get("complete"):
            return None
        return {
            "complete": bool(pass_state.get("complete")),
            "pagesDone": int(pass_state.get("pagesDone") or 0),
            # Scoped to the pass itself, not the shared top-level cursor
            # mark (``sync.py``'s run loop writes both) - a stale mark left
            # by a DIFFERENT, already-finished pass kind must never read as
            # this pass's progress.
            "lastMark": pass_state.get("mark"),
            "kind": pass_state.get("kind"),
        }

    def _probe_incremental_wrap(
        self, engine, secrets: List[str], query: str, watermark_column: str
    ) -> None:
        """Execute the ACTUAL runtime statement shape once, capped, read-only
        (S2 review BLOCKER 2).

        ``SqlDbSource`` always runs an incremental (or mark-less initial)
        fetch as a derived-table wrap (``build_incremental_wrap`` - the SAME
        function, so this probes exactly what a real run would send). The
        ORDER-BY-stripping fix closes the one KNOWN-bad shape; this probe is
        the safety net for whatever it does not cover (an unaliased
        ``COUNT(*)`` or a duplicate column name - MSSQL error 8155, a query
        paired with ``OFFSET``/``FETCH`` we deliberately leave un-stripped) -
        so a wrap-incompatible query is a 422 on SAVE, never a run-time
        surprise the first time the task actually fires. Capped to 1 row via
        the SAME per-dialect rewriter the query preview uses (``wrap_preview``)
        so validating a huge table costs a bounded fetch, not a full extract.
        A dedicated method (not inlined) so a test can stub it without a real
        MSSQL/MySQL driver.
        """
        quoted = engine.dialect.identifier_preparer.quote(watermark_column)
        probe_sql = wrap_preview(
            build_incremental_wrap(query, quoted, None), engine.dialect.name, 1
        )
        with open_readonly(engine, timeout_s=QUERY_TIMEOUT_SECONDS, secrets=secrets) as conn:
            conn.execute(sa.text(probe_sql)).close()

    def _probe_document_wrap(
        self,
        engine,
        secrets: List[str],
        query: str,
        watermark_column: str,
        doc_date_column: str,
    ) -> None:
        """Document counterpart of ``_probe_incremental_wrap`` (S6 review
        SHOULD-FIX 3).

        A document task's real run NEVER executes ``build_incremental_wrap``
        - ``SqlDbSource._statement`` always builds ``build_document_header_wrap``
        for a document entity (the SAME derived-table wrap PLUS the always-on
        ``fromDate`` floor on ``docDateColumn``, plan 22 S5). Probing the
        plain shape at save time proves nothing about the shape that will
        actually run - a header query whose SELECT list survives the simple
        wrap can still be rejected once the date predicate/column joins it
        (an ambiguous/duplicate column the date comparison now touches, for
        instance). So a document entity is probed with THIS exact shape,
        mark-less (matching an initial load), with a harmless SAMPLE
        ``:from_date`` (today - never real data) bound the same way the real
        run binds it. Capped to 1 row via the SAME per-dialect
        ``wrap_preview`` rewriter the plain probe and the query preview use.
        """
        quoted_watermark = engine.dialect.identifier_preparer.quote(watermark_column)
        quoted_date = engine.dialect.identifier_preparer.quote(doc_date_column)
        probe_sql = wrap_preview(
            build_document_header_wrap(query, quoted_watermark, quoted_date, None),
            engine.dialect.name,
            1,
        )
        with open_readonly(engine, timeout_s=QUERY_TIMEOUT_SECONDS, secrets=secrets) as conn:
            conn.execute(sa.text(probe_sql), {"from_date": date.today()}).close()

    # ── HTTP task (sprint-5/08, AC-08-12/13/16/28/30) ─────────────────────────

    def _validate_http_config(
        self,
        tenant_id: str,
        raw: Dict[str, Any],
        *,
        existing_result_columns: Optional[List[str]],
        existing_lookups: Optional[List[Dict[str, Any]]] = None,
        existing_key_fields: Optional[List[str]] = None,
        existing_combine: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """Normalise + validate an ``autocount_http`` task's ``source_config``
        (AC-08-13). ONE envelope with the SQL shape - a stray SQL key on the
        raw payload is simply not copied into ``clean`` (dropped, never a
        422). ``existing_result_columns`` is the task's CURRENT stored
        ``result_columns`` (from the last ``/autocount/http/preview`` call
        that named this task, RAW main-endpoint columns only as of review
        round 1b) - ``None`` when it has never been previewed, in which
        case key/watermark picks are accepted un-checked (nothing to check
        against yet) rather than refused. ``existing_lookups`` is the
        task's CURRENTLY STORED ``lookups`` (review round 1 should-fix 4) -
        what a client that omits ``lookups`` on the wire keeps.
        ``existing_key_fields`` is the task's CURRENTLY STORED ``keyFields``
        (review round 2 fix 1b) - what the PREVIOUS default ``comparedFields``
        would have been computed from, so a save can tell "the incoming
        comparedFields still equals the old default" apart from "the
        operator customised it". ``existing_combine`` is the task's
        CURRENTLY STORED ``combine`` (sprint-5/10 S5a, AC-10-76/80) - what a
        client that omits ``combine`` on the wire keeps, mirroring
        ``existing_lookups`` exactly.
        """
        errors: Dict[str, str] = {}

        connection_id = str(raw.get("connectionId") or "").strip() or None
        if connection_id:
            conn = self.connections.get_for_provider(tenant_id, connection_id, PROVIDER_KEY)
            if conn is None or auth_mode(conn.config_json or {}) != AUTH_NONE:
                errors["connectionId"] = (
                    "Choose an open (no-auth) AutoCount API connection of this tenant."
                )
                connection_id = None
        else:
            errors["connectionId"] = "Choose an open (no-auth) AutoCount API connection."

        path = str(raw.get("path") or "").strip()
        if not path:
            errors["path"] = "Enter the endpoint path."
        else:
            # S4 (sprint-5/08 review round 1) - the SAME rule set the
            # preview route now applies (``validate_http_path``), so a path
            # can never pass save-time validation and then fail differently
            # (or not at all) against the preview endpoint.
            path_error = validate_http_path(path)
            if path_error:
                errors["path"] = path_error

        # ── lookups (sprint-5/10, AC-10-01, R9) ───────────────────────────────
        # review round 1 should-fix 4 - the wire key is optional: omitted
        # (`None`) KEEPS whatever is already stored (a client that does not
        # round-trip the field must never silently wipe a saved lookup); an
        # EXPLICIT `[]` clears it.
        raw_lookups = raw.get("lookups")
        if raw_lookups is None:
            lookups: List[Dict[str, Any]] = [dict(item) for item in (existing_lookups or [])]
        elif isinstance(raw_lookups, list):
            lookups = [dict(item) for item in raw_lookups if isinstance(item, dict)]
        else:
            lookups = []
        # review round 1 blocker 1(a) - runs UNCONDITIONALLY: path, alias
        # regex, the 5-cap, empty on/fields, a duplicate alias and a forward
        # reference never need `existing_result_columns` at all; only the
        # "local is known" and "collides with a source column" checks stay
        # skipped pre-preview (`validate_lookups`'s own docstring).
        # review round 1b / round 2 fix 2 - checked against the TOLERANT
        # raw set (`stored_raw_columns`), never the bare stored value, so a
        # row stamped by the OLD (pre-round-1b) preview - which merged an
        # alias straight into `result_columns` - never 422s against its own
        # alias. Built from the task's EXISTING STORED lookups, never the
        # INCOMING ones: using the incoming list let a BRAND-NEW lookup's
        # own alias strip itself out of the tolerance and reopen AC-10-01's
        # save-time collision check - a new lookup aliased the same as a
        # genuine stored raw column (e.g. `Description`) saved clean,
        # even though it would still fail loudly at preview/run time.
        raw_columns_for_validation = (
            stored_raw_columns(existing_result_columns, existing_lookups)
            if existing_result_columns is not None
            else None
        )
        for key, message in validate_lookups(lookups, raw_columns_for_validation).items():
            errors[key] = message

        # review round 1b - the alias set THIS save's lookups would
        # produce, for the key/watermark rule below: an alias may never be
        # a key or watermark field, because a lookup MISS leaves it ABSENT
        # (AC-10-02) - a keyed row with a miss could never be identified,
        # and a watermarked row with a miss could never advance the mark.
        alias_names = set(effective_result_columns([], lookups))

        # ── combine (sprint-5/10 S5a, AC-10-76/80, R11) ────────────────────
        # Mirrors `lookups`'s own round-trip contract, with one necessary
        # difference (R5-B, review round 5): `lookups` is a LIST, so it
        # already has a third wire value (`[]`) distinct from "omitted"
        # (`None`) to mean "explicit clear"; `combine` is a nullable OBJECT,
        # so an explicit `null` and an omitted key would otherwise both
        # decode to the SAME Python `None`. The KEY's presence itself is
        # therefore the signal: genuinely ABSENT (`"combine" not in raw` -
        # the router strips it when the wire never sent it, since
        # `model_dump()` would otherwise always emit it defaulted) KEEPS
        # whatever is already stored; an EXPLICIT `null` (`"combine" in raw`
        # and `raw["combine"] is None` - the Combine-rows switch turned
        # OFF) CLEARS it outright; an explicit object REPLACES it (including
        # an invalid `{}` - "no combine configured" and "an explicitly
        # empty combine" are deliberately NOT the same thing,
        # `validate_combine` 422s the latter for its missing `groupBy`).
        # Validated against THIS save's own raw source columns and THIS
        # save's own lookup aliases - a combine formula may name any lookup
        # the SAME request configures.
        raw_combine = raw.get("combine")
        if "combine" not in raw:
            combine: Optional[Dict[str, Any]] = (
                dict(existing_combine) if isinstance(existing_combine, dict) else None
            )
            combine_for_validation: Any = combine
        elif raw_combine is None:
            combine = None
            combine_for_validation = None
        elif isinstance(raw_combine, dict):
            combine = dict(raw_combine)
            combine_for_validation = combine
        else:
            # S1 (review round 3) - a malformed non-dict `combine` (e.g. an
            # array) is NOT silently treated as "no combine configured":
            # the RAW value is passed to `validate_combine`, so its own
            # "The combine step must be an object." 422 is reachable - the
            # previous code dropped it here, before `validate_combine` ever
            # saw it. `combine` itself still collapses to `None` for every
            # downstream computation below (`combine_group_by`, key
            # derivation, the compared-column schema, the demote check) -
            # none of those may ever call `.get()` on a non-dict - and the
            # malformed value can never reach `clean`/persistence anyway:
            # `errors` is non-empty below, so the whole save is rejected.
            combine = None
            combine_for_validation = raw_combine
        for key, message in validate_combine(
            combine_for_validation, raw_columns_for_validation, sorted(alias_names)
        ).items():
            errors[key] = message

        # AC-10-80 - when a combine step is configured its `groupBy` IS the
        # task's key fields, derived, never separately typed.
        combine_group_by = (
            [str(c) for c in (combine.get("groupBy") or [])] if combine is not None else []
        )

        if combine_group_by:
            # The Source tab's key picker becomes READ-ONLY chips: even a
            # plausible-looking client-submitted `keyFields` is overridden,
            # and the "choose at least one key field"/"not in the last
            # preview" rules do not apply (a combine groupBy column is
            # typically a COMPUTED alias that can never appear in
            # `result_columns`).
            key_fields = combine_group_by
            distinct_of = _clean_list(raw.get("distinctOf")) or None
            # S2 (review round 3) - `distinctOf` short-circuits BEFORE
            # combine ever runs (`HttpApiSource.fetch_changes`'s own
            # `if self.distinct_of:` branch), so the two together save
            # clean and then silently skip the combine step at every real
            # run - a save-time 422, not a runtime surprise nobody sees.
            if distinct_of:
                errors["combine"] = (
                    "A distinct-values task cannot also use Combine rows."
                )
        else:
            key_fields = _clean_list(raw.get("keyFields"))
            distinct_of = _clean_list(raw.get("distinctOf")) or None
            # NIT (iii, review round 4) - `combine_group_by` is empty here
            # for TWO different reasons: "no combine step configured at
            # all" (the normal manual-key flow, `raw_combine is None`) or
            # "a combine WAS submitted but is itself invalid" (S1: a
            # non-dict `combine`; or a dict whose own `groupBy` failed
            # validation). In the second case a missing `keyFields` is not
            # a SEPARATE operator mistake - the operator meant the combine
            # step to derive the keys - so the redundant "choose at least
            # one key field" is suppressed while `combine`'s own error(s)
            # already name the real problem.
            combine_itself_invalid = raw_combine is not None and any(
                key == "combine" or key.startswith("combine.") for key in errors
            )
            if not key_fields:
                if not combine_itself_invalid:
                    errors["keyFields"] = "Choose at least one key field."
            elif distinct_of and key_fields != ["value"]:
                errors["keyFields"] = (
                    "A distinct-values field can only key on 'value'."
                )
            else:
                aliased_keys = [c for c in key_fields if c in alias_names]
                if aliased_keys:
                    errors["keyFields"] = (
                        f"'{aliased_keys[0]}' comes from a lookup, which can be absent "
                        f"on a miss - choose a source column."
                    )
                elif existing_result_columns is not None:
                    missing = [c for c in key_fields if c not in existing_result_columns]
                    if missing:
                        errors["keyFields"] = (
                            f"Not in the last preview: {', '.join(missing)}. Test the "
                            f"endpoint first."
                        )

        watermark_field = str(raw.get("watermarkField") or "").strip() or None
        if watermark_field and watermark_field in alias_names:
            errors["watermarkField"] = (
                f"'{watermark_field}' comes from a lookup, which can be absent on "
                f"a miss - choose a source column."
            )
        elif (
            watermark_field
            and existing_result_columns is not None
            and watermark_field not in existing_result_columns
        ):
            errors["watermarkField"] = f"'{watermark_field}' is not in the last preview."

        # review round 2 fix 1 - AC-10-06 on the REAL save path: the
        # DEFAULT comparedFields (operator left it blank) is computed
        # against the union of raw columns + configured lookup aliases,
        # never the bare raw `existing_result_columns` - otherwise a
        # previewed-then-saved task PERSISTS an explicit list missing the
        # alias, and that non-empty list narrows the run-time effective set
        # back down (an enrich-only value change would never register as
        # `updated`).
        # review round 3 (B1) - a combine-carrying task's compared-column
        # baseline is the COMBINE OUTPUT SCHEMA (`groupBy + carry +
        # measures[].alias`), never the pre-combine raw+lookup set: a
        # combined row does not carry its raw/lookup source columns at all
        # (AC-10-80), so comparing against them hashes columns that are
        # always absent and an explicit `comparedFields` pick (e.g.
        # `["qty"]`, a measure alias) would otherwise be PRUNED to `[]` by
        # `compared_columns_for`'s own configured-intersect-available rule
        # - silently discarding the operator's own choice. Mirrors
        # `HttpApiSource.__init__`'s identical fix exactly, so a save and a
        # run can never derive two different compared-column sets for the
        # SAME combine config.
        new_effective_columns = (
            combine_output_columns(combine) if combine_group_by
            else effective_result_columns(existing_result_columns, lookups)
        )
        configured_compared = _clean_list(raw.get("comparedFields"))
        # review round 2 fix 1b - a client that round-trips the PREVIOUSLY
        # PERSISTED default list unchanged must not have it treated as an
        # operator customisation forever after: if the incoming
        # comparedFields equals what the PREVIOUS default would have been
        # (previous effective columns minus the PREVIOUS key fields,
        # order-insensitive), it is still "default" - recompute it fresh
        # against the NEW effective columns/keys. A genuinely customised
        # list (different from the previous default) wins untouched;
        # `compared_columns_for`'s own configured-intersect-available
        # already prunes a name no longer in the effective set, the SAME
        # silent-drop behaviour an unknown configured column always had.
        if existing_result_columns is not None and configured_compared:
            # B1, mirrored for the PREVIOUS save's own effective columns -
            # the task's previously stored `combine` (if any) determines
            # what the previous default was actually computed from, the
            # SAME rule `new_effective_columns` above just applied to THIS
            # save's `combine`.
            previous_combine_group_by = (
                [str(c) for c in (existing_combine.get("groupBy") or [])]
                if isinstance(existing_combine, dict)
                else []
            )
            previous_effective_columns = (
                combine_output_columns(existing_combine) if previous_combine_group_by
                else effective_result_columns(existing_result_columns, existing_lookups)
            )
            previous_default = set(
                compared_columns_for(
                    configured=[],
                    result_columns=previous_effective_columns,
                    key_columns=existing_key_fields or [],
                )
            )
            if set(configured_compared) == previous_default:
                configured_compared = []
        compared_fields = compared_columns_for(
            configured=configured_compared,
            result_columns=new_effective_columns or configured_compared,
            key_columns=key_fields,
        )

        # ── schedule floors (AC-22-12, reused verbatim) ──────────────────────
        schedule, schedule_errors = validate_schedule(
            raw, has_watermark=bool(watermark_field), watermark_noun="field"
        )
        errors.update(schedule_errors)
        minutes = schedule["incrementalMinutes"]
        mode = schedule["reconcileMode"]
        hours = schedule["reconcileHours"]
        at = schedule["reconcileAt"]

        clean = {
            "connectionId": connection_id,
            "path": path,
            "keyFields": key_fields,
            "watermarkField": watermark_field,
            "comparedFields": compared_fields,
            "distinctOf": distinct_of,
            "incrementalMinutes": minutes,
            "reconcileMode": mode,
            "reconcileHours": hours,
            "reconcileAt": at,
            "lookups": lookups,
            "combine": combine,
        }
        if "reconcileTimezone" in schedule:
            clean["reconcileTimezone"] = schedule["reconcileTimezone"]
        for key in QUIET_HOURS_KEYS:
            if key in schedule:
                clean[key] = schedule[key]
        return clean, errors

    def _update_http_task(
        self, tenant_id: str, company_id: str, entity_type: str, raw: Dict[str, Any]
    ) -> EtlTaskView:
        """Draft-save an ``autocount_http`` task (AC-08-13/16/28/30).

        Deliberately NO network call here - the SQL path's "fresh preview on
        every save" discipline would mean a live GET to a customer's server
        on every keystroke-driven save; the open API's Test button
        (``/autocount/http/preview``) is the one place that talks to the
        source, and it is what stamps ``result_columns``/``last_preview_at``
        (AC-08-14). A save therefore only validates the STATIC shape, keeps
        (or seeds) the mapping and demotes an active task whose identity
        changed (AC-08-28) - never an SQL engine, never an HTTP request.
        """
        self._require_task_entity(tenant_id, company_id, entity_type)
        if entity_type not in HTTP_CAPABLE_ENTITY_TYPES:
            # Nit (sprint-5/08 review round 2) - the refusal is about the
            # ENTITY the operator picked, never the path they typed (which
            # is not even read for an entity with no open REST API route at
            # all) - blame `entityType`.
            raise EtlValidationError(
                {"entityType": f"'{entity_type}' has no open REST API route."}
            )

        config = self.configs.get(tenant_id, company_id, entity_type)
        existing_result_columns = (
            list(config.result_columns)
            if config is not None and config.result_columns
            else None
        )
        existing_lookups = (
            [
                dict(item)
                for item in (config.source_config.get("lookups") or [])
                if isinstance(item, dict)
            ]
            if config is not None and isinstance(config.source_config, dict)
            else []
        )
        # review round 2 fix 1b - the PREVIOUSLY saved key fields, so
        # `_validate_http_config` can recompute what the previous DEFAULT
        # comparedFields would have been.
        existing_key_fields = (
            [str(c) for c in (config.source_config.get("keyFields") or [])]
            if config is not None and isinstance(config.source_config, dict)
            else []
        )
        # sprint-5/10 S5a - the task's CURRENTLY STORED `combine`, what a
        # client that omits `combine` on the wire keeps (mirrors
        # `existing_lookups` exactly).
        existing_combine = (
            dict(config.source_config.get("combine"))
            if config is not None
            and isinstance(config.source_config, dict)
            and isinstance(config.source_config.get("combine"), dict)
            else None
        )
        # sprint-5/10 S5b review round 5 (S3, AC-10-40/41/84) - "the owner
        # configures nothing": when NOTHING is stored yet AND this save's
        # own raw payload is silent on `combine` (mirrors the round-trip
        # contract above - an operator's own explicit `combine` on the
        # wire, even a deliberately invalid `{}`, is never overridden),
        # seed it from the entity's HTTP preset - the SAME seed-if-absent
        # contract `preset.lookups` already gets below (AC-08-16), just
        # applied HERE, BEFORE validation, since `combine.groupBy` derives
        # the REQUIRED `keyFields` (AC-10-80) and a fresh stock task submits
        # none: a bare "add this entity" request must not 422 for a missing
        # manual key pick the operator was never asked to make.
        # `copy.deepcopy` for the SAME reason the lookups seed uses it below
        # - never share the module-level preset's own nested lists across
        # tenants. A no-op for every entity whose preset carries no
        # `combine` (every entity but stock today).
        # R5-B (review round 5) - also gated on the wire key being genuinely
        # ABSENT (never sent at all), not merely ``None``: an EXPLICIT
        # ``"combine": null`` (the Combine-rows switch turned OFF) must
        # CLEAR, never be silently re-seeded back from the preset.
        # confirm round 2 (item 3) - and gated on the entity row being
        # CREATED, which is the only moment "the owner configured nothing"
        # can be true. Neither ``existing_combine is None`` (confirm round 5)
        # nor "the stored config has no ``combine`` key" (B-2) can say that:
        # a plan-08 HTTP row predates the field entirely, so a BARE save of
        # one seeded the preset behind the operator's back - rewriting the
        # derived ``keyFields`` and demoting an ACTIVE task to draft with
        # nothing changed. An existing row switching ``db``/``api`` -> http
        # is seeded by the FE itself (``task-editor-view.tsx``'s
        # ``onSourceKindChange``), so it arrives here with an explicit
        # ``combine`` on the wire.
        if config is None and "combine" not in raw:
            preset_for_combine_seed = HTTP_PRESETS.get(entity_type)
            if preset_for_combine_seed is not None and preset_for_combine_seed.combine:
                existing_combine = copy.deepcopy(dict(preset_for_combine_seed.combine))
        clean, errors = self._validate_http_config(
            tenant_id,
            raw,
            existing_result_columns=existing_result_columns,
            existing_lookups=existing_lookups,
            existing_key_fields=existing_key_fields,
            existing_combine=existing_combine,
        )
        # Plan 33 - the failure-alert settings ride the same save.
        alert_keys, alert_errors = validate_alert_settings(
            raw, config.source_config if config is not None else None
        )
        for key, message in alert_errors.items():
            errors.setdefault(key, message)
        # AUTOCOUNT-LOAD-STRATEGY s6 - the task's own "Pause between pages":
        # blank = the connection's value; a save that does not send the key
        # (an older client) keeps the stored one.
        own_pause: Optional[float] = None
        if "pagePauseSeconds" in raw:
            own_pause, pause_error = clean_page_pause(raw.get("pagePauseSeconds"))
            if pause_error:
                errors.setdefault("pagePauseSeconds", pause_error)
        elif config is not None and isinstance(config.source_config, dict):
            own_pause, _ = clean_page_pause(config.source_config.get("pagePauseSeconds"))
        if errors:
            raise EtlValidationError(errors)

        previous_source_config: Optional[Dict[str, Any]] = (
            dict(config.source_config)
            if config is not None and isinstance(config.source_config, dict)
            else None
        )
        previous_source_impl = config.source_impl if config is not None else None

        if config is None:
            config = self.configs.add(
                AcEntityConfig(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    sync_mode=SYNC_MODE_SCHEDULED_REVIEW,
                    source_impl=SOURCE_IMPL_AUTOCOUNT_HTTP,
                    initial_load=INITIAL_LOAD_FULL,
                    enabled=True,
                    etl_status=ETL_STATUS_DRAFT,
                    # AC-10-15 - a FRESH stock_balance task is created in
                    # PULL mode, never the column's own 'push'
                    # server_default: push has no route to succeed on at
                    # all until Sorento serves 2.5. Every other entity keeps
                    # the column's own default (explicit here only to make
                    # the carve-out visible, not to change their behaviour).
                    delivery_mode=(
                        DELIVERY_MODE_PULL
                        if entity_type == ENTITY_STOCK_BALANCE
                        else DELIVERY_MODE_PUSH
                    ),
                )
            )

        #     !!  AC-08-28: sourceImpl/connectionId/path change on an ACTIVE
        #         task demotes it to draft - hashes are KEPT.  !!
        demote = False
        if previous_source_impl is not None and previous_source_impl != SOURCE_IMPL_AUTOCOUNT_HTTP:
            demote = True
        elif previous_source_config is not None and (
            previous_source_config.get("connectionId") != clean.get("connectionId")
            or previous_source_config.get("path") != clean.get("path")
        ):
            demote = True
        # AC-10-80 - a combine step's `groupBy` IS the task's identity (the
        # SAME rule AC-08-28 already applies to connectionId/path): changing
        # it changes both `source_ref` and the row hash of every row, so it
        # demotes an ACTIVE task exactly like a connection/path change does.
        # S3 (review round 3) - widened from `groupBy` alone to the WHOLE
        # combine object: a `measures`/`round`/`drop`/`computed`/`require`/
        # `carry` edit changes the ROW HASH of every combined row just as
        # surely as a `groupBy` edit changes its identity (AC-10-80's own
        # text - "editing the combine config changes both the identity and
        # the hash of every row"), and the first reconcile after a
        # measures-only edit must report genuine updates, never silently
        # reuse a hash computed under the OLD combine shape. Saving the
        # SAME combine object again (dict equality - key order never
        # matters) is not a change - no demote.
        if not demote and previous_source_config is not None:
            previous_combine_norm = _normalize_combine_for_demote(
                previous_source_config.get("combine")
            )
            new_combine_norm = _normalize_combine_for_demote(clean.get("combine"))
            if previous_combine_norm != new_combine_norm:
                demote = True

        config.source_impl = SOURCE_IMPL_AUTOCOUNT_HTTP
        clean = _with_stored_quiet_hours(config.source_config, clean)
        clean.pop("pagePauseSeconds", None)
        if own_pause is not None:
            clean["pagePauseSeconds"] = own_pause
        config.source_config = {**clean, **alert_keys}
        if demote and config.etl_status == ETL_STATUS_ACTIVE:
            config.etl_status = ETL_STATUS_DRAFT

        # Every save invalidates the activation gate (AC-22-18 parity) - the
        # operator must Test again before Activate/re-activate.
        config.last_preview_at = None
        config.last_preview_failed_count = None
        if config.etl_status == ETL_STATUS_ACTIVE:
            # ``next_run_times`` reads the SQL key name - translated so an
            # active HTTP task's schedule floor still reflects whether it
            # carries a watermark.
            config.next_incremental_at, config.next_reconcile_at = self.next_run_times(
                {**clean, "watermarkColumn": clean.get("watermarkField")},
                now=datetime.now(timezone.utc),
            )

        #     !!  FIRST CLEAN SAVE SEEDS THE HTTP PRESET (AC-08-16).  !!
        # Only when the entity's mapping is still completely empty (an
        # operator who already started mapping, or a second save, is never
        # re-seeded) - the same seed-if-absent contract every other preset
        # in this module follows. ``columns=None`` (no live preview here)
        # seeds every row ENABLED, matching "nothing proven wrong yet".
        if self.companies.mappings.count(tenant_id, company_id, entity_type) == 0:
            seed_http_preset_mapping(
                self.db, tenant_id, company_id, entity_type, columns=None
            )
            # sprint-5/10 (AC-10-04) - the SAME seed-if-absent gate seeds
            # ``source_config.lookups`` too, so the owner's ItemUOM lookup
            # needs zero configuration on a fresh product task. Never
            # re-applied once the operator has saved any lookups of their
            # own (an empty list IS "none saved yet" here, mirroring the
            # mapping-row seed's own "still completely empty" gate).
            preset = HTTP_PRESETS.get(entity_type)
            if preset is not None and preset.lookups and not config.source_config.get("lookups"):
                # review round 1 nit - `copy.deepcopy`, not a shallow
                # `dict(lookup)`: the nested `on`/`fields` lists were still
                # the SAME list/dict objects as the module-level preset, so
                # an in-place mutation anywhere downstream would corrupt
                # every OTHER tenant's freshly-seeded task sharing them.
                config.source_config = {
                    **config.source_config,
                    "lookups": copy.deepcopy(list(preset.lookups)),
                }

        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def update_task(
        self, tenant_id: str, company_id: str, entity_type: str, raw: Dict[str, Any]
    ) -> EtlTaskView:
        """Draft-save the task's ``source_config`` (AC-22-11).

        Order matters: (1) tenant-scope the company + entity; (2) resolve the
        connection tenant+provider scoped; (2b) refuse a connection whose OWN
        database does not match the company's (S2 review SHOULD-FIX 6); (3)
        static-guard the query; (4) run a FRESH preview so column picks are
        checked against what the query actually returns (and the query
        itself is proven to execute); (5) normalise + validate the rest; (6)
        with a watermark column and no errors so far, PROBE the exact
        incremental statement shape the real run will execute (BLOCKER 2) -
        every failure names its field.

        sprint-5/08 (AC-08-13/30): ``raw.sourceImpl == 'autocount_http'``
        dispatches to ``_update_http_task`` FIRST, before a single line of
        the SQL machinery below runs - no SQL engine is ever built for an
        HTTP task (asserted with a spy in
        ``tests/test_autocount_http_lifecycle.py``).
        """
        if str(raw.get("sourceImpl") or "") == SOURCE_IMPL_AUTOCOUNT_HTTP:
            return self._update_http_task(tenant_id, company_id, entity_type, raw)

        company = self._require_task_entity(tenant_id, company_id, entity_type)
        errors: Dict[str, str] = {}

        connection_id = str(raw.get("connectionId") or "").strip() or None
        if self.companies.source_kind_for(tenant_id, company) == SOURCE_KIND_DB:
            #     !!  A DB COMPANY READS ONLY FROM ITS OWN CONNECTION.  !!
            # (Plan sprint-5/01 AC-01-09/10.) Its identity IS that
            # connection's database, so the editor never offers a picker: an
            # omitted id is FILLED with the company connection, a different
            # one is a per-field 422 (no confirm-and-proceed). And GRN has no
            # Sorento path and an API-only envelope - not addable here.
            if entity_type == ENTITY_GOODS_RECEIVED_NOTE:
                raise AutocountServiceError(
                    f"'{entity_type}' is not available on a database company."
                )
            # fix/autocount-add-http-only-entity-on-db-company - `stock_balance`
            # is HTTP-only (AC-10-39/D4, no `sql_db` variant exists or is
            # planned); without this guard an omitted/blank `sourceImpl` fell
            # through to the SQL branch below and saved a blank, un-queryable
            # `sql_db` draft row with NO validation error at all (a DB
            # company's Add-entity picker now offers it, routed through
            # `sourceImpl: "autocount_http"` -> `_update_http_task` instead -
            # this mirrors the GRN guard for the one path that still isn't
            # valid for it).
            if entity_type == ENTITY_STOCK_BALANCE:
                raise AutocountServiceError(
                    f"'{entity_type}' has no SQL variant - save it with "
                    f"sourceImpl 'autocount_http' (the Open API source)."
                )
            if connection_id is None:
                connection_id = company.connection_id
                raw = {**raw, "connectionId": connection_id}
            elif connection_id != company.connection_id:
                errors["connectionId"] = (
                    "A database company reads only from its own connection."
                )
                connection_id = None
        conn: Optional[Connection] = None
        if connection_id:
            try:
                conn = self._connection(tenant_id, connection_id)
            except ConnectionNotFound as exc:
                errors["connectionId"] = exc.message
            else:
                #     !!  NO SILENT CROSS-COMPANY OVERWRITE PATH.  !!
                # A DB task writes canonical rows keyed by THIS company's
                # ``database_name`` (AC-14-10's company-qualified source_ref)
                # - a connection pointed at a DIFFERENT database would extract
                # someone else's data under this company's identity. Always a
                # 422 (foolproof-UI: no confirm-and-proceed escape hatch) -
                # the operator fixes the company's database name or picks the
                # right connection.
                conn_database = str((conn.config_json or {}).get("database") or "").strip()
                company_database = str(company.database_name or "").strip()
                if company_database and conn_database and conn_database != company_database:
                    errors["connectionId"] = (
                        f"This connection reads '{conn_database}', but the company is "
                        f"'{company_database}'. Choose the connection for "
                        f"'{company_database}', or fix the company's database name."
                    )
                    conn = None

        query = normalize_statement(str(raw.get("query") or ""))
        if entity_type == ENTITY_USER:
            # Refused BEFORE the preview below runs it: `Users` also holds
            # passwords and signatures.
            errors.update(users_task_errors(
                query=query,
                key_columns=raw.get("keyColumns") or [],
                watermark_column=raw.get("watermarkColumn"),
                database_name=str(company.database_name or ""),
            ))
            if "query" in errors:
                raise EtlValidationError(errors)
        columns: Optional[Dict[str, str]] = None
        engine = None
        secrets: List[str] = []
        if query:
            if conn is None and "connectionId" not in errors:
                errors["connectionId"] = "Choose the connection this query runs on."
            try:
                assert_typed_query(query)
            except SqlGuardError as exc:
                errors["query"] = exc.message
            else:
                if conn is not None:
                    try:
                        engine, secrets = self._engine(conn)
                        columns = run_preview(engine, query, secrets=secrets).column_types
                    except (SqlSourceError, AutocountServiceError) as exc:
                        errors["query"] = exc.message
                        engine = None

        # ── documents: line-query preview, so the line/ref column pickers
        # (S5) are checked against what the lineQuery actually returns - the
        # SAME "test then pick" discipline the header query already applies.
        # A harmless SAMPLE ``:doc_key`` (never real data) is bound purely to
        # let the query execute at all; the picked columns are what matters.
        line_columns: Optional[Dict[str, str]] = None
        if is_document_entity(entity_type):
            line_query = normalize_statement(str(raw.get("lineQuery") or ""))
            if line_query and conn is not None:
                try:
                    assert_typed_query(line_query)
                    if engine is None:
                        engine, secrets = self._engine(conn)
                    line_columns = run_preview(
                        engine, line_query, secrets=secrets, params={"doc_key": None}
                    ).column_types
                except (SqlSourceError, AutocountServiceError) as exc:
                    errors.setdefault("lineQuery", exc.message)

        clean, more = validate_source_config(
            entity_type, raw, columns, line_columns=line_columns
        )
        for key, message in more.items():
            errors.setdefault(key, message)
        # Plan 33 - the failure-alert settings ride the same save.
        stored_config = self.configs.get(tenant_id, company_id, entity_type)
        alert_keys, alert_errors = validate_alert_settings(
            raw, stored_config.source_config if stored_config is not None else None
        )
        for key, message in alert_errors.items():
            errors.setdefault(key, message)

        watermark = clean.get("watermarkColumn")
        if not errors and watermark and engine is not None:
            document = is_document_entity(entity_type)
            try:
                if document:
                    # A document task's real run wraps the header query WITH
                    # the always-on ``fromDate`` predicate - probe THAT
                    # shape, not the plain incremental one (SHOULD-FIX 3).
                    self._probe_document_wrap(
                        engine, secrets, query, watermark, clean["docDateColumn"]
                    )
                else:
                    self._probe_incremental_wrap(engine, secrets, query, watermark)
            except Exception as exc:  # noqa: BLE001 - every driver raises its own class
                # Documents name the failure on ``query`` - it is the header
                # statement that does not survive being wrapped with the
                # extra date predicate/column, not the watermark column
                # itself (already proven present + orderable above).
                field = "query" if document else "watermarkColumn"
                errors[field] = (
                    "This query cannot be run incrementally on this database: "
                    + sanitize_error(exc, secrets=secrets)
                )

        if errors:
            raise EtlValidationError(errors)

        config = self.configs.get(tenant_id, company_id, entity_type)
        # Captured BEFORE `config.source_config` is overwritten below - the F1
        # re-baseline check needs the OLD population-defining values to
        # compare against the new ones. `None` for a brand-new task (nothing
        # to compare, no hashes could possibly exist yet either).
        previous_source_config: Optional[Dict[str, Any]] = (
            dict(config.source_config)
            if config is not None and isinstance(config.source_config, dict)
            else None
        )
        # Plan 36 - the sweep is not an editor field (the editor only echoes
        # back what it loaded, possibly null), so "not sent" / null / blank
        # keeps the stored one; a task with none takes its entity preset's
        # sweep query, the same policy as
        # ``backfill_document_fingerprint_queries``. Without this every
        # Source-tab Save wiped the sweep (line-only edits and AR knock-offs
        # then waited for the daily reconcile).
        if is_document_entity(entity_type) and not clean.get("fingerprintQuery"):
            kept = (previous_source_config or {}).get("fingerprintQuery")
            preset = DOCUMENT_PRESETS.get(entity_type)
            if kept:
                clean["fingerprintQuery"] = kept
            elif preset is not None and preset.fingerprint_query and company.database_name:
                clean["fingerprintQuery"] = preset.fingerprint_query.replace(
                    "{database}", str(company.database_name)
                )
        # A different sweep text hashes every document differently: drop the
        # stored fingerprints so the next sweep re-seeds instead of staging
        # the whole window unpaced (the backfill.py plan-06 S1 rule).
        if (
            previous_source_config is not None
            and previous_source_config.get("fingerprintQuery") != clean.get("fingerprintQuery")
        ):
            # Held to the commit: a running check waits, then sees the new text.
            self._lock_watermark(tenant_id, company_id, entity_type)
            DocFingerprintRepository(self.db).clear_all(tenant_id, company_id, entity_type)
        # sprint-5/08 review round 1 (B2) - captured BEFORE the branch below
        # may create a fresh row (whose ``source_impl`` starts at
        # ``sql_db`` and has nothing to demote from).
        previous_source_impl = config.source_impl if config is not None else None
        if config is None:
            # A row that exists ONLY for the DB path is born on the DB source.
            # Existing rows (API-path entities) keep their source_impl - the
            # activation step (S2) is where the source switches.
            config = self.configs.add(
                AcEntityConfig(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    sync_mode=SYNC_MODE_SCHEDULED_REVIEW,
                    source_impl=SOURCE_IMPL_SQL_DB,
                    initial_load=INITIAL_LOAD_FULL,
                    enabled=True,
                    etl_status=ETL_STATUS_DRAFT,
                )
            )
        clean = _with_stored_quiet_hours(config.source_config, clean)
        config.source_config = {**clean, **alert_keys}
        #     !!  AC-08-28: sourceImpl CHANGE ON AN ACTIVE TASK DEMOTES IT TO
        #         DRAFT - EVERY DIRECTION, NOT JUST HTTP -> SQL (B2, review
        #         round 1: this branch used to never write ``source_impl`` at
        #         all, so an HTTP task saved through the SQL editor kept
        #         reporting ``autocount_http`` while carrying a SQL-shaped
        #         ``source_config`` - and an ACTIVE HTTP task saved this way
        #         never demoted).  !!
        # Hashes are KEPT (mirrors ``_update_http_task``) - the first
        # reconcile after a switch reports updates for changed hashes, never
        # a phantom mass-delete, as long as the key shape is unchanged.
        if (
            previous_source_impl is not None
            and previous_source_impl != SOURCE_IMPL_SQL_DB
            and config.etl_status == ETL_STATUS_ACTIVE
        ):
            config.etl_status = ETL_STATUS_DRAFT
        config.source_impl = SOURCE_IMPL_SQL_DB
        #     !!  A NARROWED POPULATION MUST RE-BASELINE, NEVER DELETE.  !!
        # (F1, sprint-5/02 review round - BLOCKER.) A document task's
        # `ac_row_hash` rows are a diff baseline for the set `query` +
        # `fromDate` + `filterFormula` + `keyColumns` can return. Changing any
        # of THOSE (never a schedule-only field) means every existing hash is
        # a baseline for a population that no longer exists - clearing them
        # here forces the next fetch to `upsert_many` a FRESH baseline (every
        # in-scope header stages as an ADD, never a phantom DELETE for one
        # that merely fell outside the new scope).
        if is_document_entity(entity_type) and previous_source_config is not None:
            narrowed = any(
                previous_source_config.get(key) != clean.get(key)
                for key in POPULATION_DEFINING_KEYS
            )
            if narrowed:
                self._lock_watermark(tenant_id, company_id, entity_type)
                RowHashRepository(self.db).clear_all(tenant_id, company_id, entity_type)
        #     !!  A keyColumns CHANGE IS AN IDENTITY CHANGE, EVERY ENTITY -
        #         NOT JUST A DOCUMENT'S NARROWED POPULATION (S2, review
        #         round 5).  !!
        # `source_ref`'s own scheme is BUILT FROM `keyColumns` - changing it
        # (grown, shrunk, or a same-count rename) makes every EXISTING
        # `ac_row_hash` ref read as "not seen this pass" under the NEW
        # scheme on the very next reconcile, which would stage a PHANTOM
        # DELETE for every one of them (the rows are all still genuinely
        # there; only their COMPUTED ref changed). A master has no
        # `fromDate`/`filterFormula` scope to narrow, so the document-only
        # block above never covered it at all - this one is entity-
        # agnostic and fires independently (a document whose `keyColumns`
        # changes trips BOTH; `clear_all` is idempotent, so that costs
        # nothing extra).
        key_columns_changed = (
            previous_source_config is not None
            and previous_source_config.get("keyColumns") != clean.get("keyColumns")
        )
        if key_columns_changed:
            self._lock_watermark(tenant_id, company_id, entity_type)
            RowHashRepository(self.db).clear_all(tenant_id, company_id, entity_type)
        #     !!  A MID-PASS WATERMARK-COLUMN OR POPULATION EDIT MUST CLEAR
        #         ANY OPEN PAGED PASS (F4, review round 2) - EVERY ENTITY,
        #         NOT JUST DOCUMENTS.  !!
        # A paged pass's own resume position (``cursor_json["pass"]["mark"]``)
        # is a value under the OLD comparison - a new watermark column (or a
        # narrower/wider population, which changes what the SAME column even
        # means) makes that stored position meaningless to reuse.
        # ``PageCursor.from_watermark_row`` already refuses to resume a pass
        # whose stored column no longer matches (F4's other half, the RUN-time
        # backstop); this is the SAVE-time half, so a mismatched pass never
        # even sits there looking resumable in the meantime. Any ``sql_db``
        # entity can be paged (a watermark column, not documents alone), so
        # this check is deliberately NOT gated on ``is_document_entity``.
        if previous_source_config is not None:
            key_or_watermark_changed = (
                key_columns_changed
                or previous_source_config.get("watermarkColumn") != clean.get("watermarkColumn")
            )
            population_changed = any(
                previous_source_config.get(key) != clean.get(key)
                for key in POPULATION_DEFINING_KEYS
            ) or key_or_watermark_changed
            if population_changed:
                watermark_row = WatermarkRepository(self.db).get(
                    tenant_id, company_id, entity_type
                )
                if (
                    watermark_row is not None
                    and isinstance(watermark_row.cursor_json, dict)
                    and (
                        watermark_row.cursor_json.get("pass") is not None
                        or key_or_watermark_changed
                    )
                ):
                    #     !!  A keyColumns/watermarkColumn CHANGE ALSO
                    #         CLEARS THE TOP-LEVEL sqlWatermark/lastKey (S2,
                    #         review round 5) - NOT JUST `pass`.  !!
                    # The top-level pair is the PUBLIC, monotonic position a
                    # fresh incremental/manual pass resumes from
                    # (`PageCursor.from_watermark_row`'s fresh-pass branch)
                    # - it is just as stale as `pass`'s own position once
                    # the column it was recorded against, or the KEY SHAPE
                    # it was seeked with, no longer applies. A schedule-only
                    # or narrower-scope-only edit (no key/watermark change)
                    # still clears `pass` (an open resume position is stale
                    # either way) but leaves the top-level pair alone - a
                    # merely narrower population does not change what the
                    # SAME column/key means. Fresh dict (SQLAlchemy misses
                    # in-place JSON mutation).
                    WatermarkRepository(self.db).lock(watermark_row)
                    updates = {**(watermark_row.cursor_json or {}), "pass": None}
                    if key_or_watermark_changed:
                        updates[CURSOR_MARK] = None
                        updates["lastKey"] = None
                    watermark_row.cursor_json = updates
        # The validation preview already proved what this query returns, so its
        # column names are stored (AC-22-09/11) - the Mapping tab's source
        # picker reads them instead of re-running the query per keystroke.
        # ``None`` (no query / no connection) clears them rather than leaving a
        # stale list pointing at a query that no longer exists.
        config.result_columns = list(columns) if columns is not None else None
        # The SAME "test then pick" discipline as `result_columns`, for the
        # LINE query (sprint-5/02, AC-02-06) - the Mapping tab's Line-fields
        # source picker + save-time gate read this.
        config.line_result_columns = list(line_columns) if line_columns is not None else None
        #     !!  EVERY SAVE INVALIDATES THE ACTIVATION GATE (AC-22-18).  !!
        # A dry run proves what a SPECIFIC query would deliver. Editing the
        # query, the keys or the compared columns and keeping the old stamp
        # would let an operator activate a configuration nobody ever previewed.
        config.last_preview_at = None
        config.last_preview_failed_count = None
        # A save on an ALREADY-ACTIVE task re-arms its schedule (plan 22 S3,
        # AC-22-12) - the interval/reconcile fields just changed, so the next
        # fire time must reflect them rather than the one computed under the
        # old config. A draft/paused task has no schedule to arm (NULL until
        # activate/resume).
        if config.etl_status == ETL_STATUS_ACTIVE:
            config.next_incremental_at, config.next_reconcile_at = self.next_run_times(
                clean, now=datetime.now(timezone.utc)
            )
        #     !!  A DOCUMENT'S FIRST CLEAN SAVE SEEDS ITS PRESET MAPPING.  !!
        # (sprint-5/02, AC-02-16.) Only when the header query previewed
        # successfully (`columns is not None` - never seed rows referencing a
        # query that has not even proven it runs) AND the entity's mapping is
        # still completely empty (an operator who already started mapping,
        # or a second save, is never re-seeded - the DB stays the one source
        # of truth, same rule `seed_company_defaults` already follows for
        # masters). A row whose source column the query does not (yet) return
        # is seeded `is_enabled=False` rather than omitted.
        if is_document_entity(entity_type) and columns is not None:
            mappings = self.companies.mappings
            header_empty = (
                mappings.count(tenant_id, company_id, entity_type, scope=SCOPE_HEADER) == 0
            )
            line_empty = (
                mappings.count(tenant_id, company_id, entity_type, scope=SCOPE_LINE) == 0
            )
            # Per SCOPE, not "whole mapping empty" (hotfix after the live proof):
            # migration 0010 backfilled line rows onto existing document tasks,
            # which left their never-mapped HEADER un-seedable forever.
            if header_empty or line_empty:
                seed_document_mapping(
                    self.db, tenant_id, company_id, entity_type,
                    header_columns=columns,
                    line_columns=line_columns,
                    seed_header=header_empty,
                    seed_line=line_empty,
                )
        elif columns is not None and self.companies.mappings.count(
            tenant_id, company_id, entity_type
        ) == 0:
            # Same rule for a master with a SQL preset (0 rows for any other).
            seed_sql_master_mapping(
                self.db, tenant_id, company_id, entity_type, columns=columns
            )
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def update_alert_settings(
        self, tenant_id: str, company_id: str, entity_type: str, raw: Dict[str, Any]
    ) -> EtlTaskView:
        """Plan 33 (AC-33-11) - save ONLY the failure-alert settings: no source
        preview, no activation-gate change, works on an active task."""
        self._require_task_entity(tenant_id, company_id, entity_type)
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None:
            raise EntityConfigNotFound("Save the integration's source before its alerts.")
        alert_keys, errors = validate_alert_settings(raw, config.source_config)
        if errors:
            raise EtlValidationError(errors)
        config.source_config = {**(config.source_config or {}), **alert_keys}
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    # ── task lifecycle (plan 22 §2.6, AC-22-18/19/20) ────────────────────────
    #
    # Every method here is suffixed ``_task``: this service ALSO owns the raw
    # SQL-surface methods (``preview``/``schema`` take a CONNECTION id, not a
    # company), and an unsuffixed ``preview`` silently shadowed the query
    # preview - the SQL route then answered 'company not found'.

    def _task_config(self, tenant_id: str, company_id: str, entity_type: str):
        """The company + its entity config, both tenant-scoped. A never-saved
        task is a 409 rather than a 404: the entity exists, its task does not
        yet, and "save a query first" is the actionable message."""
        company = self._require_task_entity(tenant_id, company_id, entity_type)
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None or not isinstance(config.source_config, dict):
            raise EtlStateError(
                "Save this task's query and key columns before using it."
            )
        return company, config

    @staticmethod
    def _require_runnable(config) -> None:
        source = config.source_config or {}
        if config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
            if not str(source.get("path") or "").strip():
                raise EtlStateError("Save the endpoint path for this task first.")
            if not [c for c in (source.get("keyFields") or []) if str(c).strip()]:
                raise EtlStateError(
                    "Choose the key fields that identify a row before running this task."
                )
            return
        if not str(source.get("query") or "").strip():
            raise EtlStateError("Save a query for this task first.")
        if not [c for c in (source.get("keyColumns") or []) if str(c).strip()]:
            raise EtlStateError(
                "Choose the key columns that identify a row before running this task."
            )

    @staticmethod
    def _schedule_source_config(config: AcEntityConfig) -> Dict[str, Any]:
        """``config.source_config`` translated for ``next_run_times`` (which
        reads the SQL key name ``watermarkColumn`` for its floor/cadence
        decision) - an ``autocount_http`` task's watermark lives under
        ``watermarkField`` instead (sprint-5/08)."""
        source = dict(config.source_config or {})
        if config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
            source["watermarkColumn"] = source.get("watermarkField")
        return source

    @staticmethod
    def next_run_times(
        source_config: Dict[str, Any], *, now: Optional[datetime] = None
    ) -> Tuple[datetime, datetime]:
        """``(next_incremental_at, next_reconcile_at)`` in UTC.

        Armed at activation so the sweep (S3) has a due time to select on from
        the first tick. The daily-at time is read in the task's own
        ``reconcileTimezone`` (SS-SO-FAST-QUEUE; new tasks: Asia/Kuala_Lumpur)
        and in UTC for a task saved before that key existed. A tenant-level
        zone is still BL-SS-034. This stays a pure function of ``now``.
        """
        now = now or datetime.now(timezone.utc)
        minutes = _clean_int(source_config.get("incrementalMinutes")) or (
            DEFAULT_INCREMENTAL_MINUTES
        )
        floor = (
            MIN_INCREMENTAL_MINUTES
            if source_config.get("watermarkColumn")
            else MIN_INCREMENTAL_MINUTES_NO_WATERMARK
        )
        incremental = now + timedelta(minutes=max(minutes, floor))
        # SS-SO-FAST-QUEUE - a seconds cadence (saved only where
        # ``seconds_cadence_allowed``) wins, floored again here so a stored
        # value can never tick faster than the beat.
        seconds = _clean_int(source_config.get("incrementalSeconds"))
        from app.config import settings

        # Rollback lever (review): with the docs queue off, a stored seconds
        # cadence is ignored - a 30 s tick onto the shared queue is exactly
        # the starvation this lane removed.
        if (
            seconds
            and source_config.get("watermarkColumn")
            and (settings.autocount_docs_queue or "").strip()
        ):
            incremental = now + timedelta(seconds=max(seconds, MIN_INCREMENTAL_SECONDS))
        # SS-QUIET-HOURS - an incremental that would land inside the task's
        # off hours waits for the window end (the reconcile below keeps its
        # own time, normally inside the night window on purpose).
        incremental = defer_past_quiet_hours(source_config, incremental)

        if str(source_config.get("reconcileMode")) == RECONCILE_MODE_INTERVAL:
            hours = _clean_int(source_config.get("reconcileHours")) or MIN_RECONCILE_HOURS
            return incremental, now + timedelta(hours=max(hours, MIN_RECONCILE_HOURS))

        at = str(source_config.get("reconcileAt") or DEFAULT_RECONCILE_AT)
        if not _TIME_RE.match(at):
            at = DEFAULT_RECONCILE_AT
        hour, minute = (int(part) for part in at.split(":"))
        # SS-SO-FAST-QUEUE - the wall clock is the task's own zone; a task
        # without one (saved before the key) or with an unknown one reads UTC,
        # exactly as before. Built on the zone's local DATE then converted,
        # so a DST zone lands on the right instant too.
        zone = _zone(source_config.get("reconcileTimezone")) or timezone.utc
        local_now = now.astimezone(zone)
        local_target = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local_target <= local_now:
            local_target = (local_target + timedelta(days=1)).replace(
                hour=hour, minute=minute
            )
        return incremental, local_target.astimezone(timezone.utc)

    def validate_task_previewable(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> None:
        """sprint-5/11 (AC-11-22) - ``preview_task``'s own pre-flight, no
        network: the entity/company exist (``CompanyNotFound`` -> 404) and
        the task has a saved, runnable config (``EtlStateError`` -> 409).
        Reused as the preview-job start's gate so a never-configured task
        refuses SYNCHRONOUSLY, before a ``BackgroundJob`` row ever exists."""
        _company, config = self._task_config(tenant_id, company_id, entity_type)
        self._require_runnable(config)

    def preview_task(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        on_page: Optional[Callable[[str, int, Optional[int]], None]] = None,
    ) -> Tuple[EtlTaskView, Dict[str, Any]]:
        """The initial-load dry run against the consumer - writes NOTHING.

        Extract the saved query, map it through the REAL mapping engine, and
        ask the sink what a push WOULD do (``?dry_run=true``, Sorento's own
        resolution rolled back - never a local reconstruction, AC-14-21).
        Nothing is staged and no row hash is written: a preview must be safe to
        run repeatedly, and stamping hashes here would make the FIRST real run
        report zero adds.

        On success ``last_preview_at`` is stamped, which is the ONLY thing that
        unlocks Activate (AC-22-18).

        The returned dict may carry a ``warnings`` key (sprint-5/02, AC-02-12/14)
        - non-blocking, omitted entirely when there is nothing to report:
        ``overlappingDocuments`` (this run's own headers also known to a
        SIBLING document task on the same company - e.g. a PO/SPO split gone
        wrong) and ``contractVersionMismatch`` (Sorento's own advertised
        ``/contract`` version is HIGHER than this connection's configured
        one - advisory only, never auto-applied).

        ``on_page`` (sprint-5/11, AC-11-24/40) - threaded to ``HttpApiSource``'s
        own ``heartbeat`` callback (unchanged mechanism, MUST-FIX 1) for an
        ``autocount_http`` task ONLY: the preview-job handler's cooperative
        cancel checkpoint AND (S5) progress-stamping checkpoint, fired after
        every page of the walk with ``(stage, page, totalPages)``. ``None``
        (every caller before this AC) leaves the walk exactly as it was.
        """
        from ..sinks_sorento import (
            CONTRACT_GATED_ENTITIES,
            SinkAnchorError,
            SorentoSinkError,
        )

        company, config = self._task_config(tenant_id, company_id, entity_type)
        self._require_runnable(config)

        sink = self.companies.sink_for_company(tenant_id, company, entity_type)
        previewable = hasattr(sink, "dry_run")
        records: List[Any] = []
        current_refs: List[str] = []
        page_complete: Optional[bool] = None
        # AC-02-12 - the overlap warning needs THIS run's own fetched refs,
        # which requires actually reading the source; that is worth doing
        # even for a document with no consumer wired up yet (an operator
        # commonly builds the sibling PO/SPO tasks before pointing either at
        # Sorento), so this extraction is NOT gated on ``previewable``.
        if previewable or is_document_entity(entity_type):
            records, current_refs, page_complete = self._extract_and_map(
                tenant_id, company, config, entity_type, on_page=on_page
            )

        if not previewable:
            # A logging-sink company has no consumer to ask. Reported honestly
            # rather than as a failure - and deliberately NOT stamped here.
            # This only actually withholds `last_preview_at` from a SQL
            # (`sql_db`) task: it has no other way to earn the stamp, so it
            # stays un-activatable on a logging-sink company until Sorento is
            # wired up. An `autocount_http` task earns the SAME stamp through
            # the Source tab's own Test button (`preview_http`, above) - which
            # runs the real HTTP call independently of any sink - so it IS
            # activatable on a logging-sink company by design (runs then log
            # only, deliver nothing, until a Sorento target is set - the
            # Review & Activate tab warns of exactly this, non-blocking).
            reason = (
                "No consumer is configured for this company, so there is "
                "nothing to dry-run. Point the company at Sorento first."
            )
            gate = CONTRACT_GATED_ENTITIES.get(entity_type)
            if company.sink_impl == SINK_IMPL_SORENTO and gate is not None:
                # AC-CANCEL-PULL (review nit) - the company IS on Sorento; the
                # consumer just does not accept this entity yet. Say that.
                reason = (
                    f"This company's Sorento consumer does not yet accept "
                    f"{entity_type.replace('_', ' ')} records (contract "
                    f"{gate[0]} with '{gate[1]}' required), so there is "
                    "nothing to dry-run."
                )
            payload: Dict[str, Any] = {
                "previewable": False,
                "sink": sink.name,
                "reason": reason,
            }
            warnings = self._preview_warnings(
                tenant_id, company_id, entity_type, current_refs, sink, config
            )
            # AC-03-14 (F1, review round 2) - a watermarked task's preview
            # covers only its FIRST page; when more of the population
            # remains beyond it, the caller must be told this is a partial
            # look, not the whole thing.
            if page_complete is False:
                warnings["pagedPreview"] = True
            if warnings:
                payload["warnings"] = warnings
            return self._task_view(company_id, entity_type, config, tenant_id=tenant_id), payload

        # sprint-5/11 S5 (AC-11-40) - the "dry_run" stage transition, fired
        # once right before the consumer call (not page-driven - `page`/
        # `total` are unknown, `0`/`None`). `None` (every caller but the
        # preview job) leaves this exactly as it was.
        if on_page is not None:
            on_page("dry_run", 0, None)
        try:
            result = sink.dry_run([r for r in records if r is not None])
        except SinkAnchorError as exc:
            raise EtlAnchorError(exc.code, exc.sorento_message) from exc
        except (SorentoSinkError, httpx.HTTPError) as exc:
            # The operator must be able to tell WHAT the consumer said (a 504
            # from its proxy, a 500 with a body, a refused connection) - the
            # generic sentence alone was useless twice on prod, 2026-09-06.
            # ``httpx.HTTPError`` is caught here as well because the sink does
            # NOT wrap transport faults; before this they escaped as a bare
            # 500 instead of a 502 that names the fault.
            raise _preview_unavailable(
                exc, sink=sink, company_id=company_id, entity_type=entity_type
            ) from exc

        config.last_preview_at = datetime.now(timezone.utc)
        # S5 review SHOULD-FIX 4b: the genuinely-``failed`` count, NOT
        # ``retryable`` - ``activate_task`` reads this to refuse an
        # activation whose own preview already showed rows that will never
        # resolve on their own (a dependency-order carry-over is retryable,
        # not failed, and must stay activatable, AC-22-23).
        config.last_preview_failed_count = int(result.summary.get("failed") or 0)
        self.db.commit()
        self.db.refresh(config)

        warnings = self._preview_warnings(
            tenant_id, company_id, entity_type, current_refs, sink, config
        )
        if page_complete is False:
            warnings["pagedPreview"] = True

        payload = {
            "previewable": True,
            "sink": sink.name,
            "summary": result.summary,
            "predictions": [
                {
                    "sourceRef": p.source_ref,
                    "outcome": p.outcome,
                    "entityId": p.entity_id,
                    "diff": p.diff,
                    "errors": p.errors,
                    "changesLiveData": p.changes_live_data,
                }
                for p in result.predictions
            ],
        }
        if warnings:
            payload["warnings"] = warnings
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id), payload

    def _preview_warnings(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        current_refs: List[str],
        sink: Any,
        config: Any = None,
    ) -> Dict[str, Any]:
        """The activation preview's non-blocking warnings (sprint-5/02,
        AC-02-12/14; SF2 review round) - computed the same way whether or not
        the company has a real consumer wired up yet (see the two call sites
        in ``preview_task``)."""
        from ..sinks_sorento import SorentoSink

        warnings: Dict[str, Any] = {}
        # SF2 (final reviewer pass) - `validate_source_config` blocks a NEW
        # watermark-inside-keyColumns save going forward, but an EXISTING
        # task saved before that guard existed can carry the bad shape in
        # the DB right now (the live Sorento product-master task did). The
        # activation preview surfaces it as a non-blocking warning naming
        # the offending column, so the operator notices and fixes it.
        raw_source_config = getattr(config, "source_config", None) or {}
        watermark_column = raw_source_config.get("watermarkColumn")
        key_columns = raw_source_config.get("keyColumns") or []
        if watermark_column and watermark_column in key_columns:
            warnings["watermarkInKey"] = watermark_column
        if is_document_entity(entity_type) and current_refs:
            overlaps = self._overlapping_documents(
                tenant_id, company_id, entity_type, current_refs
            )
            if overlaps:
                warnings["overlappingDocuments"] = overlaps
        if isinstance(sink, SorentoSink):
            advertised = sink.fetch_contract()
            if advertised is not None and advertised > sink.contract_version:
                warnings["contractVersionMismatch"] = {
                    "configured": sink.contract_version,
                    "advertised": advertised,
                }
        return warnings

    def _overlapping_documents(
        self, tenant_id: str, company_id: str, entity_type: str, current_refs: List[str],
    ) -> List[Dict[str, Any]]:
        """AC-02-12: which of THIS run's own headers are also known to a
        SIBLING document task on the same company (a PO/SPO filter-formula
        split that lets a DocKey through to both sides, most likely) -
        non-blocking, purely informational."""
        from ..repositories import RowHashRepository

        refs = set(current_refs)
        if not refs:
            return []
        # AC-CANCEL-PULL - only the ORDER family can share a document between
        # sibling tasks (the PO/SPO filter-formula split). A cancel or
        # consignment document lives in its OWN AutoCount table, whose DocKey
        # can coincide numerically with an unrelated SO/PO DocKey - comparing
        # across tables would report a false overlap.
        if entity_type not in ORDER_DOCUMENT_ENTITY_TYPES:
            return []
        hashes = RowHashRepository(self.db)
        overlaps: List[Dict[str, Any]] = []
        for other in ORDER_DOCUMENT_ENTITY_TYPES:
            if other == entity_type:
                continue
            other_refs = set(hashes.all_hashes(tenant_id, company_id, other))
            shared = sorted(refs & other_refs)
            if shared:
                overlaps.append({"entityType": other, "sourceRefs": shared})
        return overlaps

    def _extract_and_map(
        self,
        tenant_id: str,
        company,
        config,
        entity_type: str,
        *,
        on_page: Optional[Callable[[str, int, Optional[int]], None]] = None,
    ):
        """Run the saved query and map every row - NO staging, NO hash writes.

        Deferred import: the DB source imports the mapping + repository layers,
        and importing it at module level here would make this service part of
        that cycle for no benefit.

        Returns ``(mapped_records, current_refs, page_complete)`` -
        ``page_complete`` is ``None`` for a non-watermarked (unpaged) task,
        and a bool for a watermarked one (see below).

        ``on_page`` (sprint-5/11, AC-11-24/40) - threaded to ``HttpApiSource``'s
        own ``heartbeat`` callback for an ``autocount_http`` task ONLY (the
        SQL branch has no per-page checkpoint to hook into for a preview
        today - out of this slice's scope, unchanged), fired with
        ``(stage, page, totalPages)``.

        !!  A WATERMARKED TASK'S PREVIEW READS AT MOST ONE PAGE (F1, review
            round 2 BLOCKER).  !!
        The OLD code always called the UNPAGED ``fetch_changes`` here, which
        for a document task means "read the WHOLE from-date window, then run
        one ``lineQuery`` per header, in ONE HTTP request" - a task with
        148k headers issues 148k statements inside a single preview call.
        Reusing the SAME paging primitive a real run uses (``fetch_page``,
        one call, a fresh ``PageCursor``) caps a preview to exactly what a
        real run's FIRST page would read - correct, since the preview's own
        purpose (AC-22-18's activation gate) is to prove the shape of what
        will be pushed, not to enumerate the whole population.
        """
        from ..mapping import (
            MappingEngine,
            UnknownEntityProfile,
            build_mapping_rows_for_run,
            flat_profile,
        )
        from ..sources import SourceContext, Watermark
        from ..sql_source.source import PageCursor, SqlDbSource

        #     !!  B3 (sprint-5/08 review round 1): DISPATCH ON source_impl -
        #         NEVER HARDCODE SqlDbSource.  !!
        # Before this fix, Review & Activate's consumer dry-run always built
        # a ``SqlDbSource`` regardless of the task's actual implementation,
        # so an ``autocount_http`` task's "Preview" either crashed (no
        # ``query``/``keyColumns``) or silently mapped nothing - and
        # ``activate_task`` had to carve out a special bypass of the
        # "run a preview first" gate for HTTP tasks as a result (removed
        # below, now that this dry-run genuinely covers them too).
        is_http = config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
        if is_http:
            from ..http_source.source import HttpApiSource

            source = HttpApiSource(
                SourceContext(
                    db=self.db,
                    tenant_id=tenant_id,
                    company=company,
                    entity_config=config,
                    company_service=self.companies,
                ),
                entity_type=entity_type,
                mode=RUN_MODE_MANUAL,
                # A dry run must leave no trace (same contract as the SQL
                # branch below): the FIRST real run has to report its rows
                # as adds, which it cannot do if the preview already
                # recorded their hashes.
                persist_hashes=False,
                # sprint-5/11 (AC-11-24) - the SAME per-page liveness
                # callback a real sync's ``sync._heartbeat`` uses (MUST-FIX
                # 1), repurposed as this preview's cooperative-cancel
                # checkpoint. ``None`` outside a preview-job call leaves the
                # walk exactly as it was.
                heartbeat=on_page,
            )
        else:
            source = SqlDbSource(
                SourceContext(
                    db=self.db,
                    tenant_id=tenant_id,
                    company=company,
                    entity_config=config,
                    company_service=self.companies,
                ),
                entity_type=entity_type,
                # A dry run must leave no trace: the FIRST real run has to report
                # its rows as adds, which it cannot do if the preview already
                # recorded their hashes.
                persist_hashes=False,
            )
        page_complete: Optional[bool] = None
        try:
            if not is_http and source.watermark_column:
                page = source.fetch_page(PageCursor())
                #     !!  PREVIEW MAPS EVERY CANDIDATE, NOT JUST CHANGED ONES
                #         (R2-S1, review round 3).  !!
                # ``page.records`` is CHANGE-ONLY by design (D2) - a preview
                # run right after a real run has already hashed the page, so
                # every row reads as unchanged and ``page.records`` is
                # empty, reporting "total: 0" for a task that plainly has
                # rows. ``page.preview_records`` carries every candidate on
                # the page regardless of changed/unchanged status; the RUN
                # loop (``sync.py``) keeps using ``page.records`` unchanged.
                raw_records = page.preview_records
                current_refs = list(page.hashes)
                page_complete = page.complete
            else:
                # ``Watermark()`` = no mark, so this is the INITIAL LOAD -
                # exactly what the activation gate is meant to show
                # (AC-22-18). For SQL this is only reachable for a task with
                # no watermark column at all; an HTTP task ALWAYS takes this
                # branch - it has no page-limited preview concept, it walks
                # the whole population every run by design (plan §2.4), so
                # its dry run does too. ``page_complete`` stays ``None`` for
                # it (not a partial look - a genuine full walk).
                result = source.fetch_changes(Watermark())
                raw_records = result.records
                current_refs = list(result.current_refs)
        finally:
            source.close()

        try:
            key_columns = (
                (config.source_config or {}).get("keyFields")
                if is_http
                else (config.source_config or {}).get("keyColumns")
            ) or []
            profile = flat_profile(entity_type, key_columns)
        except UnknownEntityProfile as exc:
            # NIT (S2 review): ``ETL_ENTITY_TYPES`` (a task CAN be saved for
            # this entity) is wider than ``mapping.ENTITY_PROFILES`` (mapping
            # actually knows how to SHAPE it). A clean, named 409 - never an
            # unhandled crash - for an entity this build cannot extract yet.
            raise EtlStateError(
                f"'{entity_type}' is not yet extractable via a database task - "
                "its AutoCount mapping is not implemented yet."
            ) from exc
        # ``mapping_rows`` returns BOTH scopes (header AND line, sprint-5/02) -
        # a document's line fields are real, persisted, operator-editable
        # ``ac_field_mapping`` rows now, not a code-generated fixed-column
        # convention. ``build_mapping_rows_for_run`` is the ONE gate here (S5
        # review NIT - shared with ``sync.py``'s real-run path so the two can
        # never drift). This method now runs against EITHER a freshly-built
        # ``SqlDbSource`` OR (sprint-5/08 B3) an ``HttpApiSource`` above -
        # ``is_sql_db_source`` is currently unused by the function itself
        # (see its docstring) but kept honest for a future reader/caller.
        rows = build_mapping_rows_for_run(
            entity_type,
            self.companies.mapping_rows(tenant_id, company.id, entity_type),
            is_sql_db_source=not is_http,
            source_config=config.source_config,
        )
        engine = MappingEngine(
            rows,
            entity_type=entity_type,
            profile=profile,
            database_name=identity_scope(
                self.db, tenant_id, company, entity_type, config.source_config
            ),
            # Plan 32 (D6) - the DO-feed book a billing line's DO hop links under.
            link_book=billing_link_book(self.db, tenant_id, company, entity_type),
        )
        # sprint-5/11 S5 (AC-11-40) - the SAME callback names the "mapping"
        # stage transition too (not page-driven, so `page`/`total` are
        # unknown - `0`/`None`), fired once, right before the per-record
        # mapping loop below starts. `None` (every caller but the preview
        # job) leaves this exactly as it was.
        if on_page is not None:
            on_page("mapping", 0, None)
        mapped = [engine.map_document(record.raw) for record in raw_records]
        # ``current_refs`` (sprint-5/02, AC-02-12) is returned alongside the
        # mapped records so ``preview_task`` can cross-check this run's own
        # fetched headers against a SIBLING document task's known refs
        # (the overlap warning) without re-reading the source a second time.
        # ``page_complete`` (F1, review round 2) lets ``preview_task`` warn
        # when this preview covers only PART of the population.
        return [m.record for m in mapped if m.ok], current_refs, page_complete

    def activate_task(self, tenant_id: str, company_id: str, entity_type: str) -> EtlTaskView:
        """draft|paused → active (AC-22-18).

        Server-side gate, not just a disabled button: the API is the real
        boundary, and after activation runs push with no further approval.
        """
        company, config = self._task_config(tenant_id, company_id, entity_type)
        self._require_runnable(config)
        if config.etl_status == ETL_STATUS_ACTIVE:
            raise EtlStateError("This task is already active.")
        #     !!  ACTIVATE-ONCE GATE - NOW UNIFORM ACROSS BOTH source_impl
        #         VALUES (sprint-5/08 review round 1, B3).  !!
        # ``_extract_and_map`` (``preview_task``'s dry-run) dispatches on
        # ``source_impl`` and builds a real ``HttpApiSource`` for an HTTP
        # task exactly as it builds a ``SqlDbSource`` for a SQL one, so this
        # gate no longer needs (or gets) a bypass for HTTP: ``last_preview_at``
        # is stamped by EITHER a successful ``preview_task`` run OR the
        # Source tab's own Test button (``/autocount/http/preview`` with
        # ``companyId``/``entityType`` set, AC-08-14) - foolproof-UI: the
        # operator only ever has to click Test once, never a second
        # ceremony.
        if config.last_preview_at is None:
            raise EtlStateError(
                "Run a successful preview of the initial load before activating."
            )
        #     !!  A PREVIEW THAT COMPLETED IS NOT THE SAME AS ONE THAT PASSED.  !!
        # (S5 review SHOULD-FIX 4b.) The dry run itself succeeding only proves
        # the CONSUMER was reachable - a row can still come back genuinely
        # ``failed`` (a required field the mapping never covers, a value
        # Sorento rejects outright). ``retryable`` stays allowed on purpose:
        # a dependency-order carry-over (AC-22-23) resolves itself on a later
        # run and must not block activation.
        # Prod hotfix 2026-09-21: a PULL task never delivers these rows
        # itself - the consumer (Sorento) pulls the snapshot and lists its
        # OWN dry-run failures on its review page (plan sprint-5/10 R6,
        # "products never block Confirm"), so only PUSH blocks activation.
        # Fail-closed on the mode check (review follow-up): any FUTURE
        # delivery mode besides ``pull`` still gets the gate by default,
        # rather than a new mode silently inheriting pull's leniency.
        if config.delivery_mode != DELIVERY_MODE_PULL and config.last_preview_failed_count:
            raise EtlStateError(
                f"The last preview reported {config.last_preview_failed_count} "
                f"failed row(s) - re-run preview after fixing the mapping "
                f"before activating."
            )
        #     !!  B-A (sprint-5/08 review round 2 blocker).  !!
        # An `autocount_http` task's compared set can be persisted EMPTY two
        # ways that skip a real preview entirely: (a) Test an endpoint that
        # returns zero rows on save day (`result_columns = []`, the Source
        # tab's save gate only checks connection + path); (b) an API-direct
        # PUT with `result_columns` still None (never previewed at all) -
        # `_validate_http_config` accepts key/watermark picks unchecked in
        # that case. Either way `row_hash(row, [])` is `sha256("")` for every
        # row FOREVER once the endpoint starts returning data - change
        # detection dies silently. `last_preview_at` alone does not prove
        # this: the Source tab's own Test button stamps it without ever
        # calling `activate_task`'s sibling `preview_task`. Refuse here,
        # same shape as the two sibling activate gates above (409, not 422 -
        # sprint-5/08 review round 3 SHOULD-FIX 1: an ``EtlValidationError``
        # here is dropped by ``_raise_task``'s field-error branch since this
        # task never went through ``_field_errors``, leaving the operator
        # with a generic "fix the highlighted fields" and nothing
        # highlighted).
        if config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP:
            persisted_compared = _clean_list((config.source_config or {}).get("comparedFields"))
            persisted_result_columns = _clean_list(config.result_columns)
            if not persisted_compared and not persisted_result_columns:
                raise EtlStateError(
                    "Test the endpoint again so a real preview can "
                    "confirm which fields to watch for changes "
                    "before activating."
                )
        #     !!  ONLY ANCHOR-GATE A SORENTO-BOUND COMPANY  !!
        # (sprint-5/08 review round 4.) ``set_sink_target`` already REQUIRES
        # (and ``sink_for_company`` already ANCHORS on) ``sorento_company_code``
        # for ``sink_impl == 'sorento'``, and clears it whenever the company
        # switches to the logging sink. Gating on the bare code here for
        # EVERY company made "Activate -> Run now" on a logging-sink company
        # (the lane-safe verification path, and the AC's own precondition)
        # permanently unreachable: 409 forever, with no code to set because
        # the logging sink never anchors on one.
        if company.sink_impl == SINK_IMPL_SORENTO and not (
            company.sorento_company_code or ""
        ).strip():
            raise EtlStateError(
                "Set the Sorento company code on this company before activating - "
                "every push is anchored to it."
            )
        #     !!  PRODUCT CODE-WINS CONTRACT GATE (R8, AC-10-69) - PUSH MODE
        #         + A SORENTO SINK ONLY.  !!
        # Unlike the brand gate, there is no safe logging-sink fallback here:
        # pushing ItemCode-keyed refs at a consumer below contract 2.4 would
        # fail roughly 9,067 already-linked records outright. PULL mode gets
        # the banner only (never blocked - nothing lands on the consumer
        # until ITS OWN Confirm), and a company with no Sorento sink at all
        # has nothing to push to, so neither is gated here.
        if (
            entity_type == ENTITY_PRODUCT
            and config.delivery_mode == DELIVERY_MODE_PUSH
            and company.sink_impl == SINK_IMPL_SORENTO
        ):
            gate = self.companies.contract_gate(tenant_id, company, entity_type)
            if gate is not None:
                raise EtlStateError(
                    f"This company's Sorento consumer is on contract "
                    f"{gate.get('version')} - product push needs contract "
                    f"{gate.get('requiredVersion')} before it can be activated."
                )
        #     !!  STOCK'S OWN PUSH GATE - ALSO ON ACTIVATE (N3, review round
        #         5).  !!
        # `set_delivery_mode` already refuses a `push` switch while the
        # consumer's contract is below 2.5 - but a task already SAVED in
        # `push` mode (set while the gate was open) has no code path that
        # re-checks it on its way to `active`: without this, an operator
        # could activate a push task straight past a consumer that has
        # since regressed below contract 2.5. Pull mode is unaffected (no
        # push gate applies to it at all).
        if entity_type == ENTITY_STOCK_BALANCE and config.delivery_mode == DELIVERY_MODE_PUSH:
            stock_gate = self.companies.stock_push_gate_error(tenant_id, company)
            if stock_gate is not None:
                raise EtlStateError(
                    _stock_push_gate_message(entity_type, stock_gate, "be activated in push mode")
                )
        was_draft = config.etl_status == ETL_STATUS_DRAFT
        now = datetime.now(timezone.utc)
        config.etl_status = ETL_STATUS_ACTIVE
        config.activated_at = now
        # Activation IS the switch to the DB path: an active task that still
        # read from the vendor API would auto-push records the operator
        # previewed from a different source entirely. sprint-5/08: an
        # ``autocount_http`` task is left AS-IS - it is not the legacy
        # vendor-API default this switch exists to escape.
        if config.source_impl not in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP):
            config.source_impl = SOURCE_IMPL_SQL_DB
        # sprint-5/10 (AC-10-13/15) - a ``pull`` task arms NO schedule at
        # all: it never runs on the sweep, so there is nothing to arm.
        if config.delivery_mode == DELIVERY_MODE_PULL:
            config.next_reconcile_at = None
            config.next_incremental_at = None
        else:
            _, config.next_reconcile_at = self.next_run_times(
                self._schedule_source_config(config), now=now
            )
            # plan sprint-5/03 §2.4 - the initial (paged) pass starts on the
            # FIRST tick after activation, not after a full
            # ``incrementalMinutes`` wait: 148k SO headers finish in hours
            # unattended only if the sweep fires immediately.
            # SS-QUIET-HOURS (review) - inside the task's off hours the page
            # shows the window end straight away (the sweep parks it anyway).
            config.next_incremental_at = defer_past_quiet_hours(
                config.source_config or {}, now
            )
            if was_draft and self._restart_repush(tenant_id, company_id, entity_type, now=now):
                config.next_reconcile_at = now
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def _lock_watermark(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> Optional[AcWatermark]:
        """The task's watermark row, locked (None = it never ran). Taken before
        the hashes, the order in which a run locks the two."""
        watermarks = WatermarkRepository(self.db)
        row = watermarks.get(tenant_id, company_id, entity_type)
        return watermarks.lock(row) if row is not None else None

    def _restart_repush(
        self, tenant_id: str, company_id: str, entity_type: str, *, now: datetime
    ) -> bool:
        """Start an UNFINISHED re-push over when its task comes back from
        draft: the source or its keys changed, and a run of the draft may have
        parked what it read behind an approval, with a hash that says "seen".
        False when there is none. The caller commits."""
        watermark = self._lock_watermark(tenant_id, company_id, entity_type)
        if watermark is None:
            return False
        cursor = watermark.cursor_json
        if not (repush_progress.is_reading(cursor) or repush_progress.is_sending(cursor)):
            return False
        watermark.cursor_json = repush_progress.start(cursor, now=now)
        self.db.flush()
        RowHashRepository(self.db).invalidate_all(
            tenant_id, company_id, entity_type, stamp=f"repush:{now.isoformat()}"
        )
        return True

    def set_delivery_mode(
        self, tenant_id: str, company_id: str, entity_type: str, delivery_mode: str
    ) -> EtlTaskView:
        """``push`` <-> ``pull`` (sprint-5/10, AC-10-11). Touches ONLY the
        mode + the schedule's armed times - never ``source_config``, the
        mapping rows or ``result_columns`` (a round-trip is byte-identical,
        AC-10-14).

        Review round 2 S5 fix: a request whose ``delivery_mode`` already
        MATCHES the task's current mode is an idempotent no-op and returns
        immediately, BEFORE any prerequisite gate runs. This stays true
        even though the FE only POSTs when the mode actually changed
        (`task-editor-view.tsx:450`, `deliveryModeDirty`): the endpoint
        itself must not assume its caller - a re-issued/retried save, or a
        future caller that always sends the current mode, could otherwise
        422 an already-pushing stock task the moment its seed snapshot
        ages past 24h - `no_snapshot` exists to gate the FLIP, never an
        already-flipped task the owner is not touching."""
        if delivery_mode not in DELIVERY_MODES:
            raise EtlValidationError(
                {"deliveryMode": f"'{delivery_mode}' is not a known delivery mode."}
            )
        if entity_type not in PULL_CAPABLE_ENTITY_TYPES:
            raise EtlValidationError(
                {"deliveryMode": f"'{entity_type}' cannot be switched between push and pull."}
            )
        company = self.companies.get(tenant_id, company_id)  # tenant-scope guard
        config = self.configs.get(tenant_id, company_id, entity_type)
        if config is None:
            raise EtlStateError(
                "Save this task's query and key columns before setting its delivery mode."
            )
        if config.delivery_mode == delivery_mode:
            return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)
        #     !!  STOCK'S OWN PUSH GATE (AC-10-15) - A REFUSAL, NOT A BANNER.  !!
        # The same `fetch_contract_detail` probe pattern AC-10-69 generalises
        # for product, but stock has no safe "allow and let it fail at push
        # time" outcome the way that gate's banner-only branches do (it has
        # no `_ENTITY_PATH` entry at all to push against yet) - an absent
        # Sorento connection or an unreachable/malformed probe REFUSES,
        # exactly like a too-low version ("never guess a contract we cannot
        # see"). Opens on its own the moment Sorento serves 2.5 with
        # `stock_balances` advertised - never a hardcoded forever rule.
        if delivery_mode == DELIVERY_MODE_PUSH and entity_type == ENTITY_STOCK_BALANCE:
            gate = self.companies.stock_push_gate_error(tenant_id, company)
            if gate is not None:
                raise EtlValidationError(
                    {"deliveryMode": _stock_push_gate_message(entity_type, gate, "push")}
                )
            # plan 13 (AC-13-31) - checked AFTER the contract (the operator
            # fixes the more fundamental blocker first): stock also needs a
            # READY, unexpired snapshot to seed its first push run's
            # baseline from (D9) - there is no safe "allow and let it fail
            # at push time" outcome for a task with zero known refs (the
            # first run would emit no deletes, and a pair positive at the
            # last Confirm and zero since would stay positive on Sorento
            # forever).
            if not self._has_ready_snapshot(tenant_id, company_id, entity_type):
                raise EtlValidationError(
                    {
                        "deliveryMode": (
                            f"'{entity_type}' needs a stock snapshot from the last "
                            "24 hours before it can push. Pull and Confirm once "
                            "more, then flip to push."
                        )
                    }
                )
        if delivery_mode == DELIVERY_MODE_PULL and not (
            company.sorento_company_code or ""
        ).strip():
            raise EtlValidationError(
                {
                    "deliveryMode": (
                        "Set a consumer company code on this company before "
                        "enabling pull."
                    )
                }
            )
        previous_mode = config.delivery_mode
        config.delivery_mode = delivery_mode
        if delivery_mode == DELIVERY_MODE_PULL:
            # A pull task never runs on the sweep - disarm immediately,
            # regardless of the task's current lifecycle status (AC-10-13).
            config.next_incremental_at = None
            config.next_reconcile_at = None
            if previous_mode == DELIVERY_MODE_PUSH:
                # plan 13 (AC-13-34, D10) - the SAME clear Re-push uses.
                # Stale push-period hashes would otherwise mask a pair the
                # pull period zeroed: a later re-flip must re-seed fresh
                # from the snapshots current AT THAT TIME, never diff
                # against hashes this now-ending push period made stale.
                # A re-push ends with the push period: its records are gone
                # from the page, and a later push period is not that re-push.
                mark = self._lock_watermark(tenant_id, company_id, entity_type)
                if mark is not None:
                    mark.cursor_json = repush_progress.forget(mark.cursor_json)
                RowHashRepository(self.db).clear_all(tenant_id, company_id, entity_type)
        elif config.etl_status == ETL_STATUS_ACTIVE:
            # Re-arm from the SAVED source_config through the existing
            # ``next_run_times`` - no re-mapping, no re-Test, no status
            # change (AC-10-14). A draft/paused task stays disarmed either
            # way (nothing has activated it yet).
            now = datetime.now(timezone.utc)
            # SS-QUIET-HOURS (review) - inside the task's off hours the page
            # shows the window end straight away (the sweep parks it anyway).
            config.next_incremental_at = defer_past_quiet_hours(
                config.source_config or {}, now
            )
            _, config.next_reconcile_at = self.next_run_times(
                self._schedule_source_config(config), now=now
            )
        if delivery_mode == DELIVERY_MODE_PUSH and previous_mode == DELIVERY_MODE_PULL:
            # plan 13 (AC-13-32, D9) - baseline seed for ANY pull-capable
            # entity that just genuinely flipped ``pull -> push``, in the
            # SAME commit as the mode change below.
            # ``_seed_baseline_if_empty``'s OWN "zero hash rows" guard
            # stays the real gate (AC-13-32's own wording: a task that
            # already holds hash rows, e.g. a prior push period, is never
            # re-seeded). Review round 2 S5 fix: restored to
            # `previous_mode == DELIVERY_MODE_PULL` now that the
            # unconditional-no-op case (a raw-constructed config whose
            # ``delivery_mode`` never left its bare ``server_default`` of
            # ``push``) is caught by THIS method's own early return above
            # (`config.delivery_mode == delivery_mode`) before this line is
            # ever reached - a config genuinely never explicitly set to
            # `pull` should never masquerade as a real flip.
            self._seed_baseline_if_empty(tenant_id, company_id, entity_type)
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def _seed_baseline_if_empty(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> None:
        """D9 (revised in review round 2, coordinator ruling, latest
        snapshot only) - a `pull -> push` flip's baseline. When this task
        holds ZERO `ac_row_hash` rows, seed one per distinct `source_ref`
        found in this (company, entity)'s SINGLE latest-`extracted_at`
        READY, unexpired snapshot (never the union of every ready
        snapshot - the runbook has the owner Pull + Confirm immediately
        before flipping, so the latest snapshot IS the confirmed
        baseline), `row_hash = "seed:<snapshot_id>"`. A task that already
        holds hash rows (e.g. a prior push period, or a re-flip) is NEVER
        seeded or overwritten (AC-13-32's own guard). Does not commit -
        the caller's single commit covers the mode change and this seed
        together."""
        hashes_repo = RowHashRepository(self.db)
        if hashes_repo.count(tenant_id, company_id, entity_type):
            return
        seed = self._ready_snapshot_source_refs(
            tenant_id, company_id, entity_type, datetime.now(timezone.utc)
        )
        if not seed:
            return
        hashes_repo.upsert_many(
            tenant_id, company_id, entity_type, seed, seen_at=datetime.now(timezone.utc)
        )

    def pause_task(self, tenant_id: str, company_id: str, entity_type: str) -> EtlTaskView:
        """active → paused. The sweep stops dispatching; an in-flight run
        finishes (nothing here touches a running job)."""
        _company, config = self._task_config(tenant_id, company_id, entity_type)
        if config.etl_status != ETL_STATUS_ACTIVE:
            raise EtlStateError("Only an active task can be paused.")
        config.etl_status = ETL_STATUS_PAUSED
        config.next_incremental_at = None
        config.next_reconcile_at = None
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def resume_task(self, tenant_id: str, company_id: str, entity_type: str) -> EtlTaskView:
        """paused → active, with NO re-preview ceremony (AC-22-19). Pausing is
        an operational lever, not an invalidation of the gate - the config that
        was previewed has not changed (any save would have cleared the stamp)."""
        _company, config = self._task_config(tenant_id, company_id, entity_type)
        if config.etl_status != ETL_STATUS_PAUSED:
            raise EtlStateError("Only a paused task can be resumed.")
        now = datetime.now(timezone.utc)
        config.etl_status = ETL_STATUS_ACTIVE
        # Plan 33 - a resume restarts the failure-alert clock (AC-33-02)
        # without rewriting the user-visible activation date.
        config.resumed_at = now
        config.next_incremental_at, config.next_reconcile_at = self.next_run_times(
            self._schedule_source_config(config), now=now
        )
        # A re-push pressed before (or during) the pause has closed the open
        # read, so its full read is due now, not at the next daily one.
        watermark = WatermarkRepository(self.db).get(tenant_id, company_id, entity_type)
        if (
            watermark is not None
            and repush_progress.is_reading(watermark.cursor_json)
            and self._initial_load(company_id, entity_type, config) is None
        ):
            config.next_reconcile_at = now
        self.db.commit()
        self.db.refresh(config)
        return self._task_view(company_id, entity_type, config, tenant_id=tenant_id)

    def run_task_now(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        actor_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Enqueue ONE manual run - the SAME job the sweep enqueues (AC-22-13).

        Refused unless the task is active (a draft has not passed the gate and
        would auto-push nothing) and unless no run is already in flight - two
        workers on one (company, entity) would double-push the same staged rows.
        """
        from ..sync import AUTOCOUNT_SYNC

        _company, config = self._task_config(tenant_id, company_id, entity_type)
        self._require_runnable(config)
        if config.etl_status != ETL_STATUS_ACTIVE:
            raise EtlStateError("Activate this task before running it.")
        # sprint-5/10 review round 1 NIT (foolproof-UI) - a pull task never
        # auto-pushes (AC-10-12) and this button exists to move data NOW, so
        # accepting the click and silently doing nothing is the exact
        # "never accept an action that will do nothing" failure mode.
        if config.delivery_mode == DELIVERY_MODE_PULL:
            raise EtlStateError(
                "This task is in pull mode - it never runs on its own. "
                "Build a pull snapshot instead of running it."
            )

        in_flight = SyncJobRepository(self.db).first_unfinished(
            tenant_id, AUTOCOUNT_SYNC, company_id, entity_type
        )
        if in_flight is not None:
            run = SyncRunRepository(self.db).get_for_job(
                tenant_id, company_id, in_flight.id
            )
            raise EtlStateError(
                "A run for this task is still going. Wait for it to finish.",
                running_run_id=(run.id if run is not None else None),
            )

        job = JobService(self.db).create_and_enqueue(
            type=AUTOCOUNT_SYNC,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            # ``manual`` is the run MODE (plan 22 §2.7) - the sweep enqueues the
            # same job with ``incremental``/``reconcile``. One pipeline, one
            # payload shape, one place that reads it.
            payload={
                "companyId": company_id,
                "entityType": entity_type,
                "mode": RUN_MODE_MANUAL,
            },
        )
        # Eager dev/test ran the handler INLINE, so the run row already exists;
        # under a real worker it does not yet, and ``runId`` is empty until it
        # does (the surface polls the run history either way).
        run = SyncRunRepository(self.db).get_for_job(tenant_id, company_id, job.id)
        self.db.refresh(config)
        return {
            "run_id": run.id if run is not None else "",
            "job_id": job.id,
            "status": job.status,
            "task": self._task_view(company_id, entity_type, config, tenant_id=tenant_id),
        }

    def _in_flight_guard(
        self, tenant_id: str, company_id: str, entity_type: str
    ) -> None:
        """Raise the SAME `EtlStateError` `run_task_now` raises when a run for
        this (company, entity) is still executing - ``run.id if run is not
        None else None`` (AC-07-16: "same shape `run_task_now` uses" - no
        background-job-id fallback). Called TWICE by `repush_task`: once as
        the up-front guard, once again after `clear_all` but before the
        commit (the race `first_unfinished`/`clear_all` leaves open - a run
        can be enqueued in between)."""
        from ..sync import AUTOCOUNT_SYNC

        in_flight = SyncJobRepository(self.db).first_unfinished(
            tenant_id, AUTOCOUNT_SYNC, company_id, entity_type
        )
        if in_flight is None:
            return
        run = SyncRunRepository(self.db).get_for_job(tenant_id, company_id, in_flight.id)
        raise EtlStateError(
            "A run for this task is still going. Wait for it to finish.",
            running_run_id=(run.id if run is not None else None),
        )

    def repush_task(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        actor_user_id: Optional[str] = None,
    ) -> EtlRepushView:
        """INVALIDATE this task's change-tracking rows (plan 13 review
        round 2 S1 fix - never DELETE them, see ``RowHashRepository.
        invalidate_all``'s own docstring) so the next reconcile classifies
        every fetched row as an add and re-pushes it (plan sprint-5/07,
        AC-07-13..19) - the operator's answer to "the mapping changed,
        re-send everything" with no SQL by hand. Every ref stays KNOWN
        (its hash merely stamped unrecognisable), so a delete is still
        correctly derived for any pair genuinely gone - including one a
        prior truncated walk (D8) had held back - on the very next run,
        rather than that ref silently falling out of the diff entirely
        the moment ``clear_all`` used to erase its row outright.

        Guards mirror ``run_task_now``'s (a run in flight refuses the SAME
        way, with the same ``running_run_id`` link) plus two of its own: a
        task whose source is not a database task, and a draft (nothing has
        ever run for it to re-push). All three refuse BEFORE anything is
        deleted - ``EtlStateError`` -> 409, nothing committed.

        ``ac_doc_fingerprint``/the watermark are left alone (D5, plan
        section 2.3): the reconcile that follows is a FULL extract either
        way, so neither gates what it pushes - the fingerprint sweep
        re-baselines itself on its next pass, and resetting the watermark
        would re-read every page incrementally for nothing.

            !!  COMMIT ORDER - read before touching this method.  !!

        ``record_activity``/``ActivityLogService.record`` COMMITS the
        session it is handed on success, and on ITS OWN failure calls
        ``self.db.rollback()`` INSIDE its own swallow-all try/except (never
        re-raises - ``activity.py``'s own module docstring, AC-13-43). Call
        it before this method's own commit and a dropped activity row
        SILENTLY discards the `invalidate_all` write too (same session,
        same uncommitted transaction) while this method carries on as if
        nothing happened - a 200 reporting a `clearedCount` that was never
        actually persisted. So the ONLY correct order is: mutate -> re-check
        the in-flight race -> `self.db.commit()` (the ACTUAL atomicity
        boundary for the invalidation + `next_reconcile_at`) -> THEN
        `record_activity` (same pattern as `preview_task`'s
        `_record_preview` call, ~:715) - an activity-write failure past
        this point can never touch the already-committed invalidation.
        """
        _company, config = self._task_config(tenant_id, company_id, entity_type)
        if config.source_impl not in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP):
            raise EtlStateError(
                "Re-push applies to a database task or an open-API task only."
            )
        if config.etl_status == ETL_STATUS_DRAFT:
            raise EtlStateError(
                "Activate the task first - a draft has nothing to re-push."
            )
        # sprint-5/10 review round 1 NIT (foolproof-UI) - same reasoning as
        # `run_task_now`: a pull task never auto-pushes, so re-pushing it
        # would clear tracked rows for a push that never happens.
        if config.delivery_mode == DELIVERY_MODE_PULL:
            raise EtlStateError(
                "This task is in pull mode - it never auto-pushes, so there "
                "is nothing to re-push."
            )
        self._in_flight_guard(tenant_id, company_id, entity_type)

        # plan 13 review round 2 S1 fix - INVALIDATE, never DELETE
        # (`invalidate_all` only FLUSHES, same as `clear_all` did - never
        # commits). ``stamp`` can never collide with a genuine content
        # hash.
        now = datetime.now(timezone.utc)
        stamp = f"repush:{now.isoformat()}"
        # Record the start, and CLOSE an open full read: it already passed
        # records this re-push has to send again. Before the hashes, the same
        # order in which a run locks the two.
        watermark = WatermarkRepository(self.db).get_or_create(
            tenant_id, company_id, entity_type
        )
        watermark.cursor_json = repush_progress.start(watermark.cursor_json, now=now)
        self.db.flush()
        cleared = RowHashRepository(self.db).invalidate_all(
            tenant_id, company_id, entity_type, stamp=stamp
        )
        if config.etl_status == ETL_STATUS_ACTIVE:
            # The very next scheduler sweep claims a `reconcile` (existing
            # claim path, no new mode) - the incremental schedule is
            # untouched. A `paused` task leaves this `None`: resuming later
            # re-arms it as today, same as any other resume.
            config.next_reconcile_at = datetime.now(timezone.utc)

        # Re-check the race `first_unfinished` + `invalidate_all` leaves
        # open: a manual/scheduled run can be enqueued between the
        # up-front guard above and this commit, and would otherwise push a
        # population whose tracked rows this call just invalidated out
        # from under it. Caught here means the invalidation is rolled back
        # with everything else - nothing commits at all for this request.
        try:
            self._in_flight_guard(tenant_id, company_id, entity_type)
        except EtlStateError:
            self.db.rollback()
            raise

        self.db.commit()
        self.db.refresh(config)

        logger.info(
            "autocount repush: tenant=%s company=%s entity=%s actor=%s cleared=%d",
            tenant_id, company_id, entity_type, actor_user_id, cleared,
        )
        record_activity(
            self.db,
            tenant_id=tenant_id,
            operation=OPERATION_REPUSH_TASK,
            status=ACTIVITY_SUCCESS,
            external_ref=company_id,
            response={
                "clearedCount": cleared,
                "entityType": entity_type,
                "actorUserId": actor_user_id,
            },
        )
        return EtlRepushView(
            cleared_count=cleared,
            next_reconcile_at=config.next_reconcile_at,
            status=config.etl_status,
        )

    def list_task_runs(
        self,
        tenant_id: str,
        company_id: str,
        entity_type: str,
        *,
        page: int = 0,
        page_size: int = 25,
    ):
        """This entity's run history, newest first. Tenant- AND company-scoped
        through ``_require_task_entity`` before a single row is read."""
        self._require_task_entity(tenant_id, company_id, entity_type)
        return SyncRunRepository(self.db).list(
            tenant_id,
            company_id,
            entity_type=entity_type,
            page=page,
            page_size=page_size,
        )
