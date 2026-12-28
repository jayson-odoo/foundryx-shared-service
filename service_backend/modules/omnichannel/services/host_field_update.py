"""``omnichannel.update_field`` with a host key (``ecohub:...``): the field is
owned by the host app, so the Shared Service asks the host to write it.

The call is one signed POST to the workspace's registered webhook endpoint (an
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
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.services.url_guard import UrlGuardError, call_within
from app.workflow_engine.actions.http_actions import perform_request

from ..models import WebhookEndpoint
from ..security import decrypt_secret
from .webhook_delivery import build_envelope, sign_body
from .webhook_service import assert_deliverable

HOST_KEY_PREFIX = "ecohub:"
EVENT_TYPE = "host.action"
TIMEOUT_SECONDS = 15
USER_AGENT = "Foundryx-Webhooks/1.0"
GENERIC_FAILURE = "The host app could not update this field."


def is_host_key(field_key: str) -> bool:
    return field_key.startswith(HOST_KEY_PREFIX)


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


def call_host_update_field(
    db: Session,
    tenant_id: str,
    *,
    action_error: type,
    workspace_id: str,
    contact_id: str,
    field_key: str,
    value: Optional[str],
    clear: bool,
    ctx: Dict[str, Any],
) -> Dict[str, Any]:
    endpoint = _endpoint(db, tenant_id, workspace_id)
    if endpoint is None:
        raise action_error("No host app is registered for this workspace.")
    run_id = str(ctx.get("_workflow.runId") or "")
    node_id = str(ctx.get("_workflow.nodeId") or "")
    event_id = f"{run_id}:{node_id}"
    envelope = build_envelope(
        EVENT_TYPE,
        workspace_id,
        None,
        event_id,
        {
            "action": "update_field",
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
