"""The contact step of the public designer page (card planner3d-studio s7-customer-page.md, crew s14).

A guest leaves a name, a phone and the consent tick; the design then reaches the CRM the way the public planner's does:
one signed ``design.saved`` event with the person, from which the CRM makes a NEW lead and links the customer whose phone,
else email, matches. The guest always gets the same answer and never hears about the lead. Later saves send the same
person with a higher revision, until a salesperson opens the design from the lead (``take_over``).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.secrets import decrypt_secret, encrypt_secret

from ..models import P3StudioDesign, P3StudioDesignVersion
from ..services import company_service, design_service, events_service
from ..services.errors import P3Error
from . import designs
from .auth import StudioUser
from .lines import design_lines

logger = logging.getLogger(__name__)

THANKS = {"sent": True}
NOT_SENT = "Your details were not sent. Please try again later."
NAME_MAX = 200


def consent_text(db: Session, user: StudioUser) -> Optional[str]:
    """The sentence beside the tick, the one that is stored; None when the page is closed."""
    planner = company_service.resolve_studio_public(db, user.company_code)
    if planner is None or planner.tenant_id != user.tenant_id:
        return None
    return design_service.consent_sentence(company_service.shown_name(db, planner))


def details_sent(db: Session, user: StudioUser) -> bool:
    """Whether this visitor's design has details already (``send`` keeps the first): the studio then shows no form."""
    return db.query(P3StudioDesign.id).filter(
        P3StudioDesign.id == user.design_id, P3StudioDesign.tenant_id == user.tenant_id, P3StudioDesign.person_encrypted.isnot(None)
    ).first() is not None


def _person(b: Dict[str, Any]) -> Dict[str, Optional[str]]:
    name = design_service._clean_name(b.get("name"))
    if not name or len(name) > NAME_MAX:
        raise designs.invalid("name", "Enter your name.")
    mobile = design_service._mobile(b["phone"]) if isinstance(b.get("phone"), str) else None
    if mobile is None:
        raise designs.invalid("phone", "That phone number does not look right.")
    email = b["email"].strip() if isinstance(b.get("email"), str) else ""
    if email and (not design_service.EMAIL_RE.match(email) or design_service._has_invisible(email)):
        raise designs.invalid("email", "That email does not look right.")
    if b.get("consent") is not True:
        raise designs.invalid("consent", "Tick the box so we may contact you.")
    return {"name": name, "mobile": mobile, "email": email or None}


def _version(db: Session, user: StudioUser, row: P3StudioDesign) -> P3StudioDesignVersion:
    """The saved version that holds the drawing as it is now; a new one when there is none (at the guest's version
    limit, the newest)."""
    newest = designs.saved_versions(db, row).order_by(P3StudioDesignVersion.version.desc()).first()
    if newest is not None and (newest.draft_json == row.draft_json or row.version_count >= designs.GUEST_MAX_VERSIONS):
        return newest
    return designs.add_version(db, user.name, row, None)


def send(db: Session, user: StudioUser, design_id: str, body: Any) -> Dict[str, Any]:
    if not user.guest:
        raise P3Error(409, "not_available", "Only a visitor of the public page sends their details here.")
    person = _person(body if isinstance(body, dict) else {})
    text = consent_text(db, user)
    if text is None:
        raise P3Error(404, "not_found", "This page is not available.")
    row = designs.get_row(db, user, design_id, lock=True)
    if row.person_encrypted or row.lead_ref:
        db.rollback()  # sent before, or already a lead's design: nothing changes, and the guest is told the same
        return dict(THANKS)
    version = _version(db, user, row)
    row.person_encrypted = encrypt_secret(person)
    row.consent_json = {"contact": True, "marketing": False, "text": text, "acceptedAt": designs._iso(datetime.now(timezone.utc))}
    ids = events_service.add_event_deliveries(
        db, row.tenant_id, events_service.EVENT_DESIGN_SAVED,
        event_data(user, row, version.version, version.created_at, version.draft_json),
    )
    if not ids:  # nobody listens for saved designs: never thank a visitor for details that reach no one
        db.rollback()
        logger.error("studio design %s: no active receiver for %s, visitor details not sent", design_id, events_service.EVENT_DESIGN_SAVED)
        raise P3Error(503, "not_sent", NOT_SENT)
    db.commit()
    events_service.enqueue(ids)
    return dict(THANKS)


def event_data(user: StudioUser, row: P3StudioDesign, number: int, saved_at: datetime, draft: Any) -> Dict[str, Any]:
    return {
        "designId": row.id, "revision": number, "company": user.company_code, "plannerCode": row.planner_code,
        "savedAt": designs._iso(saved_at), "person": decrypt_secret(row.person_encrypted), "consent": row.consent_json,
        "lines": design_lines(draft),
    }


def take_over(db: Session, tenant_id: str, company_id: str, lead_id: str, design_id: Optional[str]) -> Optional[P3StudioDesign]:
    """The customer's own design becomes the lead's when a salesperson opens it from the CRM. Only a guest design of this
    company with details sent and no lead yet; anything else changes nothing. Does not commit."""
    if not design_id:
        return None
    row = (
        db.query(P3StudioDesign)
        .filter(
            P3StudioDesign.id == design_id, P3StudioDesign.tenant_id == tenant_id, P3StudioDesign.company_id == company_id,
            P3StudioDesign.guest.is_(True), P3StudioDesign.person_encrypted.isnot(None), P3StudioDesign.lead_ref.is_(None),
        )
        .with_for_update()
        .first()
    )
    if row is not None:
        designs.hand_over(db, row, lead_id)
    return row


