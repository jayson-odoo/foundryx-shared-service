"""WhatsApp Cloud API adapter (Meta Graph API).

Foundryx is the Tech Provider: Embedded Signup hands us an auth code which we
exchange for a permanent system-user token against the ONE Foundryx Meta app.

Dev-safe: when ``META_APP_ID``/``META_APP_SECRET`` are unset (local, no Meta app
yet) the adapter returns stub credentials so the flow runs end-to-end without a
real Meta app. Tests inject a fake ``client`` to assert behaviour deterministically.
"""
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import httpx

from app.config import settings
from .base import CodeExchangeError, ConnectionStatus, SendError, UnexpectedSendError
from .referral import normalise_whatsapp_referral
# Shared Meta Graph plumbing (plan 32 / A7a, D-A7-1/D-A7-9): GraphCall/
# GraphRecorder/_meta_error_detail/MetaGraphMixin moved OUT to meta_graph.py
# verbatim; re-imported here so every existing import site of these names off
# ``whatsapp_cloud`` (``services/activity.py`` imports GraphCall/GraphRecorder
# directly from this module) keeps working with zero churn (AC-CHN-15).
from .meta_graph import (  # noqa: F401
    GraphCall,
    GraphRecorder,
    MetaGraphMixin,
    _meta_error_detail,
    _meta_error_obj,
    _meta_error_text,
    _bool_field,
    _dict_items,
    _json_obj,
    _list_field,
    _id_field,
    _str_field,
    is_whatsapp_rate_limited,
    meta_error_code,
    normalise_pricing,
    parse_retry_after,
    provider_error_text,
)

logger = logging.getLogger(__name__)


# Nine to fifteen digits, with the usual separators: a phone number, not a file size.
_PHONE_LIKE_RE = re.compile(r"(?<!\w)\+?\(?\d(?:[\s().\u2010-\u2013-]{0,2}\d){8,14}(?!\d)")


def _upload_name_and_type(content: bytes, mime: str) -> tuple[str, str]:
    """The file name and the type an upload is declared with. Meta takes ogg with "OPUS codecs
    only; base audio/ogg not supported" and asks for an extension that fits the type (#552).
    What is Opus is read from the file: ``OpusHead`` stands on its first page (RFC 7845)."""
    if mime == "audio/ogg" and b"OpusHead" in content[:512]:
        return "voice.ogg", "audio/ogg; codecs=opus"
    return "upload", mime


def _status_error_text(err: Dict[str, Any]) -> Optional[str]:
    """Meta's title of a failed status with its reason (``error_data.details``)
    behind it: the title alone ("Media upload error") does not say what was wrong
    (#552). Links and long tokens go first, then phone numbers: a number
    replaced inside a key would leave its rest. The length is capped where the text
    is stored (``provider_error_text``)."""
    title = err.get("title") or err.get("message")
    data = err.get("error_data")
    details = data.get("details") if isinstance(data, dict) else None
    if not isinstance(details, str) or not details.strip() or details.strip() == title:
        return title
    reason = _PHONE_LIKE_RE.sub("[number]", provider_error_text(details, limit=len(details)))
    return ": ".join(part for part in (title, reason) if part) or None


def _scrub_credential(text: str, token: str) -> str:
    """Remove the channel's literal token, and its whitespace-split pieces of
    4+ characters, from provider text before it is stored. The provider's own
    reason stays, because the composer shows it."""
    out = text or ""
    if not token:
        return out
    for piece in [token] + [p for p in token.split() if len(p) >= 4]:
        out = out.replace(piece, "")
    return out


# Numbers asked for per WABA in one call (Meta pages ``/phone_numbers``): a
# WABA past the default page would otherwise hide its later numbers from the
# ownership check (FOSS-21).
PHONE_NUMBERS_PAGE = 100


