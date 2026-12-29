"""Stop when, and what runs in a chat (ecohub-nextjs #1479).

Every run of a key-built workflow that belongs to a chat gets a
``contact_runs`` row as it is created, so queued runs are covered too. A stop
comes from the event itself (a colleague's reply, a colleague's assignment, the
chat closing, or the Stop button), never from a sweep:

* a queued or parked run is cancelled at once, and its open question dropped,
  so the customer's next message is an ordinary message;
* a run that is executing right now holds its own row lock, so it is only
  marked; the executor asks before each step and before a pause.

A run is never stopped by its own step (the run the session is executing).
When a run pauses, and when a paused run ends, subscribed webhook endpoints are
sent ``automation.run`` after the commit.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session, object_session

from app.models.user import User
from app.models.workflow import (
    RUN_CANCELLED,
    RUN_FAILED,
    RUN_PENDING,
    RUN_RUNNING,
    RUN_SUCCESS,
    RUN_WAITING,
    Workflow,
    WorkflowRun,
)
from app.workflow_engine.entity_events import current_origin
from app.workflow_engine.executor import register_step_guard
from app.workflow_engine.parking import run_wait_cleanup

from ..models import Channel, Contact, ContactRun, WorkflowOwner, WorkflowWait

logger = logging.getLogger(__name__)

REPLY = "stopOnReply"
ASSIGN = "stopOnAssign"
CLOSE = "stopOnClose"

ACTIVE = (RUN_PENDING, RUN_RUNNING, RUN_WAITING)
_ENDED = (RUN_SUCCESS, RUN_FAILED, RUN_CANCELLED)
_CHANGED = "omni_run_states"
# ``db.info`` key: who a key caller says is acting, for the stop reason.
ACTOR_NAME = "omni_actor_name"
# Who the host says caused an open or close (`actor.type`), for trigger filters.
ACTOR_SOURCE = "omni_actor_source"


# ── the run index ────────────────────────────────────────────────────────────


def _index_new_run(mapper, connection, run: WorkflowRun) -> None:
    payload = run.trigger_payload_json or {}
    extra = payload.get("omnichannel") if isinstance(payload.get("omnichannel"), dict) else {}
    candidates = [str(c) for c in (extra.get("contactId"), payload.get("recordId")) if c]
    if not candidates:
        return
    workspace_id = connection.execute(
        select(WorkflowOwner.workspace_id).where(
            WorkflowOwner.tenant_id == run.tenant_id,
            WorkflowOwner.workflow_id == run.workflow_id,
        )
    ).scalar()
    if workspace_id is None:
        return
    contact_id = connection.execute(
        select(Contact.id).where(
            Contact.tenant_id == run.tenant_id,
            Contact.workspace_id == workspace_id,
            Contact.id.in_(candidates),
        )
    ).scalar()
    if contact_id is None:
        return
    connection.execute(
        ContactRun.__table__.insert().values(
            tenant_id=run.tenant_id,
            workspace_id=workspace_id,
            contact_id=contact_id,
            run_id=run.id,
            workflow_id=run.workflow_id,
            request_id=(payload.get("eventData") or {}).get("requestKey"),
            paused=False,
        )
    )


def _note_state(mapper, connection, run: WorkflowRun) -> None:
    if run.status != RUN_WAITING and run.status not in _ENDED:
        return
    if not inspect(run).attrs.status.history.has_changes():
        return
    session = object_session(run)
    if session is not None:
        session.info.setdefault(_CHANGED, {})[run.id] = run.tenant_id


def requested_run(
    db: Session, tenant_id: str, workflow_id: str, request_id: Optional[str]
) -> Optional[WorkflowRun]:
    """The run this request key already started. A row whose run retention has
    removed is dropped, so its key is free again."""
    if not request_id:
        return None
    row = (
        db.query(ContactRun)
        .filter(
            ContactRun.tenant_id == tenant_id,
            ContactRun.workflow_id == workflow_id,
            ContactRun.request_id == request_id,
        )
        .first()
    )
    if row is None:
        return None
    run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.id == row.run_id, WorkflowRun.tenant_id == tenant_id)
        .first()
    )
    if run is None:
        db.delete(row)
        db.flush()
    return run


# ── stopping ─────────────────────────────────────────────────────────────────


def _trigger_config(run: WorkflowRun) -> Dict[str, Any]:
    for node in (run.definition_snapshot_json or {}).get("nodes") or []:
        if node.get("kind") == "trigger":
            return node.get("config") or {}
    return {}


def active_runs(db: Session, tenant_id: str, contact_id: str) -> List[tuple]:
    """``(ContactRun, WorkflowRun)`` for the chat's unfinished runs, oldest first."""
    return (
        db.query(ContactRun, WorkflowRun)
        .join(
            WorkflowRun,
            (WorkflowRun.id == ContactRun.run_id) & (WorkflowRun.tenant_id == ContactRun.tenant_id),
        )
        .filter(
            ContactRun.tenant_id == tenant_id,
            ContactRun.contact_id == contact_id,
            WorkflowRun.status.in_(ACTIVE),
        )
        .order_by(WorkflowRun.created_at, WorkflowRun.id)
        .all()
    )


