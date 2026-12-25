"""AutoCount wire schemas - camelCase out, ``ApiModel`` for Z-suffixed UTC.

House shape (matches every other schema in the codebase): the field NAME is
camelCase and ``validation_alias`` names the snake_case ORM attribute, with
``from_attributes`` doing the mapping. Every schema carrying a datetime inherits
``ApiModel`` - aware-UTC columns already emit ``Z``, and the base is the
defensive net.

Nothing here echoes a credential. A company's identity is the DISCOVERED
``DatabaseName``/``CompanyName``; the connection's AppId, password and token
never appear in any response (AC-13-42).
"""
from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.base import ApiModel

from .sql_source.source import LARGEST_DOCUMENT_LINE_CAP


# ── companies ─────────────────────────────────────────────────────────────────


class CompanyCreate(ApiModel):
    """The operator supplies ONLY a connection (and an optional label).

    There is deliberately no company field: the identity is DISCOVERED - from
    the vendor login for an ``autocount`` connection (the API resolves the
    company from the ``AppId`` header, so any value typed here would be
    silently overridden, AC-13-01) or from the connection's own ``database``,
    verified by a live probe, for a ``sql_database`` connection (plan
    sprint-5/01 AC-01-02). Foolproof-UI: never ask for something we determine.
    """

    model_config = ConfigDict(populate_by_name=True)

    connectionId: str
    name: str = ""
    # sprint-5/08 (AC-08-06/07) - required, operator-typed, ONLY for an open
    # (no-auth) API connection; ``None`` for every other connection kind
    # (a value here on a vendor/SQL connection is a 422 "not applicable").
    refPrefix: Optional[str] = None


class OpenIncident(ApiModel):
    """Plan 33 (AC-33-12) - the integration's open failure-alert incident."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    openedAt: datetime = Field(validation_alias="opened_at")
    firstFailureAt: Optional[datetime] = Field(default=None, validation_alias="first_failure_at")
    failedRuns: int = Field(validation_alias="failed_runs")
    lastError: Optional[str] = Field(default=None, validation_alias="last_error")
    reason: str


class EntityConfigItem(ApiModel):
    """One configured entity plus its live delta state (``EntityState``).

    The watermark half is not decoration: without ``lastSuccessAt``/
    ``watermarkAt`` on the wire, a sync that legitimately finds nothing is
    indistinguishable from a broken one, and ``consecutiveFailures``/
    ``lastError`` were recorded by every run and shown to nobody.
    """

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    entityType: str = Field(validation_alias="entity_type")
    syncMode: str = Field(validation_alias="sync_mode")
    sourceImpl: str = Field(validation_alias="source_impl")
    # The vendor's outer response shape for this entity (AC-14-03).
    envelope: str = "status_dict"
    # ``full`` = the first sync is UNBOUNDED (masters must mirror a standing
    # set); ``windowed`` = it reaches back ``initialLookbackDays`` (documents).
    # Surfaced so ``initialLookbackDays`` can be shown only where it applies.
    initialLoad: str = Field(default="windowed", validation_alias="initial_load")
    recordCap: int = Field(validation_alias="record_cap")
    # The window the FIRST sync reaches back over when no watermark exists.
    # Default 30 - anything older is invisible until the supervised full initial
    # load (D20), so it is surfaced and editable rather than hidden in a column.
    initialLookbackDays: int = Field(validation_alias="initial_lookback_days")
    enabled: bool

    # ── delta state (absent until the entity has been synced at least once) ──
    lastSuccessAt: Optional[datetime] = Field(
        default=None, validation_alias="last_success_at"
    )
    lastAttemptAt: Optional[datetime] = Field(
        default=None, validation_alias="last_attempt_at"
    )
    # The high-water mark itself - "we have everything modified up to here".
    watermarkAt: Optional[datetime] = Field(default=None, validation_alias="watermark_at")
    consecutiveFailures: int = Field(default=0, validation_alias="consecutive_failures")
    lastError: Optional[str] = Field(default=None, validation_alias="last_error")
    # The DB-task lifecycle (plan 22 §2.4, AC-22-23) - surfaced on the LIST so
    # the task editor's Review & Activate tab can warn a `product` task's
    # activation of a missing category/UOM prerequisite without a second fetch.
    etlStatus: str = Field(default="draft", validation_alias="etl_status")
    # sprint-5/10 (AC-10-11/17) - the Delivery column, no per-row fetch.
    deliveryMode: str = Field(default="push", validation_alias="delivery_mode")
    # plan 33 (AC-33-12) - the Failing badge needs no per-row fetch.
    openIncident: Optional[OpenIncident] = Field(default=None, validation_alias="open_incident")


class EntityDeliveryModeUpdate(ApiModel):
    """``PUT .../entities/{entityType}/delivery-mode`` body (AC-10-11)."""

    model_config = ConfigDict(populate_by_name=True)

    deliveryMode: str


class EntityConfigUpdate(ApiModel):
    """Editable slice of an entity's sync configuration.

    Deliberately narrow. Changing the lookback does NOT re-fetch history - it
    only governs the window used when no watermark exists yet.

    ``sourceImpl`` (plan 22, AC-22-08) switches the entity between the vendor
    API path and the direct-DB task. The task's ``source_config`` survives the
    switch either way, and an ACTIVE task switched back to the API path is
    paused (never left auto-pushing under a source that no longer runs it).
    """

    model_config = ConfigDict(populate_by_name=True)

    initialLookbackDays: Optional[int] = None
    sourceImpl: Optional[str] = None


class DocumentPrerequisiteOut(ApiModel):
    """One configured document entity's prerequisite-master status (plan
    sprint-5/01, AC-01-11). ``missing`` = no config row; ``inactive`` = a row
    that is not ``active`` or is disabled. Detail only - the list carries
    ``[]`` (pinned by the phase-1 frontend contract)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    entityType: str = Field(validation_alias="entity_type")
    missing: List[str] = []
    inactive: List[str] = []


