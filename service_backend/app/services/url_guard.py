"""Shared outbound-URL SSRF guard (plan sprint-4/31 S5, D-A5-11/F5).

Extracted VERBATIM from ``modules/omnichannel/services/webhook_service.py``
(the already-reviewed consumer-webhook delivery guard) so a CORE
``http.request`` workflow action can share it without core importing a
module. Behaviour is byte-identical to the original - the module now
delegates to ``assert_deliverable``/``validate_public_https_url`` below
instead of keeping its own copy (a second copy would drift, the exact
failure mode this extraction exists to prevent).

Security invariants (unchanged from the original):
- https-only.
- Rejects private/loopback/link-local/reserved/multicast/unspecified targets
  given as an IP literal (dotted, decimal, or hex), OR a hostname that
  RESOLVES to one (DNS-rebinding guard).
- ``assert_deliverable`` re-runs the check immediately before EVERY delivery
  attempt - not only at registration/save time - because DNS can be
  re-pointed after a URL is accepted.
"""
import ipaddress
import re
import socket
import threading
import time
import typing
import weakref
from urllib.parse import urlparse

import anyio
import httpcore
import httpx
from anyio._core._eventloop import get_async_backend
from httpcore._backends.anyio import AnyIOStream
from httpcore._exceptions import map_exceptions


class UrlGuardError(Exception):
    """A URL failed the outbound SSRF guard (non-https, private/loopback/
    link-local/reserved/multicast/unspecified target, or unresolvable under
    ``strict_dns=True``)."""


class UnparseableUrlError(UrlGuardError):
    """The URL text cannot be parsed at all (as opposed to being refused)."""


# RFC 6598 shared address space: not covered by `is_private` on every Python
# version, and reachable on carrier-grade NAT networks.
_SHARED_ADDRESS_SPACE = ipaddress.ip_network("100.64.0.0/10")
# Deprecated 6to4 relay anycast block (RFC 7526): not covered by the stdlib flags.
_SIX_TO_FOUR_RELAY = ipaddress.ip_network("192.88.99.0/24")


