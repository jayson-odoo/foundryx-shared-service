"""Planner 3D tenant settings (SS-PLANNER3D-CLAUDE-WORKER): the model engine (Claude only
since SS-PLANNER3D-REMOVE-GPU-ENGINE), the Anthropic connection the Claude engine uses,
and the per-job / monthly spend caps.

No row = the defaults. The Anthropic key is never read or returned here except by
``anthropic_key`` (the Claude worker, at run time): it stays Fernet-encrypted in the core
``connections`` row the setting points at, resolved WITH the tenant id.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from cryptography.fernet import InvalidToken
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.connection import Connection
from app.models.user import User
from app.repositories.connection_repository import ConnectionRepository
from app.secrets import decrypt_secret

from .. import schemas
from ..models import (
    DEFAULT_JOB_CAP_USD,
    DEFAULT_MONTHLY_CAP_USD,
    ENGINE_CLAUDE,
    ENGINE_GEMINI,
    ENGINE_STUB,
    KIND_MODEL,
    KIND_RENDER,
    LEGACY_ENGINE_GPU,
    P3Job,
    P3Settings,
    P3SettingsEvent,
    STATUS_QUEUED,
)
from ..repositories import job_repository as job_repo
from . import company_service
from .errors import P3Error

logger = logging.getLogger(__name__)

ANTHROPIC_PROVIDER = "anthropic"
GEMINI_PROVIDER = "gemini"
MAX_CAP_USD = 10000.0
HISTORY_LIMIT = 200


@dataclass(frozen=True)
class Effective:
    model_engine: str
    anthropic_connection_id: Optional[str]
    job_cap_usd: float
    monthly_cap_usd: float


def _settings_row(db: Session, tenant_id: str, lock: bool = False) -> Optional[P3Settings]:
    if not lock:
        return db.get(P3Settings, tenant_id)
    # FOR UPDATE: a submit and a settings save on the same tenant serialize, so a job
    # never commits stamped with an engine a concurrent save is moving away from
    return (
        db.query(P3Settings).filter(P3Settings.tenant_id == tenant_id)
        .with_for_update().populate_existing().first()
    )


def effective(db: Session, tenant_id: str, lock: bool = False) -> Effective:
    row = _settings_row(db, tenant_id, lock)
    if row is None:
        return Effective(ENGINE_CLAUDE, None, DEFAULT_JOB_CAP_USD, DEFAULT_MONTHLY_CAP_USD)
    # Claude is the only model engine: a row not yet moved by migration 0006 reads as Claude
    return Effective(ENGINE_CLAUDE, row.anthropic_connection_id, float(row.job_cap_usd), float(row.monthly_cap_usd))


def engine_for(kind: str) -> str:
    """The engine a NEW job of ``kind`` gets: Claude for a model job (the only model
    engine); render / convert jobs run on the Mac pull worker and keep its label. A render
    job with no worker configured runs on the in-process CPU stub (contract 6.3,
    PLANNER-3D-PUB-S5): it would otherwise wait for a worker that does not exist."""
    if kind == KIND_MODEL:
        return ENGINE_CLAUDE
    if kind == KIND_RENDER and not worker_configured():
        return ENGINE_STUB
    return LEGACY_ENGINE_GPU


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


def pictures_this_month(db: Session, tenant_id: str) -> Tuple[int, float]:
    """Paid AI room pictures of this calendar month (UTC) and their US$, failed ones included."""
    n, usd = (
        db.query(func.count(P3Job.id), func.coalesce(func.sum(P3Job.cost_usd), 0.0))
        .filter(P3Job.tenant_id == tenant_id, P3Job.engine == ENGINE_GEMINI, P3Job.cost_usd.isnot(None),
                P3Job.created_at >= month_start())
        .one()
    )
    return int(n), float(usd)


def _connections(db: Session, tenant_id: str, provider: str) -> List[Connection]:
    rows = ConnectionRepository(db).list_for_tenant(tenant_id)
    return [c for c in rows if c.provider == provider and c.is_active]


def anthropic_connections(db: Session, tenant_id: str) -> List[Connection]:
    return _connections(db, tenant_id, ANTHROPIC_PROVIDER)


def _connection(
    db: Session, tenant_id: str, connection_id: Optional[str], provider: str = ANTHROPIC_PROVIDER
) -> Optional[Connection]:
    if not connection_id:
        return None
    row = ConnectionRepository(db).get(connection_id, tenant_id)  # tenant-scoped (target_id rule)
    if row is None or row.provider != provider or not row.is_active:
        return None
    return row


def anthropic_key(db: Session, tenant_id: str) -> Optional[str]:
    """The decrypted key of the tenant's chosen connection, or None (no setting, the row
    is gone / inactive / another provider, no key, or undecryptable)."""
    return _api_key(_connection(db, tenant_id, effective(db, tenant_id).anthropic_connection_id))


def _api_key(row: Optional[Connection]) -> Optional[str]:
    if row is None or not row.credentials_json:
        return None
    try:
        creds = decrypt_secret(row.credentials_json)
    except InvalidToken:
        return None
    key = str((creds or {}).get("apiKey") or "").strip()
    return key or None


def lock_tenant(db: Session, tenant_id: str) -> None:
    """Serialize the tenant's paid picture starts until the caller commits."""
    _settings_row(db, tenant_id, lock=True)


