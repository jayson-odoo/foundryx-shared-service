"""Connector v1 - routes the CRM calls (public; authenticated by
``X-Connector-Signature``, never by a session). HTTP only."""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db

from ..services.relay_service import RelayError, RelayService

router = APIRouter()


def _error(exc: RelayError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"v": 1, "code": exc.code, "message": exc.message})


@router.post("/signals")
async def receive_signal(
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    raw = await request.body()
    try:
        status, body = RelayService(db).receive_signal(raw, x_connector_signature)
    except RelayError as exc:
        return _error(exc)
    return JSONResponse(status_code=status, content=body)


@router.get("/events/{company}/{code}/standing")
def read_standing(
    company: str,
    code: str,
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    try:
        out = RelayService(db).read_standing(company, code, request.url.path, x_connector_signature)
    except RelayError as exc:
        return _error(exc)
    return JSONResponse(status_code=200, content=out.model_dump())
