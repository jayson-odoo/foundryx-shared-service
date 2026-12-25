"""The daily clean-up of the public designer page (DESIGNER-3D-FINISH S6, BL-SS-384; approved by crew).

Removes a guest design, versions included, 30 days after its last change or visit (``guest.resume``) when no details were sent and it has no lead.
A design with details sent, or linked to a lead, is never touched. Platform-wide, like the other 3D Planner ticks.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional

from sqlalchemy.orm import Query, Session

from ..models import P3StudioDesign, P3StudioDesignVersion

KEEP_DAYS = 30


def _due(db: Session, now: Optional[datetime]) -> Query:
    before = (now or datetime.now(timezone.utc)) - timedelta(days=KEEP_DAYS)
    return db.query(P3StudioDesign.id).filter(
        P3StudioDesign.guest.is_(True), P3StudioDesign.person_encrypted.is_(None), P3StudioDesign.lead_ref.is_(None),
        P3StudioDesign.updated_at < before,
    )


def due_ids(db: Session, *, now: Optional[datetime] = None) -> List[str]:
    return [i for (i,) in _due(db, now).order_by(P3StudioDesign.updated_at).all()]


def count(db: Session, *, now: Optional[datetime] = None) -> int:
    """The dry run: how many ``remove`` would take."""
    return _due(db, now).count()


def remove(db: Session, *, now: Optional[datetime] = None) -> int:
    """One design per transaction. The rule is checked again on the locked row, so one that got its details or a lead
    since the list was read stays."""
    ids = due_ids(db, now=now)
    db.rollback()
    removed = 0
    for design_id in ids:
        if _due(db, now).filter(P3StudioDesign.id == design_id).with_for_update().first() is not None:
            db.query(P3StudioDesignVersion).filter(P3StudioDesignVersion.design_id == design_id).delete(synchronize_session=False)
            db.query(P3StudioDesign).filter(P3StudioDesign.id == design_id).delete(synchronize_session=False)
            removed += 1
        db.commit()
    return removed
