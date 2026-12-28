"""Changes the host app made to a contact's chat (ecohub-nextjs #1480).

The host owns the chat's assignee and its own fields, so it tells us when they
change. An accepted event starts the workspace's Conversation assigned and
Contact field updated automations; it changes nothing here. Both use event
actions or facts that only the workspace's own (key-built) workflows match
(`workflow_nodes._with_owner_check`), so the Shared Service's workflows never
start from them.

``eventId`` makes a repeat a no-op. A change an automation asked for names its
run (``causedBy.runId``): the loop guard then treats this event as that run's,
so an automation never starts itself and a chain stays within the depth limit.
A run that is not one of this workspace's starts nothing.
"""
from types import SimpleNamespace

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.workflow_engine.entity_events import clear_run_origin, emit_entity_event, set_run_origin

from ..models import HostEvent
from ..repositories.workflow_owner_repository import WorkflowOwnerRepository
from . import run_stops
from .public_gateway_service import PublicGatewayService

ASSIGNED = "conversation.assigned"
FIELD_CHANGED = "contact.field_changed"
_ASSIGNED_VIA = {"user": "manual", "automation": "workflow", "system": "system"}


def _staff(ref) -> tuple:
    return (ref.staffId, ref.name) if ref is not None else (None, None)


def accept(db: Session, tenant_id: str, workspace_id: str, identifier: str, event) -> bool:
    """Record the event and start what matches. ``True`` for a repeat."""
    contact = PublicGatewayService(db)._resolve_contact(tenant_id, workspace_id, identifier)
    seen = (
        db.query(HostEvent.id)
        .filter(
            HostEvent.tenant_id == tenant_id,
            HostEvent.workspace_id == workspace_id,
            HostEvent.event_id == event.eventId,
        )
        .first()
    )
    if seen is not None:
        return True
    db.add(
        HostEvent(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            event_id=event.eventId,
            contact_id=contact.id,
            type=event.type,
            payload_json=event.model_dump(mode="json", by_alias=True, exclude_unset=True),
            occurred_at=event.occurredAt,
        )
    )
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return True

    origin = None
    if event.source == "automation":
        origin = WorkflowOwnerRepository(db).get_owned_run(tenant_id, workspace_id, event.causedBy.runId)
        if origin is None:
            db.commit()
            return False
        set_run_origin(db, run_id=origin.id, workflow_id=origin.workflow_id, depth=origin.depth or 0)
    try:
        _stop_runs(db, contact, event, own_run=origin.id if origin is not None else None)
        _emit(db, tenant_id, contact, event)
        db.commit()
    finally:
        if origin is not None:
            clear_run_origin(db)
    return False


def _stop_runs(db: Session, contact, event, *, own_run) -> None:
    """A colleague assigning the chat stops what has "Stop when" assigned (#1479)."""
    if event.type != ASSIGNED or event.source != "user":
        return
    assignee, _ = _staff(event.assignee)
    previous, _ = _staff(event.previousAssignee)
    if assignee is None or assignee == previous:
        return
    name = (event.actor.name if event.actor is not None else "") or "a colleague"
    run_stops.on_assigned(db, contact, name, own_run=own_run)


def _emit(db: Session, tenant_id: str, contact, event) -> None:
    actor = None
    if event.actor is not None:
        actor = SimpleNamespace(id=f"host:{event.actor.staffId}", name=event.actor.name, email="")
    extra = {"hostEvent": True, "channelId": event.channelId}
    changes = None
    if event.type == ASSIGNED:
        staff_id, name = _staff(event.assignee)
        previous_id, previous_name = _staff(event.previousAssignee)
        if staff_id == previous_id:
            return
        action = "conversation_assigned"
        extra.update(
            assigneeStaffId=staff_id,
            assigneeStaffName=name,
            previousAssigneeStaffId=previous_id,
            previousAssigneeStaffName=previous_name,
            assignedVia=_ASSIGNED_VIA[event.source],
        )
    else:
        changes = {
            f"customFields.{f.key}": {"from": f.from_value, "to": f.to}
            for f in event.fields
            if f.from_value != f.to
        }
        if not changes:
            return
        action = "host_field_changed"
    emit_entity_event(
        db,
        "omnichannel_contact",
        action,
        contact,
        tenant_id=tenant_id,
        actor=actor,
        changes=changes,
        extra=extra,
    )
