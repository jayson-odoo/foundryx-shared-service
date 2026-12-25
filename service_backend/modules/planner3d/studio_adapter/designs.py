"""Studio designs: create, list, get, rename, draft save with If-Match, versions (plan D6, D7).

The draft is the EDS design document, stored as sent (2 MB cap) and returned as is. Scope is the
token's tenant and company: another company's design answers 404, never 403.
"""
from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Query, Session

from ..models import P3StudioDesign, P3StudioDesignVersion
from ..services.errors import P3Error
from .auth import GUEST_NAME, StudioUser

logger = logging.getLogger(__name__)

DRAFT_MAX_BYTES = 2 * 1024 * 1024
# A visitor of the public page draws one bathroom; real designs are under 10 KB.
GUEST_DRAFT_MAX_BYTES = 256 * 1024
NAME_MAX = 120
ID_PREFIX = "sdn_"
DEFAULT_NAME = "Untitled design"
# A public guest (G3) keeps at most this many versions of its one design (each copies the draft).
GUEST_MAX_VERSIONS = 20
GUEST_REF_PREFIX = "guest:"
LEAD_FIXED = "This design belongs to the customer's lead. The lead cannot be changed."
TAKEN_OVER = "Sorento is working on this design now. You can still look at it."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def invalid(field: str, message: str) -> P3Error:
    return P3Error(422, "validation_error", message, details=[{"loc": ["body", field], "msg": message, "type": "validation_error"}])


def empty_draft() -> Dict[str, Any]:
    """The same empty document EDS's own mock creates (one ground level, nothing on it)."""
    lists = ("beams", "cabinets", "ceilingExtrusions", "columns", "curtains", "dimensions", "lightPoints", "mepConnections",
             "mepPoints", "openings", "referenceLines", "rooms", "runs", "stairOpenings", "trims", "underlays", "walls", "worktops")
    level = {"id": "level-1", "name": "Ground", "elevation": 0, "floorToFloorHeight": 2700, **{k: [] for k in lists}}
    return {"schemaVersion": 1, "engineVersion": "sorento-studio", "levels": [level], "outdoorAreas": []}


def check_draft(draft: Any, *, guest: bool = False) -> Dict[str, Any]:
    if not isinstance(draft, dict) or not isinstance(draft.get("levels"), list):
        raise invalid("draft", "The design document is not readable.")
    if len(json.dumps(draft, separators=(",", ":"))) > (GUEST_DRAFT_MAX_BYTES if guest else DRAFT_MAX_BYTES):
        raise invalid("draft", f"The design is over the {'256 KB' if guest else '2 MB'} limit.")
    return draft


def check_name(name: Any, *, required: bool) -> Optional[str]:
    if name is None and not required:
        return None
    text = " ".join(name.split()) if isinstance(name, str) else ""
    if not text or len(text) > NAME_MAX:
        raise invalid("name", f"Give the design a name of 1 to {NAME_MAX} characters.")
    return text


def _get(db: Session, user: StudioUser, design_id: str, *, lock: bool = False) -> P3StudioDesign:
    q = db.query(P3StudioDesign).filter(
        P3StudioDesign.id == design_id, P3StudioDesign.tenant_id == user.tenant_id, P3StudioDesign.company_id == user.company_id
    )
    row = (q.with_for_update() if lock else q).first()
    # A visitor's design is nobody else's until "Open designer" on its lead hands it over (``contact.take_over``).
    if row is None or (row.guest and not user.guest and not row.lead_ref):
        raise P3Error(404, "not_found", "Design not found.")
    return row


def _get_to_change(db: Session, user: StudioUser, design_id: str) -> P3StudioDesign:
    """The locked row, unless a salesperson works on this guest's design already: then the guest can only look."""
    row = _get(db, user, design_id, lock=True)
    if user.guest and row.lead_ref:
        db.rollback()
        raise P3Error(409, "taken_over", TAKEN_OVER)
    return row


def get_row(db: Session, user: StudioUser, design_id: str, *, lock: bool = False) -> P3StudioDesign:
    return _get(db, user, design_id, lock=lock)


def saved_versions(db: Session, row: P3StudioDesign) -> Query:
    return db.query(P3StudioDesignVersion).filter(
        P3StudioDesignVersion.design_id == row.id, P3StudioDesignVersion.tenant_id == row.tenant_id)


