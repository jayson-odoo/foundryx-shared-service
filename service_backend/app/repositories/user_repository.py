"""User repository - pure SQLAlchemy queries, all tenant-scoped.

No business logic here; no HTTP concerns. Every lookup is bounded by `tenant_id`
so one tenant can never read another's rows (multi-tenancy groundwork, BL-004).
"""
from datetime import datetime, timezone
from typing import List, Optional, Set, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.tenant import DEFAULT_TENANT_ID
from app.models.user import User, UserStatus

# Sortable list columns (frontend column id -> User column).
_SORT_COLUMNS = {
    "user": User.name,
    "name": User.name,
    "email": User.email,
    "status": User.status,
    "joined": User.created_at,
    "lastSignIn": User.last_sign_in_at,
}


class UserRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_email(
        self, email: str, tenant_id: str = DEFAULT_TENANT_ID
    ) -> Optional[User]:
        return (
            self.db.query(User)
            .filter(
                User.tenant_id == tenant_id,
                User.email == email,
                User.is_trashed.is_(False),
            )
            .first()
        )

    def get_by_id(
        self,
        user_id: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        include_trashed: bool = False,
    ) -> Optional[User]:
        q = self.db.query(User).filter(
            User.tenant_id == tenant_id,
            User.id == user_id,
        )
        if not include_trashed:
            q = q.filter(User.is_trashed.is_(False))
        return q.first()

    def get_many(self, ids: List[str], tenant_id: str) -> List[User]:
        """Untrashed users among ``ids`` in ONE tenant-scoped query."""
        if not ids:
            return []
        return (
            self.db.query(User)
            .filter(User.tenant_id == tenant_id, User.id.in_(list(ids)), User.is_trashed.is_(False))
            .all()
        )

    def exists_by_email(
        self,
        email: str,
        tenant_id: str = DEFAULT_TENANT_ID,
        include_trashed: bool = False,
    ) -> bool:
        """`include_trashed=True` mirrors uq_users_tenant_email, which covers
        trashed rows too - uniqueness guards must check the constraint's full
        scope or the flush 500s where a clean 409 was intended."""
        if not include_trashed:
            return self.get_by_email(email, tenant_id) is not None
        return (
            self.db.query(User.id)
            .filter(User.tenant_id == tenant_id, User.email == email)
            .first()
            is not None
        )

    def list(
        self,
        tenant_id: str = DEFAULT_TENANT_ID,
        *,
        page: int = 0,
        page_size: int = 25,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        filter_clause=None,
        status_view: str = "active",
    ) -> Tuple[List[User], int]:
        """Server-side list: search + filter + sort + paginate. Returns (rows, total)."""
        q = self.db.query(User).filter(User.tenant_id == tenant_id)
        q = q.filter(User.is_trashed.is_(status_view == "trashed"))

        if search and search.strip():
            term = f"%{search.strip()}%"
            q = q.filter(or_(User.name.ilike(term), User.email.ilike(term)))

        if filter_clause is not None:
            q = q.filter(filter_clause)

        total = q.count()

        column = _SORT_COLUMNS.get(sort_by or "", User.created_at)
        q = q.order_by(column.desc() if sort_dir == "desc" else column.asc())
        # Stable tiebreak so pagination + record-nav are deterministic.
        q = q.order_by(User.id.asc())

        rows = q.offset(page * page_size).limit(page_size).all()
        return rows, total

    def add(self, user: User) -> User:
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def save(self, user: User) -> User:
        self.db.add(user)
        self.db.commit()
        self.db.refresh(user)
        return user

    def active_admin_ids(self, tenant_id: str, admin_role_name: str) -> Set[str]:
        """Ids of the tenant's ACTIVE, untrashed users holding its system
        Admin role (FOSS-25 last-Admin guard). Role and user both tenant-scoped."""
        from app.models.role import Role, user_roles

        rows = (
            self.db.query(User.id)
            .join(user_roles, user_roles.c.user_id == User.id)
            .join(Role, Role.id == user_roles.c.role_id)
            .filter(
                User.tenant_id == tenant_id,
                Role.tenant_id == tenant_id,
                Role.name == admin_role_name,
                Role.is_system.is_(True),
                User.status == UserStatus.ACTIVE.value,
                User.is_trashed.is_(False),
            )
            # Lock the Admin rows (Postgres; a no-op on SQLite) in one order, so
            # two requests removing each other's Admin cannot both see "one
            # left": the second waits and re-reads after the first commits.
            .order_by(User.id)
            .with_for_update(of=User)
            .all()
        )
        return {r[0] for r in rows}

    def set_trashed(self, ids: List[str], tenant_id: str, trashed: bool) -> None:
        if not ids:
            return
        self.db.query(User).filter(
            User.tenant_id == tenant_id, User.id.in_(ids)
        ).update(
            # Trashing ends every live session; a later restore must not revive
            # tokens issued before it.
            {User.is_trashed: trashed, User.tokens_valid_after: datetime.now(timezone.utc)}
            if trashed
            else {User.is_trashed: trashed},
            synchronize_session=False,
        )
        self.db.commit()

    def rollback(self) -> None:
        self.db.rollback()

    def touch_last_sign_in(self, user: User) -> None:
        user.last_sign_in_at = datetime.now(timezone.utc)
        self.db.add(user)
        self.db.commit()

    def users_with_permission(self, tenant_id: str, permission_key: str) -> List[User]:
        """Active, non-trashed users of THIS tenant holding ``permission_key``
        through a role of this same tenant (notification recipients). The one
        shared form of the query modules used to copy."""
        from app.models.permission import Permission
        from app.models.role import Role

        return (
            self.db.query(User)
            .join(User.roles)
            .filter(
                User.tenant_id == tenant_id,
                User.is_trashed.is_(False),
                User.status == "ACTIVE",
                Role.tenant_id == tenant_id,
                Role.permissions.any(Permission.key == permission_key),
            )
            .distinct()
            .all()
        )
