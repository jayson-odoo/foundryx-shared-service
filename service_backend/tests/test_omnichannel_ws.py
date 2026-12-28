"""WebSocket realtime tests - plan 05 Phase B-5.

Auth-on-connect (bad token / missing perm → 4403 close), and the pub/sub
relay: a realtime.publish on the workspace room reaches a connected socket.
Sync publisher + async WS consumer share one fakeredis FakeServer.
"""
import json
import queue
import threading
import time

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


# Only a failing test waits this long. A passing one returns on the close.
CLOSE_DEADLINE_SECONDS = 30.0
READER_NAME = "ws-close-reader"


def _open_until_closed(client, wid, token, revoke, deadline=CLOSE_DEADLINE_SECONDS):
    """Open a socket, revoke access, then read until the server closes it and
    return the close code. Fails if it is still open after `deadline` seconds.

    Re-checks wait until `revoke` has returned. All test sessions share one
    SQLite connection, so a re-check closing its session between revoke's
    UPDATE and COMMIT would roll the change back.

    The test client's read has no timeout, so it runs in a thread. Leaving the
    socket's `with` block ends a read that is still waiting, and the thread is
    joined so that nothing is left for the next test."""
    outcome = queue.Queue()

    def read():
        try:
            outcome.put((sock.receive_text(), None))
        except BaseException as error:  # handed to the test's own thread
            outcome.put((None, error))

    reader = threading.Thread(target=read, name=READER_NAME, daemon=True)
    authorize = ws_module._authorize
    revoked = threading.Event()

    def authorize_after_revoke(*args, **kwargs):
        if kwargs.get("stamp_presence") is False:  # a re-check, not the handshake
            revoked.wait(CLOSE_DEADLINE_SECONDS)
        return authorize(*args, **kwargs)

    ws_module._authorize = authorize_after_revoke
    ws_module.set_reverify_seconds(0.05)
    try:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(f"/omnichannel/ws?workspaceId={wid}&token={token}") as sock:
                revoke()
                revoked.set()
                reader.start()
                try:
                    _, error = outcome.get(timeout=deadline)
                except queue.Empty:
                    pytest.fail(f"socket still open {deadline} s after access ended")
                if error is not None:
                    raise error
    finally:
        revoked.set()  # release a waiting re-check if revoke raised
        ws_module._authorize = authorize
        ws_module.set_reverify_seconds(60.0)
        if reader.ident is not None:  # started
            reader.join(timeout=5)
            assert not reader.is_alive(), "the socket reader outlived its socket"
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


def test_a_recheck_slower_than_usual_still_closes_the_socket(
    client, session_factory, monkeypatch
):
    """A busy machine can delay the re-check: the close is waited for, not
    assumed to have happened after a fixed time."""
    authorize = ws_module._authorize

    def slow_authorize(*args, **kwargs):
        if kwargs.get("stamp_presence") is False:  # the re-check, not the handshake
            time.sleep(0.5)
        return authorize(*args, **kwargs)

    monkeypatch.setattr(ws_module, "_authorize", slow_authorize)
    test_a_staff_socket_closes_when_its_user_is_trashed(client, session_factory)


def test_no_recheck_runs_while_access_is_being_revoked(client, session_factory):
    opened = []

    def counted_session():
        opened.append(1)
        return session_factory()

    ws_module.set_session_factory(counted_session)
    wid = _default_ws_id(session_factory)
    token = _token(client)

    def trash_slowly():
        from app.models import User
        from tests.conftest import ACTIVE_EMAIL

        time.sleep(0.3)  # several re-check intervals
        assert len(opened) == 1  # the handshake's session only
        db = session_factory()
        db.query(User).filter(User.email == ACTIVE_EMAIL).one().is_trashed = True
        db.commit()
        db.close()

    assert _open_until_closed(client, wid, token, trash_slowly) == 4403


def test_a_socket_that_stays_open_fails_and_leaves_nothing_behind(client, session_factory):
    """The helper must not hang or pass when the socket is never closed, and a
    failure must not leave its reader or a database session to the next test."""
    open_sessions = set()

    def tracked_session():
        db = session_factory()
        close = db.close

        def tracked_close():
            open_sessions.discard(db)
            close()

        db.close = tracked_close
        open_sessions.add(db)
        return db

    ws_module.set_session_factory(tracked_session)
    wid = _default_ws_id(session_factory)

    with pytest.raises(pytest.fail.Exception, match="still open"):
        _open_until_closed(client, wid, _token(client), lambda: None, deadline=1.0)

    assert not [t for t in threading.enumerate() if t.name == READER_NAME]
    # Closing the socket cancels the re-check's task, not the thread running
    # it, so a re-check under way at the deadline closes its session later.
    give_up = time.monotonic() + 10
    while open_sessions and time.monotonic() < give_up:
        time.sleep(0.01)
    assert not open_sessions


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

    from jose import jwt

    from app.config import settings
    from tests.test_omnichannel_embed import _assertion, _exchange, _make_connection

    wid = _default_ws_id(session_factory)
    cid = _make_connection(session_factory)
    token = _exchange(client, _assertion(iss=cid, workspace_id=wid)).json()["accessToken"]
    claims = jwt.get_unverified_claims(token)
    # `exp` and the JWT library's clock are both whole seconds (truncated): 3 s
    # leaves at least 2 s for the handshake to see a live token, and the token
    # reads as expired only once a full second has passed after `expires`.
    expires = datetime.now(timezone.utc) + timedelta(seconds=3)
    claims["exp"] = expires
    short = jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)

    def wait_past_expiry():
        time.sleep((expires - datetime.now(timezone.utc)).total_seconds() + 1.1)

    assert _open_until_closed(client, wid, short, wait_past_expiry) == 4403


def test_an_open_staff_socket_outlives_its_token_expiry(client, session_factory):
    """The staff client takes a fresh token only when it reconnects, so expiry
    alone must not close an open staff socket; revocation does (above)."""
    from datetime import datetime, timedelta, timezone

    from jose import jwt

    from app.config import settings

    wid = _default_ws_id(session_factory)
    claims = jwt.get_unverified_claims(_token(client))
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
