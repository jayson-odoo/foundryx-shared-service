"""Google Forms as a lead source: sign in, connect one form, read its answers.

One source per Google Form (``account_ref`` = the form id), on the pieces the
other platforms use: the connect session, ``leadgen_service.store_for_sources``,
the backfill claim, ``source_service`` for health and events.

Reading (every 5 minutes, or on demand):
1. Claim the run as every backfill does; a run in flight is skipped.
2. Read the form's questions: a mapped question that is gone sets ``problem``.
3. Read the answers from the cursor less ``OVERLAP``, page by page; each is
   committed by itself. A repeat is dropped on (source, response id).
4. Only when every page is stored does the cursor move, so a run that dies or
   runs out of time is read again from the same point.

The time a source was connected splits its answers in two: later ones are
leads, older ones come only from ``import-existing`` and are marked as such.

No token and no answer in a log line, an error or an event.
"""
from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, NamedTuple, Optional, Set

from sqlalchemy import or_
from sqlalchemy.exc import DataError
from sqlalchemy.orm import Session

from app.secrets import decrypt_secret, encrypt_secret

from .. import google_forms, google_forms_app, schemas
from ..google_forms import FormRead, GoogleFormsClient
from ..google_forms_app import GoogleFormsApp
from ..google_oauth import GoogleError
from ..models import (
    PLATFORM_GOOGLE_FORMS,
    SOURCE_DISCONNECTED,
    SOURCE_LIVE,
    SOURCE_NEEDS_RECONNECT,
    SOURCE_ROUTING_STATES,
    LcConnectSession,
    LcLead,
    LcSource,
)
from . import backfill_service, delivery_service, leadgen_service, source_service
from .backfill_service import OVERLAP, STALE_CLAIM
from .connect_service import JOINED_AT_KEY, _parse_at, _parked_source, lock_page
from .connect_session_service import LOGIN_TTL, SessionError, WizardPrincipal
from .source_service import SourceError

logger = logging.getLogger(__name__)

# Below the worker's 300 s soft limit.
RUN_BUDGET_SECONDS = 200
MAX_LEAD_ID = 64  # lc_lead.platform_lead_id
# config_json: {question id: its words}, also of questions since removed, so
# an answer to one still arrives with its words.
QUESTION_LABELS_KEY = "questionLabels"
MAX_QUESTION_LABELS = 500
MORE_WAITING = "More answers are waiting than one run reads; the next run continues."
RECONNECT = "Google no longer accepts this sign-in for the form. Reconnect it."
NOT_STORED = "An answer could not be stored and was left out. The form's other answers are not affected."
SIGN_IN_AGAIN = "Sign in to Google again."
JOB = "google-forms"
SCHEDULE = "Every 5 minutes"  # the beat entry ``lead-capture-google-forms-due``


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── sign-in ─────────────────────────────────────────────────────────────────

def login_config(db: Session) -> Dict[str, Any]:
    """What the page needs to open the sign-in. The picker's key comes later,
    with the answer to a finished sign-in."""
    app = google_forms_app.load(db)
    return {
        "available": app is not None,
        "simulated": app is not None and app.simulated,
        "clientId": app.client_id or None if app else None,
        "scopes": list(google_forms.LOGIN_SCOPES),
    }


def _app(db: Session) -> GoogleFormsApp:
    app = google_forms_app.load(db)
    if app is None:
        raise SessionError(409, "channel_unavailable", "Google Forms is not available right now.")
    return app


def _open(principal: WizardPrincipal) -> None:
    """A finished page is done with Google: it may not undo a disconnect."""
    if principal.session.finished_at is not None:
        raise SessionError(410, "SESSION_EXPIRED", "This link has expired. Start again from your app.")


def _forget_old_sign_ins(db: Session) -> None:
    """Delete the sign-ins nobody finished, of every tenant."""
    db.query(LcConnectSession).filter(
        LcConnectSession.google_forms_encrypted.isnot(None), LcConnectSession.google_forms_expires_at < _now()
    ).update({"google_forms_encrypted": None, "google_forms_expires_at": None}, synchronize_session=False)
    db.commit()


