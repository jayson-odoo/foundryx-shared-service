"""An automation started by another system (ecohub-nextjs #1483).

Each workflow with an Incoming webhook trigger can have one address. The
address holds a long random id and decides the tenant, workspace and workflow;
nothing in a request can choose another. A request is accepted only when it is
signed with the workflow's secret over ``"{timestamp}." + raw body`` and the
timestamp is within five minutes. Every reason to refuse before that point,
and a workflow that is not running, gives the same ``404``.

The secret is made here, stored Fernet-encrypted, returned once when it is made
and never again: it is not part of the workflow definition, a run, a log or the
catalog.

``X-Fx-Event-Id`` starts one run: its hash is the run's unique request key.
A signed request starts at most one run too (#526): each accepted one is kept
in ``incoming_webhook_requests`` until its time window has passed.
The contact is looked up, never created.
"""
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from cryptography.fernet import InvalidToken
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.config import settings
from app.models.workflow import Workflow, WorkflowVersion
from app.secrets import decrypt_secret, encrypt_secret
from app.workflow_engine.entity_events import (
    CodeNotAuthorized,
    build_shortcut_event,
    create_run_for_event,
)
from app.workflow_engine.serialization import CorrelationKeyUnresolved

from ..api_auth import gateway_key_enabled
from ..models import Contact, IncomingWebhook, IncomingWebhookRequest, WorkflowOwner
from . import key_limits, run_stops

logger = logging.getLogger(__name__)

TRIGGER = "omnichannel.incoming_webhook"
CONTACT_BY = ("phone", "email", "contactId")
MAX_BODY_BYTES = 64 * 1024
MAX_AGE_SECONDS = 300
# Servers whose clocks differ a little still agree on what is remembered.
_CLOCK_MARGIN_SECONDS = 60
REQUESTS_PER_MINUTE = 60
_MAX_VALUE = 1000
_MAX_EVENT_ID = 128
_SECRET_PREFIX = "whsec_"
_HOOK_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def not_found() -> ApiError:
    return ApiError(404, "not_found", "Not found.")


def public_url(hook_id: str) -> str:
    return f"{str(settings.public_base_url).rstrip('/')}/api/v1/omnichannel/hooks/{hook_id}"


# ── the workspace's side ─────────────────────────────────────────────────────


def _row(db: Session, tenant_id: str, workflow_id: str) -> Optional[IncomingWebhook]:
    return (
        db.query(IncomingWebhook)
        .filter(IncomingWebhook.tenant_id == tenant_id, IncomingWebhook.workflow_id == workflow_id)
        .first()
    )


def settings_view(db: Session, tenant_id: str, workflow_id: str) -> Dict[str, Any]:
    """The address and the last signed request. Never the secret. The caller
    has already checked that the workflow is the workspace's. A switched-off
    address reads as having no secret: a new one switches it on."""
    row = _row(db, tenant_id, workflow_id)
    if row is None:
        return {"url": None, "secretSet": False, "lastRequest": None}
    last = None
    if row.last_received_at is not None:
        last = {
            "receivedAt": row.last_received_at,
            "outcome": row.last_outcome,
            "body": row.last_body_json,
            "runId": row.last_run_id,
        }
    return {
        "url": public_url(row.hook_id), "secretSet": row.disabled_at is None, "lastRequest": last
    }


