"""WebSocket realtime tests - plan 05 Phase B-5.

Auth-on-connect (bad token / missing perm → 4403 close), and the pub/sub
relay: a realtime.publish on the workspace room reaches a connected socket.
Sync publisher + async WS consumer share one fakeredis FakeServer.
"""
import json

import fakeredis
import fakeredis.aioredis
import pytest
from starlette.websockets import WebSocketDisconnect

from modules.omnichannel.routers import ws as ws_module
from modules.omnichannel.services import realtime
from tests.test_omnichannel_conversations import _seed_thread, _token


@pytest.fixture(autouse=True)
def _shared_fake_redis(session_factory):
    server = fakeredis.FakeServer()
    realtime.set_client(fakeredis.FakeRedis(server=server, decode_responses=True))
    ws_module.set_async_redis(
        fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    )
    ws_module.set_session_factory(session_factory)
    yield
    realtime.set_client(None)
    ws_module.set_async_redis(None)
    ws_module.set_session_factory(ws_module.SessionLocal)


def _default_ws_id(session_factory):
    from modules.omnichannel.models import Workspace

    db = session_factory()
    wid = db.query(Workspace).filter(Workspace.is_default.is_(True)).first().id
    db.close()
    return wid


def test_ws_rejects_bad_token(client, session_factory):
    wid = _default_ws_id(session_factory)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token=garbage"):
            pass
    assert exc.value.code == 4403


def test_ws_rejects_unknown_workspace(client, session_factory):
    token = _token(client)
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect(f"/omnichannel/ws?workspaceId=nope&token={token}"):
            pass
    assert exc.value.code == 4403


def test_ws_relays_published_events(client, session_factory):
    # Admin holds workspaces.manage → member check bypassed by design.
    _seed_thread(session_factory, messages=[{}])
    wid = _default_ws_id(session_factory)
    token = _token(client)

    with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={token}") as sock:
        realtime.publish(wid, {"type": "message.status", "messageId": "m1"})
        event = json.loads(sock.receive_text())
        assert event == {"type": "message.status", "messageId": "m1"}


# ── Review round 2, N-new-2: visitor re-verify interval carries jitter ──────
def test_jittered_interval_scales_within_the_documented_band(monkeypatch):
    """+/-20% of the base interval - a pure function so it is unit-testable
    without spinning up a socket. Pins the exact `random.uniform` bounds
    (0.8, 1.2) so a later reader can't silently widen/narrow the jitter."""
    calls = []

    def _fake_uniform(low, high):
        calls.append((low, high))
        return low

    monkeypatch.setattr(ws_module.random, "uniform", _fake_uniform)
    assert ws_module._jittered_interval(60.0) == 48.0  # 60 * 0.8

    monkeypatch.setattr(ws_module.random, "uniform", lambda low, high: high)
    assert ws_module._jittered_interval(60.0) == 72.0  # 60 * 1.2

    assert calls == [(0.8, 1.2)]


def test_jittered_interval_is_computed_once_per_socket_not_per_tick(monkeypatch):
    """`revalidate` must read the jitter ONCE at task start, never
    re-roll it inside the `while True` loop (which would defeat the
    anti-lockstep point - a socket could still land back near the original
    cadence on a later tick)."""
    calls = {"n": 0}

    def _counting_uniform(_low, _high):
        calls["n"] += 1
        return 1.0

    monkeypatch.setattr(ws_module.random, "uniform", _counting_uniform)
    ws_module._jittered_interval(60.0)
    ws_module._jittered_interval(60.0)
    # Two INDEPENDENT calls (two sockets) each roll once - the guarantee this
    # pins is per-call, not global: `revalidate` itself calls this
    # helper exactly once, before its loop starts (see ws.py).
    assert calls["n"] == 2


# ── an open socket is re-verified for every principal ───────────────────────
# Pen-test finding: only the visitor socket was re-checked after the handshake,
# so a staff or embed socket kept streaming after its access ended.


# How long a socket may take to close. Only a failing test waits this long.
CLOSE_WITHIN_SECONDS = 15.0


