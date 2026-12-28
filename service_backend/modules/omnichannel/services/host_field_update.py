"""``omnichannel.update_field`` with a host key (``ecohub:...``): the field is
owned by the host app, so the Shared Service asks the host to write it.

When the host connection of the run declares the action ``update_field``, the
host is asked over the same signed call as Assign to (``_ask_host``, #537). A key
with a host of its own (a test server) never uses the webhook, which is another
server: when that host is revoked, removed or does not declare the action, the
step fails. In every other case the webhook event below is sent. A step makes one of the two
calls, never both.

The event is one signed POST to the workspace's registered webhook endpoint (an
ACTIVE all-channels endpoint that subscribes to ``host.action``), signed exactly
like an event delivery (``X-Fx-Signature`` over ``{timestamp}.{body}`` with the
endpoint's secret). The body is the usual event envelope; ``data`` is:

    {"action": "update_field", "contactId", "conversationId", "fieldKey",
     "value" (the rendered text, null when clearing), "clear", "runId"}

The host answers 2xx ``{"ok": true}`` when it wrote the field. Any other answer
fails the run; the message shown is the host's ``message``, or a generic one when
it sends none. Unlike an event delivery nothing is queued or retried: the run
waits for the answer, and ``X-Fx-Event-Id`` is stable per run and step so the
host can recognise a repeated call.
"""
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.services.url_guard import UrlGuardError, call_within
from app.workflow_engine.actions.http_actions import ActionError as RequestError, perform_request
from app.workflow_engine.context import step_key

from ..models import Contact, HostKeyConnection, WebhookEndpoint
from ..security import decrypt_secret
from .host_assign import _trigger_channel
from .host_call import send_signed
from .host_connection_service import creator_key_id, resolve_host
from .webhook_delivery import build_envelope, sign_body
from .webhook_service import assert_deliverable
from .workflow_actions import _owner_workspace

HOST_KEY_PREFIX = "ecohub:"
EVENT_TYPE = "host.action"
ACTION_KEY = "update_field"
TIMEOUT_SECONDS = 15
USER_AGENT = "Foundryx-Webhooks/1.0"
GENERIC_FAILURE = "The host app could not update this field."
NOT_DECLARED = (
    "The test server this automation was made on does not take field updates yet, "
    "so nothing was updated."
)


def is_host_key(field_key: str) -> bool:
    return field_key.startswith(HOST_KEY_PREFIX)


def declares_update_field(actions: Optional[List[Dict[str, Any]]]) -> bool:
    return any(a.get("key") == ACTION_KEY for a in actions or [])


def _endpoint(db: Session, tenant_id: str, workspace_id: str) -> Optional[WebhookEndpoint]:
    rows = (
        db.query(WebhookEndpoint)
        .filter(
            WebhookEndpoint.tenant_id == tenant_id,
            WebhookEndpoint.workspace_id == workspace_id,
            WebhookEndpoint.channel_id.is_(None),
            WebhookEndpoint.status == "ACTIVE",
        )
        .order_by(WebhookEndpoint.created_at, WebhookEndpoint.id)
        .all()
    )
    return next((r for r in rows if EVENT_TYPE in (r.events_json or [])), None)


def _host_message(reply: Dict[str, Any]) -> str:
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    message = parsed.get("message") if isinstance(parsed, dict) else None
    return message.strip() if isinstance(message, str) and message.strip() else ""


def _declaring_host(db: Session, tenant_id: str, ctx: Dict[str, Any], action_error: type) -> Any:
    """The host connection of this run when it declares ``update_field``, else
    None: the webhook event is sent. Read on every run, so a host that declares
    the action later is called from the next run on."""
    workspace_id = _owner_workspace(db, tenant_id, ctx)
    if not workspace_id:
        return None  # made in the dashboard: no key, so no host connection
    key_id = creator_key_id(db, tenant_id, str(ctx.get("_workflow.workflowId") or ""))
    connection, refused = resolve_host(db, tenant_id, workspace_id, key_id)
    if refused:
        # The key has, or had, its own server. The webhook may be another one,
        # so the update must not move there. Assign to refuses the same.
        raise action_error(refused)
    if connection is None:
        return None
    if declares_update_field(connection.actions_json):
        return connection
    if isinstance(connection, HostKeyConnection):
        raise action_error(NOT_DECLARED)
    return None


