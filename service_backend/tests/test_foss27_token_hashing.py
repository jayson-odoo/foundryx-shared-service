"""FOSS-27 exploit tests (REG5-R20 Shared Service pen-test fix plan).

General cause: bearer secrets stored and trusted without hashing, expiry or a
maximum age. Each test performs the attack:

(a) a database dump of every link-token table holds no usable token: the stored
    values never contain the URL token, and replaying a stored value fails;
(b) a link issued before the migration (plaintext + backfilled hash) still
    works, once where it is single-use;
(c) used, expired and revoked tokens still fail;
(d) an externally signed embed assertion without ``exp`` is refused, one with
    ``exp`` still passes;
(e) an impersonation session older than the cap ends and the request runs as
    the admin.

Every value here is a fake, stable test value.
"""
import hashlib
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
import jwt
from sqlalchemy import select

from app.config import settings
from app.models import DEFAULT_TENANT_ID
from app.models.email_change_request import EmailChangeRequest
from app.models.email_outbox import EmailOutbox
from app.models.invite_token import InviteToken
from app.models.user import User
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD
from tests.link_mail import token_from_mail

STRONG_PASSWORD = "NewPass1!"


def _sha(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _dump(db, model) -> list:
    """Every stored string value of every row: what a leaked backup holds."""
    table = model.__table__
    out = []
    for row in db.execute(select(table)).mappings():
        out.extend(str(v) for v in row.values() if isinstance(v, str))
    return out


def _assert_not_in_dump(db, model, raw: str) -> None:
    for value in _dump(db, model):
        assert raw not in value, f"{model.__tablename__} stores the link token in plaintext"


def _login(client, email=ACTIVE_EMAIL, password=ACTIVE_PASSWORD) -> str:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ── (a)-(c) password reset / invite (invite_tokens) ──────────────────────────


def test_reset_token_is_not_stored_and_stored_value_does_not_redeem(client, session_factory):
    client.post("/auth/forgot-password", json={"email": ACTIVE_EMAIL})
    db = session_factory()
    try:
        raw = token_from_mail(db, ACTIVE_EMAIL, "auth.password_reset", "/change-password")
        _assert_not_in_dump(db, InviteToken, raw)
        _assert_not_in_dump(db, EmailOutbox, raw)  # nor the stored mail
        stored = [v for v in _dump(db, InviteToken) if len(v) >= 32]
    finally:
        db.close()

    # Replaying anything a dump holds fails.
    for value in stored:
        res = client.post("/auth/set-password", json={"token": value, "password": STRONG_PASSWORD})
        assert res.status_code == 400
    # The emailed link still works, once.
    assert client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD}).status_code == 200
    assert client.post("/auth/set-password", json={"token": raw, "password": "Another1!"}).status_code == 400


def test_reset_link_issued_before_migration_still_works_once(client, session_factory):
    raw = "legacy-reset-token-0000000000000000000000000"
    db = session_factory()
    try:
        user = db.query(User).filter(User.email == ACTIVE_EMAIL).first()
        # Exactly what the migration leaves behind: plaintext + backfilled hash.
        db.execute(
            InviteToken.__table__.insert().values(
                id="legacy-reset-1",
                token=raw,
                token_hash=_sha(raw),
                user_id=user.id,
                tenant_id=DEFAULT_TENANT_ID,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
        )
        db.commit()
    finally:
        db.close()
    assert client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD}).status_code == 200
    assert client.post("/auth/set-password", json={"token": raw, "password": "Another1!"}).status_code == 400


def test_expired_reset_token_still_fails(client, session_factory):
    client.post("/auth/forgot-password", json={"email": ACTIVE_EMAIL})
    db = session_factory()
    try:
        raw = token_from_mail(db, ACTIVE_EMAIL, "auth.password_reset", "/change-password")
        row = db.query(InviteToken).order_by(InviteToken.created_at.desc()).first()
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    finally:
        db.close()
    assert client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD}).status_code == 400


# ── (a) email change (email_change_requests old/new) ─────────────────────────