def pictures_key(db: Session, tenant_id: str) -> Optional[str]:
    """The Gemini key, or None unless AI room pictures may run now: the module is active, "Designer for sales
    staff" and "AI room pictures" are both on, and the chosen connection is the tenant's own and has a key."""
    from ..gateway_auth import module_enabled

    row = _settings_row(db, tenant_id)
    if row is None or not row.studio_pictures_enabled or not row.studio_staff_enabled or not module_enabled(db, tenant_id):
        return None
    return _api_key(_connection(db, tenant_id, row.gemini_connection_id, GEMINI_PROVIDER))


def pictures_ready(db: Session, tenant_id: str) -> bool:
    return pictures_key(db, tenant_id) is not None


def present(db: Session, tenant_id: str) -> schemas.SettingsOut:
    eff = effective(db, tenant_id)
    conn = _connection(db, tenant_id, eff.anthropic_connection_id)
    row = _settings_row(db, tenant_id)
    gemini = _connection(db, tenant_id, row.gemini_connection_id if row else None, GEMINI_PROVIDER)
    pictures, pictures_usd = pictures_this_month(db, tenant_id)
    return schemas.SettingsOut(
        modelEngine=eff.model_engine,
        anthropicConnectionId=conn.id if conn else None,
        anthropicConnectionName=conn.name if conn else None,
        jobCapUsd=round(eff.job_cap_usd, 2),
        monthlyCapUsd=round(eff.monthly_cap_usd, 2),
        spentThisMonthUsd=round(monthly_spent(db, tenant_id), 2),
        connections=[schemas.ConnectionOption(id=c.id, name=c.name) for c in anthropic_connections(db, tenant_id)],
        publicPlannerEnabled=public_planner_enabled(db, tenant_id),
        publicRendersPerDesign=public_renders_per_design(db, tenant_id),
        publicDailyRenders=public_daily_renders(db, tenant_id),
        stubRendersOnPublicPage=stub_renders_on_public_page(db, tenant_id),
        workerConfigured=worker_configured(),
        plannerCode=company_service.tenant_code(db, tenant_id),
        studioStaffEnabled=studio_staff_enabled(db, tenant_id),
        studioPublicEnabled=studio_public_enabled(db, tenant_id),
        studioDailyStarts=studio_daily_starts(db, tenant_id),
        studioHourlyStarts=studio_hourly_starts(db, tenant_id),
        studioPicturesEnabled=bool(row is not None and row.studio_pictures_enabled),
        geminiConnectionId=gemini.id if gemini else None,
        geminiConnections=[
            schemas.ConnectionOption(id=c.id, name=c.name) for c in _connections(db, tenant_id, GEMINI_PROVIDER)
        ],
        picturesThisMonth=pictures,
        picturesSpentThisMonthUsd=round(pictures_usd, 2),
    )


