"""Planner 3D job persistence: pure SQLAlchemy, tenant-scoped on every staff
read. The worker-side functions take a job id the worker was handed and the
service scopes the follow-up work by that job's own ``tenant_id``."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Sequence, Tuple

from sqlalchemy import and_, func, or_, update
from sqlalchemy.orm import Session

from ..models import (
    DIRECTION_IN,
    DIRECTION_OUT,
    ENGINE_GEMINI,
    KIND_MODEL,
    P3Job,
    P3JobFile,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_SUCCEEDED,
)

MAX_ATTEMPTS = 3
CLAIM_RETRIES = 5
# A picture job nobody took in this time ends as failed, so a late worker never pays for it.
PICTURE_QUEUE_MINUTES = 60


def _not_picture():
    """Jobs the pull workers may see: every one but the paid picture jobs."""
    return func.coalesce(P3Job.engine, "gpu") != ENGINE_GEMINI


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── plain reads ─────────────────────────────────────────────────────────────

def get_for_tenant(db: Session, tenant_id: str, job_id: str) -> Optional[P3Job]:
    return (
        db.query(P3Job).filter(P3Job.tenant_id == tenant_id, P3Job.id == job_id).first()
    )


def get_by_id(db: Session, job_id: str) -> Optional[P3Job]:
    """Worker side only: the id was handed out by ``claim``."""
    return db.query(P3Job).filter(P3Job.id == job_id).first()


def list_for_tenant(
    db: Session, tenant_id: str, kind: Optional[str], status: Optional[str]
) -> Tuple[List[P3Job], int]:
    q = db.query(P3Job).filter(P3Job.tenant_id == tenant_id)
    if kind:
        q = q.filter(P3Job.kind == kind)
    if status:
        q = q.filter(P3Job.status == status)
    total = q.count()
    rows = q.order_by(P3Job.created_at.desc(), P3Job.id.desc()).all()
    return rows, total


def files_for_jobs(db: Session, tenant_id: str, job_ids: Sequence[str]) -> List[P3JobFile]:
    if not job_ids:
        return []
    return (
        db.query(P3JobFile)
        .filter(P3JobFile.tenant_id == tenant_id, P3JobFile.job_id.in_(list(job_ids)))
        .order_by(P3JobFile.created_at, P3JobFile.name)
        .all()
    )


def find_file(
    db: Session, tenant_id: str, job_id: str, name: str, direction: Optional[str] = None
) -> Optional[P3JobFile]:
    q = db.query(P3JobFile).filter(
        P3JobFile.tenant_id == tenant_id, P3JobFile.job_id == job_id, P3JobFile.name == name
    )
    if direction:
        return q.filter(P3JobFile.direction == direction).first()
    # a convert job has model.glb in AND out: the result wins
    return q.order_by(P3JobFile.direction.desc()).first()


# ── writes ──────────────────────────────────────────────────────────────────

def add(db: Session, row) -> None:
    db.add(row)
    db.flush()


def delete_file(db: Session, row: P3JobFile) -> None:
    db.delete(row)
    db.flush()


def tenants_of(db: Session, job_ids: Sequence[str]) -> List[str]:
    if not job_ids:
        return []
    return [t for (t,) in db.query(P3Job.tenant_id).filter(P3Job.id.in_(list(job_ids))).distinct().all()]


def restamp_queued_models(db: Session, tenant_id: str, engine: str) -> List[str]:
    """Queued model jobs of ``tenant_id`` stamped with another engine (NULL = gpu) move
    to ``engine``, so that engine's worker claims them. Running / finished jobs and
    render / convert jobs are never touched. Guarded on status in the UPDATE itself, so
    a job claimed meanwhile keeps its engine. Returns the moved ids. Does not commit."""
    ids = [
        i for (i,) in db.query(P3Job.id).filter(
            P3Job.tenant_id == tenant_id,
            P3Job.status == STATUS_QUEUED,
            P3Job.kind == KIND_MODEL,
            func.coalesce(P3Job.engine, "gpu") != engine,
        ).all()
    ]
    if not ids:
        return []
    res = db.execute(
        update(P3Job)
        .where(P3Job.id.in_(ids), P3Job.tenant_id == tenant_id, P3Job.status == STATUS_QUEUED)
        .values(engine=engine)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    db.expire_all()
    return ids if res.rowcount == len(ids) else [
        i for (i,) in db.query(P3Job.id).filter(P3Job.id.in_(ids), P3Job.engine == engine).all()
    ]


# ── queue place (MODEL-QUEUE-SS) ────────────────────────────────────────────

def count_queued(db: Session, tenant_id: str) -> int:
    return db.query(P3Job).filter(P3Job.tenant_id == tenant_id, P3Job.status == STATUS_QUEUED).count()


def queue_position(db: Session, kind: str, engine: Optional[str], job: Optional[P3Job] = None) -> int:
    """The place in line (1 = next) of ``job``, or of a job submitted now. The line is
    the one ``claim_oldest`` serves: every tenant's queued model jobs of one engine, or
    every tenant's render / convert jobs. Only this number leaves the function."""
    q = db.query(P3Job.id).filter(P3Job.status == STATUS_QUEUED)
    if kind == KIND_MODEL:
        q = q.filter(P3Job.kind == KIND_MODEL, P3Job.engine == engine)
    else:
        q = q.filter(P3Job.kind != KIND_MODEL, P3Job.engine == ENGINE_GEMINI if engine == ENGINE_GEMINI else _not_picture())
    if job is not None:
        q = q.filter(or_(
            P3Job.created_at < job.created_at,
            and_(P3Job.created_at == job.created_at, P3Job.id < job.id),
        ))
    return q.count() + 1


