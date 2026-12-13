"""Events E2 - the CRM's side of connector v1 (public; HMAC-signed by the CRM).

``POST /crm/v1/signals``                            S1: an event changed / a 3D model is ready
``GET  /crm/v1/events/{company}/{code}/standing``   S2: live standing

``X-Connector-Signature: t=<unix>,v1=<hex>`` (HMAC-SHA256 with the CRM
install's signing secret, 300 s window). S1 signs ``"{t}." + raw body``; S2
signs ``"{t}." + request path``. The secret is the ``Signing secret`` on the
tenant's CRM feed connection (Settings > Integrations), which also names the
company: that is the company -> tenant map. HTTP only; logic in
``services/events_service``.
"""
from __future__ import annotations

from typing import Optional

from fastapi.concurrency import run_in_threadpool
from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db
from app.services.throttle import client_ip

from ..services import events_service
from ..services.hub_service import HubError

router = APIRouter()

@router.post("/signals")
async def receive_signal(
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    raw = await request.body()  # capped at 16 KB while streaming (app/gateway_body_cap.py)
    try:
        status, body = await run_in_threadpool(events_service.receive_signal, db, raw, x_connector_signature, client_ip(request))
    except HubError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
    return JSONResponse(status_code=status, content=body)


@router.get("/events/{company}/{code}/standing")
def read_standing(
    company: str,
    code: str,
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> dict:
    try:
        return events_service.read_standing(
            db, company, code, request.url.path, x_connector_signature, client_ip(request)
        )
    except HubError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message)
