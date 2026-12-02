"""Planner 3D tenant settings (SS-PLANNER3D-CLAUDE-WORKER): the model engine, the
Anthropic connection the Claude engine uses, and the per-job / monthly spend caps.

No row = the defaults. The Anthropic key is never read or returned here except by
``anthropic_key`` (the Claude worker, at run time): it stays Fernet-encrypted in the core
``connections`` row the setting points at, resolved WITH the tenant id.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional

from cryptography.fernet import InvalidToken
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.connection import Connection
from app.repositories.connection_repository import ConnectionRepository
from app.secrets import decrypt_secret

from .. import schemas
from ..models import (
    DEFAULT_JOB_CAP_USD,
    DEFAULT_MONTHLY_CAP_USD,
    ENGINE_CLAUDE,
    ENGINE_GPU,
    ENGINES,
    KIND_MODEL,
    P3Job,
    P3Settings,
    STATUS_QUEUED,
)
from ..repositories import job_repository as job_repo
from .errors import P3Error

logger = logging.getLogger(__name__)

ANTHROPIC_PROVIDER = "anthropic"
MAX_CAP_USD = 10000.0


@dataclass(frozen=True)
class Effective:
    model_engine: str
    anthropic_connection_id: Optional[str]
    job_cap_usd: float
    monthly_cap_usd: float


def effective(db: Session, tenant_id: str) -> Effective:
    row = db.get(P3Settings, tenant_id)
    if row is None:
        return Effective(ENGINE_CLAUDE, None, DEFAULT_JOB_CAP_USD, DEFAULT_MONTHLY_CAP_USD)
    return Effective(row.model_engine, row.anthropic_connection_id, float(row.job_cap_usd), float(row.monthly_cap_usd))


def engine_for(db: Session, tenant_id: str, kind: str) -> str:
    """The engine a NEW job of ``kind`` gets: the setting for a model job, gpu otherwise."""
    return effective(db, tenant_id).model_engine if kind == KIND_MODEL else ENGINE_GPU


def month_start(now: Optional[datetime] = None) -> datetime:
    now = now or datetime.now(timezone.utc)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def monthly_spent(db: Session, tenant_id: str, now: Optional[datetime] = None, exclude_job_id: Optional[str] = None) -> float:
    """US$ of this calendar month (UTC) on Claude jobs, counted by the month the job started
    running (a job queued on the 31st and run on the 1st spends in the new month)."""
    q = db.query(func.coalesce(func.sum(P3Job.cost_usd), 0.0)).filter(
        P3Job.tenant_id == tenant_id,
        P3Job.engine == ENGINE_CLAUDE,
        func.coalesce(P3Job.started_at, P3Job.created_at) >= month_start(now),
    )
    if exclude_job_id:
        q = q.filter(P3Job.id != exclude_job_id)
    return float(q.scalar() or 0.0)


def anthropic_connections(db: Session, tenant_id: str) -> List[Connection]:
    rows = ConnectionRepository(db).list_for_tenant(tenant_id)
    return [c for c in rows if c.provider == ANTHROPIC_PROVIDER and c.is_active]


def _connection(db: Session, tenant_id: str, connection_id: Optional[str]) -> Optional[Connection]:
    if not connection_id:
        return None
    row = ConnectionRepository(db).get(connection_id, tenant_id)  # tenant-scoped (target_id rule)
    if row is None or row.provider != ANTHROPIC_PROVIDER or not row.is_active:
        return None
    return row


def anthropic_key(db: Session, tenant_id: str) -> Optional[str]:
    """The decrypted key of the tenant's chosen connection, or None (no setting, the row
    is gone / inactive / another provider, no key, or undecryptable)."""
    row = _connection(db, tenant_id, effective(db, tenant_id).anthropic_connection_id)
    if row is None or not row.credentials_json:
        return None
    try:
        creds = decrypt_secret(row.credentials_json)
    except InvalidToken:
        return None
    key = str((creds or {}).get("apiKey") or "").strip()
    return key or None


def present(db: Session, tenant_id: str) -> schemas.SettingsOut:
    eff = effective(db, tenant_id)
    conn = _connection(db, tenant_id, eff.anthropic_connection_id)
    return schemas.SettingsOut(
        modelEngine=eff.model_engine,
        anthropicConnectionId=conn.id if conn else None,
        anthropicConnectionName=conn.name if conn else None,
        jobCapUsd=round(eff.job_cap_usd, 2),
        monthlyCapUsd=round(eff.monthly_cap_usd, 2),
        spentThisMonthUsd=round(monthly_spent(db, tenant_id), 2),
        connections=[schemas.ConnectionOption(id=c.id, name=c.name) for c in anthropic_connections(db, tenant_id)],
    )


def update(db: Session, tenant_id: str, user_id: Optional[str], body: schemas.SettingsUpdate) -> schemas.SettingsOut:
    if body.modelEngine not in ENGINES:
        raise P3Error(422, "model_engine", "Choose Claude or GPU worker.")
    for field, value in (("jobCapUsd", body.jobCapUsd), ("monthlyCapUsd", body.monthlyCapUsd)):
        if not (0 < value <= MAX_CAP_USD):
            raise P3Error(422, field, f"Enter an amount between 0.01 and {MAX_CAP_USD:,.0f}.")
    conn_id = body.anthropicConnectionId or None
    if conn_id and _connection(db, tenant_id, conn_id) is None:
        raise P3Error(422, "anthropicConnectionId", "Choose one of your Anthropic connections.")
    row = db.get(P3Settings, tenant_id)
    if row is None:
        row = P3Settings(tenant_id=tenant_id)
        db.add(row)
    row.model_engine = body.modelEngine
    row.anthropic_connection_id = conn_id
    row.job_cap_usd = round(float(body.jobCapUsd), 2)
    row.monthly_cap_usd = round(float(body.monthlyCapUsd), 2)
    row.updated_by = user_id
    # a queued model job follows the saved engine (same transaction): a job queued under
    # the old engine would otherwise wait for a worker that no longer takes it. Running
    # jobs keep their engine. Re-saving the same engine also repairs jobs stamped with
    # the other one.
    moved = job_repo.restamp_queued_models(db, tenant_id, row.model_engine)
    db.commit()
    if moved:
        logger.info(
            "planner3d settings: tenant %s model engine %s by user %s; %d queued job(s) moved: %s",
            tenant_id, row.model_engine, user_id, len(moved), ",".join(moved),
        )
    return present(db, tenant_id)


def restamp_all_queued(db: Session) -> int:
    """One-off repair (migration 0005): every tenant's queued model jobs follow its current
    Model engine setting (no row = the Claude default), exactly as a settings save does.
    Idempotent. Does not commit. Returns the jobs moved."""
    tenants = {t for (t,) in db.query(P3Job.tenant_id).filter(P3Job.status == STATUS_QUEUED, P3Job.kind == KIND_MODEL).distinct().all()}
    moved = 0
    for tenant_id in sorted(tenants):
        ids = job_repo.restamp_queued_models(db, tenant_id, effective(db, tenant_id).model_engine)
        if ids:
            logger.info("planner3d repair: tenant %s; %d queued job(s) moved: %s", tenant_id, len(ids), ",".join(ids))
        moved += len(ids)
    return moved


def keep_existing_tenants_on_gpu(db: Session) -> int:
    """Migration backfill (owner 1 Dec, never sacrifice function): every tenant that already
    has 3D Planner gets a settings row with Model engine = GPU worker, so nothing it submits
    after the deploy fails for want of an Anthropic connection. Tenants that install the
    module later have no row and get the Claude default. An existing row is never touched.
    Does not commit. Returns the rows written."""
    from app.models.module import Module, TenantModule

    tenants = [
        t for (t,) in db.query(TenantModule.tenant_id).join(Module, Module.id == TenantModule.module_id)
        .filter(Module.name == "planner3d").all()
    ]
    have = {t for (t,) in db.query(P3Settings.tenant_id).filter(P3Settings.tenant_id.in_(tenants)).all()} if tenants else set()
    written = 0
    for tenant_id in tenants:
        if tenant_id not in have:
            db.add(P3Settings(tenant_id=tenant_id, model_engine=ENGINE_GPU))
            written += 1
    db.flush()
    return written