def _is_blocked_ip(ip: "ipaddress._BaseAddress") -> bool:
    # One rule for the IPv4 form and its IPv4-mapped IPv6 spelling, whatever the
    # Python version does with the mapped form.
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _is_blocked_ip(mapped)
    if isinstance(ip, ipaddress.IPv4Address) and (
        ip in _SHARED_ADDRESS_SPACE or ip in _SIX_TO_FOUR_RELAY
    ):
        return True
    return (
        getattr(ip, "is_site_local", False)  # IPv6 fec0::/10, deprecated but routable
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


# A DNS name: letters, digits, '-', '_' (seen in real hostnames) and '.'. An IP
# literal (IPv6 arrives here without its brackets) and an IDN name are checked
# separately. urlparse and httpx both accept a space or "%20" in the host, so
# without this a receiver like "https://exa mple.com" was stored (#259).
_HOST_RE = re.compile(r"^[a-z0-9_.-]+$")


def _valid_host(host: str) -> bool:
    if ":" in host:  # IPv6 literal
        try:
            ipaddress.ip_address(host.split("%", 1)[0])
            return "%" not in host
        except ValueError:
            return False
    if host.isascii():
        return bool(_HOST_RE.match(host))
    try:
        return bool(_HOST_RE.match(host.encode("idna").decode("ascii")))
    except UnicodeError:
        return False


def validate_public_https_url(
    url: str, *, strict_dns: bool = False, subject: str = "URL"
) -> str:
    """HTTPS-only + block SSRF targets. Rejects private/loopback/link-local/
    reserved IPs whether given as a literal, a numeric/hex-encoded IP, OR a
    hostname that RESOLVES to one (e.g. an A record pointing at
    169.254.169.254). ``strict_dns`` also rejects a host we cannot resolve.

    ``subject`` names the thing being validated in every raised message
    (plan sprint-4/31 S5 review) - the pre-extraction consumer-webhook guard
    said "Callback URL ..."; a caller with its own noun (the module's
    ``validate_callback_url`` passes ``subject="Callback URL"``) keeps its
    existing, already-documented 422 copy byte-identical after this
    extraction. Defaults to the generic "URL" for callers with no better noun
    (e.g. the core ``http.request`` action).

    Callers that only VALIDATE (registration/save) should keep
    ``strict_dns=False`` - a transient DNS failure must not reject a
    legitimate URL, and making registration depend on live resolution breaks
    offline CI. The authoritative guard is ``assert_deliverable``, which runs
    before EVERY delivery/request attempt."""
    url = (url or "").strip()
    try:
        parsed = urlparse(url)
        scheme = parsed.scheme
        host = parsed.hostname
        if scheme == "https" and host:
            httpx.URL(url)
            if not _valid_host(host):
                raise ValueError("host")
    except (ValueError, httpx.InvalidURL):
        raise UnparseableUrlError(f"{subject} is not a valid URL.") from None
    if scheme != "https":
        raise UrlGuardError(f"{subject} must use https://.")
    if not host:
        raise UrlGuardError(f"{subject} is missing a host.")
    lowered = host.lower()
    if lowered == "localhost" or lowered.endswith(".localhost") or lowered.endswith(".local"):
        raise UrlGuardError(f"{subject} cannot target localhost.")

    # IP literal (dotted, numeric like 2130706433, or hex like 0x7f000001 - the
    # latter two fail ip_address, so resolve them below).
    try:
        ip = ipaddress.ip_address(host)
        if _is_blocked_ip(ip):
            raise UrlGuardError(f"{subject} cannot target a private or reserved IP.")
        return url
    except ValueError:
        pass

    # Hostname (incl. numeric/hex forms): resolve + block if ANY address is
    # internal.
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        if strict_dns:
            raise UrlGuardError("Could not resolve the host.")
        return url
    for info in infos:
        addr = info[4][0]
        try:
            if _is_blocked_ip(ipaddress.ip_address(addr)):
                raise UrlGuardError(f"{subject} resolves to a private or reserved IP.")
        except ValueError:
            continue
    return url


def assert_deliverable(url: str, *, subject: str = "URL") -> None:
    """Re-check the target IMMEDIATELY before making the request.

    Registration/save-time validation is not sufficient alone: DNS can be
    re-pointed afterwards (rebinding), and the URL is often settable by a
    tenant/API-key holder - so a fail-open registration would otherwise let a
    caller aim the outbound request at a link-local or RFC1918 address (a
    blind SSRF pivot into the deployment's network). Raises ``UrlGuardError``;
    the caller records a failed attempt and never sends.

    NOT strict on resolution failure. Blocking an UNRESOLVABLE host buys no
    security - there is nothing to connect to, the HTTP client fails on its
    own - but it does turn every transient DNS blip into a refused delivery.
    What matters is that a host resolving to an internal address is never
    connected to."""
    validate_public_https_url(url, strict_dns=False, subject=subject)


# ── Connect-time check ───────────────────────────────────────────────────────
# The pre-flight above answers early with the caller's own refusal text. The
# transports below make the connection itself the authority: the host is
# resolved once, every returned address is checked, and the TCP connection is
# opened to one of those checked addresses. TLS and the Host header keep using
# the name from the URL (httpcore starts TLS with the origin host).

# With an overall deadline, at most this many distinct resolved addresses are
# tried (a caller without a deadline keeps trying all of them).
_MAX_CONNECT_ADDRESSES = 4


def call_within(seconds: float, fn: typing.Callable[..., typing.Any], *args: typing.Any, **kwargs: typing.Any):
    """Run ``fn`` on a helper thread and stop waiting after ``seconds``: raises
    ``TimeoutError`` (the helper is left to finish on its own, its result
    dropped). For blocking calls that take no timeout, such as name resolution."""
    box: typing.Dict[str, typing.Any] = {}

    def work() -> None:
        try:
            box["value"] = fn(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 - handed to the waiting caller
            box["error"] = exc

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(max(seconds, 0.0))
    if worker.is_alive():
        raise TimeoutError("timed out")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# Delay before the next address is tried while an earlier attempt is pending.
_CONNECT_ATTEMPT_DELAY = 0.25

HostExemption = typing.Optional[typing.Callable[[str], bool]]


def _literal_ip(host: str) -> "typing.Optional[ipaddress._BaseAddress]":
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _checked_addresses(host: str, infos: typing.Iterable[tuple], subject: str) -> typing.List[str]:
    """Addresses from a resolver answer, in order and de-duplicated. Raises
    ``UrlGuardError`` when ANY of them is blocked (same rule as
    ``validate_public_https_url``)."""
    addresses: typing.List[str] = []
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_blocked_ip(ip):
            raise UrlGuardError(f"{subject} resolves to a private or reserved IP.")
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise httpcore.ConnectError("No usable address.")
    return addresses


def _literal_addresses(host: str, ip: "ipaddress._BaseAddress", subject: str) -> typing.List[str]:
    if _is_blocked_ip(ip):
        raise UrlGuardError(f"{subject} cannot target a private or reserved IP.")
    return [host]


class _GuardedSyncBackend(httpcore.SyncBackend):
    def __init__(self, subject: str, exempt_host: HostExemption, budget: typing.Optional[float] = None) -> None:
        super().__init__()
        self._subject = subject
        self._exempt_host = exempt_host
        # Overall budget for resolving and connecting, counted from now.
        self._deadline = None if budget is None else time.monotonic() + budget
        # Sockets opened through this backend, so a caller's overall deadline can
        # cut a blocked exchange short (see ``GuardedTransport.abort_connections``).
        self._sockets: "weakref.WeakSet[socket.socket]" = weakref.WeakSet()
        self._aborted = False

    def abort_connections(self) -> None:
        # From now on any socket this backend opens is shut as soon as it
        # exists, so an address tried after the deadline cannot outlive it.
        self._aborted = True
        for sock in list(self._sockets):
            self._shut(sock)

    @staticmethod
    def _shut(sock) -> None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return self._track(self._connect_tcp(host, port, timeout, local_address, socket_options))

    def _track(self, stream):
        sock = stream.get_extra_info("socket")
        if sock is not None:
            self._sockets.add(sock)
            if self._aborted:
                self._shut(sock)
        start_tls = stream.start_tls

        def tracked_start_tls(*args, **kwargs):
            # TLS wraps the socket in a new object: track that one too.
            return self._track(start_tls(*args, **kwargs))

        stream.start_tls = tracked_start_tls
        return stream

    def _connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if self._exempt_host is not None and self._exempt_host(host):
            return super().connect_tcp(host, port, timeout, local_address, socket_options)
        literal = _literal_ip(host)
        if literal is not None:
            addresses = _literal_addresses(host, literal, self._subject)
        else:
            try:
                if self._deadline is None:
                    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                else:
                    infos = call_within(
                        self._remaining(), socket.getaddrinfo, host, port, type=socket.SOCK_STREAM
                    )
            except TimeoutError as exc:
                raise httpcore.ConnectTimeout(str(exc)) from exc
            except (OSError, UnicodeError) as exc:
                raise httpcore.ConnectError(str(exc)) from exc
            addresses = _checked_addresses(host, infos, self._subject)
        if self._deadline is not None:
            addresses = addresses[:_MAX_CONNECT_ADDRESSES]
        last: typing.Optional[Exception] = None
        for address in addresses:
            step = timeout
            if self._deadline is not None:
                remaining = self._remaining()
                if remaining <= 0:
                    break
                step = remaining if timeout is None else min(timeout, remaining)
            try:
                return super().connect_tcp(address, port, step, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last = exc
        if last is None:
            raise httpcore.ConnectTimeout("The overall time limit ran out while connecting.")
        raise last

    def _remaining(self) -> float:
        assert self._deadline is not None
        return self._deadline - time.monotonic()


class _ClosingStream(httpcore.AsyncNetworkStream):
    """Closes the raw connection when a TLS handshake is cancelled: httpcore
    only closes it on an ``Exception``, and a cancelled handshake (a deadline)
    would otherwise leave the socket open until it is garbage collected."""

    def __init__(self, inner: httpcore.AsyncNetworkStream) -> None:
        self._inner = inner

    async def read(self, max_bytes, timeout=None):
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer, timeout=None):
        await self._inner.write(buffer, timeout)

    async def aclose(self):
        await self._inner.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        try:
            return await self._inner.start_tls(ssl_context, server_hostname, timeout)
        except BaseException:
            with anyio.CancelScope(shield=True):
                await self._inner.aclose()
            raise

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)


class _GuardedAsyncBackend(httpcore.AnyIOBackend):
    def __init__(self, subject: str, exempt_host: HostExemption) -> None:
        super().__init__()
        self._subject = subject
        self._exempt_host = exempt_host

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        if self._exempt_host is not None and self._exempt_host(host):
            return await super().connect_tcp(host, port, timeout, local_address, socket_options)
        try:
            # One budget covers resolving and connecting.
            with anyio.fail_after(timeout):
                literal = _literal_ip(host)
                if literal is not None:
                    addresses = _literal_addresses(host, literal, self._subject)
                else:
                    try:
                        infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
                    except (OSError, UnicodeError) as exc:
                        raise httpcore.ConnectError(str(exc)) from exc
                    addresses = _checked_addresses(host, infos, self._subject)
                stream = await self._connect_any(addresses, port, timeout, local_address, socket_options)
                return _ClosingStream(stream)
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc

    async def _connect_any(self, addresses, port, timeout, local_address, socket_options):
        """Start an attempt per checked address (the next one at once when the
        previous failed, otherwise after a short delay); the first connection
        wins and the rest are cancelled."""
        winner: typing.List[typing.Any] = []
        opened: typing.List[typing.Any] = []  # every stream made; this method owns them all
        errors: typing.List[Exception] = []
        exc_map = {
            TimeoutError: httpcore.ConnectTimeout,
            OSError: httpcore.ConnectError,
            anyio.BrokenResourceError: httpcore.ConnectError,
        }

        async def attempt(address: str, done: anyio.Event) -> None:
            try:
                with map_exceptions(exc_map):
                    with anyio.fail_after(timeout):
                        raw = await get_async_backend().connect_tcp(address, port, local_address)
                        stream = AnyIOStream(raw)
                        opened.append(stream)  # owned from here, before any checkpoint
                        for option in socket_options or []:
                            raw._raw_socket.setsockopt(*option)  # type: ignore[attr-defined]
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                errors.append(exc)
                return
            finally:
                done.set()
            if winner:
                return  # closed with the other unreturned streams
            winner.append(stream)
            group.cancel_scope.cancel()

        returned = False
        try:
            async with anyio.create_task_group() as group:
                for address in addresses:
                    done = anyio.Event()
                    group.start_soon(attempt, address, done)
                    with anyio.move_on_after(_CONNECT_ATTEMPT_DELAY):
                        await done.wait()
            if winner:
                returned = True
                return winner[0]
            raise errors[-1]
        finally:
            with anyio.CancelScope(shield=True):
                for stream in opened:
                    if not (returned and stream is winner[0]):
                        await stream.aclose()


def _default_limits() -> httpx.Limits:
    return httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0)


