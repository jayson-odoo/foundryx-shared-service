"""FOSS-25 (REG5-R20 pen test): user-management admin guards.

Exploit tests first (red on main), then the legitimate callers that must keep
working (who-loses-access).

1. A user manager can only block / trash / re-role / de-role users whose
   permission set is a subset of the manager's own (the grant ceiling rule
   impersonation already applies, ``app/services/grant_ceiling.py``).
2. The last active Admin of a tenant cannot be removed, blocked, trashed or
   de-roled by any path (one shared check, ``app/services/admin_guards.py``).
3. A client cannot make a role ``isSystem`` (or turn it off).
"""
import pytest
from datetime import timedelta

from sqlalchemy.sql import func

from app.models import DEFAULT_TENANT_ID, Role, User, UserStatus
from app.models.tenant import PLATFORM_TENANT_ID
from app.repositories.permission_repository import PermissionRepository
from app.security import hash_password
from app.import_engine.registry import ACTOR_CTX_KEY
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

USER_MANAGER_KEYS = ["users.read", "users.update", "users.delete"]
PW = "Passw0rd!"


def _make_user(session_factory, email, perm_keys=None, *, role_name=None, tenant_id=DEFAULT_TENANT_ID):
    db = session_factory()
    if role_name:
        role = db.query(Role).filter(Role.tenant_id == tenant_id, Role.name == role_name).first()
    else:
        role = Role(tenant_id=tenant_id, name=f"role-{email}")
        role.permissions = PermissionRepository(db).get_by_keys(perm_keys or [])
        db.add(role)
        db.flush()
    user = User(
        tenant_id=tenant_id,
        email=email,
        password=hash_password(PW),
        name=email.split("@")[0].title(),
        status=UserStatus.ACTIVE.value,
        email_verified_at=func.now(),
    )
    user.roles = [role]
    db.add(user)
    db.commit()
    ids = (user.id, role.id)
    db.close()
    return ids


def _hdr(client, email, password=PW, slug=None):
    body = {"email": email, "password": password}
    if slug:
        body["tenantSlug"] = slug
    res = client.post("/auth/login", json=body)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _id(session_factory, model, **flt):
    db = session_factory()
    q = db.query(model)
    for k, v in flt.items():
        q = q.filter(getattr(model, k) == v)
    rid = q.first().id
    db.close()
    return rid


def _admin_role_id(session_factory):
    return _id(session_factory, Role, tenant_id=DEFAULT_TENANT_ID, name="Admin")


def _demo_id(session_factory):
    return _id(session_factory, User, email=ACTIVE_EMAIL)


def _user(session_factory, uid):
    db = session_factory()
    u = db.query(User).get(uid)
    out = (u.status, u.is_trashed, sorted(r.name for r in u.roles))
    db.close()
    return out


# ---- 1. actor-vs-target ceiling (exploits) ----


def test_user_manager_cannot_trash_the_admin(client, session_factory):
    _make_user(session_factory, "um1@example.com", USER_MANAGER_KEYS)
    h = _hdr(client, "um1@example.com")
    admin = _demo_id(session_factory)
    res = client.post("/users/trash", json={"ids": [admin]}, headers=h)
    assert res.status_code == 403, res.text
    assert _user(session_factory, admin)[1] is False


def test_user_manager_cannot_block_the_admin(client, session_factory):
    _make_user(session_factory, "um2@example.com", USER_MANAGER_KEYS)
    h = _hdr(client, "um2@example.com")
    admin = _demo_id(session_factory)
    res = client.patch(f"/users/{admin}", json={"status": "BLOCKED"}, headers=h)
    assert res.status_code == 403, res.text
    assert _user(session_factory, admin)[0] == UserStatus.ACTIVE.value


def test_user_manager_cannot_strip_the_admins_roles(client, session_factory):
    _make_user(session_factory, "um3@example.com", USER_MANAGER_KEYS)
    h = _hdr(client, "um3@example.com")
    admin = _demo_id(session_factory)
    res = client.patch(f"/users/{admin}", json={"roleIds": []}, headers=h)
    assert res.status_code == 403, res.text
    assert _user(session_factory, admin)[2] == ["Admin"]