NEW_EMAIL = "foss27-new@example.com"


def test_email_change_tokens_are_not_stored(client, session_factory):
    token = _login(client)
    res = client.post(
        "/me/change-email",
        headers=_auth(token),
        json={"newEmail": NEW_EMAIL, "password": ACTIVE_PASSWORD},
    )
    assert res.status_code in (200, 201, 202), res.text
    db = session_factory()
    try:
        old_raw = token_from_mail(db, ACTIVE_EMAIL, "account.email_change_approve", "/approve-email-change")
        _assert_not_in_dump(db, EmailChangeRequest, old_raw)
        _assert_not_in_dump(db, EmailOutbox, old_raw)
        stored = [v for v in _dump(db, EmailChangeRequest) if len(v) >= 32]
    finally:
        db.close()
    for value in stored:
        assert client.post("/auth/approve-email-change", json={"token": value}).status_code == 400

    assert client.post("/auth/approve-email-change", json={"token": old_raw}).status_code == 200
    db = session_factory()
    try:
        new_raw = token_from_mail(db, NEW_EMAIL, "account.email_change_verify", "/verify-email-change")
        _assert_not_in_dump(db, EmailChangeRequest, new_raw)
        _assert_not_in_dump(db, EmailOutbox, new_raw)
        _assert_not_in_dump(db, EmailChangeRequest, old_raw)
    finally:
        db.close()
    # Used old token fails; the new one works once.
    assert client.post("/auth/approve-email-change", json={"token": old_raw}).status_code == 400
    assert client.post("/auth/verify-email-change", json={"token": new_raw}).status_code == 200
    assert client.post("/auth/verify-email-change", json={"token": new_raw}).status_code == 400


# ── (a)-(c) document share link (file_shares) ────────────────────────────────


def _make_folder(client, headers) -> str:
    assert client.put("/documents/settings", json={"publicSharing": "view"}, headers=headers).status_code == 200
    res = client.post("/documents/folders", headers=headers, json={"name": f"foss27-{time.time_ns()}"})
    assert res.status_code in (200, 201), res.text
    return res.json()["id"]


def test_document_share_token_is_not_stored(client, session_factory):
    from app.models.document import FileShare

    headers = _auth(_login(client))
    folder_id = _make_folder(client, headers)
    share = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
    assert share.status_code in (200, 201), share.text
    body = share.json()
    raw = body["token"]
    client.patch(f"/documents/shares/{body['id']}", headers=headers, json={"generalAccess": "public", "capability": "view"})

    db = session_factory()
    try:
        _assert_not_in_dump(db, FileShare, raw)
        stored = [v for v in _dump(db, FileShare) if len(v) >= 32]
    finally:
        db.close()
    for value in stored:
        assert client.get(f"/public/documents/{value}").status_code == 404
    # The link still opens and is shown again unchanged.
    assert client.get(f"/public/documents/{raw}").json()["state"] == "open"
    again = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
    assert again.json()["token"] == raw
    assert again.json()["url"].endswith(f"/public/documents/{raw}")


def test_document_share_link_issued_before_migration_still_works(client, session_factory):
    from app.models.document import FileShare

    headers = _auth(_login(client))
    folder_id = _make_folder(client, headers)
    share = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id}).json()
    client.patch(f"/documents/shares/{share['id']}", headers=headers, json={"generalAccess": "public", "capability": "view"})

    legacy = "legacy-share-token-00000000000000000000000000"
    db = session_factory()
    try:
        db.execute(
            FileShare.__table__.update()
            .where(FileShare.__table__.c.id == share["id"])
            .values(token=legacy, token_hash=_sha(legacy), token_enc=None)
        )
        db.commit()
    finally:
        db.close()
    assert client.get(f"/public/documents/{legacy}").json()["state"] == "open"
    shown = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id}).json()
    assert shown["token"] == legacy


# ── (a)-(c) feedback links (app_ideation) ────────────────────────────────────


