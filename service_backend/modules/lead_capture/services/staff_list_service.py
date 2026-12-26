"""Staff Sources and Leads lists (plan 64 L-C, AC-64-05/53).

Server-side search, filter, sort and paging (owner rule: a sort runs on the
server, not the loaded page). Every query is tenant-scoped from the signed-in
user (AC-64-70). Lead answers are Fernet at rest; a list page decrypts only
the rows it returns, and only to show the name.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from app.secrets import decrypt_secret

from .. import schemas
from ..models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    DELIVERY_SUCCESS,
    LcDelivery,
    LcLead,
    LcSource,
    LcWebhookEndpoint,
)
from .leadgen_service import lead_item
from .read_service import ReadError, _bounded_utc, delivery_item, source_item

logger = logging.getLogger(__name__)

MAX_PAGE_SIZE = 200
RECENT_DAYS = 7


def _page(page: int, page_size: int):
    size = max(1, min(int(page_size or 25), MAX_PAGE_SIZE))
    return max(0, int(page or 0)) * size, size


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").lower() + "%"


def _multi(values: Optional[Sequence[str]]) -> List[str]:
    out: List[str] = []
    for value in values or []:
        for part in str(value).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


# ── sources ─────────────────────────────────────────────────────────────────

_SOURCE_SORT = {
    "name": LcSource.name,
    "platform": LcSource.platform,
    "pageName": LcSource.account_name,
    "status": LcSource.status,
    "lastLeadAt": LcSource.last_lead_at,
    "createdAt": LcSource.created_at,
}


def list_sources(
    db: Session,
    tenant_id: str,
    *,
    search: Optional[str] = None,
    statuses: Optional[Sequence[str]] = None,
    platforms: Optional[Sequence[str]] = None,
    sort: Optional[str] = None,
    order: str = "desc",
    page: int = 0,
    page_size: int = 25,
) -> schemas.StaffSourcePage:
    since = datetime.now(timezone.utc) - timedelta(days=RECENT_DAYS)
    recent = (
        db.query(LcLead.source_id.label("source_id"), func.count(LcLead.id).label("n"))
        .filter(LcLead.tenant_id == tenant_id, LcLead.received_at >= since, LcLead.is_test.is_(False))
        .group_by(LcLead.source_id)
        .subquery()
    )
    leads7d = func.coalesce(recent.c.n, 0)
    q = (
        db.query(LcSource, leads7d.label("leads7d"))
        .outerjoin(recent, recent.c.source_id == LcSource.id)
        .filter(LcSource.tenant_id == tenant_id)
    )
    if search and search.strip():
        pattern = _like(search.strip())
        q = q.filter(
            or_(
                func.lower(LcSource.name).like(pattern, escape="\\"),
                func.lower(func.coalesce(LcSource.account_name, "")).like(pattern, escape="\\"),
            )
        )
    status_list = _multi(statuses)
    if status_list:
        q = q.filter(LcSource.status.in_(status_list))
    platform_list = _multi(platforms)
    if platform_list:
        q = q.filter(LcSource.platform.in_(platform_list))
    total = q.count()
    offset, size = _page(page, page_size)
    if sort == "needsMapping":
        # A JSON map's size has no portable SQL sort; a tenant has few
        # sources, so this one column sorts the whole (filtered) set here.
        everything = q.all()
        everything.sort(key=lambda r: r[0].id)
        everything.sort(key=lambda r: len(r[0].needs_mapping_json or {}), reverse=order != "asc")
        rows = everything[offset: offset + size]
    else:
        column = leads7d if sort == "leads7d" else _SOURCE_SORT.get(sort or "", LcSource.created_at)
        primary = column.asc() if order == "asc" else column.desc()
        rows = q.order_by(primary, LcSource.id.asc()).offset(offset).limit(size).all()
    data = [schemas.StaffSourceItem(**source_item(src).model_dump(), leads7d=int(n or 0)) for src, n in rows]
    return schemas.StaffSourcePage(data=data, total=total)


# ── leads ───────────────────────────────────────────────────────────────────

_LEAD_SORT = {
    "receivedAt": LcLead.received_at,
    "sourceName": LcSource.name,
    "platform": LcLead.platform,
    "formName": LcLead.form_name,
    "email": LcLead.email,
    "phone": LcLead.phone_e164,
    "isTest": LcLead.is_test,
}


def _parse_day(value: Optional[str], end: bool = False) -> Optional[datetime]:
    if not value:
        return None
    try:
        day = datetime.fromisoformat(value.replace("Z", "+00:00"))
        day = _bounded_utc(day if day.tzinfo else day.replace(tzinfo=timezone.utc))
    except (ValueError, OverflowError):
        raise ReadError(422, "invalid_date", "Dates must look like 2026-11-15.") from None
    if end and len(value) <= 10:
        day = day + timedelta(days=1)  # whole end day included
    return day


def _lead_name(lead: LcLead) -> Optional[str]:
    if not lead.fields_encrypted or lead.purged_at is not None:
        return None
    try:
        fields = (decrypt_secret(lead.fields_encrypted) or {}).get("fields") or {}
    except Exception:  # noqa: BLE001 - undecryptable: no name shown
        return None
    if fields.get("name"):
        return str(fields["name"])[:200]
    for key, value in fields.items():
        if "name" in str(key).lower() and value:
            return str(value)[:200]
    return None


class DeliveryState(NamedTuple):
    """What a list needs of one delivery (never its body)."""

    id: str
    endpoint_id: str
    event: str
    status: str
    next_at: Optional[datetime]
    last_attempt_at: Optional[datetime]
    last_error: Optional[str]
    in_use: bool  # its receiver was not removed


def deliveries_of(db: Session, tenant_id: str, lead_ids: Sequence[str]) -> Dict[str, List[DeliveryState]]:
    by_lead: Dict[str, List[DeliveryState]] = {}
    if not lead_ids:
        return by_lead
    rows = (
        db.query(
            LcDelivery.lead_id,
            LcDelivery.id,
            LcDelivery.endpoint_id,
            LcDelivery.event,
            LcDelivery.status,
            LcDelivery.next_at,
            LcDelivery.last_attempt_at,
            LcDelivery.last_error,
            func.coalesce(LcWebhookEndpoint.active, False),
        )
        .outerjoin(LcWebhookEndpoint, _receiver_of(tenant_id))
        .filter(LcDelivery.tenant_id == tenant_id, LcDelivery.lead_id.in_(lead_ids))
        .order_by(LcDelivery.last_error, LcDelivery.id)  # which reason ``last_try`` shows
        .all()
    )
    for lead_id, *delivery in rows:
        by_lead.setdefault(lead_id, []).append(DeliveryState(*delivery))
    return by_lead


def _receiver_of(tenant_id: str):
    return and_(LcWebhookEndpoint.id == LcDelivery.endpoint_id, LcWebhookEndpoint.tenant_id == tenant_id)


def counting(deliveries: Sequence[DeliveryState]) -> List[DeliveryState]:
    """The deliveries that make up a lead's state: a removed receiver counts
    only while no receiver in use has the lead. ``_state_rank`` = the same rule in SQL."""
    return [d for d in deliveries if d.in_use] or list(deliveries)


NOT_SENT = "NONE"
RETRYING = "RETRYING"
_RANK = {NOT_SENT: 0, DELIVERY_SUCCESS: 1, DELIVERY_PENDING: 2, RETRYING: 3, DELIVERY_FAILED: 4}


def state_of(delivery: DeliveryState) -> str:
    """Its status, with a pending one that failed before told apart: retrying."""
    if delivery.status == DELIVERY_PENDING and delivery.last_error is not None:
        return RETRYING
    return delivery.status


def delivery_status(deliveries: Sequence[DeliveryState]) -> str:
    """The worst of the lead's deliveries (failed > retrying > pending > delivered > none)."""
    return max((state_of(d) for d in counting(deliveries)), key=lambda s: _RANK[s], default=NOT_SENT)