class WhatsAppCloudAdapter(MetaGraphMixin):
    channel_type = "WHATSAPP"

    def exchange_code(self, code: str, redirect_uri: Optional[str] = None) -> Dict[str, Any]:
        if not self._configured:
            # Dev fallback - no Meta app configured yet (see module docstring).
            return {"access_token": f"dev-token-{code}", "dev": True}
        # Self-hosted redirect flow: the code is minted against a redirect_uri WE
        # own + registered (strict mode requires an EXACT match at exchange), so
        # we send that identical value. Omitting it works only for the (rare)
        # config-code exemption - kept as the fallback when the client sends none.
        params = {
            "client_id": settings.meta_app_id,
            "client_secret": settings.meta_app_secret,
            "code": code,
        }
        if redirect_uri:
            params["redirect_uri"] = redirect_uri

        client = self._http()
        try:
            try:
                resp = client.get(f"{self._base}/oauth/access_token", params=params)
            except httpx.HTTPError as exc:
                raise CodeExchangeError(f"Could not reach Meta: {exc}") from exc
            if resp.status_code == 200:
                return {"access_token": _str_field(_json_obj(resp), "access_token")}
            err = _meta_error_obj(resp) or {"raw": resp.text[:300]}
            detail = _meta_error_text(resp) or f"Meta returned {resp.status_code}."
            # Full Meta error (code/subcode/fbtrace_id) for diagnosis.
            logger.warning(
                "WA code exchange failed (redirect_uri=%r): %s", redirect_uri, err
            )
            raise CodeExchangeError(detail)
        finally:
            if self._client is None:
                client.close()

    def resolve_onboarded_assets(self, credentials: Dict[str, Any]) -> Dict[str, Any]:
        """After the token exchange, discover WHICH WABA + phone number the token
        grants access to - the self-hosted redirect flow has no postMessage
        session info, so we read it back from the token itself:

          debug_token → granular_scopes[whatsapp_business_*].target_ids → WABA
          → GET /{waba_id}/phone_numbers → phone_number_id + display number

        Returns {} in dev / when nothing resolves; the caller enforces presence.
        """
        token = credentials.get("access_token", "")
        if not token or credentials.get("dev") or not self._configured:
            return {}
        app_token = f"{settings.meta_app_id}|{settings.meta_app_secret}"
        client = self._http()
        try:
            waba_id: Optional[str] = None
            try:
                dbg = client.get(
                    f"{self._base}/debug_token",
                    params={"input_token": token, "access_token": app_token},
                )
                if dbg.status_code == 200:
                    dbg_data = _json_obj(dbg).get("data")
                    scopes = _dict_items(_list_field(dbg_data, "granular_scopes"))
                    for scope in scopes:
                        if scope.get("scope") in (
                            "whatsapp_business_management",
                            "whatsapp_business_messaging",
                        ):
                            ids = _list_field(scope, "target_ids")
                            if ids:
                                waba_id = ids[0]
                                break
            except httpx.HTTPError:
                waba_id = None

            phone_number_id: Optional[str] = None
            display: Optional[str] = None
            if waba_id:
                try:
                    pr = client.get(
                        f"{self._base}/{waba_id}/phone_numbers",
                        params={"access_token": token},
                    )
                    if pr.status_code == 200:
                        nums = _dict_items(_list_field(_json_obj(pr), "data"))
                        if nums:
                            phone_number_id = nums[0].get("id")
                            display = nums[0].get("display_phone_number")
                except httpx.HTTPError:
                    phone_number_id = None

            return {
                "waba_id": waba_id,
                "phone_number_id": phone_number_id,
                "display_phone_number": display,
            }
        finally:
            if self._client is None:
                client.close()

    def list_onboarded_numbers(self, credentials: Dict[str, Any]) -> list:
        """Every WhatsApp number the exchanged token was granted (partner
        connect sessions, FSS-1): each WABA named in the token's
        ``whatsapp_business_*`` granular scopes (de-duplicated, in order),
        then every number on each. Returns a list of
        ``{waba_id, phone_number_id, display_phone_number, verified_name}``;
        empty when nothing resolves. Never raises on a Meta or transport
        failure. ``resolve_onboarded_assets`` (first number only) is left as
        it is for the dashboard flow.

        Local simulation: dev credentials while ``META_APP_ID`` is unset
        return ONE fake number, derived from the credentials' ``dev_seed`` so
        each simulated connect gets its own number. With ``META_APP_ID`` set,
        dev credentials resolve nothing."""
        if credentials.get("dev"):
            if settings.meta_app_id:
                return []
            import hashlib

            seed = str(credentials.get("dev_seed") or credentials.get("access_token") or "dev")
            digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()
            digits = str(int(digest[:12], 16))[-8:].rjust(8, "0")
            return [
                {
                    "waba_id": f"dev-waba-{digest[:12]}",
                    "phone_number_id": f"dev-pn-{digest[:12]}",
                    "display_phone_number": f"+60 1{digits[:1]}-{digits[1:4]} {digits[4:]}",
                    "verified_name": "Dev WhatsApp number",
                }
            ]
        token = credentials.get("access_token", "")
        if not token or not self._configured:
            return []
        app_token = f"{settings.meta_app_id}|{settings.meta_app_secret}"
        client = self._http()
        try:
            waba_ids: list = []
            try:
                dbg = client.get(
                    f"{self._base}/debug_token",
                    params={"input_token": token, "access_token": app_token},
                )
                if dbg.status_code == 200:
                    scopes = _dict_items(_list_field(_json_obj(dbg).get("data"), "granular_scopes"))
                    for scope in scopes:
                        if scope.get("scope") in (
                            "whatsapp_business_management",
                            "whatsapp_business_messaging",
                        ):
                            for wid in _list_field(scope, "target_ids"):
                                if wid and str(wid) not in waba_ids:
                                    waba_ids.append(str(wid))
            except httpx.HTTPError:
                waba_ids = []

            numbers: list = []
            for waba_id in waba_ids:
                try:
                    pr = client.get(
                        f"{self._base}/{waba_id}/phone_numbers",
                        params={"fields": "id,display_phone_number,verified_name", "limit": PHONE_NUMBERS_PAGE},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                except httpx.HTTPError:
                    continue
                if pr.status_code != 200:
                    continue
                for num in _dict_items(_list_field(_json_obj(pr), "data")):
                    pid = num.get("id")
                    if not pid:
                        continue
                    numbers.append(
                        {
                            "waba_id": waba_id,
                            "phone_number_id": str(pid),
                            "display_phone_number": num.get("display_phone_number"),
                            "verified_name": num.get("verified_name"),
                        }
                    )
            return numbers
        finally:
            if self._client is None:
                client.close()

    def subscribe_webhook(self, credentials: Dict[str, Any], waba_id: str, callback_url: str) -> None:
        if not self._configured or credentials.get("dev"):
            return  # best-effort; no-op in dev
        client = self._http()
        try:
            client.post(
                f"{self._base}/{waba_id}/subscribed_apps",
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
        finally:
            if self._client is None:
                client.close()

    def subscribe_app_checked(self, credentials: Dict[str, Any], waba_id: str) -> bool:
        """Subscribe the app to a WABA and read Meta's answer (plan 42). True only
        on a 200 carrying ``success``. Never raises."""
        if not self._configured or credentials.get("dev"):
            return False
        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{waba_id}/subscribed_apps",
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            if resp.status_code != 200:
                return False
            return _bool_field(_json_obj(resp), "success")
        except httpx.HTTPError:
            return False
        finally:
            if self._client is None:
                client.close()

    def check_token(self, credentials: Dict[str, Any], phone_number_id: str) -> str:
        """Classify a stored token (plan 42): ``ok`` | ``dead`` | ``unknown``.
        ``ok`` only when Meta answers 200 with the number's own id; ``dead`` only
        for Meta ``error.code`` 190 (read from the body on any status); anything
        else, including a 5xx, a transport failure, a rate limit or a permission
        code, is ``unknown``. Only dev credentials skip the call."""
        if credentials.get("dev"):
            return "ok"
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{phone_number_id}",
                params={"fields": "id"},
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            if meta_error_code(resp) == "190":
                return "dead"
            if resp.status_code != 200:
                return "unknown"
            body_id = _id_field(_json_obj(resp), "id")
            return "ok" if body_id and body_id == str(phone_number_id) else "unknown"
        except httpx.HTTPError:
            return "unknown"
        finally:
            if self._client is None:
                client.close()

    def token_details(self, token: str) -> Optional[Dict[str, Any]]:
        """What Meta's ``debug_token`` says about a token (plan 42):
        ``{"expires_at", "scopes", "app_id"}``, each None when absent
        (``expires_at`` 0 means it never expires), or None when the answer cannot
        be read. The app token rides the Authorization header; ``input_token``
        has to stay in the query. Never raises."""
        if not self._configured or not token:
            return None
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/debug_token",
                params={"input_token": token},
                headers={"Authorization": f"Bearer {settings.meta_app_id}|{settings.meta_app_secret}"},
            )
            if resp.status_code != 200:
                return None
            data = _json_obj(resp).get("data")
            if not isinstance(data, dict):
                return None
            raw = data.get("expires_at")
            expires_at = (
                datetime.fromtimestamp(raw, tz=timezone.utc)
                if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0
                else None
            )
            scopes = data.get("scopes")
            app_id = data.get("app_id")
            return {
                "expires_at": expires_at,
                "scopes": scopes if isinstance(scopes, list) else None,
                "app_id": str(app_id) if app_id else None,
            }
        except (httpx.HTTPError, ValueError, OverflowError, OSError, AttributeError):
            return None
        finally:
            if self._client is None:
                client.close()

    def fetch_phone_details(self, credentials: Dict[str, Any], phone_number_id: str) -> Dict[str, Any]:
        if not self._configured or credentials.get("dev") or not phone_number_id:
            return {}
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{phone_number_id}",
                params={"fields": "display_phone_number,verified_name"},
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            return _json_obj(resp) if resp.status_code == 200 else {}
        except httpx.HTTPError:
            return {}
        finally:
            if self._client is None:
                client.close()

    def list_waba_numbers(self, credentials: Dict[str, Any], waba_id: str) -> list:
        """List a WABA's phone numbers (id + display_phone_number + verified_name)."""
        if not self._configured or credentials.get("dev") or not waba_id:
            return []
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{waba_id}/phone_numbers",
                params={"fields": "id,display_phone_number,verified_name", "limit": PHONE_NUMBERS_PAGE},
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            return _dict_items(_list_field(_json_obj(resp), "data")) if resp.status_code == 200 else []
        except httpx.HTTPError:
            return []
        finally:
            if self._client is None:
                client.close()

    def upload_media(
        self, credentials: Dict[str, Any], phone_number_id: str, content: bytes, mime: str
    ) -> str:
        """Upload a media blob to ``/{phone_number_id}/media`` → a reusable
        ``media_id`` (the upload-by-id contract, plan 12 AC-12-02). Dev stub:
        fake id so the flow runs without a Meta app."""
        if not self._configured or credentials.get("dev"):
            import uuid

            return f"media.dev-{uuid.uuid4().hex[:12]}"
        token = credentials.get("access_token", "")
        name, declared = _upload_name_and_type(content, mime)
        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{phone_number_id}/media",
                data={"messaging_product": "whatsapp", "type": declared},
                files={"file": (name, content, declared)},
                headers={"Authorization": f"Bearer {token}"},
            )
            if resp.status_code != 200:
                throttled = is_whatsapp_rate_limited(resp)
                detail = _meta_error_text(resp)
                raise SendError(
                    provider_error_text(_scrub_credential(detail, str(token or "")))
                    or f"Media upload failed ({resp.status_code}).",
                    transient=resp.status_code >= 500 or throttled,
                    code=meta_error_code(resp),
                    rate_limited=throttled,
                    retry_after=parse_retry_after(resp) if throttled else None,
                )
            media_id = _id_field(_json_obj(resp), "id")
            if not media_id:
                raise SendError("Media upload returned no id.")
            return media_id
        except httpx.HTTPError as exc:
            reach_error = type(exc).__name__
        finally:
            if self._client is None:
                client.close()
        # Raised outside the handler so the new error carries no chained cause or
        # context (the transport's own text can hold request details).
        raise SendError(f"Could not reach Meta: {reach_error}", transient=True)

    def send(
        self,
        credentials: Dict[str, Any],
        phone_number_id: str,
        to: str,
        *,
        text: Optional[str] = None,
        template: Optional[Dict[str, Any]] = None,
        media: Optional[Dict[str, Any]] = None,
        interactive: Optional[Dict[str, Any]] = None,
        location: Optional[Dict[str, Any]] = None,
        contacts: Optional[list] = None,
        reaction: Optional[Dict[str, Any]] = None,
        context_message_id: Optional[str] = None,
        structured: Optional[Dict[str, Any]] = None,  # noqa: ARG002 - plan 32/A7a, unused (byte-identical WhatsApp path)
        messaging_type: Optional[str] = None,  # noqa: ARG002 - plan 32/A7a, unused (WhatsApp re-engages by template, not a Meta send param)
        tag: Optional[str] = None,  # noqa: ARG002 - plan 32/A7a, unused (no message tags on this product)
    ) -> Dict[str, Any]:
        """Send a text/template/media/interactive/location/contacts message.
        Returns {"external_message_id": wamid}. Instrumented once via
        ``_graph_call`` so every send yields an ``outbound_meta`` activity row
        (AC-DLC-14) carrying the inbound trace id + the resulting wamid.

        ``structured``/``messaging_type``/``tag`` (plan 32 / A7a) are accepted
        for the uniform `ChannelAdapter.send` signature and deliberately
        IGNORED here - passing them through to ``_send_impl`` unchanged (never
        touched below) keeps this adapter's observable behaviour byte-
        identical (AC-CHN-23)."""
        return self._graph_call(
            "graph:send",
            lambda: self._send_impl(
                credentials,
                phone_number_id,
                to,
                text=text,
                template=template,
                media=media,
                interactive=interactive,
                location=location,
                contacts=contacts,
                reaction=reaction,
                context_message_id=context_message_id,
            ),
            extract_ref=lambda result: (result or {}).get("external_message_id"),
        )

    def _send_impl(
        self,
        credentials: Dict[str, Any],
        phone_number_id: str,
        to: str,
        *,
        text: Optional[str] = None,
        template: Optional[Dict[str, Any]] = None,
        media: Optional[Dict[str, Any]] = None,
        interactive: Optional[Dict[str, Any]] = None,
        location: Optional[Dict[str, Any]] = None,
        contacts: Optional[list] = None,
        reaction: Optional[Dict[str, Any]] = None,
        context_message_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The concrete send (payload build + one Graph POST). ``send`` wraps this
        with telemetry; keep the two signatures in lock-step.

        `template` = {"name","language","components"}. `media` = {"kind","id",
        "caption"?,"filename"?}. `interactive` = the Meta interactive object.
        `location` = {"latitude","longitude","name"?,"address"?}. `contacts` = the
        Meta contacts array. `context_message_id` threads a reply (WhatsApp quote).
        Dev mode returns a stub wamid.
        """
        if not self._configured or credentials.get("dev"):
            import uuid

            return {"external_message_id": f"wamid.dev-{uuid.uuid4().hex[:12]}", "dev": True}

        payload: Dict[str, Any] = {"messaging_product": "whatsapp", "to": to}
        if reaction is not None:
            payload["type"] = "reaction"
            payload["reaction"] = {
                "message_id": reaction.get("message_id"),
                "emoji": reaction.get("emoji") or "",
            }
        elif interactive is not None:
            payload["type"] = "interactive"
            payload["interactive"] = interactive
        elif location is not None:
            payload["type"] = "location"
            payload["location"] = location
        elif contacts is not None:
            payload["type"] = "contacts"
            payload["contacts"] = contacts
        elif template is not None:
            payload["type"] = "template"
            payload["template"] = {
                "name": template["name"],
                "language": {"code": template.get("language") or "en"},
            }
            if template.get("components"):
                payload["template"]["components"] = template["components"]
        elif media is not None:
            kind = (media.get("kind") or "").lower()
            # VOICE is uploaded/sent as an audio object; Meta infers "voice" from
            # the ogg/opus payload the pipeline transcodes to.
            wa_type = "audio" if kind == "voice" else kind
            obj: Dict[str, Any] = {"id": media["id"]}
            if media.get("caption") and wa_type in ("image", "video", "document"):
                obj["caption"] = media["caption"]
            if media.get("filename") and wa_type == "document":
                obj["filename"] = media["filename"]
            payload["type"] = wa_type
            payload[wa_type] = obj
        else:
            payload["type"] = "text"
            payload["text"] = {"body": text or ""}
        if context_message_id:
            payload["context"] = {"message_id": context_message_id}

        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{phone_number_id}/messages",
                json=payload,
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            self._last_http_status = resp.status_code
            if resp.status_code != 200:
                throttled = is_whatsapp_rate_limited(resp)
                detail = _meta_error_text(resp)
                raise SendError(
                    provider_error_text(
                        _scrub_credential(detail, str(credentials.get("access_token", "") or ""))
                    )
                    or f"Meta returned {resp.status_code}.",
                    transient=resp.status_code >= 500 or throttled,
                    code=meta_error_code(resp),
                    rate_limited=throttled,
                    retry_after=parse_retry_after(resp) if throttled else None,
                )
            msgs = _list_field(_json_obj(resp), "messages")
            wamid = _str_field(msgs[0], "id") if msgs else ""
            return {"external_message_id": wamid}
        except httpx.HTTPError as exc:
            reach_error = type(exc).__name__
        finally:
            if self._client is None:
                client.close()
        # Raised outside the handler so the new error carries no chained cause or
        # context (the transport's own text can hold request details).
        raise SendError(f"Could not reach Meta: {reach_error}", transient=True)

    def mark_read(
        self, credentials: Dict[str, Any], phone_number_id: str, message_id: str
    ) -> None:
        """Send a read receipt for one inbound message. Instrumented once as
        ``graph:mark_read`` with the target's provider id as its reference. The
        200 body carries no ``messages`` array, so this does not go through
        ``_send_impl``. Dev or unconfigured: no network call. Every error text
        raised here is token-free, because ``_graph_call`` stores it."""
        self._graph_call(
            "graph:mark_read",
            lambda: self._mark_read_impl(credentials, phone_number_id, message_id),
            ref=message_id,
        )

    def _mark_read_impl(
        self, credentials: Dict[str, Any], phone_number_id: str, message_id: str
    ) -> None:
        if not self._configured or credentials.get("dev"):
            return None
        token = str(credentials.get("access_token", "") or "")

        client = None
        try:
            client = self._http()
            resp = client.post(
                f"{self._base}/{phone_number_id}/messages",
                json={
                    "messaging_product": "whatsapp",
                    "status": "read",
                    "message_id": message_id,
                },
                headers={"Authorization": f"Bearer {token}"},
                timeout=httpx.Timeout(connect=3.0, read=5.0, write=5.0, pool=3.0),
            )
            self._last_http_status = resp.status_code
            if resp.status_code != 200:
                code = None
                try:
                    err = resp.json()
                    err = err.get("error") if isinstance(err, dict) else None
                    raw = err.get("code") if isinstance(err, dict) else None
                    if isinstance(raw, int) and not isinstance(raw, bool):
                        code = raw
                except ValueError:
                    pass
                text = f"Meta refused the read receipt: HTTP {resp.status_code}"
                if code is not None:
                    text += f", code {code}"
                throttled = is_whatsapp_rate_limited(resp)
                raise SendError(
                    text + ".",
                    transient=resp.status_code >= 500,
                    rate_limited=throttled,
                    retry_after=parse_retry_after(resp) if throttled else None,
                )
            try:
                body = resp.json()
            except ValueError:
                body = None
            if not (isinstance(body, dict) and body.get("success") is True):
                raise SendError("Meta did not confirm the read receipt.")
            return None
        except SendError:
            raise
        except httpx.HTTPError as exc:
            raise SendError(
                f"Could not reach Meta: {type(exc).__name__}", transient=True
            ) from None
        except Exception as exc:  # noqa: BLE001 - never let request text escape.
            raise UnexpectedSendError(
                f"Could not send the read receipt: {type(exc).__name__}"
            ) from None
        finally:
            if client is not None and self._client is None:
                try:
                    client.close()
                except Exception:  # noqa: BLE001 - a close failure must not replace the result.
                    pass

    def fetch_waba_details(self, credentials: Dict[str, Any], waba_id: str) -> Dict[str, Any]:
        """Fetch the WABA's business account name. Instrumented once → a
        ``graph:sync`` activity row (AC-DLC-14). Dev stub: canned name."""
        return self._graph_call(
            "graph:sync",
            lambda: self._fetch_waba_details_impl(credentials, waba_id),
        )

    def _fetch_waba_details_impl(self, credentials: Dict[str, Any], waba_id: str) -> Dict[str, Any]:
        if not self._configured or credentials.get("dev") or not waba_id:
            return {"name": "Foundryx Events (dev sandbox)"}
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{waba_id}",
                params={"fields": "name"},
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            self._last_http_status = resp.status_code
            return _json_obj(resp) if resp.status_code == 200 else {}
        except httpx.HTTPError:
            return {}
        finally:
            if self._client is None:
                client.close()

    # WhatsApp Business Profile fields we mirror (plan 06 §3).
    _PROFILE_FIELDS = "about,address,description,email,vertical,websites,profile_picture_url"

    def get_business_profile(
        self, credentials: Dict[str, Any], phone_number_id: str
    ) -> Dict[str, Any]:
        """GET the WhatsApp Business Profile. Dev stub: canned profile."""
        if not self._configured or credentials.get("dev") or not phone_number_id:
            return {
                "about": "Premier event spaces & concierge in KL.",
                "address": "Level 12, Menara Foundryx, Kuala Lumpur",
                "description": "We host weddings, conferences and galas.",
                "email": "hello@foundryx.example",
                "vertical": "EVENT_PLAN",
                "websites": ["https://foundryx.example"],
                "profile_picture_url": None,
            }
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{phone_number_id}/whatsapp_business_profile",
                params={"fields": self._PROFILE_FIELDS},
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            if resp.status_code != 200:
                return {}
            # Cloud API wraps the profile in a single-element `data` array.
            data = _list_field(_json_obj(resp), "data")
            return data[0] if data and isinstance(data[0], dict) else {}
        except httpx.HTTPError:
            return {}
        finally:
            if self._client is None:
                client.close()

    def update_business_profile(
        self, credentials: Dict[str, Any], phone_number_id: str, fields: Dict[str, Any]
    ) -> None:
        """POST changed profile fields to Meta. Dev stub: no-op (local write wins)."""
        if not self._configured or credentials.get("dev") or not phone_number_id:
            return
        payload = {"messaging_product": "whatsapp", **fields}
        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{phone_number_id}/whatsapp_business_profile",
                json=payload,
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            if resp.status_code != 200:
                detail = _meta_error_text(resp)
                raise SendError(detail or f"Meta returned {resp.status_code}.")
        except httpx.HTTPError as exc:
            raise SendError(f"Could not reach Meta: {exc}") from exc
        finally:
            if self._client is None:
                client.close()

    def list_templates(self, credentials: Dict[str, Any], waba_id: str) -> list:
        """Fetch the WABA's message templates (read-only mirror, decision 11)."""
        if not self._configured or credentials.get("dev") or not waba_id:
            return []
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{waba_id}/message_templates",
                params={
                    "fields": "id,name,language,category,status,quality_score,components",
                    "limit": 100,
                },
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            return _dict_items(_list_field(_json_obj(resp), "data")) if resp.status_code == 200 else []
        except httpx.HTTPError:
            return []
        finally:
            if self._client is None:
                client.close()

    def create_template(
        self, credentials: Dict[str, Any], waba_id: str, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """POST a template for review. Returns {meta_template_id, status}.
        Instrumented once → a ``graph:template_submit`` activity row (AC-DLC-14).
        Dev stub: fake id + PENDING (T9)."""
        return self._graph_call(
            "graph:template_submit",
            lambda: self._create_template_impl(credentials, waba_id, payload),
            extract_ref=lambda result: (result or {}).get("meta_template_id"),
        )

    def _create_template_impl(
        self, credentials: Dict[str, Any], waba_id: str, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        if not self._configured or credentials.get("dev") or not waba_id:
            import uuid

            return {"meta_template_id": f"mtpl.dev-{uuid.uuid4().hex[:12]}", "status": "PENDING"}
        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{waba_id}/message_templates",
                json=payload,
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            self._last_http_status = resp.status_code
            if resp.status_code not in (200, 201):
                raise SendError(_meta_error_detail(resp))
            data = _json_obj(resp)
            return {
                "meta_template_id": _id_field(data, "id") or None,
                "status": (_str_field(data, "status") or "PENDING").upper(),
            }
        except httpx.HTTPError as exc:
            raise SendError(f"Could not reach Meta: {exc}") from exc
        finally:
            if self._client is None:
                client.close()

    def edit_template(
        self, credentials: Dict[str, Any], meta_template_id: str, payload: Dict[str, Any]
    ) -> None:
        """Edit an existing template's components → re-enters review. Instrumented
        once → a ``graph:template_submit`` activity row. Dev: no-op."""
        self._graph_call(
            "graph:template_submit",
            lambda: self._edit_template_impl(credentials, meta_template_id, payload),
        )

    def _edit_template_impl(
        self, credentials: Dict[str, Any], meta_template_id: str, payload: Dict[str, Any]
    ) -> None:
        if not self._configured or credentials.get("dev") or not meta_template_id:
            return
        client = self._http()
        try:
            resp = client.post(
                f"{self._base}/{meta_template_id}",
                json=payload,
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            self._last_http_status = resp.status_code
            if resp.status_code != 200:
                raise SendError(_meta_error_detail(resp))
        except httpx.HTTPError as exc:
            raise SendError(f"Could not reach Meta: {exc}") from exc
        finally:
            if self._client is None:
                client.close()

    def delete_template(
        self, credentials: Dict[str, Any], waba_id: str, name: str,
        meta_template_id: Optional[str] = None,
    ) -> None:
        """Delete a template by name (+ hsm_id when known). Dev: no-op."""
        if not self._configured or credentials.get("dev") or not waba_id:
            return
        params = {"name": name}
        if meta_template_id:
            params["hsm_id"] = meta_template_id
        client = self._http()
        try:
            client.delete(
                f"{self._base}/{waba_id}/message_templates",
                params=params,
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
        finally:
            if self._client is None:
                client.close()

    def upload_resumable(
        self, credentials: Dict[str, Any], app_id: str, file_bytes: bytes, mime: str
    ) -> str:
        """Meta resumable upload (`/{app_id}/uploads`) → a file handle for a
        template media-header example. Dev stub: fake handle (T10). Shared
        helper - BL-108 profile-photo upload reuses it."""
        if not self._configured or credentials.get("dev") or not app_id:
            import uuid

            return f"dev-handle-{uuid.uuid4().hex[:16]}"
        token = credentials.get("access_token", "")
        client = self._http()
        try:
            # 1) start an upload session
            start = client.post(
                f"{self._base}/{app_id}/uploads",
                params={"file_length": len(file_bytes), "file_type": mime},
                headers={"Authorization": f"Bearer {token}"},
            )
            if start.status_code != 200:
                raise SendError(f"Upload session failed ({start.status_code}).")
            session_id = _id_field(_json_obj(start), "id")
            # 2) upload the bytes (offset 0); Meta returns {h: <handle>}
            up = client.post(
                f"{self._base}/{session_id}",
                content=file_bytes,
                headers={"Authorization": f"OAuth {token}", "file_offset": "0"},
            )
            if up.status_code != 200:
                raise SendError(f"Upload failed ({up.status_code}).")
            handle = _str_field(_json_obj(up), "h")
            if not handle:
                raise SendError("Upload returned no handle.")
            return handle
        except httpx.HTTPError as exc:
            raise SendError(f"Could not reach Meta: {exc}") from exc
        finally:
            if self._client is None:
                client.close()

    def fetch_media(self, credentials: Dict[str, Any], media_id: str) -> Optional[Dict[str, Any]]:
        """Resolve a Graph media id → bytes + mime (two-step: URL then download)."""
        if not self._configured or credentials.get("dev") or not media_id:
            return None
        client = self._http()
        try:
            headers = {"Authorization": f"Bearer {credentials.get('access_token', '')}"}
            meta = client.get(f"{self._base}/{media_id}", headers=headers)
            if meta.status_code != 200:
                return None
            info = _json_obj(meta)
            url = _str_field(info, "url")
            if not url:
                return None
            blob = client.get(url, headers=headers)
            if blob.status_code != 200:
                return None
            return {"content": blob.content, "mime_type": _str_field(info, "mime_type", "application/octet-stream")}
        except httpx.HTTPError:
            return None
        finally:
            if self._client is None:
                client.close()

    def parse_inbound(self, payload: Dict[str, Any]) -> list:
        """Normalize a WhatsApp webhook payload → canonical event list.

        Message events: {kind:'message', external_message_id, from, profile_name,
        message_type, body, media_id, reply_to_external_id, timestamp}.
        Status events: {kind:'status', external_message_id, status, error_code,
        error_message}. Unknown shapes yield no events (never raise - webhook
        payloads are attacker-controllable).
        """
        events: list = []
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                field = change.get("field") or ""
                value = change.get("value") or {}
                # Template review/quality/category webhooks (plan 07 T6). These
                # arrive on dedicated `field`s, not the `messages` field.
                if field in (
                    "message_template_status_update",
                    "message_template_quality_update",
                    "message_template_category_update",
                ):
                    kind = {
                        "message_template_status_update": "template_status",
                        "message_template_quality_update": "template_quality",
                        "message_template_category_update": "template_category",
                    }[field]
                    events.append(
                        {
                            "kind": kind,
                            "message_template_id": str(value.get("message_template_id"))
                            if value.get("message_template_id") is not None
                            else None,
                            "name": value.get("message_template_name"),
                            "language": value.get("message_template_language"),
                            "status": (value.get("event") or value.get("new_template_status") or "").upper()
                            or None,
                            "reason": value.get("reason"),
                            "quality": (value.get("new_quality_score") or {}).get("score")
                            if isinstance(value.get("new_quality_score"), dict)
                            else value.get("new_quality_score"),
                            "category": value.get("new_category") or value.get("correct_category"),
                        }
                    )
                    continue
                profiles = {
                    c.get("wa_id"): (c.get("profile") or {}).get("name")
                    for c in value.get("contacts") or []
                }
                for m in value.get("messages") or []:
                    mtype = (m.get("type") or "text").lower()
                    if mtype == "reaction":
                        # A reaction is NEVER a message bubble (plan 12 AC-12-19).
                        # Emit a distinct event keyed to the TARGET message wamid;
                        # an empty emoji removes. inbound_service upserts/deletes.
                        rx = m.get("reaction") or {}
                        events.append(
                            {
                                "kind": "reaction",
                                "external_message_id": m.get("id"),
                                "from": m.get("from"),
                                "target_external_id": rx.get("message_id"),
                                "emoji": rx.get("emoji") or "",
                                "timestamp": m.get("timestamp"),
                            }
                        )
                        continue
                    body: Optional[str] = None
                    media_id: Optional[str] = None
                    media_mime: Optional[str] = None
                    media_filename: Optional[str] = None
                    payload_data: Optional[Dict[str, Any]] = None
                    voice = False
                    resolved_type = mtype.upper()
                    if mtype == "text":
                        body = (m.get("text") or {}).get("body")
                    elif mtype in ("image", "video", "audio", "document", "sticker"):
                        media = m.get(mtype) or {}
                        media_id = media.get("id")
                        body = media.get("caption") or media.get("filename")
                        media_mime = media.get("mime_type")
                        media_filename = media.get("filename")
                        # An inbound audio flagged voice==true is a voice note
                        # (plan 12 AC-12-09) - store it as VOICE, not AUDIO.
                        if mtype == "audio" and bool(media.get("voice")):
                            voice = True
                            resolved_type = "VOICE"
                    elif mtype == "interactive":
                        # A recipient tapped a reply-button or picked a list row
                        # (plan 12 AC-12-14) → INTERACTIVE_REPLY, threaded via context.
                        inter = m.get("interactive") or {}
                        br = inter.get("button_reply")
                        lr = inter.get("list_reply")
                        reply = br or lr or {}
                        resolved_type = "INTERACTIVE_REPLY"
                        body = reply.get("title")
                        payload_data = {
                            "kind": "button" if br else "list",
                            "id": reply.get("id"),
                            "title": reply.get("title"),
                            "description": reply.get("description"),
                        }
                    elif mtype == "location":
                        loc = m.get("location") or {}
                        resolved_type = "LOCATION"
                        payload_data = {
                            "lat": loc.get("latitude"),
                            "lng": loc.get("longitude"),
                            "name": loc.get("name"),
                            "address": loc.get("address"),
                        }
                        body = loc.get("name") or loc.get("address")
                    elif mtype == "contacts":
                        contact_list = m.get("contacts") or []
                        resolved_type = "CONTACTS"
                        payload_data = {"contacts": contact_list}
                        first = (contact_list[0].get("name") or {}) if contact_list else {}
                        body = first.get("formatted_name")
                    elif mtype == "button":
                        # A quick-reply button tap on a template message.
                        body = (m.get("button") or {}).get("text")
                    else:
                        # Unsupported inbound type (order/system/ephemeral/…) - kept
                        # as a placeholder, never silently dropped (plan 12 AC-12-17).
                        resolved_type = "UNSUPPORTED"
                    events.append(
                        {
                            "kind": "message",
                            "external_message_id": m.get("id"),
                            "from": m.get("from"),
                            "profile_name": profiles.get(m.get("from")),
                            "message_type": resolved_type,
                            "original_type": mtype,
                            "body": body,
                            "media_id": media_id,
                            "media_mime": media_mime,
                            "media_filename": media_filename,
                            "payload": payload_data,
                            "voice": voice,
                            "reply_to_external_id": (m.get("context") or {}).get("id"),
                            "timestamp": m.get("timestamp"),
                            "referral": normalise_whatsapp_referral(m.get("referral")),
                        }
                    )
                for s in value.get("statuses") or []:
                    err = (s.get("errors") or [{}])[0]
                    events.append(
                        {
                            "kind": "status",
                            "external_message_id": s.get("id"),
                            "status": (s.get("status") or "").upper(),
                            "error_code": str(err.get("code")) if err.get("code") else None,
                            "error_message": _status_error_text(err),
                            "pricing": normalise_pricing(s.get("pricing")),
                        }
                    )
        return events

    def test_connection(self, credentials: Dict[str, Any], phone_number_id: str) -> ConnectionStatus:
        if not self._configured or credentials.get("dev"):
            return ConnectionStatus(ok=True, message="Connected (dev mode - no live Meta call).")
        client = self._http()
        try:
            resp = client.get(
                f"{self._base}/{phone_number_id}",
                headers={"Authorization": f"Bearer {credentials.get('access_token', '')}"},
            )
            if resp.status_code == 200:
                return ConnectionStatus(ok=True, message="Reached the number successfully.")
            # Surface Meta's reason (e.g. code 190 bad token, code 100 wrong
            # object id / missing permission) instead of just the status code.
            detail = _meta_error_text(resp)
            return ConnectionStatus(
                ok=False,
                message=detail or f"Meta returned {resp.status_code}.",
            )
        except httpx.HTTPError as exc:
            return ConnectionStatus(ok=False, message=f"Connection error: {exc}")
        finally:
            if self._client is None:
                client.close()


def get_adapter(
    channel_type: str = "WHATSAPP",
    client: Optional[httpx.Client] = None,
    recorder: Optional[GraphRecorder] = None,
):
    """Thin re-export (plan 32 / A7a, D-A7-9) - the real registry lives in
    ``adapters/__init__.py`` (``WHATSAPP``/``FACEBOOK``/``INSTAGRAM``). Kept
    here so the eight existing ``from ..adapters.whatsapp_cloud import
    get_adapter`` call sites need zero churn (import sweep = BL-SS-115).
    Imported lazily - ``adapters/__init__.py`` imports THIS module at its own
    top level, so a module-level import here would be circular."""
    from . import get_adapter as _get_adapter

    return _get_adapter(channel_type, client=client, recorder=recorder)