@pytest.fixture
def ideation_db(ideation_session_factory):
    db = ideation_session_factory()
    try:
        yield db
    finally:
        db.close()


def _contact(db) -> str:
    from modules.omnichannel.models import Contact, Workspace

    ws = (
        db.query(Workspace)
        .filter(Workspace.tenant_id == DEFAULT_TENANT_ID, Workspace.is_default.is_(True))
        .first()
    )
    c = Contact(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws.id, first_name="Fake", phone="+60100000027")
    db.add(c)
    db.commit()
    return c.id


def _idea(db) -> "object":
    from modules.ideation.models import Idea, Product
    from modules.ideation.services.statuses import idea_status_id

    product = Product(tenant_id=DEFAULT_TENANT_ID, name=f"FOSS27 {time.time_ns()}", kind="software")
    db.add(product)
    db.flush()
    idea = Idea(
        tenant_id=DEFAULT_TENANT_ID,
        product_id=product.id,
        status_id=idea_status_id(db, "captured"),
        intake_definition_key="ideation",
        problem="Fake problem",
        raw_text="Fake problem",
        source="whatsapp",
    )
    db.add(idea)
    db.commit()
    return idea


def test_feedback_board_link_is_not_stored(ideation_db):
    from modules.ideation.models import IdeaContactLink
    from modules.ideation.services.feedback_links import (
        cancel_links_for_contact,
        get_or_create_link,
        resolve_link,
    )

    db = ideation_db
    cid = _contact(db)
    row = get_or_create_link(db, DEFAULT_TENANT_ID, cid)
    db.commit()
    raw = row.token
    db.expire_all()

    _assert_not_in_dump(db, IdeaContactLink, raw)
    for value in _dump(db, IdeaContactLink):
        if len(value) >= 32:
            assert resolve_link(db, value) is None
    assert resolve_link(db, raw) is not None
    # The live link is re-sent unchanged.
    assert get_or_create_link(db, DEFAULT_TENANT_ID, cid).token == raw
    # Revoked still fails.
    cancel_links_for_contact(db, DEFAULT_TENANT_ID, cid)
    db.commit()
    assert resolve_link(db, raw) is None


def test_feedback_board_link_issued_before_migration_still_works(ideation_db):
    from modules.ideation.models import IdeaContactLink
    from modules.ideation.services.feedback_links import resolve_link

    db = ideation_db
    cid = _contact(db)
    legacy = "legacy-board-token-000000000000000000000000000"
    db.execute(
        IdeaContactLink.__table__.insert().values(
            id="legacy-link-1", tenant_id=DEFAULT_TENANT_ID, contact_id=cid, token=legacy, token_hash=_sha(legacy)
        )
    )
    db.commit()
    assert resolve_link(db, legacy) is not None


def test_feedback_share_link_is_not_stored(ideation_db):
    from modules.ideation.models import IdeaShareLink
    from modules.ideation.services.share_links import get_or_create_share_link as get_or_create, resolve_share, stop_sharing

    db = ideation_db
    idea = _idea(db)
    row = get_or_create(db, idea)
    db.commit()
    raw = row.token
    db.expire_all()

    _assert_not_in_dump(db, IdeaShareLink, raw)
    for value in _dump(db, IdeaShareLink):
        if len(value) >= 32:
            assert resolve_share(db, value) is None
    assert resolve_share(db, raw) is not None
    assert get_or_create(db, idea).token == raw
    stop_sharing(db, DEFAULT_TENANT_ID, idea.id)
    db.commit()
    assert resolve_share(db, raw) is None


