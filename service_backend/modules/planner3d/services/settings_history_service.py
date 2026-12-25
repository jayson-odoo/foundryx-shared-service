"""The Designer settings' History view: its pages, and the Excel file of the same rows."""
from __future__ import annotations

from typing import List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.datetime_display import dmy_date_time
from app.excel_export import build_xlsx
from app.schemas.filters import FilterGroup
from app.services.filter_translator import FilterError, translate_filter

from .. import schemas
from ..models import P3SettingsEvent
from ..repositories import settings_history_repository as repo
from .errors import P3Error

EXPORT_LIMIT = 10_000
HEADINGS = {
    "at": "When", "who": "Who", "onBehalfOf": "On behalf of", "action": "Action", "from": "From", "to": "To",
}


def _bad(message: str) -> P3Error:
    return P3Error(422, "invalid_query", message)


def _query(db: Session, tenant_id: str, *, search, sort_by, sort_dir, group: Optional[FilterGroup], ids=None):
    if sort_by and sort_by not in repo.SORT_COLUMNS:
        raise _bad(f"Cannot sort by {sort_by}.")
    try:
        clause = translate_filter(group, repo.FILTER_COLUMNS) if group else None
    except FilterError as exc:
        raise _bad(str(exc)) from exc
    return repo.query(db, tenant_id, search=search, clause=clause, sort_by=sort_by,
                      sort_desc=sort_dir != "asc", ids=ids)


def page(
    db: Session, tenant_id: str, page_index: int, page_size: int, *,
    search: Optional[str], sort_by: Optional[str], sort_dir: str, filter_json: Optional[str],
) -> schemas.SettingsHistoryPage:
    try:
        group = FilterGroup.model_validate_json(filter_json) if filter_json else None
    except ValueError as exc:
        raise _bad("Invalid filter.") from exc
    rows, total = repo.page(
        _query(db, tenant_id, search=search, sort_by=sort_by, sort_dir=sort_dir, group=group), page_index, page_size,
    )
    here = repo.existing_connections(
        db, tenant_id, [i for e in rows for i in (e.old_connection_id, e.new_connection_id)],
    )

    def link(connection_id: Optional[str]) -> Optional[str]:
        return connection_id if connection_id in here else None

    return schemas.SettingsHistoryPage(total=total, data=[
        schemas.SettingsHistoryItem(
            id=e.id, at=e.created_at, who=e.who, onBehalfOf=e.on_behalf_of, action=e.action,
            from_=e.old_value, to=e.new_value,
            fromConnectionId=link(e.old_connection_id), toConnectionId=link(e.new_connection_id),
        )
        for e in rows
    ])


def _cells(e: P3SettingsEvent, columns: List[str], zone: ZoneInfo) -> List[str]:
    values = {
        "at": dmy_date_time(e.created_at, zone), "who": e.who, "onBehalfOf": e.on_behalf_of, "action": e.action,
        "from": e.old_value, "to": e.new_value,
    }
    return [values[c] or "-" for c in columns]


def export(db: Session, tenant_id: str, body: schemas.SettingsHistoryExport) -> bytes:
    rows, total = repo.page(
        _query(db, tenant_id, search=body.search, sort_by=body.sortBy, sort_dir=body.sortDir, group=body.filter,
               ids=body.ids),
        0, EXPORT_LIMIT,
    )
    if total > EXPORT_LIMIT:
        raise P3Error(422, "too_many_rows", f"One file holds {EXPORT_LIMIT:,} rows. Filter the list first.")
    zone = ZoneInfo(body.timezone)
    return build_xlsx("History", [HEADINGS[c] for c in body.columns], [_cells(e, body.columns, zone) for e in rows])
