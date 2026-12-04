"""Company -> tenant map (admin). Tenant-scoped; the EcoHub secret is minted
here and returned ONCE (create + rotate), stored Fernet-encrypted."""
from typing import Dict, List, Optional, Sequence, Tuple

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.services.url_guard import UrlGuardError as OutboundUrlError
from app.services.url_guard import validate_public_https_url
from app.secrets import encrypt_secret

from .. import signing
from ..models import EvCompanyMap
from ..repositories import RelayRepository
from .relay_service import RelayError, RelayService


class CompanyMapService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = RelayRepository(db)

    @staticmethod
    def _check_url(url: str) -> str:
        url = (url or "").strip()
        if not url:
            return ""
        try:
            return validate_public_https_url(url, subject="EcoHub address")
        except OutboundUrlError as exc:
            raise RelayError(422, "invalid_url", str(exc))

    def problems(self, tenant_id: str, cmap: EvCompanyMap) -> List[str]:
        """What stops a switched-on send from working - shown next to the row
        so a switch is never silently on but unable to send."""
        out: List[str] = []
        if RelayService(self.db).crm_install(tenant_id) is None:
            out.append("Connect the CRM under Settings > Integrations.")
        if not cmap.ecohub_url:
            out.append("Add the EcoHub address.")
        return out

    def list(self, tenant_id: str, **kw) -> Tuple[List[EvCompanyMap], int]:
        return self.repo.list_maps(tenant_id, **kw)

    def get(self, tenant_id: str, map_id: str) -> EvCompanyMap:
        cmap = self.repo.get_map(tenant_id, map_id)
        if cmap is None:
            raise RelayError(404, "not_found", "Company link not found.")
        return cmap

    def create(self, tenant_id: str, company_code: str, ecohub_url: str) -> Tuple[EvCompanyMap, str]:
        if self.repo.get_map_by_company(tenant_id, company_code) is not None:
            raise RelayError(409, "already_linked", f"Company {company_code} is already linked.")
        secret = signing.new_secret()
        cmap = EvCompanyMap(
            tenant_id=tenant_id,
            company_code=company_code,
            ecohub_url=self._check_url(ecohub_url),
            ecohub_secret_enc=encrypt_secret({"secret": secret}),
            send_to_ecohub=False,
            send_wins_to_crm=False,
        )
        self.db.add(cmap)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise RelayError(409, "already_linked", f"Company {company_code} is already linked.")
        self.db.refresh(cmap)
        return cmap, secret

    def update(self, tenant_id: str, map_id: str, changes: Dict) -> EvCompanyMap:
        cmap = self.get(tenant_id, map_id)
        if changes.get("ecohubUrl") is not None:
            cmap.ecohub_url = self._check_url(changes["ecohubUrl"])
        if changes.get("sendToEcohub") is not None:
            cmap.send_to_ecohub = bool(changes["sendToEcohub"])
        if changes.get("sendWinsToCrm") is not None:
            cmap.send_wins_to_crm = bool(changes["sendWinsToCrm"])
        self.db.commit()
        self.db.refresh(cmap)
        return cmap

    def rotate_secret(self, tenant_id: str, map_id: str) -> Tuple[EvCompanyMap, str]:
        cmap = self.get(tenant_id, map_id)
        secret = signing.new_secret()
        cmap.ecohub_secret_enc = encrypt_secret({"secret": secret})
        self.db.commit()
        self.db.refresh(cmap)
        return cmap, secret

    def delete(self, tenant_id: str, ids: Sequence[str]) -> Dict[str, int]:
        removed = self.repo.delete_maps(tenant_id, list(dict.fromkeys(ids)))
        self.db.commit()
        return {"done": removed, "skipped": len(set(ids)) - removed}