def test_role_editor_cannot_remove_a_stronger_user_from_a_role(client, session_factory):
    # A second Admin exists, so only the ceiling (not the last-Admin rule) decides.
    second, _ = _make_user(session_factory, "admin2@example.com", role_name="Admin")
    _make_user(session_factory, "re1@example.com", ["roles.read", "roles.update"])
    h = _hdr(client, "re1@example.com")
    res = client.delete(f"/roles/{_admin_role_id(session_factory)}/users/{second}", headers=h)
    assert res.status_code == 403, res.text
    assert _user(session_factory, second)[2] == ["Admin"]


def test_deferred_trash_of_a_stronger_user_fails_at_commit(client, session_factory):
    from app.deferred_actions.service import PendingActionService
    from app.models import PendingAction

    um, _ = _make_user(session_factory, "um4@example.com", USER_MANAGER_KEYS)
    admin = _demo_id(session_factory)
    h = _hdr(client, "um4@example.com")
    res = client.post(
        "/api/v1/pending-actions",
        json={"actionKey": "users.trash", "entityType": "user", "entityId": admin},
        headers=h,
    )
    assert res.status_code in (200, 201, 202), res.text
    db = session_factory()
    row = db.query(PendingAction).filter(PendingAction.entity_id == admin).first()
    row.commit_at = row.commit_at - timedelta(days=1)
    db.commit()
    out = PendingActionService(db).commit_one(row)
    assert out.status == "failed"
    db.close()
    assert _user(session_factory, admin)[1] is False


# ---- 1b. who keeps access (ceiling) ----


def test_user_manager_still_manages_weaker_users(client, session_factory):
    _make_user(session_factory, "um5@example.com", USER_MANAGER_KEYS)
    weak, _ = _make_user(session_factory, "weak1@example.com", ["users.read"])
    h = _hdr(client, "um5@example.com")
    assert client.patch(f"/users/{weak}", json={"status": "BLOCKED"}, headers=h).status_code == 200
    assert client.patch(f"/users/{weak}", json={"name": "Renamed"}, headers=h).status_code == 200
    assert client.post("/users/trash", json={"ids": [weak]}, headers=h).status_code == 204
    assert _user(session_factory, weak)[1] is True


def test_user_manager_can_rename_a_stronger_user(client, session_factory):
    """Name-only edits change no access - not blocked by the ceiling."""
    _make_user(session_factory, "um6@example.com", USER_MANAGER_KEYS)
    h = _hdr(client, "um6@example.com")
    admin = _demo_id(session_factory)
    res = client.patch(f"/users/{admin}", json={"name": "Demo Renamed"}, headers=h)
    assert res.status_code == 200, res.text


