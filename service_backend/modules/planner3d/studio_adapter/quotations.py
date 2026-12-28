"""Send to lead quotation (plan planner3d-studio s6): one saved version of a lead's design to the CRM.

The CRM makes or updates the quotation and checks the person's rights; ``user_ref`` is the CRM user id the launch
ticket carried, so the studio can only name the person who signed in. A refusal the salesperson can act on is passed
on in the CRM's own words. Anything else (CRM down, wrong key, the key's right not ticked) is one plain 503.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from ..models import P3StudioDesign, P3StudioDesignVersion
from ..services import catalogue_service
from ..services.catalogue_service import CatalogueUnavailable
from ..services.errors import P3Error
from . import designs
from .auth import StudioUser
from .lines import design_lines

logger = logging.getLogger(__name__)

UNAVAILABLE = "The quotation could not be sent to the CRM. Try again in a minute."
# The key's own set-up (its right, its company), never the person's fault.
KEY_REFUSED = ("permission_denied", "planner_company_unresolved")
# Worded by the CRM for a developer: said here for the salesperson.
PLAIN_REFUSAL = {"planner_design_taken": "This design already belongs to another lead in the CRM."}
ANSWER_TEXT = ("quotationId", "quotationNumber", "status", "total")


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _unavailable(design_id: str, reason: str) -> P3Error:
    logger.warning("planner3d studio: quotation of design %s not sent: %s", design_id, reason)
    return P3Error(503, "service_unavailable", UNAVAILABLE)


def _version(db: Session, row: P3StudioDesign, wanted: Any) -> P3StudioDesignVersion:
    number = wanted if isinstance(wanted, int) and not isinstance(wanted, bool) else row.version_count
    # Compared here first: a number past the database's integer size is an error there, not "no such version".
    version = None if not 1 <= number <= row.version_count else (
        db.query(P3StudioDesignVersion)
        .filter(P3StudioDesignVersion.tenant_id == row.tenant_id, P3StudioDesignVersion.design_id == row.id,
                P3StudioDesignVersion.version == number)
        .first()
    )
    if version is None:
        raise P3Error(422, "no_version", "Save a version of this design first.")
    return version


def _page_url(value: Any) -> Optional[str]:
    """The quotation's page in the CRM, or None: the studio makes it a link, so only a full web address passes."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    return value if parts.scheme in ("https", "http") and parts.netloc else None


def _refusal(body: Any) -> Dict[str, Any]:
    """The CRM's ``{message, code}``, at the top or under FastAPI's ``detail``."""
    if isinstance(body, dict) and isinstance(body.get("detail"), dict):
        body = body["detail"]
    return body if isinstance(body, dict) else {}


def send(db: Session, user: StudioUser, design_id: str, body: Any) -> Dict[str, Any]:
    row = designs.get_row(db, user, design_id)
    if user.guest:
        raise P3Error(409, "not_available", "Sending a quotation is not available to guests.")
    if not row.lead_ref:
        raise P3Error(409, "no_lead", "Link a lead to this design first.")
    version = _version(db, row, body.get("version") if isinstance(body, dict) else None)
    lines = design_lines(version.draft_json)
    if not lines:
        raise P3Error(422, "no_products", "Add a product to the design first.")
    number = version.version
    try:
        status, answer = catalogue_service.send_quotation(db, user.tenant_id, {
            "company": user.company_code, "leadId": row.lead_ref, "userId": user.user_ref, "designId": row.id,
            "revision": number, "lines": lines,
        })
    except CatalogueUnavailable as exc:
        raise _unavailable(design_id, str(exc)) from None
    if status in (403, 404, 409, 422):
        refusal = _refusal(answer)
        message = refusal.get("message")
        if refusal.get("code") not in KEY_REFUSED and isinstance(message, str) and message.strip():
            code = str(refusal.get("code") or "refused")
            raise P3Error(status, code, PLAIN_REFUSAL.get(code, message.strip()[:500]))
    count = answer.get("itemCount") if isinstance(answer, dict) else None
    # The figures shown are the CRM's own, so an answer without them is no answer.
    if status != 200 or type(count) is not int or not all(isinstance(answer.get(k), str) for k in ANSWER_TEXT):
        raise _unavailable(design_id, f"status {status}")

    # The CRM never goes back to an older version, so what it quoted may be newer than what was sent.
    quoted = answer.get("revision")
    if isinstance(quoted, int) and not isinstance(quoted, bool) and quoted > 0:
        number = quoted

    # The CRM call held no row: lock now, so two answers count one after the other.
    db.expire_all()
    row = designs.get_row(db, user, design_id, lock=True)
    stored = {
        **{k: answer[k] for k in ANSWER_TEXT}, "version": number, "syncedAt": _iso(datetime.now(timezone.utc)),
        "syncCount": int((row.quotation_json or {}).get("syncCount") or 0) + 1,
    }
    row.quotation_json = stored
    db.commit()
    skipped = [c for c in answer.get("skippedProductCodes") or [] if isinstance(c, str)]
    return {
        "designId": design_id, "version": number, "engineVersion": "", "quotationId": stored["quotationId"],
        "quotationNumber": stored["quotationNumber"], "status": stored["status"], "created": answer.get("created") is True,
        "syncCount": stored["syncCount"], "syncedAt": stored["syncedAt"],
        "itemCount": count, "previewTotal": stored["total"],
        "quotationTotal": stored["total"], "excludedGroups": [], "notPriced": [], "differences": [],
        "quotationUrl": _page_url(answer.get("quotationUrl")), "skippedProductCodes": skipped,
        "warnings": [{"code": "not_in_catalogue", "message": f"{c} is not in the catalogue, so it has no line."} for c in skipped],
    }


def link(db: Session, user: StudioUser, design_id: str) -> Dict[str, Any]:
    """The quotation the last Send answered. Its state in the CRM may have moved on since."""
    row = designs.get_row(db, user, design_id)
    q = (row.quotation_json or {}) if not user.guest else {}
    return {
        "designId": row.id, "exists": bool(q), "editable": q.get("status") == "draft", "engineVersion": "",
        "quotationId": q.get("quotationId", ""), "quotationNumber": q.get("quotationNumber", ""),
        "status": q.get("status", ""), "syncCount": q.get("syncCount", 0), "syncedAt": q.get("syncedAt", ""),
        "total": q.get("total", "0.00"), "version": q.get("version", 0),
    }
