"""``HttpApiClient`` - the paged GET transport a real HTTP-task run walks
against, page after page.

Distinct from ``http_client.py`` (the tiny single-GET no-auth PROBE used by
the provider Test button and open-company onboarding): this is the
workhorse a run uses repeatedly, buffering ONE ``CallRecord`` per request -
masked then bounded, the exact same order ``client.AutoCountClient.
_record_call`` uses, and for the same reason (a truncation preview must
never carry a secret the mask would have caught). There is nothing to mask
on this unauthenticated wrapper today; the seam is here so an eventual
API-key header (BL-SS-202) is a field, not a rewrite.
"""
from __future__ import annotations

import logging
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import httpx

from app.database import release_read_transactions
from app.integrations.masking import mask_payload
from app.services.url_guard import UrlGuardError

from ..client import CallRecord
from . import server_gate
from ..http_client import (
    CLOUDFLARE_TIMEOUT_STATUS,
    MAX_TIMEOUT_ATTEMPTS_PER_PAGE,
    RETRYABLE_CLIENT_STATUSES,
    TIMEOUT_RETRY_BACKOFF_SECONDS,
    TRANSPORT_RETRY_BACKOFFS_SECONDS,
    OpenProbeError,
    assert_autocount_base_url_deliverable,
    autocount_guarded_client,
)
from ..payloads import bound_payload, mark_truncated
from ..write_back.auth import mask as auth_mask, secrets_of as auth_secrets_of

logger = logging.getLogger("foundryx.autocount")

# AC-10-85 (live-replay Finding 1, 2026-09-20) - was 30.0. Measured live:
# db2's `/itembypage` never returned a single successful response at ANY
# page size within the old 30s ceiling (300 rows -> ~65s per plan Appendix
# A7). This is now only the FALLBACK for a connection with no
# `requestTimeoutSeconds` of its own (a legacy row, or one never opened in
# the wizard) - readers of a connection's own value go through
# ``connection_sizing`` below first (`provider.py`'s `pageSize`/
# `requestTimeoutSeconds` fields, 50-1000 / up to 100).
DEFAULT_TIMEOUT_SECONDS = 90.0
# Bounds the in-memory buffer, like ``AutoCountClient.MAX_BUFFERED_CALLS`` -
# a full product walk is ~12 pages; generous headroom, never unbounded.
MAX_BUFFERED_CALLS = 200

# The page size a WALK itself requests when nothing on the connection
# overrides it - the source's OWN choice, never the vendor's cap (AC-08-22
# "1000 requested, the echoed PageSize/TotalPages trusted"). Lives here
# (rather than only in `source.py`, its sole pre-confirm-3 reader) so
# `connection_sizing` below can share it with `preview.py`.
DEFAULT_PAGE_SIZE = 1000
# AC-10-75's halving floor - also the low end of the `pageSize` connection
# field's own save-time range (`provider.py`'s `PAGE_SIZE_FIELD_MIN`).
MIN_PAGE_SIZE = 50

# sprint-5/11 (AC-11-29) - the Cloudflare-safe ceiling on the ONE preview
# route that stays SYNCHRONOUS (``POST /autocount/http/preview-columns`` -
# the Lookups editor's inline probe, one request, needs an immediate
# answer). A connection's own ``requestTimeoutSeconds`` can be raised as
# high as 100s (AC-10-85), which is exactly the shape of request Cloudflare
# itself cuts before the connection's own timeout ever fires; every other
# preview surface (the Source tab Test, Review & Activate's Run preview) is
# a background job instead (AC-11-21/22) and is unaffected by this ceiling.
PREVIEW_REQUEST_TIMEOUT_CEILING_SECONDS = 45.0

# sprint-5/11 S6 (AC-11-01) - the connection's own opt-in bounded-concurrency
# ceiling; 1 (serial, today's ONLY behaviour) is the default AND the floor a
# legacy/hand-edited row falls back to - never trusted past 8.
MAX_CONCURRENT_PAGES_FIELD_DEFAULT = 1
MAX_CONCURRENT_PAGES_FIELD_MIN = 1
MAX_CONCURRENT_PAGES_FIELD_MAX = 8


