"""Pure SQLAlchemy queries. Every tenant-facing query takes ``tenant_id``.

The ONE deliberately cross-tenant lookup is ``maps_for_company`` - an inbound
CRM call names a company code, never a tenant (the CRM stores no tenant ids).
Its result is only ever used to pick candidate signing secrets; nothing is read
or written for a tenant until that tenant's own secret verifies the request.
"""
from typing import List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from .models import EvCompanyMap, EvDelivery, EvSignal, EvStanding, EvWin


class RelayRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ── company maps ─────────────────────────────────────────────────────────
    def maps_for_company(self, company_code: str) -> List[EvCompanyMap]:
        return (
            self.db.query(EvCompanyMap)
            .filter(EvCompanyMap.company_code == company_code)
            .order_by(EvCompanyMap.created_at.asc(), EvCompanyMap.id.asc())
            .all()
        )

    def map_by_id_unscoped(self, map_id: str) -> Optional[EvCompanyMap]:
        """EcoHub intake only: the path names the map; the caller MUST verify
        the request against this map's own secret before using it."""
        return self.db.query(EvCompanyMap).filter(EvCompanyMap.id == map_id).first()

    def get_map(self, tenant_id: str, map_id: str) -> Optional[EvCompanyMap]:
        return (
            self.db.query(EvCompanyMap)
            .filter(EvCompanyMap.tenant_id == tenant_id, EvCompanyMap.id == map_id)
            .first()
        )

    def get_map_by_company(self, tenant_id: str, company_code: str) -> Optional[EvCompanyMap]:
        return (
            self.db.query(EvCompanyMap)
            .filter(EvCompanyMap.tenant_id == tenant_id, EvCompanyMap.company_code == company_code)
            .first()
        )

    def maps_by_ids(self, tenant_id: str, ids: Sequence[str]) -> List[EvCompanyMap]:
        if not ids:
            return []
        return (
            self.db.query(EvCompanyMap)
            .filter(EvCompanyMap.tenant_id == tenant_id, EvCompanyMap.id.in_(list(ids)))
            .all()
        )

    def list_maps(
        self, tenant_id: str, *, search: str, sort: str, desc: bool, page: int, page_size: int
    ) -> Tuple[List[EvCompanyMap], int]:
        q = self.db.query(EvCompanyMap).filter(EvCompanyMap.tenant_id == tenant_id)
        if search:
            like = f"%{search.lower()}%"
            q = q.filter(EvCompanyMap.company_code.ilike(like) | EvCompanyMap.ecohub_url.ilike(like))
        total = q.count()
        col = {
            "companyCode": EvCompanyMap.company_code,
            "ecohubUrl": EvCompanyMap.ecohub_url,
            "sendToEcohub": EvCompanyMap.send_to_ecohub,
            "sendWinsToCrm": EvCompanyMap.send_wins_to_crm,
            "createdAt": EvCompanyMap.created_at,
            "updatedAt": EvCompanyMap.updated_at,
        }.get(sort, EvCompanyMap.company_code)
        q = q.order_by(col.desc() if desc else col.asc(), EvCompanyMap.id.asc())
        return q.offset(page * page_size).limit(page_size).all(), total

    def delete_maps(self, tenant_id: str, ids: Sequence[str]) -> int:
        """Set-based bulk delete of maps AND their rows (one statement per table)."""
        maps = self.maps_by_ids(tenant_id, ids)
        if not maps:
            return 0
        map_ids = [m.id for m in maps]
        codes = [m.company_code for m in maps]
        self.db.query(EvDelivery).filter(
            EvDelivery.tenant_id == tenant_id, EvDelivery.map_id.in_(map_ids)
        ).delete(synchronize_session=False)
        for model in (EvWin, EvStanding, EvSignal):
            self.db.query(model).filter(
                model.tenant_id == tenant_id, model.company_code.in_(codes)
            ).delete(synchronize_session=False)
        self.db.query(EvCompanyMap).filter(
            EvCompanyMap.tenant_id == tenant_id, EvCompanyMap.id.in_(map_ids)
        ).delete(synchronize_session=False)
        return len(map_ids)

    # ── signals ──────────────────────────────────────────────────────────────
    def get_signal(self, tenant_id: str, signal_id: str) -> Optional[EvSignal]:
        return (
            self.db.query(EvSignal)
            .filter(EvSignal.tenant_id == tenant_id, EvSignal.signal_id == signal_id)
            .first()
        )

    # ── standing ─────────────────────────────────────────────────────────────
    def get_standing(self, tenant_id: str, company_code: str, event_code: str) -> Optional[EvStanding]:
        return (
            self.db.query(EvStanding)
            .filter(
                EvStanding.tenant_id == tenant_id,
                EvStanding.company_code == company_code,
                EvStanding.event_code == event_code,
            )
            .first()
        )

    # ── wins ─────────────────────────────────────────────────────────────────
    def wins_by_order_refs(self, tenant_id: str, company_code: str, refs: Sequence[str]) -> List[EvWin]:
        if not refs:
            return []
        return (
            self.db.query(EvWin)
            .filter(
                EvWin.tenant_id == tenant_id,
                EvWin.company_code == company_code,
                EvWin.order_ref.in_(list(refs)),
            )
            .all()
        )

    # ── deliveries ───────────────────────────────────────────────────────────
    def deliveries_by_ids(self, tenant_id: str, ids: Sequence[str]) -> List[EvDelivery]:
        if not ids:
            return []
        return (
            self.db.query(EvDelivery)
            .filter(EvDelivery.tenant_id == tenant_id, EvDelivery.id.in_(list(ids)))
            .all()
        )

    def open_win_deliveries(self, tenant_id: str, map_id: str, refs: Sequence[str]) -> List[EvDelivery]:
        """Not-yet-sent win deliveries for these orders - reused, never duplicated."""
        if not refs:
            return []
        return (
            self.db.query(EvDelivery)
            .filter(
                EvDelivery.tenant_id == tenant_id,
                EvDelivery.map_id == map_id,
                EvDelivery.kind == "win",
                EvDelivery.order_ref.in_(list(refs)),
                EvDelivery.status != "SENT",
            )
            .all()
        )

    def list_deliveries(
        self,
        tenant_id: str,
        *,
        map_ids: Sequence[str],
        statuses: Sequence[str],
        kinds: Sequence[str],
        search: str,
        sort: str,
        desc: bool,
        page: int,
        page_size: int,
    ) -> Tuple[List[EvDelivery], int]:
        q = self.db.query(EvDelivery).filter(EvDelivery.tenant_id == tenant_id)
        if map_ids:
            q = q.filter(EvDelivery.map_id.in_(list(map_ids)))
        if statuses:
            q = q.filter(EvDelivery.status.in_(list(statuses)))
        if kinds:
            q = q.filter(EvDelivery.kind.in_(list(kinds)))
        if search:
            like = f"%{search.lower()}%"
            q = q.filter(EvDelivery.event_code.ilike(like) | EvDelivery.order_ref.ilike(like))
        total = q.count()
        col = {
            "kind": EvDelivery.kind,
            "eventCode": EvDelivery.event_code,
            "orderRef": EvDelivery.order_ref,
            "status": EvDelivery.status,
            "attempts": EvDelivery.attempts,
            "lastAttemptAt": EvDelivery.last_attempt_at,
            "sentAt": EvDelivery.sent_at,
            "createdAt": EvDelivery.created_at,
        }.get(sort, EvDelivery.created_at)
        q = q.order_by(col.desc() if desc else col.asc(), EvDelivery.id.asc())
        return q.offset(page * page_size).limit(page_size).all(), total
