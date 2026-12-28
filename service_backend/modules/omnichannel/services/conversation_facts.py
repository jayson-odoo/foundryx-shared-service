"""What a chat open or close can tell an automation (ecohub-nextjs #1488):
who caused it, and for a close what happened since the last one."""
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.models import User
from app.workflow_engine.entity_events import current_origin

from ..models import Contact, ConversationEvent, ConversationMessage, ExternalAgent, HostEvent
from . import run_stops

# The values of a trigger's Source filter. `None` is "not known": it only
# matches "Any source".
SOURCE_CUSTOMER = "customer"
SOURCE_COLLEAGUE = "user"
SOURCE_AUTOMATION = "automation"


def event_source(db: Session, stated: Optional[str], *, by_person: bool) -> Optional[str]:
    """Who caused this change. A running automation wins; then what the caller
    said (an inbound message, or the host's ``actor.type``); then a signed-in
    or federated person."""
    if (current_origin(db) or {}).get("run_id"):
        return SOURCE_AUTOMATION
    said = stated or db.info.get(run_stops.ACTOR_SOURCE)
    if said:
        return said
    return SOURCE_COLLEAGUE if by_person else None


def _aware(value: Optional[datetime]) -> Optional[datetime]:
    # SQLite hands back naive datetimes.
    return value.replace(tzinfo=timezone.utc) if value is not None and value.tzinfo is None else value


def _assignee(db: Session, contact: Contact) -> Dict[str, Optional[str]]:
    """The host's latest assignment where it reports them, else our own."""
    reported = (
        db.query(HostEvent)
        .filter(
            HostEvent.tenant_id == contact.tenant_id,
            HostEvent.workspace_id == contact.workspace_id,
            HostEvent.contact_id == contact.id,
            HostEvent.type == "conversation.assigned",
        )
        .order_by(HostEvent.occurred_at.desc(), HostEvent.created_at.desc())
        .first()
    )
    if reported is not None:
        staff = (reported.payload_json or {}).get("assignee") or {}
        return {"assigneeId": staff.get("staffId"), "assigneeName": staff.get("name")}
    if contact.assigned_user_id:
        user = (
            db.query(User)
            .filter(User.id == contact.assigned_user_id, User.tenant_id == contact.tenant_id)
            .first()
        )
        if user is not None:
            return {"assigneeId": user.id, "assigneeName": user.name or user.email}
    if contact.assigned_external_agent_id:
        agent = (
            db.query(ExternalAgent)
            .filter(
                ExternalAgent.id == contact.assigned_external_agent_id,
                ExternalAgent.tenant_id == contact.tenant_id,
            )
            .first()
        )
        if agent is not None:
            return {"assigneeId": agent.id, "assigneeName": agent.name}
    return {"assigneeId": None, "assigneeName": None}


def close_facts(db: Session, contact: Contact, closed: ConversationEvent) -> Dict[str, Any]:
    """The chat that ``closed`` ends: everything since the close before it.

    The first reply time is the reports' own figure (`first_agent_reply`)."""

    def events(*types: str):
        return db.query(ConversationEvent).filter(
            ConversationEvent.tenant_id == contact.tenant_id,
            ConversationEvent.contact_id == contact.id,
            ConversationEvent.event_type.in_(types),
            ConversationEvent.id != closed.id,
        )

    previous = events("closed").order_by(ConversationEvent.created_at.desc()).first()
    since = previous.created_at if previous is not None else None

    def messages(sender_type: str):
        query = db.query(ConversationMessage).filter(
            ConversationMessage.tenant_id == contact.tenant_id,
            ConversationMessage.contact_id == contact.id,
            ConversationMessage.sender_type == sender_type,
        )
        return query.filter(ConversationMessage.created_at > since) if since is not None else query

    def this_time(*types: str):
        query = events(*types)
        return query.filter(ConversationEvent.created_at > since) if since is not None else query

    # The message that opens a chat is written just before its `opened` event,
    # so the chat starts at whichever of the two is earlier.
    opened = this_time("opened", "reopened").order_by(ConversationEvent.created_at).first()
    first_in = messages("CONTACT").order_by(ConversationMessage.created_at).first()
    starts = [_aware(row.created_at) for row in (opened, first_in) if row is not None]
    start = min(starts) if starts else None
    ended = _aware(closed.created_at)

    def count(sender_type: str) -> int:
        if start is None:
            return messages(sender_type).count()
        return messages(sender_type).filter(ConversationMessage.created_at >= start).count()

    reply = this_time("first_agent_reply").order_by(ConversationEvent.created_at).first()
    return {
        "openedAt": start.isoformat().replace("+00:00", "Z") if start else None,
        "closedAt": ended.isoformat().replace("+00:00", "Z"),
        "timeToCloseSeconds": int((ended - start).total_seconds()) if start else None,
        "firstResponseSeconds": (reply.payload_json or {}).get("responseSeconds") if reply else None,
        "incomingMessages": count("CONTACT"),
        "outgoingMessages": count("AGENT"),
        **_assignee(db, contact),
    }