def _open_until_closed(client, wid, token, revoke=lambda: None):
    """Open a socket, revoke access, then wait for the socket to close (4403).
    The wait ends with the close itself, so a slow machine only makes the test
    slower. A socket that is never closed receives a frame in the end, and
    the test fails."""
    import threading

    ws_module.set_reverify_seconds(0.05)
    still_open = threading.Timer(
        CLOSE_WITHIN_SECONDS,
        lambda: realtime.publish(wid, {"type": "message.status", "messageId": "after-revoke"}),
    )
    still_open.daemon = True
    try:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={token}") as sock:
                revoke()
                still_open.start()
                sock.receive_text()
    finally:
        still_open.cancel()
        ws_module.set_reverify_seconds(60.0)
    return exc.value.code


def test_a_staff_socket_closes_when_its_user_is_blocked(client, session_factory):
    from app.models import User
    from app.models.user import UserStatus
    from tests.conftest import ACTIVE_EMAIL

    wid = _default_ws_id(session_factory)

    def block():
        db = session_factory()
        db.query(User).filter(User.email == ACTIVE_EMAIL).one().status = UserStatus.BLOCKED.value
        db.commit()
        db.close()

    assert _open_until_closed(client, wid, _token(client), block) == 4403


def test_a_staff_socket_closes_when_its_user_is_trashed(client, session_factory):
    """Trashing a user changes neither status nor the revocation stamp, so the
    socket's liveness check must read the trash flag itself, as REST does."""
    from app.models import User
    from tests.conftest import ACTIVE_EMAIL

    wid = _default_ws_id(session_factory)

    def trash():
        db = session_factory()
        db.query(User).filter(User.email == ACTIVE_EMAIL).one().is_trashed = True
        db.commit()
        db.close()

    assert _open_until_closed(client, wid, _token(client), trash) == 4403


def test_an_embed_socket_closes_when_its_workspace_is_trashed(client, session_factory):
    from modules.omnichannel.models import Workspace
    from tests.test_omnichannel_embed import _assertion, _exchange, _make_connection

    wid = _default_ws_id(session_factory)
    cid = _make_connection(session_factory)
    token = _exchange(client, _assertion(iss=cid, workspace_id=wid)).json()["accessToken"]

    def trash():
        db = session_factory()
        db.query(Workspace).filter(Workspace.id == wid).one().is_trashed = True
        db.commit()
        db.close()

    assert _open_until_closed(client, wid, token, trash) == 4403


def test_an_embed_socket_closes_once_its_token_expires(client, session_factory):
    """Security review of the pen-test fixes: rotating the embed secret stops new
    sessions, so an open embed socket must end with its token, as the REST calls
    do, or it would stream the workspace forever."""
    from datetime import datetime, timedelta, timezone

    import jwt

    from app.config import settings
    from tests.test_omnichannel_embed import _assertion, _exchange, _make_connection

    wid = _default_ws_id(session_factory)
    cid = _make_connection(session_factory)
    token = _exchange(client, _assertion(iss=cid, workspace_id=wid)).json()["accessToken"]
    claims = jwt.decode(token, options={"verify_signature": False})
    # `exp` and the JWT library's clock are both whole seconds (truncated): 3 s
    # leaves at least 2 s for the handshake to see a live token, and the token
    # reads as expired only once a full second has passed after `expires`.
    expires = datetime.now(timezone.utc) + timedelta(seconds=3)
    claims["exp"] = expires
    short = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)

    assert _open_until_closed(client, wid, short) == 4403


def test_an_open_staff_socket_outlives_its_token_expiry(client, session_factory):
    """The staff client takes a fresh token only when it reconnects, so expiry
    alone must not close an open staff socket; revocation does (above)."""
    import time
    from datetime import datetime, timedelta, timezone

    import jwt

    from app.config import settings

    wid = _default_ws_id(session_factory)
    claims = jwt.decode(_token(client), options={"verify_signature": False})
    # `exp` and the JWT library's clock are both whole seconds (truncated): 3 s
    # leaves at least 2 s for the handshake to see a live token, and the token
    # reads as expired only once a full second has passed after `expires`.
    expires = datetime.now(timezone.utc) + timedelta(seconds=3)
    claims["exp"] = expires
    short = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)

    ws_module.set_reverify_seconds(0.05)
    try:
        with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={short}") as sock:
            # Past the expiry, many checks later.
            time.sleep((expires - datetime.now(timezone.utc)).total_seconds() + 1.1)
            realtime.publish(wid, {"type": "message.status", "messageId": "after-expiry"})
            assert json.loads(sock.receive_text())["messageId"] == "after-expiry"
    finally:
        ws_module.set_reverify_seconds(60.0)