def _ask_host(
    db: Session,
    tenant_id: str,
    connection: Any,
    *,
    action_error: type,
    contact: Contact,
    field_key: str,
    value: Optional[str],
    clear: bool,
    ctx: Dict[str, Any],
) -> None:
    inputs: Dict[str, Any] = {"contactId": contact.id}
    channel_id = _trigger_channel(db, tenant_id, contact, ctx)
    if channel_id:
        inputs["channelId"] = channel_id
    inputs.update({"fieldKey": field_key, "value": None if clear else value, "clear": clear})
    workspace_id = contact.workspace_id
    # As for the event: no transaction stays open while the host answers, and a
    # run whose worker dies then stays "running" instead of starting again.
    # Taken out of the session, the connection is not read again after the commit.
    db.expunge(connection)
    db.commit()
    try:
        reply = send_signed(connection, ACTION_KEY, workspace_id, inputs, ctx, fail_on_status=False)
    except RequestError as exc:
        raise action_error(str(exc)) from exc
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    answer = parsed if isinstance(parsed, dict) else {}
    if reply.get("ok") is not True or answer.get("ok") is False:
        # Other host actions put their reason in `detail`.
        detail = answer.get("detail")
        raise action_error(
            _host_message(reply)
            or (detail.strip()[:200] if isinstance(detail, str) else "")
            or f"The host app could not update this field (HTTP {reply.get('statusCode')})."
        )
    if not isinstance(answer.get("result"), dict):
        raise action_error("The host did not answer with a result object.")


def call_host_update_field(
    db: Session,
    tenant_id: str,
    *,
    action_error: type,
    contact: Contact,
    field_key: str,
    value: Optional[str],
    clear: bool,
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    connection = _declaring_host(db, tenant_id, ctx, action_error)
    if connection is not None:
        _ask_host(
            db, tenant_id, connection, action_error=action_error, contact=contact,
            field_key=field_key, value=value, clear=clear, ctx=ctx,
        )
        return {"fieldKey": field_key, "value": None if clear else value}
    workspace_id, contact_id = contact.workspace_id, contact.id
    endpoint = _endpoint(db, tenant_id, workspace_id)
    if endpoint is None:
        raise action_error("No host app is registered for this workspace.")
    run_id = str(ctx.get("_workflow.runId") or "")
    event_id = step_key(ctx)
    envelope = build_envelope(
        EVENT_TYPE,
        workspace_id,
        None,
        event_id,
        {
            "action": ACTION_KEY,
            "contactId": contact_id,
            "conversationId": str(ctx.get("trigger.conversationId") or contact_id),
            "fieldKey": field_key,
            "value": None if clear else value,
            "clear": clear,
            "runId": run_id,
        },
    )
    body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    try:
        secret = decrypt_secret(endpoint.secret_encrypted)
    except Exception as exc:  # noqa: BLE001 - an undecryptable secret cannot sign
        raise action_error("The host app's signing secret could not be read.") from exc
    timestamp = str(int(datetime.now(timezone.utc).timestamp()))
    headers = {
        "User-Agent": USER_AGENT,
        "X-Fx-Event-Id": event_id,
        "X-Fx-Event-Type": EVENT_TYPE,
        "X-Fx-Timestamp": timestamp,
        "X-Fx-Content-Sha256": hashlib.sha256(body).hexdigest(),
        "X-Fx-Signature": sign_body(secret, timestamp, body),
    }
    url = endpoint.url
    # No transaction stays open while the host answers.
    db.commit()
    started = time.monotonic()
    try:
        call_within(TIMEOUT_SECONDS, assert_deliverable, url)
    except UrlGuardError as exc:
        raise action_error(f"URL refused: {exc}") from exc
    except TimeoutError as exc:
        raise action_error("Request timed out.") from exc
    reply = perform_request(
        "POST", url, headers, body, "application/json", TIMEOUT_SECONDS, started, fail_on_status=False
    )
    if reply.get("ok") is not True:
        raise action_error(_host_message(reply) or GENERIC_FAILURE)
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict) and parsed.get("ok") is False:
        raise action_error(_host_message(reply) or GENERIC_FAILURE)
    return {"fieldKey": field_key, "value": None if clear else value}
