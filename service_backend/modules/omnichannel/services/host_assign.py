"""``omnichannel.assign_to`` - a workflow step that asks the host app to assign
the chat.

The host owns the staff, their turn order and who may be assigned; this step
sends the host action ``assign_staff`` with a ``mode`` over the same signed call
as Call Host App and reads the answer. A host that declares that action without
a ``mode`` input does not support the step.

One way asks for an AI agent of the host instead (#549): the host action
``assign_ai_agent``, for a host that declares it with the input
``alsoFromPerson``. The host decides, so "no" is a normal answer.
"""
import json
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.workflow import WorkflowRun

from ..models import Channel, Contact
from .event_service import _resolve_active_channel_id
from .host_call import host_for_run, send_signed
from .workflow_actions import (
    OWN_MESSAGES,
    ActionError,
    _load_contact,
    _owner_workspace,
    _require_module_active,
)

ACTION_KEY = "assign_staff"
AI_AGENT = "ai_agent"
AI_AGENT_ACTION_KEY = "assign_ai_agent"
MODES = (
    ("user", "A named person"),
    ("round_robin", "Take turns"),
    ("least_open", "Fewest open chats"),
    ("lead_owner", "Lead owner"),
    ("unassign", "Unassign"),
    (AI_AGENT, "An AI agent"),
)
LIST_MODES = ("round_robin", "least_open")
MAX_STAFF = 50
MAX_HOST_TEXT = 500


def _declares_input(actions: List[Dict[str, Any]], action_key: str, input_key: str) -> bool:
    return any(
        action["key"] == action_key and any(f["key"] == input_key for f in action["inputs"])
        for action in actions or []
    )


def supports_assign_to(actions: List[Dict[str, Any]]) -> bool:
    """Does the host declare ``assign_staff`` with the ``mode`` input?"""
    return _declares_input(actions, ACTION_KEY, "mode")


def supports_ai_agent(actions: List[Dict[str, Any]]) -> bool:
    """Does the host declare ``assign_ai_agent`` with the ``alsoFromPerson`` input?"""
    return _declares_input(actions, AI_AGENT_ACTION_KEY, "alsoFromPerson")


def staff_ids(value: Any) -> List[str]:
    """The picked staff ids, in order, without blanks or repeats."""
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v.strip() for v in value if isinstance(v, str) and v.strip()))


def _trigger_channel(db: Session, tenant_id: str, contact: Contact, ctx: Dict[str, Any]) -> Optional[str]:
    """The channel a signed host call names, when it is in the contact's
    workspace: the one of the message or conversation that started the run, when
    this contact started it. Otherwise (a tag, a close, a field, a stage) the
    one of the run's own latest message with this contact (`OWN_MESSAGES`), else
    the one of the contact's latest message when the run was created (#540).

    Both are stored on the run: a second try, and a step after a wait, name the
    same conversation as the first, even when the customer has since written on
    another channel."""
    started_by = str(ctx.get("trigger.contact.id") or "")
    trigger_channel = str(ctx.get("trigger.channel.id") or ctx.get("trigger.channelId") or "")
    channel_id: Optional[str] = trigger_channel if started_by in ("", contact.id) else None
    own = ctx.get(OWN_MESSAGES)
    if not channel_id and own:
        channel_id = _resolve_active_channel_id(db, contact, only=own)
    if not channel_id and not trigger_channel:
        run_created_at = (
            db.query(WorkflowRun.created_at)
            .filter(
                WorkflowRun.id == str(ctx.get("_workflow.runId") or ""),
                WorkflowRun.tenant_id == tenant_id,
            )
            .scalar()
        )
        channel_id = _resolve_active_channel_id(db, contact, at=run_created_at)
    if not channel_id:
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


def _outputs(staff_id: str, name: str, assigned: bool, changed: bool, skipped: str) -> Dict[str, Any]:
    return {
        "staffId": staff_id,
        "staffName": name,
        "assigned": assigned,
        "changed": changed,
        "skippedStaff": skipped,
    }


def _result_of(reply: Dict[str, Any]) -> Dict[str, Any]:
    """The answer's ``result``, read directly: the outputs the host declares for
    the action do not filter it."""
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    if not reply.get("ok"):
        detail = parsed.get("detail") if isinstance(parsed, dict) else None
        code = f": {detail[:200]}" if isinstance(detail, str) else ""
        raise ActionError(f"The host app refused to assign (HTTP {reply.get('statusCode')}){code}.")
    result = parsed.get("result") if isinstance(parsed, dict) else None
    if not isinstance(result, dict):
        raise ActionError("The host did not answer with a result object.")
    return result


