"""Consumer webhook delivery outbox (Slice 4, AC-01-23/24).

The inbound pipeline calls ``enqueue_event`` after it persists a message/status/
contact change. That fans the event to every ACTIVE endpoint that subscribed to
the type and covers the channel (its own, or an all-channels endpoint of the
channel's tenant and workspace), writing a durable ``webhook_deliveries`` row per endpoint
and queuing the HTTP POST. While the workspace is off (tenant may not sign in,
module inactive, workspace trashed) nothing is queued, and a queued delivery that
reaches its attempt in that state ends FAILED with no change to the endpoint's
failure counter. ``dispatch`` runs one attempt with an HMAC signature;
on failure it backs off, and after N dead-letters the endpoint auto-disables.

Delivery NEVER runs synchronously inside inbound processing and is fully failure-
isolated - a broken/slow consumer can't 500 or block a WhatsApp message landing
in the inbox.
"""
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Union

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import release_read_transactions
from app.services import webhook_post as _core_post
from app.services.url_guard import GuardedAsyncTransport as GuardedTransport
from app.services.url_guard import UrlGuardError

from ..api_auth import gateway_key_enabled
from ..models import Channel, ConversationMessage, WebhookDelivery, WebhookEndpoint
from ..schemas import MessageItem
from ..security import decrypt_secret
from . import payload_version
from .webhook_service import AUTO_DISABLE_THRESHOLD, WebhookError, assert_deliverable

logger = logging.getLogger(__name__)

# Exponential backoff between attempts (seconds): ~1m, 5m, 25m, 1h, 6h.
_BACKOFF = [60, 300, 1500, 3600, 21600]
MAX_ATTEMPTS = len(_BACKOFF) + 1  # 6 total attempts before dead-letter
# One attempt (connect, headers and body together) ends by this deadline; read
# at call time. An httpx timeout is per read, so the total is enforced here.
DELIVERY_DEADLINE_SECONDS = 10
# Most response-body bytes read; the status code alone decides success.
RESPONSE_BYTE_CAP = _core_post.RESPONSE_BYTE_CAP
DEADLINE_ERROR = _core_post.DEADLINE_ERROR
# Below the worker's 300 second soft limit (app/workflow_engine/worker.py:84-85).
DUE_RUN_BUDGET_SECONDS = 240
# Reject a timestamp older than this on the consumer side (advisory - documented).
SIGNATURE_TOLERANCE_SECONDS = 300


def _backoff_seconds(attempt: int) -> int:
    """Delay before the NEXT attempt, given how many attempts have run."""
    idx = min(attempt - 1, len(_BACKOFF) - 1)
    return _BACKOFF[max(idx, 0)]


def build_envelope(
    event_type: str,
    workspace_id: str,
    channel_id: Optional[str],
    event_id: str,
    data: Dict[str, Any],
    occurred_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """``channel_id`` is None for a workspace-level event with no channel."""
    when = occurred_at or datetime.now(timezone.utc)
    return {
        "id": event_id,
        "type": event_type,
        "workspaceId": workspace_id,
        "channelId": channel_id,
        "occurredAt": when.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "data": data,
    }


def sign_body(secret: str, timestamp: str, body: bytes) -> str:
    """`sha256=` HMAC over ``{timestamp}.{rawbody}`` - timestamp-bound so a
    captured body can't be replayed against a different time."""
    mac = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + body,
        hashlib.sha256,
    )
    return "sha256=" + mac.hexdigest()


def _active_endpoints(
    db: Session,
    tenant_id: str,
    workspace_id: str,
    channel_id: Optional[str],
    event_type: str,
) -> List[WebhookEndpoint]:
    """Subscribed ACTIVE endpoints for an event. With a ``channel_id``: that
    channel's own endpoints plus the all-channels ones (``channel_id`` NULL);
    with None: the all-channels ones only. Always filtered by tenant and
    workspace, which is the only boundary of an all-channels row."""
    covers = WebhookEndpoint.channel_id.is_(None)
    if channel_id is not None:
        covers = or_(WebhookEndpoint.channel_id == channel_id, covers)
    rows = (
        db.query(WebhookEndpoint)
        .filter(
            WebhookEndpoint.tenant_id == tenant_id,
            WebhookEndpoint.workspace_id == workspace_id,
            covers,
            WebhookEndpoint.status == "ACTIVE",
        )
        .all()
    )
    return [r for r in rows if event_type in (r.events_json or [])]