def test_feedback_status_link_is_not_stored(ideation_db):
    from modules.ideation.models import Idea
    from modules.ideation.services.numbering import mint_idea_identity
    from modules.ideation.services.public_status import PublicIdeaStatusService
    from modules.ideation.services.sinks import mint_idea_link

    db = ideation_db
    idea = _idea(db)
    mint_idea_identity(db, idea)
    db.commit()
    raw = idea.status_token
    link = mint_idea_link(db, idea)
    assert link.endswith(raw)
    db.expire_all()

    _assert_not_in_dump(db, Idea, raw)
    svc = PublicIdeaStatusService(db)
    for value in _dump(db, Idea):
        if 16 <= len(value) <= 64 and re.fullmatch(r"[A-Za-z0-9_\-]+", value):
            assert svc._load(value) is None
    assert svc._load(raw) is not None
    # The link is rebuilt unchanged from the stored copy.
    fresh = db.query(Idea).filter(Idea.id == idea.id).first()
    assert mint_idea_link(db, fresh) == link


def test_feedback_status_link_issued_before_migration_still_works(ideation_db):
    from modules.ideation.models import Idea
    from modules.ideation.services.public_status import PublicIdeaStatusService

    db = ideation_db
    idea = _idea(db)
    legacy = "legacy-status-token-0000000000"
    db.execute(
        Idea.__table__.update()
        .where(Idea.__table__.c.id == idea.id)
        .values(idea_number="IDEA-9027", status_token=legacy, status_token_hash=_sha(legacy))
    )
    db.commit()
    assert PublicIdeaStatusService(db)._load(legacy) is not None


# ── (d) embed assertions must carry exp ──────────────────────────────────────


def _strip_exp(token: str, secret: str) -> str:
    claims = jwt.decode(token, options={"verify_signature": False})
    claims.pop("exp", None)
    return jwt.encode(claims, secret, algorithm=jwt.get_unverified_header(token)["alg"])


def test_ideation_embed_assertion_without_exp_is_refused(ideation_session_factory):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app
    from tests import test_ideation_embed as ie

    def override_get_db():
        db = ideation_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            ie._seed_connection(ideation_session_factory)
            no_exp = _strip_exp(ie._assertion(), ie.SIGNING_SECRET)
            res = ie._session(client, assertion=no_exp)
            assert res.status_code == 401, res.text
            assert "exp" in res.text
            assert ie._session(client).status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_omnichannel_embed_assertion_without_exp_is_refused(client, session_factory):
    from tests import test_omnichannel_embed as oe

    cid = oe._make_connection(session_factory)
    wid = oe._workspace_id(session_factory)
    no_exp = _strip_exp(oe._assertion(iss=cid, workspace_id=wid), oe.SECRET_A)
    res = oe._exchange(client, no_exp)
    assert res.status_code == 401, res.text
    assert res.json()["error"]["code"] == "invalid_assertion"
    assert "exp" in res.json()["error"]["message"]
    assert oe._exchange(client, oe._assertion(iss=cid, workspace_id=wid)).status_code == 200


def test_ideation_embed_assertion_exp_more_than_15_minutes_ahead_is_refused(ideation_session_factory):
    from fastapi.testclient import TestClient

    from app.database import get_db
    from app.main import app
    from tests import test_ideation_embed as ie

    def override_get_db():
        db = ideation_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            ie._seed_connection(ideation_session_factory)
            now = int(time.time())
            res = ie._session(client, assertion=ie._assertion(iat=now, exp=now + 3600))
            assert res.status_code == 401, res.text
            assert "15 minutes" in res.text
            # The documented lifetime (15 min) passes, with clock skew.
            assert ie._session(client, assertion=ie._assertion(iat=now, exp=now + 900 + 30)).status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_omnichannel_embed_assertion_exp_more_than_15_minutes_ahead_is_refused(client, session_factory):
    from tests import test_omnichannel_embed as oe

    cid = oe._make_connection(session_factory)
    wid = oe._workspace_id(session_factory)
    now = int(time.time())
    res = oe._exchange(client, oe._assertion(iss=cid, workspace_id=wid, iat=now, exp=now + 3600))
    assert res.status_code == 401, res.text
    assert res.json()["error"]["code"] == "invalid_assertion"
    assert "15 minutes" in res.json()["error"]["message"]
    ok = oe._exchange(client, oe._assertion(iss=cid, workspace_id=wid, iat=now, exp=now + 900 + 30))
    assert ok.status_code == 200, ok.text


