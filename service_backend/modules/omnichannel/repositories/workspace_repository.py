"""Workspace repository - tenant-scoped queries + membership. Pure SQLAlchemy."""
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.tenant import DEFAULT_TENANT_ID
from app.models.user import User
from ..models import Channel, Workspace, WorkspaceMember

_SORT = {"name": Workspace.name, "created": Workspace.created_at}

# FOSS-30 / #445 section 4: ``workspace_members`` rows written before a3078f11
# may name a user of ANOTHER tenant. Every membership read joins the user and
# keeps only rows whose user lives in the row's own tenant, so such a row never
# counts as membership (no destructive cleanup needed).
_SAME_TENANT_USER = (User.id == WorkspaceMember.user_id) & (User.tenant_id == WorkspaceMember.tenant_id)


class WorkspaceRepository:
    def __init__(self, db: Session):
        self.db = db

    def paginate(
        self,
        tenant_id: str = DEFAULT_TENANT_ID,
        *,
        page: int = 0,
        page_size: int = 25,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        trashed: bool = False,
    ) -> Tuple[List[Workspace], int]:
        q = self.db.query(Workspace).filter(
            Workspace.tenant_id == tenant_id, Workspace.is_trashed.is_(trashed)
        )
        if search and search.strip():
            q = q.filter(Workspace.name.ilike(f"%{search.strip()}%"))
        total = q.count()
        col = _SORT.get(sort_by or "", Workspace.created_at)
        q = q.order_by(col.desc() if sort_dir == "desc" else col.asc(), Workspace.id.asc())
        rows = q.offset(page * page_size).limit(page_size).all()
        return rows, total

    def all_scoped(self, tenant_id: str, *, trashed: bool = False) -> List[Workspace]:
        return (
            self.db.query(Workspace)
            .filter(Workspace.tenant_id == tenant_id, Workspace.is_trashed.is_(trashed))
            .order_by(Workspace.created_at.desc(), Workspace.id.asc())
            .all()
        )

    def get_by_id(self, ws_id: str, tenant_id: str = DEFAULT_TENANT_ID) -> Optional[Workspace]:
        return (
            self.db.query(Workspace)
            .filter(Workspace.tenant_id == tenant_id, Workspace.id == ws_id)
            .first()
        )

    def get_in_client_app(
        self, ws_id: str, tenant_id: str, client_app_id: str
    ) -> Optional[Workspace]:
        """The tenant's workspace if it belongs to this client app."""
        return (
            self.db.query(Workspace)
            .filter(
                Workspace.tenant_id == tenant_id,
                Workspace.id == ws_id,
                Workspace.client_app_id == client_app_id,
            )
            .first()
        )

    def get_live_by_external_ref(
        self, tenant_id: str, external_ref: str, client_app_id: str
    ) -> Optional[Workspace]:
        """The client app's live (not trashed) workspace for a partner
        organisation id."""
        return (
            self.db.query(Workspace)
            .filter(
                Workspace.tenant_id == tenant_id,
                Workspace.external_ref == external_ref,
                Workspace.is_trashed.is_(False),
                Workspace.client_app_id == client_app_id,
            )
            .order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .first()
        )

    def paginate_live_by_external_ref(
        self,
        tenant_id: str,
        external_ref: Optional[str],
        client_app_id: str,
        *,
        page: int,
        page_size: int,
    ) -> Tuple[List[Workspace], int]:
        """The client app's live workspaces, oldest first, optionally one
        partner organisation id only."""
        q = self.db.query(Workspace).filter(
            Workspace.tenant_id == tenant_id,
            Workspace.is_trashed.is_(False),
            Workspace.client_app_id == client_app_id,
        )
        if external_ref is not None:
            q = q.filter(Workspace.external_ref == external_ref)
        total = q.count()
        rows = (
            q.order_by(Workspace.created_at.asc(), Workspace.id.asc())
            .offset(page * page_size)
            .limit(page_size)
            .all()
        )
        return rows, total

    def get_many(self, ids: List[str], tenant_id: str = DEFAULT_TENANT_ID) -> List[Workspace]:
        if not ids:
            return []
        return (
            self.db.query(Workspace)
            .filter(Workspace.tenant_id == tenant_id, Workspace.id.in_(ids))
            .all()
        )

    def channel_counts(self, ws_ids: List[str]) -> Dict[str, int]:
        if not ws_ids:
            return {}
        rows = (
            self.db.query(Channel.workspace_id, func.count())
            .filter(Channel.workspace_id.in_(ws_ids), Channel.is_trashed.is_(False))
            .group_by(Channel.workspace_id)
            .all()
        )
        return {wid: c for wid, c in rows}

    def member_counts(self, ws_ids: List[str]) -> Dict[str, int]:
        if not ws_ids:
            return {}
        rows = (
            self.db.query(WorkspaceMember.workspace_id, func.count())
            .join(User, _SAME_TENANT_USER)
            .filter(WorkspaceMember.workspace_id.in_(ws_ids))
            .group_by(WorkspaceMember.workspace_id)
            .all()
        )
        return {wid: c for wid, c in rows}

    # ---- members ----
    def members(
        self, workspace_id: str, tenant_id: str, search: Optional[str] = None
    ) -> List[Tuple[WorkspaceMember, User]]:
        q = (
            self.db.query(WorkspaceMember, User)
            .join(User, User.id == WorkspaceMember.user_id)
            .filter(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.tenant_id == tenant_id,
                User.tenant_id == tenant_id,
                User.is_trashed.is_(False),
            )
        )
        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.filter(or_(User.name.ilike(term), User.email.ilike(term)))
        return q.order_by(WorkspaceMember.created_at.desc()).all()

    def list_assignable(
        self, workspace_id: str, tenant_id: str, search: Optional[str] = None
    ) -> List[User]:
        taken = select(WorkspaceMember.user_id).where(
            WorkspaceMember.workspace_id == workspace_id
        )
        q = self.db.query(User).filter(
            User.tenant_id == tenant_id,
            User.is_trashed.is_(False),
            User.id.notin_(taken),
        )
        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.filter(or_(User.name.ilike(term), User.email.ilike(term)))
        return q.order_by(User.name.asc()).all()

    def member_exists(self, workspace_id: str, user_id: str) -> bool:
        return (
            self.db.query(WorkspaceMember.id)
            .join(User, _SAME_TENANT_USER)
            .filter(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
            .first()
            is not None
        )

    def member_ids_subset(self, workspace_id: str, user_ids: List[str]) -> set:
        """Batched `member_exists` (review round 1, finding 10) - ONE query
        for a whole roster instead of one `member_exists` call per member.
        Returns the subset of `user_ids` that ARE `WorkspaceMember`s of this
        workspace."""
        if not user_ids:
            return set()
        rows = (
            self.db.query(WorkspaceMember.user_id)
            .join(User, _SAME_TENANT_USER)
            .filter(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id.in_(user_ids),
            )
            .all()
        )
        return {r[0] for r in rows}

    def tenant_user_ids(self, tenant_id: str, user_ids: List[str]) -> set:
        """The ids among ``user_ids`` of live users in this tenant."""
        if not user_ids:
            return set()
        rows = (
            self.db.query(User.id)
            .filter(
                User.tenant_id == tenant_id,
                User.id.in_(user_ids),
                User.is_trashed.is_(False),
            )
            .all()
        )
        return {r[0] for r in rows}

    def add_member(self, workspace_id: str, tenant_id: str, user_id: str) -> None:
        self.db.add(
            WorkspaceMember(tenant_id=tenant_id, workspace_id=workspace_id, user_id=user_id)
        )

    def remove_member(self, workspace_id: str, user_id: str) -> None:
        self.db.query(WorkspaceMember).filter(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == user_id,
        ).delete()

    def get_member_assigned_at(self, workspace_id: str, user_id: str) -> Optional[datetime]:
        row = (
            self.db.query(WorkspaceMember.created_at)
            .filter(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
            )
            .first()
        )
        return row[0] if row else None
