"""Access hardening: per-request user liveness on every staff-token path.

A token issued to a user who is later set to a non-ACTIVE status must stop
authenticating on the next request - on core permission-gated routes, the
omnichannel media route and the omnichannel WS staff branch alike.
"""
import pytest
from starlette.websockets import WebSocketDisconnect

from app.models import User, UserStatus
from tests.conftest import ACTIVE_EMAIL


def _login(client, email=ACTIVE_EMAIL, password="demo1234") -> str:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _set_status(session_factory, email, status_value):
    db = session_factory()
    user = db.query(User).filter(User.email == email).first()
    user.status = status_value
    db.commit()
    db.close()


NON_ACTIVE = [UserStatus.BLOCKED.value, UserStatus.INACTIVE.value]


@pytest.mark.parametrize("status_value", NON_ACTIVE)
def test_non_active_user_token_rejected_on_permission_route(client, session_factory, status_value):
    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/users", headers=headers).status_code == 200

    _set_status(session_factory, ACTIVE_EMAIL, status_value)
    assert client.get("/users", headers=headers).status_code == 401
    assert client.get("/auth/me", headers=headers).status_code == 401


@pytest.mark.parametrize("status_value", NON_ACTIVE)
def test_non_active_user_token_rejected_on_media_route(client, session_factory, status_value):
    from tests.test_omnichannel_rich_messages import (
        _default_workspace_id,
        _seed_channel,
        _seed_contact,
        _send_image,
    )

    ws = _default_workspace_id(session_factory)
    _seed_channel(session_factory, ws)
    cid = _seed_contact(session_factory, ws)
    msg_id = _send_image(client, cid).json()["id"]

    token = _login(client)
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(f"/omnichannel/media/{msg_id}", headers=headers).status_code == 200

    _set_status(session_factory, ACTIVE_EMAIL, status_value)
    assert client.get(f"/omnichannel/media/{msg_id}", headers=headers).status_code == 401


@pytest.mark.parametrize("status_value", NON_ACTIVE)
def test_non_active_user_token_rejected_on_ws_staff_branch(client, session_factory, status_value):
    import fakeredis
    import fakeredis.aioredis

    from modules.omnichannel.models import Workspace
    from modules.omnichannel.routers import ws as ws_module
    from modules.omnichannel.services import realtime

    server = fakeredis.FakeServer()
    realtime.set_client(fakeredis.FakeRedis(server=server, decode_responses=True))
    ws_module.set_async_redis(fakeredis.aioredis.FakeRedis(server=server, decode_responses=True))
    ws_module.set_session_factory(session_factory)
    try:
        db = session_factory()
        wid = db.query(Workspace).filter(Workspace.is_default.is_(True)).first().id
        db.close()
        token = _login(client)
        # Live user connects fine.
        with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={token}"):
            pass

        _set_status(session_factory, ACTIVE_EMAIL, status_value)
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={token}"):
                pass
        assert exc.value.code == 4403
    finally:
        realtime.set_client(None)
        ws_module.set_async_redis(None)
        ws_module.set_session_factory(ws_module.SessionLocal)


# ---- grant ceiling ----

from sqlalchemy.sql import func  # noqa: E402

from app.models import DEFAULT_TENANT_ID, Role  # noqa: E402
from app.models.tenant import PLATFORM_TENANT_ID  # noqa: E402
from app.repositories.permission_repository import PermissionRepository  # noqa: E402
from app.security import hash_password  # noqa: E402