# ── migrations fail fast on a held lock ──────────────────────────────────────


class _RecordingBind:
    """A Postgres-shaped bind that records every statement (no database)."""

    class dialect:  # noqa: N801 - mimics ``bind.dialect.name``
        name = "postgresql"

    def __init__(self):
        self.sql = []

    def exec_driver_sql(self, sql, *args, **kwargs):
        self.sql.append(str(sql))

    def execute(self, stmt, *args, **kwargs):
        self.sql.append(str(stmt))
        return []


@pytest.mark.parametrize(
    "path",
    [
        "alembic/versions/foss27_link_token_hash.py",
        "alembic/versions/foss27_outbox_link_mask.py",
        "modules/ideation/alembic/versions/0027_ideation_link_token_hash.py",
    ],
)
def test_foss27_migration_sets_lock_timeout_before_any_lock(path, monkeypatch):
    """ADD COLUMN takes ACCESS EXCLUSIVE until the migration commits: the
    upgrade must give up after a short wait instead of queueing every request
    behind a lock held by a long transaction."""
    import importlib.util
    import pathlib
    from types import SimpleNamespace

    full = pathlib.Path(__file__).resolve().parents[1] / path
    spec = importlib.util.spec_from_file_location(f"foss27_mig_{full.stem}", full)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bind = _RecordingBind()
    monkeypatch.setattr(mod, "op", SimpleNamespace(get_bind=lambda: bind))
    mod.upgrade()
    assert bind.sql, "upgrade ran no statement"
    assert bind.sql[0].strip().upper().startswith("SET LOCAL LOCK_TIMEOUT"), bind.sql[0]
    assert "5s" in bind.sql[0]


# ── (e) impersonation maximum age ────────────────────────────────────────────


def test_impersonation_older_than_cap_ends_and_runs_as_admin(client, session_factory):
    from app.models.impersonation import ImpersonationSession
    from tests.test_impersonation import _make_user

    target = _make_user(session_factory, "foss27-t@foundryx.io", "pw12345678", perm_keys=["roles.read"])
    admin = _auth(_login(client))
    assert client.post("/impersonation/start", headers=admin, json={"targetUserId": target}).status_code in (200, 201)
    hdr = {**admin, "X-Impersonate-User-Id": target}
    # Inside the cap: runs as the target (no users.read).
    assert client.get("/users", headers=hdr).status_code == 403

    db = session_factory()
    try:
        row = db.query(ImpersonationSession).filter(ImpersonationSession.ended_at.is_(None)).first()
        row.started_at = datetime.now(timezone.utc) - timedelta(
            minutes=settings.impersonation_max_age_minutes + 1
        )
        db.commit()
    finally:
        db.close()

    # Past the cap: the admin is signed back to themselves, not signed out.
    res = client.get("/users", headers=hdr)
    assert res.status_code == 200
    me = client.get("/auth/me", headers=hdr).json()
    assert me["email"] == ACTIVE_EMAIL
    db = session_factory()
    try:
        assert db.query(ImpersonationSession).filter(ImpersonationSession.ended_at.is_(None)).count() == 0
    finally:
        db.close()
    assert client.get("/impersonation/current", headers=admin).json() is None


# ── crew review additions ────────────────────────────────────────────────────


def test_reset_token_never_in_logs_or_responses(client, session_factory, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    forgot = client.post("/auth/forgot-password", json={"email": ACTIVE_EMAIL})
    db = session_factory()
    try:
        raw = token_from_mail(db, ACTIVE_EMAIL, "auth.password_reset", "/change-password")
    finally:
        db.close()
    weak = client.post("/auth/set-password", json={"token": raw, "password": "short"})
    ok = client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD})
    used = client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD})
    assert ok.status_code == 200 and used.status_code == 400
    for res in (forgot, weak, ok, used):
        assert raw not in res.text
    assert raw not in caplog.text
    assert _sha(raw) not in caplog.text