def wizard_login(db: Session, principal: WizardPrincipal, code: str, redirect_uri: Optional[str]) -> None:
    """Exchange ``code`` and keep the sign-in (Fernet) on the session."""
    _open(principal)
    app = _app(db)
    code = (code or "").strip()
    if not code or len(code) > 2048:
        raise SessionError(422, "invalid_code", "The Google sign-in did not finish. Try again.")
    api = GoogleFormsClient(app)
    try:
        creds = api.exchange_code(code, redirect_uri)
    except GoogleError as exc:
        logger.info("lead capture google forms code exchange refused (%s)", exc.code)
        raise SessionError(400, "LOGIN_FAILED", "Google did not finish the sign-in. Try again.") from None
    if google_forms.FILE_SCOPE not in creds["scopes"]:
        raise SessionError(
            400,
            "PERMISSION_DECLINED",
            "Google did not give permission to read the form you choose. Leave every box ticked on the Google screen.",
        )
    if not creds["refreshToken"]:
        raise SessionError(400, "LOGIN_FAILED", "Google did not finish the sign-in. Try again.")
    dev = bool(creds["dev"])
    row = principal.session
    row.google_forms_encrypted = encrypt_secret(
        {
            "accessToken": creds["accessToken"],
            "refreshToken": creds["refreshToken"],
            "email": api.email(creds["accessToken"], dev=dev),
            "dev": dev,
            "clientId": app.client_id,
        }
    )
    row.google_forms_expires_at = _now() + min(LOGIN_TTL, timedelta(seconds=creds["expiresIn"]))
    db.commit()


def _login(principal: WizardPrincipal, app: GoogleFormsApp) -> Dict[str, Any]:
    row = principal.session
    expires = backfill_service._aware(row.google_forms_expires_at)
    if not row.google_forms_encrypted or expires is None or expires <= _now():
        raise SessionError(409, "LOGIN_REQUIRED", SIGN_IN_AGAIN)
    try:
        login = decrypt_secret(row.google_forms_encrypted)
    except Exception:  # noqa: BLE001 - undecryptable: sign in again
        raise SessionError(409, "LOGIN_REQUIRED", SIGN_IN_AGAIN) from None
    if bool(login.get("dev")) != app.simulated or login.get("clientId", app.client_id) != app.client_id:
        raise SessionError(409, "LOGIN_REQUIRED", SIGN_IN_AGAIN)
    return login


def picker(db: Session, principal: WizardPrincipal) -> Dict[str, Any]:
    """What Google's picker needs, read each time it opens so the page holds
    it only then: the short-lived access token (never the refresh token), the
    picker's key and the project number. Practice: the sample forms."""
    _open(principal)
    app = _app(db)
    login = _login(principal, app)
    if app.simulated:
        return {"forms": [dict(f) for f in google_forms.DEV_FORMS]}
    return {
        "accessToken": login["accessToken"],
        "pickerApiKey": app.picker_api_key,
        "projectNumber": app.project_number,
    }


# ── connect ─────────────────────────────────────────────────────────────────

def _own_source(db: Session, tenant_id: str, form_id: str) -> Optional[LcSource]:
    """This tenant's source on the form, whatever its state."""
    live = (
        db.query(LcSource)
        .filter(
            LcSource.tenant_id == tenant_id,
            LcSource.platform == PLATFORM_GOOGLE_FORMS,
            LcSource.account_ref == form_id,
            LcSource.status.in_(SOURCE_ROUTING_STATES),
        )
        .first()
    )
    return live or _parked_source(db, tenant_id, form_id, PLATFORM_GOOGLE_FORMS)