def last_try(deliveries: Sequence[DeliveryState]) -> Tuple[Optional[datetime], Optional[str]]:
    """When the lead was last tried, and why its state is what it is: the first
    reason, by its text, of the deliveries in that state. ``_last_try`` = the same in SQL."""
    counted, status = counting(deliveries), delivery_status(deliveries)
    return (
        max((d.last_attempt_at for d in counted if d.last_attempt_at), default=None),
        next((d.last_error for d in counted if d.last_error and state_of(d) == status), None),
    )


def _rank():
    """``state_of`` one delivery as a number."""
    return case(
        (LcDelivery.status == DELIVERY_FAILED, _RANK[DELIVERY_FAILED]),
        (and_(LcDelivery.status == DELIVERY_PENDING, LcDelivery.last_error.isnot(None)), _RANK[RETRYING]),
        (LcDelivery.status == DELIVERY_PENDING, _RANK[DELIVERY_PENDING]),
        else_=_RANK[DELIVERY_SUCCESS],
    )


def _state_rank(db: Session, tenant_id: str):
    """``delivery_status`` per lead as a number, for the sort and the filter."""
    rank = _rank()
    in_use = func.max(case((LcWebhookEndpoint.active.is_(True), rank)))
    return (
        db.query(
            LcDelivery.lead_id.label("lead_id"),
            func.coalesce(in_use, func.max(rank)).label("rank"),
            in_use.isnot(None).label("in_use"),  # a receiver in use has the lead
        )
        .outerjoin(LcWebhookEndpoint, _receiver_of(tenant_id))
        .filter(LcDelivery.tenant_id == tenant_id)
        .group_by(LcDelivery.lead_id)
        .subquery()
    )


