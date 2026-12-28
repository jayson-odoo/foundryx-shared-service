"""What the server list would refuse, and adding a server to it.

Platform operators only (the routes carry the check): it reads every tenant's
``sql_database`` connections. No server name is logged or put in an error here.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.tenant import PLATFORM_TENANT_ID
from app.schemas.integration import ConnectionUpdateRequest
from app.services.integration_service import IntegrationService

from ..repositories.sql_host_repository import SqlHostRepository
from ..sql_source.errors import SqlHostMalformed, SqlHostNotFound, SqlHostRefused
from ..sql_source.host_guard import check_sql_host, host_and_port, list_entry
from ..sql_source.host_list import HOSTS, HostPolicy, SHIPPED, policy_of, policy_row, seed_policy_row, valid_entry

INTERNAL = "internal"
NOT_FOUND = "not_found"
NOT_A_SERVER = "not_a_server"
_NAMES_IN_MESSAGE = 10
_LOOKUPS = 16


@dataclass(frozen=True)
class NotListedView:
    connection_id: str
    connection_name: str
    workspace: str
    companies: Tuple[str, ...]
    server: str
    reason: str  # internal | not_found | not_a_server

    @property
    def in_use(self) -> bool:
        return bool(self.companies)


def named(views: Sequence[NotListedView]) -> str:
    names = [f'"{v.connection_name}" ({", ".join(v.companies) or v.workspace})' for v in views[:_NAMES_IN_MESSAGE]]
    more = len(views) - len(names)
    return ", ".join(names) + (f" and {more} more" if more > 0 else "") + "."


def _reason(host: str, port: int, policy: HostPolicy) -> Optional[str]:
    """Why ``policy`` would stop this server once refusing is on, or None. A
    name that does not resolve now counts: where it points is not known."""
    try:
        check_sql_host(host, port, resolve_strict=True, policy=replace(policy, refuse=True, readable=True))
    except SqlHostMalformed:
        return NOT_A_SERVER
    except SqlHostRefused:
        return INTERNAL
    except SqlHostNotFound:
        return NOT_FOUND
    return None


class SqlHostService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = SqlHostRepository(db)

    def _policy(self) -> HostPolicy:
        row = policy_row(self.db)
        return SHIPPED if row is None else policy_of(row.config_json)

    def not_listed(self, policy: Optional[HostPolicy] = None) -> List[NotListedView]:
        """Every saved connection that refusing would stop."""
        policy = policy or self._policy()
        companies: Dict[Tuple[str, str], Set[str]] = defaultdict(set)
        for tenant_id, connection_id, company in self.repo.uses():
            companies[(tenant_id, connection_id)].add(company)
        rows = []
        for conn, workspace in self.repo.connections():
            target = host_and_port(conn.config_json or {})
            if target is not None:
                rows.append((conn, workspace, target))
        targets = sorted({target for _conn, _workspace, target in rows})
        if not targets:
            return []
        with ThreadPoolExecutor(max_workers=min(_LOOKUPS, len(targets))) as pool:
            reasons = dict(zip(targets, pool.map(lambda t: _reason(t[0], t[1], policy), targets)))
        return [
            NotListedView(
                connection_id=conn.id,
                connection_name=conn.name,
                workspace=workspace,
                companies=tuple(sorted(companies[(conn.tenant_id, conn.id)])),
                # What makes a text not one server must stay visible.
                server=f"{target[0]}:{target[1]}" if reasons[target] == NOT_A_SERVER else list_entry(*target),
                reason=reasons[target],
            )
            for conn, workspace, target in rows
            if reasons[target]
        ]

    def change_refusal(self, before: Dict[str, Any], after: Dict[str, Any]) -> Optional[str]:
        """Why ``after`` may not be saved over ``before``: it would stop a
        connection in use that works today. None = it may."""
        new = policy_of(after)
        if not new.refuse:
            return None
        blocked = [view for view in self.not_listed(new) if view.in_use]
        old = policy_of(before) if before else SHIPPED
        if blocked and old.refuse and old.readable:
            already = {view.connection_id for view in self.not_listed(old)}
            blocked = [view for view in blocked if view.connection_id not in already]
        if not blocked:
            return None
        return "Not saved. These connections in use are not on the list: " + named(blocked)

    def allow(self, connection_id: str, server: str, *, actor_id: Optional[str]) -> None:
        """Put the saved server of one connection on the list. The server comes
        from the connection; ``server`` is what the operator saw, and a tenant
        may have changed the connection since."""
        conn = self.repo.connection(connection_id)
        target = host_and_port(conn.config_json or {}) if conn is not None else None
        if target is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found.")
        entry = list_entry(*target)
        if entry != server:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "The server of this connection was changed. Check the new one before you allow it."
            )
        seed_policy_row(self.db)
        row = policy_row(self.db)
        self.db.refresh(row, with_for_update=True)  # two operators pressing Allow both land
        policy = policy_of(row.config_json)
        if not policy.readable:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "The list holds something that cannot be read. Open Configuration and save it."
            )
        reason = _reason(target[0], target[1], policy)
        if reason is None:
            return
        if reason == NOT_FOUND:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This server name was not found, so it is not known where it points."
            )
        if reason == NOT_A_SERVER or not valid_entry(entry):
            raise HTTPException(
                status.HTTP_409_CONFLICT, "This is not one server name or address. Correct the connection first."
            )
        hosts = "\n".join((*policy.entries, entry))
        IntegrationService(self.db).update(
            PLATFORM_TENANT_ID, row.id, ConnectionUpdateRequest(config={HOSTS: hosts}), actor_id=actor_id
        )