def stop(db: Session, row: ContactRun, reason: str) -> None:
    """Stop one run of the index. The caller commits."""
    row.stop_reason = reason
    db.flush()
    query = db.query(WorkflowRun).filter(
        WorkflowRun.id == row.run_id,
        WorkflowRun.tenant_id == row.tenant_id,
        WorkflowRun.status.in_((RUN_PENDING, RUN_WAITING)),
    )
    if db.get_bind().dialect.name == "postgresql":
        # A locked row is executing: the step guard ends it.
        query = query.with_for_update(skip_locked=True)
    run = query.populate_existing().first()
    if run is None:
        return
    run_wait_cleanup(db, run)
    run.status = RUN_CANCELLED
    run.error = reason
    run.finished_at = datetime.now(timezone.utc)
    run.paused_node_id = None
    run.resume_state_json = None
    db.flush()


def stop_matching(db: Session, contact: Contact, setting: str, reason: str, *, own_run: Optional[str] = None) -> None:
    """Stop the chat's runs whose trigger has ``setting`` on. The run doing the
    work (``own_run``, else the run this session is executing) is left alone."""
    own_run = own_run or (current_origin(db) or {}).get("run_id")
    for row, run in active_runs(db, contact.tenant_id, contact.id):
        if run.id == own_run or _trigger_config(run).get(setting) is not True:
            continue
        stop(db, row, reason)


def _requested_stop(db: Session, run: WorkflowRun) -> Optional[str]:
    return (
        db.query(ContactRun.stop_reason)
        .filter(ContactRun.tenant_id == run.tenant_id, ContactRun.run_id == run.id)
        .scalar()
    )


# ── the events that stop ─────────────────────────────────────────────────────


def colleague_name(db: Session, tenant_id: str, user_id: Optional[str]) -> Optional[str]:
    """The name of a signed-in user of this tenant, else ``None``."""
    if not user_id:
        return None
    user = db.query(User).filter(User.id == user_id, User.tenant_id == tenant_id).first()
    return (user.name or user.email) if user is not None else None


def on_reply(db: Session, contact: Contact, name: str) -> None:
    stop_matching(db, contact, REPLY, f"Stopped because {name} replied")


def on_agent_send(
    db: Session,
    contact: Contact,
    *,
    named: Optional[str],
    user_id: Optional[str],
    external_agent_id: Optional[str],
) -> None:
    """A message left the business. It is a colleague's reply when the key
    caller named a person who is not automatic (``named``), or a signed-in user
    or embed agent sent it. An automation's own send never is."""
    if current_origin(db) is not None:
        return
    name = named or colleague_name(db, contact.tenant_id, user_id)
    if name is None and external_agent_id:
        name = "a colleague"
    if name is not None:
        on_reply(db, contact, name)


def on_assigned(db: Session, contact: Contact, name: str, *, own_run: Optional[str] = None) -> None:
    stop_matching(db, contact, ASSIGN, f"Stopped because {name} assigned the chat", own_run=own_run)


def on_closed(db: Session, contact: Contact, name: Optional[str]) -> None:
    reason = f"Stopped because {name} closed the chat" if name else "Stopped because the chat was closed"
    stop_matching(db, contact, CLOSE, reason)


# ── the chat's list and its Stop button ──────────────────────────────────────


def chat_runs(db: Session, tenant_id: str, workspace_id: str, identifier: str) -> List[Dict[str, Any]]:
    from .public_gateway_service import PublicGatewayService

    contact = PublicGatewayService(db)._resolve_contact(tenant_id, workspace_id, identifier)
    rows = [(row, run) for row, run in active_runs(db, tenant_id, contact.id) if not run.is_test]
    names = dict(
        db.query(Workflow.id, Workflow.name).filter(
            Workflow.tenant_id == tenant_id, Workflow.id.in_({run.workflow_id for _, run in rows})
        )
    )
    return [
        {
            "runId": run.id,
            "workflowId": run.workflow_id,
            "workflowName": names.get(run.workflow_id, ""),
            "status": run.status,
            "startedAt": run.started_at or run.created_at,
            "waitingOn": waiting_on(db, tenant_id, run.id) if run.status == RUN_WAITING else None,
        }
        for row, run in rows
    ]


