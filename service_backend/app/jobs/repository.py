"""Background-job repository (sprint-4/10) - pure SQLAlchemy, tenant-scoped."""
from datetime import datetime, timezone
from typing import Collection, Iterable, List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models.background_job import (
    JOB_RUNNING,
    JOB_TERMINAL_STATUSES,
    BackgroundJob,
)


class BackgroundJobRepository:
    def __init__(self, db: Session):
        self.db = db

    def add(self, job: BackgroundJob) -> BackgroundJob:
        self.db.add(job)
        self.db.flush()
        return job

    def get(
        self, tenant_id: str, job_id: str, *, types: Optional[Collection[str]] = None
    ) -> Optional[BackgroundJob]:
        q = self.db.query(BackgroundJob).filter(
            BackgroundJob.tenant_id == tenant_id, BackgroundJob.id == job_id
        )
        if types is not None:
            q = q.filter(BackgroundJob.type.in_(list(types)))
        return q.first()

    def get_unscoped(self, job_id: str) -> Optional[BackgroundJob]:
        """For the worker - it re-scopes inside the job's tenant."""
        return self.db.query(BackgroundJob).filter(BackgroundJob.id == job_id).first()

    def list(
        self,
        tenant_id: str,
        *,
        job_type: Optional[str] = None,
        status: Optional[str] = None,
        page: int = 0,
        page_size: int = 25,
        types: Optional[Collection[str]] = None,
        search_types: Optional[Collection[str]] = None,
        search_statuses: Optional[Collection[str]] = None,
    ) -> Tuple[List[BackgroundJob], int]:
        """``search_types``/``search_statuses`` (both given together) keep only
        rows whose type OR status is in them - the server side of the list
        search, so the total and paging follow it."""
        q = self.db.query(BackgroundJob).filter(BackgroundJob.tenant_id == tenant_id)
        if search_types is not None or search_statuses is not None:
            q = q.filter(
                or_(
                    BackgroundJob.type.in_(list(search_types or [])),
                    BackgroundJob.status.in_(list(search_statuses or [])),
                )
            )
        if types is not None:
            q = q.filter(BackgroundJob.type.in_(list(types)))
        if job_type:
            q = q.filter(BackgroundJob.type == job_type)
        if status:
            q = q.filter(BackgroundJob.status == status)
        total = q.count()
        rows = (
            q.order_by(BackgroundJob.created_at.desc())
            .offset(page * page_size)
            .limit(page_size)
            .all()
        )
        return rows, total

    def active_of_type(
        self, tenant_id: str, job_type: str, statuses: Iterable[str]
    ) -> List[BackgroundJob]:
        """Non-terminal jobs of a type for a tenant (the storage-migration
        one-active / connection-lock guards filter payload in Python)."""
        return (
            self.db.query(BackgroundJob)
            .filter(
                BackgroundJob.tenant_id == tenant_id,
                BackgroundJob.type == job_type,
                BackgroundJob.status.in_(list(statuses)),
            )
            .all()
        )

    def claim(self, job_id: str, from_status: str) -> bool:
        """Atomic status-claim (the import-engine double-commit guard):
        ``UPDATE … SET status='running', started_at=now WHERE id=? AND status=?``.
        0 rows updated = another worker already claimed it → exactly-once."""
        updated = (
            self.db.query(BackgroundJob)
            .filter(BackgroundJob.id == job_id, BackgroundJob.status == from_status)
            .update(
                {
                    BackgroundJob.status: JOB_RUNNING,
                    BackgroundJob.started_at: datetime.now(timezone.utc),
                },
                synchronize_session=False,
            )
        )
        self.db.flush()
        return updated == 1

    def release(self, job_id: str, *, from_status: str, to_status: str) -> bool:
        """The inverse of ``claim`` - hand a claimed job BACK to a non-terminal
        status when the claimed work did not complete.

        Without this a crash between a successful ``claim`` and the terminal
        ``finish`` strands the job in ``running`` forever: not terminal so the
        pruner never touches it, and not in ``from_status`` so ``claim`` can
        never succeed again. Guarded on ``from_status`` for the same reason
        ``claim`` is - never clobber a status someone else has since set.
        """
        updated = (
            self.db.query(BackgroundJob)
            .filter(BackgroundJob.id == job_id, BackgroundJob.status == from_status)
            .update({BackgroundJob.status: to_status}, synchronize_session=False)
        )
        self.db.flush()
        return updated == 1

    def prune_terminal(self, *, older_than: datetime) -> int:
        """Delete TERMINAL jobs finished before ``older_than``. Running / pending
        / needs_review jobs are never touched."""
        return (
            self.db.query(BackgroundJob)
            .filter(
                BackgroundJob.status.in_(JOB_TERMINAL_STATUSES),
                BackgroundJob.finished_at.isnot(None),
                BackgroundJob.finished_at < older_than,
            )
            .delete(synchronize_session=False)
        )