def hand_over(db: Session, row: P3StudioDesign, lead_ref: str) -> None:
    """Link a guest's locked design to its lead. What the guest sees stops here (crew s16): the drawing as it is now, kept as
    a version, and its name. Does not commit."""
    newest = saved_versions(db, row).order_by(P3StudioDesignVersion.version.desc()).first()
    if newest is None or newest.draft_json != row.draft_json:
        newest = add_version(db, GUEST_NAME, row, None)
    row.handover_json = {"version": newest.version, "name": row.name, "draftVersion": row.draft_version}
    row.lead_ref = lead_ref


def version_out(v: P3StudioDesignVersion) -> Dict[str, Any]:
    return {"version": v.version, "label": v.label, "kind": "manual", "frozen": True,
            "createdAt": _iso(v.created_at), "createdBy": v.created_by_name}


def summary(row: P3StudioDesign, lead_name: Optional[str] = None) -> Dict[str, Any]:
    return {"id": row.id, "name": row.name, "leadId": row.lead_ref, "leadName": lead_name if row.lead_ref else None, "thumbnailUrl": None,
            "updatedAt": _iso(row.updated_at), "versionCount": row.version_count, "frozen": False}


def full(db: Session, user: StudioUser, row: P3StudioDesign) -> Dict[str, Any]:
    from .leads import names

    if user.guest and row.lead_ref:
        return _as_handed_over(db, user, row)
    lead_ref = None if user.guest else row.lead_ref  # a guest never sees the CRM lead (G5)
    lead_name = names(db, row.company_id, [lead_ref]).get(lead_ref) if lead_ref else None
    return {"id": row.id, "name": row.name, "orgId": user.company_code, "leadId": lead_ref, "leadName": lead_name,
            "draft": row.draft_json, "draftVersion": row.draft_version, "updatedAt": _iso(row.updated_at),
            "versions": [version_out(v) for v in saved_versions(db, row).order_by(P3StudioDesignVersion.version)]}


def _as_handed_over(db: Session, user: StudioUser, row: P3StudioDesign) -> Dict[str, Any]:
    """The guest's answer once a salesperson works on the design: nothing of the staff's work, names or labels."""
    kept = row.handover_json
    if not kept:  # never the live design instead
        raise P3Error(404, "not_found", "Design not found.")
    versions = saved_versions(db, row).filter(P3StudioDesignVersion.version <= kept["version"]).order_by(P3StudioDesignVersion.version).all()
    last = versions[-1]
    return {"id": row.id, "name": kept["name"], "orgId": user.company_code, "leadId": None, "leadName": None,
            "draft": last.draft_json, "draftVersion": kept["draftVersion"], "updatedAt": _iso(last.created_at),
            "versions": [version_out(v) for v in versions]}


def create(db: Session, user: StudioUser, body: Any, *, planner_code: Optional[str] = None) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    name = check_name(b.get("name"), required=False) or DEFAULT_NAME
    draft = check_draft(b["draft"]) if b.get("draft") is not None else empty_draft()
    lead = b.get("leadId")
    now = _now()
    row = P3StudioDesign(
        id=ID_PREFIX + secrets.token_hex(16), tenant_id=user.tenant_id, company_id=user.company_id, name=name,
        lead_ref=lead[:100] if isinstance(lead, str) and lead else None, draft_json=draft, draft_version=1,
        version_count=0, guest=user.guest, planner_code=planner_code, created_by_ref=user.user_ref, created_at=now, updated_at=now,
    )
    db.add(row)
    db.commit()
    return full(db, user, row)


def list_(db: Session, user: StudioUser, *, q: Optional[str], lead_id: Optional[str], unlinked: bool) -> List[Dict[str, Any]]:
    query = db.query(P3StudioDesign).filter(P3StudioDesign.tenant_id == user.tenant_id, P3StudioDesign.company_id == user.company_id)
    if lead_id:
        query = query.filter(P3StudioDesign.lead_ref == lead_id)
    elif unlinked:
        query = query.filter(P3StudioDesign.lead_ref.is_(None))
    # A public guest's design reaches the staff list once it is linked to a lead (G4), never before.
    query = query.filter(P3StudioDesign.lead_ref.isnot(None) | P3StudioDesign.guest.is_(False))
    rows = query.order_by(P3StudioDesign.updated_at.desc()).limit(500).all()
    needle = (q or "").strip().lower()
    from .leads import names

    lead_names = names(db, user.company_id, [r.lead_ref for r in rows])
    return [summary(r, lead_names.get(r.lead_ref)) for r in rows if not needle or needle in r.name.lower()]