def consumer_message_payload(item: MessageItem, row: ConversationMessage) -> Dict[str, Any]:
    """The consumer-facing message object shared by `message.inbound` and
    `message.outbound`: media rides an ABSOLUTE, API-key-authed gateway URL
    (plan 12 AC-12-11) and uses mimeType/filename/size, distinct from the
    internal FE naming."""
    from app.config import settings

    payload = item.model_dump(mode="json")
    if row.media_key:
        payload["mediaUrl"] = f"{settings.public_base_url}/omnichannel/media/{row.id}"
        payload["mimeType"] = payload.pop("mediaMime", None)
        payload["filename"] = payload.pop("mediaFilename", None)
        payload["size"] = payload.pop("mediaSize", None)
    return payload


def _fan_out(
    db: Session,
    tenant_id: str,
    workspace_id: str,
    channel_id: Optional[str],
    event_type: str,
    event_id: str,
    data: Union[Dict[str, Any], Callable[[], Dict[str, Any]]],
    extra_channel_ids: Optional[List[str]] = None,
    min_version: int = payload_version.V1,
) -> int:
    """Shared body of ``enqueue_event`` / ``enqueue_workspace_event``. Creates
    durable delivery rows + queues each POST. Failure-isolated: never raises.
    ``data`` may be a callable: it runs only when at least one endpoint
    subscribes, so a scope with no subscriber pays nothing to build the payload.
    It runs once per payload version among the endpoints, inside
    ``payload_version.serializing``, so a key gated to a higher version reaches
    only the endpoints that opted in; a prebuilt dict is the same for every
    version, so data that dumps a versioned shape must be a callable."""
    try:
        endpoints = _active_endpoints(db, tenant_id, workspace_id, channel_id, event_type)
        # Further channels whose own endpoints are also told: one delivery per endpoint.
        seen = {ep.id for ep in endpoints}
        for extra in extra_channel_ids or []:
            for ep in _active_endpoints(db, tenant_id, workspace_id, extra, event_type):
                if ep.id not in seen:
                    seen.add(ep.id)
                    endpoints.append(ep)
        # ``min_version`` holds back a delivery that did not exist before that
        # version; an event type new at a version is listed in the registry.
        floor = max(min_version, payload_version.EVENT_MIN_VERSION.get(event_type, payload_version.V1))
        endpoints = [ep for ep in endpoints if payload_version.effective(ep.payload_version) >= floor]
        if not endpoints:
            return 0
        # Same state check as the key routes; an error here is logged below.
        if not gateway_key_enabled(db, tenant_id, workspace_id):
            return 0
        # One body per payload version among the endpoints, each built at that
        # version; a NULL endpoint version is version 1 (today's exact body).
        envelopes: Dict[int, Dict[str, Any]] = {}
        occurred_at = datetime.now(timezone.utc)  # one event: one time in every body
        for ep in endpoints:
            version = payload_version.effective(ep.payload_version)
            if version not in envelopes:
                with payload_version.serializing(version):
                    body = data() if callable(data) else data
                envelopes[version] = build_envelope(
                    event_type, workspace_id, channel_id, event_id, body, occurred_at
                )
        delivery_ids: List[str] = []
        for ep in endpoints:
            row = WebhookDelivery(
                tenant_id=ep.tenant_id,
                endpoint_id=ep.id,
                event_id=event_id,
                event_type=event_type,
                payload_json=envelopes[payload_version.effective(ep.payload_version)],
                status="PENDING",
                next_attempt_at=datetime.now(timezone.utc),
            )
            db.add(row)
            db.flush()
            delivery_ids.append(row.id)
        db.commit()
    except Exception:  # noqa: BLE001 - forwarding must never break inbound
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.exception(
            "webhook enqueue failed for workspace %s channel %s (%s)",
            workspace_id, channel_id, event_type,
        )
        return 0

    # Queue the POSTs out-of-band (eager dev runs them inline).
    for delivery_id in delivery_ids:
        try:
            from ..worker import deliver_webhook

            deliver_webhook.delay(delivery_id)
        except Exception:  # noqa: BLE001
            logger.exception("webhook dispatch enqueue failed for delivery %s", delivery_id)
    return len(delivery_ids)


def enqueue_event(
    db: Session,
    channel: Channel,
    event_type: str,
    event_id: str,
    data: Union[Dict[str, Any], Callable[[], Dict[str, Any]]],
    min_version: int = payload_version.V1,
) -> int:
    """Fan an event on ``channel`` to the subscribed endpoints that cover it
    (its own and the workspace's all-channels ones). Returns the number queued,
    never raises into the inbound pipeline."""
    return _fan_out(
        db, channel.tenant_id, channel.workspace_id, channel.id, event_type, event_id, data,
        min_version=min_version,
    )


def enqueue_workspace_event(
    db: Session,
    tenant_id: str,
    workspace_id: str,
    event_type: str,
    event_id: str,
    data: Union[Dict[str, Any], Callable[[], Dict[str, Any]]],
    also_channel_ids: Optional[List[str]] = None,
    min_version: int = payload_version.V1,
) -> int:
    """Fan an event that belongs to no channel (envelope ``channelId`` is null)
    to the workspace's all-channels endpoints, plus the own endpoints of
    ``also_channel_ids`` when given (each endpoint once). Never raises."""
    return _fan_out(
        db, tenant_id, workspace_id, None, event_type, event_id, data,
        extra_channel_ids=also_channel_ids, min_version=min_version,
    )