def _last_try(db: Session, tenant_id: str, ranks):
    """``last_try`` per lead, for the sort; ``ranks`` = ``_state_rank``."""
    reason = case((_rank() == ranks.c.rank, func.nullif(LcDelivery.last_error, "")))
    return (
        db.query(
            LcDelivery.lead_id.label("lead_id"),
            func.max(LcDelivery.last_attempt_at).label("lastAttemptAt"),
            func.min(reason).label("lastError"),
        )
        .join(ranks, ranks.c.lead_id == LcDelivery.lead_id)
        .outerjoin(LcWebhookEndpoint, _receiver_of(tenant_id))
        .filter(LcDelivery.tenant_id == tenant_id)
        .filter(or_(ranks.c.in_use.is_(False), LcWebhookEndpoint.active.is_(True)))
        .group_by(LcDelivery.lead_id)
        .subquery()
    )


class SourceScope(NamedTuple):
    """One source a caller may see, whole or only its leads from ``since`` on."""

    source_id: str
    since: Optional[datetime] = None

    def holds(self, lead: LcLead) -> bool:
        return lead.source_id == self.source_id and (self.since is None or lead.received_at >= self.since)


def _in_scope(sources: Sequence[SourceScope]):
    """``SourceScope.holds`` for any of them, in SQL. None given = no lead."""
    whole = [s.source_id for s in sources if s.since is None]
    parts = [
        and_(LcLead.source_id == s.source_id, LcLead.received_at >= s.since) for s in sources if s.since is not None
    ]
    return or_(LcLead.source_id.in_(whole), *parts)


class LeadRow(NamedTuple):
    lead: LcLead
    source: LcSource
    deliveries: List[DeliveryState]


