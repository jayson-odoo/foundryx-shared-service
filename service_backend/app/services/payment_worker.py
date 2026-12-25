"""Payment webhook Celery task (sprint-4/07 Cluster F slice 3) - CORE.

Mirrors the omnichannel pattern: the webhook route fast-ACKs + enqueues; this
task owns verify → log → dispatch. Out-of-order events (``RetryableWebhook``)
autoretry with backoff (AC-07-34); under tests Celery is EAGER and the route
runs the ingest inline on the request session instead.

Registered on the workflow engine's Celery app, so it goes to the ``workflow``
queue that ``worker_workflow`` reads (``app.workflow_engine.worker`` imports
this module); no separate worker process.
"""
from app.workflow_engine.worker import celery_app


# Queue backlog + the retry backoff (6 retries, capped at 600 s each) with room.
WORKER_TOLERANCE_SECONDS = 24 * 60 * 60


@celery_app.task(
    name="payments.process_webhook",
    autoretry_for=(Exception,),
    retry_backoff=5,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=6,
)
def process_payment_webhook(provider: str, connection_id: str, body_b64: str, headers: dict) -> dict:
    import base64

    from app.database import SessionLocal
    from app.services.payment_gateway_service import PaymentGatewayService

    body = base64.b64decode(body_b64.encode())
    db = SessionLocal()
    try:
        # The receiver verified the timestamp against the strict window before
        # queueing (FOSS-23); a backlog or a retry backoff must not turn that
        # into a stale-event rejection here. Replays stay idempotent by event id.
        return PaymentGatewayService(db).ingest_webhook(
            provider, connection_id, body, headers,
            tolerance_seconds=WORKER_TOLERANCE_SECONDS,
        )
    finally:
        db.close()