def test_email_change_token_never_in_logs_or_responses(client, session_factory, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    token = _login(client)
    req = client.post(
        "/me/change-email", headers=_auth(token), json={"newEmail": NEW_EMAIL, "password": ACTIVE_PASSWORD}
    )
    pending = client.get("/me/change-email", headers=_auth(token))
    db = session_factory()
    try:
        raw = token_from_mail(db, ACTIVE_EMAIL, "account.email_change_approve", "/approve-email-change")
    finally:
        db.close()
    ok = client.post("/auth/approve-email-change", json={"token": raw})
    again = client.post("/auth/approve-email-change", json={"token": raw})
    for res in (req, pending, ok, again):
        assert raw not in res.text
    assert raw not in caplog.text


def test_unknown_share_token_is_not_echoed(client, caplog):
    import logging

    caplog.set_level(logging.DEBUG)
    probe = "probe-share-token-0000000000000000000000000000"
    res = client.get(f"/public/documents/{probe}")
    assert res.status_code == 404
    assert probe not in res.text


def test_public_edit_upload_audit_actor_is_not_the_token(client, session_factory):
    from app.workflow_engine.entity_events import register_event_subscriber, unregister_event_subscriber

    headers = _auth(_login(client))
    folder_id = _make_folder(client, headers)
    assert client.put("/documents/settings", json={"publicSharing": "edit"}, headers=headers).status_code == 200
    share = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id}).json()
    upd = client.patch(f"/documents/shares/{share['id']}", headers=headers, json={"generalAccess": "public", "capability": "edit"})
    assert upd.status_code == 200, upd.text
    events = []

    def _sub(db, event):
        events.append(event)

    register_event_subscriber(_sub)
    try:
        pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
        res = client.post(
            f"/public/documents/{share['token']}/upload", files={"file": ("a.pdf", pdf, "application/pdf")}
        )
        assert res.status_code == 204, res.text
    finally:
        unregister_event_subscriber(_sub)
    actors = [str((e.get("actor") or {}).get("id")) for e in events]
    assert f"share:{share['id']}" in actors
    assert not any(share["token"] in a for a in actors)


def test_lookup_is_by_hash_only(client, session_factory):
    """A row holding the plaintext but no hash (never backfilled) is NOT found:
    lookups never compare the plaintext column."""
    raw = "unhashed-plain-token-0000000000000000000000000"
    db = session_factory()
    try:
        user = db.query(User).filter(User.email == ACTIVE_EMAIL).first()
        db.execute(
            InviteToken.__table__.insert().values(
                id="unhashed-1",
                token=raw,
                token_hash=None,
                user_id=user.id,
                tenant_id=DEFAULT_TENANT_ID,
                expires_at=datetime.now(timezone.utc) + timedelta(minutes=30),
            )
        )
        db.commit()
    finally:
        db.close()
    assert client.post("/auth/set-password", json={"token": raw, "password": STRONG_PASSWORD}).status_code == 400


def test_missing_fernet_key_fails_closed_for_reshown_links(client, session_factory, monkeypatch):
    from app.models.document import FileShare

    headers = _auth(_login(client))
    folder_id = _make_folder(client, headers)
    monkeypatch.setattr(settings, "fernet_key", "")
    res = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
    assert res.status_code == 503
    assert "encryption key" in res.json()["detail"]
    db = session_factory()
    try:
        # Nothing written, and never a plaintext fallback.
        assert db.query(FileShare).filter(FileShare.target_id == folder_id).count() == 0
    finally:
        db.close()


def test_changed_fernet_key_cannot_show_link_and_never_falls_back(client, session_factory, monkeypatch):
    headers = _auth(_login(client))
    folder_id = _make_folder(client, headers)
    share = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
    assert share.status_code == 200
    raw = share.json()["token"]
    client.patch(f"/documents/shares/{share.json()['id']}", headers=headers, json={"generalAccess": "public", "capability": "view"})
    monkeypatch.setattr(settings, "fernet_key", "MTExMTExMTExMTExMTExMTExMTExMTExMTExMTExMTE=")
    shown = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
    assert shown.status_code == 503
    assert "key changed" in shown.json()["detail"]
    # The link itself (hash lookup) still opens for its holder.
    assert client.get(f"/public/documents/{raw}").json()["state"] == "open"


