"""``run_poll`` / ``run_sweep`` / ``run_backfill``
(plan sections 3.6/3.7/3.8) - the doc-feed service layer. Repositories do
every query (AC-13-41 precedent: tenant AND company scoped); this module
owns the sequencing, retry and verdict-handling rules.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

from celery.exceptions import SoftTimeLimitExceeded
from cryptography.fernet import InvalidToken

from app.database import release_read_transactions
from app.jobs.service import JobService
from app.models.background_job import JOB_FAILED
from app.models.integration_activity import ACTIVITY_ERROR, ACTIVITY_SUCCESS

from ..activity import record_activity, record_client_calls, trace_id_for_job
from ..http_source.book import derive_book
from ..http_source import gentle
from ..http_source.client import HttpApiClient, connection_sizing
from ..http_source.source import DELETE_GUARD_MIN_ABSOLUTE, DELETE_GUARD_RATIO
from ..models import (
    BACKFILL_USER_STOPPED_CODE,
    DOC_FEED_BACKFILL_DONE,
    DOC_FEED_BACKFILL_RUNNING,
    DOC_FEED_BACKFILL_STOPPED,
    DOC_FEED_BACKFILL_STOPPING,
    DOC_FEED_MODE_OFF,
    DOC_FEED_MODE_PUSH,
    RUN_FAILED,
    RUN_SUCCESS,
    SINK_IMPL_SORENTO,
    AcCompany,
    AcDocFeed,
    AcDocFeedBackfill,
    AcDocFeedRun,
)
from ..provider import AUTH_NONE, PROVIDER_KEY, auth_mode
from ..write_back.auth import AuthConfigInvalid, read_headers as auth_read_headers
from ..repositories import CompanyRepository, ConnectionRepository
from ..scheduler import active_tenant_service_join
from ..repositories.doc_feed_repository import (
    DocFeedIssueRepository,
    DocFeedLedgerRepository,
    DocFeedRepository,
)
from ..sinks_sorento import (
    SORENTO_MAX_BATCH,
    doc_feed_contract_version,
    describe_consumer_failure,
    SorentoRateLimited,
    SorentoSink,
    sorento_sink_from_connection,
)
from ..sorento_provider import SORENTO_PROVIDER_KEY
from app.secrets import decrypt_secret

from .clock import myt_date
from .constants import (
    FEED_PROJECT_REGISTRATIONS,
    PROJNO_FEEDS,
    RUN_KIND_BACKFILL,
    backfill_floor,
    RUN_KIND_POLL,
    RUN_KIND_SWEEP,
)
from .records import (
    RawVendorRecord,
    NOT_STORED_RESEND_HOURS,
    NOT_STORED_WARNINGS,
    content_digest,
    not_stored_marker,
    dedupe_latest,
    doc_date,
    doc_key,
    doc_number,
    push_order,
    source_ref,
    vendor_modified_at,
)
from .vendor import DocFeedVendor, DocFeedVendorError
from .window import POLL_BASIS_DOC_DATE, resolve_window

MAX_BACKFILL_RATE_LIMIT_WAITS = 10

# N7 - the largest vendor document a issue row will store for re-send.
MAX_STORED_RECORD_BYTES = 64 * 1024

# DOC-FEED-WINDOW (review R3) - the re-check's content step owns `failed` /
# `created` / ...; the deletions endpoint's own `failed` / `total` get their
# own keys so the two steps never add into one counter.
_DELETE_KEY_TRANSLATE = {
    "not_found": "notFound", "failed": "deleteFailed", "total": "deleteTotal",
}

logger = logging.getLogger("foundryx.autocount")


def _sink_failure_text(exc: BaseException, sink: Any) -> str:
    """SS1 - the operator-facing account of a sink failure, never ``str(exc)``
    (a ``SorentoSinkError`` carries the raw CRM body and the URL):
    ``describe_consumer_failure`` strips URLs, redacts the API key and caps
    the length."""
    return describe_consumer_failure(exc, sink=sink)[0]


def _heartbeat(db, job_id: Optional[str]) -> None:
    """B2 - best-effort liveness stamp, called after every vendor day and
    every committed chunk (poll, sweep, backfill) so a long feed never
    passes ``background_job_orphan_after_minutes`` with no heartbeat. A
    ``None`` ``job_id`` (a direct-call test, or the eager dev seam before a
    job row exists) is a silent no-op; a failure to stamp is logged and
    never fails the run (mirrors ``autocount.sync._heartbeat``)."""
    if not job_id:
        return
    try:
        JobService(db).heartbeat(job_id)
    except Exception:  # noqa: BLE001 - liveness is advisory, the run is not
        logger.warning("doc-feed: heartbeat for job %s failed", job_id, exc_info=True)


def _job_is_dead(db, job_id: Optional[str]) -> bool:
    """B2 - ``True`` when ``job_id`` names a ``background_jobs`` row the
    orphan/undispatched sweep (or some other closer) has already marked
    ``FAILED`` out from under this run - a fence a long-running loop
    (today: backfill) checks per day so a zombie worker that is still
    physically alive stops pushing instead of racing the sweep's own
    bookkeeping to a finish. A ``None`` ``job_id`` is never dead (a
    direct-call test)."""
    if not job_id:
        return False
    return JobService(db).fresh_status(job_id) == JOB_FAILED


def book_allowed_for_feed(feed: str, book: str) -> bool:
    """Plan 72 - the project registrations feed reads only the books in
    ``AUTOCOUNT_PROJECT_REGISTRATIONS_FEED_BOOKS`` (read per call); every
    other feed is unrestricted here, as before."""
    if feed != FEED_PROJECT_REGISTRATIONS:
        return True
    from app.config import settings

    return book in settings.autocount_project_registrations_feed_books_list


# Plan 72 (contract 2.15 section 4, UAC S0-9) - the CRM's answer while its
# "AutoCount project sync" switch is OFF: nothing applied, so the feed does
# not move on.
SWITCHED_OFF_CODE = "switched_off"
CRM_SWITCHED_OFF = "CRM_SWITCHED_OFF"
CRM_SWITCHED_OFF_MESSAGE = "CRM project sync is switched off"
NEEDS_REVIEW_CODE = "needs_review"


def _verdict_code(result: Any) -> str:
    errors = getattr(result, "errors", None)
    return str(errors.get("code") or "") if isinstance(errors, dict) else ""


def is_switched_off(result: Any) -> bool:
    """The CRM ignored the record because its sync switch is OFF: `skipped`
    (contract Appendix A) or `failed` (the CRM as built) with code
    `switched_off`. Never a final answer: nothing is stored, the run holds."""
    return (getattr(result, "outcome", "") or "") in ("skipped", "failed") and (
        _verdict_code(result) == SWITCHED_OFF_CODE
    )


def _month_counts(by_month: Dict[str, Any], month: str) -> Dict[str, int]:
    """Plan 72 (UAC S0-10) - one month's counts in a registrations backfill
    summary: records read and the CRM's answers (failed / retryable only
    appear when there are any)."""
    bucket = by_month.get(month)
    if not isinstance(bucket, dict):
        bucket = {"read": 0, "created": 0, "updated": 0, "unchanged": 0,
                  "needsReview": 0, "skipped": 0}
        by_month[month] = bucket
    return bucket


def _count_month_verdict(bucket: Dict[str, int], result: Any) -> None:
    outcome = getattr(result, "outcome", "") or ""
    if outcome in ("created", "updated", "unchanged"):
        key = outcome
    elif outcome == "failed" and _verdict_code(result) == NEEDS_REVIEW_CODE:
        key = "needsReview"
    elif outcome == "skipped":
        key = "skipped"
    elif outcome == "failed":
        key = "failed"
    else:
        key = "retryable"
    bucket[key] = bucket.get(key, 0) + 1


# SS-BACKFILL-CHUNKED - the clock a backfill segment measures its time
# budget on (``autocount_doc_feed_backfill_segment_seconds``). A module-level
# name so a test swaps in a fake clock (no sleeps).
_segment_clock = time.monotonic

def segment_continues(backfill_row: AcDocFeedBackfill) -> bool:
    """True when a backfill segment ended on its time budget and the next
    segment should be queued (the row is still running with days left)."""
    return (
        backfill_row.status == DOC_FEED_BACKFILL_RUNNING
        and backfill_row.next_day <= backfill_row.to_day
    )


def _day_pause(seconds: float) -> None:
    """Plan 72 (contract 2.15 section 2) - the pause between two backfill days."""
    if seconds > 0:
        time.sleep(seconds)


class RunRefusal(Exception):
    """A run could not even start - ``code`` is the run row's ``errorCode``."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


