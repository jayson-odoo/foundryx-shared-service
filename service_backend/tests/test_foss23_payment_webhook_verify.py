"""FOSS-23 - the public payment webhook does no work before it is verified.

Exploit: ``POST /integrations/webhooks/{provider}/{connection_id}`` queued a
Celery job for ANY provider/connection pair, with no connection lookup,
signature check or throttle; verification only ran later in the worker. So
unknown connections and forged bodies filled the queue at no cost. Now the
connection is resolved and the signature verified BEFORE queueing, unknown
connection and bad signature get the same body, and rejected requests count
against a per-IP bucket. Fake signing secret and ids only.
"""
import hashlib
import hmac
import json
import time

import pytest

from app.config import settings
from app.models import DEFAULT_TENANT_ID

URL = "/integrations/webhooks"
SECRET = "whsec_fake_signing_secret_0001"


@pytest.fixture
def stripe_conn(session_factory):
    from app.models.connection import Connection
    from app.secrets import encrypt_secret

    db = session_factory()
    conn = Connection(
        tenant_id=DEFAULT_TENANT_ID, provider="stripe", type="payment", name="Stripe test",
        config_json={}, credentials_json=encrypt_secret({"webhookSigningSecret": SECRET}),
    )
    db.add(conn)
    db.commit()
    conn_id = conn.id
    db.close()
    return conn_id


@pytest.fixture
def queued(monkeypatch):
    """Production path (a real worker): record what would be queued."""
    from app.services import payment_worker

    calls = []
    monkeypatch.setattr(settings, "celery_task_always_eager", False)
    monkeypatch.setattr(payment_worker.process_payment_webhook, "delay", lambda *a, **k: calls.append(a))
    return calls


def _event(n=1):
    return json.dumps({"id": f"evt_fake_{n}", "type": "payment_intent.created", "data": {"object": {}}}).encode()


def _signed(body, secret=SECRET, ts=None):
    ts = str(int(ts if ts is not None else time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"Stripe-Signature": f"t={ts},v1={sig}", "Content-Type": "application/json"}


def test_unknown_connection_is_not_queued(client, queued):
    res = client.post(f"{URL}/stripe/no-such-connection", content=_event(), headers=_signed(_event()))
    assert res.status_code == 200
    assert res.json() == {"status": "rejected"}
    assert queued == []


def test_bad_signature_is_not_queued_and_answers_like_unknown(client, stripe_conn, queued):
    body = _event()
    bad = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body, secret="whsec_wrong"))
    unknown = client.post(f"{URL}/stripe/no-such-connection", content=body, headers=_signed(body))
    assert bad.status_code == unknown.status_code == 200
    assert bad.json() == unknown.json() == {"status": "rejected"}
    assert queued == []


def test_provider_mismatch_is_not_queued(client, stripe_conn, queued):
    body = _event()
    res = client.post(f"{URL}/billplz/{stripe_conn}", content=body, headers=_signed(body))
    assert res.json() == {"status": "rejected"}
    assert queued == []


def test_stale_timestamp_is_not_queued(client, stripe_conn, queued):
    """AC-07-29 timestamp tolerance still applies, now before queueing."""
    body = _event()
    old = time.time() - settings.payment_webhook_tolerance_seconds - 60
    res = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body, ts=old))
    assert res.json() == {"status": "rejected"}
    assert queued == []


def test_real_signed_delivery_is_still_queued(client, stripe_conn, queued):
    """Who loses access: a genuine Stripe delivery keeps the fast-ack + queue."""
    body = _event()
    res = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body))
    assert res.status_code == 200
    assert res.json() == {"status": "queued"}
    assert len(queued) == 1
    assert queued[0][0] == "stripe" and queued[0][1] == stripe_conn


def test_flood_of_rejected_requests_is_throttled(client, stripe_conn, queued, monkeypatch):
    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 3)
    for n in range(3):
        res = client.post(f"{URL}/stripe/forged-{n}", content=_event(n), headers=_signed(_event(n)))
        assert res.status_code == 200
    blocked = client.post(f"{URL}/stripe/forged-x", content=_event(), headers=_signed(_event()))
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) > 0
    assert queued == []


def test_valid_deliveries_never_fill_the_bucket(client, stripe_conn, queued, monkeypatch):
    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 2)
    for n in range(5):
        body = _event(n)
        res = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body))
        assert res.json() == {"status": "queued"}
    assert len(queued) == 5


def test_eager_path_answers_the_same_rejected_body(client, stripe_conn):
    """Tests / no-worker dev run inline; the rejected body is still uniform."""
    assert settings.celery_task_always_eager
    body = _event()
    bad = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body, secret="whsec_wrong"))
    unknown = client.post(f"{URL}/stripe/no-such-connection", content=body, headers=_signed(body))
    assert bad.json() == unknown.json() == {"status": "rejected"}
    ok = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body))
    assert ok.status_code == 200
    assert ok.json()["status"] in ("processed", "duplicate")
