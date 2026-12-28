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

The list of servers that may be internal, and whether anything else internal is
refused, are saved by a platform operator (``host_list``) and read again before
every connection. An entry matches the typed host exactly; its resolved address
typed as a literal is not covered. While refusing is off a server that is not on
the list connects by name with no check, as it did before this guard, and one
log line per connection and process marks an internal one (no host in it); the entry's own page lists all
of them.
"""
from __future__ import annotations

import ipaddress
import logging
import re
import socket
from typing import Any, Dict, List, Optional, Set, Tuple

from app.database import release_read_transactions
from app.services.url_guard import _is_blocked_ip, call_within

from .errors import SqlHostMalformed, SqlHostNotFound, SqlHostRefused, SqlSourceError
from .host_list import SERVER_NAME, HostPolicy, load_policy, parse_entry

logger = logging.getLogger("foundryx.autocount")

INTERNAL_HOST = "The database host points at a private or internal address."
UNREACHABLE = "The database server could not be reached. Check the host and port."
MALFORMED_HOST = "The database host must be one server name or address."
LIST_UNREADABLE = "The list of allowed servers could not be read, so this server is refused. Try again."
RESOLVE_TIMEOUT_SECONDS = 5.0
_INSTANCE = re.compile(r"\\[A-Za-z0-9_$#-]+")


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


def host_and_port(config: Dict[str, Any]) -> Optional[Tuple[str, int]]:
    """The typed server and port of a ``sql_database`` connection, the port
    falling back to the dialect's own; None when no server is typed."""
    from .runtime import DIALECTS

    host = str((config or {}).get("host") or "").strip()
    if not host:
        return None
    entry = DIALECTS.get(str((config or {}).get("dbType") or "").strip().lower())
    port = entry[1] if entry else 0
    raw_port = str((config or {}).get("port") or "").strip()
    if raw_port.isascii() and raw_port.isdigit():
        port = int(raw_port)
    return host, port


def list_entry(host: str, port: int) -> str:
    """How ``host`` and ``port`` are written on the list."""
    name = _bare(split_instance(host)[0])
    return f"[{name}]:{port}" if ":" in name else f"{name}:{port}"


def _allowed(name: str, port: int, policy: HostPolicy) -> bool:
    for raw in policy.entries:
        host, allowed_port, ok = parse_entry(raw)
        if ok and host and host == name and (allowed_port is None or allowed_port == port):
            return True
    return False


def _literal(name: str) -> Optional[ipaddress._BaseAddress]:
    try:
        return ipaddress.ip_address(name)
    except ValueError:
        return None


def _require_one_server(host: str) -> None:
    """A driver may read more than one server, or an address scope, out of a
    host text (libpq takes a comma separated list), so only a plain name or
    address, with an optional instance, is judged and handed over."""
    name, instance = split_instance(host.strip())
    bare = _bare(name)
    if "%" in bare or not (SERVER_NAME.fullmatch(bare) or _literal(bare)) or (instance and not _INSTANCE.fullmatch(instance)):
        raise SqlHostMalformed(MALFORMED_HOST)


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


def _strict_address(name: str, port: int, *, resolve_strict: bool) -> Optional[str]:
    """The checked address of a server that is not on the list."""
    if name == "localhost" or name.endswith(".localhost"):
        raise SqlHostRefused(INTERNAL_HOST)
    literal = _literal(name)
    if literal is not None:
        if _is_blocked_ip(literal):
            raise SqlHostRefused(INTERNAL_HOST)
        return str(literal)
    try:
        addresses = _resolve(name, port)
    except OSError:
        if resolve_strict:
            raise SqlHostNotFound(UNREACHABLE) from None
        return None
    for addr in addresses:
        ip = _literal(addr)
        if ip is None or _is_blocked_ip(ip):
            raise SqlHostRefused(INTERNAL_HOST)
    # A stable pick so the cached engine's fingerprint does not flip on a
    # round-robin answer.
    return sorted(addresses)[0]


# (connection id, server, port) looked at in this process while refusing is off.
_looked_at: Set[Tuple[str, str, int]] = set()


def _mark(ref: str, host: str, name: str, port: int) -> None:
    """One log line for a connection that refusing would stop. Looked up once
    per connection and process, so it adds no wait to the next ones."""
    if not ref or (ref, name, port) in _looked_at:
        return
    _looked_at.add((ref, name, port))
    try:
        _require_one_server(host)
        _strict_address(name, port, resolve_strict=False)
    except SqlHostRefused:
        logger.warning(
            "autocount connection %s uses a server inside our network that is not on the list (refusing is off)", ref
        )


def check_sql_host(
    host: str, port: int, *, resolve_strict: bool, policy: Optional[HostPolicy] = None, ref: str = ""
) -> Optional[str]:
    """The address to connect to for ``host`` (``server`` part only), or None
    to connect by name: a server on the list, a name not resolved at save, or
    any server while refusing is off.

    With refusing on it raises ``SqlHostRefused`` when the host is not one plain
    server, or is, or resolves to, a blocked address, and ``SqlHostNotFound`` when ``resolve_strict`` and
    the name does not resolve. ``policy`` defaults to the saved one."""
    name = _bare(split_instance(host)[0])
    if policy is None:
        policy = load_policy()
    if policy.refuse:
        _require_one_server(host)
    if _allowed(name, port, policy):
        return None
    if not policy.refuse:
        _mark(ref, host, name, port)
        return None
    try:
        return _strict_address(name, port, resolve_strict=resolve_strict)
    except SqlHostRefused:
        if policy.readable:
            raise
        raise SqlHostRefused(LIST_UNREADABLE) from None


def connect_target(host: str, port: int, db_type: str, *, ref: str = "") -> Tuple[str, Dict[str, str]]:
    """(host for the URL, extra URL query) so the driver connects only to the
    checked address. PostgreSQL keeps the typed name as ``host`` (TLS and SNI
    routing of hosted databases need it) and connects to ``hostaddr`` (libpq
    then does no lookup of its own). The other drivers get the checked address
    in place of the name (instance suffix kept). A server on the list, or any
    server while refusing is off, connects by name."""
    # A connection follows, so the caller's read ends here already: reading the
    # list needs a pool slot of its own, and a full pool would read as "refuse".
    release_read_transactions()
    address = check_sql_host(host, port, resolve_strict=True, ref=ref)
    if address is None or address == _bare(host):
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


def name_not_found(config: Dict[str, Any]) -> bool:
    """Whether the connection's server name does not resolve (the release check
    tells a missing name from a server that does not answer)."""
    target = host_and_port(config)
    if target is None:
        return False
    name = _bare(split_instance(target[0])[0])
    if _literal(name) is not None:
        return False
    try:
        _resolve(name, target[1])
    except OSError:
        return True
    return False