@dataclass
class ResolvedVendor:
    company: AcCompany
    vendor_client: HttpApiClient
    vendor: DocFeedVendor
    book: str


@dataclass
class _Resolved:
    company: AcCompany
    vendor_client: HttpApiClient
    vendor: DocFeedVendor
    sink: SorentoSink
    book: str


def resolve_vendor(db, feed_row: AcDocFeed, *, vendor_transport=None) -> ResolvedVendor:
    """The vendor half of the run resolution (company active, connection,
    book match, ``HttpApiClient`` + ``DocFeedVendor``) - no sink, no
    contract probe. Shared by the feed run (``_resolve``) and the pull
    gateway's ``delivery_orders`` snapshot. Never a bare ``get_by_id`` on a
    stored connection id (the polymorphic-stored-id rule) - every lookup is
    tenant- AND provider-scoped."""
    tenant_id = feed_row.tenant_id
    company = CompanyRepository(db).get(tenant_id, feed_row.company_id)
    if company is None or not company.is_active:
        raise RunRefusal("COMPANY_INACTIVE", "This company is inactive.")

    conn_repo = ConnectionRepository(db)
    conn = conn_repo.get_for_provider(tenant_id, feed_row.connection_id or "", PROVIDER_KEY)
    if conn is None or auth_mode(conn.config_json or {}) != AUTH_NONE:
        raise RunRefusal(
            "NO_CONNECTION", "This feed's AutoCount connection was not found."
        )
    book = derive_book(str((conn.config_json or {}).get("baseUrl") or ""))
    if not book or book != feed_row.book:
        raise RunRefusal(
            "BOOK_MISMATCH",
            "The connection's book no longer matches this feed's stored book.",
        )
    if not book_allowed_for_feed(feed_row.feed, book):
        # Plan 72 - checked before any AutoCount call: never read a book
        # outside the feed's list (default the test book db3).
        raise RunRefusal(
            "BOOK_NOT_ALLOWED", f"This feed may not read the book '{book}'."
        )

    sizing = connection_sizing(conn.config_json or {})
    # B1 (review round 1) - the connection's OWN `baseUrl` already ends in
    # the book (plan 08 D2, e.g. `https://autocount-wrapper.example.com/api/db1`); the
    # vendor client must be built from the FULL base URL, exactly like
    # `HttpApiSource.__init__` (`http_source/source.py:302-318`) - dropping
    # the path down to scheme+host (the former `_host_root`) sent every GET
    # to the bare host and 404d on every real vendor read.
    try:
        read_auth = auth_read_headers(conn)
    except AuthConfigInvalid:
        raise RunRefusal(
            "AUTH_CONFIG_INVALID", "The API key settings of this feed's connection are not valid."
        ) from None
    vendor_client = HttpApiClient(
        str((conn.config_json or {}).get("baseUrl") or ""),
        transport=vendor_transport, timeout_seconds=sizing.request_timeout_seconds,
        auth_headers=read_auth,
        # AUTOCOUNT-LOAD-STRATEGY - the same one-request-per-server turn and
        # safety stop as every other read through this connection.
        server_policy=gentle.server_policy(conn.config_json or {}),
        tenant_id=tenant_id,
    )
    # AUTOCOUNT-LOAD-STRATEGY s6 - the feed's own pause, when set, in place
    # of the connection's.
    vendor = DocFeedVendor(vendor_client, pacing=gentle.with_own_pause(
        gentle.gentle_settings(conn.config_json or {}),
        (feed_row.window_config or {}).get("pagePauseSeconds"),
    ))
    if feed_row.feed in PROJNO_FEEDS:
        # Plan 72 (contract 2.15 section 1, UAC S0-1) - every registration
        # read is one `ac_api_call_log` row, as the #2648 reads are.
        from ..write_back import call_log as cl

        vendor.attach_call_log(cl.CallLog(db.get_bind(), cl.CallContext(
            tenant_id=tenant_id, company_id=company.id, actor=cl.ACTOR_RUNNER,
            doc_type=feed_row.feed,
        )))
    return ResolvedVendor(
        company=company, vendor_client=vendor_client, vendor=vendor, book=book,
    )


def _resolve(
    db, feed_row: AcDocFeed, *, vendor_transport=None, sink_transport=None
) -> _Resolved:
    """Plan section 3.6 step 1 - resolve every dependency or refuse loudly:
    the vendor half (``resolve_vendor``) then the sink + contract gate."""
    tenant_id = feed_row.tenant_id
    resolved = resolve_vendor(db, feed_row, vendor_transport=vendor_transport)
    company, book = resolved.company, resolved.book
    conn_repo = ConnectionRepository(db)

    try:
        return _resolve_sink_half(
            db, feed_row, company, book, resolved, conn_repo, tenant_id, sink_transport
        )
    except BaseException:
        resolved.vendor_client.close()
        raise


