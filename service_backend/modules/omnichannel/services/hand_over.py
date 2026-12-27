"""Trigger another automation (ecohub-nextjs #1482) for omnichannel: a
workspace-owned automation may only start one of the same workspace, for a
contact of that workspace, and one chain may only grow so far. The started run
gets the same customer: `trigger.contact.*`, conversation and channel."""
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.models.workflow import WorkflowRun
from app.workflow_engine.actions.workflow_trigger_actions import ActionError

from ..models import Channel, Contact, WorkflowOwner
from .workflow_actions import _outside_owner_workspace, _owner_workspace, _trigger_channel_id

# Most runs one chain of automations may hold, on top of the depth limit: a
# depth limit alone still lets every run start many more.
MAX_CHAIN_RUNS = 25


def _chain_size(db: Session, tenant_id: str, run_id: str) -> int:
    """Runs already in the chain ``run_id`` belongs to, counted up to the cap."""
    root = run_id
    for _ in range(MAX_CHAIN_RUNS):
        parent = (
            db.query(WorkflowRun.triggered_by_run_id)
            .filter(WorkflowRun.id == root, WorkflowRun.tenant_id == tenant_id)
            .scalar()
        )
        if not parent:
            break
        root = parent
    total, frontier = 1, [root]
    while frontier and total < MAX_CHAIN_RUNS:
        frontier = [
            row.id
            for row in db.query(WorkflowRun.id)
            .filter(WorkflowRun.tenant_id == tenant_id, WorkflowRun.triggered_by_run_id.in_(frontier))
            .limit(MAX_CHAIN_RUNS)
        ]
        total += len(frontier)
    return total


def _is_owned(db: Session, tenant_id: str, workflow_id: str) -> bool:
    return (
        db.query(WorkflowOwner.workflow_id)
        .filter(WorkflowOwner.tenant_id == tenant_id, WorkflowOwner.workflow_id == workflow_id)
        .first()
        is not None
    )


def own_customer(db: Session, tenant_id: str, ctx: Dict[str, Any]) -> Optional[str]:
    """The customer of a workspace-owned run. A message event's record is the
    message, so the contact is read first. Staff workflows keep the core default."""
    if not _owner_workspace(db, tenant_id, ctx):
        return None
    return str(ctx.get("trigger.contact.id") or ctx.get("trigger.record.id") or "")


def hand_over(
    db: Session, tenant_id: str, ctx: Dict[str, Any], target_id: str, contact_id: str
) -> Dict[str, Any]:
    owner = _owner_workspace(db, tenant_id, ctx)
    handed: Dict[str, Any] = {}
    if not owner and _is_owned(db, tenant_id, target_id):
        # A staff automation's name stays out of a workspace key's run history.
        handed["parentWorkflowName"] = None
    if owner:
        owned = (
            db.query(WorkflowOwner.workflow_id)
            .filter(
                WorkflowOwner.tenant_id == tenant_id,
                WorkflowOwner.workspace_id == owner,
                WorkflowOwner.workflow_id == target_id,
            )
            .first()
        )
        if owned is None:
            raise _outside_owner_workspace("automation")
        run_id = str(ctx.get("_workflow.runId") or "")
        if run_id and _chain_size(db, tenant_id, run_id) >= MAX_CHAIN_RUNS:
            raise ActionError(f"Too many automations were started from one run (limit {MAX_CHAIN_RUNS}).")
    if not contact_id:
        return handed
    contact = (
        db.query(Contact).filter(Contact.id == contact_id, Contact.tenant_id == tenant_id).first()
    )
    if contact is None:
        return handed
    if owner and contact.workspace_id != owner:
        raise _outside_owner_workspace("contact")
    name = " ".join(p for p in [contact.first_name, contact.last_name] if p).strip()
    handed.update({
        "contact.id": contact.id,
        "contact.name": name or contact.phone or "",
        "contact.phone": contact.phone,
        "conversationId": contact.id,
        "workspaceId": contact.workspace_id,
    })
    channel_id = _trigger_channel_id(db, tenant_id, contact, ctx)
    channel = None
    if channel_id:
        channel = db.query(Channel).filter(Channel.id == channel_id, Channel.tenant_id == tenant_id).first()
    if channel is not None:
        handed.update({"channel.id": channel.id, "channel.name": channel.name, "channelType": channel.channel_type})
    return handed