class GuardedTransport(httpx.HTTPTransport):
    """``httpx.HTTPTransport`` whose TCP connections go only to an address that
    passed the block rule at connect time. ``exempt_host`` lets a caller leave
    a host out of the check (it is called with the origin host)."""

    def __init__(
        self,
        subject: str = "URL",
        *,
        exempt_host: HostExemption = None,
        verify: typing.Union[bool, str] = True,
        trust_env: bool = True,
        limits: typing.Optional[httpx.Limits] = None,
        budget: typing.Optional[float] = None,
    ) -> None:
        """``budget`` (seconds, optional) bounds resolving plus connecting as a
        whole; without it each step keeps only its own timeout."""
        limits = limits or _default_limits()
        ctx = httpx.create_ssl_context(verify=verify, trust_env=trust_env)
        super().__init__(verify=ctx, trust_env=trust_env, limits=limits)
        self._pool.close()
        self._backend = _GuardedSyncBackend(subject, exempt_host, budget)
        self._pool = httpcore.ConnectionPool(
            ssl_context=ctx,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=True,
            http2=False,
            retries=0,
            network_backend=self._backend,
        )

    def abort_connections(self) -> None:
        """Shut down every socket this transport opened. A blocked read in
        another thread then fails at once (used for an overall deadline)."""
        self._backend.abort_connections()