def lead_rows(
    db: Session,
    tenant_id: str,
    *,
    search: Optional[str] = None,
    source_ids: Optional[Sequence[str]] = None,
    sources: Optional[Sequence[SourceScope]] = None,
    platforms: Optional[Sequence[str]] = None,
    statuses: Optional[Sequence[str]] = None,
    is_test: Optional[bool] = None,
    received_from: Optional[str] = None,
    received_to: Optional[str] = None,
    sort: Optional[str] = None,
    order: str = "desc",
    page: int = 0,
    page_size: int = 25,
) -> Tuple[List[LeadRow], int]:
    """One page of a company's leads and the total, for the signed-in list and
    the gateway's delivered leads."""
    q = (
        db.query(LcLead, LcSource)
        .join(LcSource, and_(LcSource.id == LcLead.source_id, LcSource.tenant_id == tenant_id))
        .filter(LcLead.tenant_id == tenant_id)
    )
    if search and search.strip():
        pattern = _like(search.strip())
        q = q.filter(
            or_(
                func.lower(func.coalesce(LcLead.email, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(LcLead.phone_e164, "")).like(pattern, escape="\\"),
                func.lower(func.coalesce(LcLead.form_name, "")).like(pattern, escape="\\"),
                func.lower(LcSource.name).like(pattern, escape="\\"),
            )
        )
    ids = _multi(source_ids)
    if ids:
        q = q.filter(LcLead.source_id.in_(ids))
    if sources is not None:
        q = q.filter(_in_scope(sources))
    platform_list = _multi(platforms)
    if platform_list:
        q = q.filter(LcLead.platform.in_(platform_list))
    if is_test is not None:
        q = q.filter(LcLead.is_test.is_(bool(is_test)))
    start, end = _parse_day(received_from), _parse_day(received_to, end=True)
    if start is not None:
        q = q.filter(LcLead.received_at >= start)
    if end is not None:
        q = q.filter(LcLead.received_at < end)
    column = _LEAD_SORT.get(sort or "", LcLead.received_at)
    by_try = sort in ("lastAttemptAt", "lastError")
    if statuses or by_try or sort == "deliveryStatus":
        ranks = _state_rank(db, tenant_id)
        state = func.coalesce(ranks.c.rank, _RANK[NOT_SENT])
        q = q.outerjoin(ranks, ranks.c.lead_id == LcLead.id)
        if statuses:
            q = q.filter(state.in_([_RANK[s] for s in statuses]))
        if sort == "deliveryStatus":
            column = state
        if by_try:
            tries = _last_try(db, tenant_id, ranks)
            q = q.outerjoin(tries, tries.c.lead_id == LcLead.id)
            column = tries.c[sort]
    total = q.count()
    primary = column.asc() if order == "asc" else column.desc()
    if by_try:
        primary = primary.nulls_last()  # nothing to show = last, both ways
    offset, size = _page(page, page_size)
    rows = q.order_by(primary, LcLead.id.asc()).offset(offset).limit(size).all()
    deliveries = deliveries_of(db, tenant_id, [lead.id for lead, _ in rows])
    return [LeadRow(lead, source, deliveries.get(lead.id, [])) for lead, source in rows], total


def lead_values(row: LeadRow) -> Dict[str, Any]:
    lead, source, deliveries = row
    return {
        "id": lead.id,
        "sourceId": source.id,
        "sourceName": source.name,
        "platform": lead.platform,
        "formId": lead.form_id,
        "formName": lead.form_name,
        "name": _lead_name(lead),
        "email": lead.email,
        "phone": lead.phone_e164,
        "isTest": bool(lead.is_test),
        "duplicateOf": lead.duplicate_of,
        "receivedAt": lead.received_at,
        "deliveryStatus": delivery_status(deliveries),
    }


# The signed-in list keeps its own three states.
_STAFF_STATUS = {NOT_SENT: None, RETRYING: DELIVERY_PENDING}


def _staff_values(row: LeadRow) -> Dict[str, Any]:
    values = lead_values(row)
    status = values["deliveryStatus"]
    return {**values, "deliveryStatus": _STAFF_STATUS.get(status, status)}


def list_leads(db: Session, tenant_id: str, **query: Any) -> schemas.StaffLeadPage:
    rows, total = lead_rows(db, tenant_id, **query)
    return schemas.StaffLeadPage(data=[schemas.StaffLeadItem(**_staff_values(r)) for r in rows], total=total)


def lead_detail(db: Session, tenant_id: str, lead_id: str) -> schemas.StaffLeadDetail:
    """Mapped fields, attribution, answers and every delivery attempt
    (AC-64-53). The raw platform payload is not echoed (AC-64-71)."""
    row = (
        db.query(LcLead, LcSource)
        .join(LcSource, and_(LcSource.id == LcLead.source_id, LcSource.tenant_id == tenant_id))
        .filter(LcLead.tenant_id == tenant_id, LcLead.id == lead_id)
        .first()
    )
    if row is None:
        raise ReadError(404, "lead_not_found", "Lead not found.")
    lead, source = row
    deliveries = (
        db.query(LcDelivery, LcWebhookEndpoint)
        .outerjoin(
            LcWebhookEndpoint,
            and_(LcWebhookEndpoint.id == LcDelivery.endpoint_id, LcWebhookEndpoint.tenant_id == tenant_id),
        )
        .filter(LcDelivery.tenant_id == tenant_id, LcDelivery.lead_id == lead.id)
        .order_by(LcDelivery.created_at.desc(), LcDelivery.id.asc())
        .all()
    )
    items: List[schemas.DeliveryAttemptItem] = []
    for delivery, endpoint in deliveries:
        base: Dict[str, Any] = delivery_item(delivery).model_dump()
        items.append(
            schemas.DeliveryAttemptItem(
                **base,
                endpointUrl=endpoint.url if endpoint is not None else None,
                lastAttemptAt=delivery.last_attempt_at,
                createdAt=delivery.created_at,
            )
        )
    return schemas.StaffLeadDetail(
        lead=lead_item(lead, source), deliveries=items, personalDataDeletedAt=lead.purged_at
    )