def _resolve_sink_half(
    db, feed_row, company, book, resolved, conn_repo, tenant_id, sink_transport
) -> _Resolved:
    if (
        company.sink_impl != SINK_IMPL_SORENTO
        or not company.sink_connection_id
        or not (company.sorento_company_code or "").strip()
    ):
        raise RunRefusal(
            "SINK_NOT_READY", "This company has no ready Sorento push target."
        )
    sink_conn = conn_repo.get_for_provider(
        tenant_id, company.sink_connection_id, SORENTO_PROVIDER_KEY
    )
    if sink_conn is None:
        raise RunRefusal(
            "SINK_NOT_READY", "The company's Sorento connection was not found."
        )
    try:
        credentials = (
            decrypt_secret(sink_conn.credentials_json) if sink_conn.credentials_json else {}
        )
    except InvalidToken:
        raise RunRefusal(
            "SINK_NOT_READY",
            "The Sorento connection's stored credentials could not be decrypted.",
        )

    sink = sorento_sink_from_connection(
        sink_conn.config_json or {}, credentials, entity_type=feed_row.feed,
        company_code=company.sorento_company_code, transport=sink_transport, book=book,
    )
    if feed_row.feed in PROJNO_FEEDS:
        # Plan 72 (UAC S0-4) - registrations go out 1,000 a push (the CRM's
        # MAX_BATCH), so a day of 1,001 records is exactly two pushes.
        sink.batch_size = SORENTO_MAX_BATCH

    # CONTRACT_GATE - checked again at the START of every run (D4/3.5, S1
    # review round 1): an unreachable or malformed probe now FAILS CLOSED,
    # never advisory - "never guess a contract we cannot see" applies at run
    # time exactly as it does at config time (`CompanyService.
    # doc_feed_gate_error`). Probed through the SAME `sink` (and so the SAME
    # `sink_transport`) the push itself will use - there is no second,
    # un-injectable sink instance for a test's stubbed CRM to accidentally
    # bypass; a test that wants to simulate a genuine low/old contract still
    # reaches this exact call by routing `/api/v1/external/contract`
    # through its own `sink_transport` (or by monkeypatching
    # `SorentoSink.fetch_contract_detail` at the class level, unaffected
    # either way).
    try:
        contract = sink.fetch_contract_detail()
    except Exception:  # noqa: BLE001 - the probe itself, unprovable = refused
        contract = None
    if contract is None:
        raise RunRefusal(
            "CONTRACT_GATE",
            "The consumer's contract could not be confirmed (unreachable or "
            "malformed response).",
        )
    supported = (
        contract.version >= doc_feed_contract_version(feed_row.feed)
        and feed_row.feed in contract.entities
    )
    if not supported:
        raise RunRefusal(
            "CONTRACT_GATE",
            f"The consumer's contract ({contract.version}) does not yet "
            f"support '{feed_row.feed}'.",
        )

    return _Resolved(
        company=company, vendor_client=resolved.vendor_client, vendor=resolved.vendor,
        sink=sink, book=book,
    )


def _new_summary() -> Dict[str, Any]:
    return {
        "created": 0, "updated": 0, "unchanged": 0, "staleIgnored": 0,
        "failed": 0, "retryable": 0, "skippedNoKey": 0, "warnings": {},
    }


def _new_run(
    db, feed_row: AcDocFeed, *, kind: str, dry_run: bool, now: datetime,
    job_id: Optional[str] = None,
) -> AcDocFeedRun:
    run = AcDocFeedRun(
        tenant_id=feed_row.tenant_id, company_id=feed_row.company_id, feed_id=feed_row.id,
        feed=feed_row.feed, kind=kind, dry_run=dry_run, job_id=job_id, started_at=now,
        summary_json=_new_summary(),
    )
    db.add(run)
    # B3 - COMMIT at creation (was only flushed): the orphan hook matches
    # open runs by `job_id` and a `finished_at IS NULL` row it can close; a
    # worker crash before the run's own first commit must not lose the row
    # entirely (the FE hook then polls a run that never existed).
    db.commit()
    return run


def _finish_failed(
    db, run: AcDocFeedRun, code: str, message: str,
    summary: Optional[Dict[str, Any]] = None,
) -> AcDocFeedRun:
    # S2 - a failed chunk/day may have left the session's transaction in a
    # PendingRollbackError state (an ON CONFLICT race, or any other DB
    # error raised mid-``on_chunk``) - roll it back FIRST so this run's own
    # failure is always recordable. `run` itself is already durable (B3
    # commits it at creation), so a rollback here only discards the
    # UNCOMMITTED work of the failed attempt, never the run row.
    db.rollback()
    # Counters committed before the failing step are kept; the rest of the attempt is rolled back.
    if summary is not None:
        run.summary_json = dict(summary)
    run.outcome = RUN_FAILED
    run.error_code = code
    run.error = message[:4000]
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
    db.commit()
    return run


def _finish_success(db, run: AcDocFeedRun, summary: Dict[str, Any]) -> AcDocFeedRun:
    run.outcome = RUN_SUCCESS
    run.summary_json = summary
    run.finished_at = datetime.now(timezone.utc)
    run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
    db.commit()
    return run


def _record_vendor_activity(db, vendor_client: HttpApiClient, run: AcDocFeedRun) -> None:
    record_client_calls(
        db, vendor_client, tenant_id=run.tenant_id,
        trace_id=trace_id_for_job(run.id), external_ref=run.company_id,
    )


def _record_push_activity(
    db, feed_row: AcDocFeed, run: AcDocFeedRun, summary: Optional[Dict[str, Any]]
) -> None:
    """AC-14-72 - counters only, never the API key or a record body."""
    clean_summary = {k: v for k, v in (summary or {}).items() if k != "warnings"}
    record_activity(
        db, tenant_id=feed_row.tenant_id,
        operation=f"doc_feed {run.kind} {feed_row.feed}",
        status=ACTIVITY_SUCCESS if run.outcome == RUN_SUCCESS else ACTIVITY_ERROR,
        trace_id=trace_id_for_job(run.id), external_ref=feed_row.company_id,
        request={"dryRun": run.dry_run, "requests": run.requests},
        response={"fetched": run.fetched_count, "summary": clean_summary},
    )


def _record_too_large(raw: Any) -> bool:
    try:
        return len(json.dumps(raw, default=str)) > MAX_STORED_RECORD_BYTES
    except (TypeError, ValueError):
        return True


