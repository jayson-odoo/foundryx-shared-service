"""Planner 3D admin read model (SS-PLANNER3D-JOBS-LIST): the paged, sorted,
filtered Jobs list behind 3D Planner > Jobs (one tenant) and Platform >
3D Planner jobs (every tenant). Pure SQLAlchemy; read-only.

``tenant_id=None`` is the operator view and is only reachable from the
platform-gated router; every other caller passes the JWT tenant.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Query, Session

from app.models.tenant import Tenant
from app.models.user import User

from ..models import DIRECTION_OUT, KIND_MODEL, P3ApiKey, P3Job, P3JobFile

SORT_COLUMNS = (
    "created", "kind", "status", "engine", "product", "submittedBy", "duration",
    "attempts", "cost", "candidates", "error",
)


def _product():
    return P3Job.params_json["productCode"].as_string()


def _candidates():
    return (
        select(func.count(P3JobFile.id))
        .where(
            P3JobFile.job_id == P3Job.id,
            P3JobFile.direction == DIRECTION_OUT,
            P3JobFile.name.like("candidate-%.glb"),
        )
        .correlate(P3Job)
        .scalar_subquery()
    )


def _submitted_by():
    key_name = (
        select(P3ApiKey.name)
        .where(P3ApiKey.id == P3Job.api_key_id, P3ApiKey.tenant_id == P3Job.tenant_id)
        .correlate(P3Job)
        .scalar_subquery()
    )
    user_name = (
        select(User.name)
        .where(User.id == P3Job.created_by_user_id, User.tenant_id == P3Job.tenant_id)
        .correlate(P3Job)
        .scalar_subquery()
    )
    return func.coalesce(key_name, user_name)


def _tenant_name():
    return select(Tenant.name).where(Tenant.id == P3Job.tenant_id).correlate(P3Job).scalar_subquery()


def _duration(db: Session):
    if db.get_bind().dialect.name == "postgresql":
        return func.extract("epoch", P3Job.finished_at - P3Job.started_at)
    return (func.julianday(P3Job.finished_at) - func.julianday(P3Job.started_at)) * 86400.0


def filter_columns(all_tenants: bool) -> Dict[str, Any]:
    """Whitelisted filter fields (the translator rejects anything else)."""
    cols: Dict[str, Any] = {
        "status": P3Job.status,
        "kind": P3Job.kind,
        "engine": P3Job.engine,
        "created": P3Job.created_at,
    }
    if all_tenants:
        cols["tenant"] = P3Job.tenant_id
    return cols


def sort_expression(db: Session, sort_by: str):
    """``None`` for an unknown column (the service answers 422)."""
    return {
        "created": P3Job.created_at,
        "kind": P3Job.kind,
        "status": P3Job.status,
        "engine": P3Job.engine,
        "product": _product(),
        "submittedBy": _submitted_by(),
        "duration": _duration(db),
        "attempts": P3Job.attempts,
        "cost": P3Job.cost_usd,
        "candidates": _candidates(),
        "error": P3Job.error_code,
        "tenant": _tenant_name(),
    }.get(sort_by)


def base_query(db: Session, tenant_id: Optional[str]) -> Query:
    q = db.query(P3Job)
    if tenant_id is not None:
        q = q.filter(P3Job.tenant_id == tenant_id)
    return q


def apply(
    db: Session,
    q: Query,
    *,
    search: Optional[str],
    clause,
    sort_expr,
    sort_desc: bool,
) -> Query:
    if clause is not None:
        q = q.filter(clause)
    term = (search or "").strip()
    if term:
        safe = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        q = q.filter(
            or_(_product().ilike(f"%{safe}%", escape="\\"), P3Job.id.ilike(f"{safe}%", escape="\\"))
        )
    if sort_expr is None:
        sort_expr, sort_desc = P3Job.created_at, True
    primary = sort_expr.desc() if sort_desc else sort_expr.asc()
    return q.order_by(primary.nulls_last(), P3Job.created_at.desc(), P3Job.id.desc())


def page(q: Query, page_index: int, page_size: int) -> Tuple[List[P3Job], int]:
    total = q.order_by(None).count()
    return q.offset(page_index * page_size).limit(page_size).all(), total


def at(q: Query, index: int) -> Tuple[Optional[P3Job], int]:
    total = q.order_by(None).count()
    return q.offset(index).limit(1).first(), total


def get(db: Session, tenant_id: Optional[str], job_id: str) -> Optional[P3Job]:
    return base_query(db, tenant_id).filter(P3Job.id == job_id).first()


# ── batched lookups for one page ───────────────────────────────────────────

def candidate_counts(db: Session, jobs: Sequence[P3Job]) -> Dict[str, int]:
    ids = [j.id for j in jobs if j.kind == KIND_MODEL]
    if not ids:
        return {}
    rows = (
        db.query(P3JobFile.job_id, func.count(P3JobFile.id))
        .filter(
            P3JobFile.job_id.in_(ids),
            P3JobFile.direction == DIRECTION_OUT,
            P3JobFile.name.like("candidate-%.glb"),
        )
        .group_by(P3JobFile.job_id)
        .all()
    )
    return {job_id: count for job_id, count in rows}


def key_names(db: Session, jobs: Sequence[P3Job]) -> Dict[Tuple[str, str], str]:
    pairs = {(j.tenant_id, j.api_key_id) for j in jobs if j.api_key_id}
    if not pairs:
        return {}
    rows = db.query(P3ApiKey).filter(P3ApiKey.id.in_([k for _, k in pairs])).all()
    return {(r.tenant_id, r.id): r.name for r in rows if (r.tenant_id, r.id) in pairs}


def user_names(db: Session, jobs: Sequence[P3Job]) -> Dict[Tuple[str, str], str]:
    pairs = {(j.tenant_id, j.created_by_user_id) for j in jobs if j.created_by_user_id}
    if not pairs:
        return {}
    rows = db.query(User.tenant_id, User.id, User.name).filter(User.id.in_([u for _, u in pairs])).all()
    return {(t, i): n for t, i, n in rows if (t, i) in pairs}


def tenant_names(db: Session, jobs: Sequence[P3Job]) -> Dict[str, str]:
    ids = {j.tenant_id for j in jobs}
    if not ids:
        return {}
    return dict(db.query(Tenant.id, Tenant.name).filter(Tenant.id.in_(list(ids))).all())
