"""Egress guard for the AutoCount SQL source host (FOSS-22).

Every HTTP client of the platform goes through ``app.services.url_guard``; the
SQL source connects with a database driver instead, so the same block rule is
applied here to the tenant-typed ``host``:

- at SAVE (``SqlDatabaseProvider.validate_config``): a literal or resolved
  internal address is refused; a name that does not resolve yet is accepted
  (offline CI, a name created later), like ``url_guard.assert_deliverable``;
- right before CONNECTING (``runtime.build_url``, shared by the Test button
  engine and the cached run engine): the name is resolved once, every address
  is checked, and the driver is given the checked address (PostgreSQL as
  libpq ``hostaddr``, keeping the name for TLS and SNI), so a second lookup by
  the driver cannot swap in an internal one (DNS rebinding). A name that does
  not resolve is not handed to the driver.

The block rule is ``url_guard._is_blocked_ip`` (private, loopback, link-local
incl. the 169.254.169.254 metadata address, reserved, shared address space,
IPv4-mapped IPv6), so the SQL source and the HTTP clients cannot drift apart.

``AUTOCOUNT_SQL_ALLOWED_HOSTS`` (operator setting, never tenant-editable) lists
host names, or ``host:port`` pairs, that may point at a private address: the
production SQL relay is ``host.docker.internal`` (the pinned compose gateway,
documentation/ops/sorento-sql-relay.md). An entry matches the typed host
exactly; its resolved address typed as a literal is still refused.
"""
from __future__ import annotations

import ipaddress
import socket
from typing import Dict, List, Optional, Tuple

from app.config import settings
from app.services.url_guard import _is_blocked_ip, call_within

from .errors import SqlSourceError

INTERNAL_HOST = "The database host points at a private or internal address."
UNREACHABLE = "The database server could not be reached. Check the host and port."
RESOLVE_TIMEOUT_SECONDS = 5.0


def split_instance(host: str) -> Tuple[str, str]:
    """``server\\INSTANCE`` -> (``server``, ``\\INSTANCE``); the instance part
    is kept verbatim for the driver."""
    name, sep, instance = host.partition("\\")
    return name, (sep + instance) if sep else ""


def _bare(name: str) -> str:
    name = name.strip().lower()
    if name.startswith("[") and name.endswith("]"):
        name = name[1:-1]
    return name.rstrip(".")


def _entry(raw: str) -> Tuple[str, Optional[int], bool]:
    """(host, port or None, well formed) of one allowlist entry: ``name``,
    ``name:port``, a bare IPv6 address or ``[v6]:port``."""
    entry = raw.strip().lower()
    port_text = ""
    if entry.startswith("["):
        host, closed, rest = entry[1:].partition("]")
        if not closed or (rest and not rest.startswith(":")):
            return "", None, False
        port_text = rest[1:]
    elif entry.count(":") == 1:
        host, _, port_text = entry.partition(":")
    else:
        host = entry  # a name, or a bare IPv6 address
    if not port_text:
        return _bare(host), None, True
    if not port_text.isdigit():
        return "", None, False
    return _bare(host), int(port_text), True


def _allowed(name: str, port: int) -> bool:
    for raw in settings.autocount_sql_allowed_hosts_list:
        host, allowed_port, ok = _entry(raw)
        if ok and host and host == name and (allowed_port is None or allowed_port == port):
            return True
    return False


def _literal(name: str) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(name)
    except ValueError:
        return None


def _resolve(name: str, port: int) -> List[str]:
    """The addresses ``name`` resolves to, in resolver order, de-duplicated.
    Raises ``OSError`` when it does not resolve."""
    try:
        infos = call_within(RESOLVE_TIMEOUT_SECONDS, socket.getaddrinfo, name, port, type=socket.SOCK_STREAM)
    except (TimeoutError, UnicodeError) as exc:
        raise OSError(str(exc)) from exc
    out: List[str] = []
    for info in infos or []:
        addr = str(info[4][0]).split("%", 1)[0]
        if addr not in out:
            out.append(addr)
    if not out:
        raise OSError("no address")
    return out


def check_sql_host(host: str, port: int, *, resolve_strict: bool) -> Optional[str]:
    """The address to connect to for ``host`` (``server`` part only), or None
    to connect by name (an allowlisted host, or a name not resolved at save).

    Raises ``SqlSourceError`` with ``INTERNAL_HOST`` when the host is, or
    resolves to, a blocked address, and with ``UNREACHABLE`` when
    ``resolve_strict`` and the name does not resolve."""
    name = _bare(split_instance(host)[0])
    if _allowed(name, port):
        return None
    if name == "localhost" or name.endswith(".localhost"):
        raise SqlSourceError(INTERNAL_HOST)
    literal = _literal(name)
    if literal is not None:
        if _is_blocked_ip(literal):
            raise SqlSourceError(INTERNAL_HOST)
        return str(literal)
    try:
        addresses = _resolve(name, port)
    except OSError:
        if resolve_strict:
            raise SqlSourceError(UNREACHABLE) from None
        return None
    for addr in addresses:
        ip = _literal(addr)
        if ip is None or _is_blocked_ip(ip):
            raise SqlSourceError(INTERNAL_HOST)
    # A stable pick so the cached engine's fingerprint does not flip on a
    # round-robin answer.
    return sorted(addresses)[0]


def connect_target(host: str, port: int, db_type: str) -> Tuple[str, Dict[str, str]]:
    """(host for the URL, extra URL query) so the driver connects only to the
    checked address. PostgreSQL keeps the typed name as ``host`` (TLS and SNI
    routing of hosted databases need it) and connects to ``hostaddr`` (libpq
    then does no lookup of its own). The other drivers get the checked address
    in place of the name (instance suffix kept). An allowlisted host connects
    by name."""
    address = check_sql_host(host, port, resolve_strict=True)
    if address is None or address == _bare(split_instance(host)[0]):
        return host, {}
    if db_type == "postgresql":
        return host, {"hostaddr": address}
    instance = split_instance(host)[1]
    if ":" in address and not instance:
        return address, {}  # URL.create brackets an IPv6 host itself
    return address + instance, {}


def save_error(host: str, port: int) -> Optional[str]:
    """The save-time refusal text for ``host``, or None when it may be saved."""
    try:
        check_sql_host(host, port, resolve_strict=False)
    except SqlSourceError as exc:
        return exc.message
    return None
