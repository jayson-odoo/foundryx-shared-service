"""The list of AutoCount servers inside our network, and its switch.

One row of ``connections`` in the PLATFORM tenant (provider
``autocount_sql_hosts``) holds both, so a platform operator edits them on
Settings > Integrations and no deploy or restart is needed: ``load_policy``
reads the row again before every connection, in every process.

- No row yet: the relay name only, refusing is off (what ships).
- The row cannot be read: what this process read last still counts. A
  remembered "off" counts for 10 minutes after that read (``OFF_REMEMBERED_S``),
  then servers not on the remembered list are refused. A remembered "on" has no
  limit. A change saved after that read is not seen until a read works again, so
  for up to those 10 minutes an older "off" can outlive a newly saved "on".
- Nothing read yet, or the row holds something this code does not know: the
  relay name only, refusing is ON.

A row in any other tenant is never read.
"""
from __future__ import annotations

import ipaddress
import itertools
import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.integrations.base import FieldProblem, TestResult
from app.models.connection import CONNECTION_STATUS_UNVERIFIED, Connection
from app.models.tenant import PLATFORM_TENANT_ID

logger = logging.getLogger("foundryx.autocount")

SQL_HOSTS_PROVIDER_KEY = "autocount_sql_hosts"
SQL_HOSTS_CONNECTION_TYPE = "autocount_servers"
# Short enough for the heading on a phone.
TITLE = "AutoCount servers"
# The name it first shipped with; ``rename_shipped_entry`` replaces it.
_FIRST_TITLE = "AutoCount servers inside our network"
# The pinned compose gateway, where the SQL relay listens
# (documentation/ops/sorento-sql-relay.md).
RELAY_HOST = "host.docker.internal"
HOSTS = "hosts"
REFUSE = "refuse"
ON, OFF = "on", "off"
MAX_ENTRIES = 500

SERVER_NAME = re.compile(r"[a-z0-9_]([a-z0-9._-]{0,251}[a-z0-9_])?")


@dataclass(frozen=True)
class HostPolicy:
    entries: Tuple[str, ...]
    refuse: bool
    readable: bool = True


SHIPPED = HostPolicy((RELAY_HOST,), refuse=False)
UNREADABLE = HostPolicy((RELAY_HOST,), refuse=True, readable=False)


def split_entries(text: str) -> Tuple[str, ...]:
    return tuple(line.strip() for line in text.splitlines() if line.strip())


def parse_entry(raw: str) -> Tuple[str, Optional[int], bool]:
    """(host, port or None, well formed) of one entry: ``name``, ``name:port``,
    a bare IPv6 address or ``[v6]:port``."""
    entry = raw.strip().lower()
    port_text = ""
    if entry.startswith("["):
        host, closed, rest = entry[1:].partition("]")
        if not closed or (rest and not rest.startswith(":")):
            return "", None, False
        port_text = rest[1:]
    elif entry.count(":") == 1:
        host, _, port_text = entry.partition(":")
        if not port_text:
            return "", None, False
    else:
        host = entry  # a name, or a bare IPv6 address
    host = host.rstrip(".")
    if not port_text:
        return host, None, True
    if not (port_text.isascii() and port_text.isdigit()):
        return "", None, False
    return host, int(port_text), True


def valid_entry(raw: str) -> bool:
    host, port, ok = parse_entry(raw)
    if not ok or (port is not None and not 1 <= port <= 65535):
        return False
    if ":" in host:
        try:
            return ipaddress.ip_address(host).version == 6
        except ValueError:
            return False
    return SERVER_NAME.fullmatch(host) is not None


def policy_of(config: Any) -> HostPolicy:
    """The policy a saved row stands for; ``UNREADABLE`` when it is not one."""
    if not isinstance(config, dict):
        return UNREADABLE
    hosts, refuse = config.get(HOSTS), config.get(REFUSE)
    if not isinstance(hosts, str) or refuse not in (ON, OFF):
        return UNREADABLE
    return HostPolicy(split_entries(hosts), refuse=refuse == ON)


def policy_row(db: Session) -> Optional[Connection]:
    return (
        db.query(Connection)
        .filter(Connection.tenant_id == PLATFORM_TENANT_ID, Connection.provider == SQL_HOSTS_PROVIDER_KEY)
        .order_by(Connection.is_active.desc(), Connection.created_at, Connection.id)
        .first()
    )


_session_factory: Optional[Callable[[], Session]] = None
# How long a remembered "off" is trusted when the list cannot be read.
OFF_REMEMBERED_S = 600
_clock = time.monotonic


@dataclass(frozen=True)
class _Read:
    policy: HostPolicy
    # Threads read side by side: the read that STARTED last is the one kept.
    order: int
    started_at: float


# What this process read last, whatever it was; None = nothing yet.
_last_read: Optional[_Read] = None
_read_order = itertools.count(1)
_last_read_lock = threading.Lock()


def set_session_factory(factory: Optional[Callable[[], Session]]) -> None:
    """Where ``load_policy`` opens its session; None = the app's own database.
    The test suite binds its database here (a driver thread has no ``get_db``)."""
    global _session_factory, _last_read
    _session_factory = factory
    _last_read = None


