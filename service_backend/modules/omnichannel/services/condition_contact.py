"""The ``contact.*`` values a Condition reads when its step runs
(ecohub-nextjs #1475).

Tags, stage, open/closed, channel, message times and custom fields are this
service's own. The assignee and the host's fields belong to the host app: they
come from one signed ``read_contact`` call (wire contract section 8), made only
when a rule names one of them. No value is logged or stored.
"""
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from sqlalchemy.orm import Session

from app.rule_engine.evaluator import collect_fact_keys
from app.workflow_engine.actions.http_actions import ActionError as RequestError

from ..models import Channel, Contact, ContactField, ContactTag
from ..repositories.contact_repository import ContactRepository
from .conversation_service import ConversationService
from .host_assign import _trigger_channel
from .host_call import host_for_run, send_signed
from .host_field_update import HOST_KEY_PREFIX
from .workflow_actions import ActionError, _check_contact_workspace, _owner_workspace, _require_module_active

PREFIX = "contact."
FIELD_PREFIX = "contact.field."
HOST_FIELD_PREFIX = FIELD_PREFIX + HOST_KEY_PREFIX
ASSIGNED = "contact.assigned"
ASSIGNEE = "contact.assigneeStaffId"
ACTION_KEY = "read_contact"

_STATUS_OPTIONS = [
    {"value": "OPEN", "label": "Open"},
    {"value": "SNOOZED", "label": "Snoozed"},
    {"value": "CLOSED", "label": "Closed"},
]
_FIELD_TYPES = {"number": "number", "checkbox": "boolean", "date": "date", "list": "enum"}


def _is_host_key(key: str) -> bool:
    return key in (ASSIGNED, ASSIGNEE) or key.startswith(HOST_FIELD_PREFIX)


def reads_host(tree: Optional[Dict[str, Any]]) -> bool:
    """True when the rules compare something only the host app knows."""
    return any(isinstance(k, str) and _is_host_key(k) for k in collect_fact_keys(tree))


def declares_read_contact(actions: List[Dict[str, Any]]) -> bool:
    return any(a.get("key") == ACTION_KEY for a in actions or [])


def _iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _contact_of_run(db: Session, tenant_id: str, ctx: Dict[str, Any]) -> Contact:
    # A shortcut run's record IS the contact; every other trigger names it.
    contact_id = str(ctx.get("trigger.contact.id") or ctx.get("trigger.record.id") or "")
    contact = ContactRepository(db).get_by_id(contact_id, tenant_id) if contact_id else None
    if contact is None:
        raise ActionError("This run has no contact, so the condition cannot read the customer's data.")
    _check_contact_workspace(db, tenant_id, ctx, contact)
    # An earlier step or this session may hold an older copy.
    db.refresh(contact)
    return contact