class CompanyItem(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    connectionId: str = Field(validation_alias="connection_id")
    databaseName: str = Field(validation_alias="database_name")
    companyName: str = Field(validation_alias="company_name")
    name: str
    isActive: bool = Field(validation_alias="is_active")
    # The consumer push target (hop 2). ``logging`` = the no-op default (nothing
    # leaves the ESB); ``sorento`` + ``sinkConnectionId`` = a real Sorento push.
    sinkImpl: str = Field(default="logging", validation_alias="sink_impl")
    sinkConnectionId: Optional[str] = Field(
        default=None, validation_alias="sink_connection_id"
    )
    # The Sorento company this company delivers INTO (plan 22 Appendix A6) -
    # sent as the top-level ``companyCode`` on every ingest/read/deletion call.
    # NULL for a logging-sink company and for every pre-plan-22 row.
    sorentoCompanyCode: Optional[str] = Field(
        default=None, validation_alias="sorento_company_code"
    )
    createdAt: Optional[datetime] = Field(default=None, validation_alias="created_at")
    # ── plan sprint-5/01 (AC-01-07/11) - DERIVED, set by the router from the
    # service, never read off the row (``ac_company`` stores no kind): how the
    # company is connected (``'api'`` = vendor HTTP API, ``'db'`` = a direct
    # ``sql_database`` connection) and, on the DETAIL only, the prerequisite-
    # master status of each configured document entity.
    sourceKind: Literal["api", "db", "http"] = "api"
    documentPrerequisites: List[DocumentPrerequisiteOut] = []
    # Plan 74: the same-tenant ``sql_database`` connection the PO line notes are read through (null = unset) and
    # whether the company can write at all (active + a write connection). A flag only, never a URL or key.
    lineNotesConnectionId: Optional[str] = Field(default=None, validation_alias="line_notes_connection_id")
    writeEnabled: bool = Field(default=False, validation_alias="write_enabled")


class CompanyLineNotesUpdate(ApiModel):
    """Plan 74: set (a connection id) or clear (null) the company's line notes database connection."""

    model_config = ConfigDict(extra="forbid")

    connectionId: Optional[str] = Field(...)


class CompanySinkUpdate(ApiModel):
    """Point a company at a push target (plan 14 hop 2 - operator wiring).

    ``sinkImpl='logging'`` clears the target (the no-op default);
    ``sinkImpl='sorento'`` requires a ``sinkConnectionId`` naming a Sorento
    ``consumer`` connection for this tenant AND (plan 22 Appendix A6) a
    ``sorentoCompanyCode`` - the anchor Sorento resolves on every call. Blank
    with ``sorento`` is a 422 ``{fieldErrors}``, never a stored configuration
    that is guaranteed to answer ``COMPANY_ANCHOR_REQUIRED``.
    """

    model_config = ConfigDict(populate_by_name=True)

    sinkImpl: str
    sinkConnectionId: Optional[str] = None
    sorentoCompanyCode: Optional[str] = None


class CompanyListResponse(ApiModel):
    data: List[CompanyItem]
    total: int
    page: int = 0


class CompanyDetailResponse(ApiModel):
    company: CompanyItem
    entities: List[EntityConfigItem]


# ── sync ──────────────────────────────────────────────────────────────────────


class SyncNowRequest(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    entityType: str = "goods_received_note"


class SyncJobItem(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    status: str
    progressTotal: int = Field(default=0, validation_alias="progress_total")
    progressDone: int = Field(default=0, validation_alias="progress_done")
    progressFailed: int = Field(default=0, validation_alias="progress_failed")
    result: Optional[Dict[str, Any]] = Field(default=None, validation_alias="result_json")
    error: Optional[str] = None
    createdAt: Optional[datetime] = Field(default=None, validation_alias="created_at")


class StagedRecordItem(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    entityType: str = Field(validation_alias="entity_type")
    sourceRef: str = Field(validation_alias="source_ref")
    docNo: Optional[str] = Field(default=None, validation_alias="doc_no")
    status: str
    # Changed fields ONLY - unchanged fields are never reported as changes
    # (AC-13-12).
    diff: Optional[Dict[str, Any]] = Field(default=None, validation_alias="diff_json")
    canonical: Optional[Dict[str, Any]] = Field(
        default=None, validation_alias="canonical_json"
    )
    errors: Optional[List[Dict[str, Any]]] = Field(
        default=None, validation_alias="errors_json"
    )
    error: Optional[str] = None
    sourceLastModified: Optional[datetime] = Field(
        default=None, validation_alias="source_last_modified"
    )
    # True when this record's diff has ANY changed field (AC-15-10). A first-sight
    # record (``{"__new__": True}``) HAS changes; a no-op re-fetch (``{}``, only
    # LastModified advanced) does not; a FAILED row (no diff) does not.
    hasChanges: bool = False

    @model_validator(mode="after")
    def _derive_has_changes(self) -> "StagedRecordItem":
        self.hasChanges = bool(self.diff)
        return self


class StagedListResponse(ApiModel):
    """The staged-record review page (AC-15-10/11).

    ``total`` is the WHOLE batch (every staged row), preserving its existing
    meaning for the current review page; ``filteredTotal`` is the count matching
    the ``changed`` filter (== ``total`` when unfiltered) for page math; and
    ``noChangeCount`` lets the FE render the collapsed "N records with no field
    changes" summary WITHOUT fetching those rows.
    """

    job: SyncJobItem
    data: List[StagedRecordItem]
    total: int
    page: int = 0
    filteredTotal: int = 0
    noChangeCount: int = 0


# ── jobs / review list (plan 15 §2, AC-15-02) ─────────────────────────────────


class SyncJobBatchItem(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    jobId: str = Field(validation_alias="job_id")
    companyId: str = Field(validation_alias="company_id")
    companyName: str = Field(validation_alias="company_name")
    databaseName: str = Field(validation_alias="database_name")
    entityType: str = Field(validation_alias="entity_type")
    status: str
    progressTotal: int = Field(default=0, validation_alias="progress_total")
    progressDone: int = Field(default=0, validation_alias="progress_done")
    progressFailed: int = Field(default=0, validation_alias="progress_failed")
    createdAt: Optional[datetime] = Field(default=None, validation_alias="created_at")
    startedAt: Optional[datetime] = Field(default=None, validation_alias="started_at")
    finishedAt: Optional[datetime] = Field(default=None, validation_alias="finished_at")
    updatedAt: Optional[datetime] = Field(default=None, validation_alias="updated_at")


class SyncJobListResponse(ApiModel):
    data: List[SyncJobBatchItem]
    total: int
    page: int = 0


# ── field-mapping editor (plan 15 §2, AC-15-40..43) ───────────────────────────


class MappingRowOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    sourcePath: str = Field(validation_alias="source_path")
    transform: str
    # The row's safe transform formula, if any (slice 16). None ⇒ the named
    # transform is authoritative.
    formula: Optional[str] = None
    # None when the stored canonical field is not delivered to Sorento (identity /
    # watermark provenance, or an extras key) - shown non-delivered (AC-15-40).
    sorentoField: Optional[str] = Field(validation_alias="sorento_field")
    canonicalField: str = Field(validation_alias="canonical_field")
    scope: str
    isRequired: bool = Field(validation_alias="is_required")
    isEnabled: bool = Field(validation_alias="is_enabled")


class SorentoFieldOut(ApiModel):
    """One accepted Sorento target for the picker (AC-15-42) - offered set only."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    field: str
    required: bool


class MappingViewResponse(ApiModel):
    entityType: str
    rows: List[MappingRowOut]
    # The accepted Sorento targets (the picker offers ONLY these) + known
    # AutoCount source paths (discovery; a free dotted path is still allowed).
    sorentoFields: List[SorentoFieldOut]
    acFields: List[str]
    # sprint-5/02 (AC-02-02) - a document entity's LINE catalog. Empty for a
    # non-document entity (master/GRN have no line scope).
    lineSorentoFields: List[SorentoFieldOut] = []
    lineAcFields: List[str] = []
    # sprint-5/12 (AC-12-21, D5) - does a "Reset to preset" action have
    # anything to apply? Derived server-side by the SAME resolver the reset
    # uses (AC-12-11), never inferred from the entity type.
    hasPreset: bool = False


class MappingUpdateRow(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    sourcePath: str
    transform: str = "string"
    sorentoField: str
    # Optional safe transform formula (slice 16). NULL/blank ⇒ the named
    # transform runs. Validated (parsed) server-side at save (AC-16-03).
    formula: Optional[str] = None
    # sprint-5/02 (AC-02-01) - which scope this row targets. Defaulting to
    # ``header`` reproduces every pre-existing (master/GRN) save request.
    # A `Literal` (S8, review nit) - "header"/"line" are the only two scopes
    # this engine has ever had (SCOPE_HEADER/SCOPE_LINE in mapping.py); a
    # typo'd third value should 422 at the wire boundary, not silently
    # coerce through `getattr(row, "scope", SCOPE_HEADER) != SCOPE_LINE`
    # everywhere it is read.
    scope: Literal["header", "line"] = "header"
    # R1 (code-review round) - write-side twin of the read-side
    # `MappingRowOut.isEnabled`. A backfill/preset can seed a fixed-field
    # line row disabled (its source_path doesn't match a real preview
    # column); the operator toggles it once they've fixed the source
    # column, or leaves it disabled to save the rest of the draft.
    isEnabled: bool = True


class MappingUpdateRequest(ApiModel):
    """``PUT .../mapping`` body.

    ``lineRows`` is the WIRE SIGNAL a header-only save needs and could never
    express before (security re-review should-fix, sprint-5/02 review round):
    a document entity's line rows are a SEPARATE scope from ``rows`` (header)
    now - ``None``/absent = line scope untouched this save, ``[]`` = the
    operator explicitly cleared every line row (wipe), a non-empty list =
    replace the line set with exactly what was submitted. Threading this
    tri-state through required a dedicated field - ``rows`` alone can never
    distinguish "no lineRows key at all" from "lineRows: []" once both arrive
    as an empty slice.

    Backward compat (one release): a caller that still sends its line rows
    INSIDE ``rows`` (``scope: "line"`` items mixed in, the pre-existing
    shape) is honoured exactly as before - those rows count as a submitted
    line scope too, same as a non-empty ``lineRows``. The router folds both
    sources together before handing them to ``CompanyService.replace_
    mapping``.
    """

    model_config = ConfigDict(populate_by_name=True)

    rows: List[MappingUpdateRow]
    lineRows: Optional[List[MappingUpdateRow]] = None


# ── reset to preset (sprint-5/12 §2.2, AC-12-10..15) ─────────────────────────


class MappingResetRequest(ApiModel):
    """``POST .../mapping/reset-preset`` body.

    ``dryRun`` defaults to True so a malformed/empty body previews rather
    than writes - the foolproof default for a whole-mapping replace.
    """

    model_config = ConfigDict(populate_by_name=True)

    dryRun: bool = True


class MappingResetRow(ApiModel):
    """One preset row the reset WOULD write, with its diff classification."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    canonicalField: str = Field(validation_alias="canonical_field")
    sourcePath: str = Field(validation_alias="source_path")
    transform: str
    formula: Optional[str] = None
    enabled: bool
    isRequired: bool = Field(validation_alias="is_required")
    #: ``added`` | ``changed`` | ``unchanged`` (AC-12-12).
    change: str
    # Set ONLY when ``enabled`` is False, and names the ACTUAL cause (UAC
    # amendment 2026-09-22): "column not returned by the source" or
    # "withheld by the preset".
    disabledReason: Optional[str] = Field(default=None, validation_alias="disabled_reason")


class MappingResetRemovedRow(ApiModel):
    """One CURRENT header row the preset does not carry - dropped by the
    reset, shown under the dialog's "Removed" section first."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    canonicalField: str = Field(validation_alias="canonical_field")
    sourcePath: str = Field(validation_alias="source_path")
    transform: str
    formula: Optional[str] = None


class MappingResetPreview(ApiModel):
    """``dryRun=true``'s answer (AC-12-12) - the exact diff, nothing written."""

    label: str
    rows: List[MappingResetRow]
    removed: List[MappingResetRemovedRow]


# ── formula catalog + simulators (plan 16 §3, AC-16-13/21/30) ─────────────────


class FormulaTestRequest(ApiModel):
    """A single-formula parity check (AC-16-21): a mock ``value`` + a formula."""

    model_config = ConfigDict(populate_by_name=True)

    formula: str
    # The mock input value - the vendor sends strings, but a number/bool/null is
    # accepted too (the evaluator coerces).
    value: Any = None


class FormulaTestResponse(ApiModel):
    ok: bool
    output: Any = None
    error: Optional[str] = None


class SimulateRequest(ApiModel):
    """A whole-mapping simulation (AC-16-30): a mock AutoCount record, optionally
    with DRAFT (unsaved) rows to preview an in-progress edit."""

    model_config = ConfigDict(populate_by_name=True)

    record: Dict[str, Any]
    # A sane defensive cap (review-round nit) - a mapping draft is operator-
    # authored (a handful to a few dozen rows per entity in practice); this
    # is not a real business constant, just a ceiling against a pathological
    # payload reaching the simulator unbounded.
    rows: Optional[List[MappingUpdateRow]] = Field(default=None, max_length=500)
    # sprint-5/02 (AC-02-22) - a document entity's fetched line records for
    # the picked header, so Simulate can preview the header AND its lines
    # together (aggregates, status formula) without saving anything. Capped
    # at the SAME ceiling the live SQL source enforces per header
    # (``MAX_DOCUMENT_LINES_PER_HEADER``, review-round nit) - Simulate must
    # never accept a payload the real pipeline would already have rejected.
    # GL-ACCOUNTS-SS - the schema allows the LARGEST per-entity cap; the
    # entity's own cap (`document_line_cap`) is re-checked in the service.
    lines: Optional[List[Dict[str, Any]]] = Field(
        default=None, max_length=LARGEST_DOCUMENT_LINE_CAP
    )


class SimulateFieldResult(ApiModel):
    """One field's simulated outcome - value or a named error, side by side."""

    model_config = ConfigDict(populate_by_name=True)

    scope: str
    sourcePath: str
    canonicalField: str
    present: bool
    ok: bool
    value: Any = None
    error: Optional[str] = None


class SimulateResponse(ApiModel):
    ok: bool
    sourceRef: str = ""
    docNo: Optional[str] = None
    # The projected Sorento record (every mapped field), or None when the record
    # would be REJECTED (all-or-nothing per document).
    record: Optional[Dict[str, Any]] = None
    headerFields: List[SimulateFieldResult] = []
    lineFields: List[List[SimulateFieldResult]] = []
    errors: List[Dict[str, Any]] = []
    # sprint-5/02 (AC-02-22) - the mapped document's `status`, mirrored to the
    # top level for a document simulate (None for a non-document entity, or
    # when the record was rejected).
    status: Optional[str] = None


class MappingPresetOut(ApiModel):
    """One documented AutoCount SQL-pack preset for a document entity
    (sprint-5/02 S3, AC-02-16 "Use preset" action) - database-substituted,
    read-only. Empty list from the endpoint = no preset registered for this
    entity (a non-document entity, or a family not yet documented)."""

    model_config = ConfigDict(populate_by_name=True)

    entityType: str
    label: str
    # sprint-5/08 review round 1 (S7) - was a REQUIRED field, which made an
    # HTTP-source preset (no query text at all) impossible to return from
    # this same endpoint. Defaulted rather than split into a second route:
    # a document preset still always sends a real string.
    headerQuery: str = ""
    lineQuery: Optional[str] = None
    keyColumns: List[str] = []
    watermarkColumn: Optional[str] = None
    docDateColumn: Optional[str] = None
    fromDate: Optional[str] = None
    filterFormula: Optional[str] = None
    # ── HTTP-source preset fields only (S7) - null for a document preset ────
    path: Optional[str] = None
    keyFields: List[str] = []
    watermarkField: Optional[str] = None
    distinctOf: Optional[List[str]] = None


class SyncRunItem(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    entityType: str = Field(validation_alias="entity_type")
    # NULL for a ``skipped`` overlap tick - it never enqueued a job (AC-22-14).
    jobId: Optional[str] = Field(default=None, validation_alias="job_id")
    windowFrom: Optional[datetime] = Field(default=None, validation_alias="window_from")
    windowTo: Optional[datetime] = Field(default=None, validation_alias="window_to")
    fetchedCount: int = Field(default=0, validation_alias="fetched_count")
    stagedCount: int = Field(default=0, validation_alias="staged_count")
    failedCount: int = Field(default=0, validation_alias="failed_count")
    pushedCount: int = Field(default=0, validation_alias="pushed_count")
    outcome: Optional[str] = None
    error: Optional[str] = None
    # True when the record cap was hit - a truncated sync must never read as a
    # complete one (AC-13-46).
    truncated: bool = False
    watermarkAdvancedTo: Optional[datetime] = Field(
        default=None, validation_alias="watermark_advanced_to"
    )
    startedAt: Optional[datetime] = Field(default=None, validation_alias="started_at")
    finishedAt: Optional[datetime] = Field(default=None, validation_alias="finished_at")
    # ── cost columns (plan 22 §2.7, AC-22-17) ────────────────────────────────
    # Volume x frequency is the thing an operator must be able to judge, so the
    # rows READ and the wall time are first-class, not buried in a job payload.
    # Every API-path run reports ``manual`` with zero adds/updates/deletes.
    mode: str = "manual"
    rowsScanned: int = Field(default=0, validation_alias="rows_scanned")
    addedCount: int = Field(default=0, validation_alias="added_count")
    updatedCount: int = Field(default=0, validation_alias="updated_count")
    deletedCount: int = Field(default=0, validation_alias="deleted_count")
    durationMs: Optional[int] = Field(default=None, validation_alias="duration_ms")
    # SS-SO-FAST-QUEUE - time the run's job waited for a worker.
    queueWaitMs: Optional[int] = Field(default=None, validation_alias="queue_wait_ms")
    # Why a ``skipped`` tick never ran (the overlap guard, AC-22-14).
    skipReason: Optional[str] = Field(default=None, validation_alias="skip_reason")
    # ── push request accounting (fix/push-marks-per-chunk, prod 2026-09-07) ──
    # How many chunk POSTs this run's push made, how many of them failed, and
    # the first one's account (``{status, message}``) - an operator reading
    # `pushed_count 0` / `error` alone could not tell a lone chunk-level
    # fault from total silence.
    requests: Optional[int] = Field(default=None, validation_alias="requests")
    requestsFailed: Optional[int] = Field(default=None, validation_alias="requests_failed")
    firstFailure: Optional[Dict[str, Any]] = Field(
        default=None, validation_alias="first_failure"
    )


class SyncRunListResponse(ApiModel):
    data: List[SyncRunItem]
    total: int
    page: int = 0


class ApprovalResponse(ApiModel):
    jobId: str
    result: Dict[str, Any]


# ── direct-DB ETL (plan 22 S1, AC-22-04..07/11) ───────────────────────────────
# The wire shapes are pinned by the phase-1 frontend contract
# (``service_frontend/services/autocount-service.ts`` + ``types/autocount.ts``).


class SqlConnectionItem(ApiModel):
    """One tenant ``sql_database`` connection the task editor may pick."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    name: str
    dialect: str
    database: str


class SqlColumnOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    name: str
    type: str


class SqlTableOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    name: str
    columns: List[SqlColumnOut]


class SqlSchemaNodeOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    name: str
    tables: List[SqlTableOut]


class SqlSchemaResponse(ApiModel):
    """``GET /autocount/sql/connections/{id}/schema`` - the cached tree."""

    connectionId: str
    dialect: str
    database: str
    schemas: List[SqlSchemaNodeOut]
    introspectedAt: datetime


class SqlPreviewRequest(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    connectionId: str
    query: str = ""
    # Plan 22 S5 - previewing a document's ``lineQuery`` (which carries a
    # ``:doc_key`` bound param). ``bindDocKey=false`` (every non-document
    # preview) runs the query exactly as before; ``true`` binds ``docKey``
    # (blank/None = a harmless NULL bind, just enough to let the query
    # execute for column discovery) - a SEPARATE flag from the value itself
    # because an ordinary header-query preview also sends no ``docKey`` and
    # must NOT be treated as parameterized.
    bindDocKey: bool = False
    docKey: Optional[str] = None


class SqlPreviewResponse(ApiModel):
    """``POST /autocount/sql/preview`` - at most 100 rows; ``truncated`` is a
    fact (a 101st row existed), so the UI never presents a capped preview as
    the whole set (AC-22-06)."""

    columns: List[SqlColumnOut]
    rows: List[Dict[str, Any]]
    rowCount: int
    truncated: bool
    durationMs: int


# ── open REST API source (sprint-5/08, AC-08-14/15) ───────────────────────────


class HttpConnectionItem(ApiModel):
    """One tenant ``autocount`` connection the Source tab's API picker may
    pick, badged by its auth mode (AC-08-15)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    name: str
    baseUrl: str = Field(default="", validation_alias="base_url")
    auth: Literal["basic", "none"] = "basic"


class HttpPreviewRequest(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    # sprint-5/11 (AC-11-21) - the FE's preview-job start always sends this
    # (`scope: 'sample'`); accepted and ignored server-side (the ROUTE
    # itself already fixes the scope) so the wire contract's redundant echo
    # never 422s on an unrecognised field.
    scope: Optional[str] = None
    connectionId: str
    path: str = ""
    distinctOf: Optional[List[str]] = None
    # sprint-5/10 (AC-10-05, R9) - operator-authored cross-endpoint joins,
    # applied in order over the sampled page. Plain dicts, never a typed
    # nested schema - ``as`` is a reserved Python keyword and every entry's
    # shape is validated dict-by-dict in the service
    # (``http_source.lookups.validate_lookups``) at SAVE time; the preview
    # route only walks what it is given.
    lookups: Optional[List[Dict[str, Any]]] = None
    # sprint-5/10 S5a follow-up (AC-10-82) - the operator's DRAFT combine
    # step, same "plain dict, service validates" contract as `lookups`
    # above (`http_source.combine.validate_combine` at the service layer;
    # the preview route only runs what it is given). Omitted (`None`) never
    # runs combine at all - the response is unaffected.
    combine: Optional[Dict[str, Any]] = None
    # When both are given, the preview also records `resultColumns`/
    # `lastPreviewAt` on the task (AC-08-14) - exactly as the SQL preview
    # does, so the Source tab's column pickers see it without a second call.
    companyId: Optional[str] = None
    entityType: Optional[str] = None


class HttpPreviewColumnsRequest(ApiModel):
    """``POST /autocount/http/preview-columns`` (AC-10-05) - the lookup
    editor's own probe: just a connection + a path, no distinct/lookups."""

    model_config = ConfigDict(populate_by_name=True)

    connectionId: str
    path: str = ""


class PreviewColumnsResponse(ApiModel):
    columns: List[str] = []


class HttpPreviewColumnOut(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    name: str
    sample: Optional[str] = None


class LookupPreviewCountOut(ApiModel):
    """One lookup's Test-time result (AC-10-05)."""

    model_config = ConfigDict(populate_by_name=True)

    alias: str
    matched: int
    missed: int


class EtlSourceConfigIn(ApiModel):
    """The task's ``source_config`` document as the editor sends it (plan 22
    §2.4). Every field is optional on the wire - a draft may be partial; the
    service validates + normalises (AC-22-11) and 422s with ``fieldErrors``."""

    model_config = ConfigDict(populate_by_name=True)

    connectionId: Optional[str] = None
    # sprint-5/08 (AC-08-13) - which fetch implementation this task saves as.
    # ``None``/``'sql_db'`` keep the SQL shape below; ``'autocount_http'``
    # routes to the HTTP shape at the bottom of this schema - ONE envelope,
    # never a second endpoint. A stray key from the OTHER shape is simply not
    # copied into the clean config the service persists (dropped, never 422).
    sourceImpl: Optional[str] = None
    query: str = ""
    lineQuery: Optional[str] = None
    keyColumns: List[str] = []
    watermarkColumn: Optional[str] = None
    comparedColumns: List[str] = []
    fromDate: Optional[str] = None
    # ── documents only (plan 22 S5) ───────────────────────────────────────
    # The header column the from-date filters (a document's OWN date, e.g.
    # `DocDate` - deliberately separate from `watermarkColumn`/`LastModified`,
    # which drives change detection, not the sync's date floor).
    docDateColumn: Optional[str] = None
    # sprint-5/02 (AC-02-11) - a document task's optional header filter,
    # authored ONLY via the AutocountFormulaBuilder (never free text). The
    # line-column pickers this slot replaces (`lineKeyColumn`/
    # `lineProductColumn`/`lineWarehouseColumn`) are gone - a document's line
    # fields are persisted `ac_field_mapping` rows now (AC-02-01), saved
    # through the mapping editor's PUT, not this task-config PUT.
    filterFormula: Optional[str] = None
    # Plan 36 - the document line-fingerprint sweep query. Not an editor
    # field (the editor echoes back what it loaded): omitted / null / blank
    # keeps the stored one (or the entity preset's when none is stored), so a
    # Source-tab Save never wipes it. A changed text resets the task's
    # fingerprint rows.
    fingerprintQuery: Optional[str] = None
    incrementalMinutes: int = 15
    # SS-SO-FAST-QUEUE - a seconds cadence (document tasks with a watermark,
    # floor 15; ``validate_schedule`` gates it). None = minutes.
    incrementalSeconds: Optional[int] = None
    reconcileMode: str = "dailyAt"
    reconcileHours: Optional[int] = None
    reconcileAt: Optional[str] = None
    # SS-SO-FAST-QUEUE - the IANA zone ``reconcileAt`` is read in. None = the
    # legacy UTC reading (never replaced by the new-task default).
    reconcileTimezone: Optional[str] = None
    # SS-QUIET-HOURS - per-task off hours (no scheduled incremental inside
    # the window). ``quietHoursEnabled`` None = not sent (an older client):
    # the stored window is left as it is.
    quietHoursEnabled: Optional[bool] = None
    quietHoursStart: Optional[str] = None
    quietHoursEnd: Optional[str] = None
    quietHoursTimezone: Optional[str] = None
    # ── HTTP (open REST API) shape only (sprint-5/08, AC-08-13) ──────────────
    # AUTOCOUNT-LOAD-STRATEGY s6 - the task's own pause between pages
    # (0-90 s, validated by the service; loose here so the 422 names the
    # field). Omitted = keep the stored value; null / blank = the
    # connection's value (the router keeps that distinction).
    pagePauseSeconds: Optional[Any] = None
    path: Optional[str] = None
    keyFields: List[str] = []
    watermarkField: Optional[str] = None
    comparedFields: List[str] = []
    distinctOf: Optional[List[str]] = None
    # sprint-5/10 (AC-10-01, R9) - see ``HttpPreviewRequest.lookups`` for why
    # this stays a plain dict list rather than a typed nested schema.
    # review round 1 should-fix 4 - ``Optional[...] = None``, NOT a `[]`
    # default: a client that omits the key on the wire must KEEP whatever is
    # already stored (``_validate_http_config`` reads ``None`` that way);
    # only an EXPLICIT `[]` clears a task's saved lookups.
    lookups: Optional[List[Dict[str, Any]]] = None
    # sprint-5/10 S5a follow-up (AC-10-76/80) - the operator's SAVED combine
    # step, same "plain dict, service validates" contract as ``lookups``
    # above. Review round 5 (R5-B): UNLIKE ``lookups`` (whose own empty-list
    # sentinel already distinguishes "omitted" from "explicit clear"),
    # ``combine`` has no such third value at the JSON level - an explicit
    # ``null`` and an omitted key would otherwise both decode to the SAME
    # Python ``None``. The router (``routers/companies.py``) reads
    # ``model_fields_set`` to tell them apart BEFORE the dict reaches the
    # service layer (a field genuinely absent from the wire is dropped from
    # the raw dict entirely) - see ``EtlService._update_http_task``'s own
    # ``"combine" in raw`` gate.
    combine: Optional[Dict[str, Any]] = None


class InitialLoadProgress(ApiModel):
    """A paged pass in progress (plan sprint-5/03 S1/S4, AC-03-03/21) - the
    wire shape of ``AcWatermark.cursor_json["pass"]``, typed (NIT, review
    round 2 - was a bare ``Dict[str, Any]``, which let the shape drift
    silently)."""

    complete: bool
    pagesDone: int
    lastMark: Optional[Any] = None
    kind: Optional[str] = None


class BrandContractGate(ApiModel):
    """sprint-5/08 (AC-08-33/AC-08-20 S5) - non-null only for a `brand` task
    whose consumer does not yet accept brands; drives the Review & Activate
    banner ("Consumer contract 2.2 - brands land when 2.3 is deployed")."""

    version: Optional[float] = None
    requiredVersion: float


class ContractGate(ApiModel):
    """sprint-5/10 (AC-10-69) - the GENERALISED replacement
    ``brandContractGate`` folds into by VALUE (never removed from the wire -
    see ``EtlTaskResponse``'s own note). Non-null whenever the task's own
    entity has something to warn about."""

    entity: str
    version: Optional[float] = None
    requiredVersion: float
    # "not_accepted": new enough, but the consumer does not list this entity.
    reason: Optional[str] = None


class EtlTaskUpdate(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    # Plan 33 - omitted on an alert-only save (only the alert fields below).
    sourceConfig: Optional[EtlSourceConfigIn] = None
    # sprint-5/08 review round 1 (B1) - the FE's real service posts
    # ``sourceImpl`` as a TOP-LEVEL sibling of ``sourceConfig`` (see
    # ``autocount-service.real.ts``'s ``updateEtlTask``), never nested inside
    # it. Without this field Pydantic silently drops the incoming key (this
    # schema has no ``model_config = ConfigDict(extra="forbid")``, so it is
    # not even a 422 - the save just falls through to the SQL branch of
    # ``EtlService.update_task`` and 422s on a missing ``query``). Kept
    # OPTIONAL and merged with ``EtlSourceConfigIn.sourceImpl`` at the router
    # (a nested value, if a caller ever sends one, still wins nothing over an
    # explicit top-level one - the router prefers the top-level field).
    sourceImpl: Optional[str] = None
    # plan 33 (AC-33-11) - failure-alert settings; ``None`` = keep the stored
    # value. Ranges are validated by the service (house per-field 422).
    alertsEnabled: Optional[bool] = None
    alertAfterFailedRuns: Optional[int] = None
    alertStaleMultiple: Optional[int] = None
    alertEmails: Optional[List[str]] = None


class RepushProgress(ApiModel):
    """The last "Re-push all" (``repush_progress.state_of``). ``refused`` =
    records the consumer refused or that could not be mapped; they do not wait
    and are not sent again by themselves."""

    state: Literal["reading", "sending", "done"]
    startedAt: Optional[datetime] = Field(None, validation_alias="started_at")
    finishedAt: Optional[datetime] = Field(None, validation_alias="finished_at")
    refused: int = 0


class EtlTaskResponse(ApiModel):
    """``GET/PUT .../etl-task`` - one per-(company, entity) DB extraction task,
    anchored on ``ac_entity_config`` (decision Q13).

    Everything below ``sourceConfig`` is READ-ONLY on the wire: it is state the
    server stamps (a save, a dry run, a run), never something the editor sends.
    """

    companyId: str
    entityType: str
    etlStatus: str
    activatedAt: Optional[datetime] = None
    # sprint-5/08 (AC-08-30) - which fetch implementation this task saves as.
    sourceImpl: str = "sql_db"
    sourceConfig: Dict[str, Any]
    # The saved query's result columns, from the validation preview every PUT
    # runs - the Mapping tab's source picker (AC-22-09).
    resultColumns: List[str] = []
    # The saved LINE query's result columns (sprint-5/02, AC-02-06) - the
    # Mapping tab's Line-fields source picker.
    lineResultColumns: List[str] = []
    # The activate-once gate (AC-22-18); CLEARED by every config save.
    lastPreviewAt: Optional[datetime] = None
    # The last preview's genuinely-``failed`` count (S5 review SHOULD-FIX 4b) -
    # NOT ``retryable``. ``activate_task`` refuses while this is truthy.
    lastPreviewFailedCount: Optional[int] = None
    lastRunAt: Optional[datetime] = None
    # The LAST RUN's task-level failure (AC-22-19). A Sorento anchor 422 lands
    # here with its code, never as a per-record failure (Appendix A6).
    lastRunError: Optional[str] = None
    lastRunErrorCode: Optional[str] = None
    # SS-KNOCKOFFS-NULL-KEY 2b - the LAST finished run's consumer sends (chunk
    # POSTs) and how many failed, so a partly-failed push reads "Delivered
    # with errors (N of M sends failed)", never a bare "Last run failed".
    lastRunRequests: Optional[int] = None
    lastRunRequestsFailed: Optional[int] = None
    # SS-REPUSH-ALL - records that still wait to be sent (all of them, no
    # limit), the last re-push, when sending goes on while it is held back (off
    # hours), and the last run's error when it sent none although some wait.
    waitingToSend: int = 0
    repush: Optional[RepushProgress] = None
    sendResumesAt: Optional[datetime] = None
    sendError: Optional[str] = None
    # AUTOCOUNT-LOAD-STRATEGY s6 - the run-time hint under the task's own
    # "Pause between pages" (``services/page_pause_hint.task_page_run_hint``).
    pageRunHint: Optional[Dict[str, Any]] = None
    # ── schedule (plan 22 S3, AC-22-12/13) ───────────────────────────────────
    # When the sweep will next fire each cadence - armed at activate/resume,
    # recomputed on every PUT. NULL for a draft/paused task (the sweep never
    # dispatches it).
    nextIncrementalAt: Optional[datetime] = None
    nextReconcileAt: Optional[datetime] = None
    # ── continuation (plan sprint-5/03 S1/S4, AC-03-03/21) ───────────────────
    # A paged pass in progress (initial, incremental or reconcile) - derived
    # from ``AcWatermark.cursor_json["pass"]``. ``None`` once no pass is open
    # (never configured, or the last one completed) - the FE offers no
    # "continues" affordance in that case.
    initialLoad: Optional[InitialLoadProgress] = None
    # sprint-5/08 (AC-08-33/AC-08-20 S5) - non-null only for a `brand` task
    # on a Sorento-sink company whose consumer does not yet accept brands.
    # KEPT AS-IS (ruling, sprint-5/10 coordinator): the frontend type still
    # reads only this field; its rename/removal is a later FE slice.
    brandContractGate: Optional[BrandContractGate] = None
    # sprint-5/10 (AC-10-69) - the GENERALISED gate (today: `brand`,
    # `product`), added alongside `brandContractGate` above, never replacing
    # it in this slice.
    contractGate: Optional[ContractGate] = None
    # plan 13 (AC-13-30) review round 2 S8 fix - `stock_balance` ONLY:
    # `null` = Push may be chosen; `{"version", "requiredVersion": 2.5}`
    # (optionally carrying `"reason": "config_error"`) when the consumer
    # contract is shut - the existing `stock_push_gate_error` dict, passed
    # through VERBATIM; `{"reason": "no_snapshot"}` when the contract is
    # open but the task holds no READY, unexpired snapshot to seed a
    # first push from. `null` for every other entity. A loose
    # `Dict[str, Any]` (never a fixed sub-model like `ContractGate` above)
    # because its shape genuinely varies by reason - the Schedule tab
    # reads ONLY this field to decide whether Push is offered (D18).
    pushGate: Optional[Dict[str, Any]] = None
    # sprint-5/10 (AC-10-10) - `push` (default) or `pull`.
    deliveryMode: str = "push"
    # sprint-5/10 review round 4 (SF-4) - the COMBINED, POST-GROUP schema a
    # combine-carrying task's own rows carry (`groupBy + carry +
    # measures[].alias`); `[]` when no combine step is configured. ADDITIVE
    # alongside `resultColumns` above (the pre-combine raw/lookup set,
    # unchanged) - never a replacement for it.
    combineOutputColumns: List[str] = []
    # sprint-5/11 (AC-11-23/27) - the id of this task's IN-FLIGHT preview
    # job, if any (`ac_entity_config.preview_job_id`). `None`/absent = no
    # preview in flight; lets a remounted editor re-attach.
    previewJobId: Optional[str] = None
    # plan 33 (AC-33-11/12) - the failure-alert settings (defaults resolved)
    # and the open incident, `null` when there is none.
    alertsEnabled: bool = True
    alertAfterFailedRuns: int = 2
    alertStaleMultiple: int = 3
    alertEmails: List[str] = []
    openIncident: Optional[OpenIncident] = None


class HttpPreviewResponse(ApiModel):
    """``POST /autocount/http/preview`` - one page-1 sample (AC-08-14).

    ``task`` (sprint-5/08 review round 7) echoes the SAME task shape
    ``EtlTaskResponse``/every lifecycle route already returns -
    non-null only when the request named both ``companyId``/``entityType``
    AND the preview succeeded (the service's own stamping gate). The Source
    tab's Test button reads it to `apply()` the freshly-stamped
    ``lastPreviewAt``/``resultColumns`` directly, with no second fetch and no
    race against a save landing in between (round 6 tried a `reload()`
    instead - superseded, see ``task-editor-view.tsx``'s ``onHttpPreviewSuccess``).
    """

    envelope: Literal["paged", "list"]
    totalCount: Optional[int] = None
    columns: List[HttpPreviewColumnOut] = []
    rows: List[Dict[str, Any]] = []
    durationMs: int = 0
    task: Optional[EtlTaskResponse] = None
    # sprint-5/10 (AC-10-05) - per-lookup {alias, matched, missed} counts.
    lookups: List[LookupPreviewCountOut] = []
    # sprint-5/10 S5a follow-up (AC-10-82) - the combine funnel, present
    # ONLY when the request carried a `combine` block (`rows`/`columns`
    # above are then the COMBINED shape, not the pre-combine sample); every
    # field stays `None`/omitted for a plain lookup preview, so that
    # response is unaffected.
    rowsIn: Optional[int] = None
    excludedCount: Optional[int] = None
    groups: Optional[int] = None
    droppedByRule: Optional[Dict[str, int]] = None
    rowsOut: Optional[int] = None
    roundedCount: Optional[int] = None
    # review round 5 (R5-A) - the PRE-combine column set the walk produced
    # (raw source columns + lookup aliases + computed aliases, i.e. exactly
    # what `columns` was before the combine step ran) - present ONLY when
    # the request carried a `combine` block, same gate as the funnel fields
    # above. The Source tab's group-by/measure/require pickers must stay
    # pre-combine (they pick what a formula may REFERENCE, not the grouped
    # OUTPUT `combineOutputColumns` already carries), and on the FIRST Test
    # of a brand-new stock task there is no saved entity row yet to echo
    # (`task` is null), so the FE has nothing else pre-combine to read.
    preCombineColumns: Optional[List[str]] = None
    # confirm round 2 (B1, AC-10-01/AC-10-09) - the RAW columns of the walked
    # endpoint: never a lookup alias, never a combine computed alias, and
    # ALWAYS present (lookups or not, combine or not), unlike the two
    # combine-gated fields above. `columns` is by design the MERGED shape
    # (raw UNION every alias the REQUEST's lookups carried, so the grid can
    # show enriched values), which makes it useless as the Lookups editor's
    # "names already taken" set - an alias the very same request introduced
    # collided with itself. This is the one field that answers that question,
    # and it is the SAME set the backend itself stores as `result_columns`
    # and re-validates saves against.
    rawColumns: List[str] = []


class PreviewJobStartOut(ApiModel):
    """202 body of either preview-job start route (AC-11-22) -
    ``types/autocount.ts``'s ``AutocountPreviewJobStart``."""

    jobId: str
    status: str


class PreviewJobProgressOut(ApiModel):
    """``AutocountPreviewJobProgress`` (AC-11-27/40) - every field ``None``
    whenever it is not known yet, never guessed."""

    stage: Optional[str] = None
    pagesDone: Optional[int] = None
    pagesTotal: Optional[int] = None


class PreviewJobTaskErrorOut(ApiModel):
    """``AutocountEtlTaskError`` (Appendix A6) - a ``full``-scope Sorento
    anchor failure, rendered as its own banner rather than a generic one."""

    code: str
    message: str


class PreviewJobOut(ApiModel):
    """``GET /autocount/previews/{jobId}`` / the cancel route's own body
    (AC-11-22/24/27) - ``types/autocount.ts``'s ``AutocountPreviewJob``.
    ``result`` is the landed ``{scope, preview}``/``{scope, task, preview}``
    shape (``AutocountPreviewJobResult``) ONLY once ``status == 'done'``."""

    id: str
    scope: str
    status: str
    progress: Optional[PreviewJobProgressOut] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    taskError: Optional[PreviewJobTaskErrorOut] = None
    fieldErrors: Optional[Dict[str, str]] = None
    createdAt: Optional[datetime] = None


class EtlRunStartResponse(ApiModel):
    """``POST .../etl-task/run`` - the manual run just enqueued. ``runId`` is
    empty until the handler creates the run row, which under a real worker
    happens after this returns (eager dev/test runs it inline)."""

    runId: str = ""
    jobId: str
    status: str
    task: EtlTaskResponse


class EtlRepushResponse(ApiModel):
    """``POST .../etl-task/repush`` (plan sprint-5/07, AC-07-13..19) - clears
    this task's change-tracking rows so the next reconcile re-pushes every
    document. ``nextReconcileAt`` mirrors what the server armed: ``now(utc)``
    for an `active` task (the next sweep claims a reconcile), ``None`` for a
    `paused` one (nothing scheduled until resumed). ``status`` is the task's
    `etlStatus`, unchanged by this call."""

    clearedCount: int
    nextReconcileAt: Optional[datetime] = None
    status: str


class PreviewResponse(ApiModel):
    """The dry-run verdict shown at the approval gate (AC-14-20). ``preview``
    carries either the per-record predictions + summary, or a "nothing to
    preview" shape for a logging-sink company - the service owns the shape."""

    jobId: str
    preview: Dict[str, Any]


# ── human-invoked pull (sprint-5/10 §2.4/2.6, AC-10-32/33/37) ────────────────


class PullSnapshotOut(ApiModel):
    """One snapshot's header (AC-10-32) - the wire shape the operator routes
    AND (later, S4) the public gateway both project from
    ``services.pull_service.snapshot_header``. Per-entity counters are
    optional so ONE shape covers every entity without a discriminated union
    the caller must branch on to read it."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    entityType: str
    companyId: str
    companyCode: Optional[str] = None
    status: str
    requestedVia: str
    createdAt: Optional[datetime] = None
    extractedAt: Optional[datetime] = None
    expiresAt: Optional[datetime] = None
    recordCount: int = 0
    complete: bool = False
    contentHash: Optional[str] = None
    sourcePageSize: Optional[int] = None
    error: Optional[Dict[str, Any]] = None
    excludedCount: int = 0
    excludedRows: List[Dict[str, Any]] = []
    # product-only (AC-10-63)
    zeroListPriceCount: Optional[int] = None
    negativeListPriceCount: Optional[int] = None
    enrichMissCount: Optional[int] = None
    # stock-only (AC-10-42/43/66/81, S5b)
    zeroPairs: Optional[int] = None
    negativePairs: Optional[int] = None
    fractionalPairs: Optional[int] = None
    excludedNonzeroCount: Optional[int] = None
    negativePairList: Optional[List[Dict[str, Any]]] = None
    # sprint-5/11 S5 (AC-11-42, closes BL-SS-236) - present ONLY while
    # `status == 'building'` AND a beat has landed with a known `pagesTotal`
    # (`services.pull_service.PullService.snapshot_progress`); every route
    # returning this model sets `response_model_exclude_unset=True` (review
    # round 2, item 2 - NOT `exclude_none`, which would also drop the
    # always-present `extractedAt`/`expiresAt`/`contentHash`/`sourcePageSize`
    # nulls `types/autocount.ts` declares required) so an unknown progress
    # is OMITTED from the wire, never a bare `null`. `pagesDone`/
    # `pagesTotal` are STAGE-RELATIVE, never monotonic across the whole
    # build - pages during `source`/`lookup:<alias>`, rows during `storing`
    # (mirrors Appendix A's own note, sprint-5/10-autocount-pull-review.md).
    progress: Optional[PreviewJobProgressOut] = None


class PullSnapshotListResponse(ApiModel):
    data: List[PullSnapshotOut]
    total: int
    page: int


class PullSnapshotRowsPageOut(ApiModel):
    """``GET .../rows`` - one page, served exactly as stored (AC-10-33)."""

    snapshotId: str
    page: int
    pageSize: int
    totalPages: int
    recordCount: int
    rows: List[Dict[str, Any]]


class PullSnapshotBuildRequest(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    companyId: str
    entityType: str


class PullApiKeyOut(ApiModel):
    """One issued key - never the plaintext, never the hash (AC-10-27/37).
    Wire shape pinned by the shipped frontend contract
    (``service_frontend/types/autocount.ts::AutocountPullApiKey``)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    name: str
    companyIds: List[str] = Field(validation_alias="company_ids")
    scopes: List[str] = Field(default_factory=lambda: ["pull"])
    keyPrefix: str = Field(validation_alias="key_prefix")
    createdAt: Optional[datetime] = Field(default=None, validation_alias="created_at")
    lastUsedAt: Optional[datetime] = Field(default=None, validation_alias="last_used_at")
    revokedAt: Optional[datetime] = Field(default=None, validation_alias="revoked_at")


class PullApiKeyCreateInput(ApiModel):
    """``POST /autocount/pull/keys`` body - pinned by
    ``AutocountPullApiKeyCreateInput``."""

    model_config = ConfigDict(populate_by_name=True)

    name: str
    companyIds: List[str] = []
    # Plan 55: absent = ["pull"]; ``write_back`` also needs companies.manage.
    scopes: Optional[List[Literal["pull", "write_back"]]] = None


class PullApiKeyIssuedOut(ApiModel):
    """The ONE moment the plaintext key is ever shown - pinned by
    ``AutocountPullApiKeyIssued``."""

    key: PullApiKeyOut
    plaintext: str


# ── document feeds (sprint-5/14) ──────────────────────────────────────────────


class DocFeedRunOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    # The job this run belongs to: "Run now" answers it, so a screen can follow the run.
    jobId: Optional[str] = Field(default=None, validation_alias="job_id")
    feed: str
    kind: str
    dryRun: bool = Field(validation_alias="dry_run")
    dayFrom: Optional[date] = Field(default=None, validation_alias="day_from")
    dayTo: Optional[date] = Field(default=None, validation_alias="day_to")
    requests: Optional[int] = None
    fetchedCount: int = Field(default=0, validation_alias="fetched_count")
    summary: Optional[Dict[str, Any]] = Field(default=None, validation_alias="summary_json")
    outcome: Optional[str] = None
    error: Optional[str] = None
    errorCode: Optional[str] = Field(default=None, validation_alias="error_code")
    startedAt: datetime = Field(validation_alias="started_at")
    finishedAt: Optional[datetime] = Field(default=None, validation_alias="finished_at")
    durationMs: Optional[int] = Field(default=None, validation_alias="duration_ms")


class DocFeedBackfillOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    feed: str
    dryRun: bool = Field(validation_alias="dry_run")
    fromDay: date = Field(validation_alias="from_day")
    toDay: date = Field(validation_alias="to_day")
    nextDay: date = Field(validation_alias="next_day")
    status: str
    # S8 (review round 1) - Start's own answer needs the job id (matches
    # stop/resume/discard, which never carried one to begin with either -
    # this is the one wire field that makes ALL four backfill actions
    # answer the SAME shape).
    jobId: Optional[str] = Field(default=None, validation_alias="job_id")
    daysTotal: int = Field(default=0, validation_alias="days_total")
    daysDone: int = Field(default=0, validation_alias="days_done")
    error: Optional[str] = None
    errorCode: Optional[str] = Field(default=None, validation_alias="error_code")
    startedAt: datetime = Field(validation_alias="started_at")
    finishedAt: Optional[datetime] = Field(default=None, validation_alias="finished_at")


class DocFeedContractGateOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    version: Optional[float] = None
    requiredVersion: float
    reason: Optional[str] = None


class DocFeedScheduleOut(BaseModel):
    """sprint-5/19 - the feed's cadence, Entities' schedule shape: the poll
    is `incrementalMinutes`, the deletion sweep is `reconcile*`."""

    model_config = ConfigDict(populate_by_name=True)

    incrementalMinutes: int
    reconcileMode: str
    reconcileHours: Optional[int] = None
    reconcileAt: Optional[str] = None


class DocFeedScheduleIn(BaseModel):
    """Loose on purpose: the service validates with the SAME rule set as the
    ETL schedule (`etl_service.validate_schedule`) and answers the house
    per-field 422, so a bad value never surfaces as Pydantic's own shape."""

    model_config = ConfigDict(populate_by_name=True)

    incrementalMinutes: Optional[Any] = None
    reconcileMode: Optional[Any] = None
    reconcileHours: Optional[Any] = None
    reconcileAt: Optional[Any] = None


class DocFeedWindowOut(BaseModel):
    """DOC-FEED-WINDOW - which vendor door the poll reads, how many days
    back each tick reaches, and how many DocDate days the re-check reads."""

    model_config = ConfigDict(populate_by_name=True)

    pollBasis: str
    pollLookbackDays: int
    recheckDays: int
    # AUTOCOUNT-LOAD-STRATEGY s6 - the feed's own pause between two day
    # reads; None = the connection's "Pause between pages".
    pagePauseSeconds: Optional[float] = None


class DocFeedWindowIn(BaseModel):
    """Loose on purpose (same reason as `DocFeedScheduleIn`): the service
    validates and answers the house per-field 422."""

    model_config = ConfigDict(populate_by_name=True)

    pollBasis: Optional[Any] = None
    pollLookbackDays: Optional[Any] = None
    recheckDays: Optional[Any] = None
    pagePauseSeconds: Optional[Any] = None


class DocFeedItemOut(ApiModel):
    model_config = ConfigDict(populate_by_name=True)

    feed: str
    mode: str
    schedule: DocFeedScheduleOut
    window: DocFeedWindowOut
    connectionId: Optional[str] = None
    book: Optional[str] = None
    cursorDay: Optional[date] = None
    nextPollAt: Optional[datetime] = None
    nextSweepAt: Optional[datetime] = None
    lastPollAt: Optional[datetime] = None
    lastPollOkAt: Optional[datetime] = None
    lastSweepOkAt: Optional[datetime] = None
    fullBackfillDoneAt: Optional[datetime] = None
    # SLOW-MOVING-BACKFILL S0.3 - the backfill range floor and the earliest
    # from-day a completed live backfill of this feed ran from: the dialog
    # derives the same run-once rule start_backfill applies.
    backfillFloor: Optional[date] = None
    fullBackfillFromDay: Optional[date] = None
    contractGate: Optional[DocFeedContractGateOut] = None
    retryableCount: int = 0
    failedCount: int = 0
    lastRun: Optional[DocFeedRunOut] = None
    backfill: Optional[DocFeedBackfillOut] = None


class EligibleConnectionOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    book: str


class DocFeedsViewOut(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    feeds: List[DocFeedItemOut]
    eligibleConnections: List[EligibleConnectionOut]


class DocFeedUpdateIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    connectionId: Optional[str] = None
    mode: str
    # sprint-5/19 - omitted = the stored schedule is kept.
    schedule: Optional[DocFeedScheduleIn] = None
    # DOC-FEED-WINDOW - omitted = the stored window is kept.
    window: Optional[DocFeedWindowIn] = None


class DocFeedRunStartIn(BaseModel):
    kind: str  # "poll" | "sweep"


class DocFeedRunStartOut(BaseModel):
    jobId: str


class DocFeedBackfillStartIn(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    dryRun: bool
    # S4 (review round 1) - typed `date`, not `str`: Pydantic itself 422s a
    # malformed ISO string (`{"fromDay": "2026-13-01"}`) instead of a bare
    # `date.fromisoformat` raising `ValueError` in the ROUTER and turning
    # into an unhandled 500.
    fromDay: Optional[date] = None
    toDay: Optional[date] = None


class DocFeedIssueOut(ApiModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    feed: str
    book: str
    docKey: int = Field(validation_alias="doc_key")
    docNo: Optional[str] = Field(default=None, validation_alias="doc_no")
    docDate: Optional[date] = Field(default=None, validation_alias="doc_date")
    sourceModifiedAt: Optional[datetime] = Field(default=None, validation_alias="source_modified_at")
    kind: str
    errors: Dict[str, Any] = Field(default_factory=dict, validation_alias="errors_json")
    warnings: Optional[List[str]] = Field(default=None, validation_alias="warnings_json")
    attempts: int = 0
    firstAt: Optional[datetime] = Field(default=None, validation_alias="first_at")
    lastAt: Optional[datetime] = Field(default=None, validation_alias="last_at")


# B1 (round 2) - the HOUSE list envelope (`ListResult` on the frontend,
# `CompanyListResponse` here): `{data, total, page}`.
class DocFeedRunListOut(BaseModel):
    data: List[DocFeedRunOut]
    total: int
    page: int = 0


class DocFeedIssueListOut(BaseModel):
    data: List[DocFeedIssueOut]
    total: int
    page: int = 0


# ── calls view (plan 63 section 3.4) ─────────────────────────────────────────

CallSortField = Literal[
    "createdAt", "companyName", "book", "actingUserName", "method", "path", "docType", "docNo",
    "outcome", "responseStatus", "durationMs", "errorCode", "requestId",
]


class CallRowOut(ApiModel):
    """One logged AutoCount call as a list row (no bodies)."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    createdAt: datetime = Field(validation_alias="created_at")
    companyId: str = Field(validation_alias="company_id")
    companyName: Optional[str] = Field(default=None, validation_alias="company_name")
    book: Optional[str] = None
    actingUserId: Optional[str] = Field(default=None, validation_alias="acting_user_id")
    actingUserName: Optional[str] = Field(default=None, validation_alias="acting_user_name")
    method: str
    path: str
    docType: Optional[str] = Field(default=None, validation_alias="doc_type")
    docNo: Optional[str] = Field(default=None, validation_alias="doc_no")
    outcome: str
    responseStatus: Optional[int] = Field(default=None, validation_alias="response_status")
    durationMs: int = Field(default=0, validation_alias="duration_ms")
    errorCode: Optional[str] = Field(default=None, validation_alias="error_code")
    requestId: Optional[str] = Field(default=None, validation_alias="request_id")


class CallDetailOut(CallRowOut):
    """One call with the request JSON and the stored (already redacted) response body."""

    requestJson: Optional[Any] = Field(default=None, validation_alias="request_json")
    responseBody: Optional[str] = Field(default=None, validation_alias="response_body")
    responseTruncated: bool = Field(default=False, validation_alias="response_truncated")


class CallListResponse(ApiModel):
    data: List[CallRowOut]
    total: int
    page: int = 0


class CallPersonOut(ApiModel):
    id: str
    name: Optional[str] = None


class CallFilterOptionsOut(ApiModel):
    books: List[str]
    docTypes: List[str]
    outcomes: List[str]
    persons: List[CallPersonOut]
