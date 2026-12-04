"""Hub-facing read API ``/api/v1/hub-connector`` (a hub's own key).

``GET /products?customer=<code>&codes=&limit=&offset=`` returns exactly what
that customer may see, v1 nested row: ``{code, name, brand, stock: {in_stock},
incoming: {has_incoming}}`` (+ ``price: {list_price, currency}`` only while the
hub shows price), ordered by name then code.

``&updated_since=<ISO 8601 with Z/offset>`` (lane HUB-CONNECTOR-UPDATED-SINCE)
switches to the customer's change stream: rows changed after that instant,
each with ``updated_at``, ordered ``(updated_at, code)``, plus ``removed``,
``as_of``, ``full_resync_required`` and ``next_updated_since``. Without it the
response is byte-identical to before.

Additive only; a breaking change is a new path (/v2). Errors use core's
``{"error": {"code", "message"}}`` envelope. Contract of record:
``documentation/hub-connector/integration-guide.md``.
"""
from __future__ import annotations

from typing import Optional

from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db

from .. import schemas
from ..gateway_auth import HubKey, get_hub_key
from ..services import changes_service, events_service, hub_service
from ..services.hub_service import HubError

router = APIRouter()


def _since(raw: Optional[str]):
    if raw is None:
        return None
    try:
        return changes_service.parse_since(raw)
    except changes_service.InvalidSince as exc:
        detail = {"type": "datetime_parsing", "loc": ["query", "updated_since"], "msg": str(exc), "input": raw[:64]}
        raise ApiError(422, "invalid_request", "Request validation failed.", [detail]) from None


@router.get("/products", response_model=schemas.HubProductPage, response_model_exclude_unset=True)
def products(
    customer: str = Query(min_length=1, max_length=64),
    codes: Optional[str] = Query(default=None, max_length=20000),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    updated_since: Optional[str] = Query(default=None, max_length=64),
    key: HubKey = Depends(get_hub_key),
    db: Session = Depends(get_db),
) -> schemas.HubProductPage:
    since = _since(updated_since)
    try:
        if since is None:
            rows, total = hub_service.hub_api_rows(
                db, key.tenant_id, key.hub_id, customer, codes=codes, limit=limit, offset=offset
            )
            return schemas.HubProductPage(data=rows, total=total, limit=limit, offset=offset)
        hub, row = hub_service.api_customer(db, key.tenant_id, key.hub_id, customer)
        body = changes_service.changes(
            db, hub, row, since, codes=hub_service.api_codes(codes), limit=limit, offset=offset
        )
    except HubError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
    db.commit()
    return schemas.HubProductPage(**body)


# ── Events E2: the hub reports standing and winners ─────────────────────────
MAX_EVENT_BODY_BYTES = 1024 * 1024


async def _body(request: Request) -> bytes:
    raw = await request.body()
    if len(raw) > MAX_EVENT_BODY_BYTES:
        raise ApiError(413, "body_too_large", "The body is too large.")
    return raw


@router.put("/events/{code}/standing")
async def push_standing(
    code: str, request: Request, key: HubKey = Depends(get_hub_key), db: Session = Depends(get_db)
) -> dict:
    raw = await _body(request)
    try:
        return await run_in_threadpool(events_service.push_standing, db, key.tenant_id, key.hub_id, events_service.event_code(code), raw)
    except HubError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)


@router.post("/events/{code}/wins")
async def report_wins(
    code: str, request: Request, key: HubKey = Depends(get_hub_key), db: Session = Depends(get_db)
) -> dict:
    raw = await _body(request)
    try:
        return await run_in_threadpool(events_service.receive_wins, db, key.tenant_id, key.hub_id, events_service.event_code(code), raw)
    except HubError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
