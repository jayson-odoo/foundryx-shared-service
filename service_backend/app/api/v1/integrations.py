"""Integration endpoints (plan 09 §6; Resource-list contract since plan 06 D6)
- tenant-scoped, RBAC-gated.

Credentials are write-only: requests may carry them, responses never do.

Cluster F slice 3 (sprint-4/07) adds the PUBLIC payment-webhook receiver
``POST /integrations/webhooks/{provider}/{connection_id}`` - unauthenticated,
tenant resolved from the connection id, fast-ACK + Celery.
"""
import base64
from typing import Callable, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies import get_actor_user_id, require_permission
from app.models.user import User
from app.schemas.integration import (
    ConnectionCreateRequest,
    ConnectionHistoryPage,
    ConnectionListResponse,
    ConnectionNeighborResponse,
    ConnectionOut,
    ConnectionUpdateRequest,
    ProviderOut,
    TestRequest,
    TestResultOut,
)
from app.schemas.user import FilterGroup
from app.services.filter_translator import FilterError
from app.services.integration_service import IntegrationService
from app.services.throttle import Throttled, ThrottleService, client_ip


class _NoEchoRoute(APIRoute):
    """A refused body may carry a secret, and FastAPI's 422 repeats what was
    sent (``input``). Here it says what is wrong and where, nothing else."""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()

        async def no_echo(request: Request) -> Response:
            try:
                return await handle(request)
            except RequestValidationError as exc:
                raise RequestValidationError(
                    [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
                ) from None

        return no_echo


router = APIRouter(route_class=_NoEchoRoute)


def _parse_filter(raw: Optional[str]) -> Optional[FilterGroup]:
    if not raw:
        return None
    try:
        return FilterGroup.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid filter.") from exc


@router.get("/providers", response_model=List[ProviderOut])
def list_providers(
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
) -> List[ProviderOut]:
    return IntegrationService(db).providers(user.tenant_id)


@router.get("/connections", response_model=ConnectionListResponse)
def list_connections(
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
    page: int = Query(0, ge=0),
    page_size: int = Query(25, ge=1, le=200),
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    filter: Optional[str] = None,
) -> ConnectionListResponse:
    service = IntegrationService(db)
    try:
        rows, total = service.list(
            user.tenant_id,
            page=page,
            page_size=page_size,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=_parse_filter(filter),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    return ConnectionListResponse(data=rows, total=total, page=page)


# Literal routes BEFORE /connections/{connection_id} - route order matters.
@router.get("/connections/at", response_model=ConnectionNeighborResponse)
def connection_at(
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
    index: int = Query(0, ge=0),
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    filter: Optional[str] = None,
) -> ConnectionNeighborResponse:
    service = IntegrationService(db)
    try:
        connection, total = service.get_at(
            user.tenant_id,
            index,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=_parse_filter(filter),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    return ConnectionNeighborResponse(connection=connection, total=total)


@router.get("/connections/export", response_class=PlainTextResponse)
def export_connections(
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
    columns: str = Query(..., min_length=1),
    ids: Optional[str] = None,
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    filter: Optional[str] = None,
    timezone: Optional[str] = Query(None, max_length=64),
) -> str:
    service = IntegrationService(db)
    try:
        return service.export_csv(
            user.tenant_id,
            [c.strip() for c in columns.split(",") if c.strip()],
            ids=[i.strip() for i in ids.split(",") if i.strip()] if ids else None,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=_parse_filter(filter),
            time_zones=(timezone, user.timezone),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))


@router.post("/connections", response_model=ConnectionOut, status_code=status.HTTP_201_CREATED)
def create_connection(
    payload: ConnectionCreateRequest,
    user: User = Depends(require_permission("integrations.manage")),
    actor_id: str = Depends(get_actor_user_id),
    db: Session = Depends(get_db),
) -> ConnectionOut:
    return IntegrationService(db).create(user.tenant_id, payload, actor_id=actor_id)


@router.get("/connections/{connection_id}", response_model=ConnectionOut)
def get_connection(
    connection_id: str,
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
) -> ConnectionOut:
    return IntegrationService(db).get(user.tenant_id, connection_id)


@router.get("/connections/{connection_id}/history", response_model=ConnectionHistoryPage)
def connection_history(
    connection_id: str,
    user: User = Depends(require_permission("integrations.read")),
    db: Session = Depends(get_db),
    page: int = Query(0, ge=0),
    page_size: int = Query(25, ge=1, le=200),
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    filter: Optional[str] = None,
) -> ConnectionHistoryPage:
    try:
        rows, total = IntegrationService(db).history(
            user.tenant_id,
            connection_id,
            page=page,
            page_size=page_size,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=_parse_filter(filter),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc))
    return ConnectionHistoryPage(data=rows, total=total, page=page)


@router.patch("/connections/{connection_id}", response_model=ConnectionOut)
def update_connection(
    connection_id: str,
    payload: ConnectionUpdateRequest,
    user: User = Depends(require_permission("integrations.manage")),
    actor_id: str = Depends(get_actor_user_id),
    db: Session = Depends(get_db),
) -> ConnectionOut:
    return IntegrationService(db).update(user.tenant_id, connection_id, payload, actor_id=actor_id)


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_connection(
    connection_id: str,
    user: User = Depends(require_permission("integrations.manage")),
    actor_id: str = Depends(get_actor_user_id),
    db: Session = Depends(get_db),
) -> None:
    IntegrationService(db).delete(user.tenant_id, connection_id, actor_id=actor_id)


@router.post("/connections/{connection_id}/activate", response_model=ConnectionOut)
def activate_connection(
    connection_id: str,
    user: User = Depends(require_permission("integrations.manage")),
    actor_id: str = Depends(get_actor_user_id),
    db: Session = Depends(get_db),
) -> ConnectionOut:
    """Make this STORAGE connection the tenant's active write-target."""
    return IntegrationService(db).set_active(user.tenant_id, connection_id, actor_id=actor_id)


@router.post("/connections/{connection_id}/test", response_model=TestResultOut)
def test_connection(
    connection_id: str,
    payload: TestRequest,
    user: User = Depends(require_permission("integrations.manage")),
    db: Session = Depends(get_db),
) -> TestResultOut:
    return IntegrationService(db).test(user.tenant_id, connection_id, payload.target)


# ── PUBLIC payment-webhook receiver (Cluster F slice 3, AC-07-28) ────────────
# Unauthenticated by design: the gateway calls it. Trust = signature verify in
# the provider adapter + tenant resolved FROM the connection row. FOSS-23: the
# connection is resolved and the signature verified BEFORE anything is queued;
# unknown connection and bad signature answer the SAME body; rejected requests
# count against a per-IP bucket, which only ever refuses requests that fail
# verification (genuine signed deliveries are never counted or refused). Then
# fast-ACK + Celery (mirrors omnichannel). Body size guarded.
webhooks_router = APIRouter()

_MAX_WEBHOOK_BYTES = 1_000_000
_REJECTED = {"status": "rejected"}


@webhooks_router.post("/{provider}/{connection_id}")
async def receive_payment_webhook(
    provider: str,
    connection_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    from app.services.payment_gateway_service import (
        PaymentGatewayService,
        RetryableWebhook,
        WebhookRejected,
    )

    body = await request.body()
    if len(body) > _MAX_WEBHOOK_BYTES:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "Payload too large")
    headers = {k.lower(): v for k, v in request.headers.items()}

    # The IP bucket only ever refuses a request that FAILS verification: the
    # gateways send for every tenant from shared addresses, so a delivery whose
    # signature verifies is never turned away by someone else's rejections.
    ip = client_ip(request)
    throttle = ThrottleService(db)
    try:
        throttle.enforce_payment_webhook(ip=ip)
        over_limit: Optional[Throttled] = None
    except Throttled as exc:
        over_limit = exc

    service = PaymentGatewayService(db)
    try:
        service.verify_inbound(
            provider, connection_id, body, headers, log_rejections=over_limit is None
        )
    except WebhookRejected as rejected:
        if over_limit is not None:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "Too many requests.",
                headers={"Retry-After": str(over_limit.retry_after_seconds)},
            )
        if not rejected.ours:
            throttle.record_payment_webhook_rejected(ip=ip)
        return dict(_REJECTED)

    if settings.celery_task_always_eager:
        # Eager (tests / no-worker dev): run inline on the request session so the
        # test DB is the one mutated (the Celery task would open its own
        # SessionLocal against the real DATABASE_URL).
        try:
            result = service.ingest_webhook(provider, connection_id, body, headers)
        except RetryableWebhook:
            # No worker to retry in eager mode - surface 202 so the gateway
            # re-delivers later (idempotent ingest makes the re-delivery safe).
            return {"status": "retry"}
        return dict(_REJECTED) if result.get("status") == "rejected" else result

    from app.services.payment_worker import process_payment_webhook

    process_payment_webhook.delay(provider, connection_id, base64.b64encode(body).decode(), headers)
    return {"status": "queued"}
