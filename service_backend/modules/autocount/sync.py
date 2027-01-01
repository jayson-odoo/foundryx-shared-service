"""The sync job handler - fetch → map → stage → hold for approval.

Rides the EXISTING ``background_jobs`` table + ``register_job_handler`` (plan §5
"do not build these"). ``needs_review`` is a deliberately NON-terminal status the
retention pruner never touches - that IS the approval gate (AC-13-11). No new
job table, no bespoke worker.

Three behaviours here are the ones most likely to regress, so they are stated
plainly:

1. **Per-document all-or-nothing** (D13 / AC-13-10). A GRN whose line 3 fails
   validation is staged ``FAILED`` with **no canonical payload at all** - there
   is no half-record in existence to push by accident. Its siblings in the same
   batch are entirely unaffected, and the error names document, line and field.

2. **Watermark advances only on a clean batch** (AC-13-05, D18). Any failed
   document, any truncation, any abort → the watermark HOLDS. Re-reading a
   window is cheap and idempotent; skipping one loses documents silently, and
   nobody finds out until a reconciliation months later.

3. **Cooperative abort re-reads status FRESH from the DB** before the terminal
   step. A held ORM object says ``running`` forever - the operator's abort was
   committed on a DIFFERENT session. Eager mode (dev/test) runs this handler
   inline with no interleave, so this class of bug is INVISIBLE unless the test
   forces a real one.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session

from app.config import settings
from app.jobs.crash_text import failure_text
from app.jobs.registry import JobHandlerDef, register_job_handler
from app.jobs.service import JobService
from app.models.background_job import (
    JOB_ABORTED,
    JOB_DONE,
    JOB_FAILED,
    JOB_NEEDS_REVIEW,
    BackgroundJob,
)

from . import repush_progress
from .activity import (
    ACTIVITY_ERROR,
    ACTIVITY_SUCCESS,
    record_activity,
    record_client_calls,
    trace_id_for_job,
)
from .canonical.documents import (
    ENTITY_AR_DOCUMENTS,
    ENTITY_RECEIVABLE_ACCOUNTS,
    SQL_DOC_LINES_KEY,
    CanonicalReceivableAccount,
)
from .canonical.grn import (
    ENTITY_GOODS_RECEIVED_NOTE,
    VENDOR_DETAIL_KEY,
    VENDOR_ENTITY,
)
from .canonical.masters import (
    NO_DELETION_ENTITY_TYPES,
    ENTITY_CUSTOMER,
    ENTITY_PRODUCT,
    ENTITY_SUPPLIER,
    VENDOR_ENTITY_CUSTOMER,
    VENDOR_ENTITY_SUPPLIER,
    VENDOR_LAST_MODIFIED_PATH,
)
from .client import AutoCountError
from .write_back.link_index import refresh_links
from .http_source.book import billing_link_book, identity_scope
from .http_source.combine import (
    CombineDropError,
    apply_pull_metadata_map,
    excluded_row_for_mapping_failure,
)
from .http_source.envelope import ENVELOPE_LIST
from .http_source.errors import HttpSourceError
from .http_source.gentle import PAUSE_STOPPED_CODE
from .mapping import (
    SCOPE_HEADER,
    UNQUALIFIED_REF_ENTITIES,
    MappedDocument,
    MappingEngine,
    build_mapping_rows_for_run,
    flat_profile,
    profile_for,
)
from .models import (
    DELIVERY_MODE_PULL,
    DOC_FEED_DOCUMENT_KEYS,
    ETL_STATUS_ACTIVE,
    ETL_STATUS_PAUSED,
    PULL_SNAPSHOT_STATUS_BUILDING,
    RUN_ABORTED,
    RUN_FAILED,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    RUN_MODE_SNAPSHOT,
    RUN_SUCCESS,
    SOURCE_IMPL_AUTOCOUNT_HTTP,
    SOURCE_IMPL_SQL_DB,
    STAGED,
    STAGED_FAILED,
    STAGED_OP_DELETE,
    AcEntityConfig,
    AcStagedRecord,
    AcSyncRun,
    AcWatermark,
)
from .repositories.autocount_repository import SWEEP_NOTE_PREFIX
from .repositories import (
    CompanyRepository,
    DocFingerprintRepository,
    EntityConfigRepository,
    RowHashRepository,
    StagedRecordRepository,
    SyncRunRepository,
    WatermarkRepository,
)
from .sources import (
    FetchResult,
    SourceContext,
    SourceRecord,
    TruncatedWindowError,
    Watermark,
    main_walk_is_verified,
    source_factory,
    unverified_lookup_items,
    walk_is_verified,
)
from .sql_source.errors import (
    SqlDeleteGuardExceeded,
    SqlDocumentCapExceeded,
    SqlFilterFormulaError,
    SqlSourceError,
)

#     !!  IMPORTING THIS MODULE IS WHAT MAKES ``sql_db`` RUNNABLE.  !!
# The DB source registers itself here rather than in ``sources.py`` (which it
# imports from - registering there would be an import cycle). Every process
# that can execute a sync job imports THIS module: the API process through the
# services, the Celery worker through its explicit import. A process that had
# the handler but not the factory would fail every DB run with "no source
# implementation registered", which reads like a config fault and is not one.
from .sql_source.guard import assert_select_only, normalize_statement
from .sql_source.source import (
    CURSOR_COLUMN,
    CURSOR_KEY_COLUMNS,
    CURSOR_MARK,
    DELETE_GUARD_MIN_ABSOLUTE,
    DELETE_GUARD_RATIO,
    PageCursor,
    decode_mark,
    register_sql_db_source,
)

register_sql_db_source()

#     !!  IMPORTING THIS MODULE IS WHAT MAKES ``autocount_http`` RUNNABLE.  !!
# Same reasoning as the ``sql_source.source`` import above: this module
# already imports ``http_source.combine``/``envelope``/``errors`` (helpers),
# never ``http_source.source`` itself, so the ``autocount_http`` factory was
# registered ONLY by the API install hook (``bootstrap.py`` ->
# ``register_http_source()``) - a path the Celery worker never runs. Every
# Open API task and every pull-gateway snapshot build failed on the real
# worker with "No AutoCount source implementation registered for
# 'autocount_http'" until this import landed (prod incident, worker path
# only - eager dev/test never see it). ``http_source.source`` registers at
# its own import time now, so this bare import is sufficient.
import modules.autocount.http_source.source  # noqa: F401 - registers autocount_http on the worker path

logger = logging.getLogger("foundryx.autocount")

# The registered ``background_jobs.type``.
AUTOCOUNT_SYNC = "autocount_sync"

# plan 13 (D7, AC-13-12) review round 2 B2 fix - a PUBLIC, importable
# constant (the S0 red test's own absence-pin named it), never a bare
# string literal repeated at the one ``_fail(..., error_code=...)`` call
# site that raises it.
EXCLUDED_NONZERO = "EXCLUDED_NONZERO"

# Vendor entity per canonical entity - the URL grammar is uniform
# (``POST /api/{Entity}/Get{Entity}``), only the name varies.
VENDOR_ENTITIES = {
    ENTITY_GOODS_RECEIVED_NOTE: VENDOR_ENTITY,
    ENTITY_SUPPLIER: VENDOR_ENTITY_SUPPLIER,  # Creditor
    ENTITY_CUSTOMER: VENDOR_ENTITY_CUSTOMER,  # Debtor
}

# The nested detail-array key PER ENTITY. It is not derivable from the entity
# name - GRN's is ``GRDTL``, NOT ``GRNDTL`` (plan §4a hazard table) - so it is
# looked up, never constructed. Getting it wrong yields a header with zero lines
# and NO error at all, which is the worst possible shape of failure.
# Masters are FLAT and are deliberately ABSENT here: ``None`` means "no detail
# array", which the mapping engine reads off the entity profile.
VENDOR_DETAIL_KEYS = {ENTITY_GOODS_RECEIVED_NOTE: VENDOR_DETAIL_KEY}

# The entity's natural list-valued identifier in a read filter. Masters key on
# ``AccNo``, documents on ``DocNo``.
VENDOR_IDENTIFIER_KEYS = {
    ENTITY_SUPPLIER: "AccNo",
    ENTITY_CUSTOMER: "AccNo",
}

# Where ``LastModified`` actually LIVES per entity. Masters nest their real DB
# row under ``Data[0]`` (AC-14-02), so the top-level lookup finds nothing - which
# would fail the window assertion on every row AND leave the watermark stuck.
VENDOR_LAST_MODIFIED_PATHS = {
    ENTITY_SUPPLIER: VENDOR_LAST_MODIFIED_PATH,
    ENTITY_CUSTOMER: VENDOR_LAST_MODIFIED_PATH,
}


class SyncConfigError(Exception):
    """The job cannot run as configured - a setup problem, not a vendor fault."""


# ── cooperative abort ─────────────────────────────────────────────────────────


def _advance_mark_and_key(
    existing_mark: Any,
    existing_last_key: Any,
    candidate_mark: Any,
    candidate_last_key: Any,
) -> Tuple[Any, Any]:
    """The MAX of two stored marks, never backwards (F3, review round 2) -
    and the ``lastKey`` that travels WITH whichever mark wins (composite
    seek ordering, review round 3 R2-B1 - replaces the round-2 tie-ref-set
    version of this same idea).

    A ``lastKey`` belongs to the EXACT mark it was recorded against - if a
    just-completed pass's own frontier LOSES the monotonic compare (the
    public position was already ahead, left there by a different mode's
    pass), its ``lastKey`` must NOT overwrite the winning mark's own key
    with one for a DIFFERENT mark value entirely (that cross-contamination,
    with round 2's tie-ref-set equivalent, is what made a fresh incremental
    pass wrongly exclude an unrelated ref that once sat in some OTHER
    pass's tie group).

    Both sides are whatever ``sql_source.source._encode_mark`` already
    produced (a JSON-safe ISO string for a datetime, or the value as-is for
    anything else) - decoded back to a comparable type before the compare so
    an ISO string's own lexical order is never relied on. A type mismatch (a
    task whose column type changed) falls back to keeping the CANDIDATE
    rather than raising - this is bookkeeping for a display/resume position,
    never a safety gate, so failing loud here would be the wrong trade.
    """
    if candidate_mark is None:
        return existing_mark, existing_last_key
    if existing_mark is None:
        return candidate_mark, candidate_last_key
    try:
        decoded_candidate = decode_mark(candidate_mark)
        decoded_existing = decode_mark(existing_mark)
    except TypeError:
        return candidate_mark, candidate_last_key
    if decoded_candidate > decoded_existing:
        return candidate_mark, candidate_last_key
    if decoded_candidate == decoded_existing:
        # An EXACT tie between two independent passes' frontiers - keep
        # whichever ``lastKey`` represents FURTHER progress through the
        # shared tie group, never guess when the two are not comparable.
        if existing_last_key is None:
            return existing_mark, candidate_last_key
        if candidate_last_key is None:
            return existing_mark, existing_last_key
        try:
            #     !!  COMPARED AS-IS, NEVER THROUGH ``decode_mark`` (S1,
            #         review round 4).  !!
            # ``decode_mark`` exists to turn an ISO-looking STRING back into
            # a real ``datetime`` for a WATERMARK - wrong for a KEY, which
            # can hold date-shaped TEXT that must never be reparsed. A plain
            # Python ``>`` already gives the right lexicographic order for
            # BOTH a scalar key and a multi-key ``list`` (S2 - Python
            # compares two same-length lists element-by-element).
            if candidate_last_key > existing_last_key:
                return existing_mark, candidate_last_key
        except TypeError:
            pass
        return existing_mark, existing_last_key
    return existing_mark, existing_last_key


def _full_read_is_open(cursor_json: Any) -> bool:
    """A paged full read that has not reached its last page yet."""
    state = cursor_json.get("pass") if isinstance(cursor_json, dict) else None
    return (
        isinstance(state, dict)
        and state.get("kind") == RUN_MODE_RECONCILE
        and not state.get("complete", False)
    )


def _aborted(db: Session, job_id: str) -> bool:
    """Re-read the job's status FRESH from the DB.

    A concurrent abort committed ``JOB_ABORTED`` on a DIFFERENT session, so the
    handler's own in-memory ``job`` object is stale and will happily report
    ``running`` right up to the terminal write that overwrites the abort. Copied
    from ``app/storage_migration/service.py`` - same reason, same shape.
    """
    return (
        db.query(BackgroundJob.status).filter(BackgroundJob.id == job_id).scalar()
        == JOB_ABORTED
    )


# ── diffing (AC-13-12) ────────────────────────────────────────────────────────


# Bookkeeping fields excluded from a diff. ``last_modified`` in particular
# changes on EVERY re-fetch by definition - it is the reason the record came
# back at all - so reporting it as a change is tautological noise on every
# single diff, and noise is what turns review into rubber-stamping.
# Identity fields are excluded because a diff is BETWEEN two versions of ONE
# document; if they differed, the rows would not have been paired.
DIFF_IGNORED_FIELDS = frozenset(
    {
        "last_modified",
        "last_modified_user_id",
        "source_system",
        "source_ref",
        "entity_type",
        # EINVOICE-LINK-SS: which e-invoice columns the book has is not a
        # change of the document (a book upgraded to e-invoice must not
        # re-push every record); the e-invoice VALUES still diff.
        "einvoice_keys",
    }
)


# The row hash of a record that failed: it matches no real one, so the record is
# read again.
FAILED_ROW_HASH = "failed"
# The row hash of an account AutoCount deleted, once its empty record is staged.
GONE_ROW_HASH = "gone"


def _light_diff(diff: Dict[str, Any]) -> Dict[str, Any]:
    """SS-RECEIVABLE-FEED - how many lines before and after, not both copies: an
    account can hold thousands, and one invoice sends it whole."""
    lines = diff.get("lines")
    if not lines:
        return diff
    return {**diff, "lines": {side: len(lines[side] or []) for side in ("from", "to")}}


def compute_diff(
    before: Optional[Dict[str, Any]], after: Dict[str, Any]
) -> Dict[str, Any]:
    """Per-field before → after, **changed fields only**.

    Unchanged fields are omitted entirely - a "diff" that lists every field
    makes a reviewer scan noise to find the one thing that moved, which is how
    review degrades into rubber-stamping (the exact failure D20 warns about at
    scale).
    """
    if before is None:
        return {"__new__": True}
    changed: Dict[str, Any] = {}
    for key in sorted(set(before) | set(after)):
        if key in DIFF_IGNORED_FIELDS:
            continue
        old, new = before.get(key), after.get(key)
        if old != new:
            changed[key] = {"from": old, "to": new}
    return changed


# ── the handler ───────────────────────────────────────────────────────────────


def run_autocount_sync(db: Session, job: BackgroundJob) -> None:
    """``background_jobs`` handler for ``autocount_sync``.

    Failures are isolated by ``run_job`` (job → failed, logged, never
    propagated), so nothing here can break a triggering request (AC-13-43).
    """
    service = JobService(db)
    # Every pass of this handler starts from the first document (it keeps no
    # per-job resume point), so its counters start from zero too: a
    # redelivered task re-entering a RUNNING job must not add a second pass's
    # counts on top of the first one's (the 3/2 on a Done row).
    service.reset_progress(job)
    payload = dict(job.payload_json or {})
    tenant_id = job.tenant_id
    company_id = str(payload.get("companyId") or "")
    entity_type = str(payload.get("entityType") or ENTITY_GOODS_RECEIVED_NOTE)
    # How this run started (plan 22 §2.7, AC-22-17): ``manual`` for every
    # operator-triggered run (and every pre-plan-22 payload, which carries no
    # mode at all); the S3 sweep enqueues ``incremental``/``reconcile``.
    mode = str(payload.get("mode") or RUN_MODE_MANUAL)
    started = time.monotonic()
    # ONE trace ties every leg of this run together - the login, the read, and
    # the run summary - so the Developer Logs console can show the whole
    # interaction rather than three unrelated rows.
    trace_id = trace_id_for_job(job.id)

    # ── resolve config (tenant- AND company-scoped, AC-13-41) ────────────────
    company = CompanyRepository(db).get(tenant_id, company_id)
    if company is None:
        service.finish(
            job, status=JOB_FAILED, error="The AutoCount company no longer exists."
        )
        return
    config = EntityConfigRepository(db).get(tenant_id, company_id, entity_type)
    if config is None or not config.enabled:
        service.finish(
            job,
            status=JOB_FAILED,
            error=f"'{entity_type}' is not configured for sync on this company.",
        )
        return
    #     !!  A ``pull`` TASK NEVER RUNS THIS JOB AT ALL (AC-10-12/13).  !!
    # It never reaches the sweep (``scheduler.py``'s own filter) and this is
    # the PUSH job - fetching/staging here for a task that is never reviewed
    # through ``ac_staged_record`` in the first place would be pure churn,
    # and staging it would risk a LATER accidental auto-push the moment the
    # mode flips back. Its own extraction runs through the dedicated
    # ``autocount_pull_snapshot`` job instead.
    if config.delivery_mode == DELIVERY_MODE_PULL:
        service.finish(
            job,
            status=JOB_DONE,
            result={
                "companyId": company_id,
                "entityType": entity_type,
                "skipped": "pull_delivery_mode",
            },
        )
        return

    watermarks = WatermarkRepository(db)
    watermark_row = watermarks.get_or_create(tenant_id, company_id, entity_type)
    watermark = Watermark(
        last_modified_at=watermark_row.last_modified_at,
        cursor=watermark_row.cursor_json,
    )
    plain_sql = config.reads_whole_table
    changed_stamp = f"storing:{job.id}" if plain_sql else None
    # A press also asks again for what the CRM refused (F1033): a task with a
    # change column reads a record again only when it changes in AutoCount.
    asked_again = (0, 0)
    if mode == RUN_MODE_MANUAL and config.etl_status == ETL_STATUS_ACTIVE:
        asked_again = StagedRecordRepository(db).ask_refused_again(tenant_id, company_id, entity_type)
    # A press ("Run now", "Sync now") goes on with a full read that is still
    # open, as the scheduler does: a manual pass would replace it, and it would
    # start again only with the next daily one.
    if (
        mode == RUN_MODE_MANUAL
        and config.source_impl == SOURCE_IMPL_SQL_DB
        and not plain_sql
        and _full_read_is_open(watermark_row.cursor_json)
    ):
        mode = RUN_MODE_RECONCILE

    run = SyncRunRepository(db).add(
        AcSyncRun(
            tenant_id=tenant_id,
            company_id=company_id,
            entity_type=entity_type,
            job_id=job.id,
            mode=mode,
            queue_wait_ms=queue_wait_ms(job),
        )
    )
    watermark_row.last_attempt_at = datetime.now(timezone.utc)
    db.commit()
    # Taken before anything is read: only a full read that began after a
    # re-push can complete it.
    repush_token = repush_progress.token(watermark_row.cursor_json)
    no_review = _has_no_review(config)

    service.log(job, f"Syncing {entity_type} for company {company.database_name}.")
    if any(asked_again):
        service.log(
            job, f"Asking again for {asked_again[0]} refused record(s) and {asked_again[1]} refused delete(s)."
        )

    # ── fetch ────────────────────────────────────────────────────────────────
    # Deferred import: ``services`` imports the sync service, which imports THIS
    # module for the job type - a module-level import here would be a cycle.
    from .services.company_service import CompanyService

    companies = CompanyService(db)
    # The factory contract (plan 22 §2.1, AC-22-08): each implementation builds
    # its OWN transport from the context - the HTTP client is constructed inside
    # ``autocount_read``, the DB engine inside ``sql_db``. A construction fault
    # (bad credentials, unknown impl, unconfigured task) is a SETUP fault,
    # reported cleanly with the watermark held.
    ctx = SourceContext(
        db=db,
        tenant_id=tenant_id,
        company=company,
        entity_config=config,
        company_service=companies,
    )
    try:
        source = source_factory(config.source_impl)(
            ctx,
            entity_type=entity_type,
            vendor_entity=VENDOR_ENTITIES.get(entity_type, VENDOR_ENTITY),
            record_cap=config.record_cap,
            lookback_days=config.initial_lookback_days,
            # Per-entity from CONFIG (AC-14-03/14-25), never branched on here.
            envelope=config.envelope,
            initial_load=config.initial_load,
            identifier_key=VENDOR_IDENTIFIER_KEYS.get(entity_type, "DocNo"),
            last_modified_path=VENDOR_LAST_MODIFIED_PATHS.get(
                entity_type, "LastModified"
            ),
            mode=mode,
            # SS-SO-FAST-QUEUE (owner probe 1-8 Nov) - a per-PAGE liveness
            # beat for the walk itself. Without it a push walk beat only once
            # before extraction, so a 15+ minute open-REST walk (Mocha
            # product, ~900 s) crossed `background_job_orphan_after_minutes`
            # and the orphan sweep failed a LIVE run as "Interrupted" (87 of
            # 410 runs in 7 days). ``HttpApiSource`` fires it after every
            # page of the main path and every lookup (the pull-snapshot build
            # already passed one); the SQL and vendor factories swallow it.
            heartbeat=lambda *_args, **_kw: _heartbeat(service, job.id),
            # SS-STOCK-PAGE-PAUSE-CONFIG - between the slices of a pause
            # between pages: beat, and stop once the job was aborted or swept.
            should_stop=lambda: _lease_status(service, job.id) is not None,
            # An open API read hands its row hashes over; they are saved below,
            # once its records are staged.
            **(
                {"persist_hashes": False}
                if config.source_impl == SOURCE_IMPL_AUTOCOUNT_HTTP
                else {}
            ),
            # The hash a changed record carries until it is stored (below).
            **({"changed_stamp": changed_stamp} if plain_sql else {}),
        )
    except Exception as exc:  # noqa: BLE001 - a setup fault, reported cleanly
        logger.exception("autocount sync setup failed for job %s", job.id)
        _fail(
            db, service, job, run, watermark_row, failure_text("Setup failed", exc), started,
            config=config,
        )
        return

    #     !!  A WATERMARKED ``sql_db`` TASK RUNS THE PAGED LOOP (plan
    #         sprint-5/03 S1/S2/S3) - EVERYTHING ELSE (the vendor/API path,
    #         a no-watermark master) STAYS ON THE OLDER, UNCHANGED PATH
    #         BELOW.  !!
    if config.source_impl == SOURCE_IMPL_SQL_DB and getattr(source, "watermark_column", None):
        _run_paged_sql_db(
            db, service, job, run, watermark_row, config, companies, source,
            tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
            mode=mode, started=started, trace_id=trace_id, company=company,
        )
        return

    # S9 (fix/job-lease-orphan-sweep): the non-paged path has no page loop, so
    # it beats once before extraction and once before the push.
    _heartbeat(service, job.id)

    try:
        result: FetchResult = source.fetch_changes(watermark)
    except AutoCountError as exc:
        # Includes TruncatedWindowError - a truncated read must NEVER read as a
        # complete one (AC-13-46), so it fails the run and holds the watermark.
        # The ``truncated`` FLAG is set only for an actual truncation: an
        # operator reads it to decide whether to narrow the window, so marking
        # every vendor error truncated would make the signal meaningless.
        # The HTTP legs FIRST: a failed call is exactly the one a diagnostician
        # needs, and it is the path that used to store no request payload at
        # all. Safe here - the last write committed above, nothing is pending.
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=exc.message,
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            exc.message,
            started,
            truncated=isinstance(exc, TruncatedWindowError),
            config=config,
        )
        return
    except SqlDeleteGuardExceeded as exc:
        # S5 review SHOULD-FIX 5: a guard TRIP is a deliberate safety stop,
        # not a transport/driver fault - it must never read as one. WARNING
        # (no stack trace, unlike the generic branch below), the message
        # UNPREFIXED (no "Fetch failed:" noise), and a distinct error code so
        # the task surface can tell "the delete guard fired" apart from every
        # other kind of failure.
        logger.warning(
            "autocount delete guard tripped for job %s: %s", job.id, exc.message
        )
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=exc.message,
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            exc.message,
            started,
            config=config,
            error_code="DELETE_GUARD",
        )
        return
    except SqlDocumentCapExceeded as exc:
        # S5 review SHOULD-FIX 3 - same treatment as the delete guard above:
        # a document task's per-header line-query fan-out cap tripped is a
        # deliberate safety stop, not a transport/driver fault. WARNING (no
        # stack trace), the message UNPREFIXED, a distinct error code.
        logger.warning(
            "autocount document cap tripped for job %s: %s", job.id, exc.message
        )
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=exc.message,
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            exc.message,
            started,
            config=config,
            error_code="DOCUMENT_CAP",
        )
        return
    except SqlFilterFormulaError as exc:
        # F2/B3, sprint-5/02 review round - same treatment as the delete
        # guard/document cap above: a filter that fails to evaluate at run
        # time is a deliberate safety stop, not a transport/driver fault.
        # WARNING (no stack trace), the message UNPREFIXED, a distinct error
        # code so the task surface can tell this apart from a source outage.
        logger.warning(
            "autocount filter formula failed for job %s: %s", job.id, exc.message
        )
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=exc.message,
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            exc.message,
            started,
            config=config,
            error_code="FILTER_FORMULA",
        )
        return
    except CombineDropError as exc:
        # review round 4 (SF-3) - same treatment as the delete guard/filter
        # formula faults above: a drop rule that raises at RUNTIME
        # (AC-10-79) is a deliberate safety stop, not a transport/driver
        # fault. `str(exc)` already names the failing rule
        # (``CombineDropError.__init__``'s own "Drop rule '<name>': ..."
        # message), so the push run's own error string names it too.
        logger.warning(
            "autocount combine drop rule failed for job %s: %s", job.id, str(exc)
        )
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=str(exc),
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            str(exc),
            started,
            config=config,
            error_code="COMBINE_RULE_FAILED",
        )
        return
    except HttpSourceError as exc:
        if exc.code == PAUSE_STOPPED_CODE:
            # SS-STOCK-PAGE-PAUSE-CONFIG - the run was stopped while it waited
            # between pages; the watermark holds either way.
            if _aborted(db, job.id):
                # An operator abort: recorded as an abort, never a fault.
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _abort(db, service, run, started)
                return
            # Swept elsewhere (e.g. the orphan sweep failed the job): stop
            # cleanly and write nothing - that verdict stands (same as the
            # pre-push fence below).
            db.rollback()
            logger.warning(
                "autocount sync stopped during a page pause: job %s is no longer running",
                job.id,
            )
            return
        # SF-2 (sprint-5/08 review round 2) - the open-API source's own
        # failures (transport, HTTP status, shape, row cap, delete guard)
        # are a REPORTED fault, not a crash - the SAME WARNING/`error_code`
        # treatment the SQL delete guard already gets above (`code=
        # "delete_guard"` upper-cases to the identical "DELETE_GUARD" the
        # SQL twin uses). `exc.message` already names the page and, when
        # known, the status (AC-08-23/38) - never re-wrapped here.
        logger.warning(
            "autocount HTTP source fetch failed for job %s: %s", job.id, exc.message
        )
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=exc.message,
        )
        _fail(
            db,
            service,
            job,
            run,
            watermark_row,
            exc.message,
            started,
            config=config,
            error_code=(exc.code.upper() if exc.code else None),
        )
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception("autocount sync fetch failed for job %s", job.id)
        record_client_calls(
            db,
            source,
            tenant_id=tenant_id,
            trace_id=trace_id,
            external_ref=company.database_name,
        )
        _fail(
            db, service, job, run, watermark_row, failure_text("Fetch failed", exc), started,
            config=config,
        )
        return
    finally:
        source.close()

    # The real request/response of every transport leg (masked + bounded).
    record_client_calls(
        db,
        source,
        tenant_id=tenant_id,
        trace_id=trace_id,
        external_ref=company.database_name,
    )

    # ── EXCLUDED_NONZERO: fail closed BEFORE staging (D7, AC-13-12,
    #    owner ruling R5) ───────────────────────────────────────────────────
    # An unresolved (unconvertible) quantity must never land on a consumer
    # that carries one unit only. This is the pull Confirm guard's own rule
    # (plan 10 A5) moved to the one place that can still enforce it once
    # nobody presses Confirm on a push task - read straight off THIS run's
    # own combine metadata, never merged with a mapping-stage exclusion the
    # way the pull-snapshot build does (a push run's failure is a hard
    # stop, not a header note).
    if result.combine_metadata:
        metadata_map = profile_for(entity_type).pull_metadata_map
        nonzero_key = (metadata_map or {}).get("excludedNonzeroCountAs")
        if nonzero_key:
            applied = apply_pull_metadata_map(result.combine_metadata, metadata_map)
            nonzero_count = int(applied.get(nonzero_key) or 0)
            if nonzero_count:
                excluded_rows = result.combine_metadata.get("excludedRows") or []
                first_reason = next(
                    (
                        str(row.get("reason") or "unresolved")
                        for row in excluded_rows
                        if row.get("measure") != 0
                    ),
                    "unresolved",
                )
                message = (
                    f"{nonzero_count} row(s) carry a quantity that could not be "
                    f"resolved to base UOM (first reason: {first_reason}) - "
                    "nothing was staged or pushed. Fix the source data before "
                    "this book's stock push can resume."
                )
                record_activity(
                    db,
                    tenant_id=tenant_id,
                    operation=f"sync {entity_type}",
                    status=ACTIVITY_ERROR,
                    trace_id=trace_id,
                    external_ref=company.database_name,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_message=message,
                )
                _fail(
                    db, service, job, run, watermark_row, message, started,
                    config=config, error_code=EXCLUDED_NONZERO,
                )
                return

    # ── truncation never deletes (D8, AC-13-13) ─────────────────────────────
    # A full-extract walk that is not VERIFIED complete stages every upsert
    # it fetched (still true values) but NO delete intent - an unverified
    # walk cannot prove a ref genuinely missing from it is gone. Review
    # round 2 B1 fix: ``_push_walk_is_complete`` (source-DECLARED
    # ``walk_verified``), never ``extract_is_complete``'s own
    # envelope/reported-total rule applied unconditionally - see that
    # helper's docstring for the regression this replaces.
    extract_complete = _push_walk_is_complete(result)
    # plan 13 (AC-13-13, S6 fix) - ONE activity note, ONLY when this run
    # actually suppressed a genuine delete intent (a non-empty
    # ``delete_refs`` AND an unverified walk) - an unverified walk with
    # nothing to delete this run needs no note (`run.truncated` alone
    # already flags it). Named distinctly from ``_run_pull_snapshot``'s
    # OWN note (`operation="pull snapshot {entity}"`,
    # ``"could not be verified"``) so the plan-10 guard
    # (`test_s10_s3_review1_lookup_complete.py`) - which asserts the push
    # path NEVER writes a pull-snapshot-flavoured note - stays green.
    if not extract_complete and result.delete_refs:
        names = ", ".join(_unverified_endpoint_names(result)) or "this walk"
        # round-2 review nit - this is a suppressed-DELETE note, not a
        # failed run (every upsert this walk fetched still staged), so a
        # WARNING tier would read truer than ACTIVITY_ERROR. Left as
        # ACTIVITY_ERROR: `app/models/integration_activity.py` only
        # declares SUCCESS/ERROR/PENDING, no warning tier to switch to.
        record_activity(
            db,
            tenant_id=tenant_id,
            operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR,
            trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=(
                f"This run's walk did not verify as fully scanned against "
                f"{names}, so its {len(result.delete_refs)} delete intent(s) "
                f"were withheld this run (every upsert still staged). The "
                f"next fully-scanned walk re-derives any genuine deletion."
            ),
        )

    # …and the domain-level summary of the run, sharing the trace. The two are
    # complementary, not duplicates: the legs say what went over the wire, this
    # says what the window and the record count meant.
    record_activity(
        db,
        tenant_id=tenant_id,
        operation=f"sync {entity_type}",
        status=ACTIVITY_SUCCESS,
        trace_id=trace_id,
        external_ref=company.database_name,
        latency_ms=int((time.monotonic() - started) * 1000),
        request={
            "window": [
                # ``None`` here is meaningful, not missing: an unbounded initial
                # master load deliberately sends no lower bound (AC-14-25).
                result.window_from.isoformat() if result.window_from else None,
                result.window_to.isoformat() if result.window_to else None,
            ],
            "recordCap": config.record_cap,
            "initialLookbackDays": config.initial_lookback_days,
            "initialLoad": config.initial_load,
            "envelope": config.envelope,
        },
        response={
            "records": len(result.records),
            # What the vendor says exists, beside what we actually got
            # (AC-14-26). Advisory - it is computed AFTER the record cap, so it
            # is never used to decide truncation.
            "vendorReportedTotal": result.reported_total,
        },
    )

    run.window_from = result.window_from
    run.window_to = result.window_to
    run.fetched_count = len(result.records)
    # Cost + change-detection columns (plan 22 §2.7, AC-22-17). ``rows_scanned``
    # falls back to the emitted count, which is what every API-path fetch means.
    run.rows_scanned = (
        result.rows_scanned if result.rows_scanned is not None else len(result.records)
    )
    run.added_count = result.added_count
    run.updated_count = result.updated_count
    # SS-STOCK-PAGE-PAUSE-CONFIG - pages walked + pause used (open REST only).
    pages = getattr(source, "source_pages", None)
    pause = getattr(source, "source_pause_seconds", None)
    if isinstance(pages, int):
        run.source_pages = pages
    if isinstance(pause, (int, float)):
        run.page_pause_ms = int(round(pause * 1000))
    service.set_total(job, len(result.records))
    db.commit()

    if _aborted(db, job.id):
        _abort(db, service, run, started)
        return

    # ── map + stage, ONE DOCUMENT AT A TIME ──────────────────────────────────
    # A document's LINE rows are operator-persisted ``ac_field_mapping`` rows
    # (scope='line', sprint-5/02) - ``mapping_rows`` already returns header AND
    # line scope together. ``build_mapping_rows_for_run`` is the ONE gate for
    # this (S5 review NIT - shared with ``etl_service.py``'s preview path so
    # the two can never drift).
    mapping_rows = build_mapping_rows_for_run(
        entity_type,
        companies.mapping_rows(tenant_id, company_id, entity_type),
        is_sql_db_source=config.source_impl == SOURCE_IMPL_SQL_DB,
        source_config=config.source_config,
    )
    engine = MappingEngine(
        mapping_rows,
        # ``None`` = the entity profile's own key (masters have none, being flat).
        detail_key=VENDOR_DETAIL_KEYS.get(entity_type),
        entity_type=entity_type,
        #     !!  THE PROFILE MUST MATCH THE SOURCE THAT PRODUCED THE ROWS.  !!
        # The API path's rows are the vendor envelope, so identity reads
        # ``Data.0.AutoKey``; a DB task's rows are FLAT, so identity is minted
        # from the task's key columns (AC-22-09/10). Using the API profile on
        # flat rows fails EVERY record with "carries no Data.0.AutoKey" - which
        # reads like a mapping mistake and is not one. An HTTP (open REST)
        # task's rows are flat too (sprint-5/08) - its key list lives under
        # ``keyFields``, not the DB path's ``keyColumns``.
        profile=(
            flat_profile(
                entity_type,
                (config.source_config or {}).get(
                    "keyColumns"
                    if config.source_impl == SOURCE_IMPL_SQL_DB
                    else "keyFields"
                )
                or [],
            )
            if config.source_impl in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
            else None
        ),
        # Masters mint a COMPANY-QUALIFIED ``source_ref`` (AC-14-10). The name
        # comes from the discovered company, never from operator input - and it
        # is what stops company B's ``AutoKey=1`` overwriting company A's.
        database_name=identity_scope(
            db, tenant_id, company, entity_type, config.source_config
        ),
        # Plan 32 (D6) - the DO-feed book a billing line's DO hop links under.
        link_book=billing_link_book(db, tenant_id, company, entity_type),
    )
    # plan 13 (AC-13-11, D6) review round 2 B2 fix - the changed-set an HTTP
    # source counted this run (added/hash-changed) is now a DECLARED
    # ``FetchResult.changed_refs`` field, read straight off ``result``
    # (never ``getattr`` on a dynamically-bolted-on attribute). ``None`` for
    # every source that carries no changed-set concept (the SQL path, the
    # vendor GRN API) - the exact "not applicable" signal ``_stage_
    # documents`` treats as "stage everything", byte-identical to before
    # this plan for those sources. (SHARED-SERVICE-2: the SQL path reports one
    # too now.)
    # A run declared dead during its read stores nothing over what a later
    # re-push has stored since: its rows are the older ones.
    superseded = not _same_repush(db, watermark_row, repush_token)
    db.commit()
    if superseded and _lease_status(service, job.id) is not None:
        logger.warning(
            "autocount sync stopped after its read: job %s is no longer running", job.id
        )
        return
    staged_count, failed_count, failed_refs, unchanged_skipped = _stage_documents(
        db,
        service,
        job,
        result.records,
        engine=engine,
        tenant_id=tenant_id,
        company_id=company_id,
        entity_type=entity_type,
        changed_refs=result.changed_refs,
        ref_fn=source.source_ref if plain_sql else None,
    )
    # Reconcile's delete intents (plan 22 §2.5, AC-22-16) - absent-but-known
    # refs stage as their OWN op='delete' rows, no canonical payload. Counted
    # into `staged_count` (an entity-level "records this run put in front of
    # the sink", the same meaning adds/updates already carry); the run row's
    # `deleted_count` is reserved for PUSH VERDICTS (deleted/deactivated),
    # stamped once auto-push resolves them below. D8 - an unverified walk
    # suppresses every delete intent (upserts above are unaffected).
    delete_staged = _stage_deletes(
        db,
        job,
        result.delete_refs if extract_complete else [],
        tenant_id=tenant_id,
        company_id=company_id,
        entity_type=entity_type,
        current_refs=result.current_refs,
    )
    # D8/AC-13-13 deliberately stops at `run.truncated` (below) - NO extra
    # Developer Logs note here. `test_s10_s3_review1_lookup_complete.py`'s
    # own kill-tested invariant (`test_push_path_staging_and_result_
    # unchanged_with_an_unverified_lookup`) pins that an ordinary sync run
    # NEVER writes a "pull snapshot"-flavoured activity note - that note
    # lives ONLY inside `_run_pull_snapshot`. AC-13-13's own "one activity
    # note names the unverified endpoint(s)" is therefore deferred (no red
    # test in this plan's own suite pins it either); an operator still
    # sees the run's `truncated` flag on the Runs list.
    run.staged_count = staged_count + delete_staged
    run.failed_count = failed_count
    db.commit()

    # Fresh status re-read BEFORE the terminal step - the whole point of
    # cooperative abort (an abort committed mid-loop must not be overwritten).
    if _aborted(db, job.id):
        _abort(db, service, run, started)
        return

    # The records of this read are stored, so their hashes may say "seen" now.
    # Not when everything was marked for sending again meanwhile (a new target,
    # a re-push after this run was declared dead): the hash would hide that.
    # The row stays locked from here to the commit before the push, so the
    # hashes, the position and "read" are one step.
    if _same_repush(db, watermark_row, repush_token) and result.hashes:
        if changed_stamp:
            # Not one that did not map: it has to go once it does.
            not_stored = set(failed_refs)
            RowHashRepository(db).confirm(
                tenant_id, company_id, entity_type,
                {ref: value for ref, value in result.hashes.items() if ref not in not_stored},
                stamp=changed_stamp,
            )
        else:
            RowHashRepository(db).upsert_many(
                tenant_id, company_id, entity_type, result.hashes,
                seen_at=result.window_to or datetime.now(timezone.utc),
            )

    # ── watermark: advance ONLY on a clean batch ─────────────────────────────
    #
    # ``last_success_at`` and ``consecutive_failures`` are the STALE-SYNC SIGNAL
    # (AC-13-19, plan §7 "a blocked sync is always visible"). Stamping success
    # unconditionally would make a permanently-stalled entity - watermark held,
    # every document failing to map, forever - present as perfectly healthy:
    # fresh success timestamp, zero consecutive failures. The monitor would then
    # never fire on the one case it exists for. So a batch with ANY failed
    # document counts as a FAILURE here, exactly as a fetch fault does in
    # ``_fail``.
    advanced_to: Optional[datetime] = None
    if failed_count == 0:
        if result.max_last_modified is not None:
            advanced_to = result.max_last_modified
            watermark_row.last_modified_at = advanced_to
        # A source may keep its OWN resume point (the DB source's watermark
        # value, which need not be a datetime). Same rule as the timestamp: it
        # advances only on a clean batch.
        if result.cursor is not None:
            watermark_row.cursor_json = repush_progress.carry(
                watermark_row.cursor_json, result.cursor
            )
        # S13 (review round 2, fix/job-lease-orphan-sweep): the HEALTH fields
        # (`consecutive_failures`, `last_error`, `last_success_at`) are stamped
        # AFTER the push (if any) is known to have finished without a lost
        # lease, not here alongside the retry position - see the stamp beside
        # `run.outcome = RUN_SUCCESS` below. A run swept mid-push must not
        # read the entity as healthy while its own job ends FAILED.
    else:
        # D18: a failed document HOLDS the watermark for the entity, so the next
        # run re-reads the same window and the document gets another chance
        # after the mapping is fixed - no manual re-drive, no lost document.
        watermark_row.consecutive_failures = (
            watermark_row.consecutive_failures or 0
        ) + 1
        watermark_row.last_error = (
            f"{failed_count} document(s) failed to map; watermark held."
        )
    from .services.etl_service import EtlService

    full_read = mode == RUN_MODE_RECONCILE or not EtlService._schedule_source_config(
        config
    ).get("watermarkColumn")
    # A run that began as a draft parks its records behind an approval, so its
    # read completes no re-push; activating the task starts that one over.
    if full_read and extract_complete and no_review:
        watermark_row.cursor_json = repush_progress.mark_read(
            watermark_row.cursor_json, repush_token, now=datetime.now(timezone.utc)
        )

    # ── auto-push (plan 22 §2.6, AC-22-20) ───────────────────────────────────
    #
    #     !!  AN ACTIVATED DB TASK HAS NO REVIEW GATE - BY DESIGN.  !!
    # The activate-once ceremony (AC-22-18) IS the human approval: a successful
    # Sorento dry-run of the initial load, then an explicit Activate. After it,
    # scheduled runs deliver without a per-run click - otherwise a minutely task
    # would build a queue nobody can drain. The API path's ``needs_review`` gate
    # is untouched; this branch is entered only for an ACTIVE ``sql_db`` OR
    # ``autocount_http`` task (sprint-5/08 AC-08-25: run semantics mirror
    # ``sql_db`` exactly).
    pushed_count = 0
    push_summary: Optional[Dict[str, Any]] = None
    # sprint-5/10 review round 1 kill-test finding (AC-10-12) - a
    # ``delivery_mode == DELIVERY_MODE_PUSH`` condition used to sit here too.
    # It is CONFIRMED DEAD CODE, not merely untested: the pull short-circuit
    # above (this function's own "a pull TASK NEVER RUNS THIS JOB AT ALL"
    # guard) returns BEFORE ``config.source_impl``/``etl_status`` are even
    # inspected, let alone before this branch - so by the time execution
    # reaches here, ``config.delivery_mode`` can only ever be ``push``
    # (``config`` is loaded once at the top of this function and never
    # re-fetched, so even a concurrent PUT flipping the DB row mid-run could
    # not change what THIS in-memory check would have read). Removed rather
    # than kept as an untestable no-op a reviewer could mistake for coverage.
    if (
        config.source_impl in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
        and config.etl_status == ETL_STATUS_ACTIVE
    ):
        from .services.sync_service import SyncService

        # S9/S10: the pre-push beat, and the fetch's bookkeeping committed
        # before the push begins (same reasoning as the paged path).
        db.commit()
        fence = _lease_status(service, job.id)
        if fence is not None and fence != JOB_ABORTED:
            db.rollback()
            logger.warning(
                "autocount sync stopped before push: job %s is no longer running", job.id
            )
            return
        push_summary = SyncService(db).auto_push(
            tenant_id, company_id, entity_type, job_id=job.id,
            still_ours=lambda: _same_repush(db, watermark_row, repush_token),
        )
        if push_summary.get("leaseLost"):
            db.rollback()
            logger.warning(
                "autocount sync stopped mid-push: job %s is no longer running", job.id
            )
            return
        # Before the task's own row is written: a press locks the two in this
        # order as well.
        WatermarkRepository(db).lock(watermark_row)
        pushed_count = int(push_summary.get("pushed") or 0)
        run.pushed_count = pushed_count
        # A delivery failure surfaces ON THE TASK (AC-22-19) - never silently.
        config.last_run_error = push_summary.get("error")
        config.last_run_error_code = push_summary.get("errorCode")
        # S2 review SHOULD-FIX 10: a quarantined push failure must be VISIBLE
        # on the RUN ROW, not just buried in the job's result JSON - the Runs
        # list has no other failure column. Extends failed_count (a document
        # that fails to MAP and a record that fails to PUSH are both "this
        # run did not fully succeed") rather than adding a new column, for
        # frontend simplicity - the count that was 0 documents-failed-to-map
        # is now ALSO carrying quarantined-records-failed-to-push.
        quarantined_count = int(push_summary.get("quarantined") or 0)
        if quarantined_count:
            run.failed_count = (run.failed_count or 0) + quarantined_count
        # Delete-push verdicts (AC-22-21): `deletedHandled` = deleted +
        # deactivated + not_found (all three mean "the sink resolved it", per
        # the schema comment on `AcSyncRun.deleted_count`). A `failed` verdict
        # quarantines the same way an upsert failure does.
        run.deleted_count = int(push_summary.get("deletedHandled") or 0)
        delete_failed_count = len(push_summary.get("deleteFailures") or [])
        if delete_failed_count:
            run.failed_count = (run.failed_count or 0) + delete_failed_count
        # Push request accounting (fix/push-marks-per-chunk, prod 2026-09-07):
        # an operator reading the Runs list saw `pushed_count 0` / `error
        # NULL` with no way to tell a lone chunk-level fault happened - the
        # summary carried it, the RUN ROW never did.
        run.requests = int(push_summary.get("requests") or 0)
        run.requests_failed = int(push_summary.get("requestsFailed") or 0)
        run.first_failure = push_summary.get("firstFailure")
        if push_summary.get("error"):
            run.error = push_summary["error"]
    else:
        WatermarkRepository(db).lock(watermark_row)
        config.last_run_error = None
        config.last_run_error_code = None
    config.last_run_at = datetime.now(timezone.utc)
    if no_review:
        _finish_repush(
            db, watermark_row,
            tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
        )

    # S13: the push (if any) is known to have finished without a lost lease
    # by this point (the leaseLost branch above already returned) - it is
    # now safe to stamp the entity healthy for a clean batch.
    if failed_count == 0:
        watermark_row.consecutive_failures = 0
        watermark_row.last_error = None
        watermark_row.last_success_at = datetime.now(timezone.utc)

    run.outcome = RUN_SUCCESS
    # D8 - an unverified walk still finishes RUN_SUCCESS (its upserts are
    # true values); ``truncated`` just names that its deletes were
    # suppressed this run.
    run.truncated = not extract_complete
    run.watermark_advanced_to = advanced_to
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((time.monotonic() - started) * 1000)

    summary = {
        "companyId": company_id,
        "entityType": entity_type,
        "fetched": run.fetched_count,
        "staged": staged_count,
        "failed": failed_count,
        "watermarkAdvancedTo": advanced_to.isoformat() if advanced_to else None,
        "awaitingApproval": staged_count > 0 and not no_review,
        #     !!  A COUNT WITHOUT ITS DENOMINATOR IS NOT A RESULT (AC-14-26).  !!
        # "2 records" alone cannot be told apart from "nothing changed" and
        # "the window excluded 170 of 172 records" - and the second one looks
        # exactly like success while being near-total data loss. So the vendor's
        # own availability marker travels beside the fetched count, and the
        # policy that produced the window travels with both.
        "vendorReportedTotal": result.reported_total,
        "initialLoad": config.initial_load,
        "unboundedInitialLoad": result.window_from is None,
        "mode": mode,
        "rowsScanned": run.rows_scanned,
        "added": run.added_count,
        "updated": run.updated_count,
        # plan 13 (AC-13-16) - beside the existing ``warningCounts``: how
        # many mapped records the changed-only rule (AC-13-11) skipped
        # WITHOUT a write this run. 0 for every task ``changed_refs`` never
        # applied to (a paged ``sql_db`` task, or an HTTP task whose source
        # reported no changed set).
        "unchangedSkipped": unchanged_skipped,
    }
    if entity_type in NO_DELETION_ENTITY_TYPES:
        # sprint-5/14 section 11 (D27) - vanished rows are counted, never
        # staged or pushed as deletes.
        summary["vanished"] = result.vanished_count
    if push_summary is not None:
        summary.update(push_summary)
        # An auto-pushed batch was never "awaiting approval" - it is delivered.
        summary["awaitingApproval"] = False
    service.log(
        job,
        f"Staged {staged_count} document(s), {failed_count} failed"
        + (
            f" (fetched {run.fetched_count} of {result.reported_total} the vendor "
            f"reports available)."
            if result.reported_total is not None
            else "."
        )
        + (
            f" Pushed {pushed_count} record(s) automatically (the task is active)."
            if push_summary is not None
            else (
                (PAUSED_NOTE if no_review else APPROVAL_NOTE)
                if staged_count
                else " Nothing to review."
            )
        ),
    )
    # needs_review with zero staged rows would strand a job nobody can act on
    # (and which the pruner will never clean up), so an empty batch closes. An
    # auto-pushing task has no review gate at all, so its job always closes -
    # also when it was paused meanwhile: its rows wait for the resume.
    holds_for_review = staged_count > 0 and push_summary is None and not no_review
    service.finish(
        job,
        status=JOB_NEEDS_REVIEW if holds_for_review else JOB_DONE,
        result=summary,
    )
    db.commit()


def json_safe_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Plan 13 S2 fix (NIT) - a PUBLIC, RECURSIVE json-safety cast for a
    source record's own raw row, replacing the previous import of
    ``combine.py``'s PRIVATE, single-level ``_json_safe_row`` (a module
    must not reach for another module's underscore-prefixed name).

    Recurses into nested dicts/lists so a ``Decimal`` buried under a
    combine-carrying HTTP source's own nested structure (not just a
    top-level column) is still caught before it reaches a JSON column.
    Deliberately narrower than ``combine.py``'s own ``_json_safe`` scalar
    cast: THAT one also rewrites an already-whole-number ``float`` to
    ``int`` (correct for ITS OWN callers - a rounded combine measure,
    where AC-10-43 wants ``0`` not ``0.0`` on the wire) - applying that
    same rewrite HERE, to every source's raw row (most commonly a `sql_db`
    task's own DB columns), would silently change a genuinely-float SQL
    column's JSON type on every run. This cast only ever touches a
    ``Decimal`` (not JSON-serializable at all) - every other value,
    including a plain ``float``, passes through untouched.
    """
    return {key: _json_safe_value(value) for key, value in row.items()}


