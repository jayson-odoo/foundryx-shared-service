"""`workflow.trigger` (plan sprint-4/31 S2, AC-WFP-33) - start another
PUBLISHED workflow of the SAME tenant, optionally carrying a contact id and a
merge-rendered JSON payload, from inside a running workflow.

Reuses the SAME `create_run_for_event` seam the CRUD event bus and
`WorkflowService.run_shortcut` both use (D-A3-10 precedent) - this file never
constructs a second `WorkflowRun(...)`. A CORE action (not omnichannel-owned):
the only omnichannel-specific bit is an optional, best-effort contact lookup
through the registered `omnichannel_contact` `WorkflowEntity` (generic,
guarded by the registry - core never imports the module directly).
"""
import json
import re
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from app.workflow_engine.context import render_field


class ActionError(Exception):
    """A node failed - halts the run (D14)."""


MAX_VALUES = 20
MAX_VALUE_LENGTH = 1000
_VALUE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")

# A module may refuse a hand-over (raise ``ActionError``) and add `trigger.*`
# keys the started run receives: (db, tenant_id, ctx, target_id, contact_id).
HandOverFn = Callable[[Session, str, Dict[str, Any], str, str], Dict[str, Any]]
_hand_overs: List[HandOverFn] = []

# A module may name the run's own customer, for a step that names none:
# (db, tenant_id, ctx) -> contact id, or None to leave the core default.
ContactDefaultFn = Callable[[Session, str, Dict[str, Any]], Optional[str]]
_contact_defaults: List[ContactDefaultFn] = []


def register_hand_over(fn: HandOverFn, contact_default: Optional[ContactDefaultFn] = None) -> None:
    """Idempotent."""
    if fn not in _hand_overs:
        _hand_overs.append(fn)
    if contact_default is not None and contact_default not in _contact_defaults:
        _contact_defaults.append(contact_default)


def _default_contact(db: Session, tenant_id: str, ctx: Dict[str, Any]) -> str:
    for fn in _contact_defaults:
        contact_id = fn(db, tenant_id, ctx)
        if contact_id is not None:
            return contact_id
    return str(ctx.get("trigger.record.id") or "").strip()