@dataclass(frozen=True)
class ConnectionSizing:
    """AC-11-01 - ``connection_sizing``'s own return shape (an object, never
    a bare tuple, so a new field never silently shifts every existing
    positional-unpack call site)."""

    page_size: int
    request_timeout_seconds: float
    max_concurrent_pages: int


def connection_sizing(config: Optional[Dict[str, Any]]) -> ConnectionSizing:
    """AC-10-85 / sprint-5/10 confirm-3 S1 / sprint-5/11 S6 (AC-11-01) - the
    ONE reader of an ``autocount`` open-REST connection's own ``pageSize``/
    ``requestTimeoutSeconds``/``maxConcurrentPages`` (wire-shaped strings,
    e.g. ``"250"``). Shared by every caller that used to read these
    independently (``http_source.source.HttpApiSource.__init__`` for a real
    run; ``http_source.preview.run_http_preview`` via ``services.etl_service.
    EtlService.preview_http``/``preview_http_columns`` for a Test-button
    sample) so a preview and a real run against the SAME connection always
    agree on every knob - previously the preview silently ignored the
    connection's ``requestTimeoutSeconds`` entirely and always built its
    client at the bare module default.

    ``page_size`` is CLAMPED to ``MIN_PAGE_SIZE..DEFAULT_PAGE_SIZE``;
    ``request_timeout_seconds`` falls back to ``DEFAULT_TIMEOUT_SECONDS`` for
    a blank/missing/unparsable/non-positive value; ``max_concurrent_pages``
    falls back to ``MAX_CONCURRENT_PAGES_FIELD_DEFAULT`` (1) for a blank/
    missing/unparsable/out-of-range value - a stored row is never trusted
    outright (a legacy row written before any of these fields existed, or a
    hand-edited value in the table, must not ask the wrapper for nothing,
    fail every request instantly, or run more concurrency than the save-time
    gate would ever have allowed)."""
    cfg = config or {}

    page_raw = str(cfg.get("pageSize") or "").strip()
    if page_raw:
        try:
            page_size = max(MIN_PAGE_SIZE, min(int(page_raw), DEFAULT_PAGE_SIZE))
        except (TypeError, ValueError):
            page_size = DEFAULT_PAGE_SIZE
    else:
        page_size = DEFAULT_PAGE_SIZE

    timeout_raw = str(cfg.get("requestTimeoutSeconds") or "").strip()
    timeout_seconds = DEFAULT_TIMEOUT_SECONDS
    if timeout_raw:
        try:
            timeout_value = float(timeout_raw)
        except (TypeError, ValueError):
            timeout_value = DEFAULT_TIMEOUT_SECONDS
        if timeout_value > 0:
            timeout_seconds = timeout_value

    concurrency_raw = str(cfg.get("maxConcurrentPages") or "").strip()
    max_concurrent_pages = MAX_CONCURRENT_PAGES_FIELD_DEFAULT
    if concurrency_raw:
        try:
            concurrency_value = int(concurrency_raw)
        except (TypeError, ValueError):
            concurrency_value = MAX_CONCURRENT_PAGES_FIELD_DEFAULT
        if MAX_CONCURRENT_PAGES_FIELD_MIN <= concurrency_value <= MAX_CONCURRENT_PAGES_FIELD_MAX:
            max_concurrent_pages = concurrency_value

    return ConnectionSizing(
        page_size=page_size,
        request_timeout_seconds=timeout_seconds,
        max_concurrent_pages=max_concurrent_pages,
    )