def public_planner_enabled(db: Session, tenant_id: str) -> bool:
    """The per-tenant switch of the public planner page (PLANNER-3D-PUBLIC-S1); no row = OFF."""
    row = _settings_row(db, tenant_id)
    return bool(row is not None and row.public_planner_enabled)


def studio_staff_enabled(db: Session, tenant_id: str) -> bool:
    """"Designer for sales staff" (DESIGNER-3D-FINISH S2): the CRM may open the designer studio; no row = OFF."""
    row = _settings_row(db, tenant_id)
    return bool(row is not None and row.studio_staff_enabled)


def studio_public_enabled(db: Session, tenant_id: str) -> bool:
    """"Public designer page": guests may start a design in the studio; no row = OFF. Separate from the
    public bathroom planner's switch."""
    row = _settings_row(db, tenant_id)
    return bool(row is not None and row.studio_public_enabled)


def public_daily_saves(db: Session, tenant_id: str) -> int:
    """Saves the public planner accepts per UTC day for this tenant (PLANNER-3D-PUB-S3); no row = default."""
    from ..models import DEFAULT_PUBLIC_DAILY_SAVES

    row = _settings_row(db, tenant_id)
    value = row.public_daily_saves if row is not None else None
    return int(value) if isinstance(value, int) and value >= 0 else DEFAULT_PUBLIC_DAILY_SAVES


def _int_setting(db: Session, tenant_id: str, attr: str, default: int, *, lock: bool = False) -> int:
    row = _settings_row(db, tenant_id, lock)
    value = getattr(row, attr, None) if row is not None else None
    return int(value) if isinstance(value, int) and value >= 0 else default


def studio_daily_starts(db: Session, tenant_id: str, *, lock: bool = False) -> int:
    """Designs the public designer page may start per UTC day for this tenant; no row = default. ``lock`` holds the row
    until the caller commits (the page is only open with a row, so there is always one to hold)."""
    from ..models import DEFAULT_STUDIO_DAILY_STARTS

    return _int_setting(db, tenant_id, "studio_daily_starts", DEFAULT_STUDIO_DAILY_STARTS, lock=lock)


def studio_hourly_starts(db: Session, tenant_id: str) -> int:
    """Designs one connection may start per hour on the public designer page; no row = default. The daily number stays the cap."""
    from ..models import DEFAULT_STUDIO_HOURLY_STARTS

    return _int_setting(db, tenant_id, "studio_hourly_starts", DEFAULT_STUDIO_HOURLY_STARTS)


def public_renders_per_design(db: Session, tenant_id: str) -> int:
    """Renders one saved design may start from the public planner (PLANNER-3D-PUB-S5, contract 4)."""
    from ..models import DEFAULT_PUBLIC_RENDERS_PER_DESIGN

    return _int_setting(db, tenant_id, "public_renders_per_design", DEFAULT_PUBLIC_RENDERS_PER_DESIGN)


def public_daily_renders(db: Session, tenant_id: str) -> int:
    """Design renders the tenant's public planner may start per UTC day (contract 4)."""
    from ..models import DEFAULT_PUBLIC_DAILY_RENDERS

    return _int_setting(db, tenant_id, "public_daily_renders", DEFAULT_PUBLIC_DAILY_RENDERS)


def stub_renders_on_public_page(db: Session, tenant_id: str) -> bool:
    """Staff-only test-tenant switch: Render shows on the public page with the stub (contract 6.3)."""
    row = _settings_row(db, tenant_id)
    return bool(row is not None and row.stub_renders_on_public_page)


def worker_configured() -> bool:
    """A pull worker is configured when its token hash is set (contract 6.1); else the stub runs."""
    from app.config import settings as app_settings

    return bool((getattr(app_settings, "planner3d_worker_token_sha256", "") or "").strip())


def renders_enabled(db: Session, tenant_id: str) -> bool:
    """``/config`` ``rendersEnabled``: a customer never sees a stub render (crew ruling 20/11/2026),
    so Render shows only with a worker, or on a test tenant with the staff switch on."""
    return worker_configured() or stub_renders_on_public_page(db, tenant_id)


PICTURES_ACTIONS = ("AI room pictures", "Gemini connection")