def _value_rows(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = (config or {}).get("values")
    return [
        r
        for r in (rows if isinstance(rows, list) else [])
        if isinstance(r, dict) and str(r.get("key") or "").strip()
    ]


def hand_over_issues(label: str, config: Dict[str, Any]) -> List[str]:
    """What stops the step's passed values from being published."""
    rows = _value_rows(config)
    issues = [
        f'"{label}": "{r["key"]}" is not a value name (a letter, then letters, digits or underscores).'
        for r in rows
        if _VALUE_NAME.fullmatch(str(r["key"]).strip()) is None
    ]
    if len(rows) > MAX_VALUES:
        issues.append(f'"{label}": at most {MAX_VALUES} values can be passed.')
    return issues


def _passed_values(config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, str]:
    """The named values, merged now; the started run reads `trigger.input.<name>`."""
    issues = hand_over_issues("Trigger another automation", config)
    if issues:
        raise ActionError(issues[0])
    return {
        str(r["key"]).strip(): render_field(r.get("value"), ctx)[:MAX_VALUE_LENGTH]
        for r in _value_rows(config)
    }


def workflow_trigger(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    from app.models.workflow import MAX_RUN_DEPTH, Workflow, WorkflowRun
    from app.workflow_engine.entities import get_workflow_entity, load_record, record_facts
    from app.workflow_engine.entity_events import (
        CodeNotAuthorized,
        create_run_for_event,
        json_safe,
    )
    from app.workflow_engine.serialization import CorrelationKeyUnresolved

    target_id = str(config.get("workflowId") or "").strip()
    if not target_id:
        raise ActionError("Workflow is not configured.")

    parent_run_id = ctx.get("_workflow.runId")
    parent_workflow_id = ctx.get("_workflow.workflowId")
    # AC-WFP-33: self-trigger is refused at PUBLISH (422, schemas.py
    # definition_issues) - this is defense in depth for a manual/debug run of
    # a draft that was never re-published after an edit.
    if parent_workflow_id and target_id == parent_workflow_id:
        raise ActionError("A workflow cannot trigger itself.")

    # `contactId` default = the run's own customer when the author leaves it
    # empty - the field is optional.
    contact_id = render_field(config.get("contactId"), ctx).strip()
    if not contact_id:
        contact_id = _default_contact(db, tenant_id, ctx)

    # Guards first: they decide what this run may learn about the target.
    handed: Dict[str, Any] = {}
    for hand_over in _hand_overs:
        handed.update(hand_over(db, tenant_id, ctx, target_id, contact_id))

    # Same bar `WorkflowService.list_shortcuts`/`run_shortcut` hold a
    # triggerable workflow to (published + active + non-trashed, same tenant).
    wf = db.query(Workflow).filter(Workflow.id == target_id, Workflow.tenant_id == tenant_id).first()
    if wf is None:
        raise ActionError("Workflow not found, not published, or archived.")
    if wf.is_trashed:
        raise ActionError(f'"{wf.name}" is archived.')
    if wf.current_version_id is None:
        raise ActionError(f'"{wf.name}" is not published.')
    if not wf.is_active:
        raise ActionError(f'"{wf.name}" is off.')
    # "accept entity omnichannel_contact (or be entity-less)" - a workflow
    # bound to some OTHER entity (e.g. `form.submitted`) makes no sense as a
    # `workflow.trigger` target; a contact id in its context would be inert.
    if wf.trigger_entity_type not in (None, "omnichannel_contact"):
        raise ActionError("Target workflow must be a manual or contact-based workflow.")

    entity_type: Optional[str] = None
    record = None
    if contact_id:
        entity = get_workflow_entity("omnichannel_contact")
        if entity is not None:
            record = load_record(db, entity, tenant_id, contact_id)
            if record is None:
                raise ActionError("Contact not found.")
            entity_type = "omnichannel_contact"

    payload_raw = render_field(config.get("payload"), ctx).strip()
    extra_payload: Dict[str, Any] = {}
    if payload_raw:
        try:
            parsed = json.loads(payload_raw)
        except ValueError:
            extra_payload = {"raw": payload_raw}
        else:
            extra_payload = parsed if isinstance(parsed, dict) else {"value": parsed}

    # Depth threads off the CURRENT run row (the flat ctx has no depth key) so
    # a chain of `workflow.trigger` actions still hits the existing loop-guard
    # depth cap (D5 parity) - never a second unbounded chaining mechanism.
    current_depth = 0
    if parent_run_id:
        current_depth = (
            db.query(WorkflowRun.depth).filter(WorkflowRun.id == parent_run_id).scalar() or 0
        )
    new_depth = current_depth + 1
    if new_depth > MAX_RUN_DEPTH:
        raise ActionError("Workflow chain depth limit reached.")

    ev: Dict[str, Any] = {
        "entity_type": entity_type,
        "action": "workflow_triggered",
        "tenant_id": tenant_id,
        "record_id": contact_id or None,
        "actor": None,
        "changes": None,
        "extra": {},
        # Coerced like every other event producer: these land in the child
        # run's JSON `trigger_payload_json`, and a contact's date facts are
        # real datetimes (an uncoerced fact 500s the INSERT, plan 31 S4).
        "record_facts": json_safe(
            record_facts(db, entity_type, record) if entity_type and record is not None else {}
        ),
        "source": (
            {"run_id": parent_run_id, "workflow_id": parent_workflow_id, "depth": current_depth}
            if parent_run_id
            else None
        ),
    }

    parent_name = (
        db.query(Workflow.name)
        .filter(Workflow.id == parent_workflow_id, Workflow.tenant_id == tenant_id)
        .scalar()
        if parent_workflow_id
        else None
    )
    try:
        run = create_run_for_event(
            db,
            wf,
            ev,
            depth=new_depth,
            extra_context={
                "source": "workflow",
                "parentRunId": parent_run_id,
                "parentWorkflowId": parent_workflow_id,
                "parentWorkflowName": parent_name,
                "contactId": contact_id or None,
                "payload": extra_payload,
                **handed,  # a module may add to these, or blank one of them
            },
            inputs=_passed_values(config, ctx),
        )
    except CodeNotAuthorized as exc:
        raise ActionError(
            "Target workflow's published version is not authorized to run automatically."
        ) from exc
    except CorrelationKeyUnresolved as exc:
        raise ActionError(str(exc)) from exc
    if run is None:
        raise ActionError("Workflow not found, not published, or archived.")
    return {"runId": run.id, "workflowId": wf.id, "workflowName": wf.name}