def _remembered() -> Tuple[HostPolicy, str]:
    """The policy when the list cannot be read, and what the log says of it."""
    last = _last_read
    if last is None:
        return UNREADABLE, "refusing internal servers"
    if last.policy.refuse or _clock() - last.started_at < OFF_REMEMBERED_S:
        return last.policy, "using the list read last"
    return replace(last.policy, refuse=True, readable=False), "the list read last is too old, refusing servers not on it"


def load_policy() -> HostPolicy:
    """The policy as saved right now, or as remembered when reading fails. Its own
    short session: the caller may be a worker thread, or hold a transaction that
    began before the last save."""
    global _last_read
    order, started_at = next(_read_order), _clock()
    try:
        factory = _session_factory
        if factory is None:
            from app.database import SessionLocal as factory
        db = factory()
        try:
            row = policy_row(db)
            policy = SHIPPED if row is None else policy_of(row.config_json)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001 - what is remembered, else refuse
        policy, said = _remembered()
        logger.error("autocount server list could not be read (%s): %s", type(exc).__name__, said)
        return policy
    with _last_read_lock:
        if _last_read is None or order > _last_read.order:
            _last_read = _Read(policy, order, started_at)
    return policy


def seed_policy_row(db: Session) -> bool:
    """Add the entry, refusing off, when it is missing. Never edits one."""
    if policy_row(db) is not None:
        return False
    db.add(
        Connection(
            tenant_id=PLATFORM_TENANT_ID,
            provider=SQL_HOSTS_PROVIDER_KEY,
            type=SQL_HOSTS_CONNECTION_TYPE,
            name=TITLE,
            config_json={HOSTS: RELAY_HOST, REFUSE: OFF},
            credentials_json="",
            status=CONNECTION_STATUS_UNVERIFIED,
        )
    )
    db.flush()
    return True


def rename_shipped_entry(db: Session) -> None:
    """Shorten the first shipped name on deploy. A name somebody typed stays."""
    db.query(Connection).filter(
        Connection.tenant_id == PLATFORM_TENANT_ID,
        Connection.provider == SQL_HOSTS_PROVIDER_KEY,
        Connection.name == _FIRST_TITLE,
    ).update({Connection.name: TITLE}, synchronize_session=False)


class SqlHostListProvider:
    """The entry on Settings > Integrations. Platform tenant only."""

    provider = SQL_HOSTS_PROVIDER_KEY
    type = SQL_HOSTS_CONNECTION_TYPE
    title = TITLE
    description = "The servers inside our network that a company's AutoCount connection may use."
    icon = "database"
    platform_only = True
    test_label = "Check connections"
    test_target = None
    test_needs_context = True

    def fields(self) -> List[Dict[str, Any]]:
        return [
            {
                "key": HOSTS,
                "label": "Allowed servers",
                "type": "textarea",
                "required": False,
                "defaultValue": RELAY_HOST,
                "placeholder": "sql.example.test:1433",
            },
            {
                "key": REFUSE,
                "label": "Refuse servers that are not on the list",
                "type": "select",
                "required": True,
                "defaultValue": OFF,
                "options": [{"value": OFF, "label": "Off"}, {"value": ON, "label": "On"}],
            },
        ]

    def validate_config(self, config: Dict[str, Any]) -> Optional[str]:
        if config.get(REFUSE) not in (ON, OFF):
            return FieldProblem(REFUSE, "Choose On or Off for refusing servers that are not on the list.")
        hosts = config.get(HOSTS)
        if not isinstance(hosts, str):
            return FieldProblem(HOSTS, "Enter the allowed servers, one per line.")
        if len(split_entries(hosts)) > MAX_ENTRIES:
            return FieldProblem(HOSTS, f"The list can hold {MAX_ENTRIES} servers.")
        for number, line in enumerate(hosts.splitlines(), start=1):
            if line.strip() and not valid_entry(line):
                return FieldProblem(HOSTS, f"Line {number} is not a server or server:port.")
        return None

    def check_change(self, db: Session, before: Dict[str, Any], after: Dict[str, Any]) -> Optional[str]:
        """The switch goes on (or a server comes off the list while it is on)
        only when no connection in use would stop working."""
        from ..services.sql_host_service import SqlHostService

        problem = SqlHostService(db).change_refusal(before, after)
        if not problem:
            return None
        return FieldProblem(HOSTS if before.get(REFUSE) == ON else REFUSE, problem)

    def check_disconnect(self, config: Dict[str, Any]) -> Optional[str]:
        """Without the entry nothing is refused, so removing it while the switch
        is on would turn it off with no record of that choice."""
        if policy_of(config).refuse:
            return "Turn off refusing servers that are not on the list before you disconnect this."
        return None

    def test(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        target: Optional[str] = None,
        *,
        db: Session,
        tenant_id: str,
    ) -> TestResult:
        from ..services.sql_host_service import SqlHostService, named

        blocked = [view for view in SqlHostService(db).not_listed() if view.in_use]
        if blocked:
            return TestResult(ok=False, message="Connections in use that are not on the list: " + named(blocked))
        return TestResult(ok=True, message="Every connection in use is on the list or outside our network.")