def recent_model_seconds(db: Session, tenant_id: str, limit: int = 20) -> List[float]:
    """Run times of the tenant's newest succeeded model jobs."""
    rows = (
        db.query(P3Job.started_at, P3Job.finished_at)
        .filter(
            P3Job.tenant_id == tenant_id,
            P3Job.kind == KIND_MODEL,
            P3Job.status == STATUS_SUCCEEDED,
            P3Job.started_at.isnot(None),
            P3Job.finished_at.isnot(None),
        )
        .order_by(P3Job.created_at.desc())
        .limit(limit)
        .all()
    )
    return [(end - start).total_seconds() for start, end in rows]


# ── claim + lease ───────────────────────────────────────────────────────────

def fail_lost_pictures(db: Session, lease_minutes: int) -> int:
    """Paid picture jobs whose worker went silent, or that nobody took in ``PICTURE_QUEUE_MINUTES``, end as
    failed. Never requeued: the call may have been paid, so the cost already written stays. Does not commit."""
    now = _now()
    silent = func.coalesce(P3Job.heartbeat_at, P3Job.claimed_at) < now - timedelta(minutes=lease_minutes)
    waited = P3Job.created_at < now - timedelta(minutes=PICTURE_QUEUE_MINUTES)
    res = db.execute(
        update(P3Job)
        .where(P3Job.engine == ENGINE_GEMINI,
               or_(and_(P3Job.status == STATUS_RUNNING, silent), and_(P3Job.status == STATUS_QUEUED, waited)))
        .values(status=STATUS_FAILED, error_code="worker_lost", error_message="No worker finished the job.", finished_at=now)
        .execution_options(synchronize_session=False)
    )
    db.flush()
    return int(res.rowcount or 0)


def requeue_stale(db: Session, lease_minutes: int, failed_out: Optional[List[str]] = None) -> List[str]:
    """Running jobs silent for longer than the lease: attempts + 1, back to
    queued, or failed ``worker_lost`` once the attempts reach the limit.
    Returns the ids that were requeued (their old outputs are now void); the ids
    that failed ``worker_lost`` are appended to ``failed_out`` when given.

    A paid picture job is never requeued: ``fail_lost_pictures`` ends it."""
    fail_lost_pictures(db, lease_minutes)
    cutoff = _now() - timedelta(minutes=lease_minutes)
    stale = (
        db.query(P3Job)
        .filter(P3Job.status == STATUS_RUNNING, _not_picture())
        .filter((P3Job.heartbeat_at < cutoff) | ((P3Job.heartbeat_at.is_(None)) & (P3Job.claimed_at < cutoff)))
        .with_for_update(skip_locked=True)
        .all()
    )
    requeued: List[str] = []
    for job in stale:
        attempts = (job.attempts or 0) + 1
        if attempts >= MAX_ATTEMPTS:
            res = db.execute(
                update(P3Job)
                .where(P3Job.id == job.id, P3Job.status == STATUS_RUNNING)
                .values(
                    attempts=attempts,
                    status=STATUS_FAILED,
                    error_code="worker_lost",
                    error_message="The worker stopped responding too many times.",
                    finished_at=_now(),
                )
            )
            if res.rowcount == 1 and failed_out is not None:
                failed_out.append(job.id)
        else:
            res = db.execute(
                update(P3Job)
                .where(P3Job.id == job.id, P3Job.status == STATUS_RUNNING)
                .values(
                    attempts=attempts,
                    status=STATUS_QUEUED,
                    worker_name=None,
                    claimed_at=None,
                    heartbeat_at=None,
                    progress=0,
                )
            )
            if res.rowcount == 1:
                requeued.append(job.id)
    db.flush()
    return requeued


