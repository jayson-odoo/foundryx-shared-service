"""Workspace business logic - tenant-scoped. Routers stay thin; this owns rules
(default-workspace protection, status resolution, membership)."""
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.tenant import DEFAULT_TENANT_ID
from app.models.user import User
from ..models import Workspace
from ..repositories.workspace_repository import WorkspaceRepository
from ..schemas import (
    MemberCandidateItem,
    WorkspaceCreate,
    WorkspaceItem,
    WorkspaceMemberItem,
    WorkspaceUpdate,
)
from . import statuses


class WorkspaceNotFound(Exception):
    pass


class DefaultWorkspaceProtected(Exception):
    pass


class WorkspaceMemberNotInTenant(Exception):
    """A user id to add is not a live user of the workspace's tenant."""


class WorkspaceExternalRefInUse(Exception):
    def __init__(self, workspace_id: str):
        super().__init__(workspace_id)
        self.workspace_id = workspace_id


class WorkspaceService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = WorkspaceRepository(db)

    # ---- helpers ----
    def _item(self, ws: Workspace, status_map, channel_counts, member_counts) -> WorkspaceItem:
        return WorkspaceItem(
            id=ws.id,
            tenantId=ws.tenant_id,
            name=ws.name,
            status=status_map.get(ws.status_id, "ACTIVE"),
            channelCount=channel_counts.get(ws.id, 0),
            memberCount=member_counts.get(ws.id, 0),
            isDefault=ws.is_default,
            isTrashed=ws.is_trashed,
            createdAt=ws.created_at,
            updatedAt=ws.updated_at,
        )

    def _items(self, rows: List[Workspace], tenant_id: str) -> List[WorkspaceItem]:
        ids = [w.id for w in rows]
        smap = statuses.id_to_key_map(self.db, tenant_id)
        cc = self.repo.channel_counts(ids)
        mc = self.repo.member_counts(ids)
        return [self._item(w, smap, cc, mc) for w in rows]

    # ---- guard ----
    def get_or_404(self, ws_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> Workspace:
        """Uniform tenant-scoped workspace guard for sibling routers
        (`contact_fields`, `contact_tags`, `lifecycle`) - the ONE place that
        checks a workspace exists in this tenant, so no router does its own
        `db.query(Workspace)` (review round 1, finding 3)."""
        ws = self.repo.get_by_id(ws_id, tenant_id)
        if ws is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Workspace not found.")
        return ws

    # ---- reads ----
    def list(
        self,
        tenant_id: str = DEFAULT_TENANT_ID,
        *,
        page: int = 0,
        page_size: int = 25,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        status_view: str = "active",
    ) -> Tuple[List[WorkspaceItem], int]:
        rows, total = self.repo.paginate(
            tenant_id,
            page=page,
            page_size=page_size,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            trashed=status_view == "trashed",
        )
        return self._items(rows, tenant_id), total

    def get(self, ws_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> WorkspaceItem:
        ws = self.repo.get_by_id(ws_id, tenant_id)
        if ws is None:
            raise WorkspaceNotFound()
        return self._items([ws], tenant_id)[0]

    def get_at(
        self, index: int, tenant_id: str = DEFAULT_TENANT_ID, *, status_view: str = "active",
        search: Optional[str] = None, sort_by: Optional[str] = None, sort_dir: str = "asc",
    ) -> Tuple[Optional[WorkspaceItem], int]:
        rows, total = self.repo.paginate(
            tenant_id, page=0, page_size=10_000, search=search, sort_by=sort_by,
            sort_dir=sort_dir, trashed=status_view == "trashed",
        )
        if index < 0 or index >= len(rows):
            return None, total
        return self._items([rows[index]], tenant_id)[0], total

    # ---- writes ----
    def create(self, payload: WorkspaceCreate, tenant_id: str = DEFAULT_TENANT_ID) -> WorkspaceItem:
        """The dashboard path: the workspace joins the client app named after
        it (trimmed, case-insensitive), created when missing, same unit of
        work; never the tenant's default by default."""
        from .client_app_service import ClientAppService

        apps = ClientAppService(self.db)
        client_app = apps.find_or_create_by_name(tenant_id, payload.name, created_by="dashboard")
        # Keep "exactly one default per tenant" for a tenant that had none.
        apps.ensure_default(tenant_id)
        return self._create(payload, tenant_id, None, client_app.id)

    def create_with_external_ref(
        self, payload: WorkspaceCreate, tenant_id: str, external_ref: str, client_app_id: str
    ) -> WorkspaceItem:
        """The partner path (S7): the same create, in the calling key's client
        app, also stamping the partner's organisation id. A live duplicate in
        that client app raises IntegrityError at the flush (partial unique
        index), before anything is committed."""
        return self._create(payload, tenant_id, external_ref, client_app_id)

    def _create(
        self,
        payload: WorkspaceCreate,
        tenant_id: str,
        external_ref: Optional[str],
        client_app_id: str,
    ) -> WorkspaceItem:
        statuses.ensure_statuses(self.db, tenant_id)
        ws = Workspace(
            tenant_id=tenant_id,
            client_app_id=client_app_id,
            name=payload.name.strip(),
            status_id=statuses.status_id_for(self.db, tenant_id, "WORKSPACE", payload.status),
            is_default=False,
            is_trashed=False,
            external_ref=external_ref,
        )
        self.db.add(ws)
        self.db.flush()
        # Materialize the contact-lifecycle graph in the SAME unit of work
        # (plan 25 S2, AC-CDM-14) - a workspace never exists without one.
        from .lifecycle_service import materialize_for_workspace

        materialize_for_workspace(self.db, ws)
        # Seed the four default close reasons, same unit of work (plan 27 A3,
        # S2, AC-IVE-27) - a workspace never exists without them either.
        from .close_reason_service import CloseReasonService

        CloseReasonService(self.db).seed_for_workspace(ws.id, tenant_id)
        self.db.commit()
        self.db.refresh(ws)
        return self._items([ws], tenant_id)[0]

    def update(
        self, ws_id: str, payload: WorkspaceUpdate, tenant_id: str = DEFAULT_TENANT_ID
    ) -> WorkspaceItem:
        ws = self.repo.get_by_id(ws_id, tenant_id)
        if ws is None:
            raise WorkspaceNotFound()
        if payload.name is not None:
            ws.name = payload.name.strip()
        if payload.status is not None:
            ws.status_id = statuses.status_id_for(self.db, tenant_id, "WORKSPACE", payload.status)
        self.db.commit()
        self.db.refresh(ws)
        return self._items([ws], tenant_id)[0]

    def trash(self, ids: List[str], tenant_id: str = DEFAULT_TENANT_ID) -> None:
        for ws in self.repo.get_many(ids, tenant_id):
            if ws.is_default:
                raise DefaultWorkspaceProtected()
            ws.is_trashed = True
        self.db.commit()

    def restore(self, ids: List[str], tenant_id: str = DEFAULT_TENANT_ID) -> None:
        rows = self.repo.get_many(ids, tenant_id)
        self._assert_external_refs_free(rows, tenant_id)
        for ws in rows:
            ws.is_trashed = False
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            self._assert_external_refs_free(rows, tenant_id)
            raise

    def _assert_external_refs_free(self, rows: List[Workspace], tenant_id: str) -> None:
        """A trashed partner workspace can come back only while no other live
        workspace of its client app holds its ``external_ref``."""
        claimed: Dict[Tuple[Optional[str], str], str] = {}
        for ws in sorted(rows, key=lambda w: w.id):
            if not ws.is_trashed or ws.external_ref is None:
                continue
            key = (ws.client_app_id, ws.external_ref)
            if key in claimed:
                raise WorkspaceExternalRefInUse(ws.id)
            live = self.repo.get_live_by_external_ref(
                tenant_id, ws.external_ref, ws.client_app_id
            )
            if live is not None and live.id != ws.id:
                raise WorkspaceExternalRefInUse(ws.id)
            claimed[key] = ws.id

    # ---- members ----
    def members(
        self, ws_id: str, tenant_id: str = DEFAULT_TENANT_ID, search: Optional[str] = None
    ) -> List[WorkspaceMemberItem]:
        if self.repo.get_by_id(ws_id, tenant_id) is None:
            raise WorkspaceNotFound()
        out: List[WorkspaceMemberItem] = []
        for member, user in self.repo.members(ws_id, tenant_id, search):
            out.append(
                WorkspaceMemberItem(
                    id=member.id,
                    userId=user.id,
                    name=user.name,
                    email=user.email,
                    status=user.status,
                    assignedAt=member.created_at,
                )
            )
        return out

    def list_assignable(
        self, ws_id: str, tenant_id: str = DEFAULT_TENANT_ID, search: Optional[str] = None
    ) -> List[MemberCandidateItem]:
        if self.repo.get_by_id(ws_id, tenant_id) is None:
            raise WorkspaceNotFound()
        users: List[User] = self.repo.list_assignable(ws_id, tenant_id, search)
        return [
            MemberCandidateItem(userId=u.id, name=u.name, email=u.email, status=u.status)
            for u in users
        ]

    def assign_members(
        self, ws_id: str, user_ids: List[str], tenant_id: str = DEFAULT_TENANT_ID
    ) -> None:
        if self.repo.get_by_id(ws_id, tenant_id) is None:
            raise WorkspaceNotFound()
        if set(user_ids) - self.repo.tenant_user_ids(tenant_id, list(user_ids)):
            raise WorkspaceMemberNotInTenant()
        for uid in user_ids:
            if not self.repo.member_exists(ws_id, uid):
                self.repo.add_member(ws_id, tenant_id, uid)
        self.db.commit()

    def remove_member(self, ws_id: str, user_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> None:
        if self.repo.get_by_id(ws_id, tenant_id) is None:
            raise WorkspaceNotFound()
        self.repo.remove_member(ws_id, user_id)
        self.db.commit()
