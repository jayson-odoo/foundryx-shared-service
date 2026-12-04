"""Routes EcoHub calls (public; authenticated by ``X-Connector-Signature`` with
the company link's own secret). HTTP only."""
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db

from ..services.relay_service import RelayError, RelayService

router = APIRouter()


def _error(exc: RelayError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"v": 1, "code": exc.code, "message": exc.message})


@router.put("/companies/{map_id}/events/{code}/standing")
async def push_standing(
    map_id: str,
    code: str,
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    raw = await request.body()
    try:
        body = RelayService(db).push_standing(map_id, code, raw, x_connector_signature)
    except RelayError as exc:
        return _error(exc)
    return JSONResponse(status_code=200, content=body)


@router.post("/companies/{map_id}/events/{code}/wins")
async def receive_wins(
    map_id: str,
    code: str,
    request: Request,
    x_connector_signature: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    raw = await request.body()
    try:
        out = RelayService(db).receive_wins(map_id, code, raw, x_connector_signature)
    except RelayError as exc:
        return _error(exc)
    return JSONResponse(status_code=200, content=out.model_dump())