def _pictures_state(db: Session, row: P3Settings) -> List[Tuple[Optional[str], Optional[str]]]:
    """Per action: what is compared, and what the history shows of it (a connection's name, never its id)."""
    switch = "On" if row.studio_pictures_enabled else "Off"
    conn = ConnectionRepository(db).get(row.gemini_connection_id, row.tenant_id) if row.gemini_connection_id else None
    return [(switch, switch), (row.gemini_connection_id, conn.name if conn else None)]


def _person(db: Session, tenant_id: str, user_id: Optional[str]) -> Optional[str]:
    row = db.query(User.name, User.email).filter(User.id == user_id, User.tenant_id == tenant_id).first()
    return ((row[0] or "").strip() or row[1])[:300] if row else None


def _record_pictures(db: Session, row: P3Settings, before: list, user_id: Optional[str], acting_as: Optional[str]) -> None:
    """In the caller's transaction: a change and its author land together."""
    changed = [(a, o, n) for a, o, n in zip(PICTURES_ACTIONS, before, _pictures_state(db, row)) if o[0] != n[0]]
    if not changed:
        return
    who = _person(db, row.tenant_id, user_id)
    behalf = _person(db, row.tenant_id, acting_as) if acting_as and acting_as != user_id else None
    for action, old, new in changed:
        db.add(P3SettingsEvent(tenant_id=row.tenant_id, action=action, old_value=old[1], new_value=new[1],
                               who=who, on_behalf_of=behalf, actor_user_id=user_id))


def history(db: Session, tenant_id: str) -> List[schemas.SettingsHistoryItem]:
    """The newest changes of the paid pictures settings, for the shared History view."""
    rows = (
        db.query(P3SettingsEvent)
        .filter(P3SettingsEvent.tenant_id == tenant_id)
        .order_by(P3SettingsEvent.created_at.desc(), P3SettingsEvent.id.desc())
        .limit(HISTORY_LIMIT)
        .all()
    )
    return [
        schemas.SettingsHistoryItem(id=e.id, at=e.created_at, who=e.who, onBehalfOf=e.on_behalf_of, action=e.action,
                                    from_=e.old_value, to=e.new_value)
        for e in rows
    ]


def update(
    db: Session, tenant_id: str, user_id: Optional[str], body: schemas.SettingsUpdate, acting_as: Optional[str] = None,
) -> schemas.SettingsOut:
    """``user_id`` = the real person; ``acting_as`` = the signed-in user, another one while impersonating."""
    for field, value in (("jobCapUsd", body.jobCapUsd), ("monthlyCapUsd", body.monthlyCapUsd)):
        if not (0 < value <= MAX_CAP_USD):
            raise P3Error(422, field, f"Enter an amount between 0.01 and {MAX_CAP_USD:,.0f}.")
    conn_id = body.anthropicConnectionId or None
    if conn_id and _connection(db, tenant_id, conn_id) is None:
        raise P3Error(422, "anthropicConnectionId", "Choose one of your Anthropic connections.")
    gemini_id = body.geminiConnectionId or None
    if gemini_id and _connection(db, tenant_id, gemini_id, GEMINI_PROVIDER) is None:
        raise P3Error(422, "geminiConnectionId", "Choose one of your Gemini connections.")
    # Locked before the company row, the order a public start takes them in (``studio_adapter/guest.py``): no deadlock.
    row = _settings_row(db, tenant_id, lock=True)
    # PLANNER-CODE-SETTING: checked first, so a taken or bad code writes nothing
    company_service.set_tenant_code(db, tenant_id, body.plannerCode)
    if row is None:
        row = P3Settings(tenant_id=tenant_id)
        db.add(row)
    pictures_before = _pictures_state(db, row)
    row.model_engine = body.modelEngine
    row.anthropic_connection_id = conn_id
    row.job_cap_usd = round(float(body.jobCapUsd), 2)
    row.monthly_cap_usd = round(float(body.monthlyCapUsd), 2)
    if body.publicPlannerEnabled is not None:
        row.public_planner_enabled = bool(body.publicPlannerEnabled)
    elif row.public_planner_enabled is None:
        row.public_planner_enabled = False
    if body.publicRendersPerDesign is not None:
        row.public_renders_per_design = int(body.publicRendersPerDesign)
    if body.publicDailyRenders is not None:
        row.public_daily_renders = int(body.publicDailyRenders)
    if body.stubRendersOnPublicPage is not None:
        row.stub_renders_on_public_page = bool(body.stubRendersOnPublicPage)
    if body.studioStaffEnabled is not None:
        row.studio_staff_enabled = bool(body.studioStaffEnabled)
    if body.studioPublicEnabled is not None:
        row.studio_public_enabled = bool(body.studioPublicEnabled)
    if body.studioDailyStarts is not None:
        row.studio_daily_starts = int(body.studioDailyStarts)
    if body.studioHourlyStarts is not None:
        row.studio_hourly_starts = int(body.studioHourlyStarts)
    if body.studioPicturesEnabled is not None:
        row.studio_pictures_enabled = bool(body.studioPicturesEnabled)
    if "geminiConnectionId" in body.model_fields_set:  # absent = keep, null = no connection
        row.gemini_connection_id = gemini_id
    _record_pictures(db, row, pictures_before, user_id, acting_as)
    row.updated_by = user_id
    # a queued model job follows the saved engine (same transaction). With Claude the only
    # engine this also repairs any job still stamped with the dropped GPU engine.
    engine = row.model_engine
    moved = job_repo.restamp_queued_models(db, tenant_id, engine)
    db.commit()
    _log_moved(f"settings saved by user {user_id}", tenant_id, engine, moved)
    return present(db, tenant_id)