def connect(db: Session, principal: WizardPrincipal, form_id: str) -> LcSource:
    """Connect the chosen form, or reconnect this tenant's source on it (same
    id, field map and leads). The form is read once first: what Google refuses
    now would only fail later, with nobody watching."""
    _open(principal)
    app = _app(db)
    login = _login(principal, app)
    clean = google_forms.valid_form_id(form_id)
    if clean is None:
        raise SessionError(422, "invalid_form_id", "Choose a Google Form.")
    session = principal.session
    if session.source_id:
        bound = source_service.get_source(db, principal.tenant_id, session.source_id)
        if bound.platform != PLATFORM_GOOGLE_FORMS:
            raise SessionError(409, "wrong_channel", "This link is for another kind of source.")
        if bound.account_ref != clean:
            raise SessionError(409, "wrong_form", "Choose the form this source was connected with.")
    api = GoogleFormsClient(app)
    dev = app.simulated
    try:
        form = api.form(login["accessToken"], clean, dev=dev)
        api.check_answers(login["accessToken"], clean, dev=dev)
    except GoogleError as exc:
        if exc.code == "token_invalid":
            raise SessionError(409, "LOGIN_REQUIRED", SIGN_IN_AGAIN) from None
        if exc.code == "unreachable":
            raise SessionError(502, "google_unreachable", "Google could not be reached. Try again.") from None
        raise SessionError(400, "google_refused", exc.message) from None

    lock_page(db, PLATFORM_GOOGLE_FORMS, clean)
    now = _now()
    source = _own_source(db, principal.tenant_id, clean)
    if source is not None:
        source = source_service.locked_source(db, source.id)  # it may have changed while Google answered
    before = source.status if source is not None else None
    if source is None:
        source = LcSource(
            tenant_id=principal.tenant_id,
            platform=PLATFORM_GOOGLE_FORMS,
            mode="auto",
            account_ref=clean,
            created_by=session.user_id,
        )
        db.add(source)
    source.status = SOURCE_LIVE  # no test lead: the form was just read
    source.name = source.account_name = form.title
    source.account_email = login.get("email")
    source.credentials_encrypted = encrypt_secret(
        {"googleRefreshToken": login["refreshToken"], "dev": dev, "clientId": app.client_id}
    )
    config = dict(source.config_json or {})
    config.pop(source_service.LAST_ROUTING_KEY, None)
    config.pop(source_service.LEFT_ROUTING_AT_KEY, None)
    config["formsMode"] = source_service.FORMS_PICK
    config["formIds"] = [clean]
    if before in (None, SOURCE_DISCONNECTED):
        # A new start: a disconnect stopped the reading on purpose.
        config[JOINED_AT_KEY] = now.isoformat()
        source.cursor_at = now
    source.config_json = config
    db.flush()
    action = source_service.ACTION_CONNECTED if before is None else source_service.ACTION_RECONNECTED
    source_service.record_event(db, source, action, principal.actor, before, SOURCE_LIVE)
    delivery_ids = source_service.emit_source_updated(db, source, action)
    session.source_id = source.id
    # From here only the source holds the sign-in, so a disconnect ends it.
    session.google_forms_encrypted = session.google_forms_expires_at = None
    db.commit()
    delivery_service.enqueue(delivery_ids)
    if before == SOURCE_NEEDS_RECONNECT:
        backfill_service.enqueue_backfill(source.id)  # answers sent meanwhile
    db.refresh(source)
    return source


# ── the stored sign-in ──────────────────────────────────────────────────────

class _Access(NamedTuple):
    token: str
    dev: bool

    def __repr__(self) -> str:
        return f"_Access(dev={self.dev})"


def _access(source: LcSource, api: GoogleFormsClient) -> _Access:
    try:
        creds = decrypt_secret(source.credentials_encrypted or "")
    except Exception:  # noqa: BLE001 - none, or undecryptable
        creds = {}
    dev = bool(creds.get("dev"))
    # A simulated sign-in never answers once Google is really used, and a real
    # one is never answered with sample data.
    if not creds.get("googleRefreshToken") or dev != api.app.simulated:
        raise GoogleError("token_invalid", RECONNECT)
    if dev:
        return _Access("dev", dev)
    other_client = creds.get("clientId", api.app.client_id) != api.app.client_id
    return _Access(api.refresh(creds["googleRefreshToken"], other_client=other_client), dev)