# AC-10-08 - an explicit, honest User-Agent on every open-REST request.
# Cloudflare 403s the default python-urllib UA, and the default httpx UA
# (``python-httpx/<version>``) is not something to depend on either. This
# restates the module's own ``manifest.json`` version (there is no DB/tenant
# context here to look up the per-tenant INSTALLED version via
# ``app.dependencies.module_version``) - keep it in sync on every bump.
USER_AGENT = "Foundryx-AutoCount-ESB/0.37.0"


class HttpTransportError(Exception):
    """The host could not be reached, or timed out. Distinct from an HTTP
    status the server actually answered.

    ``is_timeout`` (AC-10-75) tells the retry ladder in ``source.py`` which
    of the two bounded-retry policies applies: a TIMEOUT (incl. how a
    Cloudflare 524 is CLASSIFIED, not raised here - that arrives as an
    ordinary 200-range-failing response) gets exactly one retry before the
    page-size-halving decision; a connect error or another 5xx gets up to
    two retries with a longer backoff and never halves.
    """

    def __init__(
        self, message: str, *, is_timeout: bool = False, stopped_until: Any = None, busy: bool = False,
    ):
        super().__init__(message)
        # The request got no turn on its server in time (``server_gate``):
        # nothing was sent; never retried.
        self.busy = busy
        self.message = message
        self.is_timeout = is_timeout
        # AUTOCOUNT-LOAD-STRATEGY - set when the request was never sent
        # because the server's safety stop is on (``server_gate``): a page
        # walk must fail once, plainly, and never run its retry ladder.
        self.stopped_until = stopped_until


def stopped_message(until: Any) -> str:
    """The plain reason a scheduled call was not sent (shown on the run)."""
    from datetime import timezone as _tz
    from zoneinfo import ZoneInfo

    try:
        local = until.astimezone(ZoneInfo("Asia/Kuala_Lumpur"))
        # dd/mm/yyyy, h:mm am/pm (owner standing rule).
        at = f"{local:%d/%m/%Y}, {local.hour % 12 or 12}:{local:%M} {'am' if local.hour < 12 else 'pm'}"
    except Exception:  # noqa: BLE001 - the time is decoration only
        at = until.astimezone(_tz.utc).isoformat() if until else "later"
    return (
        "AutoCount is not answering well, so the sync to this server is paused "
        f"until {at}. It resumes by itself."
    )


