"""User import hardening: an import UPDATE of a user row follows the same
rules as the user form (``UserService.update``).

Each refused row is a per-row error at the Test step; every other row in the
same file still imports (one bad row never fails the batch). Rows that work on
the user form keep working through import.
"""
from sqlalchemy import func

from app.models import DEFAULT_TENANT_ID, Role, User, UserStatus
from app.models.email_outbox import EmailOutbox
from app.models.import_job import STATUS_DONE
from app.repositories.permission_repository import PermissionRepository
from app.security import hash_password
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

IMPORT_KEYS = ["users.read", "users.create", "users.update"]


def _make_user(session_factory, email, perm_keys, *, password="Passw0rd!", status=UserStatus.ACTIVE.value):
    db = session_factory()
    role = Role(tenant_id=DEFAULT_TENANT_ID, name=f"role-{email}")
    role.permissions = PermissionRepository(db).get_by_keys(perm_keys)
    db.add(role)
    db.flush()
    user = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=email,
        password=hash_password(password) if password else None,
        name=email.split("@")[0].title(),
        status=status,
        email_verified_at=func.now(),
    )
    user.roles = [role]
    db.add(user)
    db.commit()
    uid = user.id
    db.close()
    return uid


def _hdr(client, email, password="Passw0rd!"):
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _uid(session_factory, email):
    db = session_factory()
    uid = db.query(User).filter(User.email == email).first().id
    db.close()
    return uid


def _user(session_factory, uid):
    db = session_factory()
    u = db.get(User, uid)
    out = {"email": u.email, "name": u.name, "status": u.status, "verified": u.email_verified_at}
    db.close()
    return out


def _run(client, h, csv_text, mode="update_only"):
    """Upload → map → Test. Returns (job_id, validated job)."""
    header = csv_text.splitlines()[0].split(",")
    keymap = {"ID": "id", "Email": "email", "Name": "name", "Status": "status"}
    res = client.post(
        "/imports",
        data={"entityType": "user", "mode": mode},
        files={"file": ("u.csv", csv_text.encode(), "application/octet-stream")},
        headers=h,
    )
    assert res.status_code in (200, 201), res.text
    job_id = res.json()["jobId"]
    client.put(f"/imports/{job_id}/mapping", json={"mapping": {k: keymap[k] for k in header}}, headers=h)
    return job_id, client.get(f"/imports/{job_id}", headers=h).json()


def _commit(client, h, job_id):
    client.post(f"/imports/{job_id}/commit", headers=h)
    done = client.get(f"/imports/{job_id}", headers=h).json()
    assert done["status"] == STATUS_DONE, done
    return done


def _row_errors(job, row):
    return [e for e in (job["errors"] or []) if e["row"] == row]


# ── grant ceiling on email change ───────────────────────────────────────────


def test_import_cannot_change_email_of_stronger_user(client, session_factory):
    _make_user(session_factory, "importer@example.com", IMPORT_KEYS)
    weak = _make_user(session_factory, "weak@example.com", ["users.read"])
    h = _hdr(client, "importer@example.com")
    admin = _uid(session_factory, ACTIVE_EMAIL)
    job_id, job = _run(
        client, h,
        f"ID,Email,Name\n{admin},taken-over@example.com,Admin\n{weak},weak2@example.com,Weak\n",
    )
    assert job["validRows"] == 1 and job["invalidRows"] == 1
    errs = _row_errors(job, 2)
    assert errs and errs[0]["column"] == "email"
    assert "permissions you already have" in errs[0]["message"]
    _commit(client, h, job_id)
    assert _user(session_factory, admin)["email"] == ACTIVE_EMAIL
    # The other row still went through.
    assert _user(session_factory, weak)["email"] == "weak2@example.com"


def test_import_cannot_change_own_email(client, session_factory):
    me = _make_user(session_factory, "importer-self@example.com", IMPORT_KEYS)
    h = _hdr(client, "importer-self@example.com")
    job_id, job = _run(client, h, f"ID,Email\n{me},new-self@example.com\n")
    assert job["invalidRows"] == 1
    assert _row_errors(job, 2)[0]["column"] == "email"
    _commit(client, h, job_id)
    assert _user(session_factory, me)["email"] == "importer-self@example.com"