def test_admin_still_trashes_blocks_and_reroles_users(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    target, rid = _make_user(session_factory, "t1@example.com", ["users.read"])
    assert client.patch(f"/users/{target}", json={"roleIds": []}, headers=h).status_code == 200
    assert client.patch(f"/users/{target}", json={"status": "BLOCKED"}, headers=h).status_code == 200
    assert client.post("/users/trash", json={"ids": [target]}, headers=h).status_code == 204


# ---- 2. last active Admin ----


def test_last_admin_cannot_remove_own_admin_role(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    res = client.patch(f"/users/{admin}", json={"roleIds": []}, headers=h)
    assert res.status_code == 409, res.text
    assert "Admin" in res.json()["detail"]
    assert _user(session_factory, admin)[2] == ["Admin"]


def test_last_admin_cannot_block_self(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    res = client.patch(f"/users/{admin}", json={"status": "INACTIVE"}, headers=h)
    assert res.status_code == 409, res.text
    assert _user(session_factory, admin)[0] == UserStatus.ACTIVE.value


def test_last_admin_cannot_trash_self(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    res = client.post("/users/trash", json={"ids": [admin]}, headers=h)
    assert res.status_code == 409, res.text
    assert _user(session_factory, admin)[1] is False


def test_last_admin_cannot_be_removed_from_the_admin_role(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    res = client.delete(f"/roles/{_admin_role_id(session_factory)}/users/{admin}", headers=h)
    assert res.status_code == 409, res.text
    assert _user(session_factory, admin)[2] == ["Admin"]


def test_trashing_every_admin_at_once_is_refused(client, session_factory):
    second, _ = _make_user(session_factory, "admin3@example.com", role_name="Admin")
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    res = client.post("/users/trash", json={"ids": [admin, second]}, headers=h)
    assert res.status_code == 409, res.text
    assert _user(session_factory, second)[1] is False


def test_an_admin_can_go_while_another_active_admin_remains(client, session_factory):
    second, _ = _make_user(session_factory, "admin4@example.com", role_name="Admin")
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.delete(f"/roles/{_admin_role_id(session_factory)}/users/{second}", headers=h)
    assert res.status_code == 204, res.text
    db = session_factory()
    u = db.query(User).get(second)
    u.roles = [db.query(Role).filter(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "Admin").first()]
    db.commit()
    db.close()
    assert client.patch(f"/users/{second}", json={"status": "BLOCKED"}, headers=h).status_code == 200


def test_an_inactive_second_admin_does_not_count(client, session_factory):
    second, _ = _make_user(session_factory, "admin5@example.com", role_name="Admin")
    db = session_factory()
    db.query(User).get(second).status = UserStatus.BLOCKED.value
    db.commit()
    db.close()
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    admin = _demo_id(session_factory)
    assert client.patch(f"/users/{admin}", json={"roleIds": []}, headers=h).status_code == 409


def test_import_cannot_block_the_last_admin(session_factory):
    from app.import_engine.core_importers import _validate_user_rows

    admin = _demo_id(session_factory)
    db = session_factory()
    errs = _validate_user_rows(
        db,
        DEFAULT_TENANT_ID,
        [{"__op__": "update", "__id__": admin, "row": 2, "status": "BLOCKED"}],
        {ACTOR_CTX_KEY: admin},
    )
    db.close()
    assert errs and errs[0]["column"] == "status", errs


def test_import_cannot_change_a_stronger_users_status(session_factory):
    from app.import_engine.core_importers import _validate_user_rows

    um, _ = _make_user(session_factory, "um7@example.com", USER_MANAGER_KEYS + ["users.create"])
    second, _ = _make_user(session_factory, "admin6@example.com", role_name="Admin")
    db = session_factory()
    errs = _validate_user_rows(
        db,
        DEFAULT_TENANT_ID,
        [{"__op__": "update", "__id__": second, "row": 2, "status": "BLOCKED"}],
        {ACTOR_CTX_KEY: um},
    )
    db.close()
    assert errs and errs[0]["column"] == "status", errs


def test_platform_operator_keeps_managing_platform_users(client, session_factory):
    """The platform tenant's last Platform Admin is guarded the same way;
    a weaker platform user is still manageable."""
    from tests.conftest import PLATFORM_EMAIL, PLATFORM_PASSWORD

    h = _hdr(client, PLATFORM_EMAIL, PLATFORM_PASSWORD, slug="platform")
    weak, _ = _make_user(session_factory, "pweak@example.com", ["users.read"], tenant_id=PLATFORM_TENANT_ID)
    assert client.patch(f"/users/{weak}", json={"status": "BLOCKED"}, headers=h).status_code == 200
    op = _id(session_factory, User, email=PLATFORM_EMAIL)
    assert client.post("/users/trash", json={"ids": [op]}, headers=h).status_code == 409


# ---- 3. isSystem is not client-settable ----


def test_client_cannot_create_a_system_role(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.post("/roles", json={"name": "Sticky", "permissionKeys": [], "isSystem": True}, headers=h)
    assert res.status_code == 422, res.text
    db = session_factory()
    assert db.query(Role).filter(Role.name == "Sticky").first() is None
    db.close()


def test_client_cannot_flip_is_system_on_a_custom_role(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    rid = client.post("/roles", json={"name": "Custom", "permissionKeys": [], "isSystem": False}, headers=h).json()["id"]
    res = client.patch(f"/roles/{rid}", json={"isSystem": True}, headers=h)
    assert res.status_code == 422, res.text
    assert client.get(f"/roles/{rid}", headers=h).json()["isSystem"] is False


def test_client_cannot_unprotect_a_seeded_system_role(client, session_factory):
    db = session_factory()
    role = Role(tenant_id=DEFAULT_TENANT_ID, name="Manager", is_system=True)
    db.add(role)
    db.commit()
    rid = role.id
    db.close()
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert client.patch(f"/roles/{rid}", json={"isSystem": False}, headers=h).status_code == 422
    assert client.delete(f"/roles/{rid}", headers=h).status_code in (400, 403, 409)


def test_role_form_save_with_unchanged_is_system_still_works(client, session_factory):
    """The role form always sends isSystem with its current value."""
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    rid = client.post("/roles", json={"name": "Desk", "permissionKeys": ["users.read"], "isSystem": False}, headers=h).json()["id"]
    res = client.patch(
        f"/roles/{rid}",
        json={"name": "Desk 2", "description": "x", "permissionKeys": ["users.read"], "isSystem": False},
        headers=h,
    )
    assert res.status_code == 200, res.text
    admin_role = _admin_role_id(session_factory)
    keys = client.get(f"/roles/{admin_role}", headers=h).json()["permissionKeys"]
    res = client.patch(
        f"/roles/{admin_role}",
        json={"name": "Admin", "description": "y", "permissionKeys": keys, "isSystem": True},
        headers=h,
    )
    assert res.status_code == 200, res.text


# ---- review round: rename, batch import, deferred last-admin ----


def test_platform_admin_role_cannot_be_renamed(client, session_factory):
    """The last-Admin guard finds "Platform Admin" by name; a rename would
    switch it off for the platform tenant."""
    from tests.conftest import PLATFORM_EMAIL, PLATFORM_PASSWORD

    h = _hdr(client, PLATFORM_EMAIL, PLATFORM_PASSWORD, slug="platform")
    rid = _id(session_factory, Role, tenant_id=PLATFORM_TENANT_ID, name="Platform Admin")
    res = client.patch(f"/roles/{rid}", json={"name": "Operators"}, headers=h)
    assert res.status_code == 403, res.text
    assert _id(session_factory, Role, tenant_id=PLATFORM_TENANT_ID, name="Platform Admin") == rid


def test_tenant_admin_role_cannot_be_renamed(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.patch(f"/roles/{_admin_role_id(session_factory)}", json={"name": "Owners"}, headers=h)
    assert res.status_code == 403, res.text


def test_a_custom_role_can_still_be_renamed(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    _, rid = _make_user(session_factory, "renamer@example.com", ["users.read"])
    res = client.patch(f"/roles/{rid}", json={"name": "Renamed role"}, headers=h)
    assert res.status_code == 200, res.text


def test_import_cannot_block_every_admin_across_rows(session_factory):
    """Each row alone leaves another Admin; together they leave none."""
    from app.import_engine.core_importers import _validate_user_rows

    admin = _demo_id(session_factory)
    second, _ = _make_user(session_factory, "admin-batch@example.com", role_name="Admin")
    db = session_factory()
    errs = _validate_user_rows(
        db,
        DEFAULT_TENANT_ID,
        [
            {"__op__": "update", "__id__": admin, "row": 2, "status": "BLOCKED"},
            {"__op__": "update", "__id__": second, "row": 3, "status": "BLOCKED"},
        ],
        {ACTOR_CTX_KEY: admin},
    )
    db.close()
    assert errs, "blocking every Admin across rows must be refused"
    assert {e["column"] for e in errs} == {"status"}


def test_import_can_block_one_of_two_admins(session_factory):
    from app.import_engine.core_importers import _validate_user_rows

    admin = _demo_id(session_factory)
    second, _ = _make_user(session_factory, "admin-one@example.com", role_name="Admin")
    db = session_factory()
    errs = _validate_user_rows(
        db,
        DEFAULT_TENANT_ID,
        [{"__op__": "update", "__id__": second, "row": 2, "status": "BLOCKED"}],
        {ACTOR_CTX_KEY: admin},
    )
    db.close()
    assert errs == []


def test_deferred_trash_of_the_last_admin_fails_at_commit(client, session_factory):
    from app.deferred_actions.service import PendingActionService
    from app.models import PendingAction

    admin = _demo_id(session_factory)
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.post(
        "/api/v1/pending-actions",
        json={"actionKey": "users.trash", "entityType": "user", "entityId": admin},
        headers=h,
    )
    assert res.status_code in (200, 201, 202), res.text
    db = session_factory()
    row = db.query(PendingAction).filter(PendingAction.entity_id == admin).first()
    row.commit_at = row.commit_at - timedelta(days=1)
    db.commit()
    out = PendingActionService(db).commit_one(row)
    assert out.status == "failed"
    db.close()
    assert _user(session_factory, admin)[1] is False


# ---- workflow "Update a record" on a user's status (security review) ----


def _run_published_by(session_factory, publisher_id):
    """An event run of the published version (acts for the publisher)."""
    from app.models.workflow import TRIGGER_EVENT, Workflow, WorkflowRun, WorkflowVersion

    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="wf-foss25", created_by=publisher_id)
    db.add(wf)
    db.flush()
    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json={}, published_by=publisher_id)
    db.add(ver)
    db.flush()
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, version_id=ver.id, version_number=1,
        definition_snapshot_json={}, triggered_by=TRIGGER_EVENT,
    )
    db.add(run)
    db.commit()
    rid = run.id
    db.close()
    return {"_workflow.runId": rid}


def _wf_set_status(session_factory, uid, value, ctx):
    from app.workflow_engine.actions.entity_actions import entity_update
    from app.workflow_engine.actions.entity_actions import ActionError

    db = session_factory()
    try:
        entity_update(
            db, DEFAULT_TENANT_ID,
            {"entityType": "user", "recordId": uid, "assignments": [{"field": "status", "value": value}]},
            ctx,
        )
        db.commit()
        return None
    except ActionError as exc:
        db.rollback()
        return str(exc)
    finally:
        db.close()


def test_workflow_cannot_block_the_last_admin(session_factory):
    admin = _demo_id(session_factory)
    err = _wf_set_status(session_factory, admin, "BLOCKED", _run_published_by(session_factory, admin))
    assert err == "A tenant needs at least one active Admin."
    assert _user(session_factory, admin)[0] == UserStatus.ACTIVE.value


def test_workflow_by_a_user_manager_cannot_block_a_stronger_user(session_factory):
    um, _ = _make_user(session_factory, "um-wf@example.com", USER_MANAGER_KEYS + ["workflows.manage"])
    second, _ = _make_user(session_factory, "admin-wf@example.com", role_name="Admin")
    err = _wf_set_status(session_factory, second, "BLOCKED", _run_published_by(session_factory, um))
    assert err == "You can only change users whose permissions you also have."
    assert _user(session_factory, second)[0] == UserStatus.ACTIVE.value


def test_workflow_without_a_run_cannot_block_anyone_stronger(session_factory):
    admin = _demo_id(session_factory)
    assert _wf_set_status(session_factory, admin, "BLOCKED", {}) is not None


def test_workflow_rejects_an_unknown_status(session_factory):
    weak, _ = _make_user(session_factory, "weak-wf@example.com", ["users.read"])
    admin = _demo_id(session_factory)
    err = _wf_set_status(session_factory, weak, "INVITED", _run_published_by(session_factory, admin))
    assert err and "is not a user status" in err


def test_workflow_by_an_admin_still_blocks_a_weaker_user(session_factory):
    """Legit caller: an Admin-published workflow blocks a normal user."""
    weak, _ = _make_user(session_factory, "weak-wf2@example.com", ["users.read"])
    admin = _demo_id(session_factory)
    assert _wf_set_status(session_factory, weak, "blocked", _run_published_by(session_factory, admin)) is None
    assert _user(session_factory, weak)[0] == UserStatus.BLOCKED.value


def test_workflow_cannot_rename_the_platform_admin_role(session_factory):
    from app.workflow_engine.actions.entity_actions import entity_update
    from app.workflow_engine.actions.entity_actions import ActionError

    rid = _id(session_factory, Role, tenant_id=PLATFORM_TENANT_ID, name="Platform Admin")
    db = session_factory()
    try:
        with pytest.raises(ActionError):
            entity_update(
                db, PLATFORM_TENANT_ID,
                {"entityType": "role", "recordId": rid, "assignments": [{"field": "name", "value": "Ops"}]},
                {},
            )
    finally:
        db.close()


# ---- draft runs act for the person running them (crew review of #451) ----

WF_EDITOR_KEYS = ["workflows.read", "workflows.manage", "workflows.run", "users.read"]


def _status_doc(target_id, value="BLOCKED"):
    return {
        "schemaVersion": 1,
        "nodes": [
            {"id": "trg", "kind": "trigger", "type": "manual", "config": {"inputs": []}, "position": {"x": 0, "y": 0}},
            {
                "id": "upd", "kind": "action", "type": "entity.update", "position": {"x": 0, "y": 100},
                "config": {
                    "entityType": "user", "recordId": target_id,
                    "assignments": [{"field": "status", "value": value}],
                },
            },
        ],
        "edges": [{"id": "e1", "source": "trg", "target": "upd", "sourcePort": "out"}],
    }


def _admin_published_workflow(client, target_id):
    admin = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = client.post(
        "/workflows",
        json={"name": f"wf-{target_id[:8]}", "description": "", "draftDefinition": _status_doc(target_id)},
        headers=admin,
    )
    assert res.status_code in (200, 201), res.text
    wid = res.json()["id"]
    assert client.post(f"/workflows/{wid}/publish", headers=admin).status_code == 200
    return wid, admin


def test_editor_cannot_run_an_admin_published_draft_against_a_stronger_user(client, session_factory):
    """Exploit: a workflows.manage + run holder edits the draft of a workflow an
    Admin published and runs it; the run must act with the editor's ceiling,
    not the publisher's."""
    weak, _ = _make_user(session_factory, "wfweak-a@example.com", ["users.read"])
    strong, _ = _make_user(session_factory, "wfstrong-a@example.com", role_name="Admin")
    _make_user(session_factory, "wfeditor-a@example.com", WF_EDITOR_KEYS)
    wid, _ = _admin_published_workflow(client, weak)
    editor = _hdr(client, "wfeditor-a@example.com")
    res = client.patch(f"/workflows/{wid}", json={"name": "edited", "draftDefinition": _status_doc(strong)}, headers=editor)
    assert res.status_code == 200, res.text
    client.post(f"/workflows/{wid}/run", json={"inputs": {}}, headers=editor)
    assert _user(session_factory, strong)[0] == UserStatus.ACTIVE.value


def test_editor_cannot_run_the_unchanged_admin_draft_against_a_stronger_user(client, session_factory):
    strong, _ = _make_user(session_factory, "wfstrong-b@example.com", role_name="Admin")
    _make_user(session_factory, "wfeditor-b@example.com", WF_EDITOR_KEYS)
    wid, _ = _admin_published_workflow(client, strong)
    editor = _hdr(client, "wfeditor-b@example.com")
    client.post(f"/workflows/{wid}/run", json={"inputs": {}}, headers=editor)
    assert _user(session_factory, strong)[0] == UserStatus.ACTIVE.value


def test_editor_cannot_debug_an_admin_run_onto_a_stronger_user(client, session_factory):
    """Same cause through POST /workflows/{id}/debug: scratch re-points the
    node at a stronger user; the pass acts for the debugger."""
    weak, _ = _make_user(session_factory, "wfweak-c@example.com", ["users.read"])
    strong, _ = _make_user(session_factory, "wfstrong-c@example.com", role_name="Admin")
    _make_user(session_factory, "wfeditor-c@example.com", WF_EDITOR_KEYS)
    wid, admin = _admin_published_workflow(client, weak)
    run = client.post(f"/workflows/{wid}/run", json={"inputs": {}}, headers=admin)
    assert run.status_code == 200, run.text
    assert _user(session_factory, weak)[0] == UserStatus.BLOCKED.value
    editor = _hdr(client, "wfeditor-c@example.com")
    client.post(
        f"/workflows/{wid}/debug",
        json={"runId": run.json()["id"], "targetNodeId": "upd", "scratch": {"upd": {"recordId": strong}}, "staleNodeIds": ["upd"]},
        headers=editor,
    )
    assert _user(session_factory, strong)[0] == UserStatus.ACTIVE.value


def test_admin_running_the_draft_still_blocks_a_weaker_user(client, session_factory):
    """Legit caller: the Admin runs the draft through the route."""
    weak, _ = _make_user(session_factory, "wfweak-d@example.com", ["users.read"])
    wid, admin = _admin_published_workflow(client, weak)
    assert client.post(f"/workflows/{wid}/run", json={"inputs": {}}, headers=admin).status_code == 200
    assert _user(session_factory, weak)[0] == UserStatus.BLOCKED.value


def test_editor_running_a_draft_still_blocks_a_weaker_user(client, session_factory):
    """Legit caller: a user manager with workflow rights acts within their own ceiling."""
    weak, _ = _make_user(session_factory, "wfweak-e@example.com", ["users.read"])
    _make_user(session_factory, "wfeditor-e@example.com", WF_EDITOR_KEYS + ["users.update", "users.delete"])
    wid, _ = _admin_published_workflow(client, weak)
    editor = _hdr(client, "wfeditor-e@example.com")
    assert client.post(f"/workflows/{wid}/run", json={"inputs": {}}, headers=editor).status_code == 200
    assert _user(session_factory, weak)[0] == UserStatus.BLOCKED.value


def test_a_manual_run_of_a_system_published_workflow_acts_for_the_runner(session_factory):
    """A system publish (published_by NULL) is trusted only for its own event or
    schedule runs; a person running its draft keeps their own ceiling."""
    from app.models.workflow import Workflow, WorkflowRun, WorkflowVersion

    strong, _ = _make_user(session_factory, "wfstrong-f@example.com", role_name="Admin")
    runner, _ = _make_user(session_factory, "wfeditor-f@example.com", WF_EDITOR_KEYS)
    db = session_factory()
    wf = Workflow(tenant_id=DEFAULT_TENANT_ID, name="wf-system", created_by=None)
    db.add(wf)
    db.flush()
    ver = WorkflowVersion(workflow_id=wf.id, version_number=1, definition_json={}, published_by=None)
    db.add(ver)
    db.flush()
    run = WorkflowRun(
        tenant_id=DEFAULT_TENANT_ID, workflow_id=wf.id, version_id=ver.id, version_number=1,
        definition_snapshot_json={"edited": True}, actor_id=runner,
    )
    db.add(run)
    db.commit()
    ctx = {"_workflow.runId": run.id}
    db.close()
    err = _wf_set_status(session_factory, strong, "BLOCKED", ctx)
    assert err == "You can only change users whose permissions you also have."
    assert _user(session_factory, strong)[0] == UserStatus.ACTIVE.value


# ---- role delete / key removal reach every holder (security review) ----

ROLE_EDITOR_KEYS = ["roles.read", "roles.update", "roles.delete", "users.read"]


def _shared_role(session_factory, keys, holder_ids, name):
    db = session_factory()
    role = Role(tenant_id=DEFAULT_TENANT_ID, name=name)
    role.permissions = PermissionRepository(db).get_by_keys(keys)
    db.add(role)
    db.flush()
    for uid in holder_ids:
        holder = db.query(User).get(uid)
        holder.roles = [*holder.roles, role]
    db.commit()
    rid = role.id
    db.close()
    return rid


def test_role_editor_cannot_delete_a_role_a_stronger_user_needs(client, session_factory):
    _make_user(session_factory, "re1@example.com", ROLE_EDITOR_KEYS)
    strong, _ = _make_user(session_factory, "strong1@example.com", ["users.read", "users.update", "users.delete"])
    rid = _shared_role(session_factory, ["users.create"], [strong], "Finance-1")
    h = _hdr(client, "re1@example.com")
    res = client.delete(f"/roles/{rid}", headers=h)
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == "You can only change users whose permissions you also have."


def test_role_editor_cannot_strip_keys_a_stronger_user_needs(client, session_factory):
    _make_user(session_factory, "re2@example.com", ROLE_EDITOR_KEYS + ["users.create"])
    strong, _ = _make_user(session_factory, "strong2@example.com", ["users.update", "users.delete"])
    rid = _shared_role(session_factory, ["users.create"], [strong], "Finance-2")
    h = _hdr(client, "re2@example.com")
    res = client.patch(f"/roles/{rid}", json={"permissionKeys": []}, headers=h)
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == "You can only change users whose permissions you also have."


def test_role_editor_still_deletes_a_role_only_weaker_users_hold(client, session_factory):
    _make_user(session_factory, "re3@example.com", ROLE_EDITOR_KEYS)
    weak, _ = _make_user(session_factory, "weak3@example.com", ["users.read"])
    rid = _shared_role(session_factory, ["users.read"], [weak], "Readers-3")
    h = _hdr(client, "re3@example.com")
    assert client.delete(f"/roles/{rid}", headers=h).status_code == 204


def test_admin_still_deletes_any_custom_role(client, session_factory):
    strong, _ = _make_user(session_factory, "strong4@example.com", ["users.update"])
    rid = _shared_role(session_factory, ["users.create"], [strong], "Finance-4")
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert client.delete(f"/roles/{rid}", headers=h).status_code == 204


def test_role_editor_cannot_de_role_a_trashed_stronger_user(client, session_factory):
    _make_user(session_factory, "re5@example.com", ROLE_EDITOR_KEYS)
    strong, srole = _make_user(session_factory, "strong5@example.com", ["users.update", "users.delete"])
    db = session_factory()
    db.query(User).get(strong).is_trashed = True
    db.commit()
    db.close()
    h = _hdr(client, "re5@example.com")
    res = client.delete(f"/roles/{srole}/users/{strong}", headers=h)
    assert res.status_code == 403, res.text