class HttpApiClient:
    """One task's paged GET client. ``transport``, when given, is a FULL
    ``httpx.Client`` used as-is (house convention, see ``client_from_
    connection``)."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: Optional[httpx.Client] = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        auth_headers: Optional[Dict[str, str]] = None,
        server_policy: Optional[server_gate.ServerPolicy] = None,
        priority: str = server_gate.PRIORITY_SYNC,
        tenant_id: Optional[str] = None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        # AUTOCOUNT-LOAD-STRATEGY - one request at a time per server + the
        # safety stop (``server_gate``); a caller a person waits on sets
        # ``priority = PRIORITY_USER``.
        self.server_policy = server_policy or server_gate.DEFAULT_POLICY
        self.priority = priority
        # The tenant the safety stop and "a person is waiting" marker are kept
        # for (``server_gate._keys``); the turn itself is one per server.
        self.tenant_id = str(tenant_id or "")
        # Seconds the last request took on the wire (the wait for a turn
        # excluded) - read by the walk's ``gentle.AdaptivePause``.
        self.last_latency_seconds: Optional[float] = None
        self._auth_headers: Dict[str, str] = dict(auth_headers or {})
        self._secrets: Tuple[str, ...] = auth_secrets_of(auth_headers or {})
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._owns_transport = transport is None
        self._calls: Deque[CallRecord] = deque(maxlen=MAX_BUFFERED_CALLS)
        # sprint-5/11 S6 follow-ups - see ``close()``/``_client`` below.
        self._closed = False

    @property
    def _client(self) -> httpx.Client:
        # sprint-5/11 S6 review round 1 (nit) - this lazy init is NOT
        # thread-safe on its own (a bare check-then-set race), but every
        # caller (``HttpApiSource``) always fetches page 1 SERIALLY, in the
        # calling thread, before any ``ThreadPoolExecutor`` worker is ever
        # started (``_walk_path``), so ``self._transport`` is already set by
        # the time concurrent workers first read this property while the
        # run is still in progress - a genuine check-then-set race on the
        # CREATE path is unreachable. A caller that skipped the serial
        # page-1 fetch (or passed ``transport=`` explicitly, the test house
        # convention) would need an eager ``httpx.Client`` init here
        # instead.
        #
        # sprint-5/11 S6 follow-ups - the race this comment used to claim
        # unreachable is real on the CLOSE path instead: ``_run_concurrent_
        # batch``'s own ``shutdown(wait=False, cancel_futures=True)`` (SF-3)
        # can leave an abandoned worker thread still mid-``get()`` after
        # ``HttpApiSource.close()`` has already run (``sync.py`` closes the
        # source the moment the run's own outcome - success OR failure - is
        # decided, without waiting for those stragglers). Without this
        # guard, that worker's still-pending ``self._client`` read would
        # silently build a BRAND NEW ``httpx.Client`` (the run's own is
        # already closed) and fire a real outbound request against a
        # connection whose run is over. ``_closed`` makes that fail loudly
        # instead of leaking a live transport.
        if self._closed:
            raise HttpTransportError("This HTTP client has been closed.")
        if self._transport is None:
            # S5 (sprint-5/08 review round 1) - never silently follow a
            # redirect off the configured base URL (SSRF-adjacent).
            self._transport = autocount_guarded_client(self.timeout_seconds)
        return self._transport

    def close(self) -> None:
        # sprint-5/11 S6 follow-ups - set FIRST, unconditionally: a second
        # ``close()`` call (or one racing an abandoned worker's own
        # ``_client`` read) must never resurrect a transport this method
        # already decided was done.
        self._closed = True
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def get(self, path: str, params: Dict[str, Any]) -> httpx.Response:
        """One ``GET {base_url}{path}?params`` with ``Accept: application/
        json`` and this client's own ``timeout_seconds`` (AC-08-23; the
        connection's ``requestTimeoutSeconds``, else
        ``DEFAULT_TIMEOUT_SECONDS`` - AC-10-85). Buffers a ``CallRecord`` on
        both the success and the transport-failure path.

        AC-10-58 M2 - the outbound SSRF guard is re-run immediately before
        EVERY request this way (the main walk, every lookup, and the preview
        sample all route through this one method) - never only once at
        connection save, since DNS can be re-pointed afterwards. A blocked
        target never reaches ``self._client.get`` at all; it raises the SAME
        ``HttpTransportError`` a genuine unreachable host would, so every
        existing caller (the retry ladder, the preview route's field-named
        error) handles it without a new branch."""
        started = time.monotonic()
        try:
            assert_autocount_base_url_deliverable(self.base_url)
        except OpenProbeError as exc:
            self._record_call(path, params, None, started, error=f"blocked: {exc.message}")
            raise HttpTransportError(exc.message, is_timeout=False) from exc
        url = f"{self.base_url}{path}"
        # Plan 34 - never hold the caller's app-DB read transaction (and its
        # locks on ac_company / ac_entity_config) across a vendor request.
        release_read_transactions()
        try:
            with server_gate.turn(
                self.base_url, priority=self.priority, hold_seconds=self.timeout_seconds,
                policy=self.server_policy, tenant_id=self.tenant_id,
            ):
                started = time.monotonic()
                try:
                    response = self._client.get(
                        url,
                        params=params,
                        headers={"Accept": "application/json", "User-Agent": USER_AGENT, **self._auth_headers},
                        timeout=self.timeout_seconds,
                    )
                except (httpx.TimeoutException, httpx.TransportError):
                    self.last_latency_seconds = time.monotonic() - started
                    server_gate.record_result(
                        self.base_url, ok=False, policy=self.server_policy, tenant_id=self.tenant_id,
                    )
                    raise
                self.last_latency_seconds = time.monotonic() - started
                server_gate.record_result(
                    self.base_url, ok=response.status_code < 500, policy=self.server_policy,
                    tenant_id=self.tenant_id,
                )
        except server_gate.ServerStopped as exc:
            message = stopped_message(exc.until)
            self._record_call(path, params, None, started, error=f"not sent: {message}")
            raise HttpTransportError(message, stopped_until=exc.until) from exc
        except server_gate.ServerBusy as exc:
            message = f"AutoCount at {self.base_url} stayed busy; this request waited too long for its turn."
            self._record_call(path, params, None, started, error=f"not sent: {message}")
            raise HttpTransportError(message, is_timeout=False, busy=True) from exc
        except UrlGuardError as exc:
            self._record_call(path, params, None, started, error=self._masked(f"blocked: {exc}"))
            raise HttpTransportError(str(exc), is_timeout=False) from exc
        except httpx.TimeoutException as exc:
            self._record_call(path, params, None, started, error=self._masked(f"timeout: {exc}"))
            raise HttpTransportError(
                f"{self.base_url}{path} did not respond within "
                f"{self.timeout_seconds:g}s.",
                is_timeout=True,
            ) from exc
        except httpx.HTTPError as exc:
            self._record_call(
                path, params, None, started, error=self._masked(f"{type(exc).__name__}: {exc}")
            )
            raise HttpTransportError(
                f"Could not reach {self.base_url}{path} ({type(exc).__name__}).",
                is_timeout=False,
            ) from exc
        self._record_call(path, params, response, started)
        return response

    def _masked(self, text: str) -> str:
        """Exception text with the API key (if one is attached) replaced by ``***``."""
        return auth_mask(text, self._secrets) if self._secrets else text

    def _record_call(
        self,
        path: str,
        params: Dict[str, Any],
        response: Optional[httpx.Response],
        started: float,
        *,
        error: Optional[str] = None,
    ) -> None:
        try:
            latency_ms = int((time.monotonic() - started) * 1000)
            status_code = response.status_code if response is not None else None
            ok = status_code is not None and 200 <= status_code < 300 and error is None

            body: Any = None
            row_count: Optional[int] = None
            if response is not None:
                try:
                    body = response.json()
                except ValueError:
                    body = response.text[:200]
                if isinstance(body, dict):
                    data = body.get("Data")
                    if isinstance(data, list):
                        row_count = len(data)
                elif isinstance(body, list):
                    row_count = len(body)

            query = "&".join(f"{k}={v}" for k, v in (params or {}).items())
            display_path = f"{path}?{query}" if query else path

            request_payload, request_truncated = bound_payload(
                {
                    "method": "GET",
                    "url": f"{self.base_url}{path}",
                    "params": mask_payload(dict(params or {})),
                }
            )
            #     !!  S10 (sprint-5/08 review round 1) - NEVER PERSIST ROW
            #         BODIES FOR THIS CLIENT.  !!
            # The wrapper is public and unauthenticated (plan §2.10): a
            # debtor page carries phone numbers and credit limits, a product
            # page carries pricing. ``mask_payload``/``bound_payload`` only
            # protect known CREDENTIAL keys and cap byte size - they do
            # nothing about ordinary business PII sitting in an open
            # `Data[]` array, and `MAX_LIST_ITEMS` (5) would still have let
            # up to 5 rows of it land in ``integration_activity`` on every
            # page. So the response side of THIS client's activity record
            # carries COUNTERS ONLY (status/rowCount/envelope) - never the
            # body. The SQL/vendor client (`client.py`'s own
            # `_record_call`) is untouched: that transport is never public.
            envelope: Optional[str] = None
            if isinstance(body, dict) and isinstance(body.get("Data"), list):
                envelope = "paged"
            elif isinstance(body, list):
                envelope = "list"
            response_summary = {
                "statusCode": status_code,
                "rowCount": row_count,
                "envelope": envelope,
            }

            self._calls.append(
                CallRecord(
                    method="GET",
                    path=display_path,
                    status_code=status_code,
                    latency_ms=latency_ms,
                    ok=ok,
                    request=mark_truncated(
                        request_payload
                        if isinstance(request_payload, dict)
                        else {"body": request_payload},
                        request_truncated,
                    ),
                    response=response_summary,
                    error_message=(str(mask_payload(error))[:1000] if error else None),
                )
            )
        except Exception:  # noqa: BLE001 - observability NEVER breaks a call
            logger.exception(
                "failed to buffer an AutoCount HTTP call record for %s", path
            )

    def record_note(self, message: str, *, ok: bool = True) -> None:
        """Append a synthetic, no-request ``CallRecord`` carrying an
        observability note (S12, sprint-5/08 review round 1) - drained
        through the EXACT SAME ``drain_calls()`` path as a genuine page
        fetch, so something worth surfacing on a run (the page-drift
        duplicate-key warning, AC-08-22) reaches ``integration_activity``
        instead of only ``logger.warning``, which nobody but a developer
        with shell access ever sees."""
        try:
            self._calls.append(
                CallRecord(
                    method="NOTE",
                    path=self.base_url,
                    status_code=None,
                    latency_ms=0,
                    ok=ok,
                    request={},
                    response={"message": str(mask_payload(message))[:1000]},
                    error_message=None,
                )
            )
        except Exception:  # noqa: BLE001 - observability NEVER breaks a run
            logger.exception("failed to buffer an AutoCount HTTP note")

    def drain_calls(self) -> List[CallRecord]:
        drained = list(self._calls)
        self._calls.clear()
        return drained


def fetch_with_retry(
    get: Callable[[], httpx.Response], *, retry_timeouts: bool = True,
) -> httpx.Response:
    """One single-page GET behind the bounded retry ladder (AC-10-75), shared
    by the document feeds and the task preview: a timeout (a Cloudflare 524
    counts) gets one retry; a connect error, 5xx or the wrapper's intermittent
    bare 400 gets up to ``len(TRANSPORT_RETRY_BACKOFFS_SECONDS)`` retries; the
    server's safety stop and a busy turn are never retried. ``retry_timeouts=
    False`` (the synchronous column probe, AC-11-29: a request must end under
    Cloudflare's cut) skips the timeout / 524 retry and keeps the others. Returns the last
    response (the caller judges its status) or raises ``HttpTransportError``."""
    timeout_attempts = 0
    transport_attempts = 0
    while True:
        try:
            response = get()
        except HttpTransportError as exc:
            if exc.stopped_until is not None or exc.busy:
                raise
            if exc.is_timeout:
                timeout_attempts += 1
                if not retry_timeouts or timeout_attempts >= MAX_TIMEOUT_ATTEMPTS_PER_PAGE:
                    raise
                time.sleep(TIMEOUT_RETRY_BACKOFF_SECONDS)
                continue
            transport_attempts += 1
            if transport_attempts > len(TRANSPORT_RETRY_BACKOFFS_SECONDS):
                raise
            time.sleep(TRANSPORT_RETRY_BACKOFFS_SECONDS[transport_attempts - 1])
            continue
        if response.status_code == CLOUDFLARE_TIMEOUT_STATUS:
            timeout_attempts += 1
            if not retry_timeouts or timeout_attempts >= MAX_TIMEOUT_ATTEMPTS_PER_PAGE:
                return response
            time.sleep(TIMEOUT_RETRY_BACKOFF_SECONDS)
            continue
        if response.status_code >= 500 or response.status_code in RETRYABLE_CLIENT_STATUSES:
            transport_attempts += 1
            if transport_attempts > len(TRANSPORT_RETRY_BACKOFFS_SECONDS):
                return response
            time.sleep(TRANSPORT_RETRY_BACKOFFS_SECONDS[transport_attempts - 1])
            continue
        return response