def stop_from_chat(
    db: Session, tenant_id: str, workspace_id: str, identifier: str, run_id: str, staff_name: str
) -> Optional[str]:
    """Stop one run of this chat. Its status afterwards, or ``None`` when the
    run is not one of this chat's. A finished run is left as it is."""
    from .public_gateway_service import PublicGatewayService

    contact = PublicGatewayService(db)._resolve_contact(tenant_id, workspace_id, identifier)
    found = (
        db.query(ContactRun, WorkflowRun)
        .join(
            WorkflowRun,
            (WorkflowRun.id == ContactRun.run_id) & (WorkflowRun.tenant_id == ContactRun.tenant_id),
        )
        .filter(
            ContactRun.tenant_id == tenant_id,
            ContactRun.workspace_id == workspace_id,
            ContactRun.contact_id == contact.id,
            ContactRun.run_id == run_id,
        )
        .first()
    )
    if found is None:
        return None
    row, run = found
    if run.status not in ACTIVE:
        return run.status
    stop(db, row, f"Stopped by {staff_name}")
    db.commit()
    return RUN_CANCELLED


# ── automation.run ───────────────────────────────────────────────────────────


def waiting_on(db: Session, tenant_id: str, run_id: str) -> Optional[str]:
    kind = (
        db.query(WorkflowWait.kind)
        .filter(WorkflowWait.tenant_id == tenant_id, WorkflowWait.run_id == run_id)
        .scalar()
    )
    if kind is None:
        return None
    return "question" if kind == "question" else "wait"


def _report(db: Session, tenant_id: str, run_id: str) -> None:
    row = (
        db.query(ContactRun)
        .filter(ContactRun.tenant_id == tenant_id, ContactRun.run_id == run_id)
        .first()
    )
    run = (
        db.query(WorkflowRun)
        .filter(WorkflowRun.id == run_id, WorkflowRun.tenant_id == tenant_id)
        .first()
    )
    if row is None or run is None or run.is_test:
        return
    if run.status == RUN_WAITING and not row.paused:
        state, row.paused = "waiting", True
    elif run.status in _ENDED and row.paused:
        state, row.paused = "ended", False
    else:
        return
    name = (
        db.query(Workflow.name)
        .filter(Workflow.id == run.workflow_id, Workflow.tenant_id == tenant_id)
        .scalar()
    )
    body = {
        "run": {
            "id": run.id,
            "workflowId": run.workflow_id,
            "workflowName": name,
            "contactId": row.contact_id,
            "state": state,
            "waitingOn": waiting_on(db, tenant_id, run.id) if state == "waiting" else None,
            "status": run.status,
            "reason": run.error,
        }
    }
    payload = (run.trigger_payload_json or {}).get("omnichannel") or {}
    channel = None
    if payload.get("channelId"):
        channel = (
            db.query(Channel)
            .filter(
                Channel.id == payload["channelId"],
                Channel.tenant_id == tenant_id,
                Channel.workspace_id == row.workspace_id,
            )
            .first()
        )
    workspace_id = row.workspace_id
    db.commit()
    from .webhook_delivery import enqueue_event, enqueue_workspace_event

    event_id = f"{run.id}:{state}"
    if channel is not None:
        enqueue_event(db, channel, "automation.run", event_id, lambda: body)
    else:
        enqueue_workspace_event(db, tenant_id, workspace_id, "automation.run", event_id, lambda: body)


def _drain(committed: Session) -> None:
    changed = committed.info.pop(_CHANGED, None)
    if not changed:
        return
    try:
        db = Session(bind=committed.get_bind())
        try:
            for run_id, tenant_id in changed.items():
                _report(db, tenant_id, run_id)
        finally:
            db.close()
    except Exception:  # noqa: BLE001 - a report never breaks the run
        logger.exception("automation.run report failed")


def _discard(session: Session) -> None:
    session.info.pop(_CHANGED, None)


_registered = False


def register_run_stops() -> None:
    """Idempotent."""
    global _registered
    register_step_guard(_requested_stop)
    if _registered:
        return
    _registered = True
    event.listen(WorkflowRun, "after_insert", _index_new_run)
    event.listen(WorkflowRun, "after_update", _note_state)
    event.listen(Session, "after_commit", _drain)
    event.listen(Session, "after_rollback", _discard)