def _make_user(session_factory, email, password, perm_keys, *, tenant_id=DEFAULT_TENANT_ID):
    db = session_factory()
    role = Role(tenant_id=tenant_id, name=f"role-{email}")
    role.permissions = PermissionRepository(db).get_by_keys(perm_keys)
    db.add(role)
    db.flush()
    user = User(
        tenant_id=tenant_id,
        email=email,
        password=hash_password(password),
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


def _role_id(session_factory, name, tenant_id=DEFAULT_TENANT_ID):
    db = session_factory()
    rid = db.query(Role).filter(Role.tenant_id == tenant_id, Role.name == name).first().id
    db.close()
    return rid


def _user_id(session_factory, email):
    db = session_factory()
    uid = db.query(User).filter(User.email == email).first().id
    db.close()
    return uid


def _hdr(client, email, password, slug=None):
    body = {"email": email, "password": password}
    if slug:
        body["tenantSlug"] = slug
    res = client.post("/auth/login", json=body)
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def test_roles_update_only_user_cannot_assign_self_admin(client, session_factory):
    uid, _ = _make_user(session_factory, "roleeditor@example.com", "Passw0rd!", ["roles.read", "roles.update"])
    h = _hdr(client, "roleeditor@example.com", "Passw0rd!")
    admin_id = _role_id(session_factory, "Admin")
    res = client.post(f"/roles/{admin_id}/users", json={"userIds": [uid]}, headers=h)
    assert res.status_code == 403
    db = session_factory()
    assert [r.name for r in db.query(User).get(uid).roles] == ["role-roleeditor@example.com"]
    db.close()


def test_roles_update_only_user_cannot_add_keys_to_own_role(client, session_factory):
    _, rid = _make_user(session_factory, "roleeditor2@example.com", "Passw0rd!", ["roles.read", "roles.update"])
    h = _hdr(client, "roleeditor2@example.com", "Passw0rd!")
    res = client.patch(
        f"/roles/{rid}",
        json={"permissionKeys": ["roles.read", "roles.update", "users.create"]},
        headers=h,
    )
    assert res.status_code == 403
    # Keeping what the role already has (a no-escalation edit) still works.
    ok = client.patch(f"/roles/{rid}", json={"name": "Renamed", "permissionKeys": ["roles.read", "roles.update"]}, headers=h)
    assert ok.status_code == 200, ok.text


def test_roles_create_cannot_exceed_caller(client, session_factory):
    _make_user(session_factory, "rolecreator@example.com", "Passw0rd!", ["roles.read", "roles.create"])
    h = _hdr(client, "rolecreator@example.com", "Passw0rd!")
    res = client.post("/roles", json={"name": "Escalated", "permissionKeys": ["users.update"]}, headers=h)
    assert res.status_code == 403


def test_tenant_admin_cannot_edit_system_admin_role_keys_or_flag(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, "demo1234")
    admin_id = _role_id(session_factory, "Admin")
    current = client.get(f"/roles/{admin_id}", headers=h).json()["permissionKeys"]
    assert client.patch(f"/roles/{admin_id}", json={"permissionKeys": ["roles.read"]}, headers=h).status_code == 403
    assert client.patch(f"/roles/{admin_id}", json={"isSystem": False}, headers=h).status_code == 403
    # Rename/description with the unchanged key set stays allowed.
    ok = client.patch(f"/roles/{admin_id}", json={"description": "x", "permissionKeys": current}, headers=h)
    assert ok.status_code == 200, ok.text


def test_users_update_user_cannot_change_admin_email(client, session_factory):
    _make_user(session_factory, "useredit@example.com", "Passw0rd!", ["users.read", "users.update"])
    h = _hdr(client, "useredit@example.com", "Passw0rd!")
    admin_uid = _user_id(session_factory, ACTIVE_EMAIL)
    res = client.patch(f"/users/{admin_uid}", json={"email": "taken-over@example.com"}, headers=h)
    assert res.status_code == 403
    db = session_factory()
    assert db.query(User).get(admin_uid).email == ACTIVE_EMAIL
    db.close()


def test_users_update_user_cannot_give_admin_role(client, session_factory):
    uid, rid = _make_user(session_factory, "useredit2@example.com", "Passw0rd!", ["users.read", "users.update"])
    h = _hdr(client, "useredit2@example.com", "Passw0rd!")
    admin_id = _role_id(session_factory, "Admin")
    res = client.patch(f"/users/{uid}", json={"roleIds": [rid, admin_id]}, headers=h)
    assert res.status_code == 403


def test_users_create_user_cannot_create_admin(client, session_factory):
    _make_user(session_factory, "usercreate@example.com", "Passw0rd!", ["users.read", "users.create"])
    h = _hdr(client, "usercreate@example.com", "Passw0rd!")
    admin_id = _role_id(session_factory, "Admin")
    res = client.post(
        "/users",
        json={"name": "New Admin", "email": "newadmin@example.com", "roleIds": [admin_id]},
        headers=h,
    )
    assert res.status_code == 403


def test_platform_user_cannot_grant_platform_key_they_lack(client, session_factory):
    _, rid = _make_user(
        session_factory,
        "opeditor@example.com",
        "Passw0rd!",
        ["roles.read", "roles.update"],
        tenant_id=PLATFORM_TENANT_ID,
    )
    h = _hdr(client, "opeditor@example.com", "Passw0rd!", slug="platform")
    res = client.patch(
        f"/roles/{rid}",
        json={"permissionKeys": ["roles.read", "roles.update", "tenants.read"]},
        headers=h,
    )
    assert res.status_code == 403


# ---- revocation ----


def _reset_token(session_factory, email):
    """Issue a reset/invite token for ``email`` the same way the service does."""
    from app.models.invite_token import InviteToken
    from app.services.user_service import UserService

    db = session_factory()
    user = db.query(User).filter(User.email == email).first()
    uid = user.id
    UserService(db)._issue_reset(user)
    db.close()
    db = session_factory()
    # FOSS-27: only the hash is stored; the link comes from the sent mail.
    assert db.query(InviteToken).filter(InviteToken.user_id == uid, InviteToken.used_at.is_(None)).count() == 1
    from tests.link_mail import token_from_mail

    token = token_from_mail(db, email, "auth.password_reset", "/change-password")
    db.close()
    return token


def test_token_issued_before_password_reset_is_rejected(client, session_factory):
    old = {"Authorization": f"Bearer {_login(client)}"}
    assert client.get("/auth/me", headers=old).status_code == 200

    token = _reset_token(session_factory, ACTIVE_EMAIL)
    res = client.post("/auth/set-password", json={"token": token, "password": "NewPassw0rd!"})
    assert res.status_code == 200, res.text

    assert client.get("/auth/me", headers=old).status_code == 401
    assert client.get("/users", headers=old).status_code == 401
    # A fresh sign-in with the new password works.
    fresh = {"Authorization": f"Bearer {_login(client, password='NewPassw0rd!')}"}
    assert client.get("/auth/me", headers=fresh).status_code == 200


def test_logout_revokes_token(client, session_factory):
    h = {"Authorization": f"Bearer {_login(client)}"}
    assert client.post("/auth/logout", headers=h).status_code == 204
    assert client.get("/auth/me", headers=h).status_code == 401
    fresh = {"Authorization": f"Bearer {_login(client)}"}
    assert client.get("/auth/me", headers=fresh).status_code == 200


def test_block_then_reactivate_keeps_old_token_dead(client, session_factory):
    target_email = "blockme@example.com"
    _make_user(session_factory, target_email, "Passw0rd!", ["users.read"])
    old = _hdr(client, target_email, "Passw0rd!")
    admin = {"Authorization": f"Bearer {_login(client)}"}
    uid = _user_id(session_factory, target_email)
    assert client.patch(f"/users/{uid}", json={"status": "BLOCKED"}, headers=admin).status_code == 200
    assert client.patch(f"/users/{uid}", json={"status": "ACTIVE"}, headers=admin).status_code == 200
    assert client.get("/auth/me", headers=old).status_code == 401
    assert client.get("/auth/me", headers=_hdr(client, target_email, "Passw0rd!")).status_code == 200


def test_shared_session_check_honours_revocation(client, session_factory):
    from app.security import decode_access_token

    raw = _login(client)
    db = session_factory()
    user = db.query(User).filter(User.email == ACTIVE_EMAIL).first()
    from app.security import revoke_user_tokens
    from app.dependencies import user_session_valid

    payload = decode_access_token(raw)
    assert user_session_valid(user, payload)
    revoke_user_tokens(user)
    assert not user_session_valid(user, payload)
    db.close()


def test_tenant_admin_cannot_rename_system_admin_role(client, session_factory):
    h = _hdr(client, ACTIVE_EMAIL, "demo1234")
    admin_id = _role_id(session_factory, "Admin")
    assert client.patch(f"/roles/{admin_id}", json={"name": "Owner"}, headers=h).status_code == 403
    assert client.patch(f"/roles/{admin_id}", json={"name": "Admin"}, headers=h).status_code == 200


def test_trash_then_restore_keeps_old_token_dead(client, session_factory):
    target_email = "trashme@example.com"
    _make_user(session_factory, target_email, "Passw0rd!", ["users.read"])
    old = _hdr(client, target_email, "Passw0rd!")
    admin = {"Authorization": f"Bearer {_login(client)}"}
    uid = _user_id(session_factory, target_email)
    assert client.post("/users/trash", json={"ids": [uid]}, headers=admin).status_code == 204
    assert client.post("/users/restore", json={"ids": [uid]}, headers=admin).status_code == 204
    assert client.get("/auth/me", headers=old).status_code == 401


def test_status_set_through_any_orm_path_revokes(client, session_factory):
    """A BLOCKED/INACTIVE status written outside the user form (e.g. a workflow
    entity.update) still stamps the revocation."""
    from app.security import decode_access_token
    from app.dependencies import user_session_valid

    target_email = "wfblock@example.com"
    _make_user(session_factory, target_email, "Passw0rd!", ["users.read"])
    raw = _hdr(client, target_email, "Passw0rd!")["Authorization"].split()[1]
    db = session_factory()
    user = db.query(User).filter(User.email == target_email).first()
    user.status = UserStatus.BLOCKED.value
    db.commit()
    user.status = UserStatus.ACTIVE.value
    db.commit()
    assert not user_session_valid(user, decode_access_token(raw))
    db.close()


def test_status_written_outside_the_orm_still_signs_out(client, session_factory):
    """The status check itself (not only the revocation stamp) refuses a
    non-ACTIVE user, e.g. after a raw UPDATE that skips the ORM hook."""
    from sqlalchemy import text

    h = {"Authorization": f"Bearer {_login(client)}"}
    db = session_factory()
    db.execute(text("UPDATE users SET status='BLOCKED' WHERE email=:e"), {"e": ACTIVE_EMAIL})
    db.commit()
    db.close()
    assert client.get("/auth/me", headers=h).status_code == 401


def test_reposting_existing_assignment_is_not_an_escalation(client, session_factory):
    _make_user(session_factory, "reassign@example.com", "Passw0rd!", ["roles.read", "roles.update"])
    h = _hdr(client, "reassign@example.com", "Passw0rd!")
    admin_id = _role_id(session_factory, "Admin")
    admin_uid = _user_id(session_factory, ACTIVE_EMAIL)
    # The demo user already holds Admin: re-posting is a no-op, not an escalation.
    assert client.post(f"/roles/{admin_id}/users", json={"userIds": [admin_uid]}, headers=h).status_code == 204


def test_workflow_cannot_rename_system_admin_role(session_factory):
    from app.workflow_engine.actions.entity_actions import ActionError, entity_update

    db = session_factory()
    admin_id = db.query(Role).filter(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "Admin").first().id
    with pytest.raises(ActionError):
        entity_update(
            db,
            DEFAULT_TENANT_ID,
            {"entityType": "role", "recordId": admin_id, "assignments": [{"field": "name", "value": "Owner"}]},
            {},
        )
    db.close()