def test_one_unreadable_share_does_not_break_shared_with_me(client, session_factory, monkeypatch):
    from types import SimpleNamespace

    from app.models.document import FileShare
    from app.services.share_service import ShareService

    headers = _auth(_login(client))
    ids = []
    for _ in range(2):
        folder_id = _make_folder(client, headers)
        res = client.post("/documents/shares/ensure", headers=headers, json={"targetKind": "folder", "targetId": folder_id})
        assert res.status_code == 200
        ids.append((res.json()["id"], res.json()["token"]))
    db = session_factory()
    try:
        db.query(FileShare).filter(FileShare.id == ids[0][0]).update({"token_enc": "sealed-under-an-old-key"})
        db.commit()
        svc = ShareService(db)
        monkeypatch.setattr(svc, "_effective_capability", lambda share, user: "view")
        other = SimpleNamespace(id="someone-else", tenant_id=DEFAULT_TENANT_ID)
        items = svc.list_shared_with_me(DEFAULT_TENANT_ID, other)
    finally:
        db.close()
    assert [i.token for i in items] == [ids[1][1]]


# ── (a) the stored mail (email_outbox) holds no link token ──────────────────


def _smtp_connection(db):
    from app.models.connection import CONNECTION_STATUS_UNVERIFIED, Connection
    from app.secrets import encrypt_secret

    conn = Connection(
        tenant_id=DEFAULT_TENANT_ID,
        provider="smtp",
        type="email",
        name="SMTP foss27",
        config_json={"host": "smtp.example.test", "port": "587", "security": "starttls",
                     "username": "mailer@example.test", "fromEmail": "no-reply@example.test"},
        credentials_json=encrypt_secret({"password": "fake-foss27"}),
        status=CONNECTION_STATUS_UNVERIFIED,
    )
    db.add(conn)
    db.commit()
    return conn


def _due_now(db):
    from app.models.email_outbox import OUTBOX_PENDING

    for row in db.query(EmailOutbox).filter(EmailOutbox.status == OUTBOX_PENDING):
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db.commit()


RAW_MAIL_TOKEN = "foss27-mail-token-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


def test_queued_mail_keeps_token_sealed_and_sends_the_real_link(session_factory, monkeypatch):
    from app.integrations import get_provider
    from app.services.email_dispatcher import dispatch_pending
    from app.services.email_service import email_service

    db = session_factory()
    try:
        _smtp_connection(db)
        link = f"http://app.example.test/change-password?token={RAW_MAIL_TOKEN}"
        email_service.send_password_reset(db, "u@example.test", link, DEFAULT_TENANT_ID)
        row = db.query(EmailOutbox).one()
        assert row.status == "pending" and row.link_enc
        _assert_not_in_dump(db, EmailOutbox, RAW_MAIL_TOKEN)

        sent = []
        monkeypatch.setattr(get_provider("smtp"), "send", lambda c, cr, to, s, h, t, **k: sent.append((h, t)))
        _due_now(db)
        assert dispatch_pending(db) == 1
        # The recipient gets the working link ...
        assert link in sent[0][0] and link in sent[0][1]
        # ... and the stored copy keeps no way back to it.
        db.refresh(row)
        assert row.status == "sent" and row.link_enc is None
        _assert_not_in_dump(db, EmailOutbox, RAW_MAIL_TOKEN)
    finally:
        db.close()


