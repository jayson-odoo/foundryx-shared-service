"""The Designer settings' history: one tenant's rows, paged, searched, sorted and filtered. Read-only."""
from __future__ import annotations

from typing import Any, Collection, Dict, List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Query, Session

from app.models.connection import Connection

from ..models import P3SettingsEvent as Event

SORT_COLUMNS: Dict[str, Any] = {
    "at": Event.created_at,
    "who": Event.who,
    "onBehalfOf": Event.on_behalf_of,
    "action": Event.action,
    "from": Event.old_value,
    "to": Event.new_value,
}
FILTER_COLUMNS: Dict[str, Any] = {k: SORT_COLUMNS[k] for k in ("at", "who", "onBehalfOf", "action")}
_SEARCHED = (Event.who, Event.on_behalf_of, Event.action, Event.old_value, Event.new_value)


def query(
    db: Session,
    tenant_id: str,
    *,
    search: Optional[str] = None,
    clause: Any = None,
    sort_by: Optional[str] = None,
    sort_desc: bool = True,
    ids: Optional[Collection[str]] = None,
) -> Query:
    q = db.query(Event).filter(Event.tenant_id == tenant_id)
    if ids:
        q = q.filter(Event.id.in_(list(ids)))
    if clause is not None:
        q = q.filter(clause)
    term = (search or "").strip()
    if term:
        q = q.filter(or_(*(c.icontains(term, autoescape=True) for c in _SEARCHED)))
    column = SORT_COLUMNS[sort_by] if sort_by else Event.created_at
    primary = column.desc() if sort_desc else column.asc()
    return q.order_by(primary.nulls_last(), Event.created_at.desc(), Event.id.desc())


def page(q: Query, page_index: int, page_size: int) -> Tuple[List[Event], int]:
    total = q.order_by(None).count()
    return q.offset(page_index * page_size).limit(page_size).all(), total


def existing_connections(db: Session, tenant_id: str, ids: Collection[Optional[str]]) -> Set[str]:
    wanted = {i for i in ids if i}
    if not wanted:
        return set()
    rows = db.query(Connection.id).filter(Connection.tenant_id == tenant_id, Connection.id.in_(wanted))
    return {r[0] for r in rows}