def form_questions(db: Session, source: LcSource, form_id: str) -> Dict[str, Any]:
    """The form's live questions (``GET .../forms/{formId}/questions``)."""
    if form_id != source.account_ref:
        raise SourceError(404, "form_not_found", "This source has no such form.")
    app = google_forms_app.load(db)
    if app is None:
        raise SourceError(409, "channel_unavailable", "Google Forms is not available right now.")
    api, used = GoogleFormsClient(app), source.credentials_encrypted
    try:
        access = _access(source, api)
        form = api.form(access.token, form_id, dev=access.dev)
    except GoogleError as exc:
        if exc.code == "unreachable":
            raise SourceError(502, "google_unreachable", "Google could not be reached. Try again.") from None
        source_service.mark_needs_reconnect(db, source.id, credentials=used)
        raise SourceError(400, "token_invalid" if exc.code == "token_invalid" else "google_refused", exc.message) from None
    return {"formId": form_id, "formName": form.title, "data": form.questions}


# ── one run ─────────────────────────────────────────────────────────────────

class _Stop(Exception):
    """The source left routing while the run went on."""


def _joined_at(source: LcSource) -> datetime:
    at = _parse_at((source.config_json or {}).get(JOINED_AT_KEY))
    return at or backfill_service._aware(source.created_at) or _now()


def _note_form(db: Session, source_id: str, form: FormRead) -> Dict[str, str]:
    """Keep the form's title and its questions' words; set or clear
    ``problem``. Returns ``{question id: words}`` in form order."""
    live = {q["key"]: q["label"] for q in form.questions}
    source = source_service.locked_source(db, source_id)
    if source is None or source.status not in SOURCE_ROUTING_STATES:
        db.rollback()
        raise _Stop()
    config = dict(source.config_json or {})
    known = config.get(QUESTION_LABELS_KEY) or {}
    labels = {**live, **{k: v for k, v in known.items() if k not in live}}
    labels = dict(list(labels.items())[:MAX_QUESTION_LABELS])
    if labels != known:
        config[QUESTION_LABELS_KEY] = labels
        source.config_json = config  # fresh dict: in-place JSON edits are not tracked
    if source.account_name != form.title:
        source.name = source.account_name = form.title
    delivery_ids = source_service.set_question_problem(
        db, source, [k for k in source_service.mapped_questions(source) if k not in live]
    )
    db.commit()
    delivery_service.enqueue(delivery_ids)
    return labels


def _lead_id(response: Dict[str, Any]) -> Optional[str]:
    value = response.get("responseId")
    if not isinstance(value, str) or not value:
        return None
    return value if len(value) <= MAX_LEAD_ID else hashlib.sha256(value.encode("utf-8")).hexdigest()


def _held(db: Session, source_id: str, lead_ids: List[str]) -> Set[str]:
    if not lead_ids:
        return set()
    return {
        held
        for (held,) in db.query(LcLead.platform_lead_id).filter(
            LcLead.source_id == source_id, LcLead.platform_lead_id.in_(lead_ids)
        )
    }


def _store(
    db: Session, source_id: str, form: FormRead, response: Dict[str, Any], lead_id: str, labels: Dict[str, str], *, old: bool
) -> int:
    source = source_service.locked_source(db, source_id)
    if source is None or source.status not in SOURCE_ROUTING_STATES:
        db.rollback()
        raise _Stop()
    form_id = source.account_ref or ""
    return len(
        leadgen_service.store_for_sources(
            db,
            [source],
            platform=PLATFORM_GOOGLE_FORMS,
            platform_lead_id=lead_id,
            page_id=None,
            form_id=form_id,
            form_name=form.title,
            answers=google_forms.answers_from_response(response, labels),
            raw=response,
            platform_created_at=google_forms.parse_time(response.get("createTime")),
            attribution={
                "pageId": None, "formId": form_id, "adId": None, "adsetId": None, "campaignId": None, "isOrganic": None,
            },
            is_test=False,
            received_at=_now(),
            is_backfill=old,
        )
    )