def rename(db: Session, user: StudioUser, design_id: str, body: Any) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    row = _get_to_change(db, user, design_id)
    name = check_name(b.get("name"), required=False)
    if "leadId" in b and not user.guest:  # a guest renames only; leads are linked by the CRM (G4)
        lead = b["leadId"]
        lead_ref = lead[:100] if isinstance(lead, str) and lead else None
        if lead_ref != row.lead_ref:
            if row.guest:
                db.rollback()
                raise P3Error(409, "lead_fixed", LEAD_FIXED)
            row.lead_ref = lead_ref
            row.quotation_json = None  # it was the other lead's quotation
    if name:
        row.name = name
    row.updated_at = _now()
    db.commit()
    return full(db, user, row)


def save_draft(db: Session, user: StudioUser, design_id: str, body: Any, if_match: Optional[str]) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    row = _get_to_change(db, user, design_id)
    draft = check_draft(b.get("draft"), guest=user.guest)
    if (if_match or "").strip().strip('"') != str(row.draft_version):
        db.rollback()
        msg = "Someone else saved this design. Reload it to see the newest copy."
        raise P3Error(409, "version_conflict", msg, details=[{"loc": [], "msg": msg, "type": "version_conflict"}])
    row.draft_json = draft
    row.draft_version += 1
    row.updated_at = _now()
    db.commit()
    return {"draftVersion": row.draft_version, "updatedAt": _iso(row.updated_at)}


def version_document(db: Session, user: StudioUser, design_id: str, number: str) -> Dict[str, Any]:
    """The frozen document of one saved version, as EDS reads it (the bare design file)."""
    row = _get(db, user, design_id)
    n = int(number) if number.isdigit() else 0
    if user.guest and row.lead_ref and n > (row.handover_json or {}).get("version", 0):
        n = 0  # a version saved by staff
    version = saved_versions(db, row).filter(P3StudioDesignVersion.version == n).first() if n > 0 else None
    if version is None:
        raise P3Error(404, "not_found", "Version not found.")
    return version.draft_json


def save_version(db: Session, user: StudioUser, design_id: str, body: Any) -> Dict[str, Any]:
    b = body if isinstance(body, dict) else {}
    row = _get_to_change(db, user, design_id)
    if user.guest and row.version_count >= GUEST_MAX_VERSIONS:
        raise P3Error(409, "version_limit", f"This design already has {GUEST_MAX_VERSIONS} versions.")
    version = add_version(db, user.name, row, b.get("label"))
    deliveries = _lead_event(db, user, row, version.version, version.created_at)
    db.commit()
    if deliveries:
        from ..services import events_service

        events_service.enqueue(deliveries)
    return version_out(version)


def add_version(db: Session, author: str, row: P3StudioDesign, label: Any) -> P3StudioDesignVersion:
    """A frozen copy of the locked ``row``'s draft. Does not commit."""
    number = row.version_count + 1
    label = check_name(label, required=False) or f"Version {number}"
    version = P3StudioDesignVersion(
        tenant_id=row.tenant_id, design_id=row.id, version=number, label=label, draft_json=row.draft_json,
        created_by_name=author, created_at=_now(),
    )
    row.version_count = number
    row.updated_at = version.created_at
    db.add(version)
    return version


def _lead_event(db: Session, user: StudioUser, row: P3StudioDesign, number: int, saved_at: datetime) -> List[str]:
    """A saved version of a lead's design goes to the CRM lead (plan s3 D4-D6): the public planner's
    signed ``design.saved`` path, with ``leadId`` and the product lines instead of a person. Added in
    the same transaction as the version. A guest's design with details sent and no lead opened yet sends the
    person again (``contact.event_data``); any other design without a lead sends nothing."""
    from ..services import events_service

    if not row.lead_ref:
        if not row.person_encrypted:
            return []
        from .contact import event_data

        try:
            data = event_data(user, row, number, saved_at, row.draft_json)
        except InvalidToken:  # the encryption key changed: the save itself still counts
            logger.error("studio design %s: the stored visitor details cannot be read, lead not updated", row.id)
            return []
        return events_service.add_event_deliveries(db, row.tenant_id, events_service.EVENT_DESIGN_SAVED, data)
    from .lines import design_lines

    data = {
        "designId": row.id, "revision": number, "company": user.company_code, "savedAt": _iso(saved_at),
        "leadId": row.lead_ref, "lines": design_lines(row.draft_json),
    }
    return events_service.add_event_deliveries(db, row.tenant_id, events_service.EVENT_DESIGN_SAVED, data)