# The attempt mechanics live in core since plan 64 (R5) so Lead Capture runs
# the same POST; the old names stay here for existing callers and tests.
DeliveryDeadlineError = _core_post.DeliveryDeadlineError
_Reply = _core_post.PostReply
_run_under_deadline = _core_post.run_under_deadline


def _check_address(url: str, budget: float) -> float:
    """Run the address check inside the attempt's budget; return what is left.
    ``assert_deliverable`` is read from this module at call time (tests patch it)."""
    return _core_post.check_address_within(url, budget, lambda u: assert_deliverable(u))


async def _post_async(
    url: str, content: bytes, headers: Dict[str, str], budget: float
) -> _Reply:
    # ``GuardedTransport`` is read from this module at call time (tests patch it).
    return await _core_post.post_async(
        url, content, headers, budget, lambda: GuardedTransport(subject="Callback URL")
    )


def _post(
    url: str, *, content: bytes, headers: Dict[str, str], timeout: float
) -> _Reply:
    """One POST through the guarded transport (the connection goes only to an
    address that passed the guard at connect time). ``timeout`` is the TOTAL
    budget for the attempt: connect, TLS, headers and body run as one task that
    is cancelled at the deadline. Module-level so a test can replace the
    outbound call."""
    return _run_under_deadline(lambda: _post_async(url, content, headers, timeout), timeout)


def dispatch(db: Session, delivery_id: str) -> str:
    """Run ONE delivery attempt. Returns 'success' | 'retry' | 'dead' | 'skip'.
    Reschedules (next_attempt_at) on retry; the caller/beat re-drives due rows."""
    delivery = (
        db.query(WebhookDelivery).filter(WebhookDelivery.id == delivery_id).first()
    )
    if delivery is None or delivery.status != "PENDING":
        return "skip"
    endpoint = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == delivery.endpoint_id)
        .first()
    )
    if endpoint is None or endpoint.status != "ACTIVE":
        delivery.status = "FAILED"
        delivery.error = "Endpoint inactive."
        db.commit()
        return "skip"
    if not gateway_key_enabled(db, delivery.tenant_id, endpoint.workspace_id):
        delivery.status = "FAILED"
        delivery.next_attempt_at = None
        delivery.error = "Service not enabled for this workspace."
        db.commit()
        return "skip"

    body = json.dumps(delivery.payload_json, separators=(",", ":")).encode("utf-8")
    timestamp = str(int(datetime.now(timezone.utc).timestamp()))
    try:
        secret = decrypt_secret(endpoint.secret_encrypted)
    except Exception:  # noqa: BLE001 - undecryptable secret: dead-letter cleanly
        delivery.status = "FAILED"
        delivery.error = "Signing secret could not be decrypted."
        db.commit()
        return "dead"
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "Foundryx-Webhooks/1.0",
        "X-Fx-Event-Id": delivery.event_id,
        "X-Fx-Event-Type": delivery.event_type,
        "X-Fx-Timestamp": timestamp,
        "X-Fx-Signature": sign_body(secret, timestamp, body),
    }

    delivery.attempt_count += 1
    delivery.last_attempt_at = datetime.now(timezone.utc)
    endpoint_url = endpoint.url
    # The attempt is counted before the network call, and no transaction stays
    # open across it (nothing is read from the rows until the POST returns).
    db.commit()
    release_read_transactions()
    started = datetime.now(timezone.utc)
    ok = False
    status_code: Optional[int] = None
    error: Optional[str] = None
    # SSRF guard, run inside the deadline and re-run per attempt: the URL passed
    # validation at registration, but DNS may have been re-pointed since (and the
    # URL is externally supplied on the API-key surface). Never POST to a target
    # that resolves internally NOW. Shared attempt rules: core ``webhook_post``.
    outcome = _core_post.attempt_post(
        endpoint_url,
        body,
        headers,
        deadline_seconds=DELIVERY_DEADLINE_SECONDS,
        check=lambda url, budget: _check_address(url, budget),
        post=lambda url, **kw: _post(url, **kw),
        refused=(WebhookError, UrlGuardError),
        log_ref=delivery_id,  # never the row: reading it would reopen a transaction
    )
    ok, status_code, error = outcome.ok, outcome.status_code, outcome.error

    delivery.response_status = status_code
    delivery.response_ms = int(
        (datetime.now(timezone.utc) - started).total_seconds() * 1000
    )
    delivery.error = error

    # Denormalize this attempt into the Developers → Logs console as a
    # ``webhook_delivery`` row (sprint-4/12 Slice 2, AC-DLC-16). ``webhook_deliveries``
    # stays the operational source of truth (retry queue); this is the observability
    # copy, attached to the originating trace by wamid - written via the CORE seam so
    # the console needs NO cross-schema read. Best-effort, own isolated session.
    _record_webhook_activity(db, delivery, ok=ok, status_code=status_code, error=error)

    if ok:
        delivery.status = "SUCCESS"
        delivery.next_attempt_at = None
        endpoint.consecutive_failures = 0
        endpoint.last_success_at = datetime.now(timezone.utc)
        db.commit()
        return "success"

    if delivery.attempt_count < MAX_ATTEMPTS:
        delta = _backoff_seconds(delivery.attempt_count)
        delivery.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=delta)
        db.commit()
        return "retry"

    # Dead-letter: attempts preserved, endpoint failure counter bumped.
    delivery.status = "FAILED"
    delivery.next_attempt_at = None
    # Re-read under lock: staff may have paused or deleted the endpoint while
    # the send was under way; only an ACTIVE one is counted and auto-disabled.
    endpoint = (
        db.query(WebhookEndpoint)
        .filter(WebhookEndpoint.id == endpoint.id, WebhookEndpoint.tenant_id == endpoint.tenant_id)
        .with_for_update(key_share=True)
        .populate_existing()
        .first()
    )
    if endpoint is None or endpoint.status != "ACTIVE":
        db.commit()
        return "dead"
    endpoint.consecutive_failures += 1
    if endpoint.consecutive_failures >= AUTO_DISABLE_THRESHOLD:
        endpoint.status = "AUTO_DISABLED"
        endpoint.disabled_at = datetime.now(timezone.utc)
        endpoint.disabled_reason = (
            f"Auto-disabled after {endpoint.consecutive_failures} failed deliveries."
        )
    db.commit()
    return "dead"


