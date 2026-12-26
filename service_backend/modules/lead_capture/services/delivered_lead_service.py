"""Delivered leads on the gateway: which leads went out, and send one again
(documentation/plans/lead-capture/delivered-leads-acceptance-criteria.md).

The company comes from the gateway key. Nothing here logs a lead.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, List, NamedTuple, Optional, Sequence

from sqlalchemy.orm import Session

from .. import schemas
from ..models import DELIVERY_FAILED, DELIVERY_PENDING, LcDelivery, LcLead, LcWebhookEndpoint
from . import delivery_service, source_service, staff_list_service
from .delivery_service import EVENT_LEAD_CREATED, DeliveryError
from .leadgen_service import lead_item
from .staff_list_service import DeliveryState, LeadRow

# An attempt in flight has its next try parked this far ahead (``dispatch``'s
# claim), so a try further away is surely not being sent now.
IN_FLIGHT = timedelta(seconds=delivery_service.DELIVERY_DEADLINE_SECONDS + delivery_service.CLAIM_MARGIN_SECONDS)
# A repeated request (double click, a host's own retry) after a quick arrival.
JUST_ARRIVED = timedelta(seconds=60)
ACTION = "lead_sent_again"


class Sending(NamedTuple):
    """What "send again" would do now."""

    again: List[str]  # delivery ids
    new: List[str]  # receivers that never had the lead


def _plan(deliveries: Sequence[DeliveryState], receivers: Sequence[LcWebhookEndpoint], now: datetime) -> Sending:
    mine = [d for d in deliveries if d.in_use and d.event == EVENT_LEAD_CREATED]
    had = {d.endpoint_id for d in mine}
    new = [r.id for r in receivers if r.id not in had]
    missed = [
        d.id
        for d in mine
        if d.status == DELIVERY_FAILED
        or (d.status == DELIVERY_PENDING and (d.next_at is None or d.next_at > now + IN_FLIGHT))
    ]
    if missed or new:
        return Sending(missed, new)
    on_its_way = any(d.status == DELIVERY_PENDING for d in mine)
    just_arrived = any(d.last_attempt_at and d.last_attempt_at > now - JUST_ARRIVED for d in mine)
    return Sending([] if on_its_way or just_arrived else [d.id for d in mine], [])


def _receivers(db: Session, tenant_id: str) -> List[LcWebhookEndpoint]:
    """The receivers in use that ask for new leads."""
    return [r for r in delivery_service.list_endpoints(db, tenant_id) if EVENT_LEAD_CREATED in (r.events_json or [])]


def _item(row: LeadRow, receivers: Sequence[LcWebhookEndpoint], now: datetime) -> schemas.DeliveredLeadItem:
    values = staff_list_service.lead_values(row)
    state = values.pop("deliveryStatus")
    counted = staff_list_service.counting(row.deliveries)
    worst = [d for d in counted if d.status == state and d.last_error]
    return schemas.DeliveredLeadItem(
        **values,
        deliveryStatus=state or staff_list_service.NOT_SENT,
        lastAttemptAt=max((d.last_attempt_at for d in counted if d.last_attempt_at), default=None),
        lastError=worst[0].last_error if worst else None,
        canSendAgain=row.lead.purged_at is None and any(_plan(row.deliveries, receivers, now)),
    )


def list_page(db: Session, tenant_id: str, **query: Any) -> schemas.DeliveredLeadPage:
    rows, total = staff_list_service.lead_rows(db, tenant_id, **query)
    receivers, now = _receivers(db, tenant_id), datetime.now(timezone.utc)
    return schemas.DeliveredLeadPage(data=[_item(row, receivers, now) for row in rows], total=total)


def _load(db: Session, tenant_id: str, lead: Optional[LcLead]) -> LeadRow:
    if lead is None:
        raise DeliveryError(404, "lead_not_found", "Lead not found.")
    source = source_service.get_source(db, tenant_id, lead.source_id)
    return LeadRow(lead, source, staff_list_service.deliveries_of(db, tenant_id, [lead.id]).get(lead.id, []))


def send_again(db: Session, tenant_id: str, lead_id: str, actor: source_service.Actor) -> schemas.DeliveredLeadItem:
    """Send the lead to every receiver that misses it, or to all when none
    does. Nothing is sent while it is on its way or has just arrived."""
    leads = db.query(LcLead).filter(LcLead.id == lead_id, LcLead.tenant_id == tenant_id)
    # Locked: a second request waits here and then finds the lead on its way;
    # the clean-up and ``redeliver`` take the same lock.
    row = _load(db, tenant_id, leads.with_for_update().first())
    if row.lead.purged_at is not None:
        raise DeliveryError(409, "lead_purged", "This lead's personal data was deleted; it cannot be sent again.")
    receivers = _receivers(db, tenant_id)
    if not receivers:
        raise DeliveryError(409, "no_receiver", "No receiver is set up for leads.")
    again, new = _plan(row.deliveries, receivers, datetime.now(timezone.utc))
    ids = list(again)
    if again:
        for delivery in db.query(LcDelivery).filter(LcDelivery.tenant_id == tenant_id, LcDelivery.id.in_(again)):
            delivery_service.requeue(delivery)
    if new:
        targets = [r for r in receivers if r.id in new]
        ids += delivery_service.queue_to(
            db, tenant_id, targets, EVENT_LEAD_CREATED, lead_item(row.lead, row.source), lead_id
        )
    if ids:
        before = staff_list_service.delivery_status(row.deliveries) or staff_list_service.NOT_SENT
        source_service.record_event(db, row.source, ACTION, actor, before, lead_id)
    db.commit()
    delivery_service.enqueue(ids)
    db.expire_all()
    return _item(_load(db, tenant_id, leads.first()), receivers, datetime.now(timezone.utc))
