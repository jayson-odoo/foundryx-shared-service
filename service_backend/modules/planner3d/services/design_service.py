"""Designs saved from the public planner (PLANNER-3D-PUB-S3, contract 5.5, 7.3, 9).

Save = check the body, check every product code against the company's catalogue (the
same placeable rows the page shows), then store the design AND queue its ``design.saved``
lead event in ONE commit, so a stored design always has its event and a refused one
leaves nothing behind. Person details are Fernet-encrypted at rest, never returned by a
public route and never logged. Prices are never accepted or stored: the CRM prices the
lead from its own catalogue, the page prices the list live.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import secrets
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.config import settings
from app.models.form import FORM_HONEYPOT_FIELD
from app.models.tenant import Tenant
from app.secrets import decrypt_secret, encrypt_secret

from ..models import P3Design
from . import capture_service, catalogue_service, company_service, events_service, settings_service
from .company_service import PublicPlanner
from .errors import P3Error

SCENE_MAX_BYTES = 512 * 1024
MAX_LINES = 200
MAX_QUANTITY = 99
MIN_ROOM_MM, MAX_ROOM_MM = 1000, 6000
MIN_HEIGHT_MM, MAX_HEIGHT_MM = 1800, 4000
REF_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
EMAIL_RE = re.compile(r"^(?=.{1,254}$)[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s.]{2,}$")
MOBILE_CHARS = set("0123456789+ -().")
DESIGN_PREFIX = "dsn_"
# Scene whitelist (PLANNER-3D-PUB-S4, security review of #392): the page's own shape,
# `service_frontend/lib/planner3d/room.ts` `Design`, read the way its `readDesign` reads it.
WALLS = ("north", "west", "east", "south")
ROTATIONS = (0, 90, 180, 270)
SCENE_ID_MAX, SCENE_CODE_MAX = 64, 100
# No scene number (mm or degrees) is anywhere near this; it also keeps a 400-digit integer
# from reaching float maths (OverflowError -> 500).
SCENE_NUMBER_MAX = 1_000_000
# Removed from text that reaches the CRM: controls (Cc), format characters such as bidi
# marks, isolates, zero-width and BOM (Cf), the line / paragraph separators (Zl, Zp), and
# lone surrogates, private-use and unassigned code points (Cs, Co, Cn: a strict JSON parser
# in the CRM refuses a lone surrogate).
_INVISIBLE = ("Cc", "Cf", "Zl", "Zp", "Cs", "Co", "Cn")
# The same words as the router's unknown-company 404 (no enumeration through the message).
NOT_FOUND_MESSAGE = "This page is not available."


@dataclass(frozen=True)
class Saved:
    design_id: str
    revision: int
    edit_token: str
    share_url: str

    def out(self) -> Dict[str, Any]:
        return {
            "designId": self.design_id,
            "revision": self.revision,
            "editToken": self.edit_token,
            "shareUrl": self.share_url,
        }


def consent_sentence(display_name: str) -> str:
    """The one contact-consent sentence the page shows and the design stores (flow v2,
    crew answer s1 of 4/12/2026). No privacy link exists in SS, so that part is left out."""
    return f"I agree to {display_name} contacting me about this design."


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def share_url(code: str, design_id: str, ref: Optional[str]) -> str:
    query = {"design": design_id}
    if ref:
        query["ref"] = ref
    return f"{settings.frontend_url.rstrip('/')}/p/{code}/planner?{urlencode(query)}"


# ── body checks ─────────────────────────────────────────────────────────────

def is_honeypot(body: Any) -> bool:
    if not isinstance(body, dict):
        return False
    value = body.get(FORM_HONEYPOT_FIELD)
    return isinstance(value, str) and value.strip() != ""


def _clean_name(raw: Any) -> str:
    """The text without control, format or line-separator characters (``_INVISIBLE``), so
    nothing invisible or direction-flipping reaches the CRM."""
    if not isinstance(raw, str):
        return ""
    return "".join(c for c in raw if unicodedata.category(c) not in _INVISIBLE).strip()


def _has_invisible(text: str) -> bool:
    return any(unicodedata.category(c) in _INVISIBLE for c in text)


def _int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    return int(value)


def _mobile(raw: str) -> Optional[str]:
    """E.164 when typed with a country code (``+``); else as typed. No default country is
    assumed: the CRM knows its market. ``None`` when it cannot be a phone number."""
    text = raw.strip()
    if not text or len(text) > 32 or any(c not in MOBILE_CHARS for c in text):
        return None
    digits = "".join(c for c in text if c.isdigit())
    if not 7 <= len(digits) <= 15:
        return None
    if text.startswith("+"):
        return "+" + digits
    return text


def _scene_codes_ok(scene: Dict[str, Any], codes: set) -> bool:
    """Every product named in the scene is one of the checked lines, so the stored scene
    never names a product the catalogue check did not see. An entry with no readable code
    is not refused here: the whitelist rebuild drops it."""
    items = scene.get("items", [])
    if not isinstance(items, list):
        return False
    for item in items:
        code = item.get("code") if isinstance(item, dict) else None
        if isinstance(code, str) and code.strip() not in codes:
            return False
    return True


def _num(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        return abs(value) <= SCENE_NUMBER_MAX
    return math.isfinite(value) and abs(value) <= SCENE_NUMBER_MAX


def _text(value: Any, limit: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= limit


def _opening(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    if raw.get("kind") not in ("door", "window") or raw.get("wall") not in WALLS:
        return None
    if not _num(raw.get("centreMm")) or not _num(raw.get("widthMm")) or raw["widthMm"] <= 0:
        return None
    return {"kind": raw["kind"], "wall": raw["wall"], "centreMm": raw["centreMm"], "widthMm": raw["widthMm"]}


def _item(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    if not (_text(raw.get("id"), SCENE_ID_MAX) and _text(raw.get("code"), SCENE_CODE_MAX)
            and _text(raw.get("categoryCode"), SCENE_CODE_MAX)):
        return None
    sizes = ("alongMm", "depthMm", "heightMm")
    if not all(_num(raw.get(k)) and raw[k] > 0 for k in sizes):
        return None
    if not (_num(raw.get("mountMm")) and raw["mountMm"] >= 0 and _num(raw.get("x")) and _num(raw.get("z"))):
        return None
    if raw.get("rotation") not in ROTATIONS or isinstance(raw.get("rotation"), bool):
        return None
    if raw.get("wall") is not None and raw.get("wall") not in WALLS:
        return None
    return {
        "id": raw["id"], "code": raw["code"].strip(), "categoryCode": raw["categoryCode"],
        "alongMm": raw["alongMm"], "depthMm": raw["depthMm"], "heightMm": raw["heightMm"],
        "mountMm": raw["mountMm"], "x": raw["x"], "z": raw["z"],
        "rotation": int(raw["rotation"]), "wall": raw.get("wall"),
    }


def _rebuild_scene(scene: Dict[str, Any], room: Dict[str, Any]) -> Dict[str, Any]:
    """The scene as stored and served: only whitelisted fields, rebuilt key by key. The
    room is the checked room of the body; at most one door and one window; an item with a
    wrong type or a repeated id is dropped (the page drops them the same way)."""
    openings_raw = scene.get("openings") if isinstance(scene.get("openings"), list) else []
    openings: List[Dict[str, Any]] = []
    for kind in ("door", "window"):
        found = next((o for o in map(_opening, openings_raw) if o and o["kind"] == kind), None)
        if found:
            openings.append(found)
    items: List[Dict[str, Any]] = []
    ids: set = set()
    for raw in scene.get("items") if isinstance(scene.get("items"), list) else []:
        item = _item(raw)
        if item is None or item["id"] in ids:
            continue
        ids.add(item["id"])
        items.append(item)
    return {
        "room": {"widthMm": room["widthMm"], "lengthMm": room["lengthMm"], "heightMm": room["heightMm"]},
        "openings": openings,
        "items": items,
    }


@dataclass
class _Clean:
    ref: Optional[str]
    person: Dict[str, Optional[str]]
    marketing: bool
    room: Dict[str, Any]
    lines: List[Dict[str, Any]]
    scene: Optional[Dict[str, Any]]


def _clean(body: Any) -> _Clean:
    if not isinstance(body, dict):
        raise P3Error(422, "invalid_design", "The design could not be read.", {"fields": ["body"]})
    bad: List[str] = []

    ref_raw = body.get("ref")
    ref = ref_raw.strip() if isinstance(ref_raw, str) and REF_RE.match(ref_raw.strip()) else None

    person_raw = body.get("person") if isinstance(body.get("person"), dict) else {}
    name = _clean_name(person_raw.get("name"))
    if not name or len(name) > 200:
        bad.append("name")
    mobile = _mobile(person_raw.get("mobile")) if isinstance(person_raw.get("mobile"), str) else None
    if mobile is None:
        bad.append("mobile")
    email_raw = person_raw.get("email")
    email = email_raw.strip() if isinstance(email_raw, str) else ""
    if email and (not EMAIL_RE.match(email) or _has_invisible(email)):
        bad.append("email")

    consent = body.get("consent") if isinstance(body.get("consent"), dict) else {}
    if consent.get("contact") is not True:
        bad.append("consent")
    marketing = consent.get("marketing") is True

    room_raw = body.get("room") if isinstance(body.get("room"), dict) else {}
    width, length = _int(room_raw.get("widthMm")), _int(room_raw.get("lengthMm"))
    height = _int(room_raw.get("heightMm"))
    room_ok = (
        room_raw.get("shape", "rectangle") == "rectangle"
        and width is not None and MIN_ROOM_MM <= width <= MAX_ROOM_MM
        and length is not None and MIN_ROOM_MM <= length <= MAX_ROOM_MM
        and height is not None and MIN_HEIGHT_MM <= height <= MAX_HEIGHT_MM
    )
    if not room_ok:
        bad.append("room")

    lines: List[Dict[str, Any]] = []
    lines_raw = body.get("lines")
    if not isinstance(lines_raw, list) or not 1 <= len(lines_raw) <= MAX_LINES:
        bad.append("lines")
    else:
        for raw in lines_raw:
            code = raw.get("productCode") if isinstance(raw, dict) else None
            qty = _int(raw.get("quantity")) if isinstance(raw, dict) else None
            if not isinstance(code, str) or not code.strip() or len(code.strip()) > 100:
                bad.append("lines")
                break
            if qty is None or not 1 <= qty <= MAX_QUANTITY:
                bad.append("lines")
                break
            line_id = raw.get("lineId")
            zone = _clean_name(raw.get("zone"))
            lines.append({
                "lineId": line_id[:64] if isinstance(line_id, str) and line_id else None,
                "productCode": code.strip(),
                "quantity": qty,
                "zone": zone[:40] if isinstance(zone, str) and zone else None,
            })

    scene = body.get("scene")
    if scene is not None and not isinstance(scene, dict):
        bad.append("scene")
    elif scene is not None and len(json.dumps(scene, separators=(",", ":")).encode("utf-8")) > SCENE_MAX_BYTES:
        bad.append("scene")
    elif scene is not None and not _scene_codes_ok(scene, {l["productCode"] for l in lines}):
        bad.append("scene")

    if bad:
        fields = list(dict.fromkeys(bad))
        raise P3Error(422, "invalid_design", "Some details are missing or not valid.", {"fields": fields})
    room = {"shape": "rectangle", "widthMm": width, "lengthMm": length, "heightMm": height}
    return _Clean(
        ref=ref,
        person={"name": name, "mobile": mobile, "email": email or None},
        marketing=marketing,
        room=room,
        lines=lines,
        scene=_rebuild_scene(scene, room) if scene is not None else None,
    )


def _check_catalogue(db: Session, planner: PublicPlanner, lines: List[Dict[str, Any]]) -> None:
    """Every code must be a product the company's page can place (the catalogue service's
    placeable rows). ``CatalogueUnavailable`` propagates: the router answers 503."""
    offered = {row["code"] for row in catalogue_service.products(db, planner.tenant_id, planner.code)["data"]}
    missing = list(dict.fromkeys(l["productCode"] for l in lines if l["productCode"] not in offered))
    if missing:
        raise P3Error(
            422, "unavailable_products", "Some products are no longer available.", {"unavailableCodes": missing}
        )


def _check_daily_budget(db: Session, tenant_id: str) -> None:
    start = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    count = (
        db.query(func.count(P3Design.id))
        .filter(P3Design.tenant_id == tenant_id, P3Design.created_at >= start)
        .scalar()
    ) or 0
    if count >= settings_service.public_daily_saves(db, tenant_id):
        raise P3Error(429, "rate_limited", "Too many designs were saved today. Try again tomorrow.")


# ── lead event ──────────────────────────────────────────────────────────────

def event_data(db: Session, planner: PublicPlanner, row: P3Design) -> Dict[str, Any]:
    tenant = db.get(Tenant, row.tenant_id)
    consent = row.consent_json or {}
    return {
        "designId": row.id,
        "revision": row.revision,
        "tenant": tenant.slug if tenant else None,
        "company": planner.code,
        "plannerCode": row.planner_code,
        "savedAt": _iso(row.saved_at),
        "shareUrl": share_url(planner.code, row.id, row.planner_code),
        "person": decrypt_secret(row.person_encrypted),
        "consent": {
            "contact": bool(consent.get("contact")),
            "marketing": bool(consent.get("marketing")),
            "text": consent.get("text"),
            "acceptedAt": consent.get("acceptedAt"),
        },
        "room": row.room_json,
        "lines": [
            {"productCode": l["productCode"], "quantity": l["quantity"], "zone": l.get("zone")}
            for l in (row.lines_json or [])
        ],
    }


# ── save / save again / read ────────────────────────────────────────────────

def _fake(planner: PublicPlanner, clean: _Clean) -> Saved:
    """The honeypot answer: the exact shape of a real one (same company link, same ref),
    nothing stored, nothing sent. The body is checked first, so a bad body is refused the
    same way with or without the honeypot."""
    design_id = DESIGN_PREFIX + secrets.token_urlsafe(16)
    return Saved(design_id, 1, secrets.token_urlsafe(24), share_url(planner.code, design_id, clean.ref))


def _write(db: Session, planner: PublicPlanner, row: P3Design, clean: _Clean) -> List[str]:
    """Store one Save. ``planner_code`` (the ``ref``) is set by ``create`` only: it decides the
    lead owner in the CRM (5.5), so a Save again never moves the lead to another salesperson."""
    now = _now()
    row.person_encrypted = encrypt_secret(clean.person)
    row.consent_json = {
        "contact": True,
        "marketing": clean.marketing,
        "text": consent_sentence(company_service.shown_name(db, planner)),
        "acceptedAt": _iso(now),
    }
    row.room_json = clean.room
    row.lines_json = clean.lines
    row.scene_json = clean.scene
    row.saved_at = now
    db.add(row)
    db.flush()
    return events_service.add_event_deliveries(
        db, planner.tenant_id, events_service.EVENT_DESIGN_SAVED, event_data(db, planner, row)
    )


def _capture_parts(
    db: Session, planner: PublicPlanner, body: Any, files: Optional[Dict[str, bytes]], lines: List[Dict[str, Any]]
) -> List[Any]:
    """The checked capture parts, or none when the tenant has no renders: then the file parts
    and ``views`` are ignored and the design saves as a plain Save (contract 7.3)."""
    if not settings_service.renders_enabled(db, planner.tenant_id):
        return []
    return capture_service.check(body, files or {}, lines)


def create(db: Session, planner: PublicPlanner, body: Any, files: Optional[Dict[str, bytes]] = None) -> Saved:
    clean = _clean(body)
    # PLANNER-3D-PUB-S5: the capture PNGs are checked with the body, before any budget or the
    # catalogue, so a bad capture is refused the same way with or without the honeypot.
    parts = _capture_parts(db, planner, body, files, clean.lines)
    # A bot meets every refusal a person would (budget, products) before the made-up answer,
    # so the answer never tells it apart from a real save.
    _check_daily_budget(db, planner.tenant_id)
    _check_catalogue(db, planner, clean.lines)
    if is_honeypot(body):
        return _fake(planner, clean)
    token = secrets.token_urlsafe(24)
    row = P3Design(
        id=DESIGN_PREFIX + secrets.token_urlsafe(16),
        tenant_id=planner.tenant_id,
        company_id=planner.company_id,
        revision=1,
        edit_token_hash=_token_hash(token),
        planner_code=clean.ref,
        created_at=_now(),
    )
    keys: List[str] = []
    try:
        ids = _write(db, planner, row, clean)
        keys = capture_service.store(db, planner.tenant_id, row.id, row.revision, parts)
        db.commit()
    except Exception:
        db.rollback()
        capture_service.drop_blobs(db, planner.tenant_id, keys)
        raise
    events_service.enqueue(ids)
    return Saved(row.id, row.revision, token, share_url(planner.code, row.id, row.planner_code))


def _find(db: Session, planner: PublicPlanner, design_id: str, *, lock: bool = False) -> Optional[P3Design]:
    if not isinstance(design_id, str) or not design_id.startswith(DESIGN_PREFIX) or len(design_id) > 64:
        return None
    query = db.query(P3Design).filter(
        P3Design.tenant_id == planner.tenant_id,
        P3Design.company_id == planner.company_id,
        P3Design.id == design_id,
    )
    if lock:
        # Two Saves of the same design at once must get revisions n+1 and n+2, never both n+1.
        query = query.with_for_update()
    return query.first()


def update(
    db: Session,
    planner: PublicPlanner,
    design_id: str,
    token: Optional[str],
    body: Any,
    files: Optional[Dict[str, bytes]] = None,
) -> Saved:
    if is_honeypot(body):
        raise P3Error(404, "not_found", NOT_FOUND_MESSAGE)
    token = token.strip() if isinstance(token, str) else ""
    if not token:
        # No token can never match: answer before the body checks and the CRM catalogue call.
        raise P3Error(404, "not_found", NOT_FOUND_MESSAGE)
    clean = _clean(body)
    parts = _capture_parts(db, planner, body, files, clean.lines)
    # The CRM catalogue call can take seconds: run it before the row is locked.
    _check_catalogue(db, planner, clean.lines)
    row = _find(db, planner, design_id, lock=True)
    if row is None or not hmac.compare_digest(row.edit_token_hash, _token_hash(token)):
        raise P3Error(404, "not_found", NOT_FOUND_MESSAGE)
    row.revision = (row.revision or 1) + 1
    keys: List[str] = []
    try:
        ids = _write(db, planner, row, clean)
        keys = capture_service.store(db, planner.tenant_id, row.id, row.revision, parts)
        # Only the newest revision's captures are kept; their blobs go after the commit.
        old_keys = capture_service.remove_other_revisions(db, planner.tenant_id, row.id, row.revision)
        db.commit()
    except Exception:
        db.rollback()
        capture_service.drop_blobs(db, planner.tenant_id, keys)
        raise
    capture_service.drop_blobs(db, planner.tenant_id, old_keys)
    events_service.enqueue(ids)
    return Saved(row.id, row.revision, token, share_url(planner.code, row.id, row.planner_code))


def lock_design(db: Session, tenant_id: str, design_id: str) -> None:
    """Take the design row's lock until the caller's commit (PLANNER-3D-PUB-S5: the render
    budget count and the job insert run under it)."""
    db.query(P3Design.id).filter(P3Design.tenant_id == tenant_id, P3Design.id == design_id).with_for_update().first()


def find_for_editor(db: Session, planner: PublicPlanner, design_id: str, token: Optional[str]) -> P3Design:
    """The design when ``token`` is its edit token, else the uniform 404 (PLANNER-3D-PUB-S5:
    render routes need the same proof as save again)."""
    token = token.strip() if isinstance(token, str) else ""
    row = _find(db, planner, design_id) if token else None
    if row is None or not hmac.compare_digest(row.edit_token_hash, _token_hash(token)):
        raise P3Error(404, "not_found", NOT_FOUND_MESSAGE)
    return row


def read(db: Session, planner: PublicPlanner, design_id: str) -> Dict[str, Any]:
    """The saved scene for the share link. Never person, consent, token or tenant ids."""
    row = _find(db, planner, design_id)
    if row is None:
        raise P3Error(404, "not_found", NOT_FOUND_MESSAGE)
    return {
        "designId": row.id,
        "revision": row.revision,
        "ref": row.planner_code,
        "room": row.room_json,
        "lines": row.lines_json,
        # Rebuilt on read too: a design stored before the whitelist is served the same way.
        "scene": _rebuild_scene(row.scene_json, row.room_json) if isinstance(row.scene_json, dict) else None,
        "savedAt": _iso(row.saved_at),
    }