def test_import_email_change_clears_verified_and_notifies_both(client, session_factory):
    target = _make_user(session_factory, "mover@example.com", ["users.read"])
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job_id, job = _run(client, h, f"ID,Email\n{target},moved@example.com\n")
    assert job["validRows"] == 1 and not job["errors"]
    _commit(client, h, job_id)
    after = _user(session_factory, target)
    assert after["email"] == "moved@example.com"
    assert after["verified"] is None
    db = session_factory()
    to = {r.to_email for r in db.query(EmailOutbox).filter(EmailOutbox.template_key.like("%email_change%")).all()}
    db.close()
    assert {"mover@example.com", "moved@example.com"} <= to


def test_import_email_taken_by_another_user_is_a_row_error(client, session_factory):
    a = _make_user(session_factory, "a-user@example.com", ["users.read"])
    b = _make_user(session_factory, "b-user@example.com", ["users.read"])
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job_id, job = _run(client, h, f"ID,Email,Name\n{a},b-user@example.com,A\n{b},,B renamed\n")
    # Row 2 takes another user's email (would crash the whole commit on the
    # DB unique index) - refused; row 3 still imports.
    assert job["validRows"] == 1 and job["invalidRows"] == 1
    assert _row_errors(job, 2)[0]["column"] == "email"
    _commit(client, h, job_id)
    assert _user(session_factory, a)["email"] == "a-user@example.com"
    assert _user(session_factory, b)["name"] == "B renamed"


# ── status rules ────────────────────────────────────────────────────────────


def test_import_cannot_change_invited_status(client, session_factory):
    invited = _make_user(session_factory, "invitee@example.com", ["users.read"], password=None, status=UserStatus.INVITED.value)
    active = _make_user(session_factory, "plain@example.com", ["users.read"])
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job_id, job = _run(client, h, f"ID,Status\n{invited},ACTIVE\n{active},INVITED\n")
    assert job["validRows"] == 0 and job["invalidRows"] == 2
    assert _row_errors(job, 2)[0]["column"] == "status"
    assert _row_errors(job, 3)[0]["column"] == "status"
    _commit(client, h, job_id)
    assert _user(session_factory, invited)["status"] == UserStatus.INVITED.value
    assert _user(session_factory, active)["status"] == UserStatus.ACTIVE.value


def test_import_update_needs_users_update(client, session_factory):
    _make_user(session_factory, "createonly@example.com", ["users.read", "users.create"])
    weak = _make_user(session_factory, "weak3@example.com", ["users.read"])
    h = _hdr(client, "createonly@example.com")
    job_id, job = _run(client, h, f"ID,Name\n{weak},Renamed\n")
    assert job["invalidRows"] == 1
    _commit(client, h, job_id)
    assert _user(session_factory, weak)["name"] == "Weak3"


# ── function kept: rows that work on the form keep working ──────────────────


def test_export_roundtrip_and_legit_updates_still_import(client, session_factory):
    invited = _make_user(session_factory, "inv2@example.com", ["users.read"], password=None, status=UserStatus.INVITED.value)
    weak = _make_user(session_factory, "weak4@example.com", ["users.read"])
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _uid(session_factory, ACTIVE_EMAIL)
    job_id, job = _run(
        client, h,
        "ID,Email,Name,Status\n"
        f"{admin},{ACTIVE_EMAIL},Demo Renamed,ACTIVE\n"  # own row, email unchanged
        f"{invited},INV2@example.com,Invitee,INVITED\n"  # unchanged email (case) + status
        f"{weak},weak4@example.com,Weak,BLOCKED\n",
    )
    assert job["validRows"] == 3 and not job["errors"], job["errors"]
    _commit(client, h, job_id)
    assert _user(session_factory, admin)["name"] == "Demo Renamed"
    assert _user(session_factory, invited)["name"] == "Invitee"
    assert _user(session_factory, weak)["status"] == UserStatus.BLOCKED.value


