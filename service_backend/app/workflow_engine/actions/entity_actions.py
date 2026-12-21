"""Entity actions (plan sprint-2/09 D8) - move a record's status through its
state machine, or patch whitelisted fields. Both act as the synthetic Workflow
actor (authorized at publish, D10); every load is tenant-scoped. Their writes
emit ``entity.updated`` / ``status_changed`` domain events → loop-guarded by the
originating run chain (D5). The run owns the transaction (``commit=False``).
"""
from typing import Any, Dict, Optional, Set

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.workflow_engine.context import render_field
from app.workflow_engine.entities import attr_for, get_workflow_entity, load_record


class ActionError(Exception):
    """A node failed - halts the run (D14)."""


def _resolve_record(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]):
    entity_type = config.get("entityType")
    entity = get_workflow_entity(str(entity_type or ""))
    if entity is None:
        raise ActionError(f'Unknown entity "{entity_type}".')
    record_id = render_field(config.get("recordId"), ctx).strip()
    if not record_id:
        raise ActionError("Record id is empty after merging.")
    record = load_record(db, entity, tenant_id, record_id)
    if record is None:
        raise ActionError(f'{entity.label} "{record_id}" not found in this tenant.')
    return entity, record


def entity_transition_status(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    from app.services.status_machine import StatusMachineError, transition

    entity, record = _resolve_record(db, tenant_id, config, ctx)
    if not entity.has_status:
        raise ActionError(f"{entity.label} has no state machine.")
    to_status_id = str(config.get("toStatus") or "")
    if not to_status_id:
        raise ActionError("No target status configured.")
    try:
        # Synthetic Workflow actor (None = system); the run owns the commit.
        transition(db, entity.entity_type, record, to_status_id, actor=None, tenant_id=tenant_id, commit=False)
    except StatusMachineError as exc:
        raise ActionError(str(exc)) from exc
    return {"status": to_status_id, "recordId": getattr(record, "id", None)}


def _workflow_author_keys(db: Session, tenant_id: str, ctx: Dict[str, Any]) -> Optional[Set[str]]:
    """The permission keys of the person the run acts for (FOSS-25).

    - A debug pass acts for the person debugging it (``_workflow.callerId``,
      set by the executor, never from trigger data).
    - An event or schedule run of the published version acts for the
      publisher of that version; ``None`` (trusted) only when the system
      published it (seed, migration).
    - Every other run executes the DRAFT (manual Run, test-trigger run), so it
      acts for the person who started it (``run.actor_id``), never for the
      publisher: someone with ``workflows.manage`` could otherwise edit an
      Admin-published draft and run it with the Admin's ceiling.
    No person to attribute = act with no rights (fail closed)."""
    from app.dependencies import effective_permission_keys
    from app.models.user import User
    from app.models.workflow import (
        TRIGGER_EVENT,
        TRIGGER_SCHEDULE,
        WorkflowRun,
        WorkflowVersion,
    )

    author_id: Optional[str]
    if "_workflow.callerId" in ctx:
        author_id = str(ctx.get("_workflow.callerId") or "") or None
    else:
        run_id = ctx.get("_workflow.runId")
        run = (
            db.query(WorkflowRun).filter(WorkflowRun.id == run_id, WorkflowRun.tenant_id == tenant_id).first()
            if run_id
            else None
        )
        if run is None:
            return set()  # no run to attribute: act with no rights (fail closed)
        version = (
            db.query(WorkflowVersion)
            .filter(WorkflowVersion.id == run.version_id, WorkflowVersion.workflow_id == run.workflow_id)
            .first()
            if run.version_id
            else None
        )
        runs_published_version = (
            version is not None
            and run.triggered_by in (TRIGGER_EVENT, TRIGGER_SCHEDULE)
            and run.definition_snapshot_json == version.definition_json
        )
        if runs_published_version:
            if not version.published_by:
                return None  # system publish (seed, migration): trusted
            author_id = version.published_by
        else:
            author_id = run.actor_id
    if not author_id:
        return set()
    author = (
        db.query(User)
        .filter(User.id == author_id, User.tenant_id == tenant_id, User.is_trashed.is_(False))
        .first()
    )
    return effective_permission_keys(author) if author is not None else set()


def _guard_user_status(
    db: Session, tenant_id: str, record: Any, pending: Dict[str, str], ctx: Dict[str, Any]
) -> None:
    """FOSS-25: a workflow changing a user's status passes the same checks as
    the user form - an assignable status, the target within the workflow
    author's rights, and never the tenant's last active Admin."""
    from app.services.admin_guards import (
        LAST_ADMIN_DETAIL,
        TARGET_OUTRANKS_CALLER_DETAIL,
        LastAdminRemoval,
        TargetOutranksCaller,
    )
    from app.services.user_service import ASSIGNABLE_STATUSES, UserService, status_locked

    status = str(pending["status"] or "").strip().upper()
    if status not in ASSIGNABLE_STATUSES:
        raise ActionError(f'"{pending["status"]}" is not a user status.')
    if status_locked(record) and status != record.status:
        raise ActionError("An invited user's status changes only when they set a password.")
    pending["status"] = status
    try:
        UserService(db).guard_access_change(
            record, tenant_id, status=status, caller_keys=_workflow_author_keys(db, tenant_id, ctx)
        )
    except TargetOutranksCaller as exc:
        raise ActionError(TARGET_OUTRANKS_CALLER_DETAIL) from exc
    except LastAdminRemoval as exc:
        raise ActionError(LAST_ADMIN_DETAIL) from exc


def entity_update(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    from app.workflow_engine.entity_events import emit_entity_event

    entity, record = _resolve_record(db, tenant_id, config, ctx)
    assignments = config.get("assignments") or []
    pending: Dict[str, str] = {}
    for row in assignments:
        if not isinstance(row, dict):
            continue
        # The UI sends camelCase field keys; the whitelist + the column are
        # snake_case - normalize to the ONE canonical attr (the guard must
        # compare what the producer emits, not an incidentally-equal form).
        attr = attr_for(str(row.get("field") or ""))
        if attr not in entity.writable:
            raise ActionError(f'Field "{attr}" is not writable on {entity.label}.')
        pending[attr] = render_field(row.get("value"), ctx)

    if not pending:
        return {"recordId": getattr(record, "id", None)}

    if entity.entity_type == "role" and "name" in pending:
        from app.services.admin_guards import is_admin_role

        # Same lock as the role form: the system Admin role's name is a code
        # contract (App Store grants, the grant sweep and the FOSS-25 last-Admin
        # guard find it by name; "Platform Admin" on the platform tenant).
        if is_admin_role(record) and pending["name"] != record.name:
            raise ActionError("The Admin role is managed by the system.")

    if entity.entity_type == "user" and "status" in pending:
        _guard_user_status(db, tenant_id, record, pending, ctx)

    # B11 (plan-25 round-3 codex triage): an entity with its own validated
    # write path (type coercion, normalization, realtime/webhook fan-out)
    # routes through it INSTEAD OF the raw setattr loop below, so a workflow
    # write can't silently skip every other writer's side effects.
    if entity.apply_update is not None:
        try:
            entity.apply_update(db, record, pending, None)
        except (ActionError, SQLAlchemyError):
            # A database error is raised unwrapped: the executor reduces it to
            # fixed text, so its driver message never becomes a node error.
            raise
        except Exception as exc:  # noqa: BLE001 - surface as a clean node failure
            raise ActionError(str(exc)) from exc
        return {"recordId": getattr(record, "id", None)}

    changes: Dict[str, Dict[str, Any]] = {}
    for attr, new_value in pending.items():
        old_value = getattr(record, attr, None)
        if str(old_value) != new_value:
            setattr(record, attr, new_value)
            changes[attr] = {"from": old_value, "to": new_value}
    if changes:
        db.add(record)
        db.flush()
        # Its write is a domain event → may trigger other workflows (loop-guarded).
        emit_entity_event(
            db, entity.entity_type, "updated", record, tenant_id=tenant_id, actor_id=None, changes=changes
        )
    return {"recordId": getattr(record, "id", None)}