class _Read(NamedTuple):
    leads: int
    complete: bool
    skipped: int = 0

    @property
    def note(self) -> Optional[str]:
        if not self.complete:
            return MORE_WAITING
        return NOT_STORED if self.skipped else None


def _read_answers(
    db: Session, api: GoogleFormsClient, access: _Access, source_id: str, form: FormRead, labels: Dict[str, str],
    *, old: bool,
) -> _Read:
    """Store every answer on this side of the connect time that is not held
    yet. An answer edited later keeps its id and its first time, so it is
    never stored again."""
    source = db.get(LcSource, source_id)
    if source is None:
        raise _Stop()
    joined, form_id = _joined_at(source), source.account_ref or ""
    cursor = backfill_service._aware(source.cursor_at) or joined
    since = None if old else max(cursor - OVERLAP, joined)
    db.rollback()  # no transaction held open while Google answers
    deadline = time.monotonic() + RUN_BUDGET_SECONDS
    leads = skipped = 0
    for page in api.response_pages(access.token, form_id, since=since, dev=access.dev):
        wanted: Dict[str, Dict[str, Any]] = {}
        for response in page:
            lead_id = _lead_id(response)
            made = google_forms.parse_time(response.get("createTime"))
            if lead_id and (made is not None and made < joined) == old:
                wanted[lead_id] = response
        held = _held(db, source_id, list(wanted))
        # rule-ok: BD3 each answer is its own transaction: a refused one never holds up the rest
        for lead_id, response in wanted.items():
            if lead_id in held:
                continue
            if time.monotonic() >= deadline:
                return _Read(leads, False, skipped)
            try:
                leads += _store(db, source_id, form, response, lead_id, labels, old=old)
            except (DataError, UnicodeError):
                # This answer can never be stored. Anybody can send one, so it
                # may not hold up the answers after it.
                db.rollback()
                skipped += 1
                logger.error("google forms answer %s of source %s was refused by the database", lead_id, source_id)
        db.rollback()
    return _Read(leads, True, skipped)


def _client_for(db: Session, source_id: str) -> Optional[GoogleFormsClient]:
    """The client for a run, or None when this source is not to be read now."""
    app = google_forms_app.load(db)
    source = db.get(LcSource, source_id)
    usable = (
        source is not None
        and source.platform == PLATFORM_GOOGLE_FORMS
        and source.status in SOURCE_ROUTING_STATES
        and leadgen_service._active(db, source.tenant_id)
    )
    return GoogleFormsClient(app) if app is not None and usable else None


def _open_form(db: Session, api: GoogleFormsClient, source_id: str) -> tuple:
    source = db.get(LcSource, source_id)
    if source is None:
        raise _Stop()
    access = _access(source, api)
    form = api.form(access.token, source.account_ref or "", dev=access.dev)
    return access, form, _note_form(db, source_id, form)


def read_source(db: Session, source_id: str) -> int:
    """One run: the answers sent since the cursor. Returns the new leads."""
    api = _client_for(db, source_id)
    if api is None:
        return 0
    started = _now()
    if not backfill_service._claim(db, source_id, started):
        return 0  # a run is already in flight
    used = _stored_sign_in(db, source_id)
    try:
        access, form, labels = _open_form(db, api, source_id)
        read = _read_answers(db, api, access, source_id, form, labels, old=False)
    except _Stop:
        backfill_service._finish(db, source_id, error=None)
        return 0
    except GoogleError as exc:
        backfill_service._finish(db, source_id, error=_refused(db, source_id, exc, used))
        return 0
    except Exception:
        db.rollback()
        backfill_service._finish(db, source_id, error="The last read failed. It runs again in 5 minutes.")
        raise
    backfill_service._finish(
        db, source_id, error=read.note, cursor=started if read.complete else None
    )
    return read.leads


