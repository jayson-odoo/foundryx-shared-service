"""The open (no-auth) AutoCount REST probe - a single ``GET`` used by the
provider's Test button (``auth == "none"``) AND open-company onboarding
(``CompanyService.create_from_open_connection``).

Deliberately tiny and separate from ``http_source/client.py`` (S3): that
module is the PAGED extraction transport a task runs against; this one is a
single reachability check with no session state, shared so the two callers
can never disagree about what "reachable" means.

Never attempts a login (there is nothing to log in to), never echoes a
response body beyond a bounded row count, and never persists anything.
"""
from __future__ import annotations

import http.cookiejar
import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from app.config import settings
from app.database import release_read_transactions
from app.services.url_guard import GuardedTransport, UrlGuardError, assert_deliverable

# 10s per AC-08-02 - a probe, not an extraction; each attempt gives up after
# 10s. A wrapper that keeps failing holds the Test button for at most three
# attempts plus the backoffs below (about 35s).
OPEN_PROBE_TIMEOUT_SECONDS = 10.0

# The open REST wrapper answers a bare 400 intermittently on a request it
# served fine a minute earlier (~70 of 410 product runs, owner probe 1-8 Nov),
# and drops connections / 5xx now and then. The page walk, the document feeds,
# the task preview and this probe retry these on the same short ladder; every
# other 4xx stays a genuine fault, never retried. The write-back reader stays
# single-shot by its recorded decision (write_back/reader.py).
RETRYABLE_CLIENT_STATUSES = (400,)
TRANSPORT_RETRY_BACKOFFS_SECONDS: Tuple[float, ...] = (1.0, 4.0)
# A timeout gets exactly one retry after a short backoff (AC-10-75).
MAX_TIMEOUT_ATTEMPTS_PER_PAGE = 2
TIMEOUT_RETRY_BACKOFF_SECONDS = 1.0
# Cloudflare answers a 524 (a gateway-level timeout) as an ordinary HTTP
# response, not a transport exception - AC-10-75: treat it as a TIMEOUT.
CLOUDFLARE_TIMEOUT_STATUS = 524


