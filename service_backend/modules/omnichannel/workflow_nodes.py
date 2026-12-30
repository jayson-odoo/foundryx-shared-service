"""Omnichannel workflow-engine node registration (plan sprint-4/17, extended
plan sprint-4/31 S1 with the conversation/contact triggers + once-per-contact).

Called from ``bootstrap.py::register_engine_entities()`` - the existing,
already-wired module boot hook (``app/module_loader.py::register_module_boot``)
- so this module never needs a core file to import it directly (module
governance: hook via the predefined seam, no global-store injection).
"""
import dataclasses
from typing import Any, Dict, Optional

from app.workflow_engine.registry import ActionDef, NodeField, NodeOutput, TriggerDef, register_action, register_trigger

from app.workflow_engine.actions.workflow_trigger_actions import register_hand_over

from .services.hand_over import hand_over, own_customer
from .services.date_range import date_range_issues, omnichannel_date_range
from .services.condition_contact import PREFIX as CONTACT_FACTS_PREFIX, contact_condition_facts
from .services.host_assign import AI_AGENT, LIST_MODES, MODES, omnichannel_assign_to
from .services.host_call import omnichannel_host_call
from .services.workflow_actions import (
    REMOVE_STAGE,
    omnichannel_add_comment,
    omnichannel_add_tag,
    omnichannel_ask_question,
    omnichannel_assign_conversation,
    omnichannel_business_hours,
    omnichannel_close_conversation,
    omnichannel_get_contact,
    omnichannel_open_conversation,
    omnichannel_remove_tag,
    omnichannel_send_message,
    omnichannel_update_field,
    omnichannel_update_lifecycle,
    omnichannel_update_tags,
    omnichannel_wait,
)
from .services.workflow_test_data import build_test_payload, test_metadata

MODULE_NAME = "omnichannel"

# The `triggerOncePerContact` checkbox every plan-31 contact trigger offers
# (D-A5-4) - a shared field object (mirror of the frontend's
# TRIGGER_ONCE_PER_CONTACT_FIELD constant in lib/workflow-catalog.ts).
_TRIGGER_ONCE_PER_CONTACT_FIELD = NodeField(
    key="triggerOncePerContact", label="Trigger once per contact", type="boolean"
)


# ── shared refine/context_extra helpers (plan sprint-4/31) ──────────────────