def dev_loopback_exempt(host: str) -> bool:
    """``exempt_host`` for a tenant-set address that a developer points at a
    local service (a CRM on ``localhost``): loopback only, development only."""
    from app.config import settings

    if settings.environment != "development":
        return False
    lowered = (host or "").strip().lower()
    if lowered == "localhost":
        return True
    # An address literal only: a NAME starting with "127." resolves anywhere.
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def public_addresses(host: str, port: int, *, subject: str) -> typing.List[str]:
    """Where a non-HTTP connection (SMTP) to a tenant-set host may go: the
    addresses ``host`` resolves to, connected to as returned so a second lookup
    cannot swap in another address. Raises ``UrlGuardError`` when any of them
    is blocked (the ``GuardedTransport`` rule) and ``OSError`` when the name
    does not resolve. ``dev_loopback_exempt`` hosts are returned unchecked."""
    if dev_loopback_exempt(host):
        return [host]
    literal = _literal_ip(host)
    if literal is not None:
        return _literal_addresses(host, literal, subject)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except UnicodeError as exc:
        raise OSError(str(exc)) from exc
    try:
        return _checked_addresses(host, infos, subject)
    except httpcore.ConnectError as exc:
        raise OSError(str(exc)) from exc


def guarded_client(
    url: str,
    timeout: typing.Any,
    *,
    subject: str,
    transport: typing.Optional[httpx.BaseTransport] = None,
) -> httpx.Client:
    """A client for one call to the tenant-set ``url``: every connection goes
    only to an address that passes the block rule, and redirects are not
    followed. ``transport`` (tests) is used as given.

    Raises ``UrlGuardError`` before anything is sent when ``url`` is not
    https: these calls carry a stored key, and an address saved before the
    save-time check (or written straight to the database) must not send it
    in clear. A development loopback CRM is the one exception."""
    parts = urlparse(url or "")
    if parts.scheme != "https" and not dev_loopback_exempt(parts.hostname or ""):
        raise UrlGuardError(f"{subject} must use https://.")
    return httpx.Client(
        timeout=timeout,
        transport=transport
        if transport is not None
        else GuardedTransport(subject=subject, exempt_host=dev_loopback_exempt),
        follow_redirects=False,
    )


class GuardedAsyncTransport(httpx.AsyncHTTPTransport):
    """Async twin of ``GuardedTransport``."""

    def __init__(
        self,
        subject: str = "URL",
        *,
        exempt_host: HostExemption = None,
        verify: typing.Union[bool, str] = True,
        trust_env: bool = True,
        limits: typing.Optional[httpx.Limits] = None,
    ) -> None:
        limits = limits or _default_limits()
        ctx = httpx.create_ssl_context(verify=verify, trust_env=trust_env)
        super().__init__(verify=ctx, trust_env=trust_env, limits=limits)
        if not hasattr(self, "_pool"):  # the pool is replaced below: fail loudly if httpx renames it
            raise AttributeError("httpx transport has no _pool to replace")
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ctx,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            http1=True,
            http2=False,
            retries=0,
            network_backend=_GuardedAsyncBackend(subject, exempt_host),
        )