class OpenProbeError(Exception):
    """The open-connection probe failed. ``message`` names the failing STEP
    (reachability / not JSON / an HTTP status) and is always operator-safe -
    never the raw response body (AC-08-02)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def get_http_transport() -> Optional[httpx.Client]:
    """FastAPI dependency seam (mirrors ``get_db``) for every router handler
    that ends up making a live open-API call (open-company create, the
    ``/autocount/http/preview`` route).

    Production never overrides this - it returns ``None``, meaning "build a
    real ``httpx.Client``". Tests override it via
    ``app.dependency_overrides[get_http_transport] = lambda: stub_client``
    so a ROUTE-level test (``client.post(...)``) can prove the real
    Router -> Service -> Service dispatch without EVER reaching
    ``autocount-wrapper.example.com`` (sprint-5/08 review round 1, B4 - a bare
    ``monkeypatch`` of the transport-building function would work too, but
    this is the SAME seam every service method already accepts
    (``transport=``), just exposed to FastAPI's own DI so a router test
    does not need to reach into service internals).
    """
    return None


def _is_dev_local_host(host: str) -> bool:
    """The ONE dev-only carve-out for the egress guard below
    (``ENVIRONMENT=development``, mirrors ``modules.omnichannel.routers.
    webhooks._signature_valid``'s own fail-open-in-dev shape, BL-SS-166):
    a bare ``localhost``/``127.0.0.1`` (or any other ``127.*`` loopback) -
    never a broader private range, and never outside development - so a
    local ``http://localhost:PORT`` AutoCount wrapper still resolves for
    live-verify/E2E without opening up real internal-network targets."""
    lowered = (host or "").strip().lower()
    return lowered in ("localhost", "127.0.0.1") or lowered.startswith("127.")


def _dev_local_exempt(host: str) -> bool:
    return settings.environment == "development" and _is_dev_local_host(host)


def autocount_guarded_client(
    timeout: Any, *, limits: Optional[httpx.Limits] = None, verify: bool = True
) -> httpx.Client:
    """A fresh client for an AutoCount base URL: redirects are not followed and
    the connection goes only to an address that passed the guard, with the same
    development carve-out for local hosts as the pre-flight. ``verify`` is the
    connection's own TLS policy (``verifyTls``)."""
    return httpx.Client(
        transport=GuardedTransport(
            subject="The base URL", exempt_host=_dev_local_exempt, limits=limits, verify=verify
        ),
        timeout=timeout,
        follow_redirects=False,
    )



# SS-AUTOCOUNT-SPEEDUP: the write-back reader and writer share ONE guarded client per
# process, so the calls of one link reuse a kept-alive connection instead of paying a
# new TLS handshake each. The guard still runs on every NEW connection (at connect,
# GuardedTransport); a kept-alive connection only ever goes to an address that passed
# it (keep-alive 5 s, url_guard._default_limits). Each request carries its caller's own
# timeout (``build_request(timeout=...)``), so the pool's default is only a fallback.
SHARED_CLIENT_TIMEOUT_SECONDS = 90.0
# No cap on open connections: a per-call client never queued behind another call, and a
# write that waited for a free slot would fail as a timeout (an unknown outcome) though
# nothing was sent. Only the idle kept-alive connections are bounded.
SHARED_CLIENT_LIMITS = httpx.Limits(max_connections=None, max_keepalive_connections=20, keepalive_expiry=5.0)
_shared_lock = threading.Lock()
_shared: Optional[Tuple[int, httpx.Client]] = None


class _NoCookies(http.cookiejar.DefaultCookiePolicy):
    """The shared client keeps no cookie: a per-call client never sent one, and a kept cookie
    would ride from one company / tenant to the next on the same wrapper host."""

    def set_ok(self, cookie: Any, request: Any) -> bool:
        return False

    def return_ok(self, cookie: Any, request: Any) -> bool:
        return False


def shared_autocount_client() -> httpx.Client:
    """The process-wide guarded client (built on first use; a forked worker or a
    closed client gets a new one). Callers never close it. Never call
    ``abort_connections`` on its transport: that would stop every later call."""
    global _shared
    pid = os.getpid()
    with _shared_lock:
        if _shared is None or _shared[0] != pid or _shared[1].is_closed:
            client = autocount_guarded_client(SHARED_CLIENT_TIMEOUT_SECONDS, limits=SHARED_CLIENT_LIMITS)
            client.cookies = http.cookiejar.CookieJar(policy=_NoCookies())  # the jar itself, not a copy
            _shared = (pid, client)
        return _shared[1]


def reset_shared_autocount_client() -> None:
    """Close and forget the shared client (tests; a new one is built on next use)."""
    global _shared
    with _shared_lock:
        if _shared is not None and _shared[0] == os.getpid():
            _shared[1].close()
        _shared = None


def _after_fork_in_child() -> None:
    """A forked child starts with a free lock and no client (the parent's lock may have been held)."""
    global _shared_lock, _shared
    _shared_lock = threading.Lock()
    _shared = None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork_in_child)

def assert_autocount_base_url_deliverable(base_url: str) -> None:
    """AC-10-58 M2 - the outbound-egress guard: every AutoCount open-REST
    ``baseUrl`` is re-checked against the house SSRF guard
    (``app.services.url_guard.assert_deliverable``) immediately before it is
    used, never only once at connection save - DNS can be re-pointed
    afterwards (the guard's own rebinding rationale). Callers:
    ``AutoCountProvider.validate_config`` (save time), this module's own
    ``probe_open_connection`` (the provider Test button AND open-company
    onboarding), and ``http_source.client.HttpApiClient.get`` (the paged
    walk, every lookup, and the preview sample all share that one
    request path). Raises ``OpenProbeError``, operator-safe, naming
    the field as the form does.
    """
    host = urlsplit(base_url or "").hostname or ""
    if settings.environment == "development" and _is_dev_local_host(host):
        return
    try:
        assert_deliverable(base_url, subject="The base URL")
    except UrlGuardError as exc:
        raise OpenProbeError(str(exc)) from exc