def test_import_block_revokes_existing_session(client, session_factory):
    weak = _make_user(session_factory, "weak5@example.com", ["users.read"])
    weak_h = _hdr(client, "weak5@example.com")
    assert client.get("/auth/me", headers=weak_h).status_code == 200
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job_id, _ = _run(client, h, f"ID,Status\n{weak},BLOCKED\n")
    _commit(client, h, job_id)
    db = session_factory()
    db.query(User).filter(User.id == weak).update({User.status: UserStatus.ACTIVE.value})
    db.commit()
    db.close()
    # Reactivating never revives a token issued before the block.
    assert client.get("/auth/me", headers=weak_h).status_code == 401


# ── who the rules apply to: the person running each step ────────────────────


def test_impersonation_follows_patch_actor_rules(client, session_factory):
    """Same as PATCH /users/{id}: the own-email check uses the REAL user and the
    permission check the effective one. An admin impersonating T may change
    T's email (PATCH allows it); the reserved actor key never reaches the API."""
    target = _make_user(session_factory, "twin@example.com", IMPORT_KEYS)
    admin_h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert client.post("/impersonation/start", headers=admin_h, json={"targetUserId": target}).status_code == 200
    h = {**admin_h, "X-Impersonate-User-Id": target}
    job_id, job = _run(client, h, f"ID,Email\n{target},twin2@example.com\n")
    assert job["validRows"] == 1 and not job["errors"], job["errors"]
    assert not any(k.startswith("__") for k in (job.get("context") or {}))
    _commit(client, h, job_id)
    assert _user(session_factory, target)["email"] == "twin2@example.com"


def test_commit_uses_the_committers_rights(client, session_factory):
    """Commit re-checks users.update against the committer's rights NOW: an
    owner who loses users.update between Test and Commit changes nothing."""
    weak = _make_user(session_factory, "weak6@example.com", ["users.read"])
    _make_user(session_factory, "loses-update@example.com", IMPORT_KEYS)
    h = _hdr(client, "loses-update@example.com")
    job_id, job = _run(client, h, f"ID,Name\n{weak},Renamed by owner\n")
    assert job["validRows"] == 1
    db = session_factory()
    role = db.query(Role).filter(Role.name == "role-loses-update@example.com").one()
    role.permissions = PermissionRepository(db).get_by_keys(["users.read", "users.create"])
    db.commit()
    db.close()
    client.post(f"/imports/{job_id}/commit", headers=h)
    assert _user(session_factory, weak)["name"] == "Weak6"


def test_another_user_cannot_commit_someone_elses_job(client, session_factory):
    """FOSS-28: a job is its owner's; anyone else gets 404, even an Admin."""
    weak = _make_user(session_factory, "weak6b@example.com", ["users.read"])
    _make_user(session_factory, "owner6b@example.com", IMPORT_KEYS)
    job_id, job = _run(client, _hdr(client, "owner6b@example.com"), f"ID,Name\n{weak},Renamed\n")
    assert job["validRows"] == 1
    admin_h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert client.post(f"/imports/{job_id}/commit", headers=admin_h).status_code == 404
    assert _user(session_factory, weak)["name"] == "Weak6B"


def test_import_by_blocked_uploader_changes_nothing(client, session_factory):
    _make_user(session_factory, "soon-blocked@example.com", IMPORT_KEYS)
    weak = _make_user(session_factory, "weak7@example.com", ["users.read"])
    h = _hdr(client, "soon-blocked@example.com")
    job_id, job = _run(client, h, f"ID,Name\n{weak},Renamed\n")
    assert job["validRows"] == 1
    db = session_factory()
    db.query(User).filter(User.email == "soon-blocked@example.com").update({User.is_trashed: True})
    db.commit()
    db.close()
    from app.import_engine.service import ImportService

    db = session_factory()
    ImportService(db).run_commit(db, job_id)
    db.close()
    assert _user(session_factory, weak)["name"] == "Weak7"


def test_reimport_of_mixed_case_email_sends_no_change_notice(client, session_factory):
    mixed = _make_user(session_factory, "Mixed.Case@example.com", ["users.read"])
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job_id, job = _run(client, h, f"ID,Email,Name\n{mixed},mixed.case@example.com,Mixed\n")
    assert job["validRows"] == 1
    _commit(client, h, job_id)
    db = session_factory()
    sent = db.query(EmailOutbox).filter(func.lower(EmailOutbox.to_email) == "mixed.case@example.com").count()
    db.close()
    assert sent == 0
    assert _user(session_factory, mixed)["verified"] is not None