def _stored_sign_in(db: Session, source_id: str) -> Optional[str]:
    """The encrypted sign-in a run starts with, to tell it from a newer one."""
    return db.query(LcSource.credentials_encrypted).filter(LcSource.id == source_id).scalar()


def _refused(db: Session, source_id: str, exc: GoogleError, used: Optional[str]) -> Optional[str]:
    """Act on Google's refusal; returns the plain words for the source, or
    None when it was reconnected since: the refusal is about the old sign-in."""
    db.rollback()
    logger.info("google forms read of source %s refused (%s)", source_id, exc.code)
    if exc.code in ("token_invalid", "refused"):
        if _stored_sign_in(db, source_id) != used:
            return None
        source_service.mark_needs_reconnect(db, source_id, credentials=used)
    return RECONNECT if exc.code == "token_invalid" else exc.message


# ── answers from before the connect time ────────────────────────────────────

def request_import(db: Session, tenant_id: str, source_id: str) -> str:
    """Ask for every older answer of one source of THIS tenant."""
    source = source_service.get_source(db, tenant_id, source_id)
    if source.platform != PLATFORM_GOOGLE_FORMS:
        raise SourceError(409, "not_supported", "Only a Google Forms source can import old answers.")
    if google_forms_app.load(db) is None:
        raise SourceError(409, "channel_unavailable", "Google Forms is not available right now.")
    if source.status not in SOURCE_ROUTING_STATES:
        raise SourceError(409, "source_not_connected", "This source is not receiving leads. Reconnect the form.")
    asked = (
        db.query(LcSource)
        .filter(LcSource.id == source.id, LcSource.tenant_id == tenant_id, LcSource.import_requested_at.is_(None))
        .update({"import_requested_at": _now(), "import_started_at": None}, synchronize_session=False)
    )
    db.commit()
    if asked != 1:
        raise SourceError(
            429, "backfill_cooldown", "Old answers are being imported already. Try again when that is done.", retry_after=60
        )
    enqueue_import(source_id)
    return source_id


def enqueue_import(source_id: str) -> None:
    """Never raises: the 5-minute tick picks up an import left open."""
    try:
        from app.workflow_engine.worker import lead_capture_import_existing

        lead_capture_import_existing.delay(source_id)
    except Exception:  # noqa: BLE001
        logger.exception("import enqueue failed for %s", source_id)


def _claimable(now: datetime):
    return or_(LcSource.import_started_at.is_(None), LcSource.import_started_at < now - STALE_CLAIM)


def _end_import(db: Session, source_id: str, *, done: bool, error: Optional[str] = None) -> None:
    """Release the claim; an import not done stays open for the next tick."""
    db.rollback()
    values: Dict[str, Any] = {"import_started_at": None}
    if error:
        values["backfill_last_error"] = error[: backfill_service.ERROR_CAP]
    if done:
        values["import_requested_at"] = None
    db.query(LcSource).filter(LcSource.id == source_id).update(values, synchronize_session=False)
    db.commit()


def import_existing(db: Session, source_id: str) -> int:
    """One pass of an open import. Out of time or refused for now, it stays
    open and continues; what is stored already is skipped."""
    api = _client_for(db, source_id)
    if api is None:
        return 0
    now = _now()
    claimed = (
        db.query(LcSource)
        .filter(LcSource.id == source_id, LcSource.import_requested_at.isnot(None), _claimable(now))
        .update({"import_started_at": now}, synchronize_session=False)
    )
    db.commit()
    if claimed != 1:
        return 0
    used = _stored_sign_in(db, source_id)
    try:
        access, form, labels = _open_form(db, api, source_id)
        read = _read_answers(db, api, access, source_id, form, labels, old=True)
    except _Stop:
        _end_import(db, source_id, done=False)
        return 0
    except GoogleError as exc:
        _end_import(db, source_id, done=False, error=_refused(db, source_id, exc, used))
        return 0
    except Exception:
        _end_import(db, source_id, done=False)
        raise
    _end_import(db, source_id, done=read.complete, error=read.note if read.complete else None)
    if not read.complete:
        enqueue_import(source_id)
    return read.leads


