"""Outbound messaging (plan 05 §5): CSW-enforced send, internal notes,
template mirror (read-only sync from Meta), quick replies.

Security invariant: outbound writes are attributed to the ACTOR (real agent),
never the impersonation target or client input.
"""
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, or_
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings

from ..adapters.whatsapp_cloud import get_adapter
from ..models import (
    MEDIA_MESSAGE_TYPES,
    Channel,
    Contact,
    ContactChannelIdentity,
    ConversationMessage,
    QuickReply,
    WhatsappTemplate,
)
from ..repositories.channel_repository import ChannelRepository
from ..repositories.contact_repository import ContactRepository
from ..schemas import (
    MessageItem,
    QuickReplyCreate,
    QuickReplyItem,
    QuickReplyUpdate,
    SendMessageRequest,
    TemplateItem,
    ThreadItem,
)
from ..security import decrypt_credentials
from . import channel_addressing, event_service, messaging_policy, realtime, run_stops
from .conversation_service import ConversationService, ThreadNotFound
from .media_pipeline import MediaRejected, sniff_and_validate
from .media_settings_service import MediaSettingsService
# `CSW_CLOSED_MESSAGE` moved to `messaging_policy` (plan 32 / A7a, D-A7-5 - it
# is now one row of ONE per-channel-type window policy) - re-exported here
# verbatim so `public_gateway_service.py`'s existing `from .message_service
# import CSW_CLOSED_MESSAGE` (and any test importing it this way) needs no
# change; the WhatsApp string itself is byte-identical (AC-CHN-23).
from .messaging_policy import CSW_CLOSED_MESSAGE  # noqa: F401
from .send_runner import (
    SANDBOX_ONLY_KEY,
    WORKFLOW_TEST_METADATA_KEY,
    TransientSendError,
    run_send,
)

logger = logging.getLogger(__name__)


