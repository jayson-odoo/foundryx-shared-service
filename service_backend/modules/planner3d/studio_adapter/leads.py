"""CRM leads in the designer studio (plan planner3d-studio s3 D1-D3).

The CRM puts the lead on the launch ticket; nothing here calls the CRM. Each lead seen on a ticket
is kept per company (``p3_studio_lead``) so the studio can label a design with its customer and
its lead picker can find it. A launch with a lead opens that lead's newest design, or makes one.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from ..models import P3StudioDesign, P3StudioLead
from ..services.errors import P3Error
from .auth import Launch, StudioUser

SEARCH_LIMIT = 20


def _now() -> datetime:
    return datetime.now(timezone.utc)


def remember(db: Session, tenant_id: str, company_id: str, lead: Dict[str, Optional[str]]) -> P3StudioLead:
    row = db.query(P3StudioLead).filter(P3StudioLead.company_id == company_id, P3StudioLead.lead_id == lead["id"]).first()
    if row is None:
        row = P3StudioLead(tenant_id=tenant_id, company_id=company_id, lead_id=lead["id"])
        db.add(row)
    row.code, row.customer, row.seen_at = lead.get("code"), lead.get("customer"), _now()
    return row


def names(db: Session, company_id: str, lead_ids: Iterable[Optional[str]]) -> Dict[str, Optional[str]]:
    ids = {i for i in lead_ids if i}
    if not ids:
        return {}
    rows = db.query(P3StudioLead).filter(P3StudioLead.company_id == company_id, P3StudioLead.lead_id.in_(ids)).all()
    return {r.lead_id: r.customer for r in rows}


def open_design(db: Session, launch: Launch) -> Optional[str]:
    """The design a lead launch opens: the lead's newest design in that company, or a new empty one."""
    if not launch.lead:
        return None
    from .contact import take_over
    from .designs import DEFAULT_NAME, ID_PREFIX, empty_draft

    lead = remember(db, launch.tenant_id, launch.company_id, launch.lead)
    taken = take_over(db, launch.tenant_id, launch.company_id, lead.lead_id, launch.lead.get("designId"))
    if taken is not None:
        db.commit()
        return taken.id
    row = (
        db.query(P3StudioDesign)
        .filter(P3StudioDesign.company_id == launch.company_id, P3StudioDesign.lead_ref == lead.lead_id)
        .order_by(P3StudioDesign.created_at.desc())
        .first()
    )
    if row is None:
        now = _now()
        name = " ".join(p for p in (lead.code, lead.customer) if p)[:120] or DEFAULT_NAME
        row = P3StudioDesign(
            id=ID_PREFIX + secrets.token_hex(16), tenant_id=launch.tenant_id, company_id=launch.company_id, name=name,
            lead_ref=lead.lead_id, draft_json=empty_draft(), draft_version=1, version_count=0,
            created_by_ref=launch.user_ref, created_at=now, updated_at=now,
        )
        db.add(row)
    db.commit()
    return row.id


def _out(row: P3StudioLead) -> Dict[str, Any]:
    """The EcoHub lead shape EDS maps (lib/ecohub-leads.ts toStudioLead)."""
    return {"id": row.lead_id, "lead_ref": row.code or row.lead_id, "client": {"full_name": row.customer}, "status": "open"}


def get(db: Session, user: StudioUser, lead_id: str) -> Dict[str, Any]:
    row = db.query(P3StudioLead).filter(P3StudioLead.company_id == user.company_id, P3StudioLead.lead_id == lead_id).first()
    if row is None:
        raise P3Error(404, "not_found", "Lead not found.")
    return _out(row)


def search(db: Session, user: StudioUser, q: Any) -> Dict[str, Any]:
    needle = q.strip().lower() if isinstance(q, str) else ""
    rows = (
        db.query(P3StudioLead)
        .filter(P3StudioLead.company_id == user.company_id)
        .order_by(P3StudioLead.seen_at.desc())
        .limit(500)
        .all()
    )
    hits: List[P3StudioLead] = [
        r for r in rows if not needle or needle in (r.code or "").lower() or needle in (r.customer or "").lower()
    ]
    return {"leads": [_out(r) for r in hits[:SEARCH_LIMIT]]}