def contact_condition_facts(
    db: Session, tenant_id: str, ctx: Dict[str, Any], keys: Set[str]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _contact_of_run(db, tenant_id, ctx)
    item = ConversationService(db).thread_item(contact)
    facts: Dict[str, Any] = {
        "contact.tags": [t.id for t in item.tags],
        "contact.stage": item.lifecycle.statusId if item.lifecycle else None,
        "contact.status": item.status,
        "contact.channelId": item.channelId,
        "contact.lastMessageAt": _iso(contact.last_incoming_message_at),
        "contact.lastReplyAt": _iso(contact.last_agent_message_at),
    }
    values = contact.custom_fields_json if isinstance(contact.custom_fields_json, dict) else {}
    for key in keys:
        if key.startswith(FIELD_PREFIX) and not key.startswith(HOST_FIELD_PREFIX):
            facts[key] = values.get(key[len(FIELD_PREFIX):])
    host_keys = {k for k in keys if _is_host_key(k)}
    if host_keys:
        facts.update(_host_facts(db, tenant_id, ctx, contact, host_keys))
    return {k: v for k, v in facts.items() if k in keys}


def _host_facts(
    db: Session, tenant_id: str, ctx: Dict[str, Any], contact: Contact, keys: Set[str]
) -> Dict[str, Any]:
    workspace_id = _owner_workspace(db, tenant_id, ctx)
    if not workspace_id:
        raise ActionError(
            "Only an automation built through a workspace key can read the host app's assignee and fields."
        )
    connection = host_for_run(db, tenant_id, workspace_id, ctx)
    if not declares_read_contact(connection.actions_json):
        raise ActionError("The host app does not offer the assignee and its fields, so the condition cannot decide.")
    if ctx.get("_workflow.sandboxOnly") is True or ctx.get("_workflow.isTest") is True:
        return {key: None for key in keys}

    inputs: Dict[str, Any] = {"contactId": contact.id}
    channel_id = _trigger_channel(db, tenant_id, contact, ctx)
    if channel_id:
        inputs["channelId"] = channel_id
    inputs["fields"] = sorted(k[len(FIELD_PREFIX):] for k in keys if k.startswith(HOST_FIELD_PREFIX))
    try:
        reply = send_signed(connection, ACTION_KEY, workspace_id, inputs, ctx)
    except (ActionError, RequestError) as exc:
        raise ActionError(f"The host app did not answer, so the condition cannot decide. {exc}") from exc
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    result = parsed.get("result") if isinstance(parsed, dict) else None
    if not isinstance(result, dict) or not isinstance(result.get("assigned"), bool):
        raise ActionError("The host app's answer could not be read, so the condition cannot decide.")
    fields = result.get("fields") if isinstance(result.get("fields"), dict) else {}
    facts: Dict[str, Any] = {
        ASSIGNED: result["assigned"],
        ASSIGNEE: str(result.get("assigneeStaffId") or "") or None,
    }
    for key in keys:
        if key.startswith(HOST_FIELD_PREFIX):
            facts[key] = fields.get(key[len(FIELD_PREFIX):])
    return facts


def catalog_facts(
    db: Session, tenant_id: str, workspace_id: str, entry: Dict[str, Any], host_actions: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """The Contact group the builder offers, for one workspace. ``entry`` is
    that workspace's picker options. The assignee is listed only when the host
    answers ``read_contact``; the builder fills its staff and the host's fields."""

    def fact(key: str, label: str, type_: str, options: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        item: Dict[str, Any] = {"key": key, "label": label, "type": type_}
        if options is not None:
            item["options"] = options
        return item

    def named(rows: List[Dict[str, Any]]) -> List[Dict[str, str]]:
        return [{"value": r["id"], "label": r["name"]} for r in rows]

    channels = (
        db.query(Channel.id, Channel.name)
        .filter(
            Channel.tenant_id == tenant_id,
            Channel.workspace_id == workspace_id,
            Channel.is_trashed.is_(False),
        )
        .order_by(Channel.name)
        .all()
    )
    tags = (
        db.query(ContactTag.id, ContactTag.name)
        .filter(ContactTag.tenant_id == tenant_id, ContactTag.workspace_id == workspace_id)
        .order_by(ContactTag.name)
        .all()
    )
    out = [
        fact("contact.tags", "Tags", "list", [{"value": t.id, "label": t.name} for t in tags]),
        fact("contact.stage", "Lifecycle stage", "enum", named(entry.get("lifecycleStages", []))),
        fact("contact.status", "Chat", "enum", _STATUS_OPTIONS),
        fact("contact.channelId", "Channel", "enum", [{"value": c.id, "label": c.name} for c in channels]),
        fact("contact.lastMessageAt", "Customer's last message", "date"),
        fact("contact.lastReplyAt", "Our last reply", "date"),
    ]
    if declares_read_contact(host_actions):
        out.append(fact(ASSIGNED, "Assigned", "boolean"))
        out.append(fact(ASSIGNEE, "Assignee", "enum"))
    fields = (
        db.query(ContactField.key, ContactField.label, ContactField.type, ContactField.options_json)
        .filter(ContactField.tenant_id == tenant_id, ContactField.workspace_id == workspace_id)
        .order_by(ContactField.label)
        .all()
    )
    for row in fields:
        type_ = _FIELD_TYPES.get(row.type, "string")
        options = [{"value": str(o), "label": str(o)} for o in row.options_json or []] if type_ == "enum" else None
        out.append(fact(f"{FIELD_PREFIX}{row.key}", row.label, type_, options))
    return out
