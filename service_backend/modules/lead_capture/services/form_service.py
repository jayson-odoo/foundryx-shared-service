"""A connected source's Instant Forms: questions and the Meta test lead
(plan 64 AC-64-24/30, S-META F7).

Both read the source's stored Page token (tenant-scoped lookup, AC-64-70) and
call Meta through ``MetaLeadClient`` (token in the header only, sanitised error
text, AC-64-71). A Meta refusal becomes a typed ``FormError``
(``token_invalid`` / ``meta_refused``), never a 500.

Test lead (F7): Meta keeps ONE test lead per form; a second POST answers
subcode 1892058. So: list the form's test leads, delete each, RE-READ the list
(a delete answering 1892035 "Could Not Delete Lead" usually did delete - never
trust the answer, trust the list), then POST. A 1892058 on the POST (a test
lead created in between) gets one more clear-and-send. The lead itself then
arrives through the normal ``leadgen`` webhook, marked ``isTest``, and flips a
``WAITING_FOR_TEST`` source to ``LIVE`` (``leadgen_service``).
"""
from __future__ import annotations

import logging
import re
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from app.config import settings
from app.secrets import decrypt_secret

from ..meta_leads import SUBCODE_TEST_LEAD_EXISTS, MetaLeadClient, MetaLeadError
from ..models import (
    PLATFORM_FACEBOOK,
    PLATFORM_GOOGLE,
    PLATFORM_GOOGLE_FORMS,
    SOURCE_ROUTING_STATES,
    LcLead,
    LcSource,
)
from . import source_service

logger = logging.getLogger(__name__)

_FORM_ID_RE = re.compile(r"^[0-9]{1,32}$")
_LEAD_ID_RE = re.compile(r"^[0-9]{1,32}$")
SEND_ATTEMPTS = 2
# config_json key: {formId: {"at", "questions": [{"key", "label"}]}} kept by the lead clean-up.
FORM_QUESTIONS_KEY = "formQuestions"
# L-A gap (a): one test-lead request per source + form per minute. Each call
# costs 3-8 Graph calls (list, delete, re-read, create); the minute also
# covers the time Meta takes to deliver the lead it just made.
TEST_LEAD_COOLDOWN_SECONDS = 60
# ...and at most this many per source per hour, whatever the form ids (a
# made-up id per call must not get round the cooldown).
TEST_LEADS_PER_HOUR = 10