def new_secret(
    db: Session, tenant_id: str, workspace_id: str, workflow_id: str, created_by: str
) -> Dict[str, str]:
    """Make (or replace) the secret. The old one stops working at once; the
    address stays, and is on again if it was switched off. ``created_by`` owns
    the address from now on."""
    secret = _SECRET_PREFIX + secrets.token_urlsafe(32)
    # Locked and read again: a revoke may be switching this address off.
    row = (
        db.query(IncomingWebhook)
        .filter(IncomingWebhook.tenant_id == tenant_id, IncomingWebhook.workflow_id == workflow_id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if row is None:
        row = IncomingWebhook(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            workflow_id=workflow_id,
            hook_id=secrets.token_urlsafe(32),
        )
        db.add(row)
    row.secret_encrypted = encrypt_secret({"secret": secret})
    row.created_by = created_by
    row.disabled_at = None
    db.commit()
    return {"url": public_url(row.hook_id), "secret": secret}


# ── the other system's side ──────────────────────────────────────────────────


def _over_limit(hook_id: str) -> bool:
    """Requests per minute for one address. An unreachable Redis allows, as the
    key limits do."""
    key = f"omni:hook:{hashlib.sha256(hook_id.encode()).hexdigest()[:32]}:{int(time.time() // 60)}"
    try:
        client = key_limits.get_redis()
        count = client.incr(key)
        if count == 1:
            client.expire(key, 120)
    except Exception:  # noqa: BLE001 - the limiter never takes the route down
        logger.warning("incoming webhook limit unavailable")
        return False
    return count > REQUESTS_PER_MINUTE


def _stored_secret(row: Optional[IncomingWebhook]) -> Optional[str]:
    if row is None:
        return None
    try:
        return decrypt_secret(row.secret_encrypted)["secret"]
    except (InvalidToken, KeyError, ValueError):
        logger.error("incoming webhook %s: the stored secret cannot be read", row.id)
        return None


def _signed(secret: str, timestamp: str, signature: str, raw: bytes) -> bool:
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > 12:
        return False
    if abs(time.time() - int(timestamp)) > MAX_AGE_SECONDS:
        return False
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}".encode(), signature.encode("utf-8", "replace"))


def _published_config(db: Session, wf: Workflow) -> Optional[Dict[str, Any]]:
    version = (
        db.query(WorkflowVersion)
        .filter(WorkflowVersion.id == wf.current_version_id, WorkflowVersion.workflow_id == wf.id)
        .first()
    )
    for node in ((version.definition_json if version else None) or {}).get("nodes") or []:
        if node.get("kind") == "trigger" and node.get("type") == TRIGGER:
            return node.get("config") or {}
    return None


def _refuse_constant(name: str) -> None:
    raise ValueError(f"{name} is not JSON")


def parse_body(raw: bytes) -> Optional[Dict[str, Any]]:
    """The posted JSON object, or ``None`` for anything the database could not
    keep: not an object, ``NaN``, or half of a surrogate pair."""
    try:
        body = json.loads(raw.decode("utf-8"), parse_constant=_refuse_constant)
        json.dumps(body, ensure_ascii=False).encode("utf-8")
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def value_at(body: Any, path: str) -> Any:
    """``a.b.0.c`` into the posted JSON; ``None`` when it is not there."""
    current = body
    for part in str(path or "").strip().split("."):
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isascii() and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value[:_MAX_VALUE]
    return json.dumps(value, ensure_ascii=False)[:_MAX_VALUE]


def _find_contact(db: Session, tenant_id: str, workspace_id: str, by: str, value: Any) -> Optional[Contact]:
    """Find only, inside the workspace. More than one match is no match."""
    text = _text(value).strip()
    if not text or "\x00" in text or isinstance(value, (dict, list, bool)):
        return None
    query = db.query(Contact).filter(
        Contact.tenant_id == tenant_id, Contact.workspace_id == workspace_id
    )
    if by == "email":
        query = query.filter(func.lower(Contact.email) == text.lower())
    elif by == "phone":
        digits = "".join(c for c in text if c.isdigit())
        if not digits:
            return None
        query = query.filter(Contact.phone_digits == digits)
    else:
        query = query.filter(Contact.id == text)
    found = query.limit(2).all()
    return found[0] if len(found) == 1 else None


def _accepted_key(db: Session, webhook_id: str, request_hash: str) -> Optional[str]:
    """The request key kept with this signed request, ``None`` when it is new."""
    return (
        db.query(IncomingWebhookRequest.request_key)
        .filter(
            IncomingWebhookRequest.webhook_id == webhook_id,
            IncomingWebhookRequest.request_hash == request_hash,
        )
        .scalar()
    )


def _remember(db: Session, row: IncomingWebhook, request_hash: str, request_key: str, timestamp: str) -> bool:
    """Keep this signed request; the caller commits. ``False`` when it is
    already kept. The unique key makes a second worker wait for the first."""
    signed_at = datetime.fromtimestamp(int(timestamp), timezone.utc)
    try:
        with db.begin_nested():
            db.add(
                IncomingWebhookRequest(
                    tenant_id=row.tenant_id,
                    webhook_id=row.id,
                    request_hash=request_hash,
                    request_key=request_key,
                    expires_at=signed_at + timedelta(seconds=MAX_AGE_SECONDS + _CLOCK_MARGIN_SECONDS),
                )
            )
    except IntegrityError:
        return False
    return True


def _record(db: Session, row: IncomingWebhook, outcome: str, body: Any, *, run_id=None, contact_id=None) -> None:
    row.last_received_at = datetime.now(timezone.utc)
    row.last_outcome = outcome
    row.last_body_json = body
    row.last_run_id = run_id
    row.last_contact_id = contact_id
    db.commit()


def receive(db: Session, hook_id: str, raw: bytes, *, timestamp: str, signature: str, event_id: str) -> bool:
    """One request from the other system. ``True`` for a repeat."""
    if _HOOK_ID_RE.fullmatch(hook_id) is None:
        raise not_found()
    if _over_limit(hook_id):
        raise ApiError(429, "rate_limited", "Too many requests for this address.").with_retry_after(60)
    row = db.query(IncomingWebhook).filter(IncomingWebhook.hook_id == hook_id).first()
    # The same work for an unknown address as for a bad signature.
    secret = _stored_secret(row)
    if not _signed(secret or secrets.token_urlsafe(32), timestamp, signature, raw) or not secret:
        raise not_found()

    tenant_id, workspace_id = row.tenant_id, row.workspace_id
    wf = (
        db.query(Workflow)
        .join(
            WorkflowOwner,
            (WorkflowOwner.workflow_id == Workflow.id) & (WorkflowOwner.tenant_id == Workflow.tenant_id),
        )
        .filter(
            Workflow.id == row.workflow_id,
            Workflow.tenant_id == tenant_id,
            WorkflowOwner.workspace_id == workspace_id,
            Workflow.is_active.is_(True),
            Workflow.is_trashed.is_(False),
            Workflow.current_version_id.isnot(None),
        )
        .first()
    )
    config = _published_config(db, wf) if wf is not None else None
    if config is None or row.disabled_at is not None or not gateway_key_enabled(db, tenant_id, workspace_id):
        raise not_found()

    body = parse_body(raw)
    if body is None:
        _record(db, row, "invalid_request", None)
        raise ApiError(422, "invalid_request", "The body must be a JSON object.")
    if not event_id or len(event_id) > _MAX_EVENT_ID:
        _record(db, row, "invalid_request", body)
        raise ApiError(422, "invalid_request", "X-Fx-Event-Id must be 1 to 128 characters.")

    by = config.get("contactBy") if config.get("contactBy") in CONTACT_BY else "phone"
    contact = _find_contact(db, tenant_id, workspace_id, by, value_at(body, config.get("contactPath")))
    # Every stored copy that names a contact carries their id, so an erase finds it.
    named = contact.id if contact is not None else None
    request_key = hashlib.sha256(event_id.encode("utf-8", "replace")).hexdigest()
    request_hash = hashlib.sha256(signature.encode()).hexdigest()
    first = run_stops.requested_run(db, tenant_id, wf.id, request_key)
    accepted_key = _accepted_key(db, row.id, request_hash)
    if contact is None and first is None and accepted_key is None:
        _record(db, row, "contact_not_found", body)
        raise ApiError(422, "contact_not_found", "No contact of this workspace matches.")
    if accepted_key is None and not _remember(db, row, request_hash, request_key, timestamp):
        # The same signed request arrived twice at once.
        accepted_key = _accepted_key(db, row.id, request_hash)
    if first is not None or accepted_key is not None:
        first = first or run_stops.requested_run(db, tenant_id, wf.id, accepted_key)
        _record(db, row, "duplicate", body, run_id=first.id if first else None, contact_id=named)
        return True

    values = {
        str(item["key"]): _text(value_at(body, item.get("path")))
        for item in config.get("inputs") or []
        if isinstance(item, dict) and item.get("key")
    }
    row_id, workflow_id, contact_id = row.id, wf.id, contact.id
    ev = build_shortcut_event(
        db,
        "omnichannel_contact",
        contact,
        tenant_id=tenant_id,
        actor=SimpleNamespace(id=f"webhook:{row_id}", name="Incoming webhook", email=""),
    )
    ev["action"] = "incoming_webhook"
    try:
        run = create_run_for_event(
            db, wf, ev, depth=0, inputs=values, extra_context={"requestKey": request_key}
        )
    except IntegrityError:
        # The same event id arrived twice at once.
        db.rollback()
        first = run_stops.requested_run(db, tenant_id, workflow_id, request_key)
        if first is None:
            raise
        row = db.get(IncomingWebhook, row_id)
        _remember(db, row, request_hash, request_key, timestamp)
        _record(db, row, "duplicate", body, run_id=first.id, contact_id=contact_id)
        return True
    except (CodeNotAuthorized, CorrelationKeyUnresolved):
        raise not_found()
    if run is None:
        raise not_found()
    _record(db, db.get(IncomingWebhook, row_id), "started", body, run_id=run.id, contact_id=contact_id)
    return False


def sweep_requests(db: Session, *, now: Optional[datetime] = None) -> int:
    """Remove the requests whose time window has passed. Returns how many."""
    removed = (
        db.query(IncomingWebhookRequest)
        .filter(IncomingWebhookRequest.expires_at < (now or datetime.now(timezone.utc)))
        .delete(synchronize_session=False)
    )
    db.commit()
    return removed


def trigger_issues(config: Dict[str, Any], key_pattern) -> List[str]:
    """What stops an Incoming webhook trigger from being published."""
    out: List[str] = []
    if config.get("contactBy") not in CONTACT_BY:
        out.append("Choose how the customer is matched.")
    if not str(config.get("contactPath") or "").strip():
        out.append("Name the field that holds the customer.")
    rows = config.get("inputs") or []
    if not isinstance(rows, list) or len(rows) > 20:
        return out + ["An incoming webhook keeps at most 20 values."]
    seen: set = set()
    for index, row in enumerate(rows, start=1):
        row = row if isinstance(row, dict) else {}
        key, name = str(row.get("key") or ""), str(row.get("label") or "").strip()
        if not name or not str(row.get("path") or "").strip():
            out.append(f"Value {index} needs a name and a field.")
        elif key_pattern.fullmatch(key) is None or key in seen:
            out.append(f'"{name}" has no usable key. Remove it and add it again.')
        seen.add(key)
    return out