def _workspace_ok(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    wanted = config.get("workspaceId")
    if not wanted:
        return True
    facts = ev.get("record_facts") or {}
    return wanted == facts.get("record.workspaceId")


def _contact_base_context(ev: Dict[str, Any]) -> Dict[str, Any]:
    """`trigger.contact.*`/`trigger.conversationId`/`trigger.workspaceId` -
    shared by every contact-scoped trigger's `context_extra` (dotted keys;
    the executor's generic `eventData` flatten prefixes them `trigger.`)."""
    facts = ev.get("record_facts") or {}
    name = " ".join(
        part for part in [facts.get("record.firstName"), facts.get("record.lastName")] if part
    ).strip()
    return {
        "contact.id": ev.get("record_id"),
        "contact.name": name or facts.get("record.phone") or "",
        "contact.phone": facts.get("record.phone"),
        "conversationId": ev.get("record_id"),
        "workspaceId": facts.get("record.workspaceId"),
    }


def _once_per_contact_fire_guard(db, wf, config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    """AC-WFP-15: consulted generically by `entity_events._match_and_enqueue`
    for every TriggerDef that sets this as its `fire_guard`. No-op (always
    fires) unless the author checked "Trigger once per contact"."""
    if not config.get("triggerOncePerContact"):
        return True
    contact_id = ev.get("record_id")
    if not contact_id:
        return True
    from .services.workflow_fire_store import claim_fire

    return claim_fire(db, tenant_id=wf.tenant_id, workflow_id=wf.id, contact_id=contact_id)


def _once_per_contact_fire_guard_from_extra(db, wf, config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    """Same as `_once_per_contact_fire_guard`, for a trigger whose event
    ``record_id`` is NOT the contact (e.g. `message_received`'s record is the
    message) - the contact id lives in ``extra.contactId`` instead."""
    if not config.get("triggerOncePerContact"):
        return True
    contact_id = (ev.get("extra") or {}).get("contactId")
    if not contact_id:
        return True
    from .services.workflow_fire_store import claim_fire

    return claim_fire(db, tenant_id=wf.tenant_id, workflow_id=wf.id, contact_id=contact_id)


def _once_per_contact_fire_release(db, wf, config: Dict[str, Any], ev: Dict[str, Any]) -> None:
    """Pairs with `_once_per_contact_fire_guard` - releases a winning claim
    when `_create_run` never actually produced a run (plan 31 S3 review nit).
    A no-op when the checkbox was off (the guard claimed nothing)."""
    if not config.get("triggerOncePerContact"):
        return
    contact_id = ev.get("record_id")
    if not contact_id:
        return
    from .services.workflow_fire_store import release_fire

    release_fire(db, tenant_id=wf.tenant_id, workflow_id=wf.id, contact_id=contact_id)


def _once_per_contact_fire_release_from_extra(db, wf, config: Dict[str, Any], ev: Dict[str, Any]) -> None:
    """`_once_per_contact_fire_guard_from_extra`'s release counterpart."""
    if not config.get("triggerOncePerContact"):
        return
    contact_id = (ev.get("extra") or {}).get("contactId")
    if not contact_id:
        return
    from .services.workflow_fire_store import release_fire

    release_fire(db, tenant_id=wf.tenant_id, workflow_id=wf.id, contact_id=contact_id)


def _event_workspace_id(ev: Dict[str, Any]) -> Optional[str]:
    """The workspace an omnichannel event happened in: the contact events carry
    it on the record, the message and broadcast events in ``extra``."""
    if ev.get("entity_type") == "omnichannel_contact":
        return (ev.get("record_facts") or {}).get("record.workspaceId")
    return (ev.get("extra") or {}).get("workspaceId")


def _owner_workspace_for(db, wf) -> Optional[str]:
    from .models import WorkflowOwner

    return (
        db.query(WorkflowOwner.workspace_id)
        .filter(WorkflowOwner.tenant_id == wf.tenant_id, WorkflowOwner.workflow_id == wf.id)
        .scalar()
    )


def _with_owner_check(inner):
    """Plan 38 gap 7: a workflow owned by an API key's workspace fires only on
    events of that workspace, whatever its stored trigger config says. Fails
    closed when the event carries no workspace. Unowned workflows are
    untouched. Then the trigger's own guard (once-per-contact) runs."""

    def guard(db, wf, config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
        owner = _owner_workspace_for(db, wf)
        if owner and _event_workspace_id(ev) != owner:
            return False
        # What the host app reported starts only that workspace's automations.
        if not owner and (ev.get("extra") or {}).get("hostEvent"):
            return False
        return inner(db, wf, config, ev) if inner is not None else True

    return guard


_OWNER_CHECKED_TRIGGERS = (
    "omnichannel.message_received",
    "omnichannel.conversation_opened",
    "omnichannel.conversation_closed",
    "omnichannel.conversation_assigned",
    "omnichannel.contact_tag_added",
    "omnichannel.contact_tag_removed",
    "omnichannel.contact_field_changed",
    "omnichannel.lifecycle_changed",
    "omnichannel.broadcast_completed",
)


def _delete_fires_on_workflow_deleted(db, ev: Dict[str, Any]) -> None:
    """AC-WFP-15: "once-per-contact" markers are deleted WITH the workflow.
    Registered as a generic core event subscriber (`register_event_subscriber`,
    plan sprint-2/10 D5) - reuses the seam core already fires
    `workflow`/`deleted` through (`WorkflowService.remove`), no core edit."""
    if ev.get("entity_type") != "workflow" or ev.get("action") != "deleted":
        return
    workflow_id = ev.get("record_id")
    tenant_id = ev.get("tenant_id")
    if not workflow_id or not tenant_id:
        return
    from .services.workflow_fire_store import delete_for_workflow
    from .services.workflow_waits import delete_for_workflow as delete_waits_for_workflow

    delete_for_workflow(db, tenant_id, workflow_id)
    # AC-WFP-52: a deleted workflow's runs cascade away, so the wait rows that
    # index them must go too - otherwise the sweep would keep finding rows whose
    # run no longer exists.
    delete_waits_for_workflow(db, tenant_id, workflow_id)


# ── conversation_opened ──────────────────────────────────────────────────────


def _opened_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    if not _workspace_ok(config, ev):
        return False
    extra = ev.get("extra") or {}
    if config.get("channelId") and config["channelId"] != extra.get("channelId"):
        return False
    if config.get("reopenOnly") and not extra.get("isReopen"):
        return False
    return _source_ok(config, extra)


def _source_ok(config: Dict[str, Any], extra: Dict[str, Any]) -> bool:
    wanted = config.get("source")
    return wanted in (None, "", "any") or wanted == extra.get("source")


def _opened_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    extra = ev.get("extra") or {}
    return {
        **_contact_base_context(ev),
        "isReopen": extra.get("isReopen"),
        "channelId": extra.get("channelId"),
        "source": extra.get("source"),
    }


# ── conversation_closed ──────────────────────────────────────────────────────

# `conversation_facts.close_facts` plus who caused it, as the step picker names them.
_CLOSE_FACTS = [
    ("source", "Source", "string"),
    ("openedAt", "Opened at", "date"),
    ("closedAt", "Closed at", "date"),
    ("timeToCloseSeconds", "Seconds open until closed", "number"),
    ("firstResponseSeconds", "Seconds to first reply", "number"),
    ("incomingMessages", "Messages received", "number"),
    ("outgoingMessages", "Messages sent", "number"),
    ("assigneeId", "Assignee id", "string"),
    ("assigneeName", "Assignee name", "string"),
]

_SOURCE_FIELD = NodeField(
    key="source",
    label="Source",
    type="select",
    options=[
        {"value": "any", "label": "Any source"},
        {"value": "customer", "label": "Customer"},
        {"value": "user", "label": "Colleague"},
        {"value": "automation", "label": "Automation"},
    ],
)


def _closed_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    extra = ev.get("extra") or {}
    if not _workspace_ok(config, ev) or not _source_ok(config, extra):
        return False
    wanted_reason = config.get("closeReasonId")
    return not wanted_reason or wanted_reason == extra.get("closeReasonId")


def _closed_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    extra = ev.get("extra") or {}
    return {
        **_contact_base_context(ev),
        "closeReasonId": extra.get("closeReasonId"),
        "closeReasonLabel": extra.get("closeReasonLabel"),
        "note": extra.get("note"),
        **{key: extra.get(key) for key, _, _ in _CLOSE_FACTS},
    }


# ── conversation_assigned ────────────────────────────────────────────────────


def _assigned_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    if not _workspace_ok(config, ev):
        return False
    extra = ev.get("extra") or {}
    # A host app's staff and our users are two separate lists, so a filter on
    # one never matches an assignment made in the other.
    key, other = "assigneeUserId", "assigneeStaffId"
    if extra.get("hostEvent"):
        key, other = other, key
    if config.get("onUnassign"):
        return extra.get(key) is None
    if config.get(other):
        return False
    wanted = config.get(key)
    if not wanted:
        return True
    return wanted == extra.get(key)


def _assigned_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    extra = ev.get("extra") or {}
    return {
        **_contact_base_context(ev),
        "assigneeUserId": extra.get("assigneeUserId"),
        "previousAssigneeUserId": extra.get("previousAssigneeUserId"),
        "assignedVia": extra.get("assignedVia"),
        **{
            key: extra.get(key)
            for key in (
                "assigneeStaffId",
                "assigneeStaffName",
                "previousAssigneeStaffId",
                "previousAssigneeStaffName",
            )
        },
    }


# ── contact_tag_added / contact_tag_removed ─────────────────────────────────


def _tag_delta(added: bool, changes: Dict[str, Any]):
    tag_change = changes.get("tags") or {}
    before = set(tag_change.get("from") or [])
    after = set(tag_change.get("to") or [])
    return (after - before) if added else (before - after)


def _make_tag_refine(added: bool):
    def refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
        if not _workspace_ok(config, ev):
            return False
        changes = ev.get("changes") or {}
        if "tags" not in changes:
            return False
        delta = _tag_delta(added, changes)
        if not delta:
            return False
        wanted = config.get("tagId")
        return not wanted or wanted in delta

    return refine


def _make_tag_context(added: bool):
    def context_extra(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
        changes = ev.get("changes") or {}
        delta = _tag_delta(added, changes)
        wanted = config.get("tagId")
        tag_id = wanted if wanted in delta else (sorted(delta)[0] if delta else None)
        names = (ev.get("extra") or {}).get("tagNames") or {}
        return {**_contact_base_context(ev), "tagId": tag_id, "tagName": names.get(tag_id)}

    return context_extra


# ── contact_field_changed ────────────────────────────────────────────────────


def _field_changed_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    if not _workspace_ok(config, ev):
        return False
    wanted_key = config.get("fieldKey")
    if not wanted_key:
        return False
    changes = ev.get("changes") or {}
    change = changes.get(f"customFields.{wanted_key}")
    if change is None:
        return False
    new_value = config.get("newValue")
    if new_value not in (None, ""):
        return str(change.get("to")) == str(new_value)
    return True


def _field_changed_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    key = config.get("fieldKey")
    changes = ev.get("changes") or {}
    change = changes.get(f"customFields.{key}") or {}
    return {
        **_contact_base_context(ev),
        "fieldKey": key,
        "fromValue": change.get("from"),
        "toValue": change.get("to"),
    }


# ── lifecycle_changed (rides the machine's OWN entity.status_changed) ───────


def _lifecycle_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    if not _workspace_ok(config, ev):
        return False
    extra = ev.get("extra") or {}
    return _stage_ok(config.get("fromStageId"), extra.get("from_status_id")) and _stage_ok(
        config.get("toStageId"), extra.get("to_status_id")
    )


def _stage_ok(wanted: Any, actual: Optional[str]) -> bool:
    """``wanted`` is one stage id, as published automations hold it, or a list."""
    stages = wanted if isinstance(wanted, list) else [wanted] if wanted else []
    return not stages or (actual or REMOVE_STAGE) in stages


def _lifecycle_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    """SF-6 (plan 31 S3 review): `toStageLabel` is advertised as a
    `NodeOutput` but was never populated - the `{ }` picker offered
    `{{ trigger.toStageLabel }}` and it always rendered empty. The label rides
    the emission's own `extra.to_status_label` (`status_machine.transition`
    already resolves `edge.to_status.label` for its notification context;
    no second query needed here)."""
    extra = ev.get("extra") or {}
    return {**_contact_base_context(ev), "toStageLabel": extra.get("to_status_label")}


# ── broadcast_completed (A4, AC-WFP-22 - registered generically now) ────────


def _broadcast_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    wanted = config.get("workspaceId")
    if not wanted:
        return True
    return wanted == (ev.get("extra") or {}).get("workspaceId")


def _broadcast_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    extra = ev.get("extra") or {}
    return {
        "broadcastId": extra.get("broadcastId"),
        "broadcastName": extra.get("broadcastName"),
        "sent": extra.get("sent"),
        "failed": extra.get("failed"),
    }


# ── message_received (plan 17, extended plan 31 AC-WFP-14/15) ───────────────


def _message_received_refine(config: Dict[str, Any], ev: Dict[str, Any]) -> bool:
    extra = ev.get("extra") or {}
    wanted_channel = config.get("channelId")
    if wanted_channel and wanted_channel != extra.get("channelId"):
        return False
    # Plan 32 / A7a S6 (AC-CHN-58) - optional channel TYPE filter, unset =
    # any type; independent of (and composable with) the specific-channel
    # filter above (both may be set - e.g. "channel X, but only if it is
    # still a Messenger channel" survives a future channel-type change).
    wanted_type = config.get("channelType")
    if wanted_type and wanted_type != extra.get("channelType"):
        return False
    if config.get("firstMessageOnly") and not extra.get("isFirstMessage"):
        return False
    keyword = str(config.get("keywordContains") or "").strip()
    if keyword:
        text = str(extra.get("messageText") or "")
        if keyword.lower() not in text.lower():
            return False
    return True

def _contact_apply_update(db, record, changes, actor) -> None:
    """B11 (plan-25 round-3 codex triage): `entity.update`'s write path for
    `omnichannel_contact` - routes through `ConversationService.patch_thread`
    (the SAME seam the internal thread PATCH and the public gateway PATCH
    both use) instead of a raw `setattr` loop, so a workflow write gets the
    identical validation/normalization (`language`/`countryCode` format,
    `customFields`/`tagIds` - though only the scalar profile fields + priority
    are in this entity's `writable` whitelist today) AND the realtime +
    webhook `contact.updated` fan-out every other writer gets. `priority`
    (also writable) is a THREAD field `patch_thread` already accepts directly
    alongside the profile fields, so one call covers the whole whitelist.
    Raises a plain exception on invalid input - `entity_actions.entity_update`
    wraps it into the node's `ActionError` (this module deliberately does not
    import the core action-error type - a plain exception is enough)."""
    from .services.conversation_service import ConversationService, InvalidPatch
    from .services.contact_profile_service import ProfilePatchError

    try:
        ConversationService(db).patch_thread(record.id, record.tenant_id, actor=actor, **changes)
    except ProfilePatchError as exc:
        raise ValueError("; ".join(f"{f}: {m}" for f, m in exc.errors.items())) from exc
    except InvalidPatch as exc:
        raise ValueError(str(exc)) from exc


def _register_contact_entity() -> None:
    """Workflow-engine entity registration (plan 25 S1, AC-CDM-22) - registers
    ``record:omnichannel_contact`` facts (for IF conditions + entity triggers)
    and the ``entity.update`` writable whitelist.

    ``has_status=False`` DELIBERATELY (review round 1, finding 7 - the
    `WorkflowEntity.entity_type` used by `workflow_service.metadata()`'s
    status lookup and `entity_actions.entity_transition_status`'s
    `status_machine.transition()` call is `"omnichannel_contact"`, but the
    contact's ACTUAL machine is a WORKSPACE-SCOPED status entity registered
    as `"omnichannel_contact_lifecycle"` (`lifecycle_service.ENTITY_TYPE`,
    `scope_id=workspace_id` - no single tenant-wide status list exists to
    resolve). Leaving `has_status=True` produced an EMPTY status picker
    (foolproof-UI violation) and `entity.transition_status` raised
    `UnknownStatusEntity` at runtime for any author who tried it. `entity.
    status_changed` is UNAFFECTED by this flag - it is a fixed trigger in
    the catalog (not entity-gated) and the actual event emission already
    goes through the GENERIC `StatusEntity.workflow_entity_type` reverse
    pointer (`lifecycle_service.py`'s `omnichannel_contact_lifecycle`
    registration sets `workflow_entity_type="omnichannel_contact"`, so
    `status_machine.transition()` emits `entity.status_changed` keyed
    `omnichannel_contact` regardless of this flag - AC-CDM-24 stays green).
    `status_attr` is kept (harmless metadata, matches the model column) so a
    future fix (a per-entity `status_entity_type` resolving THROUGH the
    scoped-status registry) doesn't need to re-add it. Tracked as a backlog
    row (workflow status picker / transition action for scoped machines)."""
    from app.workflow_engine.entities import WorkflowEntity, register_workflow_entity

    from .models import Contact

    register_workflow_entity(
        WorkflowEntity(
            entity_type="omnichannel_contact",
            label="Contact",
            model=Contact,
            fact_attrs=(
                "first_name",
                "last_name",
                "phone",
                "email",
                "language",
                "country_code",
                "priority",
                "assigned_user_id",
                "csw_expires_at",
                "last_message_at",
                # plan sprint-4/31: every new contact-scoped trigger's `refine`/
                # `context_extra` needs the owning workspace (workspace-scoped
                # picker filters) - resolved generically off `trigger.record.
                # workspaceId` rather than a per-trigger DB lookup.
                "workspace_id",
            ),
            writable=frozenset(
                {"first_name", "last_name", "email", "language", "country_code", "priority"}
            ),
            has_status=False,
            status_attr="lifecycle_status_id",
            module=MODULE_NAME,
            apply_update=_contact_apply_update,
            # Plan sprint-4/27 (A3) - the conversation drawer's Shortcuts
            # control runs a published `entity.shortcut` workflow against the
            # open thread's contact record.
            supports_shortcut=True,
        )
    )


def _register_broadcast_entity() -> None:
    """Workflow-engine entity registration (plan 29 S3, AC-BRD-44) - registers
    ``record:omnichannel_broadcast`` facts (read-only IF conditions for A5's
    ``omnichannel.broadcast_completed`` trigger, once that trigger itself is
    wired in A5) and an EMPTY ``entity.update`` writable whitelist - a
    broadcast's lifecycle is machine-driven (send job / cancel / scheduled
    beat), never a workflow write (D-A4-16).

    ``has_status=False`` for the SAME reason as `omnichannel_contact` above:
    `Broadcast.status_id` FKs the module's own lightweight `BROADCAST`-scope
    `statuses` row (D-A4-3), not a status-engine entity resolvable via
    `status_machine.transition()` - there is no per-tenant editable graph to
    expose, and `entity.transition_status` would raise `UnknownStatusEntity`
    for it. The human-readable status KEY (`DRAFT`/`SCHEDULED`/`SENDING`/
    `SENT`/`CANCELLED`/`FAILED`) is still exposed as a `record.status` fact
    via a hand-written `FactDef` (raw `status_id` is an opaque row id, useless
    to an author writing an IF condition) - `infer_facts` can only bind an
    actual model column, so `register_facts=False` here and the fact source
    is assembled by hand (mirrors `app/status_engine/registry.py`'s
    `aggregate_facts` pattern for the same "derived, not a column" need)."""
    from app.rule_engine.registry import FactDef, infer_facts, register_fact_source
    from app.workflow_engine.entities import WorkflowEntity, register_workflow_entity

    from .models import Broadcast, Status

    entity = WorkflowEntity(
        entity_type="omnichannel_broadcast",
        label="Broadcast",
        model=Broadcast,
        fact_attrs=(
            "name",
            "channel_id",
            "template_id",
            "template_name",
            "template_language",
            "total_count",
            "sent_count",
            "delivered_count",
            "read_count",
            "failed_count",
            "skipped_count",
            "scheduled_at",
            "started_at",
            "finished_at",
            "created_by_user_id",
        ),
        writable=frozenset(),
        has_status=False,
        module=MODULE_NAME,
    )
    register_workflow_entity(entity, register_facts=False)

    def _status_key(obj: Broadcast, db) -> Optional[str]:
        # Review round 1, S6: tenant-scope this stored-id resolution even on
        # a read path (the polymorphic stored-id rule) - mirrors
        # `broadcast_send_service._current_status_key`, which resolves the
        # SAME `status_id` correctly scoped.
        if not obj.status_id:
            return None
        row = (
            db.query(Status.key)
            .filter(Status.id == obj.status_id, Status.tenant_id == obj.tenant_id, Status.scope == "BROADCAST")
            .first()
        )
        return row[0] if row else None

    facts = list(infer_facts(Broadcast, list(entity.fact_attrs), prefix="record"))
    facts.append(
        FactDef(
            key="record.status",
            label="Status",
            type="enum",
            resolver=_status_key,
            options=[
                {"value": key, "label": key}
                for key in ("DRAFT", "SCHEDULED", "SENDING", "SENT", "CANCELLED", "FAILED")
            ],
        )
    )
    register_fact_source("record:omnichannel_broadcast", "Broadcast record", facts)


_TRIGGER_OUTPUTS = [
    NodeOutput("trigger.message.id", "Message · id"),
    NodeOutput("trigger.message.text", "Message · text"),
    NodeOutput("trigger.message.type", "Message · type"),
    NodeOutput("trigger.message.mediaUrl", "Message · media URL"),
    NodeOutput("trigger.contact.id", "Contact · id"),
    NodeOutput("trigger.contact.name", "Contact · name"),
    NodeOutput("trigger.contact.phone", "Contact · phone"),
    NodeOutput("trigger.channel.id", "Channel · id"),
    NodeOutput("trigger.channel.name", "Channel · name"),
    NodeOutput("trigger.channelType", "Channel · type"),
    NodeOutput("trigger.conversationId", "Conversation id"),
]

# Channel-type filter options (plan 32 / A7a S6, AC-CHN-58; plan 34 / A7b S6,
# AC-WEB-61 adds WEBCHAT) - the SAME implemented types `lib/channel-
# capabilities.ts` declares; kept as a plain static list (no DB lookup) since
# the vocabulary is fixed, unlike the per-workspace `omnichannelChannel`
# picker.
_CHANNEL_TYPE_OPTIONS = [
    {"value": "WHATSAPP", "label": "WhatsApp"},
    {"value": "FACEBOOK", "label": "Messenger"},
    {"value": "INSTAGRAM", "label": "Instagram"},
    {"value": "WEBCHAT", "label": "Web chat"},
]


# Output seed shared by every contact-scoped trigger below (plan sprint-4/31
# §5.2) - mirror of the frontend's OMNICHANNEL_CONTACT_TRIGGER_OUTPUTS.
_CONTACT_TRIGGER_OUTPUTS = [
    NodeOutput("trigger.contact.id", "Contact · id"),
    NodeOutput("trigger.contact.name", "Contact · name"),
    NodeOutput("trigger.contact.phone", "Contact · phone"),
    NodeOutput("trigger.conversationId", "Conversation id"),
    NodeOutput("trigger.workspaceId", "Workspace id"),
    NodeOutput("trigger.actor.name", "Actor name"),
    NodeOutput("trigger.actor.email", "Actor email"),
]


def _webhook_context(config: Dict[str, Any], ev: Dict[str, Any]) -> Dict[str, Any]:
    return _contact_base_context(ev)


def register_omnichannel_workflow_nodes() -> None:
    """Idempotent (``register_trigger``/``register_action`` are dict-set)."""
    _register_contact_entity()
    _register_broadcast_entity()
    register_hand_over(hand_over, own_customer)
    # No `event_action`: only the Trigger another automation step starts it.
    register_trigger(
        TriggerDef(
            key="omnichannel.automation_started",
            label="Started by another automation",
            description="Runs when another automation starts it for a contact.",
            icon="Workflow",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="inputs", label="Values it receives", type="inputs"),
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.parentRunId", "Started by run id"),
                NodeOutput("trigger.parentWorkflowName", "Started by automation"),
            ],
            event_entity_type="omnichannel_contact",
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.message_received",
            label="Incoming omnichannel message",
            description="Fires when a message arrives on WhatsApp, Messenger, Instagram or web chat (a chosen channel, or any).",
            icon="MessageCircle",
            category="Triggers",
            module=MODULE_NAME,
            test_metadata_provider=test_metadata,
            test_payload_builder=build_test_payload,
            fields=[
                NodeField(
                    key="channelId",
                    label="Channel",
                    type="omnichannelChannel",
                    required=False,
                ),
                # Plan 32 / A7a S6 (AC-CHN-58) - optional channel TYPE filter,
                # independent of the specific-channel field above; unset =
                # any type (foolproof-UI: the FE renders an explicit "All
                # types" option rather than an empty required picker).
                NodeField(
                    key="channelType",
                    label="Channel type",
                    type="omnichannelChannelType",
                    required=False,
                    options=_CHANNEL_TYPE_OPTIONS,
                ),
                # plan sprint-4/31 (AC-WFP-14): extra filters, refined at match
                # time (never a second emission).
                NodeField(key="firstMessageOnly", label="First message only", type="boolean"),
                NodeField(key="keywordContains", label="Message contains", type="text"),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=_TRIGGER_OUTPUTS,
            event_action="received",
            event_entity_type="omnichannel_message",
            refine=_message_received_refine,
            fire_guard=_once_per_contact_fire_guard_from_extra,
            fire_release=_once_per_contact_fire_release_from_extra,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.incoming_webhook",
            label="Incoming webhook",
            description="Fires when another system sends a signed request to this automation.",
            icon="Webhook",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(
                    key="contactBy",
                    label="Match the customer by",
                    type="select",
                    required=True,
                    options=[
                        {"value": "phone", "label": "Phone number"},
                        {"value": "email", "label": "Email"},
                        {"value": "contactId", "label": "Contact id"},
                    ],
                ),
                NodeField(
                    key="contactPath", label="Field holding the customer", type="text", required=True
                ),
                NodeField(key="inputs", label="Values for later steps", type="webhookValues"),
            ],
            outputs=list(_CONTACT_TRIGGER_OUTPUTS),
            context_extra=_webhook_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.conversation_opened",
            label="Conversation opened",
            description="Fires when a conversation moves to open (first contact or a reopen).",
            icon="FolderOpen",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="channelId", label="Channel", type="omnichannelChannel"),
                NodeField(key="reopenOnly", label="Only on reopen", type="boolean"),
                _SOURCE_FIELD,
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.source", "Source"),
                NodeOutput("trigger.isReopen", "Is reopen", "boolean"),
                NodeOutput("trigger.channelId", "Channel id"),
            ],
            event_action="conversation_opened",
            event_entity_type="omnichannel_contact",
            refine=_opened_refine,
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_opened_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.conversation_closed",
            label="Conversation closed",
            description="Fires when a conversation is closed, optionally for one close reason.",
            icon="FolderX",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="closeReasonId", label="Close reason", type="omnichannelCloseReason"),
                _SOURCE_FIELD,
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.closeReasonId", "Close reason id"),
                NodeOutput("trigger.closeReasonLabel", "Close reason"),
                NodeOutput("trigger.note", "Note"),
                *[NodeOutput(f"trigger.{key}", label, kind) for key, label, kind in _CLOSE_FACTS],
            ],
            event_action="conversation_closed",
            event_entity_type="omnichannel_contact",
            refine=_closed_refine,
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_closed_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.conversation_assigned",
            label="Conversation assigned",
            description="Fires when a conversation is assigned, reassigned, or unassigned.",
            icon="UserCheck",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="assigneeUserId", label="Assignee", type="omnichannelMember"),
                NodeField(key="onUnassign", label="Only on unassign", type="boolean"),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.assigneeUserId", "Assignee id"),
                NodeOutput("trigger.previousAssigneeUserId", "Previous assignee id"),
                NodeOutput("trigger.assignedVia", "Assigned via"),
                NodeOutput("trigger.assigneeStaffId", "Person id"),
                NodeOutput("trigger.assigneeStaffName", "Person name"),
                NodeOutput("trigger.previousAssigneeStaffId", "Previous person id"),
                NodeOutput("trigger.previousAssigneeStaffName", "Previous person name"),
            ],
            event_action="conversation_assigned",
            event_entity_type="omnichannel_contact",
            refine=_assigned_refine,
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_assigned_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.contact_tag_added",
            label="Contact tag added",
            description="Fires when a tag is added to a contact, optionally for one tag.",
            icon="Tag",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="tagId", label="Tag", type="omnichannelTag"),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.tagId", "Tag id"),
                NodeOutput("trigger.tagName", "Tag name"),
            ],
            event_action="updated",
            event_entity_type="omnichannel_contact",
            refine=_make_tag_refine(added=True),
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_make_tag_context(added=True),
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.contact_tag_removed",
            label="Contact tag removed",
            description="Fires when a tag is removed from a contact, optionally for one tag.",
            icon="Tag",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="tagId", label="Tag", type="omnichannelTag"),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.tagId", "Tag id"),
                NodeOutput("trigger.tagName", "Tag name"),
            ],
            event_action="updated",
            event_entity_type="omnichannel_contact",
            refine=_make_tag_refine(added=False),
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_make_tag_context(added=False),
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.contact_field_changed",
            label="Contact field updated",
            description="Fires when a registered custom field on a contact changes.",
            icon="PencilLine",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(
                    key="fieldKey", label="Field", type="omnichannelContactField", required=True
                ),
                NodeField(key="newValue", label="New value", type="text"),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.fieldKey", "Field key"),
                NodeOutput("trigger.fromValue", "From value"),
                NodeOutput("trigger.toValue", "To value"),
            ],
            event_action="updated",
            also_on=("host_field_changed",),
            event_entity_type="omnichannel_contact",
            refine=_field_changed_refine,
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_field_changed_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.lifecycle_changed",
            label="Lifecycle updated",
            description="Fires when a contact moves between lifecycle stages.",
            icon="Activity",
            category="Triggers",
            module=MODULE_NAME,
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="fromStageId", label="From stage", type="omnichannelLifecycleStages"),
                NodeField(
                    key="toStageId",
                    label="To stage",
                    type="omnichannelLifecycleStages",
                    options=[{"value": REMOVE_STAGE, "label": "Stage cleared"}],
                ),
                _TRIGGER_ONCE_PER_CONTACT_FIELD,
            ],
            outputs=[
                *_CONTACT_TRIGGER_OUTPUTS,
                NodeOutput("trigger.fromStatus", "From stage"),
                NodeOutput("trigger.toStatus", "To stage"),
                NodeOutput("trigger.toStageLabel", "To stage label"),
            ],
            # Rides the machine's EXISTING `entity.status_changed` emission on
            # `omnichannel_contact` (D-A5-3, F3) - NO second emission. A real
            # TriggerDef (not a frontend-only alias) because `omnichannel_
            # contact` is registered `has_status=False` (the lifecycle machine
            # is workspace-SCOPED - see `_register_contact_entity`'s comment
            # block) so a bare `entity.status_changed` node would render an
            # EMPTY status picker; this trigger carries its own workspace +
            # stage pickers instead.
            event_action="status_changed",
            event_entity_type="omnichannel_contact",
            refine=_lifecycle_refine,
            fire_guard=_once_per_contact_fire_guard,
            fire_release=_once_per_contact_fire_release,
            context_extra=_lifecycle_context,
        )
    )
    register_trigger(
        TriggerDef(
            key="omnichannel.broadcast_completed",
            label="Broadcast completed",
            description="Fires when a broadcast finishes sending.",
            icon="Megaphone",
            category="Triggers",
            module=MODULE_NAME,
            fields=[NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace")],
            outputs=[
                NodeOutput("trigger.broadcastId", "Broadcast id"),
                NodeOutput("trigger.broadcastName", "Broadcast name"),
                NodeOutput("trigger.sent", "Sent count", "number"),
                NodeOutput("trigger.failed", "Failed count", "number"),
            ],
            # Registered generically NOW (AC-WFP-07/22) even though plan 29
            # (A4) - the emitter - is not merged on this base: the registry
            # dispatch (`_trigger_types_for`/`_match_and_enqueue`) matches on
            # the `omnichannel_broadcast` `completed` domain event whenever it
            # exists, with NO further core or module edit once A4 lands.
            event_action="completed",
            event_entity_type="omnichannel_broadcast",
            refine=_broadcast_refine,
            context_extra=_broadcast_context,
        )
    )
    from app.workflow_engine.registry import get_trigger

    for trigger_key in _OWNER_CHECKED_TRIGGERS:
        trigger_def = get_trigger(trigger_key)
        if trigger_def is not None:
            register_trigger(
                dataclasses.replace(trigger_def, fire_guard=_with_owner_check(trigger_def.fire_guard))
            )

    from app.workflow_engine.entity_events import register_event_subscriber

    register_event_subscriber(_delete_fires_on_workflow_deleted)

    # Values a Condition reads live, when its step runs (ecohub-nextjs #1475).
    from app.workflow_engine.condition_facts import register_condition_facts

    register_condition_facts(CONTACT_FACTS_PREFIX, contact_condition_facts)

    from .services.key_workflows import register_key_workflow_run_guard

    register_key_workflow_run_guard()

    # Cancelling a parked run drops its wait row (AC-WFP-52) - core calls this
    # generically through `parking.run_wait_cleanup`, never importing the module.
    from app.workflow_engine.parking import register_wait_cleanup

    from .services.workflow_waits import delete_for_run as delete_waits_for_run

    register_wait_cleanup(delete_waits_for_run)
    from .services.run_stops import register_run_stops

    register_run_stops()

    # A secret header belongs to the workspace that owns the workflow
    # (ecohub-nextjs #1486).
    from app.workflow_engine import secret_headers

    from .services.key_workflows import owner_workspace_of

    secret_headers.register_scope_resolver(owner_workspace_of)

    register_action(
        ActionDef(
            key="omnichannel.get_contact",
            label="Get Contact",
            description="Load a contact by id into the workflow context.",
            icon="UserRound",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_get_contact,
            fields=[
                NodeField(
                    key="contactId",
                    label="Contact",
                    type="text",
                    required=True,
                    mergeable=True,
                )
            ],
            outputs=[
                NodeOutput("id", "Contact id"),
                NodeOutput("name", "Name"),
                NodeOutput("phone", "Phone"),
                NodeOutput("email", "Email"),
                NodeOutput("workspaceId", "Workspace id"),
                NodeOutput("statusId", "Status id"),
                NodeOutput("status", "Status"),
            ],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.send_message",
            label="Send Message",
            description="Send a text or approved-template reply into a conversation.",
            icon="Send",
            category="Actions",
            module=MODULE_NAME,
            destructive=True,
            failed_path=True,
            executor=omnichannel_send_message,
            fields=[
                NodeField(
                    key="contactId",
                    label="Contact",
                    type="text",
                    required=True,
                    mergeable=True,
                ),
                # plan sprint-4/31 S2 (AC-WFP-31): `mode: text | template` over
                # the ONE `MessageService.send_message` path - F7 (the service
                # already validated approval/placeholder-counts, this only
                # exposes it on the node).
                NodeField(
                    key="mode",
                    label="Message type",
                    type="select",
                    options=[
                        {"value": "text", "label": "Text message"},
                        {"value": "template", "label": "Approved template"},
                        {"value": "file", "label": "File"},
                    ],
                ),
                NodeField(
                    key="message",
                    label="Message",
                    type="textarea",
                    required=True,
                    mergeable=True,
                    show_when=("mode", "text"),
                ),
                NodeField(
                    key="templateId",
                    label="Template",
                    type="whatsappTemplate",
                    required=True,
                    show_when=("mode", "template"),
                ),
                NodeField(
                    key="templateVariables",
                    label="Template variables",
                    type="templateParams",
                    show_when=("mode", "template"),
                ),
                # ecohub-nextjs #1477: a stored upload (`wff_...`) or an https
                # link from an earlier step.
                NodeField(
                    key="file", label="File", type="omnichannelFile", required=True,
                    mergeable=True, show_when=("mode", "file"),
                ),
                NodeField(
                    key="caption", label="Caption", type="textarea", mergeable=True,
                    show_when=("mode", "file"),
                ),
                # Empty = the channel the customer is on.
                NodeField(key="channelId", label="Channel", type="omnichannelChannel"),
            ],
            outputs=[
                NodeOutput("messageId", "Message id"),
                NodeOutput("status", "Send status"),
                NodeOutput("error", "Failure reason"),
            ],
        )
    )
    # Plan 28 S3 (roadmap A8, D-A8-5) - assign a conversation to a user, a
    # team (by strategy), or unassign it. `teamId` uses the generic `"team"`
    # NodeField type (resolved via `registry.get_option_provider("team")`,
    # registered by CORE `team_capabilities.py` - this module never imports
    # anything team-specific for the picker to work). Plan 31 (A5) merge folds
    # in a THIRD `round_robin` mode - picks across the CONTACT'S OWN workspace
    # roster (no extra config field: the workspace is resolved from the
    # contact at run time, never a stale picker copy).
    register_action(
        ActionDef(
            key="omnichannel.assign_conversation",
            label="Assign Conversation",
            description="Assign a conversation to a user, a team, round-robin across the contact's own workspace, or unassign it.",
            icon="UserRoundCog",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_assign_conversation,
            fields=[
                NodeField(
                    key="contactId",
                    label="Contact",
                    type="text",
                    required=True,
                    mergeable=True,
                ),
                NodeField(
                    key="mode",
                    label="Assign to",
                    type="select",
                    required=True,
                    options=[
                        {"value": "user", "label": "A user"},
                        {"value": "team", "label": "A team"},
                        {"value": "round_robin", "label": "Round robin"},
                        {"value": "unassign", "label": "Unassign"},
                    ],
                ),
                NodeField(
                    key="userId",
                    label="User",
                    type="text",
                    required=True,
                    mergeable=True,
                    show_when=("mode", "user"),
                ),
                NodeField(
                    key="teamId",
                    label="Team",
                    type="team",
                    required=True,
                    show_when=("mode", "team"),
                ),
                NodeField(
                    key="strategy",
                    label="Strategy",
                    type="select",
                    show_when=("mode", "team"),
                    options=[
                        {"value": "default", "label": "Team's saved strategy"},
                        {"value": "round_robin", "label": "Round robin"},
                        {"value": "least_open", "label": "Least open"},
                    ],
                ),
            ],
            outputs=[
                NodeOutput("assignedUserId", "Assigned user id"),
                NodeOutput("assignedTeamId", "Assigned team id"),
                NodeOutput("assigned", "Assigned", "boolean"),
            ],
        )
    )
    # Signed call to the host app that owns the workspace. `action` is one the
    # host declared (checked at publish through the key route and again at run);
    # each declared output is read by later steps as `result.<key>`.
    register_action(
        ActionDef(
            key="omnichannel.host_call",
            label="Call Host App",
            description="Call an action the host app declares, with a signed request, and use its result in later steps.",
            icon="PlugZap",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_host_call,
            fields=[
                NodeField(key="action", label="Action", type="text", required=True),
                NodeField(key="inputs", label="Inputs", type="keyValue"),
            ],
            outputs=[NodeOutput("ok", "Succeeded", "boolean")],
        )
    )
    # The host app assigns (`services/host_assign.py`); `hostStaff` and
    # `hostStaffList` are picked from the host's own staff in its editor,
    # `hostAiAgent` from its AI agents. What belongs to the AI agent way leaves
    # the catalog of a host without it (`key_workflows._without_ai_agent`).
    register_action(
        ActionDef(
            key="omnichannel.assign_to",
            label="Assign to",
            description="Ask the host app to assign the chat to a person, or to clear the assignee.",
            icon="UserCheck",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_assign_to,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(
                    key="mode",
                    label="Assign to",
                    type="select",
                    required=True,
                    options=[{"value": value, "label": label} for value, label in MODES],
                ),
                NodeField(
                    key="staffId", label="Person", type="hostStaff", required=True,
                    show_when=("mode", "user"),
                ),
                NodeField(
                    key="staffIds", label="People", type="hostStaffList", required=True,
                    show_when=("mode", LIST_MODES),
                ),
                NodeField(
                    key="agentId", label="AI agent", type="hostAiAgent", required=True,
                    show_when=("mode", AI_AGENT),
                ),
                NodeField(
                    key="alsoFromPerson", label="Also when a person has this chat", type="boolean",
                    show_when=("mode", AI_AGENT),
                ),
            ],
            outputs=[
                NodeOutput("staffId", "Person id"),
                NodeOutput("staffName", "Person name"),
                NodeOutput("assigned", "Was anyone assigned", "boolean"),
                NodeOutput("changed", "Changed", "boolean"),
                NodeOutput("skippedStaff", "Skipped people"),
                NodeOutput("agentName", "AI agent name"),
                NodeOutput("whyNot", "Why not"),
            ],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.add_tag",
            label="Add tag",
            description="Add a tag to a contact.",
            icon="Tag",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_add_tag,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(key="tagId", label="Tag", type="omnichannelTag", required=True),
            ],
            outputs=[NodeOutput("tags", "Tags"), NodeOutput("changed", "Changed", "boolean")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.remove_tag",
            label="Remove tag",
            description="Remove a tag from a contact.",
            icon="Tag",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_remove_tag,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(key="tagId", label="Tag", type="omnichannelTag", required=True),
            ],
            outputs=[NodeOutput("tags", "Tags"), NodeOutput("changed", "Changed", "boolean")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.update_tags",
            label="Update tags",
            description="Add and remove tags on a contact.",
            icon="Tags",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_update_tags,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(key="addTagIds", label="Add tags", type="omnichannelTags"),
                NodeField(key="removeTagIds", label="Remove tags", type="omnichannelTags"),
            ],
            outputs=[NodeOutput("tags", "Tags"), NodeOutput("changed", "Changed")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.update_field",
            label="Update contact field",
            description="Set or clear a registered custom field on a contact.",
            icon="PencilLine",
            category="Actions",
            module=MODULE_NAME,
            destructive=True,
            executor=omnichannel_update_field,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(key="fieldKey", label="Field", type="omnichannelContactField", required=True),
                NodeField(key="value", label="Value", type="text", mergeable=True),
                NodeField(key="clear", label="Clear the field", type="boolean"),
            ],
            outputs=[NodeOutput("fieldKey", "Field key"), NodeOutput("value", "Value")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.update_lifecycle",
            label="Update lifecycle",
            description="Move a contact to a lifecycle stage through its state machine.",
            icon="Activity",
            category="Actions",
            module=MODULE_NAME,
            destructive=True,
            executor=omnichannel_update_lifecycle,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(
                    key="toStageId", label="Move to stage", type="omnichannelLifecycleStage", required=True
                ),
            ],
            outputs=[
                NodeOutput("fromStageId", "From stage id"),
                NodeOutput("toStageId", "To stage id"),
                NodeOutput("stageLabel", "Stage label"),
            ],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.open_conversation",
            label="Open conversation",
            description="Reopen a closed or snoozed conversation.",
            icon="FolderOpen",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_open_conversation,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
            ],
            outputs=[NodeOutput("status", "Status"), NodeOutput("changed", "Changed", "boolean")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.close_conversation",
            label="Close conversation",
            description="Close a conversation with a reason and an optional note.",
            icon="FolderX",
            category="Actions",
            module=MODULE_NAME,
            destructive=True,
            executor=omnichannel_close_conversation,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(
                    key="closeReasonId", label="Close reason", type="omnichannelCloseReason", required=True
                ),
                NodeField(key="note", label="Note", type="textarea", mergeable=True),
            ],
            outputs=[NodeOutput("status", "Status"), NodeOutput("closeReasonId", "Close reason id")],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.add_comment",
            label="Add comment",
            description="Write an internal note on the conversation (not sent to the contact).",
            icon="MessageSquareText",
            category="Actions",
            module=MODULE_NAME,
            executor=omnichannel_add_comment,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(key="body", label="Comment", type="textarea", required=True, mergeable=True),
            ],
            outputs=[NodeOutput("messageId", "Message id")],
        )
    )
    # ── plan sprint-4/31 S4 (A5b parking steps) ──────────────────────────────
    # Both PARK the run (`WorkflowPaused`) instead of returning an output; the
    # resume supplies the outputs below. Field-for-field mirror of the frontend
    # catalog entries (`lib/workflow-catalog.ts`) - the palette gates on
    # `metadata.registeredNodeTypes`, so these entries only appear once this
    # registration exists (B-4).
    register_action(
        ActionDef(
            key="omnichannel.ask_question",
            label="Ask a question",
            description="Send a message and wait for the contact to answer.",
            icon="HelpCircle",
            category="Actions",
            module=MODULE_NAME,
            destructive=True,
            executor=omnichannel_ask_question,
            ports=("answer", "invalid", "timeout"),
            failed_path=True,
            # D-A5-7: two runs answering the same contact would race the single
            # wait row, so publish REFUSES a non-serialized graph carrying this
            # node (parity with the frontend `validateDefinition`).
            requires_serialized=True,
            fields=[
                NodeField(key="contactId", label="Contact", type="text", required=True, mergeable=True),
                NodeField(
                    key="mode",
                    label="Message type",
                    type="select",
                    options=[
                        {"value": "text", "label": "Text message"},
                        {"value": "template", "label": "Approved template"},
                    ],
                ),
                NodeField(
                    key="message", label="Message", type="textarea", required=True,
                    mergeable=True, show_when=("mode", "text"),
                ),
                NodeField(
                    key="templateId", label="Template", type="whatsappTemplate", required=True,
                    show_when=("mode", "template"),
                ),
                NodeField(
                    key="templateVariables", label="Template variables", type="templateParams",
                    show_when=("mode", "template"),
                ),
                NodeField(
                    key="answerType",
                    label="Answer type",
                    type="select",
                    required=True,
                    options=[
                        {"value": "text", "label": "Text"},
                        {"value": "choice", "label": "Choice"},
                        {"value": "number", "label": "Number"},
                        {"value": "email", "label": "Email"},
                        {"value": "phone", "label": "Phone"},
                        {"value": "date", "label": "Date"},
                        {"value": "link", "label": "Link"},
                        {"value": "rating", "label": "Rating (1 to 5)"},
                        {"value": "location", "label": "Location"},
                    ],
                ),
                NodeField(
                    key="choices", label="Choices", type="choiceList", required=True,
                    show_when=("answerType", "choice"),
                ),
                NodeField(
                    key="minValue", label="Lowest number", type="text",
                    show_when=("answerType", "number"),
                ),
                NodeField(
                    key="maxValue", label="Highest number", type="text",
                    show_when=("answerType", "number"),
                ),
                NodeField(
                    key="retryLimit",
                    label="Retry limit",
                    type="select",
                    options=[
                        {"value": "0", "label": "0"},
                        {"value": "1", "label": "1"},
                        {"value": "2", "label": "2"},
                        {"value": "3", "label": "3"},
                    ],
                ),
                NodeField(key="retryMessage", label="Re-ask message", type="textarea", mergeable=True),
                NodeField(key="timeoutValue", label="Timeout", type="text", required=True),
                NodeField(
                    key="timeoutUnit",
                    label="Timeout unit",
                    type="select",
                    required=True,
                    options=[
                        {"value": "seconds", "label": "Seconds"},
                        {"value": "minutes", "label": "Minutes"},
                        {"value": "hours", "label": "Hours"},
                        {"value": "days", "label": "Days"},
                    ],
                ),
                # Where a valid answer is saved, before the next step
                # (ecohub-nextjs #1485). The workspace scopes the two pickers.
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace"),
                NodeField(key="saveFieldKey", label="Save answer to", type="omnichannelContactField"),
                NodeField(key="saveTagId", label="Add tag", type="omnichannelTag"),
            ],
            outputs=[
                NodeOutput("answer", "Answer"),
                NodeOutput("answerRaw", "Answer (raw message)"),
                NodeOutput("answerKey", "Answer key"),
                NodeOutput("timedOut", "Timed out", "boolean"),
                NodeOutput("reason", "Reason"),
                NodeOutput("error", "Failure reason"),
            ],
        )
    )
    register_action(
        ActionDef(
            key="omnichannel.wait",
            label="Wait",
            description="Pause the run for a fixed duration before continuing.",
            icon="Clock",
            category="Logic",
            module=MODULE_NAME,
            executor=omnichannel_wait,
            fields=[
                NodeField(key="waitValue", label="Duration", type="text", required=True),
                NodeField(
                    key="waitUnit",
                    label="Duration unit",
                    type="select",
                    required=True,
                    # The run resumes on the wait sweep's 60 s tick, so a
                    # seconds wait ends between its deadline and one minute
                    # after it.
                    options=[
                        {"value": "seconds", "label": "Seconds"},
                        {"value": "minutes", "label": "Minutes"},
                        {"value": "hours", "label": "Hours"},
                        {"value": "days", "label": "Days"},
                    ],
                ),
            ],
            outputs=[NodeOutput("resumedAt", "Resumed at", "date")],
        )
    )
    # ── plan sprint-4/31 S5 (A5b business hours) ─────────────────────────────
    register_action(
        ActionDef(
            key="omnichannel.date_range",
            label="Date range",
            description="Branch by whether now is between two dates, in the Business hours time zone.",
            icon="CalendarClock",
            category="Logic",
            module=MODULE_NAME,
            executor=omnichannel_date_range,
            ports=("inside", "outside"),
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
                NodeField(key="startAt", label="Start", type="dateTime", required=True),
                NodeField(key="endAt", label="End", type="dateTime", required=True),
            ],
            outputs=[
                NodeOutput("isInside", "Is inside", "boolean"),
                NodeOutput("checkedAt", "Checked at", "date"),
                NodeOutput("timezone", "Timezone"),
            ],
            config_issues=date_range_issues,
        )
    )

    register_action(
        ActionDef(
            key="omnichannel.business_hours",
            label="Business hours",
            description="Branch the flow by whether a workspace is inside its business hours.",
            icon="Clock3",
            category="Logic",
            module=MODULE_NAME,
            executor=omnichannel_business_hours,
            ports=("inside", "outside"),
            fields=[
                NodeField(key="workspaceId", label="Workspace", type="omnichannelWorkspace", required=True),
            ],
            outputs=[
                NodeOutput("isOpen", "Is open", "boolean"),
                NodeOutput("checkedAt", "Checked at", "date"),
                NodeOutput("timezone", "Timezone"),
            ],
        )
    )