class FormError(Exception):
    def __init__(self, status_code: int, code: str, message: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _meta_error(exc: MetaLeadError) -> FormError:
    if exc.unreachable:
        return FormError(502, "meta_unreachable", "Meta could not be reached. Try again.")
    if exc.token_invalid:
        return FormError(400, "token_invalid", "Meta no longer accepts this Page's token. Reconnect the Page.")
    return FormError(400, "meta_refused", exc.message)


def _check_form_id(form_id: str) -> str:
    form_id = (form_id or "").strip()
    if not _FORM_ID_RE.fullmatch(form_id):
        raise FormError(422, "invalid_form_id", "Enter the Instant Form ID (digits only).")
    return form_id


def _source(db: Session, tenant_id: str, source_id: str) -> LcSource:
    row = (
        db.query(LcSource)
        .filter(LcSource.id == source_id, LcSource.tenant_id == tenant_id)
        .first()
    )
    if row is None:
        raise FormError(404, "source_not_found", "Source not found.")
    return row


def _google_form_source(db: Session, tenant_id: str, source_id: str) -> Optional[LcSource]:
    """The source when it is this tenant's Google Form, else None (the other
    platforms keep their own checks, in their own order)."""
    return (
        db.query(LcSource)
        .filter(
            LcSource.id == source_id, LcSource.tenant_id == tenant_id, LcSource.platform == PLATFORM_GOOGLE_FORMS
        )
        .first()
    )


def _google_form_questions(db: Session, source: LcSource, form_id: str) -> Dict[str, Any]:
    """A Google Form's ids are letters, digits, ``_`` and ``-``."""
    from . import google_forms_service

    try:
        return google_forms_service.form_questions(db, source, (form_id or "").strip())
    except source_service.SourceError as exc:
        raise FormError(exc.status_code, exc.code, exc.message) from None


def _page_token(source: LcSource, meta: MetaLeadClient) -> Dict[str, Any]:
    """``{"pageToken", "dev"}`` of a Facebook source, or ``token_invalid``."""
    if source.platform != PLATFORM_FACEBOOK or not source.credentials_encrypted:
        raise FormError(400, "token_invalid", "This source has no Page token. Reconnect the Page.")
    try:
        creds = decrypt_secret(source.credentials_encrypted)
    except Exception:  # noqa: BLE001 - undecryptable: a clean refusal, never a 500
        logger.warning("lead source %s credentials could not be decrypted", source.id)
        creds = {}
    if not creds.get("pageToken") or (meta.configured and creds.get("dev")):
        raise FormError(400, "token_invalid", "This source has no usable Page token. Reconnect the Page.")
    return creds


def form_questions(
    db: Session, tenant_id: str, source_id: str, form_id: str, *, client: Optional[MetaLeadClient] = None
) -> Dict[str, Any]:
    """``{"formId", "formName", "data": [{key, label, type, options}]}``."""
    google_form = _google_form_source(db, tenant_id, source_id)
    if google_form is not None:
        return _google_form_questions(db, google_form, form_id)
    form_id = _check_form_id(form_id)
    source = _source(db, tenant_id, source_id)
    if source.platform == PLATFORM_GOOGLE:
        return _google_questions(db, source, form_id)
    meta = client or MetaLeadClient()
    creds = _page_token(source, meta)
    try:
        read = meta.form_questions(creds["pageToken"], form_id, dev=bool(creds.get("dev")))
    except MetaLeadError as exc:
        logger.info("form questions read refused (code %s)", exc.code)
        source_service.handle_meta_error(db, source, exc, dead_only=True)
        raise _meta_error(exc) from None
    return {"formId": form_id, "formName": read.get("formName"), "data": read.get("questions") or []}


def google_lead_questions(raw_encrypted: Optional[str]) -> List[Dict[str, str]]:
    """``[{"key", "label"}]`` of the columns Google sent with one lead, with
    Google's own labels; no answer. Unreadable = an empty list, never a 500."""
    from .google_source_service import answers_from_google

    if not raw_encrypted:
        return []
    try:
        columns = (decrypt_secret(raw_encrypted).get("raw") or {}).get("user_column_data")
    except Exception:  # noqa: BLE001 - undecryptable
        return []
    if not isinstance(columns, list):  # the receiver stores whatever a valid key sends
        return []
    labels = {
        str(c.get("column_id") or c.get("column_name")): str(c.get("column_name") or c.get("column_id"))
        for c in columns
        if isinstance(c, dict)
    }
    keys = dict.fromkeys(ans["key"] for ans in answers_from_google(columns))
    return [{"key": key, "label": labels.get(key, key)} for key in keys]


def kept_questions(source: LcSource, form_id: str) -> Tuple[List[Dict[str, str]], Optional[datetime]]:
    """The questions the lead clean-up kept for a form, and when the lead they
    came from arrived. ``([], None)`` = none kept."""
    kept = ((source.config_json or {}).get(FORM_QUESTIONS_KEY) or {}).get(form_id)
    return (kept["questions"], datetime.fromisoformat(kept["at"])) if kept else ([], None)


def _google_questions(db: Session, source: LcSource, form_id: str) -> Dict[str, Any]:
    """Google has no form read on the guided path (card 68a R7): the questions
    are the columns of the newest lead Google sent for this form, or, when that
    lead was cleaned, the list the clean-up kept on the source.
    No lead yet = an empty list."""
    lead = (
        db.query(LcLead)
        .filter(
            LcLead.tenant_id == source.tenant_id,
            LcLead.source_id == source.id,
            LcLead.form_id == form_id,
            LcLead.purged_at.is_(None),
        )
        .order_by(LcLead.received_at.desc(), LcLead.id.desc())
        .first()
    )
    questions, kept_at = kept_questions(source, form_id)
    if lead is not None and (kept_at is None or lead.received_at >= kept_at):
        questions = google_lead_questions(lead.raw_encrypted)
    return {
        "formId": form_id,
        "formName": lead.form_name if lead else None,
        "data": [{**q, "type": "text", "options": []} for q in questions],
    }


def _clear_test_leads(meta: MetaLeadClient, token: str, form_id: str) -> None:
    """Delete the form's test leads, then re-read: only the list decides."""
    existing = [i for i in meta.list_test_leads(token, form_id) if _LEAD_ID_RE.fullmatch(i)]
    if not existing:
        return
    for lead_id in existing:
        try:
            meta.delete_lead(token, lead_id)
        except MetaLeadError as exc:  # 1892035 is answered even when the delete worked (F7)
            logger.info("test lead delete answered code %s subcode %s", exc.code, exc.subcode)
    if meta.list_test_leads(token, form_id):
        raise FormError(
            409,
            "test_lead_exists",
            "Meta still holds this form's previous test lead. Delete it in Meta's Lead Ads Testing Tool and try again.",
        )


def send_test_lead(
    db: Session, tenant_id: str, source_id: str, form_id: str, *, client: Optional[MetaLeadClient] = None
) -> Dict[str, str]:
    """Ask Meta for a fresh test lead on the form. Answers ``{"formId"}``; the
    lead arrives later through the webhook."""
    if _google_form_source(db, tenant_id, source_id) is not None:
        raise FormError(409, "not_supported", "A Google Form needs no test lead.")
    form_id = _check_form_id(form_id)
    source = _source(db, tenant_id, source_id)
    if source.status not in SOURCE_ROUTING_STATES:
        # the lead would be dropped at the webhook: say so instead of a 202
        raise FormError(409, "source_not_connected", "This source is not receiving leads. Reconnect the Page.")
    meta = client or MetaLeadClient()
    creds = _page_token(source, meta)
    dev = bool(creds.get("dev")) or not meta.configured
    if dev and settings.environment != "development":
        raise FormError(400, "token_invalid", "This source has no usable Page token. Reconnect the Page.")
    _claim_cooldown(db, source, form_id)
    if dev:
        _dev_test_lead(source, form_id)
        return {"formId": form_id}
    token = creds["pageToken"]
    try:
        for attempt in range(SEND_ATTEMPTS):
            _clear_test_leads(meta, token, form_id)
            try:
                meta.create_test_lead(token, form_id)
                return {"formId": form_id}
            except MetaLeadError as exc:
                if exc.subcode != SUBCODE_TEST_LEAD_EXISTS:
                    raise
                logger.info("test lead create answered 1892058 (attempt %s)", attempt + 1)
    except MetaLeadError as exc:
        logger.info("test lead refused (code %s subcode %s)", exc.code, exc.subcode)
        source_service.handle_meta_error(db, source, exc, dead_only=True)
        raise _meta_error(exc) from None
    raise FormError(
        409,
        "test_lead_exists",
        "Meta still holds this form's previous test lead. Delete it in Meta's Lead Ads Testing Tool and try again.",
    )


def _claim_cooldown(db: Session, source: LcSource, form_id: str) -> None:
    """Refuse a second request for the same form within the cooldown, else
    note this request (it also tells the ingest which source asked, so on a
    shared Page only that source passes its test). Committed BEFORE any Meta
    call: every attempt counts, and the lead may arrive before we return."""
    from .leadgen_service import TEST_REQUEST_WINDOW, last_test_request, note_test_request, test_requested

    source = source_service.locked_source(db, source.id)  # two requests at once: one waits
    now = datetime.now(timezone.utc)
    recent = [
        k for k in ((source.config_json or {}).get("testLeadRequests") or {})
        if test_requested(source, k, now)
    ]
    if form_id not in recent and len(recent) >= TEST_LEADS_PER_HOUR:
        oldest = min(last_test_request(source, k) for k in recent)
        wait = max(1, int((oldest + TEST_REQUEST_WINDOW - now).total_seconds()))
        db.rollback()
        raise FormError(
            429, "test_lead_cooldown", "Too many test leads were asked for this source. Try again later.",
            retry_after=wait,
        )
    last = last_test_request(source, form_id)
    if last is not None:
        wait = TEST_LEAD_COOLDOWN_SECONDS - int((now - last).total_seconds())
        if 0 < wait <= TEST_LEAD_COOLDOWN_SECONDS:
            db.rollback()
            raise FormError(
                429,
                "test_lead_cooldown",
                f"A test lead was just sent for this form. Try again in {wait} seconds.",
                retry_after=wait,
            )
    note_test_request(source, form_id, now)
    db.commit()


def _dev_test_lead(source: LcSource, form_id: str) -> None:
    """No Meta app, ``ENVIRONMENT=development`` only: run the canned test lead
    through the normal ingest task, so the LIVE gate can be tried without Meta."""
    from app.workflow_engine.worker import lead_capture_process_leadgen

    leadgen_id = "9" + "".join(secrets.choice("0123456789") for _ in range(14))
    try:
        lead_capture_process_leadgen.delay(source.account_ref or "", leadgen_id, form_id, None)
    except Exception:  # noqa: BLE001 - dev convenience only
        logger.exception("dev test lead enqueue failed")