def _record_webhook_activity(
    db: Session,
    delivery: "WebhookDelivery",
    *,
    ok: bool,
    status_code: Optional[int],
    error: Optional[str],
) -> None:
    """Write ONE ``webhook_delivery`` activity row for this attempt, attached to
    the originating trace by the message's wamid when resolvable. Fully failure-
    isolated: runs on a FRESH session (never touches the delivery transaction)
    and swallows every error - a logging failure can NEVER break delivery."""
    try:
        from app.activity_log.service import ActivityLogService
        from app.models.integration_activity import SOURCE_WEBHOOK_DELIVERY

        data = (delivery.payload_json or {}).get("data") or {}
        # The wamid ties the receipt back to the outbound_meta leg's external_ref;
        # fall back to our durable message id, then the event id.
        external_ref = (
            data.get("externalMessageId")
            or data.get("messageId")
            or delivery.event_id
        )
        fresh = Session(bind=db.get_bind())
        try:
            svc = ActivityLogService(fresh)
            trace_id = svc.trace_for_external_ref(delivery.tenant_id, external_ref)
            svc.record(
                tenant_id=delivery.tenant_id,
                source=SOURCE_WEBHOOK_DELIVERY,
                operation=f"webhook:{delivery.event_type}",
                status="success" if ok else "error",
                trace_id=trace_id,
                status_code=status_code,
                latency_ms=delivery.response_ms,
                error_code=(str(status_code) if (status_code and not ok) else None),
                error_message=error,
                external_ref=external_ref,
                request=data,
            )
        finally:
            fresh.close()
    except Exception:  # noqa: BLE001 - logging must never break delivery.
        logger.exception("webhook activity record failed for delivery %s", delivery.id)


def run_due_deliveries(db: Session, limit: int = 100) -> int:
    """Re-drive PENDING deliveries whose backoff has elapsed (beat/backstop).

    Stops starting new rows once DUE_RUN_BUDGET_SECONDS has passed; rows not
    reached stay PENDING for the next run. Returns the number of rows attempted."""
    now = datetime.now(timezone.utc)
    due_ids = [
        row_id
        for (row_id,) in db.query(WebhookDelivery.id)
        .filter(
            WebhookDelivery.status == "PENDING",
            WebhookDelivery.next_attempt_at <= now,
        )
        .order_by(WebhookDelivery.next_attempt_at.asc())
        .limit(limit)
        .all()
    ]
    deadline = time.monotonic() + DUE_RUN_BUDGET_SECONDS
    attempted = 0
    for delivery_id in due_ids:
        if time.monotonic() >= deadline:
            break  # the rest stay PENDING for the next run
        attempted += 1
        try:
            dispatch(db, delivery_id)
        except Exception:  # noqa: BLE001 - one bad delivery must not stop the rest
            logger.exception("webhook delivery %s failed in the due run", delivery_id)
            db.rollback()
    return attempted
