"""Workflow-engine action executors for omnichannel (plan sprint-4/17,
extended plan sprint-4/31 S2 with the "simple steps" - assign, tags, field,
lifecycle, open/close, comment, template send; S4 with the two PARKING steps -
ask a question, wait).

Module code depending on its own repos/services - not core depending on a
module (the module registers these into the core workflow-engine registry via
its own boot hook, ``workflow_nodes.py::register_omnichannel_workflow_nodes``,
mirroring the module governance seam already used for capabilities).

D-A5-5: every step routes through the SAME write seam the UI uses
(``patch_thread`` / ``close_thread`` / ``lifecycle_service.move`` /
``ContactProfileService.patch`` / ``MessageService.send_message`` /
``add_internal_note``) so a workflow write emits the identical conversation
event, realtime push and consumer webhook. Each step COMMITS its own write
immediately (matching the UI's synchronous commit) rather than deferring to
the run's end-of-loop commit - AC-WFP-32 documents that an already-committed
step is never rolled back by a later node's failure.
"""
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.repositories.module_repository import ModuleRepository
from app.workflow_engine.context import render_field
from app.workflow_engine.registry import StepFailed

from ..models import (
    Channel,
    Contact,
    ConversationMessage,
    Status,
    WorkflowOwner,
    Workspace,
    WorkspaceMember,
)
from app.models.status import Status as CoreStatus
from app.models.user import User
from app.models.workflow import Workflow
from ..repositories.contact_repository import ContactRepository
from ..schemas import MessageItem, SendMessageRequest
from .close_reason_service import CloseReasonInactive, CloseReasonNotFound
from .contact_field_service import ContactFieldService
from .contact_profile_service import ContactProfileService, ProfilePatchError
from .contact_tag_service import ContactTagService, TagValidationError
from .conversation_service import (
    ConversationService,
    InvalidPatch,
    ThreadAlreadyClosed,
    ThreadNotFound,
)
from .lifecycle_service import LifecycleStageNotFound
from .lifecycle_service import clear as lifecycle_clear
from .lifecycle_service import move as lifecycle_move
from . import messaging_policy
from .media_pipeline import MediaRejected
from .message_service import MessageService, SendRejected
from .send_runner import SANDBOX_ONLY_KEY, WORKFLOW_TEST_METADATA_KEY

# plan 28 S3 (§5.5, AC-TEM-32) - the `mode` config value -> the exact
# assignment shape passed to `ConversationService.patch_thread`. `round_robin`
# folded in at the plan 31 (A5) merge: A8's mode dropdown gains a THIRD path
# alongside `user`/`team`/`unassign` - picks across the CONTACT'S OWN
# workspace roster (orthogonal to `team`'s own round_robin/least_open
# STRATEGY, which only applies once a team is selected).
ASSIGN_MODES = ("user", "team", "round_robin", "unassign")


logger = logging.getLogger(__name__)


class ActionError(StepFailed):
    """A node failed - halts the run (D14), unless the step has a Failed path."""


def _require_module_active(db: Session, tenant_id: str) -> None:
    if not ModuleRepository(db).is_active(tenant_id, "omnichannel"):
        raise ActionError("The omnichannel service is not active.")


_OWNER_CTX_KEY = "_workflow.ownerWorkspaceId"

# Run context: the ids of the messages this run sent, and of the replies that
# answered its questions. A host call names the channel of the latest one with
# its contact (`host_assign._trigger_channel`, #540). Kept as the context is,
# through a wait; `workflow_waits.own_messages` then drops the failed ones.
OWN_MESSAGES = "_omnichannel.ownMessages"


def _owner_workspace(db: Session, tenant_id: str, ctx: Dict[str, Any]) -> str:
    """Plan 38 gap 7: the workspace that owns this run's workflow, or "" for a
    workflow no API key owns. Looked up once per run (cached in the run
    context), tenant-scoped, from the run's own workflow id."""
    if _OWNER_CTX_KEY in ctx:
        return str(ctx[_OWNER_CTX_KEY] or "")
    workflow_id = str(ctx.get("_workflow.workflowId") or "")
    owner = ""
    if workflow_id:
        owner = (
            db.query(WorkflowOwner.workspace_id)
            .filter(WorkflowOwner.tenant_id == tenant_id, WorkflowOwner.workflow_id == workflow_id)
            .scalar()
            or ""
        )
    ctx[_OWNER_CTX_KEY] = owner
    return owner


def _outside_owner_workspace(what: str) -> ActionError:
    return ActionError(f"record_not_in_workspace: The {what} is outside this workflow's workspace.")


def _check_contact_workspace(db: Session, tenant_id: str, ctx: Dict[str, Any], contact: Contact) -> None:
    owner = _owner_workspace(db, tenant_id, ctx)
    if owner and contact.workspace_id != owner:
        raise _outside_owner_workspace("contact")