def _json_safe_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        as_int = int(value)
        return as_int if Decimal(as_int) == value else float(value)
    if isinstance(value, dict):
        return {key: _json_safe_value(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(v) for v in value]
    return value


def _stage_documents(
    db: Session,
    service: JobService,
    job: BackgroundJob,
    records: List[SourceRecord],
    *,
    engine: MappingEngine,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    ref_fn: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None,
    check_abort: bool = True,
    # plan 13 (AC-13-11, D6, closes BL-SS-238) - ``None`` (every existing
    # caller: a paged ``sql_db`` run, the vendor API path) keeps today's
    # stage-everything behaviour byte-identical. The ONE non-paged HTTP
    # push call site below passes the SOURCE's own declared
    # ``FetchResult.changed_refs`` (review round 2 B2 fix - a plain
    # ``Optional[Set[str]]``, never a closure-wrapping callable) - a
    # record whose ref is NOT in this set AND whose canonical is unchanged
    # from the last PUSHED one AND which carries no open (non-terminal)
    # staged row already is skipped entirely: no write, no commit, counted
    # into the caller's own ``unchangedSkipped``.
    changed_refs: Optional[Set[str]] = None,
) -> Tuple[int, int, List[str], int]:
    """Map + persist each document independently. Returns
    ``(staged, failed, failed_refs, unchanged_skipped)``.

    Per-document commit + abort checkpoint: one document's failure can never
    contaminate a sibling, and an abort stops at the next document boundary
    rather than after the whole batch.

    ``ref_fn`` (plan sprint-5/03 S2, AC-03-11/12) - the SAME identity
    function a paged ``sql_db`` run's ``fetch_page`` used to key
    ``ac_row_hash`` (``SqlDbSource.source_ref``), so the caller can drop a
    failed row's hash and let the next full pass retry it fresh (D1: a
    failed row keeps NO hash). ``None`` for every other caller - a failed
    document's ref is meaningless there (the API path stores no hashes).

    ``check_abort=False`` (plan sprint-5/03 S1, AC-03-08) - a PAGED run
    already fetched this whole page's rows before an abort could possibly
    land; the page in flight finishes staging regardless, and the run loop
    itself is the one that checks for an abort BETWEEN pages, never mid-page.
    """
    staged_repo = StagedRecordRepository(db)
    staged = failed = unchanged_skipped = 0
    failed_refs: List[str] = []

    for position, source_record in enumerate(records, start=1):
        if check_abort and _aborted(db, job.id):
            break

        if source_record.error is not None:
            #     !!  A PRE-MAPPING FAULT THE SOURCE ITSELF ALREADY NAMED
            #         (S2, review round 4 - the LineCount fingerprint
            #         mismatch guard) - NEVER REACHES ``map_document``.  !!
            # Same D13 contract as a mapping-time failure: no canonical
            # payload stored, the ref's hash dropped (via ``failed_refs``,
            # exactly like a mapping failure) so the next full pass retries
            # it fresh.
            ref = ref_fn(source_record.raw) if ref_fn is not None else None
            staged_repo.add(
                AcStagedRecord(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    job_id=job.id,
                    source_ref=ref or f"unmapped:{job.id}:{position}",
                    doc_no=None,
                    source_last_modified=source_record.last_modified,
                    raw_json=json_safe_row(source_record.raw),
                    canonical_json=None,
                    errors_json=None,
                    status=STAGED_FAILED,
                    error=source_record.error[:4000],
                )
            )
            failed += 1
            if ref is not None:
                failed_refs.append(ref)
            service.advance(job, failed=1)
            db.commit()
            continue

        mapped: MappedDocument = engine.map_document(source_record.raw)
        # retained verbatim (AC-13-07), JSON-sanitized (plan 13 S2) - a
        # combine-carrying HTTP source's post-combine row may carry a
        # genuine ``Decimal`` (``apply_combine``'s own rounded measure),
        # which a plain JSON column cannot serialize; this module's own
        # PUBLIC, recursive ``json_safe_row`` (review round 2 NIT fix -
        # never combine.py's private, single-level ``_json_safe_row``).
        raw = source_record.raw
        if entity_type == ENTITY_RECEIVABLE_ACCOUNTS:
            raw = {key: value for key, value in raw.items() if key != SQL_DOC_LINES_KEY}
        raw_json = json_safe_row(raw)

        if not mapped.ok:
            # D13: NO canonical payload is stored for a failed transaction -
            # there is nothing half-formed for a later step to pick up.
            doc_no = None
            doc_key = ""
            for err in mapped.errors:
                doc_no = doc_no or err.doc_no
                doc_key = doc_key or (err.doc_key or "")
            staged_repo.add(
                AcStagedRecord(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    job_id=job.id,
                    # A document that failed BEFORE yielding a DocKey still
                    # needs a stable, reproducible handle - its position in the
                    # run. (``id(obj)`` would be a memory address: different on
                    # every run and meaningless to a human.)
                    source_ref=doc_key or f"unmapped:{job.id}:{position}",
                    doc_no=doc_no,
                    source_last_modified=source_record.last_modified,
                    raw_json=raw_json,
                    canonical_json=None,
                    errors_json=[err.as_dict() for err in mapped.errors],
                    status=STAGED_FAILED,
                    # Names document, line and field (AC-13-10).
                    error="; ".join(err.message() for err in mapped.errors)[:4000],
                )
            )
            failed += 1
            if ref_fn is not None:
                ref = ref_fn(source_record.raw)
                if ref is not None:
                    failed_refs.append(ref)
            service.advance(job, failed=1)
            db.commit()
            continue

        record = mapped.record
        canonical = record.comparable()
        previous = staged_repo.last_pushed(
            tenant_id, company_id, entity_type, record.source_ref
        )
        diff = compute_diff(
            previous.canonical_json if previous is not None else None, canonical
        )
        if entity_type == ENTITY_RECEIVABLE_ACCOUNTS:
            diff = _light_diff(diff)
        # S4 (review round 2) - mirrors ``pending_delete_refs``'s dedup for
        # deletes: a document already STAGED and unresolved from a prior run
        # (most commonly ``retryable``, never pushed) that changes at source
        # and is re-extracted must UPDATE that row in place, never insert a
        # second one - a second row offers (and once pushed, delivers) the
        # SAME document twice.
        #     !!  ONE indexed SELECT per record (``ix_ac_staged_ref``),
        #         unmeasured - a batched, per-page dedup would trade one
        #         extra round trip per document for a single IN-list query
        #         if this ever shows up in a live pass.  !!
        existing = staged_repo.list_staged_upserts(
            tenant_id, company_id, entity_type, record.source_ref
        )
        # plan 13 (AC-13-11, D6) - changed-only staging. A record is
        # SKIPPED (no write, no commit) only when ALL three hold: the
        # SOURCE itself did not count this ref as changed this run, its
        # canonical is byte-identical to the last PUSHED one for this ref
        # (or there is none), AND it carries no open (non-terminal) staged
        # row already awaiting push. The canonical OR is what makes this
        # safe against a run that dies between fetch and stage (hashes
        # are persisted BEFORE staging) and lets a mapping-row edit
        # propagate without a Re-push; the "no open row" guard never skips
        # a record still genuinely awaiting delivery.
        if (
            changed_refs is not None
            and record.source_ref not in changed_refs
            and not diff
            and not existing
        ):
            unchanged_skipped += 1
            continue
        if existing:
            for row in existing:
                # Re-pointed at THIS job by design: for an ACTIVE sql_db
                # task the activate-once ceremony (AC-22-18) IS the human
                # approval, so the row moving out from behind whatever prior
                # ``needs_review`` job first parked it is the intended
                # effect, not a scope leak.
                row.job_id = job.id
                row.doc_no = mapped.doc_no
                row.source_last_modified = source_record.last_modified
                row.raw_json = raw_json
                row.canonical_json = canonical
                row.diff_json = diff
                row.error = None
        else:
            staged_repo.add(
                AcStagedRecord(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    job_id=job.id,
                    source_ref=record.source_ref,
                    # From the MAPPED result, not ``record.doc_no``: the
                    # attribute name differs per entity (a master's is
                    # ``source_doc_no``), and reaching for the document one on
                    # a master silently yields None.
                    doc_no=mapped.doc_no,
                    source_last_modified=source_record.last_modified,
                    raw_json=raw_json,
                    canonical_json=canonical,
                    diff_json=diff,
                    status=STAGED,
                )
            )
        # plan 62 D8 + lane AUTOCOUNT-STRANDED-OPS C.d: keep the PO->SO / SPO->PO link indexes true
        refresh_links(db, tenant_id, company_id, entity_type, record.source_ref)
        staged += 1
        service.advance(job, done=1)
        db.commit()

    return staged, failed, failed_refs, unchanged_skipped


def _forget_failed_hashes(
    hashes_repo: RowHashRepository,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    failed_refs: List[str],
    *,
    seen_at: datetime,
) -> None:
    """A failed record drops its row hash, so the next read offers it again.

    AR-DOCS-FEED-SS - a receivable document sent before keeps a hash that never
    matches instead: with none, an older one that then closes and leaves the
    scope would no longer count as sent, and its last change would be lost.

    SS-RECEIVABLE-FEED - an account always keeps one, sent before or not: its
    change date does not move again, so the line check has to find it by this."""
    if entity_type == ENTITY_RECEIVABLE_ACCOUNTS:
        hashes_repo.upsert_many(
            tenant_id, company_id, entity_type, dict.fromkeys(failed_refs, FAILED_ROW_HASH), seen_at=seen_at
        )
        return
    sent: Dict[str, str] = {}
    if entity_type == ENTITY_AR_DOCUMENTS:
        sent = hashes_repo.hashes_for(tenant_id, company_id, entity_type, failed_refs)
        if sent:
            hashes_repo.upsert_many(
                tenant_id, company_id, entity_type, dict.fromkeys(sent, FAILED_ROW_HASH), seen_at=seen_at
            )
    hashes_repo.delete_many(
        tenant_id, company_id, entity_type, [ref for ref in failed_refs if ref not in sent]
    )


def _stage_closed_ar_documents(
    db: Session,
    service: JobService,
    job: BackgroundJob,
    source: Any,
    engine: MappingEngine,
    kept: Dict[str, str],
    *,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    still_ours: Callable[[], bool],
) -> Tuple[int, int, int]:
    """AR-DOCS-FEED-SS - ``(staged, failed, updated)`` of a reconcile's older
    documents that left the July 2024 scope since they were last sent.

    The line check sends such a change at once, but only once it holds a
    fingerprint: a document that closed before its first one would start from
    the closed state, and the CRM would show it open for good. ``kept`` is
    ``refs_at_source``'s answer; only a header that differs from the one sent is
    read again. A failed one keeps its old hash, so the next reconcile names it
    again instead of forgetting it.

    ``still_ours`` is asked as for a page: a re-push pressed meanwhile has to
    find these documents unseen, and its newer copies stay.

    SS-RECEIVABLE-FEED - the same for an account with nothing left on it."""
    hashes_repo = RowHashRepository(db)
    sent = hashes_repo.hashes_for(tenant_id, company_id, entity_type, list(kept))
    changed = [ref for ref, value in kept.items() if sent.get(ref) != value]
    if not changed:
        return 0, 0, 0
    page = source.fetch_by_keys([
        ref.rsplit(":", 1)[1] if entity_type == ENTITY_RECEIVABLE_ACCOUNTS else ref.split(":", 1)[1]
        for ref in changed
    ])
    superseded = not still_ours()
    db.commit()
    if superseded:
        return 0, 0, 0
    staged, failed, failed_refs, _unchanged = _stage_documents(
        db, service, job, page.records, engine=engine,
        tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
        ref_fn=source.source_ref, check_abort=False,
    )
    written = {ref: value for ref, value in page.hashes.items() if ref not in set(failed_refs)}
    if still_ours() and written:
        hashes_repo.upsert_many(
            tenant_id, company_id, entity_type, written, seen_at=datetime.now(timezone.utc)
        )
    db.commit()
    return staged, failed, page.updated


def _stage_gone_receivable_accounts(
    db: Session, job: BackgroundJob, gone: List[str], *, tenant_id: str, company_id: str
) -> int:
    """SS-RECEIVABLE-FEED - an account AutoCount deleted has no row to read, so its
    last sent record goes once more with nothing on it (contract section 3).
    One never sent is only forgotten. Its hash stays until the next reconcile,
    so a refusal has a row to mark and the record goes again. Does not commit."""
    staged_repo = StagedRecordRepository(db)
    hashes_repo = RowHashRepository(db)
    entity_type = ENTITY_RECEIVABLE_ACCOUNTS
    hashes = hashes_repo.hashes_for(tenant_id, company_id, entity_type, gone)
    waiting = staged_repo.waiting_upserts_by_ref(tenant_id, company_id, entity_type, gone)
    pushed = staged_repo.last_pushed_by_ref(tenant_id, company_id, entity_type, gone)
    staged = 0
    never_sent = [ref for ref in gone if hashes.get(ref) != GONE_ROW_HASH and ref not in pushed]
    done = [ref for ref in gone if hashes.get(ref) == GONE_ROW_HASH and ref not in waiting] + never_sent
    if never_sent:
        staged_repo.discard_waiting_upserts(tenant_id, company_id, entity_type, never_sent)
    for ref in gone:
        if hashes.get(ref) == GONE_ROW_HASH or ref not in pushed:
            continue
        last = pushed[ref]
        canonical = CanonicalReceivableAccount(**last.canonical_json).emptied().comparable()
        diff = _light_diff(compute_diff(last.canonical_json, canonical))
        row = waiting.get(ref)
        if row is None:
            row = AcStagedRecord(
                tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
                source_ref=ref, doc_no=last.doc_no, status=STAGED,
            )
            db.add(row)
        row.job_id = job.id
        row.canonical_json = canonical
        row.diff_json = diff
        row.error = None
        staged += 1
    hashes_repo.upsert_many(
        tenant_id, company_id, entity_type, dict.fromkeys(set(gone) - set(done), GONE_ROW_HASH),
        seen_at=datetime.now(timezone.utc),
    )
    if done:
        hashes_repo.delete_many(tenant_id, company_id, entity_type, done)
    return staged


def _count_left_out(db: Session, source: Any) -> Tuple[Optional[int], Optional[str]]:
    """``(count, error)``.

    AR-DOCS-FEED-SS - what the feed leaves out on purpose is named each run; a
    count that could not be read is named too, never silently nothing. Never on
    ``run.error``: every record went, and an error there raises an alert.
    It asks AutoCount, so it runs before the task's row is locked for the end
    of the run: a press must not wait for it."""
    if not hasattr(source, "left_out_count"):
        return None, None
    db.commit()  # a push that found nothing to send still holds the row
    try:
        return source.left_out_count(), None
    except SqlSourceError as exc:
        return None, f"The cash sales could not be counted: {exc}"


def _run_fingerprint_sweep(
    db: Session,
    service: JobService,
    job: BackgroundJob,
    source,
    engine: MappingEngine,
    watermark_row: AcWatermark,
    *,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    repush_token: Optional[str],
) -> Tuple[int, int, int, int, Optional[str]]:
    """The line-fingerprint sweep (feat/line-fingerprint-sweep) - INCREMENTAL
    runs only, called once per run AFTER the watermark-paged pass above has
    already committed. Returns ``(staged, failed, added, updated, error)`` -
    the counts fold into the run's own totals, ``error`` (``None`` unless the
    sweep itself failed) onto the run row's ``error`` so the Runs list shows
    it (SS-RECONCILE-SKIP-FIX: a WARNING log alone reached no operator); a task with no ``fingerprint_query`` (predates
    this lane, or never picked the preset), or one still inside its own
    sweep interval, is a silent no-op - the caller's totals are untouched
    either way.

    Prod finding this exists for: SO419208 (DocKey 45672056) had a delivery
    transfer after our initial staging. AutoCount updates
    ``SODTL.TransferedQty`` WITHOUT bumping ``SO.LastModified``, and the
    SODTL ``Last*Modified`` stamps are NULL, so a plain
    ``LastModified > :since`` incremental never sees the change. The sweep
    runs a CHEAP aggregate query over the line table (grouped by DocKey,
    bounded by ``from_date`` - the same floor the header wrap already
    applies) and compares its own sha to what was stored last tick; a
    header whose four aggregates all stayed the same is this sweep's one
    blind spot (waits for the daily reconcile, as documented in the
    addendum) - accepted as the cost of not re-fetching lines to detect
    quantity-only drift.

    Bucketing, once ``source.fetch_fingerprints()`` returns
    ``{ref: (key_value, fingerprint)}``:

    * a ref with a STORED fingerprint that DIFFERS is genuinely changed -
      its DocKey joins a keyed header re-fetch (``source.fetch_by_keys``,
      chunked at ``FINGERPRINT_KEY_CHUNK``) as a SEPARATE pass, never
      OR-ed into the paged wrap above (would disturb its seek order and
      cursor semantics).
    * a ref with NO stored fingerprint whose header is already known by
      row hash (``ac_row_hash``) is a SEED ONLY - this is the first sweep
      ever to run for an existing document, so its fingerprint is written
      straight from the value just computed, never fetched (nothing about
      the document itself is new).
    * a ref with NEITHER a stored fingerprint NOR a known row hash is a
      genuinely new document - the plain watermark pass above already
      picks up anything with a recent ``LastModified``, so this sweep
      does not ALSO re-fetch it (that would double-count `added`/
      `updated` against the page loop's own numbers); its fingerprint is
      simply left unset until it is staged by some future run, harmless
      to retry.

    A fingerprint-QUERY failure (a broken/missing table, a typo'd column)
    or a failure of the keyed re-fetch itself fails ONLY this sweep - a
    WARNING naming "fingerprint", the run's own outcome (and whatever the
    paged pass above already staged) stands, and
    ``last_fingerprint_sweep_at`` is left untouched so the NEXT tick tries
    again rather than silently going quiet for the full-pass interval.

    **FULL vs FAST (SS-RECONCILE-SKIP-FIX, owner ruling 27 Oct: lines are
    checked on EVERY incremental run).** The FULL pass (the whole
    ``fromDate`` range) runs when ``autocount_fingerprint_sweep_minutes`` has
    elapsed since ``last_fingerprint_sweep_at`` (0 = every run) and is the
    only pass that stamps it. Every other run takes the FAST pass: the same
    query bounded to ``DocKey >= the first DocKey of the last
    autocount_fingerprint_fast_window_days`` (``_fast_window_first_key``,
    looked up once per window day). Both hash the same per-document
    aggregates into the same ``ac_doc_fingerprint`` rows, so a change the
    fast pass staged is not staged again by the next full pass. A document
    older than the window waits for the full pass (at most the interval).

    A check whose query text changed while the run was going compares and
    stores nothing (``_line_check_unchanged``); the next run takes it.
    """
    if not getattr(source, "fingerprint_query", None):
        return 0, 0, 0, 0, None

    now = datetime.now(timezone.utc)
    interval = timedelta(minutes=settings.autocount_fingerprint_sweep_minutes)
    last_swept = watermark_row.last_fingerprint_sweep_at
    # SS-RECEIVABLE-FEED - every run: a payment matched to an invoice moves no
    # date, and the statement must show it with the next run.
    full_pass = (
        entity_type == ENTITY_RECEIVABLE_ACCOUNTS
        or not interval or last_swept is None or (now - last_swept) >= interval
    )
    window_days = settings.autocount_fingerprint_fast_window_days
    if not full_pass and (not window_days or not _fast_window_applies(source)):
        return 0, 0, 0, 0, None
    # SS-SO-FAST-QUEUE - a seconds-cadence task runs the FAST pass at most
    # once per ``autocount_fingerprint_fast_min_interval_seconds``.
    if not full_pass and not fast_line_check_due(
        getattr(watermark_row, "last_fast_line_check_at", None), now=now
    ):
        return 0, 0, 0, 0, None

    try:
        if full_pass:
            fingerprints = source.fetch_fingerprints()
        else:
            min_key = _fast_window_first_key(
                db, source, watermark_row, now=now, window_days=window_days
            )
            if min_key is None:
                return 0, 0, 0, 0, None
            fingerprints = source.fetch_fingerprints(min_key=min_key)
        if not fingerprints:
            if full_pass:
                watermark_row.last_fingerprint_sweep_at = now
                db.commit()
            return 0, 0, 0, 0, None

        fp_repo = DocFingerprintRepository(db)
        hashes_repo = RowHashRepository(db)
        refs = list(fingerprints)
        stored = fp_repo.hashes_for(tenant_id, company_id, entity_type, refs)
        known_row_hashes = hashes_repo.hashes_for(tenant_id, company_id, entity_type, refs)
        # Asked AFTER ``stored``: another run may already have seeded it under a
        # new text, and every document would then read as changed.
        if not _line_check_unchanged(db, watermark_row, source):
            return 0, 0, 0, 0, None

        changed_refs = [
            ref for ref in refs
            if (stored.get(ref) is not None and stored[ref] != fingerprints[ref][1])
            or (
                # A failed account, or one never checked: its header holds every
                # sum, so `fetch_by_keys` drops the ones that did not change.
                entity_type == ENTITY_RECEIVABLE_ACCOUNTS and ref in known_row_hashes
                and (stored.get(ref) is None or known_row_hashes[ref] == FAILED_ROW_HASH)
            )
        ]
        seed_only = {
            ref: fingerprints[ref][1]
            for ref in refs
            if stored.get(ref) is None and ref in known_row_hashes and ref not in changed_refs
        }

        staged = failed = added = updated = 0
        failed_ref_set: set[str] = set()
        if changed_refs:
            key_values = [fingerprints[ref][0] for ref in changed_refs]
            page = source.fetch_by_keys(key_values)
            superseded = not _same_repush(db, watermark_row, repush_token)
            db.commit()
            if superseded:  # as below, and no older copy over a newer one
                return 0, 0, 0, 0, None
            staged, failed, failed_refs, _unchanged_skipped = _stage_documents(
                db, service, job, page.records, engine=engine,
                tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
                ref_fn=source.source_ref, check_abort=False,
            )
            failed_ref_set = set(failed_refs)
            added, updated = page.added, page.updated
            if not _same_repush(db, watermark_row, repush_token):
                # Re-push was pressed meanwhile: a hash written now would hide
                # these documents from its read. The next check looks again.
                db.commit()
                return staged, failed, added, updated, None
            #     !!  ``ac_row_hash`` STAYS THE PLAIN HEADER HASH - NEVER
            #         MIXED WITH THE LINE FINGERPRINT (review round 2).  !!
            # A plain `row_hash(header, compared_columns)` is BY DESIGN
            # header-only (never sees lines) - the entire reason a sweep-
            # triggered restage exists is a document whose header hash
            # stays byte-identical while its lines moved. `ac_doc_fingerprint`
            # (upserted a few lines below, from the value already computed
            # by `fetch_fingerprints`) is the SOLE record of line state; this
            # write must stay comparable to whatever a later full-header
            # pass (a genuine header edit, or reconcile's own full re-read)
            # computes with the SAME plain formula, or that pass would
            # wrongly see "changed" and needlessly re-stage/re-push an
            # already-current document with an identical payload (review
            # round 2 reproduction: sweep, then reconcile, updated 1 with
            # no source change at all).
            changed_hashes = {
                ref: value
                for ref, value in page.hashes.items()
                if ref not in page.unchanged_refs and ref not in failed_ref_set
            }
            if changed_hashes:
                hashes_repo.upsert_many(
                    tenant_id, company_id, entity_type, changed_hashes, seen_at=now
                )
            if page.unchanged_refs:
                hashes_repo.touch_seen(
                    tenant_id, company_id, entity_type, page.unchanged_refs, seen_at=now
                )
            if failed_refs:
                _forget_failed_hashes(
                    hashes_repo, tenant_id, company_id, entity_type, failed_refs, seen_at=now
                )

        # Locked until the commit, so the text cannot change under the writes.
        # Changed: no baseline, and no stamp, so the next run looks again.
        if _line_check_unchanged(db, watermark_row, source, lock=True):
            fp_writes = dict(seed_only)
            fp_writes.update(
                (ref, fingerprints[ref][1]) for ref in changed_refs if ref not in failed_ref_set
            )
            if fp_writes:
                fp_repo.upsert_many(tenant_id, company_id, entity_type, fp_writes, seen_at=now)
            if full_pass:
                watermark_row.last_fingerprint_sweep_at = now
            watermark_row.last_fast_line_check_at = now
        db.commit()
        return staged, failed, added, updated, None
    except Exception as exc:  # noqa: BLE001 - a broken sweep must never fail the run
        db.rollback()
        logger.warning(
            "autocount fingerprint sweep failed for job %s (%s.%s): %s",
            job.id, entity_type, company_id, exc,
        )
        return 0, 0, 0, 0, f"{SWEEP_NOTE_PREFIX}{failure_text('Sweep error', exc, allow_message=False)}"


def _line_check_unchanged(db: Session, watermark_row, source, *, lock: bool = False) -> bool:
    """Whether the task's stored check query is still the one ``source`` runs
    (module Alembic 0068 or a Save may change it during a run). ``lock`` holds
    that answer until the caller's commit: the watermark row against a Save,
    the config row against a backfill, in that order (``WatermarkRepository.lock``)."""
    if lock:
        WatermarkRepository(db).lock(watermark_row)
    query = db.query(AcEntityConfig.source_config).filter(
        AcEntityConfig.tenant_id == watermark_row.tenant_id,
        AcEntityConfig.company_id == watermark_row.company_id,
        AcEntityConfig.entity_type == watermark_row.entity_type,
    )
    if lock:
        query = query.with_for_update()
    text = normalize_statement(str((query.scalar() or {}).get("fingerprintQuery") or ""))
    return bool(text) and assert_select_only(text) == source.fingerprint_query


# The watermark's ``cursor_json`` key caching the FAST pass's window bound -
# ``{"start": <window start ISO date>, "firstKey": <DocKey or None>}``. Losing
# it (a cursor reset) only costs one fresh lookup.
FINGERPRINT_WINDOW_KEY = "fingerprintWindow"


def _fast_window_applies(source) -> bool:
    """The fast pass bounds the fingerprint's ``DocKey`` by the task's own
    first KEY in the window, so it only applies when that key IS the
    document key (``DocKey``, any case/underscores). A task keyed on
    something else (the AR Outstanding preset's ``DebtorKey``: debtor keys
    do not follow the window's dates) keeps the full pass on its cadence."""
    keys = list(getattr(source, "key_columns", None) or [])
    return bool(keys) and keys[0].replace("_", "").lower() == "dockey"


def _fast_window_first_key(
    db: Session, source, watermark_row: AcWatermark, *, now: datetime, window_days: int
) -> Any:
    """The first DocKey dated inside the fast window, from the watermark's
    cache when it was computed for the same window start (so the header
    lookup runs once per day per task, not once per run), else looked up and
    cached. ``None`` = no document in the window (the fast pass is a no-op;
    the plain watermark pass still stages anything new; never cached)."""
    window_start = (now - timedelta(days=window_days)).date()
    cursor = watermark_row.cursor_json if isinstance(watermark_row.cursor_json, dict) else {}
    cached = cursor.get(FINGERPRINT_WINDOW_KEY)
    if isinstance(cached, dict) and cached.get("start") == window_start.isoformat():
        return cached.get("firstKey")
    first_key = source.window_first_key(window_start)
    if first_key is None:
        # Not cached: an empty window is cheap to re-check, and a document
        # created later today must not wait for tomorrow's lookup.
        return None
    if isinstance(first_key, Decimal) and first_key == first_key.to_integral_value():
        first_key = int(first_key)
    elif first_key is not None and not isinstance(first_key, (int, str)):
        first_key = str(first_key)
    WatermarkRepository(db).lock(watermark_row)
    # A NEW dict (in-place JSON mutation is not tracked).
    watermark_row.cursor_json = {
        **(watermark_row.cursor_json or {}),
        FINGERPRINT_WINDOW_KEY: {"start": window_start.isoformat(), "firstKey": first_key},
    }
    db.commit()
    return first_key


def _run_paged_sql_db(
    db: Session,
    service: JobService,
    job: BackgroundJob,
    run: AcSyncRun,
    watermark_row: AcWatermark,
    config: AcEntityConfig,
    companies: "CompanyService",
    source,
    *,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    mode: str,
    started: float,
    trace_id: str,
    company,
) -> None:
    """The paged run loop for a WATERMARKED ``sql_db`` task (plan sprint-5/03
    S1/S2/S3): paged extraction with a per-run time budget and continuation,
    change-only staging, the watermark advancing independent of mapping
    failures (D1), seen stamps, and deletes computed only when a reconcile
    pass completes. The vendor/API path and a no-watermark master stay on
    the OLDER ``fetch_changes``-based branch in ``run_autocount_sync`` above
    (unchanged - D18's "watermark holds on any failed document" rule still
    governs there).
    """
    mapping_rows = build_mapping_rows_for_run(
        entity_type,
        companies.mapping_rows(tenant_id, company_id, entity_type),
        is_sql_db_source=True,
        source_config=config.source_config,
    )
    engine = MappingEngine(
        mapping_rows,
        detail_key=VENDOR_DETAIL_KEYS.get(entity_type),
        entity_type=entity_type,
        profile=flat_profile(
            entity_type, (config.source_config or {}).get("keyColumns") or []
        ),
        # AC-CANCEL-PULL (review blocker) - the SAME scope `SqlDbSource.
        # source_ref` keys row hashes / delete intents under, so the staged
        # record's ref, its row hash and the CRM's verdict always agree (the
        # linked documents are filed under the doc-feed book; every other
        # entity still gets `database_name`).
        database_name=identity_scope(
            db, tenant_id, company, entity_type, config.source_config
        ),
        # Plan 32 (D6) - the DO-feed book a billing line's DO hop links under.
        link_book=billing_link_book(db, tenant_id, company, entity_type),
    )
    hashes_repo = RowHashRepository(db)
    staged_repo = StagedRecordRepository(db)
    # Refs THIS RUN introduced for the first time (R-S4, review round 2) -
    # accumulated from ``upsert_many``'s own return value (itself scoped to
    # only the refs each page just touched), NEVER a snapshot of the whole
    # known population taken up front. The guard-failure rollback below
    # needs to tell a genuinely PRE-EXISTING ref (whose hash a page may have
    # legitimately refreshed) apart from a brand-new one this run introduced
    # - loading the ENTIRE population just to answer that, on every tick,
    # success or not, is exactly the cost this refactor removes.
    new_this_run: set[str] = set()
    # And the known ones whose hash it refreshed.
    refreshed_this_run: set[str] = set()
    no_review = _has_no_review(config)

    def _record_error_activity(message: str) -> None:
        # F7 (review round 2) - the paged branch used to write NO activity
        # rows at all; the legacy branch below in ``run_autocount_sync``
        # writes one per failure, so this mirrors it exactly.
        record_activity(
            db, tenant_id=tenant_id, operation=f"sync {entity_type}",
            status=ACTIVITY_ERROR, trace_id=trace_id,
            external_ref=company.database_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            error_message=message,
        )

    def _discard_this_runs_staging() -> None:
        """A guard trip is fail-SAFE, not fail-partial: the OLD, unpaged
        guard fired BEFORE any staging or hash write happened at all (it ran
        on the whole population in one shot), so "nothing was staged or
        pushed, the known population untouched" was automatic. Paging
        stages/commits page by page, so an EARLIER page's genuine adds/
        updates may already sit in ``ac_staged_record``/``ac_row_hash`` by
        the time a LATER page (or the post-loop ratio check) trips the
        guard - this wipes every staged row THIS job wrote, drops the hash
        of every ref THIS RUN introduced for the first time (never leaving a
        PHANTOM new row behind) and stamps the hash of every known ref it
        refreshed, so the next full read stores that record again: its
        staged copy is gone, and a hash that says "seen" would hide it
        (SS-REPUSH-ALL). The pass closes, so that read starts at the
        beginning. All before ``_fail`` records the failure.
        """
        WatermarkRepository(db).lock(watermark_row)
        # JSON columns need a FRESH dict on every write (SQLAlchemy misses
        # in-place mutation).
        watermark_row.cursor_json = {**(watermark_row.cursor_json or {}), "pass": None}
        db.flush()  # before the hashes, as a press writes them
        staged_repo.discard_for_job(tenant_id, company_id, job.id)
        if new_this_run:
            hashes_repo.delete_many(tenant_id, company_id, entity_type, list(new_this_run))
        if refreshed_this_run:
            hashes_repo.invalidate_refs(
                tenant_id, company_id, entity_type, list(refreshed_this_run),
                stamp=f"discarded:{datetime.now(timezone.utc).isoformat()}",
            )
        run.staged_count = 0
        run.failed_count = 0
        run.added_count = 0
        run.updated_count = 0
        db.commit()

    #     !!  A keyColumns RESHAPE IS AN IDENTITY CHANGE - A RUN-TIME
    #         BACKSTOP, NOT JUST A RESUMABILITY QUESTION (S2, review round
    #         5).  !!
    # ``source_ref``'s own scheme is BUILT FROM ``key_columns`` - a reshape
    # (grown, shrunk, or a same-count rename) makes every EXISTING
    # ``ac_row_hash`` ref read as "not seen this pass" under the NEW
    # scheme, so an ordinary reconcile would stage a PHANTOM DELETE for
    # every one of them (the rows are all still genuinely there; only
    # their COMPUTED ref changed). ``EtlService.update_task`` already does
    # this at SAVE time (the normal path); this is the RUN-time half,
    # mirroring the watermark-column backstop ``PageCursor.from_
    # watermark_row`` already carries - a task's ``source_config`` can be
    # edited directly, bypassing ``update_task`` entirely. A stored
    # fingerprint of ``None`` (a row that has never run under this check
    # yet) is treated as "unknown, assume unchanged" - never a spurious
    # reset for a task that never actually reshaped - so this is a
    # one-time, harmless bootstrap cost the first time a genuinely
    # reshaped task runs after this code ships, never a risk to an
    # untouched one.
    existing_cursor_before_reset = (
        watermark_row.cursor_json if isinstance(watermark_row.cursor_json, dict) else {}
    )
    current_key_columns = list(source.key_columns)
    stored_key_columns = existing_cursor_before_reset.get(CURSOR_KEY_COLUMNS)
    if stored_key_columns is not None and stored_key_columns != current_key_columns:
        logger.info(
            "autocount: keyColumns reshape detected for %s/%s (%r -> %r) - "
            "clearing row hashes and the top-level cursor for a fresh, "
            "adds-only pass.",
            company_id, entity_type, stored_key_columns, current_key_columns,
        )
        WatermarkRepository(db).lock(watermark_row)
        hashes_repo.clear_all(tenant_id, company_id, entity_type)
        watermark_row.cursor_json = repush_progress.carry(watermark_row.cursor_json, {
            CURSOR_COLUMN: source.watermark_column,
            CURSOR_KEY_COLUMNS: current_key_columns,
            CURSOR_MARK: None,
            "lastKey": None,
            "pass": None,
        })
        # The public "watermark at" surface (`last_modified_at`) is stamped
        # from `top_mark` (see the tail of this function) - a fresh pass
        # starting from `mark=None` must not leave the OLD scheme's stamp
        # sitting there looking current. Nulled here so it advances again
        # only once THIS pass has genuinely read something under the NEW
        # scheme, never reading ahead of what a reshaped task has actually
        # re-verified.
        watermark_row.last_modified_at = None
        db.commit()

    cursor = PageCursor.from_watermark_row(
        watermark_row, mode, watermark_column=source.watermark_column,
        key_columns=source.key_columns,
    )
    pass_started_at = cursor.pass_started_at or datetime.now(timezone.utc)
    # Safe to take per run although a pass spans several: a re-push closes the
    # open pass, and a run that was going meanwhile (declared dead, but still
    # reading) stops at its next page write below.
    repush_token = repush_progress.token(watermark_row.cursor_json)
    deadline = time.monotonic() + float(settings.autocount_run_time_budget_seconds)

    # The public, monotonic top-level position (F3, review round 2) - read
    # ONCE here, straight off the stored row, never off ``cursor.mark``
    # (which for a fresh RECONCILE pass is deliberately ``None``, and for a
    # RESUMED pass is the PASS-scoped position, not this one). It only ever
    # moves forward (``_advance_mark_and_key``), and for a reconcile it does
    # not move AT ALL until the whole pass completes - see the tail below.
    existing_cursor = watermark_row.cursor_json if isinstance(watermark_row.cursor_json, dict) else {}
    top_mark: Any = existing_cursor.get(CURSOR_MARK)
    top_last_key: Any = existing_cursor.get("lastKey")
    pass_rows_scanned_before = cursor.rows_scanned

    total_rows_scanned = total_added = total_updated = total_staged = total_failed = 0
    truncated = False
    pages_done = cursor.pages_done
    pass_mark: Any = cursor.mark
    pass_last_key: Any = cursor.last_key
    cumulative_rows_scanned = pass_rows_scanned_before
    aborted_flag = False
    lease_lost = False
    page = None

    try:
        while True:
            # S8: a beat BEFORE the page's SELECT (the first one lands before
            # page 1), and the fence with it - a job failed elsewhere (swept as
            # an orphan, aborted) stops here, before another page is read.
            fence = _lease_status(service, job.id)
            if fence == JOB_ABORTED:
                aborted_flag = True
                break
            if fence is not None:
                lease_lost = True
                break
            try:
                page = source.fetch_page(cursor)
            except SqlDeleteGuardExceeded as exc:
                # AC-03-19: a guard trip mid-pass must leave hashes/stamps
                # consistent AND clear the in-progress pass, so the NEXT
                # reconcile starts fresh rather than resuming a bad one.
                logger.warning(
                    "autocount delete guard tripped for job %s: %s", job.id, exc.message
                )
                _discard_this_runs_staging()
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _record_error_activity(exc.message)
                _fail(
                    db, service, job, run, watermark_row, exc.message, started,
                    config=config, error_code="DELETE_GUARD",
                )
                return
            except SqlDocumentCapExceeded as exc:
                logger.warning(
                    "autocount document cap tripped for job %s: %s", job.id, exc.message
                )
                # Nothing of this page is stored. The pages before it stay, as
                # after any other read error: the position is past them.
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _record_error_activity(exc.message)
                _fail(
                    db, service, job, run, watermark_row, exc.message, started,
                    config=config, error_code="DOCUMENT_CAP",
                )
                return
            except SqlFilterFormulaError as exc:
                logger.warning(
                    "autocount filter formula failed for job %s: %s", job.id, exc.message
                )
                # Nothing of this page is stored. The pages before it stay, as
                # after any other read error: the position is past them.
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _record_error_activity(exc.message)
                _fail(
                    db, service, job, run, watermark_row, exc.message, started,
                    config=config, error_code="FILTER_FORMULA",
                )
                return
            except AutoCountError as exc:
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _record_error_activity(exc.message)
                _fail(db, service, job, run, watermark_row, exc.message, started, config=config)
                return
            except Exception as exc:  # noqa: BLE001
                logger.exception("autocount paged sync fetch failed for job %s", job.id)
                record_client_calls(
                    db, source, tenant_id=tenant_id, trace_id=trace_id,
                    external_ref=company.database_name,
                )
                _record_error_activity(failure_text("Fetch failed", exc))
                _fail(
                    db, service, job, run, watermark_row, failure_text("Fetch failed", exc), started,
                    config=config,
                )
                return

            superseded = not _same_repush(db, watermark_row, repush_token)
            db.commit()
            if superseded:
                # As at the page write below, and before anything is stored: a
                # run declared dead must not put its older rows over the newer
                # ones of the re-push.
                lost = _lease_status(service, job.id)
                aborted_flag = lost == JOB_ABORTED
                lease_lost = lost is not None and not aborted_flag
                truncated = True
                page = None
                break

            # R-S7 (review round 2) - the RUNNING total is visible BEFORE
            # this page stages anything, exactly like the legacy branch
            # calls ``set_total`` before its own staging starts, rather than
            # only once at the very end of the whole (possibly many-page)
            # run.
            service.set_total(job, total_rows_scanned + page.rows_scanned)

            staged, failed, failed_refs, _unchanged_skipped = _stage_documents(
                db, service, job, page.records, engine=engine,
                tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
                ref_fn=source.source_ref, check_abort=False,
            )
            record_client_calls(
                db, source, tenant_id=tenant_id, trace_id=trace_id,
                external_ref=company.database_name,
            )

            pages_done += 1
            total_rows_scanned += page.rows_scanned
            total_added += page.added
            total_updated += page.updated
            total_staged += staged
            total_failed += failed
            cumulative_rows_scanned = pass_rows_scanned_before + total_rows_scanned
            if page.last_mark is not None:
                pass_mark = page.last_mark
            if page.last_key is not None:
                pass_last_key = page.last_key
            # The TOP-LEVEL public position advances per page for a plain
            # incremental/manual pass (unchanged, legacy-compatible
            # behaviour a truncated MANUAL/INCREMENTAL run's own tests
            # already pin) - a RECONCILE pass instead leaves it untouched
            # until the whole pass completes (F3, below the loop), so an
            # in-flight reconcile is never mistaken, mid-pass, for having
            # already advanced past work it has not finished yet.
            if mode != RUN_MODE_RECONCILE:
                top_mark, top_last_key = _advance_mark_and_key(
                    top_mark, top_last_key, pass_mark, pass_last_key
                )

            if not _same_repush(db, watermark_row, repush_token):
                # Re-push was pressed after this read began and closed it.
                # Writing the page's position would open it again, past the
                # records that have to go once more; its hashes would hide them.
                db.commit()
                lost = _lease_status(service, job.id)
                aborted_flag = lost == JOB_ABORTED
                lease_lost = lost is not None and not aborted_flag
                truncated = True
                page = None
                break

            # From the check above to the commit below the row is locked: the
            # page's hashes and its position are one step, and no commit (the
            # call log, the job log) may come in between.
            failed_ref_set = set(failed_refs)
            now = datetime.now(timezone.utc)
            # A row's hash is written only when it CHANGED and did not fail
            # to map (D1: a failed row keeps NO hash, so the next full pass
            # retries it fresh); an unchanged row's stamp is merely TOUCHED
            # (AC-03-15) - `upsert_many` never runs for it.
            changed_hashes = {
                ref: value
                for ref, value in page.hashes.items()
                if ref not in page.unchanged_refs and ref not in failed_ref_set
            }
            if changed_hashes:
                inserted_refs = hashes_repo.upsert_many(
                    tenant_id, company_id, entity_type, changed_hashes, seen_at=now
                )
                new_this_run.update(inserted_refs)
                refreshed_this_run.update(changed_hashes.keys() - new_this_run)
            if page.unchanged_refs:
                hashes_repo.touch_seen(
                    tenant_id, company_id, entity_type, page.unchanged_refs, seen_at=now
                )
            if failed_refs:
                _forget_failed_hashes(
                    hashes_repo, tenant_id, company_id, entity_type, failed_refs, seen_at=now
                )
            # R-S1 (review round 2) - a stale parked delete intent is
            # cancelled the MOMENT its ref reappears in ANY page of ANY
            # mode's run, not only once a full reconcile pass completes.
            # This was previously the ONLY cancellation path (the post-loop
            # reconcile-completion block below) - an INCREMENTAL run never
            # ran it at all, so a ref that reappeared between two reconciles
            # left its stale intent parked, ready to fire against a document
            # that had already come back.
            if page.hashes:
                staged_repo.discard_stale_deletes(
                    tenant_id, company_id, entity_type, list(page.hashes)
                )

            watermark_row.cursor_json = repush_progress.carry(watermark_row.cursor_json, {
                # LEGACY keys, kept verbatim (coordinator fix-round): live
                # rows on the real company already carry
                # ``sqlWatermarkColumn``/``sqlWatermark`` - renaming them
                # would orphan every task's mark and force a full re-read.
                # ``lastKey`` and ``pass`` are the only ADDED keys (round 3
                # R2-B1 - REPLACES the round-2 ``tieRefs`` shape entirely,
                # composite seek ordering needs no ref-set exclusion). This
                # TOP-LEVEL pair is the PUBLIC, monotonic position (F3) -
                # separate from ``pass.mark``/``pass.lastKey`` below, which
                # is this SPECIFIC pass's own live per-page position.
                CURSOR_COLUMN: source.watermark_column,
                CURSOR_KEY_COLUMNS: current_key_columns,
                CURSOR_MARK: top_mark,
                "lastKey": top_last_key,
                "pass": {
                    "kind": mode,
                    "startedAt": pass_started_at.isoformat(),
                    "pagesDone": pages_done,
                    "complete": page.complete,
                    # Scoped to THIS pass (plan sprint-5/03 §2.6, AC-03-21) -
                    # deliberately separate from the top-level mark above
                    # (which a DIFFERENT-kind pass, e.g. a plain incremental
                    # tick, also reads/writes to resume its OWN position):
                    # the wire's ``initialLoad.lastMark`` must show progress
                    # for the pass currently open, never a stale mark left
                    # behind by an unrelated, already-finished one. A brand
                    # new, pass-scoped field - not part of the legacy shape.
                    "mark": pass_mark,
                    "lastKey": pass_last_key,
                    # Cumulative across the WHOLE pass, not just this run
                    # (R-NIT, review round 2) - the zero-rows delete guard
                    # below reads this to tell "this pass never read
                    # anything at all" apart from "a LATER page's own read
                    # happened to be empty", which is normal completion.
                    "rowsScanned": cumulative_rows_scanned,
                },
                # The fast line-check's cached window bound rides through the
                # per-page rewrite (otherwise every run would look it up).
                FINGERPRINT_WINDOW_KEY: (watermark_row.cursor_json or {}).get(
                    FINGERPRINT_WINDOW_KEY
                ),
            })
            run.rows_scanned = total_rows_scanned
            run.added_count = total_added
            run.updated_count = total_updated
            run.staged_count = total_staged
            run.failed_count = total_failed
            db.commit()
            service.log(
                job,
                f"Page {pages_done}: scanned {page.rows_scanned}, changed "
                f"{page.added + page.updated} ({page.added} new, {page.updated} "
                f"updated), {len(page.unchanged_refs)} unchanged, skipped, "
                f"{failed} failed.",
            )

            # The post-page beat and fence, AFTER this page's commit so an
            # in-flight page is always delivered exactly once (the abort
            # tests pin this); an abort takes the existing ``_abort`` path.
            fence = _lease_status(service, job.id)
            if fence == JOB_ABORTED or _aborted(db, job.id):
                aborted_flag = True
                break
            if fence is not None:
                lease_lost = True
                break
            if page.complete:
                break
            if time.monotonic() >= deadline:
                truncated = True
                break

            cursor = PageCursor(
                mark=page.last_mark, last_key=page.last_key, pass_kind=mode,
                pass_started_at=pass_started_at, pages_done=pages_done,
                rows_scanned=cumulative_rows_scanned,
            )
    finally:
        source.close()

    if lease_lost:
        # The job is no longer ours - swept as an orphan or aborted on another
        # session. Its terminal status (and, for a sweep, its closed run row)
        # must stand: discard this run's uncommitted work and leave WITHOUT
        # writing an outcome or a job status. Committed pages stay committed
        # (their staged rows re-offer on the next run, the watermark held).
        db.rollback()
        logger.warning(
            "autocount sync stopped: job %s is no longer running (swept or aborted); "
            "nothing further written", job.id,
        )
        return
    if aborted_flag:
        _abort(db, service, run, started)
        return

    # ── deletes, ONLY when a RECONCILE pass just completed (D6) ─────────────
    delete_staged = 0
    if page is not None and page.complete:
        if mode == RUN_MODE_RECONCILE:
            known = hashes_repo.all_hashes(tenant_id, company_id, entity_type)
            known_count = len(known)
            #     !!  A WHOLE PASS THAT NEVER READ A SINGLE ROW IS NEVER A
            #         GENUINE TOTAL WIPE (R-NIT, review round 2).  !!
            # This is the completed-pass counterpart of ``fetch_page``'s own
            # (now removed) per-page zero-row guard: that version fired on
            # EVERY page of a full extract, including a perfectly normal
            # LATER page whose own read empties out near the end of a pass
            # (the previous page's own boundary row can genuinely be gone by
            # then) - not evidence of a wipe. Checking the PASS's cumulative
            # total instead of any one page's own count is what tells those
            # two apart.
            if cumulative_rows_scanned == 0 and known_count:
                message = (
                    f"This run returned 0 rows across the whole reconcile pass "
                    f"while {known_count} previously-known row(s) exist for "
                    f"this entity - nothing was staged or pushed. This looks "
                    f"like a broken query or connection, not a genuine full "
                    f"deletion. Check the query and the connection, then "
                    f"re-run reconcile."
                )
                logger.warning(
                    "autocount delete guard tripped for job %s: %s", job.id, message
                )
                _discard_this_runs_staging()
                _record_error_activity(message)
                _fail(
                    db, service, job, run, watermark_row, message, started,
                    config=config, error_code="DELETE_GUARD",
                )
                return
            # The FULL known population, not just a count (S3 review
            # BLOCKER 1 mirror): a ref that is NOT stale reappeared/was
            # always current this pass, and ``_stage_deletes`` needs that
            # set as ``current_refs`` to cancel any STALE PARKED delete
            # intent whose ref came back - a delete intent must not
            # outlive the evidence that produced it.
            stale = hashes_repo.stale_refs(
                tenant_id, company_id, entity_type, before=pass_started_at
            )
            #     !!  A DOCUMENT STILL IN AUTOCOUNT IS NEVER DELETED
            #         (SS-OPEN-BELOW-FLOOR).  !!
            # A bill dated below ``fromDate`` is read only while AR lists it
            # open; once paid it goes stale here although AutoCount still has
            # it. It stays out of the deletes and the delete guard's count,
            # and keeps its tracking: the CRM still holds it, and a start date
            # set too late by mistake never turns into a full re-push once
            # corrected. Unable to check = no deletes this pass: the run fails
            # before any intent.
            kept: Dict[str, str] = {}
            if stale and getattr(source, "is_document", False):
                try:
                    kept = source.refs_at_source(stale)
                except Exception as exc:  # noqa: BLE001 - every driver has its own class
                    message = failure_text("Delete check failed", exc)
                    logger.warning(
                        "autocount delete check failed for job %s: %s", job.id, message
                    )
                    _record_error_activity(message)
                    _fail(
                        db, service, job, run, watermark_row, message, started,
                        config=config,
                    )
                    return
                stale = [ref for ref in stale if ref not in kept]
            stale_set = set(stale)  # R-S2 (review round 2) - built ONCE
            current_refs = [ref for ref in known if ref not in stale_set]
            threshold = max(DELETE_GUARD_RATIO * known_count, DELETE_GUARD_MIN_ABSOLUTE)
            if stale and len(stale) > threshold:
                message = (
                    f"This reconcile would delete {len(stale)} of {known_count} "
                    f"previously-known row(s) - over the safety threshold "
                    f"({threshold:.0f}). Nothing was staged or pushed. Check the "
                    f"query and the connection, then re-run reconcile."
                )
                logger.warning(
                    "autocount delete guard tripped for job %s: %s", job.id, message
                )
                _discard_this_runs_staging()
                _record_error_activity(message)
                _fail(
                    db, service, job, run, watermark_row, message, started,
                    config=config, error_code="DELETE_GUARD",
                )
                return
            # After the guard: a run it stops discards its staging but keeps its
            # hashes, which would lose the closing for good.
            if entity_type in (ENTITY_AR_DOCUMENTS, ENTITY_RECEIVABLE_ACCOUNTS) and kept:
                try:
                    closed = _stage_closed_ar_documents(
                        db, service, job, source, engine, kept,
                        tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
                        still_ours=lambda: _same_repush(db, watermark_row, repush_token),
                    )
                except SqlSourceError as exc:
                    message = failure_text("Closed document check failed", exc)
                    _record_error_activity(message)
                    _fail(
                        db, service, job, run, watermark_row, message, started,
                        config=config,
                    )
                    return
                total_staged += closed[0]
                total_failed += closed[1]
                total_updated += closed[2]
            if entity_type == ENTITY_RECEIVABLE_ACCOUNTS and stale:
                total_staged += _stage_gone_receivable_accounts(
                    db, job, stale, tenant_id=tenant_id, company_id=company_id
                )
            delete_staged = _stage_deletes(
                db, job, stale, tenant_id=tenant_id, company_id=company_id,
                entity_type=entity_type, current_refs=current_refs,
            )
            # A vanished document's fingerprint must not outlive the
            # document itself (feat/line-fingerprint-sweep, A4) - the SAME
            # ``stale`` ref list ``_stage_deletes`` just staged, so the
            # scoping (tenant + company, via the shared ``entity_type``
            # filter) is identical.
            if stale:
                DocFingerprintRepository(db).delete_many(
                    tenant_id, company_id, entity_type, stale
                )
                db.commit()
            # The reconcile's OWN public position advances only NOW that the
            # whole pass has genuinely finished (F3, review round 2) - never
            # per page, and never past whatever an incremental tick may have
            # already left ahead of it. Its ``lastKey`` travels WITH it (or
            # not at all) - never overwriting a DIFFERENT, winning mark's own
            # key (``_advance_mark_and_key``).
            top_mark, top_last_key = _advance_mark_and_key(
                top_mark, top_last_key, pass_mark, pass_last_key
            )
            WatermarkRepository(db).lock(watermark_row)
            watermark_row.cursor_json = {
                **(watermark_row.cursor_json or {}),
                CURSOR_COLUMN: source.watermark_column,
                CURSOR_KEY_COLUMNS: current_key_columns,
                CURSOR_MARK: top_mark,
                "lastKey": top_last_key,
            }
        # A completed pass's ``pass`` dict is LEFT AS-IS (``complete: true``
        # already written per-page above) - plan sprint-5/03 §2.2: only a
        # GUARD FAILURE clears it outright (``_clear_pass`` above). A later
        # run of the SAME mode naturally starts a fresh pass anyway
        # (``PageCursor.from_watermark_row`` only resumes an INCOMPLETE
        # pass), and ``EtlService._initial_load`` reads ``initialLoad`` as
        # ``None`` once ``complete`` is true (AC-03-21) - two different
        # readers of the one flag, not two sources of truth.

    # ── line fingerprint sweep (feat/line-fingerprint-sweep) ────────────────
    # INCREMENTAL only, and only once the paged pass above has genuinely
    # finished this tick - never on the initial load (D2: change-only
    # staging has no baseline to sweep against yet) and never on a
    # reconcile (which already re-reads and re-diffs every header). A
    # truncated pass (``page.complete`` False) defers to its own
    # continuation tick, same as the reconcile-delete block above.
    sweep_error: Optional[str] = None
    if mode == RUN_MODE_INCREMENTAL and page is not None and page.complete:
        (
            sweep_staged, sweep_failed, sweep_added, sweep_updated, sweep_error,
        ) = _run_fingerprint_sweep(
            db, service, job, source, engine, watermark_row,
            tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
            repush_token=repush_token,
        )
        total_staged += sweep_staged
        total_failed += sweep_failed
        total_added += sweep_added
        total_updated += sweep_updated

    run.fetched_count = total_staged + total_failed
    run.rows_scanned = total_rows_scanned
    run.added_count = total_added
    run.updated_count = total_updated
    run.staged_count = total_staged + delete_staged
    run.failed_count = total_failed
    db.commit()

    #     !!  D1 REVERSAL: THE WATERMARK ADVANCES REGARDLESS OF MAPPING
    #         FAILURES (plan sprint-5/03 S2, AC-03-11) - a permanently bad
    #         document must never force a full re-extract every run.  !!
    #
    #     !!  THE PUBLIC ``last_modified_at`` USES THE MONOTONIC ``top_mark``,
    #         NEVER THE PASS'S OWN ``pass_mark`` (R2-S2, review round 3).  !!
    # A RECONCILE pass always restarts its own position from scratch,
    # ascending - ``pass_mark`` legitimately sits BELOW whatever a previous
    # successful run already advanced the public watermark to, for as long
    # as this pass has not yet caught back up. Stamping the PUBLIC
    # ``last_modified_at``/``run.watermark_advanced_to`` from ``pass_mark``
    # regressed both backwards on every truncated reconcile tick - exactly
    # the field an operator (and D18-style staleness monitoring) reads to
    # ask "how fresh is this entity", now silently going backwards.
    # ``top_mark`` already folds the pass's own frontier in monotonically
    # (advancing per page for manual/incremental, only at completion for a
    # reconcile) - it is the ONLY value this may ever be stamped from.
    decoded_max = decode_mark(top_mark) if top_mark is not None else None
    if isinstance(decoded_max, datetime):
        watermark_row.last_modified_at = decoded_max.astimezone(timezone.utc)
    WatermarkRepository(db).lock(watermark_row)
    watermark_row.cursor_json = {
        **(watermark_row.cursor_json or {}),
        CURSOR_COLUMN: source.watermark_column,
        CURSOR_KEY_COLUMNS: current_key_columns,
        CURSOR_MARK: top_mark,
        "lastKey": top_last_key,
    }
    if mode == RUN_MODE_RECONCILE and page is not None and page.complete and no_review:
        watermark_row.cursor_json = repush_progress.mark_read(
            watermark_row.cursor_json, repush_token, now=datetime.now(timezone.utc)
        )
    # S13 (review round 2, fix/job-lease-orphan-sweep): the HEALTH fields
    # (`consecutive_failures`, `last_error`, `last_success_at`) are stamped
    # AFTER the push (if any) is known to have finished without a lost lease
    # - see beside `run.outcome = RUN_SUCCESS` below - never here alongside
    # the retry position. A run swept mid-push must not leave the entity
    # reading healthy while its own job ends FAILED.
    # S10 (fix/job-lease-orphan-sweep): COMMIT the watermark/cursor advance
    # before the push begins. The S2 BLOCKER 1 invariant is that a failing
    # sink must NOT discard this advance (the fetch succeeded; the staged rows
    # are the retry unit, re-offered next run) - so committing it here keeps
    # that invariant exactly and additionally makes it true across a crash
    # or a deploy drain mid-push. It also means the push's per-chunk
    # heartbeats (their own short transaction) run while this session holds
    # no uncommitted advance - on the StaticPool test rig, where both share
    # one connection, a beat can no longer commit half a run by accident.
    db.commit()

    # ── auto-push (plan 22 §2.6, unchanged contract) ─────────────────────────
    pushed_count = 0
    push_summary: Optional[Dict[str, Any]] = None
    # sprint-5/10 review round 1 kill-test finding (AC-10-12) - the twin of
    # the plain path's own note above: a ``delivery_mode == DELIVERY_MODE_
    # PUSH`` condition used to sit here too. It is EQUALLY dead code, by the
    # SAME reasoning - ``_run_paged_sql_db`` (this function) is only ever
    # dispatched into from ``run_autocount_sync`` AFTER that function's own
    # pull short-circuit has already returned for a pull-mode task (line
    # ~354), so ``config.delivery_mode`` can only be ``push`` by the time
    # execution reaches here either. Confirmed by
    # ``tests/test_s10_s3_review1_dead_gates.py::
    # test_pull_mode_never_reaches_the_paged_dispatch_or_either_inline_gate``
    # (a SOURCE_IMPL_SQL_DB pull-mode config, the only source impl that can
    # reach this function at all): ``source_factory`` and this function are
    # both never called. Removed rather than kept as an untestable no-op a
    # reviewer could mistake for coverage.
    if config.etl_status == ETL_STATUS_ACTIVE:
        from .services.sync_service import SyncService

        push_summary = SyncService(db).auto_push(
            tenant_id, company_id, entity_type, job_id=job.id,
            still_ours=lambda: _same_repush(db, watermark_row, repush_token),
        )
        if push_summary.get("leaseLost"):
            # A push-chunk heartbeat found the job no longer RUNNING (swept
            # or aborted mid-push): the terminal status stands, nothing
            # further is written (S5, same rule as the page fence above).
            db.rollback()
            logger.warning(
                "autocount sync stopped mid-push: job %s is no longer running; "
                "nothing further written", job.id,
            )
            return
        if (
            entity_type == ENTITY_RECEIVABLE_ACCOUNTS
            and page is not None and page.complete
            and not (total_failed or sweep_error or push_summary.get("error"))
            and not push_summary.get("requestsFailed")
        ):
            ours = _same_repush(db, watermark_row, repush_token)
            db.commit()
            if ours:
                push_summary["error"] = SyncService(db).finish_receivable_run(
                    tenant_id, company_id, as_of=pass_started_at,
                    accounts_sent=int(push_summary.get("pushed") or 0),
                )
        left_out, left_out_error = _count_left_out(db, source)
        # Before the task's own row is written: a press locks the two in this
        # order as well.
        WatermarkRepository(db).lock(watermark_row)
        pushed_count = int(push_summary.get("pushed") or 0)
        run.pushed_count = pushed_count
        config.last_run_error = push_summary.get("error")
        config.last_run_error_code = push_summary.get("errorCode")
        quarantined_count = int(push_summary.get("quarantined") or 0)
        if quarantined_count:
            run.failed_count = (run.failed_count or 0) + quarantined_count
        run.deleted_count = int(push_summary.get("deletedHandled") or 0)
        delete_failed_count = len(push_summary.get("deleteFailures") or [])
        if delete_failed_count:
            run.failed_count = (run.failed_count or 0) + delete_failed_count
        # Push request accounting (fix/push-marks-per-chunk, prod 2026-09-07):
        # persisted on the RUN ROW, not just the job's result JSON - the Runs
        # list has no other place to show a chunk-level push fault.
        run.requests = int(push_summary.get("requests") or 0)
        run.requests_failed = int(push_summary.get("requestsFailed") or 0)
        run.first_failure = push_summary.get("firstFailure")
    else:
        left_out, left_out_error = _count_left_out(db, source)
        WatermarkRepository(db).lock(watermark_row)
        config.last_run_error = None
        config.last_run_error_code = None
    config.last_run_at = datetime.now(timezone.utc)
    if no_review:
        _finish_repush(
            db, watermark_row,
            tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
        )

    # S13: the push (if any) is known to have finished without a lost lease
    # by this point (the leaseLost branch above already returned) - it is
    # now safe to stamp the entity's health.
    watermark_row.consecutive_failures = 0
    watermark_row.last_success_at = datetime.now(timezone.utc)
    watermark_row.last_error = (
        f"{total_failed} record(s) failed to map; see staged records"
        if total_failed
        else None
    )

    run.outcome = RUN_SUCCESS
    run.truncated = truncated
    run.watermark_advanced_to = watermark_row.last_modified_at
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    if truncated:
        budget_note = f"Budget reached after page {pages_done}; continues on the next tick."
        # S1 (fix/push-marks-per-chunk review round 2): APPEND the push's own
        # error rather than replacing the budget note with it - a truncated
        # pass and a chunk-level push fault are two independent reasons this
        # run did not fully succeed, and an operator needs both, not
        # whichever one this branch happened to write last.
        push_error = push_summary.get("error") if push_summary else None
        run.error = f"{budget_note} {push_error}" if push_error else budget_note
        # The initial (or continuing) pass resumes on the VERY NEXT sweep
        # tick, not after a full `incrementalMinutes` wait (D3 - 148k SO
        # headers must finish in hours unattended, not overnight-per-page).
        #     !!  THE VERY NEXT TICK, REGARDLESS OF WHICH CADENCE FIRES IT
        #         (F3, review round 2 - the scheduler side of this fix).  !!
        # A truncated pass of ANY kind re-arms ``next_incremental_at`` (the
        # shorter of the two cadences, so the continuation lands soon) -
        # ``next_reconcile_at`` is left exactly where the sweep's own claim
        # step put it (already re-armed into the future when it was the one
        # due this tick). The MODE actually used on that next tick is not
        # decided here at all: ``scheduler._sweep_one``'s own open-pass
        # override (F3's other half) makes an in-progress pass's ``kind``
        # win over whichever schedule field happened to be due, so a
        # truncated RECONCILE is continued as a reconcile even though it is
        # the INCREMENTAL cadence that wakes the next tick. ``next_run_times``
        # never returns ``None`` today, but the guard (R-NIT) is kept
        # explicit rather than assumed.
        from .services.etl_service import EtlService, defer_past_quiet_hours

        next_incremental, _next_reconcile = EtlService.next_run_times(
            config.source_config or {}, now=datetime.now(timezone.utc)
        )
        if next_incremental is not None:
            # SS-QUIET-HOURS (review) - a pass truncated inside the task's
            # off hours continues at the window end (the sweep gate parks it
            # there anyway; this keeps the page's "Next" honest at once).
            config.next_incremental_at = defer_past_quiet_hours(
                config.source_config or {}, datetime.now(timezone.utc)
            )
    else:
        # A push fault (fix/push-marks-per-chunk) is still the reason THIS
        # run did not fully succeed even though the fetch itself is not
        # truncated - carry it onto the run row rather than wiping it back
        # to `None` (prod finding 2026-09-07: `pushed_count 0` / `error NULL`
        # with no way to tell a chunk-level fault happened).
        run.error = push_summary.get("error") if push_summary else None
    if sweep_error:
        # Appended, like the push error above: a failed line sweep means
        # line-only changes (e.g. a DO transfer) were not looked at this run.
        run.error = f"{run.error} {sweep_error}" if run.error else sweep_error
    record_activity(
        db, tenant_id=tenant_id, operation=f"sync {entity_type}", status=ACTIVITY_SUCCESS,
        trace_id=trace_id, external_ref=company.database_name,
        latency_ms=int((time.monotonic() - started) * 1000),
        request={"mode": mode, "pagesDone": pages_done, "rowsScanned": total_rows_scanned},
        response={"staged": total_staged, "failed": total_failed},
    )

    summary = {
        "companyId": company_id,
        "entityType": entity_type,
        "staged": total_staged,
        "failed": total_failed,
        "rowsScanned": total_rows_scanned,
        "added": total_added,
        "updated": total_updated,
        "truncated": truncated,
        "mode": mode,
        "watermarkAdvancedTo": (
            watermark_row.last_modified_at.isoformat()
            if watermark_row.last_modified_at
            else None
        ),
        "awaitingApproval": False,
    }
    if push_summary is not None:
        summary.update(push_summary)
        summary["awaitingApproval"] = False
    if left_out_error:
        summary["cashSalesError"] = left_out_error
        service.log(job, left_out_error)
    if left_out:
        summary["cashSales"] = left_out
        service.log(
            job,
            f"{left_out} cash sale(s) since {source.from_date} carry their own payment; "
            f"that money is not in this feed.",
        )
    service.log(
        job,
        f"Staged {total_staged} document(s), {total_failed} failed."
        + (
            f" Pushed {pushed_count} record(s) automatically (the task is active)."
            if push_summary is not None
            else (PAUSED_NOTE if no_review else APPROVAL_NOTE)
        )
        + (
            f" Budget reached after page {pages_done}; continues on the next tick."
            if truncated
            else ""
        ),
    )
    # A delete intent is JUST AS MUCH a batch awaiting review as an upsert -
    # change-only staging (D2) means a steady-state reconcile's OWN
    # ``total_staged`` (upserts) is routinely 0 while it still parks a
    # delete intent, so that count alone would wrongly close the job.
    # A task paused meanwhile has no review gate either (as on the plain path).
    holds_for_review = (
        (total_staged + delete_staged) > 0 and push_summary is None and not no_review
    )
    service.finish(
        job,
        status=JOB_NEEDS_REVIEW if holds_for_review else JOB_DONE,
        result=summary,
    )
    db.commit()


def _stage_deletes(
    db: Session,
    job: BackgroundJob,
    delete_refs: List[str],
    *,
    tenant_id: str,
    company_id: str,
    entity_type: str,
    current_refs: List[str],
) -> int:
    """Stage a reconcile's delete intents (plan 22 §2.5/§2.6, AC-22-16/21) -
    ONE ``AcStagedRecord`` per ref, ``op='delete'``, no canonical payload (a
    delete carries nothing to map).

    Two safety passes run BEFORE any new intent is staged (S3 review):

    * **BLOCKER 1 - stale-intent discard.** Any existing STAGED delete intent
      whose ref reappeared in THIS extract (``current_refs``) is cancelled
      first - a delete intent must not outlive the evidence that produced it.
      Runs on every call, including a draft/paused task whose push is gated,
      so a stale intent never survives to fire once the task is activated.
    * **S6 - no duplicate intents.** A ref that already carries a non-terminal
      delete intent (STAGED or STAGED_FAILED) is skipped - a reconcile that
      runs again before the first intent resolves must not pile up a second
      row for the same ref.

    **B2 (plan 22 S4 review, option (a)) - a SHARED entity is never deleted by
    ONE company's reconcile.** ``sales_agent`` rows are shared across
    companies in Sorento (``mapping.UNQUALIFIED_REF_ENTITIES`` - the ref
    itself carries no company qualifier), so a ref missing from THIS
    company's extract is not proof the agent is gone globally; another
    company may still use it. Staging (and eventually auto-pushing) a delete
    here would let one company silently retire a row a sibling depends on.
    So for those entities NO delete intent is staged at all - only this
    company's local ``ac_row_hash`` row for the missing ref is dropped, so
    local state stays honest about what THIS company's extract currently
    contains and a later re-appearance stages as a fresh add (never a
    phantom update). Retiring a shared agent is an operator action taken
    directly against Sorento, out of band - see ``canonical/masters.py``'s
    ``CanonicalSalesAgent`` docstring and plan 22 Appendix A6 item 6.

    **sprint-5/02 S3 (AC-02-13) - a DOCUMENT is no longer exempt.** Plan-22 S5
    exempted documents for the same reason as a shared entity: a header's
    ``fromDate`` floor made its known population look like a WINDOW rather
    than a standing set, so a missing header looked indistinguishable from
    one that simply aged out. That reasoning does not hold up - ``fromDate``
    is a PERMANENT scope boundary (never moved after go-live) and AutoCount
    dates do not travel backwards, so a header once inside the window stays
    inside it forever; its disappearance from a later extract IS genuine
    evidence of deletion (``sql_source.source.SqlDbSource.fetch_changes``
    mirrors this reversal - it no longer excludes documents from computing
    ``delete_refs`` either). A document therefore now stages an ordinary
    delete intent exactly like a master. The one header that can leave the
    extract while AutoCount still has it - a bill below the floor read only
    while AR listed it open - is re-read by key before this is called
    (``SqlDbSource.refs_at_source``) and never reaches ``delete_refs``. Cancel-at-source (as opposed to a
    header genuinely vanishing from the extract) still arrives as an
    ordinary STATUS UPDATE via the header's own ``status`` mapping - nothing
    about that path changes.

    N7: a SINGLE commit for the whole batch (mirrors the auto-push upsert
    path) rather than one per row - the caller commits again immediately
    after this returns, so a per-row commit here bought nothing but extra
    round trips.
    """
    staged_repo = StagedRecordRepository(db)
    staged_repo.discard_stale_deletes(tenant_id, company_id, entity_type, current_refs)

    if entity_type in NO_DELETION_ENTITY_TYPES:
        # The push never takes a delete of such an entity (the CRM has no door
        # for it), so a stored one would wait for good and a re-push would
        # never be done. One that an earlier read stored is closed as well.
        staged_repo.discard_stale_deletes(tenant_id, company_id, entity_type, delete_refs)
        db.commit()
        return 0

    if entity_type in UNQUALIFIED_REF_ENTITIES:
        if delete_refs:
            dropped = RowHashRepository(db).delete_many(
                tenant_id, company_id, entity_type, delete_refs
            )
            logger.info(
                "autocount reconcile: %s is a shared entity - dropped %d local "
                "hash row(s) for missing ref(s) instead of staging deletes (%s).",
                entity_type, dropped, ", ".join(delete_refs),
            )
        db.commit()
        return 0

    count = 0
    if delete_refs:
        # The watermark row before the hashes, as everywhere (SS-REPUSH-ALL).
        watermarks = WatermarkRepository(db)
        watermarks.lock(watermarks.get_or_create(tenant_id, company_id, entity_type))
        closed = staged_repo.discard_waiting_upserts(tenant_id, company_id, entity_type, delete_refs)
        # Never taken by the CRM: if the record comes back unchanged it must be staged again.
        RowHashRepository(db).invalidate_refs(
            tenant_id, company_id, entity_type, closed, stamp="not accepted"
        )
        skip = staged_repo.pending_delete_refs(
            tenant_id, company_id, entity_type, delete_refs
        )
        for ref in delete_refs:
            if ref in skip:
                continue
            if _aborted(db, job.id):
                break
            staged_repo.add(
                AcStagedRecord(
                    tenant_id=tenant_id,
                    company_id=company_id,
                    entity_type=entity_type,
                    job_id=job.id,
                    source_ref=ref,
                    doc_no=None,
                    source_last_modified=None,
                    raw_json=None,
                    canonical_json=None,
                    status=STAGED,
                    op=STAGED_OP_DELETE,
                )
            )
            # plan 62 D8 / C.d: a deleted PO or SPO has no link rows
            refresh_links(db, tenant_id, company_id, entity_type, ref, deleted=True)
            count += 1
    db.commit()
    return count


FAST_LINE_CHECK_SLACK_SECONDS = 15


def fast_line_check_due(last_checked_at: Optional[datetime], *, now: datetime) -> bool:
    """SS-SO-FAST-QUEUE - whether the FAST line check may run again: never
    run, the gate is off (0), or at least the configured interval ago."""
    interval = settings.autocount_fingerprint_fast_min_interval_seconds
    if not interval or last_checked_at is None:
        return True
    if last_checked_at.tzinfo is None:
        last_checked_at = last_checked_at.replace(tzinfo=timezone.utc)
    # Review: one sweep tick (15 s) of slack, so a 1-minute task whose runs
    # start a few seconds early (queue wait / header time vary) never skips
    # every other line check.
    return (now - last_checked_at) >= timedelta(
        seconds=max(0, interval - FAST_LINE_CHECK_SLACK_SECONDS)
    )


def _heartbeat(service: JobService, job_id: str) -> bool:
    """Best-effort liveness stamp (fix/job-lease-orphan-sweep): before and
    after every page, before extraction and before the push on the non-paged
    path, and per push chunk (through the sink callback) - always in the job
    service's OWN short transaction, never this run's session. A failure to
    heartbeat is logged and must NEVER fail the run. Returns ``True`` when a
    RUNNING row was stamped; ``False`` (0 rows) is a FENCE the caller checks
    with ``_lease_lost`` - the job may have been swept or aborted under us."""
    try:
        return service.heartbeat(job_id)
    except Exception:  # noqa: BLE001 - liveness is advisory, the run is not
        logger.warning("autocount sync: heartbeat for job %s failed", job_id, exc_info=True)
        return True


def _lease_status(service: JobService, job_id: str) -> Optional[str]:
    """Heartbeat fence (S5). Beats; ``None`` while the job is still ours. A
    beat that stamped ZERO rows means either the row is locked (Postgres
    ``SKIP LOCKED``, still RUNNING - ``None`` too) or the job is no longer
    RUNNING: then the FRESH status is returned so the caller can tell an
    operator ABORT (the existing ``_abort`` bookkeeping records the run as
    ABORTED, never touching the job) from a job failed elsewhere (an orphan
    sweep - stop cleanly, write nothing, the terminal status stands)."""
    if _heartbeat(service, job_id):
        return None
    status = service.fresh_status(job_id)
    # The fence is the sweep's own verdict (``failed``) or an operator abort.
    # RUNNING = ``SKIP LOCKED``; PENDING (a push driven before its claim),
    # DONE (a push re-driven under a finished job - the round-6b suite does
    # exactly that) or an unknown id are never a reason to stop.
    return status if status in (JOB_FAILED, JOB_ABORTED) else None


def extract_is_complete(result: FetchResult) -> bool:
    """plan 13 (D8, AC-13-13) - whether a full-extract fetch's walk is
    VERIFIED complete, shared with ``_run_pull_snapshot``'s own
    ``complete`` computation (`sync.py`, MUST-FIX 2/AC-10-24) so the two
    can never drift: a bare-array endpoint (``ENVELOPE_LIST``) has no
    total to compare against by design - unconditionally complete; a
    PAGED endpoint whose scanned row count does not match the vendor's
    own reported total (including one that omitted/nulled it entirely,
    ``reported_total is None``) is UNVERIFIED. A verified main walk is
    not enough on its own - every configured lookup must ALSO have
    verified (a truncated lookup silently turns matches into misses).

    PUBLIC (review round 2 B2 fix - no leading underscore): used ONLY by
    ``_run_pull_snapshot`` below, on its OWN strict, unconditional rule -
    a snapshot build always knows exactly which source produced its
    result. The ONGOING push run (``run_autocount_sync`` above) does NOT
    call this: see ``_push_walk_is_complete``'s own docstring for why
    applying this exact rule to every source there was the B1 regression.

    round-2 review fix (F3) - delegates to ``sources.walk_is_verified``,
    the ONE neutral rule ``HttpApiSource.fetch_changes``'s own local
    ``walk_verified`` computation and ``_unverified_endpoint_names`` below
    both call too, so all three can never drift apart again.
    """
    rows_scanned = (
        result.rows_scanned if result.rows_scanned is not None else len(result.records)
    )
    return walk_is_verified(
        envelope_kind=result.envelope_kind,
        reported_total=result.reported_total,
        rows_scanned=rows_scanned,
        lookup_verification=result.lookup_verification,
    )


PAUSED_NOTE = " Not pushed: the task was stopped meanwhile. They go once it is active again."
APPROVAL_NOTE = " Awaiting approval - nothing has been pushed."


def _has_no_review(config) -> bool:
    """Whether what a run of this task stores goes out without an approval.
    Asked when the run BEGINS: a pause meanwhile must not park its rows behind
    an approval nobody gives (SS-REPUSH-ALL)."""
    return (
        config.source_impl in (SOURCE_IMPL_SQL_DB, SOURCE_IMPL_AUTOCOUNT_HTTP)
        and config.etl_status in (ETL_STATUS_ACTIVE, ETL_STATUS_PAUSED)
    )


def _same_repush(db: Session, watermark_row, run_token: Optional[str]) -> bool:
    """Whether the stored re-push is still the one this run began under. Leaves
    the row locked (``WatermarkRepository.lock``). Never for a task switched to
    pull meanwhile: that switch cleared the hashes, and nothing is pushed."""
    WatermarkRepository(db).lock(watermark_row)
    if repush_progress.token(watermark_row.cursor_json) != run_token:
        return False
    mode = db.query(AcEntityConfig.delivery_mode).filter(
        AcEntityConfig.tenant_id == watermark_row.tenant_id,
        AcEntityConfig.company_id == watermark_row.company_id,
        AcEntityConfig.entity_type == watermark_row.entity_type,
    ).scalar()
    return mode != DELIVERY_MODE_PULL


def _finish_repush(
    db: Session, watermark_row, *, tenant_id: str, company_id: str, entity_type: str
) -> None:
    """Write the re-push's done time when its read is complete and nothing
    waits any more. Counts only while a re-push is sending, or while a finished
    one still says "refused"; the caller commits."""
    WatermarkRepository(db).lock(watermark_row)
    cursor = watermark_row.cursor_json
    finished = repush_progress.finished_at(cursor)
    if not repush_progress.is_sending(cursor) and not (
        finished and repush_progress.state_of(cursor)["refused"]
    ):
        return
    staged = StagedRecordRepository(db)
    if staged.count_pending_for_entity(
        tenant_id, company_id, entity_type, job_type=AUTOCOUNT_SYNC
    ):
        return
    now = datetime.now(timezone.utc)
    refused = staged.count_refused_since(
        tenant_id, company_id, entity_type,
        since=repush_progress.started_at(cursor) or now, until=finished,
    )
    if finished:
        watermark_row.cursor_json = repush_progress.recount(cursor, refused=refused)
    else:
        watermark_row.cursor_json = repush_progress.mark_done(cursor, refused=refused, now=now)


def _push_walk_is_complete(result: FetchResult) -> bool:
    """plan 13 (D8, AC-13-13) review round 2 B1 FIX. Unlike
    ``extract_is_complete`` above (which ``_run_pull_snapshot`` keeps
    using UNCHANGED - a snapshot build always knows which one source
    produced its result), the ONGOING sync push path must not DERIVE
    completeness for a source that never claims to report it at all:
    only ``HttpApiSource`` sets the declared ``FetchResult.walk_verified``
    field (``True``/``False``, the SAME envelope/reported-total/lookup
    rule, computed locally in `http_source/source.py`); every other
    source (the SQL path, the vendor GRN API source, which sets
    ``reported_total`` for an unrelated, non-paged reason) leaves it at
    its ``None`` default = "this source has no walk-completeness concept
    at all" = treated as complete, the exact pre-plan-13 behaviour.

    The regression this replaces: applying ``extract_is_complete``'s own
    envelope/reported-total rule UNCONDITIONALLY to every source's result
    (rather than gating it on the source having declared one) made every
    no-watermark ``sql_db`` run - and the vendor GRN API source - read as
    permanently UNVERIFIED (``reported_total``/``envelope_kind`` genuinely
    absent for those sources), which suppressed every delete and stamped
    every run ``truncated = True`` regardless of entity or source.
    """
    return result.walk_verified is not False


def _unverified_endpoint_names(result: FetchResult) -> List[str]:
    """plan 13 (AC-13-13, S6 fix) - human names for the ONE push-run
    activity note written when a genuine delete was withheld: the main
    walk (by the same envelope/reported-total rule as ``extract_is_
    complete``, since a push run's own ``FetchResult`` may come from a
    source - the vendor GRN API - that never set ``walk_verified`` at
    all) and/or any lookup alias that did not verify. Deliberately never
    says "could not be verified" or starts with "pull snapshot" (the
    plan-10 guard, `test_s10_s3_review1_lookup_complete.py`, pins that
    exact phrasing to the SNAPSHOT build's own note only).

    round-2 review fix (F3) - the main-walk half delegates to
    ``sources.main_walk_is_verified`` and the lookup half to
    ``sources.unverified_lookup_items``, the SAME neutral rule
    ``extract_is_complete`` and ``HttpApiSource.fetch_changes`` both call,
    so the three can never drift apart."""
    names: List[str] = []
    rows_scanned = (
        result.rows_scanned if result.rows_scanned is not None else len(result.records)
    )
    if not main_walk_is_verified(result.envelope_kind, result.reported_total, rows_scanned):
        reported = result.reported_total if result.reported_total is not None else "unknown"
        names.append(f"the main walk (scanned {rows_scanned} of reported {reported})")
    for alias, v in unverified_lookup_items(result.lookup_verification):
        reported = v.reported_total if v.reported_total is not None else "unknown"
        names.append(f"'{alias}' (scanned {v.rows_scanned} of reported {reported})")
    return names


def _fail(
    db: Session,
    service: JobService,
    job: BackgroundJob,
    run: AcSyncRun,
    watermark_row,
    message: str,
    started: float,
    *,
    truncated: bool = False,
    config=None,
    error_code: Optional[str] = None,
) -> None:
    """Run failed: watermark HOLDS, failures counted, job marked failed."""
    WatermarkRepository(db).lock(watermark_row)  # before the task's own row
    run.outcome = RUN_FAILED
    run.error = message[:4000]
    run.truncated = truncated
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    watermark_row.consecutive_failures = (watermark_row.consecutive_failures or 0) + 1
    watermark_row.last_error = message[:4000]
    if config is not None:
        # The TASK surface must show the last failure (AC-22-19) - the watermark
        # row is the delta bookkeeping, the task is what an operator looks at.
        config.last_run_at = datetime.now(timezone.utc)
        config.last_run_error = message[:4000]
        config.last_run_error_code = error_code
    db.commit()
    # Same cooperative-abort rule as ``_abort``: an operator's committed
    # ``JOB_ABORTED`` MUST stand. An abort landing while a fetch was in flight
    # (the fetch then errors, because the abort raced a real fault) would
    # otherwise be overwritten with ``failed`` here, erasing the fact that a
    # human stopped this. The run's own bookkeeping above is kept either way -
    # the fetch genuinely did fail, and that is why the run stopped.
    if _aborted(db, job.id):
        logger.info("autocount sync failed after an abort was committed; abort stands.")
        return
    service.finish(job, status=JOB_FAILED, error=message)


def _abort(db: Session, service: JobService, run: AcSyncRun, started: float) -> None:
    """Aborted: record the outcome but NEVER touch the job's status - the
    operator's ``JOB_ABORTED`` already stands, and overwriting it (even with
    ``failed``) would erase the fact that a human stopped this.

    Known, accepted: documents staged before the abort landed stay on the
    aborted job and are never approvable. That is deliberate - the watermark
    HELD, so the next run re-reads the same window and re-stages them under a
    fresh job. The cost is a little duplicate staging; the alternative (letting
    a partial batch be approved) would push a half-read window as if it were
    complete.
    """
    run.outcome = RUN_ABORTED
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    db.commit()
    logger.info("autocount sync aborted; watermark held.")


# ── pull snapshot build job (sprint-5/10 §2.4, AC-10-20..26/46/62/63) ────────
# The registered ``background_jobs.type`` for a human-invoked pull build.
AUTOCOUNT_PULL_SNAPSHOT = "autocount_pull_snapshot"

# sprint-5/10 review round 1 MUST-FIX 1 (AC-10-26) - beat once per source
# page (threaded into ``HttpApiSource`` itself) AND every N delivered rows
# inserted, so a slow book's insert phase (thousands of rows, no network
# calls at all) still beats often enough that the orphan sweep's
# ``background_job_orphan_after_minutes`` window is never crossed by
# in-process work alone.
ROW_INSERT_HEARTBEAT_INTERVAL = 200


class _BuildAbandoned(Exception):
    """Internal signal ONLY (MUST-FIX 1) - this build's own snapshot was
    found non-``building`` mid-build (the orphan sweep's
    ``BUILD_ABANDONED``, or anything else that moved it to a terminal
    state). Caught inside ``_run_pull_snapshot`` itself: the handler must
    stop cleanly - no further row inserts, no re-stamp of an already-
    terminal snapshot (that would itself raise
    ``SnapshotNotBuildingError``), the JOB ends FAILED with a clear
    message."""


# review round 2 (item 1, AC-10-64/88) - the FULL pinned failed-status code
# ladder as ONE named tuple, so the classifier below, the orphan-sweep hook
# (``bootstrap.on_job_orphaned``) and the gateway's own pinned exhaustive-set
# test (``test_s10_s4_gateway_errors_and_audit.py``) all read the SAME set -
# never hand-typed literals that can silently drift apart. ``BUILD_ABANDONED``
# (AC-10-88) is a genuine FIFTH code, deliberately never folded onto
# ``SOURCE_PAGE_FAILED`` - that would misreport an orphan-reclaimed build as
# a source fault when nothing about the source ever failed.
ERROR_CODE_SOURCE_PAGE_FAILED = "SOURCE_PAGE_FAILED"
ERROR_CODE_ENRICH_FAILED = "ENRICH_FAILED"
ERROR_CODE_ROW_LIMIT = "ROW_LIMIT"
ERROR_CODE_EMPTY_EXTRACT = "EMPTY_EXTRACT"
ERROR_CODE_BUILD_ABANDONED = "BUILD_ABANDONED"
# sprint-5/10 review round 4 (SF-3) - a `combine` drop rule that raises at
# RUNTIME during a pull build (AC-10-79's "a drop formula that raises is a
# named task error, not a silent keep") is a genuine EXTRACTION failure, the
# SAME category as `SOURCE_PAGE_FAILED` - never folded onto it, because an
# operator debugging "why did this build fail" needs to land on the combine
# rule, not go looking at the source connection first.
ERROR_CODE_COMBINE_RULE_FAILED = "COMBINE_RULE_FAILED"

PULL_SNAPSHOT_FAILED_CODES: Tuple[str, ...] = (
    ERROR_CODE_SOURCE_PAGE_FAILED,
    ERROR_CODE_EMPTY_EXTRACT,
    ERROR_CODE_ENRICH_FAILED,
    ERROR_CODE_ROW_LIMIT,
    ERROR_CODE_BUILD_ABANDONED,
    ERROR_CODE_COMBINE_RULE_FAILED,
)


def _classify_http_source_error(exc: HttpSourceError) -> str:
    """The pinned gateway error-code ladder (AC-10-22/64): ``ROW_LIMIT`` by
    its own code regardless of phase, ``ENRICH_FAILED`` for a lookup
    endpoint fault (``_apply_lookups`` re-wraps with ``phase='enrich'``,
    ``http_source/source.py``), ``SOURCE_PAGE_FAILED`` for everything else
    on the main path. Every branch returns a member of
    ``PULL_SNAPSHOT_FAILED_CODES``."""
    if exc.code == "row_limit":
        return ERROR_CODE_ROW_LIMIT
    if getattr(exc, "phase", None) == "enrich":
        return ERROR_CODE_ENRICH_FAILED
    return ERROR_CODE_SOURCE_PAGE_FAILED


def _excluded_row_entry(
    mapped: "MappedDocument", *, combine: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """One ``excludedRows[]`` entry. A task with NO combine step keeps the
    ORIGINAL shape (AC-10-62): ``{source_ref, code, reason, message}`` -
    ``source_ref``/``code`` are read off the FIRST field error's own
    ``doc_key``/the document's ``doc_no``, both resolve even when the
    failure is a header field OTHER than identity, since identity is mapped
    before every other field (``mapping.map_document``).

    sprint-5/10 S5b review round 5 (S2) - a COMBINE-carrying task's mapping
    failure instead gets the SAME ``{<groupBy cols>, measure, reason,
    message}`` shape the combine engine's own require-stage exclusions use
    (``excluded_row_for_mapping_failure``, AC-10-77), read off ``mapped.raw``
    (the post-combine row a combine-carrying task's mapping stage always
    sees) - ONE shape per combine-carrying task, never a mix of the two.
    """
    message = "; ".join(error.message() for error in mapped.errors)
    if combine:
        return excluded_row_for_mapping_failure(mapped.raw, combine, message)
    source_ref = ""
    if mapped.errors:
        source_ref = mapped.errors[0].doc_key or ""
    return {
        "source_ref": source_ref,
        "code": mapped.doc_no,
        "reason": "mapping_failed",
        "message": message,
    }


def _product_price_counters(
    records: List["SourceRecord"], mapping_rows: List[Any]
) -> Dict[str, int]:
    """Product-only header counters (AC-10-63), computed generically - never
    a hardcoded ``BaseUOMPrice`` - by finding the mapping row that actually
    feeds ``list_price`` and reading ITS source column off every raw record
    (post-lookup, pre-mapping): ``zeroListPriceCount`` counts a delivered
    zero (post-clamp, so every clamped negative counts here too, R5/AC-10-59);
    ``negativeListPriceCount`` counts only the SOURCE values that were
    negative; ``enrichMissCount`` counts rows whose alias key never landed on
    the row at all (an enrich miss, AC-10-02 - distinct from a present but
    non-numeric value, which contributes to neither bucket)."""
    price_row = next(
        (
            row
            for row in mapping_rows
            if row.scope == SCOPE_HEADER
            and row.canonical_field == "list_price"
            and row.is_enabled
        ),
        None,
    )
    zero = negative = missing = 0
    if price_row is not None:
        for record in records:
            raw_value = record.raw.get(price_row.source_path)
            if raw_value is None:
                missing += 1
                continue
            try:
                number = Decimal(str(raw_value).strip())
            except (InvalidOperation, ValueError):
                # Non-numeric and present - a per-record mapping failure will
                # exclude this row separately; never miscounted as a price
                # bucket here.
                continue
            if number < 0:
                negative += 1
                zero += 1
            elif number == 0:
                zero += 1
    return {
        "zeroListPriceCount": zero,
        "negativeListPriceCount": negative,
        "enrichMissCount": missing,
    }


def _run_pull_snapshot(db: Session, job: BackgroundJob) -> None:
    """The ``autocount_pull_snapshot`` job handler (AC-10-20/21).

    Mirrors ``run_autocount_sync``'s own ``_fail`` pattern: every extraction
    fault is isolated INTERNALLY (the snapshot is stamped ``failed`` with its
    own ``error_code``) so ``PullService.request_build`` never raises for a
    failed build - it raises only for the two pre-flight guards
    (AC-10-26). Reuses the SAME source registry factory and mapping engine
    the push path uses, with ``mode=reconcile``/``persist_hashes=False``: a
    pull writes NO ``ac_staged_record``, NO ``ac_row_hash`` and advances NO
    watermark (AC-10-21) - it is a full snapshot every time.
    """
    service = JobService(db)
    payload = dict(job.payload_json or {})
    tenant_id = job.tenant_id
    company_id = str(payload.get("companyId") or "")
    entity_type = str(payload.get("entityType") or "")
    snapshot_id = str(payload.get("snapshotId") or "")
    started = time.monotonic()
    trace_id = trace_id_for_job(job.id)

    from .repositories import PullSnapshotRepository
    from .services.pull_service import (
        AUTOCOUNT_PULL_SNAPSHOT_TTL_HOURS,
        SnapshotService,
        compute_content_hash,
    )

    snap_repo = PullSnapshotRepository(db)
    snapshot_service = SnapshotService(db)
    snapshot = snap_repo.get(tenant_id, snapshot_id)
    company = CompanyRepository(db).get(tenant_id, company_id)
    # plan 16 - a delivery_orders / goods_receive_notes snapshot reads that doc
    # feed's own vendor door; it has no ``ac_entity_config`` row (never consulted).
    is_doc_feed_snapshot = entity_type in DOC_FEED_DOCUMENT_KEYS
    config = (
        None
        if is_doc_feed_snapshot
        else EntityConfigRepository(db).get(tenant_id, company_id, entity_type)
    )

    def _fail_snapshot(message: str, error_code: str) -> None:
        # review round 2 (item 1) - fail CLOSED on an un-pinned code: every
        # ``error_code`` this handler ever stamps must be a member of the
        # ONE named ladder, so a future call site can never silently drift
        # from AC-10-64's exhaustive set.
        assert error_code in PULL_SNAPSHOT_FAILED_CODES, (
            f"unpinned pull-snapshot failed-status code {error_code!r}"
        )
        if snapshot is not None:
            try:
                snapshot_service.stamp_failed(
                    tenant_id, snapshot, error=message[:4000], error_code=error_code
                )
            except Exception:  # noqa: BLE001 - the job's own failure below still lands
                logger.exception(
                    "autocount pull snapshot %s could not be stamped failed", snapshot_id
                )
        service.finish(job, status=JOB_FAILED, error=message)

    if is_doc_feed_snapshot:
        from .repositories.doc_feed_repository import DocFeedRepository

        feed_row = DocFeedRepository(db).get(tenant_id, company_id, entity_type)
        if snapshot is None or company is None or feed_row is None:
            _fail_snapshot(
                "The document feed this build was requested for no longer exists.",
                ERROR_CODE_SOURCE_PAGE_FAILED,
            )
            return
        doc_run = SyncRunRepository(db).add(
            AcSyncRun(
                tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
                job_id=job.id, mode=RUN_MODE_SNAPSHOT,
            )
        )
        db.commit()
        from .doc_feed.snapshot import build_doc_feed_snapshot

        build_doc_feed_snapshot(
            db, job, snapshot, company, feed_row,
            {key: payload.get(key) for key in ("fromDay", "toDay", "docNo")},
            run=doc_run, started=started, fail_snapshot=_fail_snapshot,
        )
        return

    if snapshot is None or company is None or config is None:
        _fail_snapshot(
            "The pull task this build was requested for no longer exists.",
            ERROR_CODE_SOURCE_PAGE_FAILED,
        )
        return

    run = SyncRunRepository(db).add(
        AcSyncRun(
            tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
            job_id=job.id, mode=RUN_MODE_SNAPSHOT,
        )
    )
    db.commit()

    from .services.company_service import CompanyService

    companies = CompanyService(db)
    ctx = SourceContext(
        db=db, tenant_id=tenant_id, company=company, entity_config=config,
        company_service=companies,
    )

    def _finish_run_failed(message: str) -> None:
        run.outcome = RUN_FAILED
        run.error = message[:4000]
        run.finished_at = datetime.now(timezone.utc)
        run.duration_ms = int((time.monotonic() - started) * 1000)
        db.commit()

    def _finish_abandoned(exc: "_BuildAbandoned") -> None:
        """MUST-FIX 1 - the snapshot is ALREADY in a terminal, non-building
        state (someone else's - the orphan sweep's - write): never re-stamp
        it (that would itself raise ``SnapshotNotBuildingError``), just close
        the RUN and the JOB cleanly with a clear message. No further row
        inserts happen - every call site below returns immediately after
        this."""
        message = str(exc)
        _finish_run_failed(message)
        service.finish(job, status=JOB_FAILED, error=message)

    def _beat_and_check(
        stage: str = "source", done: Optional[int] = None, total: Optional[int] = None
    ) -> None:
        """Liveness stamp (MUST-FIX 1, AC-10-26) fired per source page (main
        path AND every lookup, via ``HttpApiSource``'s own ``heartbeat``
        callback) and every ``ROW_INSERT_HEARTBEAT_INTERVAL`` delivered
        rows below - so a 25-30 minute Mocha build (plan Appendix A7) never
        crosses ``background_job_orphan_after_minutes`` (15) on beats alone.
        Re-reads the snapshot's OWN row FRESH (never trusts the in-memory
        ``snapshot`` object, which the orphan sweep writes to from a
        DIFFERENT session/process) and raises ``_BuildAbandoned`` the
        INSTANT it is no longer ``building`` - stopping the walk/insert loop
        immediately, before another page is requested or another row
        inserted.

        sprint-5/11 S5 (AC-11-40) - the SAME checkpoint now ALSO stamps
        progress through ``JobService.beat_progress`` - ONE UPDATE, never a
        separate heartbeat write. ``stage`` is ``"source"``/``"lookup:
        <alias>"`` from ``HttpApiSource``'s own per-page callback (this
        function's default), or ``"storing"`` from the row-insert loop
        below; ``done``/``total`` are the page number/echoed total pages
        for a source beat, or the row index/total row count for a storing
        beat - a ``None`` total (a bare-array endpoint, or a beat with no
        count of its own) leaves whatever total a previous beat already
        established untouched."""
        try:
            service.beat_progress(job.id, done=done or 0, total=total, stage=stage)
        except Exception:  # noqa: BLE001 - advisory, must never fail the run
            logger.warning(
                "autocount pull snapshot: beat_progress for job %s failed",
                job.id, exc_info=True,
            )
        _raise_if_abandoned()

    def _raise_if_abandoned() -> None:
        current = snap_repo.get(tenant_id, snapshot_id)
        if current is None or current.status != PULL_SNAPSHOT_STATUS_BUILDING:
            raise _BuildAbandoned(
                f"This build was abandoned before it finished (snapshot "
                f"{snapshot_id} is no longer building)."
            )

    def _pause_should_stop() -> bool:
        """SS-STOCK-PAGE-PAUSE-CONFIG - between the slices of a pause between
        pages: beat (liveness only - the page progress stays as the last page
        stamped it) and raise ``_BuildAbandoned`` the instant the build is no
        longer ``building``."""
        _heartbeat(service, job.id)
        _raise_if_abandoned()
        return False

    try:
        source = source_factory(config.source_impl)(
            ctx,
            entity_type=entity_type,
            vendor_entity=VENDOR_ENTITIES.get(entity_type, VENDOR_ENTITY),
            record_cap=config.record_cap,
            lookback_days=config.initial_lookback_days,
            envelope=config.envelope,
            initial_load=config.initial_load,
            identifier_key=VENDOR_IDENTIFIER_KEYS.get(entity_type, "DocNo"),
            last_modified_path=VENDOR_LAST_MODIFIED_PATHS.get(entity_type, "LastModified"),
            mode=RUN_MODE_RECONCILE,
            persist_hashes=False,
            # MUST-FIX 1 - swallowed harmlessly by the sql_db factory
            # (``**_extra``); ``HttpApiSource`` fires it after every page,
            # main path AND every lookup.
            heartbeat=_beat_and_check,
            should_stop=_pause_should_stop,
        )
    except Exception as exc:  # noqa: BLE001 - a setup fault, reported cleanly
        logger.exception("autocount pull snapshot setup failed for job %s", job.id)
        _finish_run_failed(failure_text("Setup failed", exc))
        _fail_snapshot(failure_text("Setup failed", exc), ERROR_CODE_SOURCE_PAGE_FAILED)
        return

    try:
        result: FetchResult = source.fetch_changes(Watermark())
    except _BuildAbandoned as exc:
        record_client_calls(
            db, source, tenant_id=tenant_id, trace_id=trace_id,
            external_ref=company.database_name,
        )
        _finish_abandoned(exc)
        return
    except CombineDropError as exc:
        # review round 4 (SF-3) - a named build failure, distinct from a
        # source/enrich fault: the message already names the failing rule
        # (``CombineDropError.__init__``), so this never needs to re-derive
        # it from ``exc.index``/``exc.rule_name``.
        record_client_calls(
            db, source, tenant_id=tenant_id, trace_id=trace_id,
            external_ref=company.database_name,
        )
        _finish_run_failed(str(exc))
        _fail_snapshot(str(exc), ERROR_CODE_COMBINE_RULE_FAILED)
        return
    except HttpSourceError as exc:
        record_client_calls(
            db, source, tenant_id=tenant_id, trace_id=trace_id,
            external_ref=company.database_name,
        )
        _finish_run_failed(exc.message)
        _fail_snapshot(exc.message, _classify_http_source_error(exc))
        return
    except Exception as exc:  # noqa: BLE001
        record_client_calls(
            db, source, tenant_id=tenant_id, trace_id=trace_id,
            external_ref=company.database_name,
        )
        logger.exception("autocount pull snapshot fetch failed for job %s", job.id)
        _finish_run_failed(failure_text("Fetch failed", exc))
        _fail_snapshot(failure_text("Fetch failed", exc), ERROR_CODE_SOURCE_PAGE_FAILED)
        return
    finally:
        source.close()

    record_client_calls(
        db, source, tenant_id=tenant_id, trace_id=trace_id,
        external_ref=company.database_name,
    )

    mapping_rows = build_mapping_rows_for_run(
        entity_type,
        companies.mapping_rows(tenant_id, company_id, entity_type),
        is_sql_db_source=config.source_impl == SOURCE_IMPL_SQL_DB,
        source_config=config.source_config,
    )
    engine = MappingEngine(
        mapping_rows,
        detail_key=None,
        entity_type=entity_type,
        profile=flat_profile(
            entity_type,
            (config.source_config or {}).get(
                "keyColumns" if config.source_impl == SOURCE_IMPL_SQL_DB else "keyFields"
            )
            or [],
        ),
        database_name=identity_scope(
            db, tenant_id, company, entity_type, config.source_config
        ),
        # Plan 32 (D6) - the DO-feed book a billing line's DO hop links under.
        link_book=billing_link_book(db, tenant_id, company, entity_type),
    )

    delivered: List[Tuple[str, Dict[str, Any]]] = []
    excluded_rows: List[Dict[str, Any]] = []
    # S2 (review round 5) - `None` for every source without a `combine`
    # step (`SqlDbSource` carries no `.combine` attribute at all), so this
    # is byte-identical for every existing entity.
    task_combine: Optional[Dict[str, Any]] = getattr(source, "combine", None)
    for record in result.records:
        mapped = engine.map_document(record.raw)
        if mapped.record is None:
            excluded_rows.append(_excluded_row_entry(mapped, combine=task_combine))
            continue
        delivered.append((mapped.record.source_ref, mapped.record.sink_payload()))

    # sprint-5/10 S5b (AC-10-42/44/65/66) - a combine-stage exclusion (a row
    # whose `require`/`computed` stage excluded it, e.g. stock's own
    # `uom_rate_unresolved`/`computed_error`) never reaches `result.records`
    # at all (`HttpApiSource.fetch_changes` drops it BEFORE any
    # `SourceRecord` is built) - merged in here so the snapshot's own
    # `excludedRows`/`excludedCount` report BOTH per-record mapping
    # failures and combine-stage exclusions, never just the former.
    # `None` for every task with no `combine` step configured (every
    # existing entity today) - byte-identical to before this change.
    if result.combine_metadata:
        excluded_rows = excluded_rows + list(result.combine_metadata.get("excludedRows") or [])

    record_count = len(delivered)

    #     !!  ZERO-ROW GUARD (AC-10-46).  !!
    # A build that produced NOTHING while the most recent READY snapshot for
    # this triple carried records looks like a broken extraction, not a
    # genuine wipe - a first-ever build with zero rows is still allowed
    # (nothing to contradict it).
    previous_ready = snap_repo.latest_ready_for_triple(tenant_id, company_id, entity_type)
    if record_count == 0 and previous_ready is not None and previous_ready.record_count > 0:
        run.rows_scanned = (
            result.rows_scanned if result.rows_scanned is not None else len(result.records)
        )
        _finish_run_failed(
            "This build returned zero rows while a previous snapshot for this "
            "entity carried records - treated as a broken extraction, never a "
            "genuine wipe."
        )
        _fail_snapshot(
            "This build returned zero rows while a previous snapshot for this "
            "entity carried records.",
            ERROR_CODE_EMPTY_EXTRACT,
        )
        return

    try:
        for index, (source_ref, row_payload) in enumerate(delivered):
            # MUST-FIX 1 - a beat (+ abandonment check) every N rows, so the
            # INSERT phase (thousands of rows, zero network calls) still
            # beats regularly even after the walk itself is long done.
            # sprint-5/11 S5 - the "storing" stage, with the row-insert
            # loop's own progress (index/total rows) instead of a page.
            if index and index % ROW_INSERT_HEARTBEAT_INTERVAL == 0:
                _beat_and_check("storing", index, len(delivered))
            snapshot_service.insert_row(
                tenant_id, snapshot, index,
                company_id=company_id, source_ref=source_ref, payload=row_payload,
            )

        rows_scanned = (
            result.rows_scanned if result.rows_scanned is not None else len(result.records)
        )
        #     !!  MUST-FIX 2 (AC-10-24) - COMPLETE IS NEVER A GUESS.  !!
        # A bare-array endpoint (``ENVELOPE_LIST``) has no total to compare
        # against BY DESIGN - one request, unconditionally complete. A PAGED
        # endpoint that omitted or nulled ``TotalCount`` is UNVERIFIED, never
        # silently "complete" - the worst failure mode this plan names
        # (Sorento zeroes every stock pair absent from a fed set).
        # ``envelope_kind is None`` (a source that never reported one, e.g.
        # a future ``sql_db`` pull) is treated the SAME conservative way as
        # a paged mismatch: unverified, so ``False``.
        #
        # review round 1 follow-up (coordinator ruling 2026-09-20) - AC-10-24
        # applied honestly: the LOOKUPS are part of the extraction too, so a
        # verified main walk is not enough - a truncated lookup silently
        # turns matches into misses. No new wire key: ``complete`` alone
        # carries this (the consumer already refuses Confirm on
        # ``complete: false``); the unverified alias(es) are named in ONE
        # activity note below, never on the snapshot header/metadata_json.
        unverified_lookups = unverified_lookup_items(result.lookup_verification)
        # plan 13 (D8) - the snapshot build's OWN strict, unconditional
        # rule (review round 2 B1 fix: the push path no longer shares this
        # exact call - see ``_push_walk_is_complete``'s docstring).
        complete = extract_is_complete(result)
        content_hash = compute_content_hash([payload for _, payload in delivered])
        metadata: Dict[str, Any] = {
            "excludedRows": excluded_rows,
            "excludedCount": len(excluded_rows),
            # review round 2 (item 2, AC-10-32/A7) - the effective page size
            # the MAIN walk settled on (post any AC-10-75 halving), so both
            # headers can finally serve the key they already read.
            "sourcePageSize": getattr(source, "source_page_size", None),
            # sprint-5/11 S6 (AC-11-11) - the effective concurrency the MAIN
            # walk actually used (the configured N when it legitimately went
            # concurrent, or 1 for every AC-11-02 fallback/downgrade).
            "sourceConcurrency": getattr(source, "source_concurrency", None),
        }
        if entity_type == ENTITY_PRODUCT:
            metadata.update(_product_price_counters(result.records, mapping_rows))
        # sprint-5/10 S5b (AC-10-81, R11) - ONE declarative map, read off
        # the entity's own profile, from the combine engine's generic
        # metadata onto the agreed per-entity wire names (stock:
        # zeroPairs/negativePairs/negativePairList/fractionalPairs/
        # excludedNonzeroCount). A PRODUCT snapshot's profile carries no
        # map (`pull_metadata_map` is `None`), so this is a no-op for every
        # entity but stock today (AC-10-65's own control test).
        if result.combine_metadata:
            metadata_map = profile_for(entity_type).pull_metadata_map
            if metadata_map:
                # B1 (review round 5, AC-10-65/66) - the MERGED
                # `excluded_rows` (combine-stage exclusions AND mapping-stage
                # ones, S2's own normalised shape for the latter), never
                # `result.combine_metadata`'s own combine-stage-only list:
                # a mapping-stage exclusion of a real stock pair (e.g. a
                # negative quantity that survived combine but failed the
                # canonical model's `qty >= 0`) must count toward
                # `excludedNonzeroCount` exactly like a combine-stage one -
                # the consumer's Confirm guard reads that ONE integer, never
                # a per-stage split (AC-10-65's "both entities are reported
                # identically").
                combine_metadata_for_map = {
                    **result.combine_metadata,
                    "excludedRows": excluded_rows,
                }
                metadata.update(apply_pull_metadata_map(combine_metadata_for_map, metadata_map))

        extracted_at = datetime.now(timezone.utc)
        expires_at = extracted_at + timedelta(hours=AUTOCOUNT_PULL_SNAPSHOT_TTL_HOURS)
        snapshot_service.stamp_ready(
            tenant_id, snapshot,
            record_count=record_count, complete=complete, content_hash=content_hash,
            metadata=metadata, extracted_at=extracted_at, expires_at=expires_at,
        )
        if unverified_lookups:
            # review round 1 follow-up - ONE note, right after the commit
            # ``stamp_ready`` just made (``record_activity`` commits its own
            # session - never mid-transaction), naming every unverified
            # alias with its scanned-vs-reported counts. Never on the
            # snapshot's own wire shape (Appendix A is agreed cross-repo) -
            # this is an operator/Developer-Logs note only.
            names = ", ".join(
                f"'{alias}' (scanned {v.rows_scanned} of reported "
                f"{v.reported_total if v.reported_total is not None else 'unknown'})"
                for alias, v in unverified_lookups
            )
            record_activity(
                db, tenant_id=tenant_id, operation=f"pull snapshot {entity_type}",
                status=ACTIVITY_ERROR, trace_id=trace_id,
                external_ref=company.database_name,
                error_message=(
                    f"This snapshot is marked incomplete: the following lookup(s) "
                    f"could not be verified as fully walked - {names}."
                ),
            )
    except _BuildAbandoned as exc:
        _finish_abandoned(exc)
        return

    run.outcome = RUN_SUCCESS
    run.rows_scanned = rows_scanned
    run.added_count = record_count
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    db.commit()

    service.finish(
        job, status=JOB_DONE,
        result={"snapshotId": snapshot.id, "recordCount": record_count, "complete": complete},
    )


def register_pull_snapshot_handler() -> None:
    """Register the ``autocount_pull_snapshot`` handler - imported in the
    Celery worker path too (``app/workflow_engine/worker.py``), exactly like
    ``register_autocount_sync_handler`` (its own docstring explains why)."""
    register_job_handler(_PULL_SNAPSHOT_HANDLER_DEF)


_PULL_SNAPSHOT_HANDLER_DEF = JobHandlerDef(
    AUTOCOUNT_PULL_SNAPSHOT, _run_pull_snapshot, "AutoCount pull snapshot build",
    heartbeats=True, module_read=True,
)
register_pull_snapshot_handler()


# ── boot registration (idempotent) ────────────────────────────────────────────
# The SAME def object re-registers cleanly (the registry tolerates identity).
# ``heartbeats=True``: this handler beats at every checkpoint (page / push
# chunk), so the orphan sweep may fail a RUNNING sync whose beat went stale.
def _docs_queue_entity_types() -> Tuple[str, ...]:
    """Document entities whose INCREMENTAL rides the docs queue: every
    document the CRM waits on (orders, linked, billing, GRN) - never the AR
    outstanding snapshot or the knock-off record (whole-ledger reads, not an
    edit stream)."""
    from .canonical.documents import AR_SNAPSHOT_ENTITY_TYPES, DOCUMENT_ENTITY_TYPES
    from .canonical.grn import ENTITY_GOODS_RECEIVED_NOTE

    return tuple(
        t for t in DOCUMENT_ENTITY_TYPES if t not in AR_SNAPSHOT_ENTITY_TYPES
    ) + (ENTITY_GOODS_RECEIVED_NOTE,)


def autocount_sync_queue_for(job: BackgroundJob) -> Optional[str]:
    """SS-SO-FAST-QUEUE - the per-job route for ``autocount_sync``.

    A scheduled document INCREMENTAL the sweep marked ``fastLane`` (a task
    with a completed run and no open paged pass - seconds of work, the CRM is
    waiting on it) goes to ``settings.autocount_docs_queue``. Everything else - masters,
    product, stock_balance, AR outstanding, every reconcile (8-10 min on a
    big SO table) and every manual "Run now" (may be an initial load) -
    returns None and keeps the type's default route (``jobs``), so nothing
    long can ever sit in front of an SO incremental."""
    from app.config import settings

    queue = (settings.autocount_docs_queue or "").strip()
    if not queue:
        return None
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    if payload.get("mode") != RUN_MODE_INCREMENTAL or payload.get("fastLane") is not True:
        return None
    if payload.get("entityType") not in _docs_queue_entity_types():
        return None
    return queue


def queue_wait_ms(job: BackgroundJob) -> Optional[int]:
    """How long ``job`` sat queued before a worker claimed it (``started_at -
    created_at``), or None when either stamp is missing."""
    if job.started_at is None or job.created_at is None:
        return None
    created = job.created_at
    started = job.started_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if started.tzinfo is None:
        started = started.replace(tzinfo=timezone.utc)
    return max(0, int((started - created).total_seconds() * 1000))


_HANDLER_DEF = JobHandlerDef(
    AUTOCOUNT_SYNC, run_autocount_sync, "AutoCount sync", heartbeats=True,
    read_permission="autocount.sync.read",
    queue_for=autocount_sync_queue_for,
)


def register_autocount_sync_handler() -> None:
    """Register the ``autocount_sync`` handler.

    !!  The Celery worker boots NO FastAPI lifespan.  !!
    A worker only sees handlers whose MODULE was imported, so
    ``app/workflow_engine/worker.py`` imports this module explicitly. Omitting
    that import leaves every sync job Pending forever with NO error - the
    single nastiest footgun in this codebase.
    """
    register_job_handler(_HANDLER_DEF)


register_autocount_sync_handler()


# ── preview job (sprint-5/11 S4, AC-11-21) ───────────────────────────────────
# Registered from HERE, not imported at module level (``preview_job.py``
# would otherwise need to import this module back for its constants, which
# it does not - a plain deferred import keeps the two decoupled) so the
# EXISTING worker import of ``modules.autocount.sync`` already covers this
# handler too - the SAME footgun ``register_autocount_sync_handler``'s own
# docstring names: forgetting the import leaves every preview job Pending
# forever with no error.
from .preview_job import register_preview_job_handler  # noqa: E402

register_preview_job_handler()


# ── doc feed jobs (sprint-5/14 S3, D15) ──────────────────────────────────────
# Same footgun, same fix: registered from HERE so the existing worker import
# of ``modules.autocount.sync`` covers ``autocount_doc_feed_run`` and
# ``autocount_doc_feed_backfill`` too.
from .doc_feed.jobs import register_doc_feed_job_handlers  # noqa: E402

register_doc_feed_job_handlers()

# sprint-5/17 - the doc finder's live search job, registered here for the
# same reason as the doc feed handlers above (the worker imports this module).
from .doc_lookup.job import register_doc_lookup_job_handler  # noqa: E402

register_doc_lookup_job_handler()
