"""``omnichannel.host_call`` - a workflow step that calls the host app that owns
the workflow's workspace, with a signed request.

The request is one JSON POST to the workspace's host URL. It is signed with the
per-workspace secret (``X-Fx-Signature`` is the webhook signature over
``{timestamp}.{body}``) and carries the timestamp and the SHA-256 of the body,
so the host can refuse a replay and a tampered body. The host answers
``{"result": {...}}``; only the outputs the action declares are kept, each
checked against its declared type, and a later step reads them as
``nodes.<id>.result.<key>``.
"""
import hashlib
import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Tuple

from sqlalchemy.orm import Session

from app.services.url_guard import UrlGuardError, assert_deliverable, call_within
from app.workflow_engine.actions.http_actions import perform_request
from app.workflow_engine.context import render_field, step_key

from ..models import Contact
from .host_connection_service import connection_secret, creator_key_id, resolve_host
from .webhook_delivery import sign_body
from .workflow_actions import ActionError, _owner_workspace, _require_module_active

TIMEOUT_SECONDS = 15
USER_AGENT = "Foundryx-Workflows/1.0"


def _coerce(value: Any, vtype: str, label: str) -> Any:
    if vtype == "number":
        if isinstance(value, bool):
            raise ActionError(f'"{label}" must be a number.')
        if isinstance(value, (int, float)):
            return value
        try:
            f = float(str(value).strip())
        except ValueError:
            raise ActionError(f'"{label}" must be a number.') from None
        return int(f) if f.is_integer() else f
    if vtype == "boolean":
        if isinstance(value, bool):
            return value
        low = str(value).strip().lower()
        if low in ("true", "1", "yes"):
            return True
        if low in ("false", "0", "no"):
            return False
        raise ActionError(f'"{label}" must be true or false.')
    if isinstance(value, (dict, list)) or value is None:
        raise ActionError(f'"{label}" must be text.')
    return str(value)


def _rendered_inputs(action: Dict[str, Any], config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    rows = config.get("inputs")
    given: Dict[str, str] = {}
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("key") or "").strip():
            given[str(row["key"]).strip()] = render_field(row.get("value"), ctx)
    declared = {f["key"]: f for f in action["inputs"]}
    unknown = sorted(set(given) - set(declared))
    if unknown:
        raise ActionError(f'The action "{action["key"]}" has no input "{unknown[0]}".')
    out: Dict[str, Any] = {}
    for key, field in declared.items():
        raw = given.get(key, "")
        if not raw.strip():
            if field["required"]:
                raise ActionError(f'"{field["label"]}" is empty after merging.')
            continue
        out[key] = _coerce(raw, field["type"], field["label"])
    return out


def _fill_channel(
    db: Session, tenant_id: str, workspace_id: str, action: Dict[str, Any], config: Dict[str, Any],
    inputs: Dict[str, Any], ctx: Dict[str, Any],
) -> None:
    """Fill the optional text input ``channelId`` the author left empty, by the
    rule of the other host calls (`host_assign._trigger_channel`, #540), for the
    contact the ``contactId`` input names, else the run's own. What the author
    wrote is never replaced, also when it came out empty."""
    from .host_assign import _trigger_channel  # it imports this module

    declared = next((f for f in action["inputs"] if f["key"] == "channelId"), None)
    if declared is None or declared["required"] or declared["type"] != "text":
        return
    rows = config.get("inputs")
    for row in rows if isinstance(rows, list) else []:
        if (
            isinstance(row, dict)
            and str(row.get("key") or "").strip() == "channelId"
            and str(row.get("value") or "").strip()
        ):
            return
    contact_id = str(
        inputs.get("contactId") or ctx.get("trigger.contact.id") or ctx.get("trigger.record.id") or ""
    )
    contact = (
        db.query(Contact)
        .filter(
            Contact.id == contact_id, Contact.tenant_id == tenant_id, Contact.workspace_id == workspace_id
        )
        .first()
    )
    channel_id = _trigger_channel(db, tenant_id, contact, ctx) if contact is not None else None
    if channel_id:
        inputs["channelId"] = channel_id