def _check_send_target_workspace(
    db: Session, tenant_id: str, ctx: Dict[str, Any], contact_id: str
) -> None:
    """Owned run: the contact and the channel the reply goes out on must both
    sit in the owner workspace before anything is sent."""
    owner = _owner_workspace(db, tenant_id, ctx)
    if not owner:
        return
    contact = ContactRepository(db).get_by_id(contact_id, tenant_id)
    if contact is None:
        raise ActionError("Contact not found.")
    if contact.workspace_id != owner:
        raise _outside_owner_workspace("contact")
    channel_id = str(ctx.get("trigger.channel.id") or "")
    if channel_id:
        channel_ws = (
            db.query(Channel.workspace_id)
            .filter(Channel.id == channel_id, Channel.tenant_id == tenant_id)
            .scalar()
        )
        if channel_ws != owner:
            raise _outside_owner_workspace("channel")


def _contact_id(config: Dict[str, Any], ctx: Dict[str, Any]) -> str:
    contact_id = render_field(config.get("contactId"), ctx).strip()
    if not contact_id:
        raise ActionError("Contact is empty after merging.")
    return contact_id


def _load_contact(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Contact:
    """AC-WFP-34: every contact id an A5 step resolves is looked up tenant-
    scoped - never a bare id lookup. A foreign/unknown contact fails the node
    with an id-free message."""
    contact_id = _contact_id(config, ctx)
    contact = ContactRepository(db).get_by_id(contact_id, tenant_id)
    if contact is None:
        raise ActionError("Contact not found.")
    _check_contact_workspace(db, tenant_id, ctx, contact)
    return contact


def _fan_out_contact(db: Session, contact: Contact, tenant_id: str) -> None:
    """The ONE realtime + consumer-webhook fan-out every `contact.updated`
    producer uses (mirrors `ContactAdminService`'s bulk mutations, which call
    this same "private" method cross-service - an established precedent)."""
    conv = ConversationService(db)
    item = conv.thread_item(contact)
    conv._publish_contact_updated(contact, item, tenant_id)


def omnichannel_get_contact(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    name = " ".join(part for part in [contact.first_name, contact.last_name] if part).strip()
    status = (
        db.query(Status.key)
        .filter(
            Status.id == contact.status_id,
            Status.tenant_id == tenant_id,
            Status.scope == "THREAD",
        )
        .scalar()
        or "OPEN"
    )
    return {
        "id": contact.id,
        "name": name or contact.phone or "",
        "phone": contact.phone or "",
        "email": contact.email or "",
        "workspaceId": contact.workspace_id,
        "statusId": contact.status_id,
        "status": status,
    }


def _rendered_kv_values(rows: Any, ctx: Dict[str, Any]) -> List[str]:
    """`templateVariables`'s `WorkflowKeyValue[]` rows, in the given (author-
    ordered) order, each value merge-rendered - the row `key` is a human label
    only (Meta's `{{n}}` placeholders are positional, not named)."""
    if not isinstance(rows, list):
        return []
    out: List[str] = []
    for row in rows:
        if isinstance(row, dict):
            out.append(render_field(row.get("value"), ctx))
    return out


def _send_configured_message(
    db: Session,
    tenant_id: str,
    config: Dict[str, Any],
    ctx: Dict[str, Any],
    *,
    contact_id: str,
    text_override: Optional[str] = None,
) -> Any:
    """The ONE send path both `omnichannel.send_message` and
    `omnichannel.ask_question` use (`mode: text | template`) - template mode
    reuses `MessageService.send_message`'s own approval + placeholder-count
    validation, text mode merge-renders `config.message` unless the caller
    supplies `text_override` (the Ask node appends its numbered choices)."""
    _check_send_target_workspace(db, tenant_id, ctx, contact_id)
    mode = str(config.get("mode") or "text")
    sandbox_only = ctx.get("_workflow.sandboxOnly") is True
    channel_override = str(ctx.get("trigger.channel.id") or "") or None
    named = str(config.get("channelId") or "").strip()
    if named:
        _check_named_channel(db, tenant_id, ctx, contact_id, named, mode)
        channel_override = named
    try:
        if mode == "file":
            item = _send_file(
                db, tenant_id, config, ctx, contact_id=contact_id,
                channel_override=channel_override, sandbox_only=sandbox_only,
            )
        elif mode == "template":
            template_id = str(config.get("templateId") or "").strip()
            if not template_id:
                raise ActionError("Template is not configured.")
            variables = _rendered_kv_values(config.get("templateVariables"), ctx)
            item = MessageService(db).send_message(
                contact_id,
                tenant_id,
                actor_user_id=None,
                payload=SendMessageRequest(
                    messageType="TEMPLATE", templateId=template_id, templateVariables=variables
                ),
                channel_id_override=channel_override,
                sandbox_only=sandbox_only,
                # A workflow action is automation, never a human reply
                # (D-A7-6) - refused outside 24h on Messenger/Instagram even
                # while a human-agent window remains open.
                actor_is_human=False,
            )
        else:
            text = (
                text_override
                if text_override is not None
                else render_field(config.get("message"), ctx)
            )
            if not text.strip():
                raise ActionError("Message is empty after merging.")
            item = MessageService(db).send_message(
                contact_id,
                tenant_id,
                actor_user_id=None,
                payload=SendMessageRequest(messageType="TEXT", body=text),
                channel_id_override=channel_override,
                sandbox_only=sandbox_only,
                actor_is_human=False,
            )
    except ThreadNotFound as exc:
        raise ActionError("Contact not found.") from exc
    except SendRejected as exc:
        raise ActionError(exc.message) from exc
    if item.deliveryStatus != "FAILED":
        ctx[OWN_MESSAGES] = [*(ctx.get(OWN_MESSAGES) or []), item.id]
    return item


def _check_named_channel(
    db: Session, tenant_id: str, ctx: Dict[str, Any], contact_id: str, channel_id: str, mode: str
) -> None:
    """A channel the author named: it must be a live channel of the contact's
    own workspace, and free-form WhatsApp needs a window open ON THAT NUMBER
    (the customer's window on another channel does not carry over)."""
    contact = ContactRepository(db).get_by_id(contact_id, tenant_id)
    if contact is None:
        raise ActionError("Contact not found.")
    _check_contact_workspace(db, tenant_id, ctx, contact)
    channel = (
        db.query(Channel)
        .filter(
            Channel.id == channel_id,
            Channel.tenant_id == tenant_id,
            Channel.workspace_id == contact.workspace_id,
            Channel.is_active.is_(True),
            Channel.is_trashed.is_(False),
        )
        .first()
    )
    if channel is None:
        raise ActionError("Selected channel is unavailable for this contact.")
    if mode == "template" or channel.channel_type != "WHATSAPP":
        return  # the send path's own window rule already reads this channel
    if channel_id == str(ctx.get("trigger.channel.id") or ""):
        return
    repo = ContactRepository(db)
    identity = repo.find_identity_for_channel(contact.id, channel.id, tenant_id)
    state = messaging_policy.window_state(identity, channel.channel_type, actor_is_human=False)
    if not state.window_open:
        raise ActionError(messaging_policy.closed_window_message(channel.channel_type))


def _send_file(
    db: Session,
    tenant_id: str,
    config: Dict[str, Any],
    ctx: Dict[str, Any],
    *,
    contact_id: str,
    channel_override: Optional[str],
    sandbox_only: bool,
) -> Any:
    """``mode: file`` - a stored upload or an https link, sent as media."""
    from . import workflow_files

    ref = render_field(config.get("file"), ctx).strip()
    if not ref:
        raise ActionError("File is empty after merging.")
    contact = ContactRepository(db).get_by_id(contact_id, tenant_id)
    if contact is None:
        raise ActionError("Contact not found.")
    try:
        kind, content, filename = workflow_files.load(
            db, tenant_id, contact.workspace_id, ref,
            own_only=bool(_owner_workspace(db, tenant_id, ctx)),
        )
        return MessageService(db).send_media(
            contact_id,
            tenant_id,
            None,
            kind=kind,
            content=content,
            filename=filename,
            caption=render_field(config.get("caption"), ctx).strip() or None,
            channel_id_override=channel_override,
            metadata_extra=(
                {WORKFLOW_TEST_METADATA_KEY: {SANDBOX_ONLY_KEY: True}} if sandbox_only else None
            ),
            actor_is_human=False,
        )
    except workflow_files.WorkflowFileError as exc:
        raise ActionError(str(exc)) from exc
    except MediaRejected as exc:
        raise ActionError(exc.message) from exc


def omnichannel_send_message(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """AC-WFP-31/32: `mode: text | template` over the ONE `MessageService.
    send_message` path - template mode reuses its own approval + placeholder-
    count validation, text mode is unchanged from plan 17."""
    _require_module_active(db, tenant_id)
    contact_id = _contact_id(config, ctx)
    item = _send_configured_message(db, tenant_id, config, ctx, contact_id=contact_id)
    return {"messageId": item.id, "status": item.deliveryStatus or "QUEUED"}


# ── omnichannel.assign_conversation (AC-WFP-23/24) ──────────────────────────


def _round_robin_pick(db: Session, tenant_id: str, workspace: Workspace) -> Optional[str]:
    """AC-WFP-24: eligible members are workspace members that still resolve to
    a LIVE user in the SAME tenant, ordered stably (insertion order); the next
    pick follows the workspace's stored cursor. Returns None (no eligible
    member) rather than raising - an empty roster never fails the node.

    Plan 31 S3 review nit: does NOT mutate `workspace.round_robin_cursor` -
    the caller advances it only after the assign actually SUCCEEDS
    (`_advance_round_robin_cursor` below). Advancing it here meant a
    subsequent `InvalidPatch` still persisted the advance at the run's
    terminal commit, silently skipping a member who was never assigned."""
    rows = (
        db.query(WorkspaceMember.user_id)
        .join(User, User.id == WorkspaceMember.user_id)
        .filter(
            WorkspaceMember.tenant_id == tenant_id,
            WorkspaceMember.workspace_id == workspace.id,
            User.tenant_id == tenant_id,
            User.is_trashed.is_(False),
        )
        .order_by(WorkspaceMember.created_at.asc(), WorkspaceMember.id.asc())
        .all()
    )
    eligible = [r[0] for r in rows]
    if not eligible:
        return None
    cursor = workspace.round_robin_cursor
    idx = (eligible.index(cursor) + 1) % len(eligible) if cursor in eligible else 0
    return eligible[idx]


def _advance_round_robin_cursor(db: Session, workspace: Workspace, chosen: str) -> None:
    workspace.round_robin_cursor = chosen
    db.add(workspace)


def omnichannel_assign_conversation(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """`omnichannel.assign_conversation` (plan 28 S3, A8, D-A8-5, AC-TEM-32;
    folded with plan 31's A5 `round_robin` mode at the merge, AC-WFP-23/24).

    Routes through the ONE `ConversationService.patch_thread` write seam - the
    identical realtime push, consumer webhook and `conversation_events` row
    every other assignment path gets. `assigned_via_override="workflow"` +
    the run's ids (from `_workflow.workflowId`/`_workflow.runId`, set by the
    executor for every node - see `executor.py`) attribute the event to this
    run rather than to a human actor (D-A8 pinned decision: `actor=None`,
    never the workflow's publishing user).

    `round_robin` (A5) picks across the CONTACT'S OWN workspace roster -
    orthogonal to `team`'s own `round_robin`/`least_open` STRATEGY, which only
    applies once a team is selected. The workspace scope is resolved from the
    CONTACT at run time (never a stale config field) so the pick always
    follows the contact's CURRENT roster, and the cursor advances only on a
    successful assign (plan 31 S3 review nit - an `InvalidPatch` must not
    silently skip a member who was never actually assigned)."""
    _require_module_active(db, tenant_id)
    contact_id = _contact_id(config, ctx)
    mode = config.get("mode")
    if mode not in ASSIGN_MODES:
        raise ActionError("Assignment mode is not configured.")

    kwargs: Dict[str, Any] = {
        "assigned_via_override": "workflow",
        "workflow_id": ctx.get("_workflow.workflowId"),
        "workflow_run_id": ctx.get("_workflow.runId"),
    }
    workspace: Optional[Workspace] = None
    if mode == "user":
        user_id = render_field(config.get("userId"), ctx).strip()
        if not user_id:
            raise ActionError("User is empty after merging.")
        kwargs["assigned_user_id"] = user_id
    elif mode == "team":
        team_id = config.get("teamId")
        if not team_id:
            raise ActionError("Team is not configured.")
        kwargs["assigned_team_id"] = team_id
        # "default" (the picker's own sentinel, §5.5) means "use the team's
        # saved strategy" - `patch_thread`/`team_assignment_service.pick`
        # already treat `strategy_override=None` that way, so only a REAL
        # override value is forwarded.
        strategy = config.get("strategy")
        if strategy and strategy != "default":
            kwargs["strategy_override"] = strategy
    elif mode == "round_robin":
        contact = _load_contact(db, tenant_id, config, ctx)
        workspace = (
            db.query(Workspace)
            .filter(Workspace.id == contact.workspace_id, Workspace.tenant_id == tenant_id)
            .first()
        )
        chosen = _round_robin_pick(db, tenant_id, workspace) if workspace is not None else None
        if chosen is None:
            # AC-WFP-24: an empty roster never fails an automation.
            return {"assignedUserId": None, "assignedTeamId": None, "assigned": False}
        kwargs["assigned_user_id"] = chosen
    else:  # "unassign" - clears both sides unconditionally (§5.2 table).
        kwargs["assigned_user_id"] = None
        kwargs["assigned_team_id"] = None

    try:
        item = ConversationService(db).patch_thread(contact_id, tenant_id, **kwargs)
    except ThreadNotFound as exc:
        raise ActionError("Contact not found.") from exc
    except InvalidPatch as exc:
        # `exc.message` never embeds the raw id (D-A8-5 pinned wording -
        # "Team not found or inactive." / "Assignee not found in this
        # tenant." / "User is not a member of this team.").
        raise ActionError(exc.message) from exc

    if mode == "round_robin" and workspace is not None and kwargs.get("assigned_user_id"):
        _advance_round_robin_cursor(db, workspace, kwargs["assigned_user_id"])

    return {
        "assignedUserId": item.assignedUserId,
        "assignedTeamId": item.assignedTeamId,
        # AC-TEM-35: `assigned` tracks whether a USER ended up owning the
        # thread - a team assignment with an empty roster is still a SUCCESS
        # (D-A8-11), just with `assigned = false` (the team is set, no user
        # is), never an ActionError.
        "assigned": bool(item.assignedUserId),
    }


# ── omnichannel.add_tag / omnichannel.remove_tag (AC-WFP-25) ────────────────


def _apply_tags(
    db: Session, tenant_id: str, contact: Contact, add: List[str], remove: List[str]
) -> Dict[str, Any]:
    """One write for every tag change, so automations start once; a tag already
    in (or already out of) the contact changes nothing."""
    tags_svc = ContactTagService(db)
    try:
        tags_svc.validate_tag_ids(contact.workspace_id, tenant_id, add + remove)
    except TagValidationError as exc:
        raise ActionError(exc.message) from exc
    current = set(tags_svc.ids_for_contact(contact.id, tenant_id))
    new_ids = (current | set(add)) - set(remove)
    changed = new_ids != current
    if changed:
        try:
            ContactProfileService(db).patch(
                contact, tag_ids=sorted(new_ids), actor=None, actor_id=None
            )
        except ProfilePatchError as exc:
            raise ActionError("; ".join(exc.errors.values())) from exc
        db.commit()
        db.refresh(contact)
        _fan_out_contact(db, contact, tenant_id)
    return {"tags": sorted(new_ids), "changed": changed}


def _tag_action(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any], *, add: bool
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    tag_id = str(config.get("tagId") or "").strip()
    if not tag_id:
        raise ActionError("Tag is not configured.")
    return _apply_tags(db, tenant_id, contact, [tag_id] if add else [], [] if add else [tag_id])


def omnichannel_add_tag(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    return _tag_action(db, tenant_id, config, ctx, add=True)


def omnichannel_remove_tag(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    return _tag_action(db, tenant_id, config, ctx, add=False)


def _tag_ids(value: Any) -> List[str]:
    values = value if isinstance(value, list) else []
    return [v.strip() for v in values if isinstance(v, str) and v.strip()]


def omnichannel_update_tags(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    add, remove = _tag_ids(config.get("addTagIds")), _tag_ids(config.get("removeTagIds"))
    if not add and not remove:
        raise ActionError("No tag is configured.")
    if set(add) & set(remove):
        raise ActionError("The same tag cannot be both added and removed.")
    return _apply_tags(db, tenant_id, contact, add, remove)


# ── omnichannel.update_field (AC-WFP-26) ────────────────────────────────────


def _coerce_field_value(field_type: str, raw: str) -> Any:
    """Best-effort string → typed coercion for a merge-rendered value (the
    action only has plain text to work with, unlike the JSON-typed internal
    PATCH). An unparsable value is passed through unchanged so `validate_
    values`' own type check produces the standard field-error message."""
    if field_type == "number":
        try:
            f = float(raw)
        except ValueError:
            return raw
        return int(f) if f.is_integer() else f
    if field_type == "checkbox":
        low = raw.strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no", ""):
            return False
        return raw
    return raw


def omnichannel_update_field(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    field_key = str(config.get("fieldKey") or "").strip()
    if not field_key:
        raise ActionError("Field is not configured.")
    from .host_field_update import call_host_update_field, is_host_key

    if is_host_key(field_key):
        # A host-owned field: the host app writes it, never this workspace's
        # contact fields.
        clear = config.get("clear") is True
        if ctx.get("_workflow.sandboxOnly") is True or ctx.get("_workflow.isTest") is True:
            return {"fieldKey": field_key, "value": None}
        return call_host_update_field(
            db,
            tenant_id,
            action_error=ActionError,
            contact=contact,
            field_key=field_key,
            value=None if clear else render_field(config.get("value"), ctx),
            clear=clear,
            ctx=ctx,
        )
    fields_svc = ContactFieldService(db)
    field = next(
        (f for f in fields_svc.list(contact.workspace_id, tenant_id) if f.key == field_key), None
    )
    if field is None:
        raise ActionError(f'Field "{field_key}" not found in this workspace.')

    clear = config.get("clear") is True
    if clear:
        value: Any = None
    else:
        rendered = render_field(config.get("value"), ctx)
        value = _coerce_field_value(field.type, rendered)

    clean, errors = fields_svc.validate_values(contact.workspace_id, tenant_id, {field_key: value})
    if errors:
        raise ActionError("; ".join(errors.values()))

    try:
        changes = ContactProfileService(db).patch(
            contact, custom_fields=clean, actor=None, actor_id=None
        )
    except ProfilePatchError as exc:
        raise ActionError("; ".join(exc.errors.values())) from exc
    if changes:
        db.commit()
        db.refresh(contact)
        _fan_out_contact(db, contact, tenant_id)
    return {"fieldKey": field_key, "value": clean.get(field_key)}


# ── omnichannel.update_lifecycle (AC-WFP-27) ────────────────────────────────

# The stage picker's "Remove stage" choice (ecohub-nextjs #1487). Stage ids are
# uuids, so it cannot name a real stage.
REMOVE_STAGE = "__no_stage__"


def omnichannel_update_lifecycle(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    to_stage_id = str(config.get("toStageId") or "").strip()
    if not to_stage_id:
        raise ActionError("Target stage is not configured.")
    if to_stage_id == REMOVE_STAGE:
        from_stage_id = contact.lifecycle_status_id
        if from_stage_id is not None:
            lifecycle_clear(db, contact)
            db.commit()
            db.refresh(contact)
            _fan_out_contact(db, contact, tenant_id)
        return {"fromStageId": from_stage_id, "toStageId": None, "stageLabel": None}
    from app.services.status_machine import (
        TransitionConditionsNotMet,
        TransitionForbidden,
        TransitionNotAllowed,
    )

    from_stage_id = contact.lifecycle_status_id
    try:
        lifecycle_move(db, contact, to_stage_id, actor=None)
    except LifecycleStageNotFound as exc:
        raise ActionError("Stage not found in this contact's workspace.") from exc
    except (TransitionNotAllowed, TransitionForbidden, TransitionConditionsNotMet) as exc:
        raise ActionError(str(exc)) from exc
    db.commit()
    db.refresh(contact)
    stage_label = (
        db.query(CoreStatus.label)
        .filter(CoreStatus.id == to_stage_id, CoreStatus.tenant_id == tenant_id)
        .scalar()
    )
    _fan_out_contact(db, contact, tenant_id)
    return {"fromStageId": from_stage_id, "toStageId": to_stage_id, "stageLabel": stage_label}


# ── omnichannel.open_conversation / close_conversation (AC-WFP-28/29) ──────


def _trigger_channel_id(
    db: Session, tenant_id: str, contact: Contact, ctx: Dict[str, Any]
) -> Optional[str]:
    """The channel of the message or conversation that started the run, when the
    run was started by ``contact`` and the channel is in their workspace."""
    started_by = str(ctx.get("trigger.contact.id") or "")
    channel_id = str(ctx.get("trigger.channel.id") or ctx.get("trigger.channelId") or "")
    if not channel_id or (started_by and started_by != contact.id):
        return None
    return (
        db.query(Channel.id)
        .filter(
            Channel.id == channel_id,
            Channel.tenant_id == tenant_id,
            Channel.workspace_id == contact.workspace_id,
        )
        .scalar()
    )


def _status_origin(
    db: Session, tenant_id: str, contact: Contact, ctx: Dict[str, Any]
) -> Dict[str, Optional[str]]:
    return {
        "source": "workflow",
        "channelId": _trigger_channel_id(db, tenant_id, contact, ctx),
        "runId": str(ctx.get("_workflow.runId") or "") or None,
    }


def omnichannel_open_conversation(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    conv = ConversationService(db)
    current_key = conv.status_keys(tenant_id).get(contact.status_id)
    if current_key == "OPEN":
        return {"status": "OPEN", "changed": False}
    item = conv.patch_thread(
        contact.id, tenant_id, status="OPEN", actor=None,
        status_origin=_status_origin(db, tenant_id, contact, ctx),
    )
    return {"status": item.status, "changed": True}


def omnichannel_close_conversation(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    close_reason_id = str(config.get("closeReasonId") or "").strip()
    if not close_reason_id:
        raise ActionError("Close reason is not configured.")
    note = render_field(config.get("note"), ctx).strip() or None
    try:
        item = ConversationService(db).close_thread(
            contact.id, tenant_id, close_reason_id=close_reason_id, note=note, actor=None,
            status_origin=_status_origin(db, tenant_id, contact, ctx),
        )
    except ThreadAlreadyClosed as exc:
        raise ActionError("This conversation is already closed.") from exc
    except CloseReasonNotFound as exc:
        raise ActionError("Close reason not found in this workspace.") from exc
    except CloseReasonInactive as exc:
        raise ActionError("Close reason is inactive.") from exc
    return {"status": item.status, "closeReasonId": close_reason_id}


# ── omnichannel.add_comment (AC-WFP-30) ─────────────────────────────────────


def omnichannel_add_comment(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    contact = _load_contact(db, tenant_id, config, ctx)
    body = render_field(config.get("body"), ctx)
    if not body.strip():
        raise ActionError("Comment is empty after merging.")
    try:
        item = MessageService(db).add_internal_note(contact.id, tenant_id, actor_user_id=None, body=body)
    except ThreadNotFound as exc:
        raise ActionError("Contact not found.") from exc
    except SendRejected as exc:
        raise ActionError(exc.message) from exc
    _forward_note(db, tenant_id, contact, item, ctx)
    return {"messageId": item.id}


def _forward_note(
    db: Session, tenant_id: str, contact: Contact, item: MessageItem, ctx: Dict[str, Any]
) -> None:
    """Send `message.note` to the subscribed webhook endpoints. The envelope id
    is the note's own id, the same on every delivery attempt. No contact thread:
    a note moves no last message, unread count or reply window. The note is
    already saved, so nothing here fails the step."""
    if ctx.get("_workflow.sandboxOnly") is True:
        return
    message_id = item.id
    try:
        from .webhook_delivery import (
            consumer_message_payload,
            enqueue_event,
            enqueue_workspace_event,
        )

        workflow_id = str(ctx.get("_workflow.workflowId") or "") or None
        workflow_name = (
            db.query(Workflow.name)
            .filter(Workflow.id == workflow_id, Workflow.tenant_id == tenant_id)
            .scalar()
        )
        workflow = {
            "id": workflow_id,
            "name": workflow_name,
            "runId": str(ctx.get("_workflow.runId") or "") or None,
        }
        # The channel of the message or conversation that started the run, when
        # this contact started it and the channel is in their workspace.
        channel = None
        started_by = str(ctx.get("trigger.contact.id") or "")
        channel_id = str(ctx.get("trigger.channel.id") or ctx.get("trigger.channelId") or "")
        if channel_id and started_by in ("", contact.id):
            channel = (
                db.query(Channel)
                .filter(
                    Channel.id == channel_id,
                    Channel.tenant_id == tenant_id,
                    Channel.workspace_id == contact.workspace_id,
                )
                .first()
            )
        row = (
            db.query(ConversationMessage)
            .filter(
                ConversationMessage.id == message_id, ConversationMessage.tenant_id == tenant_id
            )
            .one()
        )

        def data():  # built per endpoint payload version
            return {
                "message": consumer_message_payload(item, row),
                "source": "workflow",
                "workflow": workflow,
            }

        event_id = f"{message_id}:note"
        if channel is not None:
            enqueue_event(db, channel, "message.note", event_id, data)
        else:
            enqueue_workspace_event(
                db, tenant_id, contact.workspace_id, "message.note", event_id, data
            )
    except Exception:  # noqa: BLE001 - forwarding never fails the step
        db.rollback()
        logger.exception("message.note forwarding failed for %s", message_id)


# ── omnichannel.ask_question / omnichannel.wait (AC-WFP-43/44/50/53) ────────


def _parked_run_ids(ctx: Dict[str, Any]) -> tuple:
    """The parking preconditions every suspending node shares: a real persisted
    run to park, and a walk that can actually be resumed (never a debug pass)."""
    run_id = str(ctx.get("_workflow.runId") or "")
    workflow_id = str(ctx.get("_workflow.workflowId") or "")
    node_id = str(ctx.get("_workflow.nodeId") or "")
    if not (run_id and workflow_id and node_id):
        raise ActionError("This step can only run inside a workflow run.")
    if ctx.get("_workflow.canPark") is not True:
        raise ActionError("This step cannot be executed on its own - run the whole workflow.")
    return run_id, workflow_id, node_id


def omnichannel_ask_question(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """AC-WFP-43/44/51/53: send the configured question through the ONE send
    path, write ONE wait row keyed (tenant, workspace, contact) with the answer
    spec + deadline, then PARK the run (`WorkflowPaused`). It never returns an
    output - the resume supplies `answer`/`answerRaw`/`answerKey`/`timedOut`/
    `reason` when the contact replies or the deadline passes."""
    from app.workflow_engine.parking import WorkflowPaused

    from . import workflow_waits as waits

    _require_module_active(db, tenant_id)
    run_id, workflow_id, node_id = _parked_run_ids(ctx)
    contact = _load_contact(db, tenant_id, config, ctx)

    answer_type = str(config.get("answerType") or "text").strip().lower()
    if answer_type not in waits.ANSWER_TYPES:
        raise ActionError("Answer type is not configured.")
    choices = [str(c).strip() for c in (config.get("choices") or []) if str(c).strip()]
    if answer_type == "choice":
        if not choices:
            raise ActionError("Choices are not configured.")
        if len(choices) > waits.MAX_CHOICES:
            raise ActionError(f"A question can offer at most {waits.MAX_CHOICES} choices.")
    try:
        retry_limit = int(str(config.get("retryLimit") or 0))
    except ValueError as exc:
        raise ActionError("Retry limit must be a number.") from exc
    if retry_limit < 0 or retry_limit > waits.MAX_RETRY_LIMIT:
        raise ActionError(f"Retry limit must be between 0 and {waits.MAX_RETRY_LIMIT}.")

    limits: Dict[str, float] = {}
    if answer_type == "number":
        for key, label in (("minValue", "Lowest number"), ("maxValue", "Highest number")):
            text = str(config.get(key) if config.get(key) is not None else "").strip()
            if not text:
                continue
            try:
                limits[key] = float(text)
            except ValueError as exc:
                raise ActionError(f"{label} must be a number.") from exc
            if not math.isfinite(limits[key]):
                raise ActionError(f"{label} must be a number.")
        if limits.get("minValue", -math.inf) > limits.get("maxValue", math.inf):
            raise ActionError("Lowest number is above the highest number.")

    # Deadline BEFORE the send: a misconfigured timeout must not leave the
    # contact holding a question nobody will ever resume.
    wait_for = waits.duration_to_delta(config.get("timeoutValue"), config.get("timeoutUnit"))
    if wait_for.total_seconds() < waits.MIN_TIMEOUT_SECONDS:
        if str(config.get("timeoutUnit") or "").strip().lower() == "seconds":
            raise ActionError(f"Timeout must be at least {waits.MIN_TIMEOUT_SECONDS} seconds.")
    deadline = datetime.now(timezone.utc) + wait_for
    # One open question per contact (D-A5-9) - checked BEFORE sending, so a
    # refused second Ask never messages the contact.
    if waits.find_open_question(db, tenant_id, contact.id, contact.workspace_id) is not None:
        raise ActionError("This contact already has an open question.")

    spec: Dict[str, Any] = {
        "answerType": answer_type,
        "choices": choices,
        "retryLimit": retry_limit,
        "retryMessage": render_field(config.get("retryMessage"), ctx),
        "question": render_field(config.get("message"), ctx),
        # The resume path has no run context - pin what a re-ask needs now.
        "channelId": str(ctx.get("trigger.channel.id") or "") or None,
        "sandboxOnly": ctx.get("_workflow.sandboxOnly") is True,
        "saveFieldKey": str(config.get("saveFieldKey") or "").strip() or None,
        "saveTagId": str(config.get("saveTagId") or "").strip() or None,
        **limits,
    }
    sent_text = waits.question_text(spec)

    # Open the wait BEFORE sending (plan 31 review nit): the pre-check above
    # closes the common case but not a genuine concurrent race on the
    # one-question-per-contact unique constraint - opening first means a race
    # LOSER raises here and never sends a question, instead of sending one the
    # contact can never resume.
    try:
        wait_row = waits.open_wait(
            db,
            tenant_id=tenant_id,
            run_id=run_id,
            workflow_id=workflow_id,
            node_id=node_id,
            kind=waits.KIND_QUESTION,
            deadline_at=deadline,
            contact=contact,
            answer_spec=spec,
            is_test=ctx.get("_workflow.isTest") is True,
        )
    except waits.WaitError as exc:
        raise ActionError(str(exc)) from exc

    # Template mode sends the approved template as authored (Meta owns the
    # body) - the numbered choice list is a TEXT-mode affordance only; either
    # way the answer matcher accepts the label or its number.
    try:
        item = _send_configured_message(
            db, tenant_id, config, ctx, contact_id=contact.id,
            text_override=sent_text if str(config.get("mode") or "text") != "template" else None,
        )
    except Exception:
        # Belt-and-braces (plan 31 review round 2, B2): a failed send must
        # never leave the JUST-OPENED wait row queued in this transaction.
        # `run_workflow`'s generic terminal-branch cleanup
        # (`app.workflow_engine.parking.run_wait_cleanup`) already drops every
        # wait row for a run that ends failed/succeeded, so this is
        # defense-in-depth for any caller that invokes this action outside
        # that walk.
        from ..models import WorkflowWait

        db.query(WorkflowWait).filter(WorkflowWait.id == wait_row.id).delete(
            synchronize_session=False
        )
        raise
    db.commit()
    waits.schedule_wait_deadline(wait_row.id, tenant_id, deadline)

    raise WorkflowPaused(
        output={
            "waiting": True,
            "kind": waits.KIND_QUESTION,
            "question": sent_text,
            "answerType": answer_type,
            "choices": choices,
            "retryLimit": retry_limit,
            "messageId": item.id,
            "timeoutAt": deadline.isoformat().replace("+00:00", "Z"),
        }
    )


def omnichannel_wait(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """AC-WFP-50: park the run on a bare deadline. The wait row carries NO
    contact, so an inbound message never shortens it - only the beat sweep
    resumes it, on the node's single out port."""
    from app.workflow_engine.parking import WorkflowPaused

    from . import workflow_waits as waits

    _require_module_active(db, tenant_id)
    run_id, workflow_id, node_id = _parked_run_ids(ctx)
    try:
        delta = waits.duration_to_delta(config.get("waitValue"), config.get("waitUnit"))
    except waits.WaitError as exc:
        raise ActionError(str(exc)) from exc
    deadline = datetime.now(timezone.utc) + delta
    try:
        waits.open_wait(
            db,
            tenant_id=tenant_id,
            run_id=run_id,
            workflow_id=workflow_id,
            node_id=node_id,
            kind=waits.KIND_DELAY,
            deadline_at=deadline,
            is_test=ctx.get("_workflow.isTest") is True,
        )
    except waits.WaitError as exc:
        raise ActionError(str(exc)) from exc
    db.commit()
    raise WorkflowPaused(
        output={
            "waiting": True,
            "kind": waits.KIND_DELAY,
            "resumeAt": deadline.isoformat().replace("+00:00", "Z"),
        }
    )


# ── omnichannel.business_hours (plan sprint-4/31 S5, AC-WFP-56) ─────────────


def _step_workspace(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> str:
    """The live workspace a time step names: this tenant's, and the workflow
    owner's when a workspace key owns the workflow."""
    workspace_id = render_field(config.get("workspaceId"), ctx).strip()
    if not workspace_id:
        raise ActionError("Workspace is empty after merging.")
    owner = _owner_workspace(db, tenant_id, ctx)
    if owner and workspace_id != owner:
        raise _outside_owner_workspace("workspace")
    workspace = (
        db.query(Workspace)
        .filter(
            Workspace.id == workspace_id,
            Workspace.tenant_id == tenant_id,
            Workspace.is_trashed.is_(False),
        )
        .first()
    )
    if workspace is None:
        raise ActionError("Workspace not found.")
    return workspace_id


def omnichannel_business_hours(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    """Branch by whether "now" falls inside the workspace's configured
    business hours (workspace row -> tenant default -> fails loudly rather
    than guessing, AC-WFP-56). A registry-driven BRANCHING action (D-A5-14) -
    the executor's generic `ports`/`branch` seam, no special case here."""
    from .business_hours import MissingBusinessHours, evaluate

    _require_module_active(db, tenant_id)
    workspace_id = _step_workspace(db, tenant_id, config, ctx)
    try:
        is_open, tzname, checked_at = evaluate(db, tenant_id, workspace_id)
    except MissingBusinessHours as exc:
        raise ActionError(str(exc)) from exc
    return {
        "isOpen": is_open,
        "checkedAt": checked_at.isoformat().replace("+00:00", "Z"),
        "timezone": tzname,
        "branch": "inside" if is_open else "outside",
    }