def claim_oldest(db: Session, kinds: Sequence[str], worker_name: str, engine: Optional[str] = None) -> Optional[P3Job]:
    """Oldest queued job of the wanted kinds: ``FOR UPDATE SKIP LOCKED`` to find
    it, then a guarded UPDATE (status must still be queued, rowcount 1) so two
    workers can never both win it. A model job is only handed to a worker of its
    engine (an exact match: a legacy gpu / NULL stamp matches no worker); render /
    convert jobs to any worker. ``engine=None`` (the pull worker) = no model jobs."""
    for _ in range(CLAIM_RETRIES):
        cand = (
            db.query(P3Job.id)
            .filter(
                P3Job.status == STATUS_QUEUED,
                P3Job.kind.in_(list(kinds)),
                _not_picture(),
                or_(P3Job.kind != "model", P3Job.engine == engine) if engine else P3Job.kind != "model",
            )
            .order_by(P3Job.created_at, P3Job.id)
            .with_for_update(skip_locked=True)
            .first()
        )
        if cand is None:
            return None
        now = _now()
        res = db.execute(
            update(P3Job)
            .where(P3Job.id == cand[0], P3Job.status == STATUS_QUEUED)
            .values(
                status=STATUS_RUNNING,
                worker_name=worker_name,
                claimed_at=now,
                heartbeat_at=now,
                started_at=now,
            )
        )
        if res.rowcount == 1:
            db.flush()
            db.expire_all()
            return get_by_id(db, cand[0])
    return None


def claim_by_id(db: Session, job_id: str, worker_name: str) -> bool:
    """Take ONE named queued job (the in-process stub runs the job it just created,
    PLANNER-3D-PUB-S5). Guarded like ``claim_oldest``: only a still-queued job moves."""
    now = _now()
    res = db.execute(
        update(P3Job)
        .where(P3Job.id == job_id, P3Job.status == STATUS_QUEUED)
        .values(status=STATUS_RUNNING, worker_name=worker_name, claimed_at=now, heartbeat_at=now, started_at=now)
    )
    db.flush()
    return res.rowcount == 1


# ── guarded transitions ─────────────────────────────────────────────────────

def heartbeat(db: Session, job_id: str, worker_name: str, progress: Optional[int]) -> bool:
    values = {"heartbeat_at": _now()}
    if progress is not None:
        values["progress"] = progress
    res = db.execute(
        update(P3Job)
        .where(P3Job.id == job_id, P3Job.status == STATUS_RUNNING, P3Job.worker_name == worker_name)
        .values(**values)
    )
    return res.rowcount == 1


def plan_cost(db: Session, job_id: str, worker_name: str, usd: float, usage: dict) -> bool:
    """Write the planned cost of a paid call, only while ``worker_name`` still holds the job. False = the job
    was cancelled, swept or removed meanwhile: do not make the call."""
    res = db.execute(
        update(P3Job)
        .where(P3Job.id == job_id, P3Job.status == STATUS_RUNNING, P3Job.worker_name == worker_name)
        .values(cost_usd=usd, usage_json=usage)
    )
    db.flush()
    return res.rowcount == 1


def set_cost(db: Session, job_id: str, usd: float, usage: dict) -> None:
    """The real cost of a call that was made. Not guarded on status: money spent is written even when the job was
    cancelled or swept meanwhile."""
    db.execute(update(P3Job).where(P3Job.id == job_id).values(cost_usd=usd, usage_json=usage))
    db.flush()


def finish(db: Session, job_id: str, worker_name: str, **values) -> bool:
    res = db.execute(
        update(P3Job)
        .where(P3Job.id == job_id, P3Job.status == STATUS_RUNNING, P3Job.worker_name == worker_name)
        .values(finished_at=_now(), **values)
    )
    db.flush()
    return res.rowcount == 1


def cancel(db: Session, tenant_id: str, job_id: str) -> bool:
    res = db.execute(
        update(P3Job)
        .where(
            P3Job.id == job_id,
            P3Job.tenant_id == tenant_id,
            P3Job.status.in_([STATUS_QUEUED, STATUS_RUNNING]),
        )
        .values(status=STATUS_CANCELLED, finished_at=_now())
    )
    db.flush()
    return res.rowcount == 1


def mark_approved(db: Session, tenant_id: str, job_id: str, candidate: str) -> bool:
    res = db.execute(
        update(P3Job)
        .where(
            P3Job.id == job_id,
            P3Job.tenant_id == tenant_id,
            P3Job.approved_candidate.is_(None),
        )
        .values(approved_candidate=candidate)
    )
    db.flush()
    return res.rowcount == 1


def out_files(db: Session, tenant_id: str, job_id: str) -> List[P3JobFile]:
    return (
        db.query(P3JobFile)
        .filter(
            P3JobFile.tenant_id == tenant_id,
            P3JobFile.job_id == job_id,
            P3JobFile.direction == DIRECTION_OUT,
        )
        .order_by(P3JobFile.name)
        .all()
    )


def in_files(db: Session, tenant_id: str, job_id: str) -> List[P3JobFile]:
    return (
        db.query(P3JobFile)
        .filter(
            P3JobFile.tenant_id == tenant_id,
            P3JobFile.job_id == job_id,
            P3JobFile.direction == DIRECTION_IN,
        )
        .order_by(P3JobFile.created_at, P3JobFile.name)
        .all()
    )

