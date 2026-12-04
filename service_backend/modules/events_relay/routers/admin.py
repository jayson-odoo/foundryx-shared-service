"""Admin routes (tenant UI) - HTTP + Pydantic only; the tenant always comes from
the authenticated user, never from client input."""
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_permission
from app.models.user import User

from ..models import EvCompanyMap, EvDelivery
from ..schemas import (
    BulkIds,
    BulkResult,
    CompanyMapCreate,
    CompanyMapCreated,
    CompanyMapItem,
    CompanyMapPage,
    CompanyMapUpdate,
    DeliveryItem,
    DeliveryPage,
)
from ..services.company_map_service import CompanyMapService
from ..services.relay_service import RelayError, RelayService

router = APIRouter()

READ = "events_relay.links.read"
MANAGE = "events_relay.links.manage"


def _raise(exc: RelayError) -> None:
    raise HTTPException(status_code=exc.status, detail=exc.message)


def _item(cmap: EvCompanyMap, problems: Optional[List[str]] = None) -> CompanyMapItem:
    return CompanyMapItem(
        id=cmap.id,
        companyCode=cmap.company_code,
        ecohubUrl=cmap.ecohub_url or "",
        sendToEcohub=bool(cmap.send_to_ecohub),
        sendWinsToCrm=bool(cmap.send_wins_to_crm),
        problems=problems or [],
        createdAt=cmap.created_at,
        updatedAt=cmap.updated_at,
    )


@router.get("/companies", response_model=CompanyMapPage)
def list_companies(
    page: int = Query(0, ge=0),
    pageSize: int = Query(25, ge=1, le=200),
    search: str = "",
    sort: str = "companyCode",
    order: str = "asc",
    user: User = Depends(require_permission(READ)),
    db: Session = Depends(get_db),
):
    svc = CompanyMapService(db)
    rows, total = svc.list(user.tenant_id, search=search.strip(), sort=sort,
                           desc=order == "desc", page=page, page_size=pageSize)
    return CompanyMapPage(data=[_item(r, svc.problems(user.tenant_id, r)) for r in rows],
                          total=total, page=page, pageSize=pageSize)


@router.post("/companies", response_model=CompanyMapCreated, status_code=201)
def create_company(
    body: CompanyMapCreate,
    user: User = Depends(require_permission(MANAGE)),
    db: Session = Depends(get_db),
):
    svc = CompanyMapService(db)
    try:
        cmap, secret = svc.create(user.tenant_id, body.companyCode, body.ecohubUrl)
    except RelayError as exc:
        _raise(exc)
    return CompanyMapCreated(item=_item(cmap, svc.problems(user.tenant_id, cmap)), ecohubSecret=secret)


@router.get("/companies/{map_id}", response_model=CompanyMapItem)
def get_company(map_id: str, user: User = Depends(require_permission(READ)), db: Session = Depends(get_db)):
    svc = CompanyMapService(db)
    try:
        cmap = svc.get(user.tenant_id, map_id)
    except RelayError as exc:
        _raise(exc)
    return _item(cmap, svc.problems(user.tenant_id, cmap))


@router.patch("/companies/{map_id}", response_model=CompanyMapItem)
def update_company(
    map_id: str,
    body: CompanyMapUpdate,
    user: User = Depends(require_permission(MANAGE)),
    db: Session = Depends(get_db),
):
    svc = CompanyMapService(db)
    try:
        cmap = svc.update(user.tenant_id, map_id, body.model_dump(exclude_none=True))
    except RelayError as exc:
        _raise(exc)
    return _item(cmap, svc.problems(user.tenant_id, cmap))


@router.post("/companies/{map_id}/rotate-secret", response_model=CompanyMapCreated)
def rotate_secret(map_id: str, user: User = Depends(require_permission(MANAGE)), db: Session = Depends(get_db)):
    svc = CompanyMapService(db)
    try:
        cmap, secret = svc.rotate_secret(user.tenant_id, map_id)
    except RelayError as exc:
        _raise(exc)
    return CompanyMapCreated(item=_item(cmap, svc.problems(user.tenant_id, cmap)), ecohubSecret=secret)


@router.post("/companies/bulk-delete", response_model=BulkResult)
def delete_companies(body: BulkIds, user: User = Depends(require_permission(MANAGE)), db: Session = Depends(get_db)):
    return BulkResult(**CompanyMapService(db).delete(user.tenant_id, body.ids))


@router.get("/deliveries", response_model=DeliveryPage)
def list_deliveries(
    page: int = Query(0, ge=0),
    pageSize: int = Query(25, ge=1, le=200),
    search: str = "",
    sort: str = "createdAt",
    order: str = "desc",
    mapId: List[str] = Query(default=[]),
    status: List[str] = Query(default=[]),
    kind: List[str] = Query(default=[]),
    user: User = Depends(require_permission(READ)),
    db: Session = Depends(get_db),
):
    svc = RelayService(db)
    rows, total = svc.repo.list_deliveries(
        user.tenant_id, map_ids=mapId, statuses=status, kinds=kind, search=search.strip(),
        sort=sort, desc=order == "desc", page=page, page_size=pageSize,
    )
    codes = {m.id: m.company_code for m in svc.repo.maps_by_ids(user.tenant_id, list({r.map_id for r in rows}))}
    return DeliveryPage(data=[_delivery(r, codes.get(r.map_id, "")) for r in rows],
                        total=total, page=page, pageSize=pageSize)


@router.post("/deliveries/send", response_model=BulkResult)
def send_deliveries(body: BulkIds, user: User = Depends(require_permission(MANAGE)), db: Session = Depends(get_db)):
    return BulkResult(**RelayService(db).send_now(user.tenant_id, body.ids))


def _delivery(row: EvDelivery, company_code: str) -> DeliveryItem:
    return DeliveryItem(
        id=row.id, mapId=row.map_id, companyCode=company_code, kind=row.kind,
        eventCode=row.event_code, orderRef=row.order_ref, status=row.status,
        attempts=row.attempts or 0, lastError=row.last_error, lastAttemptAt=row.last_attempt_at,
        sentAt=row.sent_at, createdAt=row.created_at,
    )