def _text(value: Any) -> str:
    return value.strip()[:MAX_HOST_TEXT] if isinstance(value, str) else ""


def _started_by_message(contact: Contact, ctx: Dict[str, Any]) -> str:
    """The id of the message that started the run, when this contact wrote it."""
    if str(ctx.get("trigger.contact.id") or "") != contact.id:
        return ""
    return str(ctx.get("trigger.message.id") or "")


def _agent_outputs(result: Dict[str, Any]) -> Dict[str, Any]:
    """An agent is nobody of the staff, so the person outputs stay empty. The
    host does not report a change apart from ``assigned``."""
    assigned = result.get("assigned")
    if not isinstance(assigned, bool):
        raise ActionError('The host result is missing "assigned".')
    return {
        **_outputs("", "", assigned, assigned, ""),
        "agentName": _text(result.get("agentName")),
        "whyNot": ""
        if assigned
        else _text(result.get("why")) or _text(result.get("reason")) or "The host gave no reason.",
    }


def omnichannel_assign_to(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    workspace_id = _owner_workspace(db, tenant_id, ctx)
    if not workspace_id:
        raise ActionError("This step can only run in a workflow built through a workspace key.")
    contact = _load_contact(db, tenant_id, config, ctx)
    mode = str(config.get("mode") or "").strip()
    if mode not in dict(MODES):
        raise ActionError("Choose how to assign.")
    inputs: Dict[str, Any] = {"contactId": contact.id}
    channel_id = _trigger_channel(db, tenant_id, contact, ctx)
    if channel_id:
        inputs["channelId"] = channel_id
    if mode == AI_AGENT:
        agent = str(config.get("agentId") or "").strip()
        if not agent:
            raise ActionError("Choose the AI agent.")
        inputs["agentId"] = agent
        inputs["alsoFromPerson"] = config.get("alsoFromPerson") is True
    else:
        inputs["mode"] = mode
    if mode == "user":
        staff = str(config.get("staffId") or "").strip()
        if not staff:
            raise ActionError("Choose the person to assign.")
        inputs["staff"] = staff
    elif mode in LIST_MODES:
        picked = staff_ids(config.get("staffIds"))
        if not 1 <= len(picked) <= MAX_STAFF:
            raise ActionError(f"Choose 1 to {MAX_STAFF} people.")
        inputs["staffIds"] = picked

    connection = host_for_run(db, tenant_id, workspace_id, ctx)
    if not supports_assign_to(connection.actions_json):
        raise ActionError("The host app does not support the Assign to step.")
    if mode == AI_AGENT and not supports_ai_agent(connection.actions_json):
        raise ActionError("The host app does not support giving a chat to an AI agent.")
    if ctx.get("_workflow.sandboxOnly") is True or ctx.get("_workflow.isTest") is True:
        # Nobody was asked, so there is no reason to give.
        agent_outputs = {"agentName": "", "whyNot": ""} if mode == AI_AGENT else {}
        return {**_outputs("", "", False, False, ""), **agent_outputs, "ok": True, "skipped": True}

    if mode == AI_AGENT:
        message_id = _started_by_message(contact, ctx)
        if message_id and _declares_input(connection.actions_json, AI_AGENT_ACTION_KEY, "triggerMessageId"):
            inputs["triggerMessageId"] = message_id
        return _agent_outputs(
            _result_of(
                send_signed(
                    connection, AI_AGENT_ACTION_KEY, workspace_id, inputs, ctx, fail_on_status=False
                )
            )
        )

    result = _result_of(
        send_signed(connection, ACTION_KEY, workspace_id, inputs, ctx, fail_on_status=False)
    )
    staff_id = result.get("staffId")
    if not isinstance(staff_id, str):
        raise ActionError('The host result is missing "staffId".')
    assigned = result.get("assigned")
    skipped = result.get("skipped") if isinstance(result.get("skipped"), list) else []
    return _outputs(
        staff_id,
        str(result.get("staffName") or ""),
        assigned if isinstance(assigned, bool) else bool(staff_id),
        result.get("changed") is True,
        ", ".join(
            str(person.get("staffName") or person.get("staffId") or "")
            for person in skipped[:MAX_STAFF]
            if isinstance(person, dict)
        ),
    )
