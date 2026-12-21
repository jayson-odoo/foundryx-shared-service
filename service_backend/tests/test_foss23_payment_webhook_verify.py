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


def test_a_full_bucket_never_refuses_a_verified_delivery(client, stripe_conn, queued, monkeypatch):
    """Review M1: the gateways send for every tenant from shared addresses.
    Someone else's rejections must not turn away a signed delivery."""
    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 2)
    for n in range(2):
        client.post(f"{URL}/stripe/forged-{n}", content=_event(n), headers=_signed(_event(n)))
    assert client.post(f"{URL}/stripe/forged-y", content=_event(), headers=_signed(_event())).status_code == 429
    body = _event(77)
    ok = client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body))
    assert ok.status_code == 200 and ok.json() == {"status": "queued"}
    assert len(queued) == 1


def test_a_flood_past_the_limit_writes_no_rejected_logs(client, stripe_conn, queued, session_factory, monkeypatch):
    from app.models.integration_log import IntegrationLog

    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 2)
    body = _event()
    codes = [
        client.post(f"{URL}/stripe/{stripe_conn}", content=body, headers=_signed(body, secret="whsec_wrong")).status_code
        for _ in range(6)
    ]
    assert codes == [200, 200, 429, 429, 429, 429]
    db = session_factory()
    try:
        assert db.query(IntegrationLog).filter(IntegrationLog.connection_id == stripe_conn).count() == 2
    finally:
        db.close()


def test_our_side_failures_do_not_count_against_the_caller(client, session_factory, queued, monkeypatch):
    """Credentials we can no longer decrypt are our fault, not the sender's."""
    from app.models.connection import Connection

    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 2)
    db = session_factory()
    conn = Connection(
        tenant_id=DEFAULT_TENANT_ID, provider="stripe", type="payment", name="Broken",
        config_json={}, credentials_json="not-a-fernet-token",
    )
    db.add(conn)
    db.commit()
    conn_id = conn.id
    db.close()
    for n in range(4):
        res = client.post(f"{URL}/stripe/{conn_id}", content=_event(n), headers=_signed(_event(n)))
        assert res.status_code == 200 and res.json() == {"status": "rejected"}
    assert queued == []


def test_the_worker_keeps_an_event_the_receiver_already_verified(client, stripe_conn, session_factory):
    """Review L2: a backlog or retry backoff past the 5-minute window must not
    drop an event the receiver accepted; the worker uses its wider window."""
    import inspect

    from app.services import payment_worker
    from app.services.payment_gateway_service import PaymentGatewayService

    body = _event(5)
    headers = {k.lower(): v for k, v in _signed(body, ts=time.time() - 900).items()}
    db = session_factory()
    try:
        strict = PaymentGatewayService(db).ingest_webhook("stripe", stripe_conn, body, headers)
        assert strict["status"] == "rejected"
        wide = PaymentGatewayService(db).ingest_webhook(
            "stripe", stripe_conn, body, headers,
            tolerance_seconds=payment_worker.WORKER_TOLERANCE_SECONDS,
        )
        assert wide["status"] in ("processed", "duplicate")
    finally:
        db.close()
    assert "WORKER_TOLERANCE_SECONDS" in inspect.getsource(payment_worker.process_payment_webhook)


def test_a_flood_for_an_unknown_connection_logs_no_warning_past_the_limit(client, queued, monkeypatch, caplog):
    """crew review 0cd7c1af item 1: once the caller's IP bucket is full, an
    unknown-connection flood must not write a warning line per request."""
    import logging

    monkeypatch.setattr(settings, "throttle_payment_webhook_max_fails", 2)
    body = _event()
    with caplog.at_level(logging.WARNING, logger="foundryx.payments.webhook"):
        codes = [
            client.post(f"{URL}/stripe/no-such-connection", content=body, headers=_signed(body)).status_code
            for _ in range(6)
        ]
    assert codes == [200, 200, 429, 429, 429, 429]
    warnings = [r for r in caplog.records if "unknown connection" in r.getMessage()]
    assert len(warnings) == 2
    assert queued == []