def _apply_document_verdict(
    db, feed_row: AcDocFeed, book: str, record: RawVendorRecord, result: Any,
    *, dry_run: bool, run_id: str, now: datetime, summary: Dict[str, Any],
    failed_refs: Optional[List[Dict[str, Any]]] = None,
) -> None:
    raw = record.raw
    key = doc_key(raw, feed_row.feed)
    if key is None:
        return
    doc_no = doc_number(raw, feed_row.feed)
    d_date = doc_date(raw, feed_row.feed)
    modified_at = vendor_modified_at(raw)
    outcome = result.outcome or ""
    warnings = tuple(result.warnings or ())
    ledger_repo = DocFeedLedgerRepository(db)
    issue_repo = DocFeedIssueRepository(db)
    # N-2 - the (json.dumps) size check runs once per record.
    too_large_record = False if result.delivered else _record_too_large(raw)

    if result.delivered:
        stale = outcome == "unchanged" and "stale_ignored" in warnings
        # s13 FIX B - the CRM did not really store this content: save a
        # marker that only throttles the re-send, never the real digest.
        stored_digest = content_digest(raw)
        if NOT_STORED_WARNINGS.intersection(warnings):
            stored_digest = not_stored_marker(stored_digest)
        if stale:
            summary["staleIgnored"] = summary.get("staleIgnored", 0) + 1
            if not dry_run:
                ledger_repo.insert_if_absent(
                    feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key,
                    doc_no=doc_no, doc_date=d_date, source_modified_at=modified_at,
                    outcome=outcome, now=now,
                )
                # DOC-FEED-WINDOW (review R1) - the CRM has SEEN this content
                # (and kept its newer copy): record it, or every re-check
                # would push it again.
                # s13 review - the answer says the CRM holds the document, so a
                # vanished row is live again; a not-stored marker also stamps
                # this push, or its 20 h limit would count from an old push.
                ledger_repo.set_digest(
                    feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key,
                    content_digest=stored_digest,
                    pushed_at=now if stored_digest != content_digest(raw) else None,
                )
        else:
            summary[outcome] = summary.get(outcome, 0) + 1
            if not dry_run:
                # DOC-FEED-WINDOW - the CRM now holds exactly this record
                # (created / updated / unchanged), so its digest is the
                # re-check's new baseline.
                ledger_repo.upsert_delivered(
                    feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key,
                    doc_no=doc_no, doc_date=d_date, source_modified_at=modified_at,
                    outcome=outcome, now=now, content_digest=stored_digest,
                )
        if not dry_run:
            issue_repo.delete(feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key)
    elif is_switched_off(result):
        # Plan 72 (UAC S0-9) - the CRM's switch is OFF (`skipped` or, as the
        # CRM is built, `failed` + `errors.switched_off`): no ledger row, no
        # issue row; the caller holds the cursor so nothing is lost.
        summary["switchedOff"] = summary.get("switchedOff", 0) + 1
    elif outcome == "skipped":
        # Plan 72 (contract 2.15 section 4) - the CRM listed it for a person
        # (a switched-off answer never reaches here, see above): final, so
        # nothing to store or retry, and a held re-send row is dropped.
        summary["skipped"] = summary.get("skipped", 0) + 1
        if not dry_run:
            issue_repo.delete(feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key)
    elif outcome == "failed" or too_large_record:
        # N7 - an over-cap document can never be stored for a D9 re-send, so
        # it is a permanent failure with a named error (never a retryable
        # row whose record is missing).
        summary["failed"] = summary.get("failed", 0) + 1
        if _verdict_code(result) == NEEDS_REVIEW_CODE:
            summary["needsReview"] = summary.get("needsReview", 0) + 1
        # N3 (review round 1) - a permanently-failed document push is
        # surfaced in `summary.failedRefs` (the same shape `run_sweep` already uses), not only the persistent issue row: an
        # operator reading one run's summary should see WHICH DocKeys failed
        # without opening the issues list.
        too_large = too_large_record
        errors_out = dict(result.errors or {})
        if too_large:
            errors_out["record"] = (
                f"Too large to store for re-send (over {MAX_STORED_RECORD_BYTES // 1024} KB)."
            )
        if failed_refs is not None:
            failed_refs.append({"sourceRef": record.source_ref, "errors": errors_out})
        if not dry_run:
            issue_repo.upsert(
                feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key,
                kind="failed", doc_no=doc_no, doc_date=d_date,
                source_modified_at=modified_at, record_json=None if too_large else raw,
                errors_json=errors_out, warnings_json=list(warnings) or None,
                last_run_id=run_id, now=now,
            )
    else:
        # `retryable`, an unknown word, or no verdict at all - the sink
        # already downgrades every one of those to `retryable` (D9).
        summary["retryable"] = summary.get("retryable", 0) + 1
        if not dry_run:
            issue_repo.upsert(
                feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, key,
                kind="retryable", doc_no=doc_no, doc_date=d_date,
                source_modified_at=modified_at, record_json=raw,
                errors_json=result.errors, warnings_json=list(warnings) or None,
                last_run_id=run_id, now=now,
            )
    for warning in warnings:
        bucket = summary.setdefault("warnings", {})
        bucket[warning] = bucket.get(warning, 0) + 1


# ── poll (D5..D11) ────────────────────────────────────────────────────────────


def run_poll(
    db, feed_row: AcDocFeed, *, dry_run: bool, now: datetime, job_id: Optional[str] = None,
    vendor_transport: Any = None, sink_transport: Any = None,
) -> AcDocFeedRun:
    run = _new_run(db, feed_row, kind=RUN_KIND_POLL, dry_run=dry_run, now=now, job_id=job_id)
    try:
        resolved = _resolve(db, feed_row, vendor_transport=vendor_transport, sink_transport=sink_transport)
    except RunRefusal as exc:
        return _finish_failed(db, run, exc.code, exc.message)

    today = myt_date(now)
    # DOC-FEED-WINDOW - the lookback (default 1 = yesterday..today) and the
    # vendor door (default byLastModified) are per-feed settings.
    window = resolve_window(feed_row.window_config, feed_row.feed)
    lookback_from = today - timedelta(days=int(window["pollLookbackDays"]))
    if feed_row.cursor_day is None:
        start = lookback_from
    else:
        start = min(feed_row.cursor_day, lookback_from)
    end = today
    read_day = (
        resolved.vendor.day_by_doc_date
        if window["pollBasis"] == POLL_BASIS_DOC_DATE
        else resolved.vendor.day_by_last_modified
    )
    capped = (end - start).days > 30
    if capped:
        end = start + timedelta(days=30)

    all_records: List[Dict[str, Any]] = []
    requests_count = 0
    day = start
    try:
        while day <= end:
            resolved.vendor.pace(should_stop=lambda: _heartbeat(db, job_id) or False)
            all_records.extend(read_day(feed_row.feed, day))
            requests_count += 1
            _heartbeat(db, job_id)  # B2 - per vendor day
            day += timedelta(days=1)
    except DocFeedVendorError as exc:
        run.requests = requests_count
        _record_vendor_activity(db, resolved.vendor_client, run)
        if vendor_transport is None:
            resolved.vendor_client.close()
        return _finish_failed(db, run, exc.code, str(exc))

    read = dedupe_latest(all_records, feed_row.feed)

    # SS-ACCOUNT-NO s10 - the poll sends only what the re-check's own filter
    # (`needs_push_filter`, ONE rule) says the CRM does not hold yet: a
    # document whose content digest matches the ledger's last delivered
    # digest, or an open issue already holding this exact content, is kept
    # back. Before this every poll re-sent every document of its window.
    read_by_key = {
        doc_key(r, feed_row.feed): r for r in read if doc_key(r, feed_row.feed) is not None
    }
    # s13 FIX A - the poll also sends every document it read that has an
    # open issue of ANY kind (the CRM answers some temporary faults as
    # final); the nightly re-check keeps contract section 3.
    needs_push = needs_push_filter(
        db, feed_row, resolved.book, list(read_by_key.values()),
        now=now, resend_open_issues=True,
    )
    deduped = [r for r in read if doc_key(r, feed_row.feed) is None or needs_push(r)]
    not_changed = len(read) - len(deduped)

    # N3 (review round 1) - `resent` counts the retryable issue rows appended
    # here (D9: the stored record, not a refetch) so a run's own summary
    # says how many of this tick's pushes were a re-send, not a fresh read.
    resent_count = 0
    fresh_keys = {doc_key(r, feed_row.feed) for r in deduped if doc_key(r, feed_row.feed) is not None}
    for issue in DocFeedIssueRepository(db).list_retryable(
        feed_row.tenant_id, feed_row.company_id, feed_row.feed, resolved.book
    ):
        if issue.doc_key in fresh_keys:
            # Read this tick: the filter already sends it (s13 FIX A, any
            # open issue), so its delivery closes the row.
            continue
        if not dry_run and issue.record_json:
            deduped.append(issue.record_json)
            resent_count += 1

    ordered = push_order(deduped)
    summary = _new_summary()
    summary["resent"] = resent_count
    summary["read"] = len(read)
    summary["notChanged"] = not_changed
    failed_refs: List[Dict[str, Any]] = []
    to_send: List[RawVendorRecord] = []
    for record in ordered:
        key = doc_key(record, feed_row.feed)
        if key is None:
            summary["skippedNoKey"] += 1
            continue
        ref = source_ref(feed_row.feed, resolved.book, record)
        to_send.append(RawVendorRecord(source_ref=ref, entity_type=feed_row.feed, raw=record))
    summary["sent"] = len(to_send)

    chunk_error: Optional[BaseException] = None

    def on_chunk(chunk, results, error):
        nonlocal chunk_error
        if error is not None:
            chunk_error = error
            return
        for record, result in zip(chunk, results):
            _apply_document_verdict(
                db, feed_row, resolved.book, record, result, dry_run=dry_run,
                run_id=run.id, now=now, summary=summary, failed_refs=failed_refs,
            )
        db.commit()
        _heartbeat(db, job_id)  # B2 - per committed chunk

    try:
        resolved.sink.write_batch(to_send, request_id=run.id, dry_run=dry_run, on_chunk=on_chunk)
    except Exception as exc:  # noqa: BLE001 - a raised sink error fails the run
        chunk_error = exc

    summary["failedRefs"] = failed_refs[:20]

    run.requests = requests_count
    run.fetched_count = len(all_records)
    run.day_from = start
    run.day_to = end
    _record_vendor_activity(db, resolved.vendor_client, run)
    if vendor_transport is None:
        resolved.vendor_client.close()

    if chunk_error is not None:
        return _finish_failed(
            db, run, "SINK_ERROR", _sink_failure_text(chunk_error, resolved.sink), summary=summary,
        )
    if summary.get("switchedOff"):
        # Plan 72 (UAC S0-9) - the CRM applied nothing: the cursor stays and
        # the run's error is the feed's last error.
        return _finish_failed(db, run, CRM_SWITCHED_OFF, CRM_SWITCHED_OFF_MESSAGE, summary=summary)

    if not dry_run:
        feed_row.cursor_day = (end + timedelta(days=1)) if capped else today
        feed_row.last_poll_at = now
        feed_row.last_poll_ok_at = now

    _finish_success(db, run, summary)
    _record_push_activity(db, feed_row, run, summary)
    return run