LOG_IDS = 20


def _log_moved(reason: str, tenant_id: str, engine: str, moved: List[str]) -> None:
    """The audit line for queued jobs moved onto another engine (the module's history is
    its log). Ids are capped so a big backlog stays one short line."""
    if not moved:
        return
    more = f" (+{len(moved) - LOG_IDS} more)" if len(moved) > LOG_IDS else ""
    logger.info(
        "planner3d %s: tenant %s model engine %s; %d queued job(s) moved: %s%s",
        reason, tenant_id, engine, len(moved), ",".join(moved[:LOG_IDS]), more,
    )


def restamp_tenants(db: Session, tenant_ids, reason: str) -> int:
    """Queued model jobs of these tenants follow each tenant's current Model engine
    setting (no row = the Claude default), exactly as a settings save does. Idempotent.
    Does not commit. Returns the jobs moved."""
    moved = 0
    for tenant_id in sorted(set(tenant_ids)):
        engine = effective(db, tenant_id).model_engine
        ids = job_repo.restamp_queued_models(db, tenant_id, engine)
        _log_moved(reason, tenant_id, engine, ids)
        moved += len(ids)
    return moved


def restamp_all_queued(db: Session) -> int:
    """One-off repair (migration 0005) for jobs stranded before this fix: every tenant
    with a queued model job. Does not commit."""
    tenants = [t for (t,) in db.query(P3Job.tenant_id).filter(P3Job.status == STATUS_QUEUED, P3Job.kind == KIND_MODEL).distinct().all()]
    return restamp_tenants(db, tenants, "repair")


def retire_gpu_engine(db: Session) -> Tuple[int, int]:
    """One-off data step (migration 0006, SS-PLANNER3D-REMOVE-GPU-ENGINE): every settings
    row on the dropped GPU engine moves to Claude, then every queued model job not stamped
    Claude follows it (NULL / gpu stamps included). Running and finished jobs keep their
    label (history); render / convert jobs are never touched. Idempotent. Does not commit.
    Returns (settings rows moved, jobs moved)."""
    from sqlalchemy import update

    res = db.execute(
        update(P3Settings).where(P3Settings.model_engine != ENGINE_CLAUDE)
        .values(model_engine=ENGINE_CLAUDE).execution_options(synchronize_session=False)
    )
    db.flush()
    moved_settings = int(res.rowcount or 0)
    if moved_settings:
        logger.info("planner3d gpu engine retired: %d settings row(s) moved to claude", moved_settings)
    return moved_settings, restamp_all_queued(db)