class SendRejected(Exception):
    """Backend CSW / validation rejection (422 - the composer shows the reason).

    ``code`` (plan 32 / A7a, S6, additive) carries the typed
    `messaging_policy.PolicyRejected.code` verbatim when this wraps a window/
    capability rejection - `None` for every other (validation-shaped)
    rejection, unchanged from before this slice. Callers that only read
    `.message` (the composer, every pre-existing except-block) are
    unaffected; the public gateway is the one caller that now branches on
    `.code` to keep `csw_window_closed` byte-identical while giving
    Messenger/Instagram their OWN distinct codes (AC-CHN-55)."""

    def __init__(self, message: str, *, code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.code = code


class MetaRateLimited(Exception):
    """Meta throttled a call made inside the request (a reaction): nothing was
    stored, the caller should retry later. ``retry_after`` is whole seconds
    (>= 1), Meta's own value when it sent one."""

    def __init__(self, retry_after: Optional[int] = None):
        from ..adapters.meta_graph import client_retry_after

        super().__init__("Meta is rate limiting this channel. Try again shortly.")
        self.message = str(self)
        self.retry_after = client_retry_after(retry_after)


class QuickReplyNotFound(Exception):
    """The quick reply doesn't exist in this tenant + workspace (→ 404)."""


class ShortcutConflict(Exception):
    """Another quick reply in this workspace already uses the shortcut (→ 409)."""


# All agents react as the ONE business number (Meta stores one reaction per
# direction) - a single reactor identity keeps our mirror matching Meta.
AGENT_REACTOR = "agent"
# A WhatsApp reaction is a single emoji (possibly a ZWJ sequence); cap defensively.
MAX_EMOJI_LEN = 32


def template_body_text(components: Optional[List[Dict[str, Any]]]) -> str:
    for comp in components or []:
        if (comp.get("type") or "").upper() == "BODY":
            return comp.get("text") or ""
    return ""


def template_variable_count(body_text: str) -> int:
    nums = [int(n) for n in re.findall(r"\{\{(\d+)\}\}", body_text)]
    return max(nums) if nums else 0


def fill_template(body_text: str, variables: List[str]) -> str:
    return re.sub(
        r"\{\{(\d+)\}\}",
        lambda m: variables[int(m.group(1)) - 1] if int(m.group(1)) <= len(variables) else "",
        body_text,
    )


class MessageService:
    def __init__(self, db: Session):
        self.db = db
        # Id of the last message row this service committed (see
        # `_enqueue_and_finalize`); None until a send reaches that point.
        self.stored_message_id: Optional[str] = None
        # The colleague a key caller named for the send in hand (#1479).
        self.colleague_reply: Optional[str] = None
        self.repo = ContactRepository(db)
        self.channels = ChannelRepository(db)
        self.conversations = ConversationService(db)

    @staticmethod
    def _sender_cols(
        actor_user_id: Optional[str], external_agent_id: Optional[str]
    ) -> Tuple[Optional[str], Optional[str]]:
        """(sender_id, sender_external_agent_id) - a federated (embed) agent stamps
        the external column and leaves sender_id NULL (plan 11H Slice 1); a native
        agent stamps sender_id."""
        if external_agent_id:
            return None, external_agent_id
        return actor_user_id, None

    def _mark_agent_message(
        self,
        contact: Contact,
        now: datetime,
        *,
        actor_user_id: Optional[str],
        external_agent_id: Optional[str],
        is_agent_reply: bool = True,
    ) -> None:
        """Maintains `last_message_at` (every send) + `last_agent_message_at`
        (plan 27 A3, AC-IVE-11/12 - the ONE outbound seam) and writes ONE
        `first_agent_reply` event per open cycle (AC-IVE-07). Replaces the
        three bare `contact.last_message_at = now` assignments (send_message /
        send_media / `_structured_row`) - NEVER called by `add_internal_note`
        (a SYSTEM note is never a reply).

        `is_agent_reply=False` (plan 29 D-A4-15, review round 1 B2) - a
        broadcast send routes through this SAME path on purpose (no second
        outbound path), but a broadcast is NOT a reply in a conversation: it
        must write NO `conversation_events` row (AC-BRD-43) AND must NOT
        advance `last_agent_message_at` - `unreplied` is defined as
        `last_agent_message_at < last_incoming_message_at` (plan 27
        AC-IVE-11/12), so advancing it here would silently mark every
        contact "replied" and empty the agent team's Unreplied inbox view on
        every broadcast blast. Only `last_message_at` advances (the message
        really is in the thread - real contact activity, just not a reply).

        B20 (round-3 codex triage) - the SELECT (`is_first_reply_pending`)
        then INSERT (`event_service.record`) is a check-then-write race: two
        concurrent sends for the SAME contact can both see "pending" before
        either commits, writing TWO `first_agent_reply` events for one open
        cycle. Lock the contact row first (Postgres `FOR UPDATE`; a no-op
        query on SQLite, where the test suite's single-threaded session can't
        exercise the race anyway) so a concurrent sender blocks until this
        transaction commits, then re-checks against the now-committed state."""
        if self.db.bind is not None and self.db.bind.dialect.name == "postgresql":
            self.db.query(Contact.id).filter(
                Contact.id == contact.id, Contact.tenant_id == contact.tenant_id
            ).with_for_update().first()
        contact.last_message_at = now
        if is_agent_reply:
            contact.last_agent_message_at = now
            run_stops.on_agent_send(
                self.db,
                contact,
                named=self.colleague_reply,
                user_id=actor_user_id,
                external_agent_id=external_agent_id,
            )
        if is_agent_reply and event_service.is_first_reply_pending(self.db, contact):
            payload = None
            if contact.last_incoming_message_at is not None:
                incoming = contact.last_incoming_message_at
                if incoming.tzinfo is None:  # SQLite returns naive datetimes
                    incoming = incoming.replace(tzinfo=timezone.utc)
                payload = {"responseSeconds": int((now - incoming).total_seconds())}
            event_service.record(
                self.db, contact, "first_agent_reply",
                actor_id=actor_user_id, external_agent_id=external_agent_id,
                payload=payload,
            )

    # ── Channel resolution ───────────────────────────────────────────────────
    def _channel_for_contact(
        self, contact: Contact, channel_id_override: Optional[str] = None
    ) -> Channel:
        """The channel this thread lives on: the identity's channel, else the
        workspace's oldest active WhatsApp channel, else its oldest active
        channel (see below). The public gateway no longer guesses between
        several channels, but an internal send that names none still needs one.

        ``channel_id_override`` skips straight to that channel, but WhatsApp
        addresses by PHONE, never by a stored identity row (D-A7-3) - a
        business-initiated (never-messaged-in) WhatsApp contact has no
        `ContactChannelIdentity` at all, so `is_attached_to_channel` is only
        meaningful for Messenger/Instagram overrides."""
        if channel_id_override:
            selected = self.channels.get_active_by_id(
                channel_id_override, contact.tenant_id
            )
            attached = (
                selected is not None
                and selected.channel_type == "WHATSAPP"
            ) or (
                selected is not None
                and self.repo.is_attached_to_channel(
                    contact.id, channel_id_override, contact.tenant_id
                )
            )
            if selected is None or selected.workspace_id != contact.workspace_id or not attached:
                raise SendRejected("Selected channel is unavailable for this contact.")
            return selected
        via_identity = (
            self.db.query(Channel)
            .join(ContactChannelIdentity, Channel.id == ContactChannelIdentity.channel_id)
            .filter(
                ContactChannelIdentity.contact_id == contact.id,
                # Only send on a live channel - a deactivated/trashed identity
                # channel falls through to the workspace's active channel.
                Channel.tenant_id == contact.tenant_id,
                Channel.is_active.is_(True),
                Channel.is_trashed.is_(False),
            )
            .first()
        )
        if via_identity is not None:
            return via_identity
        # No identity anywhere yet (a business-initiated first send, most
        # commonly WhatsApp) - prefer an active WHATSAPP channel over the
        # arbitrary "first row" tie-break, so this internal fallback never
        # silently re-points an existing WhatsApp-only integration the moment a
        # tenant connects a second channel type. The public gateway does not
        # use it: it asks for ``channelId`` when the default would be a guess.
        whatsapp = (
            self.db.query(Channel)
            .filter(
                Channel.tenant_id == contact.tenant_id,
                Channel.workspace_id == contact.workspace_id,
                Channel.channel_type == "WHATSAPP",
                Channel.is_active.is_(True),
                Channel.is_trashed.is_(False),
            )
            .order_by(Channel.created_at.asc())
            .first()
        )
        if whatsapp is not None:
            return whatsapp
        channel = (
            self.db.query(Channel)
            .filter(
                Channel.tenant_id == contact.tenant_id,
                Channel.workspace_id == contact.workspace_id,
                Channel.is_active.is_(True),
                Channel.is_trashed.is_(False),
            )
            .first()
        )
        if channel is None:
            raise SendRejected("No active channel is connected to this workspace.")
        return channel

    # ── Reply threading ───────────────────────────────────────────────────────
    def _reply_metadata(
        self, contact: Contact, tenant_id: str, reply_to_message_id: Optional[str]
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Resolve the reply target → (display metadata, quoted external id).
        The external id threads the WhatsApp quote at send time (async task)."""
        if not reply_to_message_id:
            return None, None
        quoted = self.repo.get_message(reply_to_message_id, tenant_id)
        # Only conversation messages can be replied to: an internal note (a
        # SYSTEM row) gets the same error as an unknown id.
        if quoted is None or quoted.contact_id != contact.id or quoted.sender_type == "SYSTEM":
            raise SendRejected("The message you are replying to was not found.")
        sender_name = None
        if quoted.sender_id:
            names = self.conversations._user_names([quoted.sender_id], tenant_id)
            sender_name = names.get(quoted.sender_id)
        elif quoted.sender_external_agent_id:
            agents = self.conversations._external_agents(
                [quoted.sender_external_agent_id], tenant_id
            )
            agent = agents.get(quoted.sender_external_agent_id)
            sender_name = agent.name if agent is not None else None
        metadata = {
            "reply_to": {
                "id": quoted.id,
                "body": quoted.body,
                "senderType": quoted.sender_type,
                "senderName": sender_name,
            },
            "context_external_id": quoted.external_message_id,
        }
        return metadata, quoted.external_message_id

    @staticmethod
    def _outbound_source(row: ConversationMessage) -> str:
        """api | workflow | inbox | broadcast, derived from what the row already
        stores (no column): broadcast marker, federated/native agent, the
        gateway's `apikey:<id>` attribution, else automation (workflow)."""
        meta = row.metadata_json or {}
        if meta.get("broadcast"):
            return "broadcast"
        if row.sender_external_agent_id:
            return "inbox"
        if row.sender_id is None:
            return "workflow"
        if str(row.sender_id).startswith("apikey:"):
            return "api"
        return "inbox"

    def _emit_outbound(
        self,
        row: ConversationMessage,
        contact: Contact,
        item: MessageItem,
        thread: Optional[ThreadItem] = None,
    ) -> None:
        """Fan `message.outbound` to the channel's subscribed endpoints. The row
        and thread are already committed, so a failure here (Python or DB) is
        swallowed and the session rolled back to a clean state: the send itself
        is never failed or undone (AC-38-07). Workflow test sandbox rows skip.
        The payload is built only when an endpoint subscribes to the event."""
        row_id = row.id  # plain local: the session may need a rollback in the handler
        try:
            meta = row.metadata_json or {}
            if (meta.get(WORKFLOW_TEST_METADATA_KEY) or {}).get(SANDBOX_ONLY_KEY) is True:
                return
            from .webhook_delivery import consumer_message_payload, enqueue_event

            channel = (
                self.db.query(Channel)
                .filter(Channel.id == row.channel_id, Channel.tenant_id == row.tenant_id)
                .first()
            )
            if channel is None:
                return

            def build() -> Dict[str, Any]:
                message = consumer_message_payload(item, row)
                if row.message_type == "VOICE" and message.get("mimeType"):
                    # The stored blob is converted before sending; report the sent type.
                    message["mimeType"] = "audio/ogg"
                return {
                    "message": message,
                    "contact": (thread or self.conversations.thread_item(contact)).model_dump(mode="json"),
                    "source": self._outbound_source(row),
                }

            enqueue_event(self.db, channel, "message.outbound", f"{row.id}:outbound", build)
        except Exception:  # noqa: BLE001 - a webhook bug must never break a send
            try:
                self.db.rollback()
            except Exception:  # noqa: BLE001
                logger.exception("rollback after message.outbound failure failed")
            logger.exception("message.outbound enqueue failed for message %s", row_id)

    def _commit_stored(self, row: ConversationMessage) -> None:
        """Commit the new message row, record its id at once (before any later
        step can fail, so a caller can keep its idempotency reservation), then
        refresh it. The id is read from the identity key: no query."""
        self.db.commit()
        identity = sa_inspect(row).identity
        if identity:
            self.stored_message_id = identity[0]
        self.db.refresh(row)

    def _enqueue_and_finalize(self, row: ConversationMessage, contact: Contact) -> MessageItem:
        """Publish the optimistic ``message.created`` then dispatch the send
        (inline in eager dev/tests, Celery ``omni`` queue in prod) and return the
        current item (QUEUED optimistic, or SENT/FAILED after the inline run)."""
        item = self.conversations.message_items([row])[0]
        thread = self.conversations.thread_item(contact)
        realtime.publish(
            contact.workspace_id,
            {
                "type": "message.created",
                "message": item.model_dump(mode="json"),
                "thread": thread.model_dump(mode="json"),
            },
        )
        # Consumer webhook `message.outbound` (plan 38 gap 3): enqueued before
        # the send is dispatched, so its delivery row is created ahead of any
        # `message.status` row. Never fails a send.
        self._emit_outbound(row, contact, item, thread)
        if settings.celery_task_always_eager:
            # Same session - see send_runner docstring. A transient failure leaves
            # the row QUEUED for a later retry; eager dev uses the stub adapter
            # (no transient failures), so this never surfaces to the caller.
            try:
                run_send(self.db, row.id)
            except TransientSendError:
                self.db.refresh(row)
        else:
            from app.activity_log.context import get_trace_id
            from ..worker import omnichannel_send_message

            # Carry the inbound gateway trace across the Celery process boundary
            # so the worker's outbound Meta row lands on the same trace (AC-DLC-15).
            omnichannel_send_message.delay(row.id, trace_id=get_trace_id())
        self.db.refresh(row)
        return self.conversations.message_items([row])[0]

    # ── Send (text / template) ────────────────────────────────────────────────
    def send_message(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: Optional[str],
        payload: SendMessageRequest,
        *,
        header_content: Optional[bytes] = None,
        header_filename: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        channel_id_override: Optional[str] = None,
        sandbox_only: bool = False,
        metadata_extra: Optional[Dict[str, Any]] = None,
        actor_is_human: bool = False,
    ) -> MessageItem:
        """``metadata_extra`` (plan 29 D-A4-19, additive) is merged into the
        stored ``metadata_json`` next to the ``WORKFLOW_TEST_METADATA_KEY``
        branch - broadcasts stamp ``{"broadcast": {"id", "recipientId"}}`` so a
        crash between this commit and the recipient-row update can be
        adopted-by-marker later, and the inbox can label a broadcast bubble
        (BL-SS-091). Every existing caller omits it (no behaviour change).

        ``actor_is_human`` (plan 32 / A7a, D-A7-6) tells `messaging_policy.
        authorize` whether a REAL human agent (native or federated) is
        sending, for the Messenger/Instagram `HUMAN_AGENT` 7-day extension -
        it is set by the CALLER from its own authentication context, never
        inferred from ``actor_user_id``'s truthiness (the public gateway
        stamps a non-empty ``apikey:<id>`` there for attribution, which is
        NOT a human actor). Defaults to `False` (automation) - the fail-safe
        direction: a caller that forgets to set it can never send an
        automated message past the 24h window under a compliance-restricted
        tag."""
        contact = self.repo.get_by_id(contact_id, tenant_id)
        if contact is None:
            raise ThreadNotFound()
        channel = self._channel_for_contact(contact, channel_id_override)
        metadata, _ = self._reply_metadata(contact, tenant_id, payload.replyToMessageId)
        if sandbox_only:
            metadata = dict(metadata or {})
            metadata[WORKFLOW_TEST_METADATA_KEY] = {SANDBOX_ONLY_KEY: True}
        if metadata_extra:
            metadata = dict(metadata or {})
            metadata.update(metadata_extra)

        message_type = (payload.messageType or "TEXT").upper()
        payload_json: Optional[Dict[str, Any]] = None
        media_key = media_mime = media_filename = None
        media_size: Optional[int] = None
        meta_send: Optional[Dict[str, Any]] = None
        if message_type == "TEMPLATE":
            try:
                decision = messaging_policy.authorize(
                    self.db, contact, channel, kind="TEMPLATE", actor_is_human=actor_is_human
                )
            except messaging_policy.PolicyRejected as exc:
                raise SendRejected(exc.message, code=exc.code) from exc
            meta_send = messaging_policy.send_metadata(decision)
            tpl = (
                self.db.query(WhatsappTemplate)
                .filter(
                    WhatsappTemplate.tenant_id == tenant_id,
                    WhatsappTemplate.id == payload.templateId,
                )
                .first()
            )
            if tpl is None:
                raise SendRejected("Template not found.")
            if (tpl.status or "").upper() != "APPROVED":
                raise SendRejected("Template is not approved.")
            from .template_send import (
                analyze_template,
                build_send_components,
                validate_template_params,
                TemplateParamError,
            )

            shape = analyze_template(tpl.components_json)
            header_vars = payload.templateHeaderVariables or []
            body_vars = payload.templateVariables or []
            button_vars = payload.templateButtonVariables or []
            # Meta rejects a parameter-count mismatch on ANY of header/body/button -
            # validate before queueing (extends the old body-only rule).
            try:
                validate_template_params(
                    shape,
                    header_text_vars=header_vars,
                    body_vars=body_vars,
                    button_vars=button_vars,
                    has_header_media=bool(header_content),
                )
            except TemplateParamError as exc:
                raise SendRejected(str(exc)) from exc

            header_media: Optional[Dict[str, Any]] = None
            if shape.has_media_header:
                # Header media rides the SAME upload-by-id pipeline as every other
                # outbound media: sniff-gate + cap-check + store, then send_runner
                # uploads it + injects the id. Templates are exempt from the 24h
                # CSW, so no window guard here.
                max_bytes = MediaSettingsService(self.db).max_bytes_for(
                    tenant_id, contact.workspace_id, shape.header_format
                )
                sniffed = sniff_and_validate(
                    shape.header_format, header_content, filename=header_filename, max_bytes=max_bytes
                )
                from app.services.storage import storage_for_tenant

                media_key = storage_for_tenant(self.db, tenant_id).save(
                    f"omnichannel/{tenant_id}/template-header", sniffed.content, sniffed.mime
                )
                media_mime = sniffed.mime
                media_size = sniffed.size
                media_filename = header_filename
                header_media = {"kind": shape.header_format.lower()}

            components = build_send_components(
                tpl.components_json,
                header_text_vars=header_vars,
                body_vars=body_vars,
                button_vars=button_vars,
                header_media_id=None,  # injected at send time by send_runner
            )
            body = fill_template(template_body_text(tpl.components_json), body_vars)
            template_payload: Dict[str, Any] = {
                "name": tpl.name,
                "language": tpl.language,
                "components": components or None,
            }
            if header_media is not None:
                template_payload["headerMedia"] = header_media
            payload_json = {"template": template_payload}
        else:
            message_type = "TEXT"
            # Backend-enforced window (decision 14; generalized plan 32 D-A7-5):
            # free-form only inside the channel type's window.
            try:
                decision = messaging_policy.authorize(
                    self.db, contact, channel, kind="TEXT", actor_is_human=actor_is_human
                )
            except messaging_policy.PolicyRejected as exc:
                raise SendRejected(exc.message, code=exc.code) from exc
            meta_send = messaging_policy.send_metadata(decision)
            if not (payload.body or "").strip():
                raise SendRejected("Message body is required.")
            body = (payload.body or "").strip()

        if meta_send:
            metadata = dict(metadata or {})
            metadata["metaSend"] = meta_send

        now = datetime.now(timezone.utc)
        sender_id, sender_ext = self._sender_cols(actor_user_id, external_agent_id)
        row = ConversationMessage(
            tenant_id=tenant_id,
            contact_id=contact.id,
            channel_id=channel.id,
            sender_type="AGENT",
            sender_id=sender_id,
            sender_external_agent_id=sender_ext,
            message_type=message_type,
            body=body,
            payload_json=payload_json,
            media_key=media_key,
            media_mime=media_mime,
            media_filename=media_filename,
            media_size=media_size,
            delivery_status="QUEUED",
            metadata_json=metadata,
            created_at=now,  # µs precision - keeps rapid messages ordered
        )
        self.db.add(row)
        self._mark_agent_message(
            contact, now, actor_user_id=actor_user_id, external_agent_id=external_agent_id,
            is_agent_reply=not (metadata_extra and metadata_extra.get("broadcast")),
        )
        self._commit_stored(row)
        return self._enqueue_and_finalize(row, contact)

    # ── Send (media: image/video/audio/voice/document/sticker) ────────────────
    def send_media(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        kind: str,
        content: bytes,
        filename: Optional[str],
        caption: Optional[str],
        reply_to_message_id: Optional[str] = None,
        workspace_id_override: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        actor_is_human: bool = False,
        channel_id_override: Optional[str] = None,
        metadata_extra: Optional[Dict[str, Any]] = None,
    ) -> MessageItem:
        """Sniff-gate + cap-check + store an outbound media blob, create a QUEUED
        row and dispatch the async upload-by-id send (AC-12-02/03/10). Raises
        ``SendRejected`` on window/validation, ``MediaRejected`` on sniff/cap.
        ``actor_is_human`` - see `send_message`. ``channel_id_override`` (plan
        32 / A7a S6) - the gateway's explicit/preferred channel selection;
        `None` keeps the pre-existing identity-channel-first resolution."""
        contact = self.repo.get_by_id(contact_id, tenant_id)
        if contact is None:
            raise ThreadNotFound()
        channel = self._channel_for_contact(contact, channel_id_override)
        kind = (kind or "").upper()
        if kind not in MEDIA_MESSAGE_TYPES:
            raise SendRejected(f"Unsupported media kind '{kind}'.")
        # Media is free-form → the channel type's window applies (AC-12-25;
        # generalized plan 32 D-A7-5).
        try:
            decision = messaging_policy.authorize(
                self.db, contact, channel, kind=kind, actor_is_human=actor_is_human
            )
        except messaging_policy.PolicyRejected as exc:
            raise SendRejected(exc.message, code=exc.code) from exc

        max_bytes = MediaSettingsService(self.db).max_bytes_for(
            tenant_id, contact.workspace_id, kind
        )
        sniffed = sniff_and_validate(kind, content, filename=filename, max_bytes=max_bytes)
        metadata, _ = self._reply_metadata(contact, tenant_id, reply_to_message_id)
        meta_send = messaging_policy.send_metadata(decision)
        if meta_send:
            metadata = dict(metadata or {})
            metadata["metaSend"] = meta_send
        if metadata_extra:
            metadata = {**(metadata or {}), **metadata_extra}

        from app.services.storage import storage_for_tenant

        media_key = storage_for_tenant(self.db, tenant_id).save(
            f"omnichannel/{tenant_id}/outbound", sniffed.content, sniffed.mime
        )

        now = datetime.now(timezone.utc)
        sender_id, sender_ext = self._sender_cols(actor_user_id, external_agent_id)
        row = ConversationMessage(
            tenant_id=tenant_id,
            contact_id=contact.id,
            channel_id=channel.id,
            sender_type="AGENT",
            sender_id=sender_id,
            sender_external_agent_id=sender_ext,
            message_type=kind,
            body=(caption or None),
            media_key=media_key,
            media_mime=sniffed.mime,
            media_filename=filename,
            media_size=sniffed.size,
            delivery_status="QUEUED",
            metadata_json=metadata,
            created_at=now,
        )
        self.db.add(row)
        self._mark_agent_message(
            contact, now, actor_user_id=actor_user_id, external_agent_id=external_agent_id
        )
        self._commit_stored(row)
        return self._enqueue_and_finalize(row, contact)

    # ── Send (structured: interactive / location / contacts, Slice 2) ─────────
    def _structured_row(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        message_type: str,
        body: Optional[str],
        payload_json: Dict[str, Any],
        reply_to_message_id: Optional[str],
        media_key: Optional[str] = None,
        media_mime: Optional[str] = None,
        media_filename: Optional[str] = None,
        media_size: Optional[int] = None,
        external_agent_id: Optional[str] = None,
        sub_kind: Optional[str] = None,
        actor_is_human: bool = False,
        channel_id_override: Optional[str] = None,
        metadata_extra: Optional[Dict[str, Any]] = None,
    ) -> MessageItem:
        contact = self.repo.get_by_id(contact_id, tenant_id)
        if contact is None:
            raise ThreadNotFound()
        channel = self._channel_for_contact(contact, channel_id_override)
        # Interactive/location/contacts are free-form → the channel type's
        # window applies (AC-12-25; generalized plan 32 D-A7-5). `sub_kind` is
        # the interactive definition's own kind (buttons/list/cta_url/
        # location_request) - only `buttons` is sendable on Messenger/
        # Instagram (D-A7-13).
        try:
            decision = messaging_policy.authorize(
                self.db, contact, channel, kind=message_type,
                actor_is_human=actor_is_human, sub_kind=sub_kind,
            )
        except messaging_policy.PolicyRejected as exc:
            raise SendRejected(exc.message, code=exc.code) from exc
        metadata, _ = self._reply_metadata(contact, tenant_id, reply_to_message_id)
        meta_send = messaging_policy.send_metadata(decision)
        if meta_send:
            metadata = dict(metadata or {})
            metadata["metaSend"] = meta_send
        if metadata_extra:
            metadata = {**(metadata or {}), **metadata_extra}
        now = datetime.now(timezone.utc)
        sender_id, sender_ext = self._sender_cols(actor_user_id, external_agent_id)
        row = ConversationMessage(
            tenant_id=tenant_id,
            contact_id=contact.id,
            channel_id=channel.id,
            sender_type="AGENT",
            sender_id=sender_id,
            sender_external_agent_id=sender_ext,
            message_type=message_type,
            body=body,
            payload_json=payload_json,
            media_key=media_key,
            media_mime=media_mime,
            media_filename=media_filename,
            media_size=media_size,
            delivery_status="QUEUED",
            metadata_json=metadata,
            created_at=now,
        )
        self.db.add(row)
        self._mark_agent_message(
            contact, now, actor_user_id=actor_user_id, external_agent_id=external_agent_id
        )
        self._commit_stored(row)
        return self._enqueue_and_finalize(row, contact)

    def send_interactive(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        defn: Dict[str, Any],
        header_content: Optional[bytes] = None,
        header_filename: Optional[str] = None,
        reply_to_message_id: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        actor_is_human: bool = False,
        channel_id_override: Optional[str] = None,
        metadata_extra: Optional[Dict[str, Any]] = None,
    ) -> MessageItem:
        from .structured import StructuredError, header_media_kind, validate_interactive

        try:
            validate_interactive(defn)
        except StructuredError as exc:
            raise SendRejected(str(exc)) from exc

        media_key = media_mime = None
        media_size = None
        hkind = header_media_kind(defn)  # image | video | document | None
        if hkind:
            if not header_content:
                raise SendRejected("This interactive message has a media header - attach a file.")
            contact = self.repo.get_by_id(contact_id, tenant_id)
            if contact is None:
                raise ThreadNotFound()
            channel = self._channel_for_contact(contact, channel_id_override)
            # Cheap pre-flight peek BEFORE sniffing/storing the header blob -
            # else a closed-window send orphans a persisted blob (never
            # sent). `_structured_row` below still runs the AUTHORITATIVE
            # `authorize` call (capability + human/automation nuance).
            if not messaging_policy.window_open(self.db, contact, channel):
                raise SendRejected(messaging_policy.closed_window_message(channel.channel_type))
            max_bytes = MediaSettingsService(self.db).max_bytes_for(
                tenant_id, contact.workspace_id, hkind.upper()
            )
            sniffed = sniff_and_validate(
                hkind.upper(), header_content, filename=header_filename, max_bytes=max_bytes
            )
            from app.services.storage import storage_for_tenant

            media_key = storage_for_tenant(self.db, tenant_id).save(
                f"omnichannel/{tenant_id}/interactive-header", sniffed.content, sniffed.mime
            )
            media_mime = sniffed.mime
            media_size = sniffed.size

        return self._structured_row(
            contact_id,
            tenant_id,
            actor_user_id,
            message_type="INTERACTIVE",
            body=(defn.get("body") or None),
            payload_json=defn,
            reply_to_message_id=reply_to_message_id,
            media_key=media_key,
            media_mime=media_mime,
            media_filename=header_filename if hkind else None,
            media_size=media_size,
            external_agent_id=external_agent_id,
            sub_kind=defn.get("kind"),
            actor_is_human=actor_is_human,
            channel_id_override=channel_id_override,
            metadata_extra=metadata_extra,
        )

    def send_location(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        defn: Dict[str, Any],
        reply_to_message_id: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        actor_is_human: bool = False,
        channel_id_override: Optional[str] = None,
        metadata_extra: Optional[Dict[str, Any]] = None,
    ) -> MessageItem:
        from .structured import StructuredError, validate_location

        try:
            payload = validate_location(defn)
        except StructuredError as exc:
            raise SendRejected(str(exc)) from exc
        body = payload.get("name") or payload.get("address") or f"{payload['lat']}, {payload['lng']}"
        return self._structured_row(
            contact_id,
            tenant_id,
            actor_user_id,
            message_type="LOCATION",
            body=body,
            payload_json=payload,
            reply_to_message_id=reply_to_message_id,
            external_agent_id=external_agent_id,
            actor_is_human=actor_is_human,
            channel_id_override=channel_id_override,
            metadata_extra=metadata_extra,
        )

    def send_contacts(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        defn: Dict[str, Any],
        reply_to_message_id: Optional[str] = None,
        external_agent_id: Optional[str] = None,
        actor_is_human: bool = False,
        channel_id_override: Optional[str] = None,
        metadata_extra: Optional[Dict[str, Any]] = None,
    ) -> MessageItem:
        from .structured import StructuredError, validate_contacts

        try:
            payload = validate_contacts(defn)
        except StructuredError as exc:
            raise SendRejected(str(exc)) from exc
        first = payload["contacts"][0]["name"].get("formatted_name")
        return self._structured_row(
            contact_id,
            tenant_id,
            actor_user_id,
            message_type="CONTACTS",
            body=first,
            payload_json=payload,
            reply_to_message_id=reply_to_message_id,
            external_agent_id=external_agent_id,
            actor_is_human=actor_is_human,
            channel_id_override=channel_id_override,
            metadata_extra=metadata_extra,
        )

    # ── Reactions (plan 12 Slice 3 - AC-12-19/20/21) ────────────────────────
    def react(
        self,
        message_id: str,
        tenant_id: str,
        actor_user_id: str,
        *,
        emoji: Optional[str],
        expected_contact_id: Optional[str] = None,
        actor_is_human: bool = False,
    ) -> Dict[str, Any]:
        """An agent reacts to a message by our DURABLE id (never a raw wamid).
        Sends the reaction to Meta, upserts our row (empty emoji removes), and
        fans WS + consumer-webhook events. Returns ``{targetMessageId, emoji,
        removed}``."""
        target = self.repo.get_message(message_id, tenant_id)
        if target is None:
            raise ThreadNotFound()
        # The message must belong to the thread named in the path (defence in depth).
        if expected_contact_id is not None and target.contact_id != expected_contact_id:
            raise ThreadNotFound()
        contact = self.repo.get_by_id(target.contact_id, tenant_id)
        if contact is None:
            raise ThreadNotFound()
        # React on the channel the target message went through; a message with
        # no channel keeps the contact's own channel choice.
        channel = self._channel_for_contact(contact, target.channel_id or None)
        # Reactions are free-form → the channel type's window applies (Meta
        # rule, AC-12-25); outbound reactions are WhatsApp-only (capability
        # table, plan §5.5) - `authorize` refuses them elsewhere.
        try:
            messaging_policy.authorize(
                self.db, contact, channel, kind="REACTION", actor_is_human=actor_is_human
            )
        except messaging_policy.PolicyRejected as exc:
            raise SendRejected(exc.message, code=exc.code) from exc
        if not target.external_message_id:
            raise SendRejected("This message hasn't been delivered yet - can't react to it.")

        clean = (emoji or "").strip()
        if len(clean) > MAX_EMOJI_LEN:
            raise SendRejected("That doesn't look like an emoji reaction.")
        credentials = decrypt_credentials(channel.credentials_json)
        from .activity import build_meta_recorder

        adapter = get_adapter(
            channel.channel_type,
            recorder=build_meta_recorder(self.db, channel.tenant_id, channel.workspace_id),
        )
        from ..adapters.base import SendError

        try:
            adapter.send(
                credentials,
                channel_addressing.sender_ref(channel),
                channel_addressing.recipient_ref(self.db, channel, contact),
                reaction={"message_id": target.external_message_id, "emoji": clean},
            )
        except SendError as exc:
            if getattr(exc, "rate_limited", False):
                raise MetaRateLimited(exc.retry_after) from exc
            raise SendRejected(str(exc)) from exc
        except channel_addressing.NoChannelIdentity as exc:
            raise SendRejected(str(exc)) from exc

        # Meta stores ONE reaction per direction - every agent reacts as the same
        # business number, so a later agent's emoji OVERWRITES the earlier one at
        # Meta. Key AGENT reactions by a single business identity (not the actor)
        # so our mirror matches: agent B replaces agent A's row, one agent chip.
        _, removed = self.repo.set_reaction(
            target,
            reactor_type="AGENT",
            reactor=AGENT_REACTOR,
            emoji=clean,
            workspace_id=contact.workspace_id,
        )
        self.db.commit()

        now = datetime.now(timezone.utc)
        from . import reactions

        reactions.emit_reaction(
            self.db,
            channel,
            workspace_id=contact.workspace_id,
            contact_id=target.contact_id,
            target_message_id=target.id,
            reactor_type="AGENT",
            emoji=clean,
            removed=removed,
            event_id=f"{target.id}:{AGENT_REACTOR}:{now.timestamp()}",
        )
        return {"targetMessageId": target.id, "emoji": clean, "removed": removed}

    # ── Internal notes (SYSTEM bubbles - never sent to the contact) ─────────
    def add_internal_note(
        self,
        contact_id: str,
        tenant_id: str,
        actor_user_id: Optional[str],
        body: str,
        *,
        external_agent_id: Optional[str] = None,
    ) -> MessageItem:
        contact = self.repo.get_by_id(contact_id, tenant_id)
        if contact is None:
            raise ThreadNotFound()
        if not body.strip():
            raise SendRejected("Note body is required.")
        sender_id, sender_ext = self._sender_cols(actor_user_id, external_agent_id)
        row = ConversationMessage(
            tenant_id=tenant_id,
            contact_id=contact.id,
            channel_id=None,
            sender_type="SYSTEM",
            sender_id=sender_id,
            sender_external_agent_id=sender_ext,
            message_type="TEXT",
            body=body.strip(),
            created_at=datetime.now(timezone.utc),  # µs precision ordering
        )
        self.db.add(row)
        self.db.flush()
        # `comment_added` event (plan 27 A3, AC-IVE-09) - SAME unit of work as
        # the note; `payload.messageId` links the event to the note bubble so
        # the merged Activities feed can dedupe (never a duplicate line next
        # to the note - AC-IVE-34). The gateway `add_comment` delegates to
        # THIS method, so both paths are covered by the one call site.
        event_service.record(
            self.db, contact, "comment_added",
            actor_id=actor_user_id, external_agent_id=external_agent_id,
            payload={"messageId": row.id},
        )
        self.db.commit()
        self.db.refresh(row)
        item = self.conversations.message_items([row])[0]
        # Broadcast like every other write - other agents on the thread see the
        # note live (the drawer dedupes by id, so the author won't double-render).
        thread = self.conversations.thread_item(contact)
        realtime.publish(
            contact.workspace_id,
            {
                "type": "message.created",
                "message": item.model_dump(mode="json"),
                "thread": thread.model_dump(mode="json"),
            },
        )
        return item

    # ── Templates (read-only mirror, decision 11) ────────────────────────────
    def list_templates(self, channel_id: str, tenant_id: str, *, sync: bool = True) -> List[TemplateItem]:
        channel = (
            self.db.query(Channel)
            .filter(Channel.tenant_id == tenant_id, Channel.id == channel_id)
            .first()
        )
        if channel is None:
            raise ThreadNotFound()
        if sync:
            self._sync_templates(channel)
        rows = (
            self.db.query(WhatsappTemplate)
            .filter(
                WhatsappTemplate.tenant_id == tenant_id,
                WhatsappTemplate.channel_id == channel_id,
                WhatsappTemplate.status == "APPROVED",
            )
            .order_by(WhatsappTemplate.name.asc())
            .all()
        )
        return [self._template_item(t) for t in rows]

    def _template_item(self, t: WhatsappTemplate) -> TemplateItem:
        from .template_send import analyze_template

        body = template_body_text(t.components_json)
        shape = analyze_template(t.components_json)
        return TemplateItem(
            id=t.id,
            channelId=t.channel_id,
            name=t.name,
            language=t.language,
            category=t.category,
            bodyText=body,
            variableCount=shape.body_var_count,
            headerFormat=shape.header_format,
            headerVariableCount=shape.header_text_var_count,
            buttonVariableCount=shape.button_url_var_count,
            status=t.status,
        )

    def _sync_templates(self, channel: Channel) -> None:
        """Mirror Meta's templates for the channel's WABA (no-op in dev mode)."""
        credentials = decrypt_credentials(channel.credentials_json)
        adapter = get_adapter(channel.channel_type)
        fetched = adapter.list_templates(credentials, channel.waba_id or "")
        if not fetched:
            return
        now = datetime.now(timezone.utc)
        existing = {
            (t.name, t.language): t
            for t in self.db.query(WhatsappTemplate).filter(
                WhatsappTemplate.channel_id == channel.id
            )
        }
        for raw in fetched:
            key = (raw.get("name"), raw.get("language"))
            row = existing.get(key)
            if row is None:
                row = WhatsappTemplate(
                    tenant_id=channel.tenant_id,
                    channel_id=channel.id,
                    name=raw.get("name") or "",
                    language=raw.get("language"),
                )
                self.db.add(row)
            row.category = raw.get("category")
            row.status = (raw.get("status") or "").upper() or None
            row.components_json = raw.get("components")
            row.synced_at = now
        self.db.commit()

    # ── Quick replies ────────────────────────────────────────────────────────
    def list_quick_replies(self, workspace_id: str, tenant_id: str) -> List[QuickReplyItem]:
        rows = (
            self.db.query(QuickReply)
            .filter(QuickReply.tenant_id == tenant_id, QuickReply.workspace_id == workspace_id)
            .order_by(QuickReply.shortcut.asc().nullslast(), QuickReply.created_at.asc())
            .all()
        )
        return [self._quick_reply_item(r) for r in rows]

    def page_quick_replies(
        self, workspace_id: str, tenant_id: str, *, search: Optional[str], page: int, page_size: int
    ) -> Tuple[List[QuickReply], int]:
        """One page and the total. ``search`` is plain text looked for in the
        shortcut and the text, letter case ignored."""
        q = self.db.query(QuickReply).filter(
            QuickReply.tenant_id == tenant_id, QuickReply.workspace_id == workspace_id
        )
        term = (search or "").strip()
        if "\x00" in term:  # Postgres text never holds it
            return [], 0
        if term:
            q = q.filter(
                or_(
                    QuickReply.shortcut.icontains(term, autoescape=True),
                    QuickReply.body.icontains(term, autoescape=True),
                )
            )
        total = q.count()
        rows = (
            q.order_by(
                QuickReply.shortcut.asc().nullslast(), QuickReply.created_at.asc(), QuickReply.id.asc()
            )
            .offset(page * page_size)
            .limit(page_size)
            .all()
        )
        return rows, total

    def get_quick_reply(self, quick_reply_id: str, workspace_id: str, tenant_id: str) -> QuickReply:
        row = self._quick_reply_row(quick_reply_id, workspace_id, tenant_id)
        if row is None:
            raise QuickReplyNotFound()
        return row

    def _quick_reply_item(self, r: QuickReply) -> QuickReplyItem:
        return QuickReplyItem(
            id=r.id, workspaceId=r.workspace_id, shortcut=r.shortcut, body=r.body
        )

    def _require_workspace(self, workspace_id: str, tenant_id: str) -> None:
        """Verify the workspace belongs to the tenant (never trust client input).
        Raises ``WorkspaceNotFound`` (→ 404) otherwise."""
        from ..repositories.workspace_repository import WorkspaceRepository
        from .workspace_service import WorkspaceNotFound

        if WorkspaceRepository(self.db).get_by_id(workspace_id, tenant_id) is None:
            raise WorkspaceNotFound()

    def _quick_reply_row(
        self, quick_reply_id: str, workspace_id: str, tenant_id: str, *, lock: bool = False
    ) -> Optional[QuickReply]:
        if "\x00" in quick_reply_id:
            return None
        q = self.db.query(QuickReply).filter(
            QuickReply.id == quick_reply_id,
            QuickReply.tenant_id == tenant_id,
            QuickReply.workspace_id == workspace_id,
        )
        # Locked for a write: a change and a delete at the same moment run one
        # after the other.
        return (q.with_for_update() if lock else q).first()

    def _shortcut_taken(
        self,
        workspace_id: str,
        tenant_id: str,
        shortcut: Optional[str],
        *,
        exclude_id: Optional[str] = None,
    ) -> bool:
        """Letter case ignored, duplicates from before the unique index included."""
        if not shortcut:
            return False
        q = self.db.query(QuickReply.id).filter(
            QuickReply.tenant_id == tenant_id,
            QuickReply.workspace_id == workspace_id,
            func.lower(QuickReply.shortcut) == func.lower(shortcut),
        )
        if exclude_id is not None:
            q = q.filter(QuickReply.id != exclude_id)
        return q.first() is not None

    def create_quick_reply(
        self,
        workspace_id: str,
        tenant_id: str,
        payload: QuickReplyCreate,
        *,
        actor_user_id: Optional[str] = None,
    ) -> QuickReplyItem:
        return self._quick_reply_item(
            self.add_quick_reply(
                workspace_id, tenant_id, payload.shortcut, payload.body, created_by=actor_user_id
            )
        )

    def add_quick_reply(
        self,
        workspace_id: str,
        tenant_id: str,
        shortcut: Optional[str],
        body: str,
        *,
        created_by: Optional[str] = None,
        created_by_ref: Optional[str] = None,
    ) -> QuickReply:
        self._require_workspace(workspace_id, tenant_id)
        if self._shortcut_taken(workspace_id, tenant_id, shortcut):
            raise ShortcutConflict()
        row = QuickReply(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            shortcut=shortcut,
            body=body,
            created_by=created_by,
            created_by_ref=created_by_ref,
        )
        self.db.add(row)
        self._commit_shortcut()
        self.db.refresh(row)
        return row

    def _commit_shortcut(self) -> None:
        """Another request took the shortcut after the check: the unique index
        `uq_quick_replies_workspace_shortcut` refuses this row."""
        try:
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            raise ShortcutConflict() from exc

    def update_quick_reply(
        self,
        quick_reply_id: str,
        workspace_id: str,
        tenant_id: str,
        payload: QuickReplyUpdate,
    ) -> QuickReplyItem:
        return self._quick_reply_item(
            self.change_quick_reply(
                quick_reply_id, workspace_id, tenant_id, payload.model_dump(exclude_unset=True)
            )
        )

    def change_quick_reply(
        self, quick_reply_id: str, workspace_id: str, tenant_id: str, sent: Dict[str, Any]
    ) -> QuickReply:
        """Write the sent fields. A shortcut sent as it is stored is no change,
        so a duplicate from before the unique index can still be edited."""
        self._require_workspace(workspace_id, tenant_id)
        row = self._quick_reply_row(quick_reply_id, workspace_id, tenant_id, lock=True)
        if row is None:
            raise QuickReplyNotFound()
        if "shortcut" in sent and sent["shortcut"] != row.shortcut:
            if self._shortcut_taken(
                workspace_id, tenant_id, sent["shortcut"], exclude_id=quick_reply_id
            ):
                raise ShortcutConflict()
            row.shortcut = sent["shortcut"]
            row.shortcut_duplicate = False
        if sent.get("body") is not None:
            row.body = sent["body"]
        self._commit_shortcut()
        self.db.refresh(row)
        return row

    def delete_quick_reply(
        self, quick_reply_id: str, workspace_id: str, tenant_id: str
    ) -> None:
        self._require_workspace(workspace_id, tenant_id)
        row = self._quick_reply_row(quick_reply_id, workspace_id, tenant_id, lock=True)
        if row is None:
            raise QuickReplyNotFound()
        self.db.delete(row)
        self.db.commit()