def _result_from(action: Dict[str, Any], reply: Dict[str, Any]) -> Dict[str, Any]:
    """Only the declared outputs, typed. ``json`` is the compact reply the
    shared request reader flattens into ``json.*`` keys."""
    try:
        parsed = json.loads(reply.get("json") or "null")
    except (TypeError, ValueError):
        parsed = None
    result = parsed.get("result") if isinstance(parsed, dict) else None
    if not isinstance(result, dict):
        raise ActionError("The host did not answer with a result object.")
    out: Dict[str, Any] = {}
    for field in action["outputs"]:
        if field["key"] not in result or result[field["key"]] is None:
            raise ActionError(f'The host result is missing "{field["key"]}".')
        out[f'result.{field["key"]}'] = _coerce(result[field["key"]], field["type"], field["label"])
    return out


def host_for_run(db: Session, tenant_id: str, workspace_id: str, ctx: Dict[str, Any]) -> Any:
    """The connection this run's steps call: decided by the key that made the
    automation. Fails the step when nothing may be called."""
    key_id = creator_key_id(db, tenant_id, str(ctx.get("_workflow.workflowId") or ""))
    connection, refused = resolve_host(db, tenant_id, workspace_id, key_id)
    if refused:
        raise ActionError(refused)
    if connection is None:
        raise ActionError("No host app is connected to this workspace.")
    return connection


def send_signed(
    connection: Any,
    action_key: str,
    workspace_id: str,
    inputs: Dict[str, Any],
    ctx: Dict[str, Any],
    *,
    fail_on_status: bool = True,
) -> Dict[str, Any]:
    """POST one signed action call to the connection's host and return the
    reply of the shared request reader."""
    run_id = str(ctx.get("_workflow.runId") or "")
    node_id = str(ctx.get("_workflow.nodeId") or "")
    body = json.dumps(
        {
            "action": action_key,
            "workspaceId": workspace_id,
            "workflowId": str(ctx.get("_workflow.workflowId") or ""),
            "runId": run_id,
            "nodeId": node_id,
            "input": inputs,
        },
        separators=(",", ":"),
    ).encode("utf-8")
    timestamp = str(int(datetime.now(timezone.utc).timestamp()))
    headers = {
        "User-Agent": USER_AGENT,
        "X-Fx-Timestamp": timestamp,
        "X-Fx-Content-Sha256": hashlib.sha256(body).hexdigest(),
        "X-Fx-Signature": sign_body(connection_secret(connection), timestamp, body),
        # The same run and step always carry the same key, so a retry is recognisable.
        "X-Fx-Idempotency-Key": step_key(ctx),
    }
    url = connection.url
    started = time.monotonic()
    try:
        call_within(TIMEOUT_SECONDS, assert_deliverable, url)
    except UrlGuardError as exc:
        raise ActionError(f"URL refused: {exc}") from exc
    except TimeoutError as exc:
        raise ActionError("Request timed out.") from exc
    return perform_request(
        "POST", url, headers, body, "application/json", TIMEOUT_SECONDS, started,
        fail_on_status=fail_on_status,
    )


def omnichannel_host_call(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    workspace_id = _owner_workspace(db, tenant_id, ctx)
    if not workspace_id:
        raise ActionError("This step can only run in a workflow built through a workspace key.")
    connection = host_for_run(db, tenant_id, workspace_id, ctx)
    action_key = str(config.get("action") or "").strip()
    action = next((a for a in connection.actions_json or [] if a["key"] == action_key), None)
    if action is None:
        raise ActionError(f'The host does not declare the action "{action_key}".')
    inputs = _rendered_inputs(action, config, ctx)
    if ctx.get("_workflow.sandboxOnly") is True or ctx.get("_workflow.isTest") is True:
        return {"ok": True, "skipped": True}
    _fill_channel(db, tenant_id, workspace_id, action, config, inputs, ctx)

    reply = send_signed(connection, action_key, workspace_id, inputs, ctx)
    out = {"ok": True}
    out.update(_result_from(action, reply))
    return out