# ── deletion sweep (D12) ──────────────────────────────────────────────────────


def _parse_deletion_doc_key(ref: str) -> Optional[int]:
    if not ref:
        return None
    tail = str(ref).rsplit(":", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return None


def needs_push_filter(
    db, feed_row: AcDocFeed, book: str, records: List[Dict[str, Any]],
    *, now: datetime, resend_open_issues: bool = False,
) -> Callable[[Dict[str, Any]], bool]:
    """The ONE rule for "does the CRM still need this document" (DOC-FEED-
    WINDOW, shared by the poll and the re-check since SS-ACCOUNT-NO s10).

    A document is kept back when the ledger's last DELIVERED digest equals
    its content digest (sha256 of the whole record, header + ``Details``,
    which is exactly the body the sink posts), or when an open issue already
    holds this exact content (contract section 3: the re-check never re-sends
    a ``failed`` document until it changes). Everything else is pushed: an
    edit, a ledger row with no digest yet, no ledger row at all, a VANISHED
    row (``push_state_for`` leaves it out), a push that never got a verdict.

    s13: ``resend_open_issues`` (the poll) sends every document with an open
    issue of ANY kind, because the CRM answers some temporary faults as
    final. A not-stored answer (``NOT_STORED_WARNINGS``) left a marker, not a
    digest: the same content goes again once ``NOT_STORED_RESEND_HOURS`` have
    passed since that push."""
    keys = [doc_key(r, feed_row.feed) for r in records]
    keys = [k for k in keys if k is not None]
    state = DocFeedLedgerRepository(db).push_state_for(
        feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, keys,
    )
    issue_records = DocFeedIssueRepository(db).records_for(
        feed_row.tenant_id, feed_row.company_id, feed_row.feed, book, keys,
    )
    resend_after = now - timedelta(hours=NOT_STORED_RESEND_HOURS)

    def needs_push(record: Dict[str, Any]) -> bool:
        key = doc_key(record, feed_row.feed)
        if key in issue_records:
            if resend_open_issues:
                return True
            held = issue_records[key]
            return not (held and content_digest(held) == content_digest(record))
        digest = content_digest(record)
        known, pushed_at = state.get(key, (None, None))
        if known is None:
            return True
        if known == digest:
            return False
        if known == not_stored_marker(digest):
            return pushed_at is None or pushed_at <= resend_after
        return True

    return needs_push


def _recheck_push(
    db, feed_row: AcDocFeed, resolved: _Resolved, fetched: List[Dict[str, Any]],
    ledger_repo: DocFeedLedgerRepository, *, dry_run: bool, run: AcDocFeedRun,
    now: datetime, job_id: Optional[str], summary: Dict[str, Any],
    failed_refs: List[Dict[str, Any]],
) -> Optional[BaseException]:
    """DOC-FEED-WINDOW - push the documents of the re-check window whose
    digest differs from the ledger's. Counts ``rechecked`` (documents read)
    and ``changed`` (documents pushed); every verdict is applied exactly as
    the poll applies it. Returns the sink error that stopped it, if any."""
    summary["skippedNoKey"] += sum(1 for r in fetched if doc_key(r, feed_row.feed) is None)
    deduped = dedupe_latest(fetched, feed_row.feed)
    summary["rechecked"] = len(deduped)
    needs_push = needs_push_filter(db, feed_row, resolved.book, deduped, now=now)
    changed = [r for r in deduped if needs_push(r)]
    summary["changed"] = len(changed)
    if not changed:
        return None

    to_send = [
        RawVendorRecord(
            source_ref=source_ref(feed_row.feed, resolved.book, r),
            entity_type=feed_row.feed, raw=r,
        )
        for r in push_order(changed)
    ]
    chunk_error: Optional[BaseException] = None

    def on_chunk(chunk, results, error):
        nonlocal chunk_error
        if error is not None:
            chunk_error = error
            return
        for record, result in zip(chunk, results):
            _apply_document_verdict(
                db, feed_row, resolved.book, record, result, dry_run=dry_run,
                run_id=run.id, now=now, summary=summary, failed_refs=failed_refs,
            )
        db.commit()
        _heartbeat(db, job_id)  # B2 - per committed chunk

    try:
        resolved.sink.write_batch(
            to_send, request_id=f"{run.id}:recheck", dry_run=dry_run, on_chunk=on_chunk,
        )
    except Exception as exc:  # noqa: BLE001 - a raised sink error fails the run
        chunk_error = exc
    return chunk_error


def run_sweep(
    db, feed_row: AcDocFeed, *, dry_run: bool, now: datetime, job_id: Optional[str] = None,
    vendor_transport: Any = None, sink_transport: Any = None,
) -> AcDocFeedRun:
    run = _new_run(db, feed_row, kind=RUN_KIND_SWEEP, dry_run=dry_run, now=now, job_id=job_id)
    try:
        resolved = _resolve(db, feed_row, vendor_transport=vendor_transport, sink_transport=sink_transport)
    except RunRefusal as exc:
        return _finish_failed(db, run, exc.code, exc.message)

    today = myt_date(now)
    # DOC-FEED-WINDOW - the DocDate window is the feed's own `recheckDays`
    # (default 45, the former fixed sweep window).
    window_days = int(resolve_window(feed_row.window_config, feed_row.feed)["recheckDays"])
    window_from = today - timedelta(days=window_days - 1)
    seen: set = set()
    fetched: List[Dict[str, Any]] = []
    requests_count = 0
    day = window_from
    try:
        while day <= today:
            resolved.vendor.pace(should_stop=lambda: _heartbeat(db, job_id) or False)
            for r in resolved.vendor.day_by_doc_date(feed_row.feed, day):
                fetched.append(r)
                key = doc_key(r, feed_row.feed)
                if key is not None:
                    seen.add(key)
            requests_count += 1
            _heartbeat(db, job_id)  # B2 - per vendor day (one GET per window day)
            day += timedelta(days=1)
    except DocFeedVendorError as exc:
        run.requests = requests_count
        run.day_from = window_from
        run.day_to = today
        _record_vendor_activity(db, resolved.vendor_client, run)
        if vendor_transport is None:
            resolved.vendor_client.close()
        return _finish_failed(db, run, exc.code, str(exc))

    run.requests = requests_count
    run.fetched_count = len(fetched)
    run.day_from = window_from
    run.day_to = today

    ledger_repo = DocFeedLedgerRepository(db)
    summary = _new_summary()
    failed_refs: List[Dict[str, Any]] = []

    # ── re-check (DOC-FEED-WINDOW) - re-push every document whose content
    # (header + lines) differs from what was last delivered: a line edit in
    # AutoCount may not bump the header LastModified the poll keys on. A
    # ledger row with no digest yet (or no ledger row at all) counts as
    # changed - pushed once, the CRM's verdict is the authority.
    pushed_error = _recheck_push(
        db, feed_row, resolved, fetched, ledger_repo,
        dry_run=dry_run, run=run, now=now, job_id=job_id,
        summary=summary, failed_refs=failed_refs,
    )
    if pushed_error is not None:
        summary["failedRefs"] = failed_refs[:20]
        _record_vendor_activity(db, resolved.vendor_client, run)
        if vendor_transport is None:
            resolved.vendor_client.close()
        return _finish_failed(
            db, run, "SINK_ERROR", _sink_failure_text(pushed_error, resolved.sink),
            summary=summary,
        )

    if feed_row.feed in PROJNO_FEEDS:
        # Plan 72 - AutoCount has no deletions door for project registrations
        # and the CRM none to receive them: the re-check is the whole sweep.
        summary["failedRefs"] = failed_refs[:20]
        _record_vendor_activity(db, resolved.vendor_client, run)
        if vendor_transport is None:
            resolved.vendor_client.close()
        if summary.get("switchedOff"):
            return _finish_failed(db, run, CRM_SWITCHED_OFF, CRM_SWITCHED_OFF_MESSAGE, summary=summary)
        if not dry_run:
            feed_row.last_sweep_ok_at = now
        _finish_success(db, run, summary)
        _record_push_activity(db, feed_row, run, summary)
        return run

    # ── deletions (D12, unchanged) ──
    window_rows = ledger_repo.window_rows(
        feed_row.tenant_id, feed_row.company_id, feed_row.feed, resolved.book,
        day_from=window_from, day_to=today,
    )
    candidates = [row for row in window_rows if row.doc_key not in seen]
    # N1 - the shared delete-guard constants (`http_source/source.py`), not a
    # locally hardcoded 50 / 0.2.
    threshold = max(DELETE_GUARD_MIN_ABSOLUTE, int(DELETE_GUARD_RATIO * len(window_rows)))

    if len(candidates) > threshold:
        _record_vendor_activity(db, resolved.vendor_client, run)
        if vendor_transport is None:
            resolved.vendor_client.close()
        return _finish_failed(
            db, run, "DELETE_GUARD",
            f"The sweep would deactivate {len(candidates)} of {len(window_rows)} "
            "ledger rows - over the safety guard, refusing.",
            summary={**summary, "candidates": len(candidates), "deactivated": 0, "notFound": 0},
        )

    summary["candidates"] = len(candidates)

    if candidates:
        keys = [row.doc_key for row in candidates]
        try:
            result = resolved.sink.delete_doc_keys(
                keys, doc_date_from=window_from.isoformat(), doc_date_to=today.isoformat(),
                dry_run=dry_run,
            )
        except Exception as exc:  # noqa: BLE001
            _record_vendor_activity(db, resolved.vendor_client, run)
            if vendor_transport is None:
                resolved.vendor_client.close()
            return _finish_failed(
                db, run, "SINK_ERROR", _sink_failure_text(exc, resolved.sink), summary=summary,
            )

        for key, value in (result.get("summary") or {}).items():
            if isinstance(value, int):
                out_key = _DELETE_KEY_TRANSLATE.get(key, key)
                summary[out_key] = summary.get(out_key, 0) + value

        candidate_keys = {row.doc_key for row in candidates}
        matched: set = set()
        for verdict in result.get("records") or []:
            parsed_key = _parse_deletion_doc_key(str(verdict.get("source_ref") or ""))
            outcome = str(verdict.get("outcome") or "")
            if parsed_key is None or parsed_key not in candidate_keys:
                failed_refs.append(
                    {"sourceRef": verdict.get("source_ref"), "errors": verdict.get("errors")}
                )
                continue
            matched.add(parsed_key)
            if outcome in ("deactivated", "not_found"):
                if not dry_run:
                    ledger_repo.mark_vanished(
                        feed_row.tenant_id, feed_row.company_id, feed_row.feed,
                        resolved.book, parsed_key, now=now,
                    )
            else:
                failed_refs.append(
                    {"sourceRef": verdict.get("source_ref"), "errors": verdict.get("errors")}
                )
        for key in candidate_keys - matched:
            failed_refs.append(
                {"sourceRef": f"{resolved.book}:?:{key}", "errors": {"message": "no verdict"}}
            )
        db.commit()
        _heartbeat(db, job_id)  # B2 - per committed chunk

    summary["failedRefs"] = failed_refs[:20]
    _record_vendor_activity(db, resolved.vendor_client, run)
    if vendor_transport is None:
        resolved.vendor_client.close()

    if not dry_run:
        feed_row.last_sweep_ok_at = now

    _finish_success(db, run, summary)
    _record_push_activity(db, feed_row, run, summary)
    return run


# ── backfill (D13) ────────────────────────────────────────────────────────────


def run_backfill(
    db, backfill_row: AcDocFeedBackfill, *, now: datetime,
    vendor_transport: Any = None, sink_transport: Any = None,
) -> AcDocFeedBackfill:
    job_id = backfill_row.job_id

    if backfill_row.status != DOC_FEED_BACKFILL_RUNNING:
        # B2 - an operator Stop (`stopping`) or the orphan sweep itself
        # (`stopped`, set from a DIFFERENT session before this call ever
        # started) both mean "never touch the loop"; only `stopping` is
        # THIS call's own job to close out to `stopped` - a row already
        # `stopped`/`done` must never be re-promoted.
        if backfill_row.status == DOC_FEED_BACKFILL_STOPPING:
            backfill_row.status = DOC_FEED_BACKFILL_STOPPED
            db.commit()
        return backfill_row

    feed_row = DocFeedRepository(db).get_by_id(backfill_row.tenant_id, backfill_row.feed_id)
    if feed_row is None:
        backfill_row.status = DOC_FEED_BACKFILL_STOPPED
        backfill_row.error = "The feed this backfill belonged to no longer exists."
        backfill_row.error_code = "FEED_GONE"
        db.commit()
        return backfill_row

    dry_run = bool(backfill_row.dry_run)

    try:
        resolved = _resolve(db, feed_row, vendor_transport=vendor_transport, sink_transport=sink_transport)
    except RunRefusal as exc:
        backfill_row.status = DOC_FEED_BACKFILL_STOPPED
        backfill_row.error = exc.message
        backfill_row.error_code = exc.code
        db.commit()
        _new_run_for_backfill(
            db, backfill_row, feed_row, now, outcome=RUN_FAILED, error=exc.message,
            error_code=exc.code, requests=0, fetched_count=0,
        )
        return backfill_row

    aggregate_summary = _new_summary()
    aggregate_summary["candidates"] = 0
    if feed_row.feed in PROJNO_FEEDS:
        # Plan 72 - a resumed segment keeps the month counts of the days the
        # earlier segments finished (the cursor never re-reads them).
        earlier = (backfill_row.summary_json or {}).get("byMonth")
        aggregate_summary["byMonth"] = dict(earlier) if isinstance(earlier, dict) else {}
    day = backfill_row.next_day
    segment_start = backfill_row.next_day  # N2 - this segment's own first day
    requests_count = 0
    fetched_count = 0
    stop_reason: Optional[Dict[str, str]] = None
    # SS-BACKFILL-CHUNKED - one segment reads for at most this long (wall
    # clock, per job), then hands the rest of the range to the next job.
    from app.config import settings as _settings

    segment_budget = float(_settings.autocount_doc_feed_backfill_segment_seconds or 0)
    segment_started = _segment_clock()
    budget_reached = False

    while day <= backfill_row.to_day:
        db.refresh(backfill_row)
        if backfill_row.status != DOC_FEED_BACKFILL_RUNNING:
            break
        # SS3 - re-read the feed / tenant / module on EVERY day: a
        # suspended tenant or deactivated module 403s every route (nobody
        # can press Stop) and an operator can flip the feed off mid-run.
        halt = _backfill_halt_reason(db, feed_row, dry_run=dry_run)
        if halt is not None:
            stop_reason = halt
            break
        # B2 - the fence: a beat sweep may have failed this SAME job (no
        # heartbeat for 15 minutes) from a DIFFERENT session moments ago,
        # before its own `on_job_orphaned` write is visible to this
        # `db.refresh` above (or before it ran at all) - stop pushing
        # regardless of what `backfill_row.status` itself currently reads.
        if _job_is_dead(db, job_id):
            stop_reason = {
                "code": "JOB_ORPHANED",
                "message": "The worker running this backfill is no longer live.",
            }
            break

        if not resolved.vendor.pace(
            should_stop=lambda: _heartbeat(db, job_id) or _job_is_dead(db, job_id)
        ):
            stop_reason = {
                "code": "JOB_ORPHANED",
                "message": "The worker running this backfill is no longer live.",
            }
            break
        try:
            rows = resolved.vendor.day_by_doc_date(feed_row.feed, day)
            requests_count += 1
            fetched_count += len(rows)
            _heartbeat(db, job_id)  # B2 - per vendor day
        except DocFeedVendorError as exc:
            stop_reason = {"code": exc.code, "message": str(exc)}
            break

        deduped = dedupe_latest(rows, feed_row.feed)
        month_bucket: Optional[Dict[str, int]] = None
        if feed_row.feed in PROJNO_FEEDS:
            # Plan 72 (UAC S0-10) - the backfill reports records and the CRM's
            # answers by month (of the day read), so the dry-run pass shows the
            # 20-year volume and outcome mix before the real pass.
            by_month = aggregate_summary.setdefault("byMonth", {})
            month_bucket = _month_counts(by_month, day.strftime("%Y-%m"))
            month_bucket["read"] += len(deduped)
        day_switched_off = False
        ordered = push_order(deduped)
        to_send: List[RawVendorRecord] = []
        for record in ordered:
            key = doc_key(record, feed_row.feed)
            if key is None:
                aggregate_summary["skippedNoKey"] += 1
                continue
            ref = source_ref(feed_row.feed, resolved.book, record)
            to_send.append(RawVendorRecord(source_ref=ref, entity_type=feed_row.feed, raw=record))

        rate_limit_waits = 0
        day_error: Optional[BaseException] = None
        # N3 (review round 1) - `write_batch` calls `on_chunk` (and this
        # commits + counts) for every chunk BEFORE the chunk that finally
        # raises `SorentoRateLimited`; a bare retry of the whole `to_send`
        # list re-verdicted (double-counted) those already-applied chunks
        # in `aggregate_summary` on every wait. `remaining` narrows to only
        # the records this day has NOT yet been credited for.
        remaining = to_send
        # B2 (round 2) - credit by IDENTITY (`source_ref`), never by position:
        # `write_batch` keeps going after a chunk whose retries ran out, so
        # a positional slice dropped the failed chunk and re-sent a credited
        # one. `failed_refs` = refs of chunks that errored and are not (yet)
        # credited; the day ends as an error while any remain.
        credited: set = set()
        day_orphaned = False
        failed_chunk_refs: set = set()
        last_chunk_error: Optional[BaseException] = None
        while True:

            def on_chunk(chunk, results, error):
                nonlocal last_chunk_error
                if error is not None:
                    last_chunk_error = error
                    failed_chunk_refs.update(r.source_ref for r in chunk)
                    return
                nonlocal day_switched_off
                for record, result in zip(chunk, results):
                    _apply_document_verdict(
                        db, feed_row, resolved.book, record, result, dry_run=dry_run,
                        run_id=backfill_row.id, now=now, summary=aggregate_summary,
                    )
                    if month_bucket is not None:
                        if is_switched_off(result):
                            day_switched_off = True
                        else:
                            _count_month_verdict(month_bucket, result)
                db.commit()
                _heartbeat(db, job_id)  # B2 - per committed chunk
                credited.update(r.source_ref for r in chunk)

            try:
                resolved.sink.write_batch(
                    remaining, request_id=f"{backfill_row.id}:{day.isoformat()}",
                    dry_run=dry_run, on_chunk=on_chunk,
                    # DO-BACKFILL-SS / SLOW-MOVING-BACKFILL S0.4 - every
                    # doc-feed backfill (delivery orders AND goods receive
                    # notes) marks itself `backfill: true` (CRM quiet ingest:
                    # no embeddings, no relink / receipt hook). Release order:
                    # the CRM must accept the flag on goods_receive_notes
                    # BEFORE this ships, or every GRN backfill chunk 422s.
                    # Poll and sweep never send it.
                    backfill=True,
                )
            except SorentoRateLimited as exc:
                remaining = [r for r in remaining if r.source_ref not in credited]
                rate_limit_waits += 1
                if rate_limit_waits > MAX_BACKFILL_RATE_LIMIT_WAITS:
                    day_error = exc
                    break
                # RS4 - a wait can last minutes: keep the job's heartbeat
                # fresh and honour the orphan fence before every sleep.
                _heartbeat(db, job_id)
                if _job_is_dead(db, job_id):
                    day_orphaned = True
                    break
                release_read_transactions()  # plan 34 - not across the wait
                time.sleep(exc.retry_after)
                continue
            except SoftTimeLimitExceeded:
                # SS-BACKFILL-CHUNKED - the job's time limit is not a sink
                # failure: the job handler closes the row `stopped`.
                raise
            except Exception as exc:  # noqa: BLE001
                day_error = exc
                break
            # A chunk that errored is retried only by a later 429 attempt
            # (it stays in `remaining`); on a normal finish any ref that is
            # still uncredited means the day is NOT complete.
            if failed_chunk_refs - credited:
                day_error = last_chunk_error
            break

        if day_orphaned:
            stop_reason = {
                "code": "JOB_ORPHANED",
                "message": "The worker running this backfill is no longer live.",
            }
            break
        if day_error is not None:
            stop_reason = {"code": "SINK_ERROR", "message": _sink_failure_text(day_error, resolved.sink)}
            break
        if day_switched_off:
            # Plan 72 (UAC S0-9) - the history is not "done" while the CRM
            # ignored it: the cursor stays on this day.
            stop_reason = {"code": CRM_SWITCHED_OFF, "message": CRM_SWITCHED_OFF_MESSAGE}
            break

        backfill_row.next_day = day + timedelta(days=1)
        backfill_row.days_done = (backfill_row.days_done or 0) + 1
        # A fresh copy each day: the nested ``byMonth`` counts must never be
        # an in-place edit SQLAlchemy cannot see.
        backfill_row.summary_json = json.loads(json.dumps(aggregate_summary))
        db.commit()
        day = backfill_row.next_day
        if (
            day <= backfill_row.to_day and segment_budget > 0
            and _segment_clock() - segment_started >= segment_budget
        ):
            # SS-BACKFILL-CHUNKED - this job's share is done; `next_day` is
            # saved, the next segment continues from it.
            budget_reached = True
            break
        if feed_row.feed in PROJNO_FEEDS and day <= backfill_row.to_day:
            _day_pause(float(_settings.autocount_project_registrations_day_pause_seconds or 0))

    _record_vendor_activity(
        db, resolved.vendor_client,
        _fake_run_for_activity(backfill_row, requests_count),
    )
    if vendor_transport is None:
        resolved.vendor_client.close()

    if stop_reason is not None:
        # S2 - discard any uncommitted work of the day this failed on before
        # even touching `backfill_row` (mirrors `_finish_failed`).
        db.rollback()
        if backfill_row.job_id != job_id:
            # SS-BACKFILL-AUTO-RESUME - this worker was written off and the
            # backfill was resumed under a newer job meanwhile: never stop
            # (or overwrite) the run that now owns the row.
            return backfill_row
        code = stop_reason["code"]
        if code == "JOB_ORPHANED" and (
            backfill_row.status == DOC_FEED_BACKFILL_STOPPING
            or backfill_row.error_code == BACKFILL_USER_STOPPED_CODE
        ):
            # SS-BACKFILL-AUTO-RESUME - a person pressed Stop before this
            # worker was written off: it stays a user Stop (never resumed by
            # the beat).
            code = BACKFILL_USER_STOPPED_CODE
        backfill_row.status = DOC_FEED_BACKFILL_STOPPED
        backfill_row.error = stop_reason["message"][:4000]
        backfill_row.error_code = code
        db.commit()
        _new_run_for_backfill(
            db, backfill_row, feed_row, now, outcome=RUN_FAILED,
            error=backfill_row.error, error_code=backfill_row.error_code,
            summary=aggregate_summary, requests=requests_count, fetched_count=fetched_count,
            segment_start=segment_start,
        )
        return backfill_row

    db.refresh(backfill_row)
    if backfill_row.status != DOC_FEED_BACKFILL_RUNNING:
        # B2 - never promote an externally-set `stopping`/`stopped` row back
        # to `done`; only THIS call's own `stopping` closes to `stopped`
        # here (a `stopped` row the orphan sweep already wrote stays exactly
        # that).
        if backfill_row.status == DOC_FEED_BACKFILL_STOPPING:
            backfill_row.status = DOC_FEED_BACKFILL_STOPPED
            db.commit()
        _new_run_for_backfill(
            db, backfill_row, feed_row, now, outcome=RUN_SUCCESS,
            summary=aggregate_summary, requests=requests_count, fetched_count=fetched_count,
            segment_start=segment_start,
        )
        return backfill_row

    if budget_reached:
        # SS-BACKFILL-CHUNKED - the row stays `running`; the job handler
        # queues the next segment (`segment_continues`).
        _new_run_for_backfill(
            db, backfill_row, feed_row, now, outcome=RUN_SUCCESS,
            summary=aggregate_summary, requests=requests_count, fetched_count=fetched_count,
            segment_start=segment_start,
        )
        return backfill_row

    backfill_row.status = DOC_FEED_BACKFILL_DONE
    backfill_row.finished_at = datetime.now(timezone.utc)
    if not dry_run and backfill_row.from_day <= backfill_floor(feed_row.feed):
        feed_row.full_backfill_done_at = now
    db.commit()
    _new_run_for_backfill(
        db, backfill_row, feed_row, now, outcome=RUN_SUCCESS, summary=aggregate_summary,
        requests=requests_count, fetched_count=fetched_count, segment_start=segment_start,
    )
    return backfill_row


def _backfill_halt_reason(db, feed_row: AcDocFeed, *, dry_run: bool) -> Optional[Dict[str, str]]:
    """SS3 - the per-day guard: ``None`` to carry on, else the named stop
    reason. Re-reads the feed row (mode may have flipped), the company, and
    the SAME tenant-lifecycle + module-active predicate the beat uses."""
    fresh = DocFeedRepository(db).get_by_id(feed_row.tenant_id, feed_row.id)
    if fresh is None:
        return {"code": "FEED_GONE", "message": "The feed this backfill belonged to no longer exists."}
    db.refresh(fresh)
    if fresh.mode == DOC_FEED_MODE_OFF:
        return {"code": "FEED_OFF", "message": "This feed was switched off."}
    if not dry_run and fresh.mode != DOC_FEED_MODE_PUSH:
        return {"code": "FEED_NOT_PUSH", "message": "This feed is no longer in Push mode."}
    active = (
        active_tenant_service_join(db.query(AcDocFeed.id), AcDocFeed.tenant_id)
        .filter(AcDocFeed.id == fresh.id)
        .first()
    )
    if active is None:
        return {
            "code": "TENANT_INACTIVE",
            "message": "This workspace or the AutoCount service is no longer active.",
        }
    return None


def _fake_run_for_activity(backfill_row: AcDocFeedBackfill, requests_count: int):
    """A throwaway holder so ``_record_vendor_activity`` can reuse its own
    ``(tenant_id, id, company_id)`` shape for a backfill segment - never
    persisted."""
    class _Holder:
        tenant_id = backfill_row.tenant_id
        id = backfill_row.id
        company_id = backfill_row.company_id

    return _Holder()


def _new_run_for_backfill(
    db, backfill_row: AcDocFeedBackfill, feed_row: AcDocFeed, now: datetime,
    *, outcome: str, error: Optional[str] = None, error_code: Optional[str] = None,
    summary: Optional[Dict[str, Any]] = None,
    requests: Optional[int] = None, fetched_count: int = 0,
    segment_start: Optional[date] = None,
) -> AcDocFeedRun:
    """AC-14-70 - one run row per backfill SEGMENT (this call). B3/S9 -
    carries this segment's own request/fetch counters and its OWN
    ``day_to`` (the last day actually completed, ``next_day - 1``; ``next_
    day`` itself is one day PAST the last day read - a Done 3-day backfill
    otherwise showed a 4-day range)."""
    # N2 - `day_from` is THIS segment's first day (a resumed segment never
    # claims the days an earlier one did); a segment that completed no day
    # has no `day_to` at all (never a range that ends before it starts).
    day_from = segment_start or backfill_row.from_day
    day_to: Optional[date] = backfill_row.next_day - timedelta(days=1)
    if day_to < day_from:
        day_to = None
    run = AcDocFeedRun(
        tenant_id=backfill_row.tenant_id, company_id=backfill_row.company_id,
        feed_id=backfill_row.feed_id, feed=backfill_row.feed, kind=RUN_KIND_BACKFILL,
        dry_run=backfill_row.dry_run, job_id=backfill_row.job_id,
        day_from=day_from, day_to=day_to,
        requests=requests, fetched_count=fetched_count,
        outcome=outcome, error=error, error_code=error_code,
        summary_json=summary if summary is not None else _new_summary(),
        started_at=now, finished_at=datetime.now(timezone.utc),
    )
    db.add(run)
    db.commit()
    _record_push_activity(db, feed_row, run, summary)
    return run