def _get_with_retry(
    client: httpx.Client, url: str, base_url: str, headers: Optional[Dict[str, str]],
) -> Tuple[httpx.Response, float]:
    """One probe GET; a transient fault (timeout, transport error, 400, 5xx)
    is retried on ``TRANSPORT_RETRY_BACKOFFS_SECONDS`` before it is reported,
    so one hiccup of the wrapper never fails the Test button or onboarding.
    Returns the answering response and that attempt's own latency (AC-10-85
    sizes the connection timeout from it, never from failed attempts)."""
    attempt = 0
    while True:
        failure: Optional[OpenProbeError] = None
        started = time.monotonic()
        try:
            response = client.get(
                url,
                headers={"Accept": "application/json", **(headers or {})},
                timeout=OPEN_PROBE_TIMEOUT_SECONDS,
            )
        except UrlGuardError as exc:
            raise OpenProbeError(str(exc)) from exc
        except httpx.TimeoutException as exc:
            failure = OpenProbeError(
                f"Could not reach {base_url} - the request timed out (reachability)."
            )
            failure.__cause__ = exc
        except httpx.HTTPError as exc:
            failure = OpenProbeError(
                f"Could not reach {base_url} ({type(exc).__name__}) - check "
                f"the base URL (reachability)."
            )
            failure.__cause__ = exc
        else:
            elapsed = time.monotonic() - started
            if response.status_code < 500 and response.status_code not in RETRYABLE_CLIENT_STATUSES:
                return response, elapsed
        if attempt >= len(TRANSPORT_RETRY_BACKOFFS_SECONDS):
            if failure is not None:
                raise failure
            return response, elapsed
        time.sleep(TRANSPORT_RETRY_BACKOFFS_SECONDS[attempt])
        attempt += 1


def guarded_client_for(
    base_url: str, timeout: Any, transport: Optional[httpx.BaseTransport] = None
) -> httpx.Client:
    """The client for one call to a tenant-typed base URL (AutoCount or Sorento).
    Raises ``OpenProbeError`` before anything is sent when the URL fails the
    egress guard; the transport re-checks the address at connect time and
    redirects are never followed. ``transport`` (tests) is used as given."""
    if transport is not None:
        return httpx.Client(timeout=timeout, transport=transport, follow_redirects=False)
    assert_autocount_base_url_deliverable(base_url)
    return autocount_guarded_client(timeout)


def probe_open_connection(
    base_url: str, *, transport: Optional[httpx.Client] = None,
    headers: Optional[Dict[str, str]] = None,
) -> List[Any]:
    """``probe_open_connection_timed`` without the latency."""
    return probe_open_connection_timed(base_url, transport=transport, headers=headers)[0]


def probe_open_connection_timed(
    base_url: str, *, transport: Optional[httpx.Client] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Tuple[List[Any], float]:
    """``GET {base_url}/location`` -> (the parsed JSON array, the answering
    attempt's latency in seconds), or raise ``OpenProbeError``.

    ``transport``, when given, is a FULL ``httpx.Client`` (house convention -
    see ``client_from_connection``) used AS-IS, never wrapped again. A
    trailing slash on ``base_url`` is stripped exactly once so the built URL
    never double-slashes (AC-08-03).
    """
    assert_autocount_base_url_deliverable(base_url)
    url = f"{(base_url or '').rstrip('/')}/location"
    # S5 (sprint-5/08 review round 1) - never silently follow a redirect to a
    # host the operator never typed; the base URL is the ONLY endpoint this
    # probe is meant to reach.
    client = transport if transport is not None else autocount_guarded_client(
        OPEN_PROBE_TIMEOUT_SECONDS
    )
    owns_client = transport is None
    release_read_transactions()  # plan 34 - no app-DB read txn across the probe
    try:
        response, elapsed = _get_with_retry(client, url, base_url, headers)
        if not (200 <= response.status_code < 300):
            raise OpenProbeError(
                f"AutoCount answered HTTP {response.status_code} at "
                f"{url.rsplit('://', 1)[-1]}."
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise OpenProbeError(
                "AutoCount's response was not JSON."
            ) from exc
        if isinstance(body, list):
            return body, elapsed
        # A dict carrying a paged envelope (``{Data: [...]}``) is ALSO
        # evidence of a genuine AutoCount open-API response - `/location`
        # itself always answers a bare array in production, but the probe's
        # job is "is this endpoint reachable and speaking our envelope",
        # not "is THIS specific endpoint's shape a bare array". Anything
        # else (not JSON-array-shaped, no ``Data`` list) is rejected.
        if isinstance(body, dict) and isinstance(body.get("Data"), list):
            return body["Data"], elapsed
        raise OpenProbeError(
            "AutoCount's response was not a JSON array."
        )
    finally:
        if owns_client:
            client.close()
