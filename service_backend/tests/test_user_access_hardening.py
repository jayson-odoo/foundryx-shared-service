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