def test_mail_queued_before_migration_is_masked_once_sent(session_factory, monkeypatch):
    from app.integrations import get_provider
    from app.services.email_dispatcher import dispatch_pending

    db = session_factory()
    try:
        _smtp_connection(db)
        body = f"<a href=\"http://app.example.test/change-password?token={RAW_MAIL_TOKEN}\">Reset</a>"
        db.add(EmailOutbox(
            tenant_id=DEFAULT_TENANT_ID, to_email="u@example.test", subject="Reset",
            html_body=body, text_body=body, template_key="auth.password_reset",
            status="pending", next_attempt_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        ))
        db.commit()
        sent = []
        monkeypatch.setattr(get_provider("smtp"), "send", lambda c, cr, to, s, h, t, **k: sent.append(h))
        assert dispatch_pending(db) == 1
        assert RAW_MAIL_TOKEN in sent[0]  # still delivered as written
        _assert_not_in_dump(db, EmailOutbox, RAW_MAIL_TOKEN)
    finally:
        db.close()


def test_queued_mail_with_unreadable_token_fails_and_is_never_sent(session_factory, monkeypatch):
    from app.integrations import get_provider
    from app.services.email_dispatcher import dispatch_pending
    from app.services.email_service import email_service

    db = session_factory()
    try:
        conn = _smtp_connection(db)
        email_service.send_password_reset(
            db, "u@example.test", f"http://app.example.test/change-password?token={RAW_MAIL_TOKEN}", DEFAULT_TENANT_ID
        )
        row = db.query(EmailOutbox).one()
        row.link_enc = "not-a-sealed-value"
        db.commit()
        sent = []
        monkeypatch.setattr(get_provider("smtp"), "send", lambda *a, **k: sent.append(a))
        _due_now(db)
        dispatch_pending(db)
        db.refresh(row)
        db.refresh(conn)
        assert sent == []
        assert row.status == "failed" and "key changed" in row.last_error
        assert conn.status != "ERROR"  # not a transport fault
    finally:
        db.close()


def test_queued_mail_without_fernet_key_is_refused_before_any_write(client, session_factory, monkeypatch):
    db = session_factory()
    try:
        _smtp_connection(db)
    finally:
        db.close()
    monkeypatch.setattr(settings, "fernet_key", "")
    res = client.post("/auth/forgot-password", json={"email": ACTIVE_EMAIL})
    assert res.status_code == 503
    assert "encryption key" in res.json()["detail"]
    db = session_factory()
    try:
        assert db.query(EmailOutbox).count() == 0  # never a plaintext body
    finally:
        db.close()


def test_housekeeping_hides_tokens_in_settled_mail_written_by_old_code(session_factory):
    """Mail written with a raw token (before this release, or by the old colour
    during blue/green): sent rows are masked, retryable rows keep it sealed."""
    from app.link_tokens import unseal
    from app.services.email_dispatcher import hide_stored_link_tokens

    db = session_factory()
    try:
        def add(rid, status, key="auth.password_reset"):
            body = f"<a href=\"http://app.example.test/change-password?token={RAW_MAIL_TOKEN}{rid}\">Reset</a>"
            db.add(EmailOutbox(
                id=rid, tenant_id=DEFAULT_TENANT_ID, to_email="u@example.test", subject="Reset",
                html_body=body, text_body=body, template_key=key, status=status,
                next_attempt_at=datetime.now(timezone.utc),
            ))
        add("sent1", "sent")
        add("failed1", "failed")
        add("pending1", "pending")
        add("other1", "sent", key="status_notification")
        db.commit()

        assert hide_stored_link_tokens(db) == 2
        rows = {r.id: r for r in db.query(EmailOutbox)}
        assert RAW_MAIL_TOKEN not in rows["sent1"].html_body + rows["sent1"].text_body
        assert rows["sent1"].html_body.endswith('">Reset</a>')  # HTML intact
        assert rows["sent1"].link_enc is None
        assert RAW_MAIL_TOKEN not in rows["failed1"].html_body
        assert unseal(rows["failed1"].link_enc) == RAW_MAIL_TOKEN + "failed1"  # a retry still works
        assert RAW_MAIL_TOKEN in rows["pending1"].html_body  # left to the dispatcher
        assert RAW_MAIL_TOKEN in rows["other1"].html_body  # not a link mail
        assert hide_stored_link_tokens(db) == 0  # idempotent
    finally:
        db.close()