# ── the tick ────────────────────────────────────────────────────────────────

def run_due(db: Session) -> int:
    """Every 5 minutes: one task per ``LIVE`` source of every tenant, so a
    slow or failing form holds nobody else up, plus any import left open."""
    _forget_old_sign_ins(db)
    if google_forms_app.load(db) is None:
        return 0
    live = db.query(LcSource.id).filter(LcSource.platform == PLATFORM_GOOGLE_FORMS, LcSource.status == SOURCE_LIVE)
    ids = [sid for (sid,) in live.order_by(LcSource.created_at.asc(), LcSource.id.asc())]
    imports = [sid for (sid,) in live.filter(LcSource.import_requested_at.isnot(None), _claimable(_now()))]
    db.rollback()
    for source_id in ids:
        backfill_service.enqueue_backfill(source_id)
    for source_id in imports:
        enqueue_import(source_id)
    return len(ids)


# ── the Scheduled tasks list ────────────────────────────────────────────────

def scheduled_task(db: Session, tenant_id: str) -> Optional[schemas.ScheduledTask]:
    """The reading of this company's forms as one task; None while Google
    Forms is off and the company has no form."""
    on = google_forms_app.load(db) is not None
    forms = (
        db.query(LcSource.name, LcSource.status, LcSource.backfill_last_run_at, LcSource.backfill_last_error)
        .filter(
            LcSource.tenant_id == tenant_id,
            LcSource.platform == PLATFORM_GOOGLE_FORMS,
            LcSource.status != SOURCE_DISCONNECTED,
        )
        .order_by(LcSource.created_at.asc(), LcSource.id.asc())
        .all()
    )
    if not on and not forms:
        return None
    runs = [at for at in (backfill_service._aware(f.backfill_last_run_at) for f in forms) if at]
    errors = [f"{f.name}: {f.backfill_last_error}" for f in forms if f.backfill_last_error]
    return schemas.ScheduledTask(
        key=JOB,
        name="New answers from Google Forms",
        schedule=SCHEDULE if on else "Off",
        lastRunAt=max(runs, default=None),
        lastError=" ".join(errors[:3]) or None,
        canRun=on and any(f.status == SOURCE_LIVE for f in forms),
    )


def run_now(db: Session, tenant_id: str) -> None:
    """Hand this company's live forms to the worker, each as the tick does. A
    form that is being read, or was within the last minute, is left out."""
    if google_forms_app.load(db) is None:
        raise SourceError(409, "channel_unavailable", "Google Forms is not available right now.")
    live = (
        db.query(LcSource.id, LcSource.backfill_started_at, LcSource.backfill_last_run_at)
        .filter(
            LcSource.tenant_id == tenant_id, LcSource.platform == PLATFORM_GOOGLE_FORMS, LcSource.status == SOURCE_LIVE
        )
        .order_by(LcSource.created_at.asc(), LcSource.id.asc())
        .all()
    )
    db.rollback()  # no read transaction held open while the worker runs
    if not live:
        raise SourceError(409, "source_not_connected", "No Google Form is connected.")
    now, wait = _now(), backfill_service.RUN_NOW_COOLDOWN_SECONDS

    def older(at: Optional[datetime], age: timedelta) -> bool:
        at = backfill_service._aware(at)
        return at is None or now - at >= age

    ready = [sid for sid, started, last in live if older(started, STALE_CLAIM) and older(last, timedelta(seconds=wait))]
    if not ready:
        raise SourceError(429, "backfill_cooldown", "The forms were just read. Try again in a minute.", retry_after=wait)
    for source_id in ready:
        backfill_service.enqueue_backfill(source_id)
