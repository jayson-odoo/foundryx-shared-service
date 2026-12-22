"""Capture PNGs sent with a public Save (PLANNER-3D-PUB-S5, contract 3.4 and 7.3).

Per view (``hero``, ``top``, ``current``) the page draws the saved scene three times:
``scene`` (the plain picture), ``depth`` and ``mask`` (one flat colour per line, black
elsewhere). SS checks them at Save, stores them with the revision and a render job uses
only these stored captures. Only the newest revision's captures are kept.

Every refusal is ``422 invalid_design`` with field ``captures`` (the Save envelope). The
captures come from the customer's own browser: a person who tampers with them can only
spoil their own render (contract 3.4 "Limit of this rule").
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image
from sqlalchemy.orm import Session

from app.services.storage import storage_for_tenant

from ..models import CAPTURE_ROLES, CAPTURE_VIEWS, P3DesignCapture
from . import sniff
from .errors import P3Error

logger = logging.getLogger(__name__)

PART_MAX_BYTES = 5 * 1024 * 1024
MAX_SIDE_PX = 1536
PART_RE = re.compile(r"^capture:(hero|top|current):(scene|depth|mask)$")
COLOUR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
BLACK = (0, 0, 0)


@dataclass(frozen=True)
class Part:
    view: str
    role: str
    data: bytes
    width: int
    height: int
    colours: Optional[Dict[str, str]] = None  # on the mask part: lineId -> "#rrggbb"


def _refuse(reason: str) -> P3Error:
    # The reason stays in the log only; the page shows one plain "try again" either way.
    logger.info("planner3d: captures refused (%s)", reason)
    return P3Error(422, "invalid_design", "Some details are missing or not valid.", {"fields": ["captures"]})


def _rgb(colour: str) -> Tuple[int, int, int]:
    return int(colour[1:3], 16), int(colour[3:5], 16), int(colour[5:7], 16)


def _views(raw: Any, line_ids: set) -> Dict[str, Dict[str, str]]:
    """``payload.views`` -> ``{view: {lineId: "#rrggbb" lower case}}``."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > len(CAPTURE_VIEWS):
        raise _refuse("views is not a list of at most three")
    out: Dict[str, Dict[str, str]] = {}
    for entry in raw:
        if not isinstance(entry, dict) or entry.get("name") not in CAPTURE_VIEWS or entry["name"] in out:
            raise _refuse("bad or repeated view name")
        colours = entry.get("maskColours")
        if not isinstance(colours, dict):
            raise _refuse("maskColours is not an object")
        seen: set = set()
        clean: Dict[str, str] = {}
        for line_id, colour in colours.items():
            if line_id not in line_ids:
                raise _refuse("maskColours names an unknown line")
            if not isinstance(colour, str) or not COLOUR_RE.match(colour):
                raise _refuse("colour is not #rrggbb")
            colour = colour.lower()
            if _rgb(colour)[0] == 0 or colour in seen:
                raise _refuse("colour has red 0 or repeats")
            seen.add(colour)
            clean[line_id] = colour
        out[entry["name"]] = clean
    return out


def _size(data: bytes) -> Tuple[int, int]:
    if len(data) > PART_MAX_BYTES or not sniff.is_png(data):
        raise _refuse("part is not a PNG of at most 5 MB")
    try:
        size = Image.open(io.BytesIO(data)).size  # header only: no decode yet
    except Exception as exc:  # noqa: BLE001 - an unreadable PNG is the client's bad file
        raise _refuse("PNG unreadable") from exc
    if max(size) > MAX_SIDE_PX or min(size) < 1:
        raise _refuse("PNG over 1536 px")
    return size


def _check_mask(data: bytes, colours: Dict[str, str]) -> None:
    allowed = {BLACK} | {_rgb(c) for c in colours.values()}
    try:
        found = Image.open(io.BytesIO(data)).convert("RGB").getcolors(maxcolors=len(allowed))
    except Exception as exc:  # noqa: BLE001
        raise _refuse("mask unreadable") from exc
    if found is None:  # more distinct colours than allowed
        raise _refuse("mask has colours that are not a line's")
    present = {colour for _, colour in found}
    if not present <= allowed:
        raise _refuse("mask has colours that are not a line's")
    if not {_rgb(c) for c in colours.values()} <= present:
        raise _refuse("a line of the view has no mask pixel")


def check(body: Dict[str, Any], files: Dict[str, bytes], lines: Sequence[Dict[str, Any]]) -> List[Part]:
    """The checked capture parts of one Save, or ``[]`` when none were sent."""
    line_ids = {l["lineId"] for l in lines if l.get("lineId")}
    views = _views(body.get("views"), line_ids)
    by_view: Dict[str, Dict[str, bytes]] = {}
    for name, data in files.items():
        m = PART_RE.match(name)
        if m is None:
            raise _refuse("unknown file part")
        by_view.setdefault(m.group(1), {})[m.group(2)] = data
    if not by_view and not views:
        return []
    if set(by_view) != set(views):
        raise _refuse("files and views name different views")
    if "hero" not in views:
        raise _refuse("no hero view")
    parts: List[Part] = []
    for view in CAPTURE_VIEWS:
        if view not in by_view:
            continue
        roles = by_view[view]
        if set(roles) != set(CAPTURE_ROLES):
            raise _refuse("a view is missing a part")
        sizes = {role: _size(roles[role]) for role in CAPTURE_ROLES}
        if len(set(sizes.values())) != 1:
            raise _refuse("the parts of a view differ in size")
        _check_mask(roles["mask"], views[view])
        width, height = sizes["scene"]
        for role in CAPTURE_ROLES:
            parts.append(Part(view, role, roles[role], width, height, views[view] if role == "mask" else None))
    return parts


# ── storage ─────────────────────────────────────────────────────────────────

def _key_hint(tenant_id: str, design_id: str, revision: int, part: Part) -> str:
    return f"planner3d/{tenant_id}/designs/{design_id}/r{revision}/{part.view}-{part.role}.png"


def store(db: Session, tenant_id: str, design_id: str, revision: int, parts: Sequence[Part]) -> List[str]:
    """Write the blobs and add (flush, not commit) one row each; returns the storage keys so
    the caller can delete them if its transaction fails."""
    keys: List[str] = []
    storage = storage_for_tenant(db, tenant_id)
    try:
        for part in parts:
            key = storage.save(_key_hint(tenant_id, design_id, revision, part), part.data, sniff.MIME_PNG)
            keys.append(key)
            db.add(
                P3DesignCapture(
                    tenant_id=tenant_id, design_id=design_id, revision=revision, view=part.view,
                    role=part.role, mime=sniff.MIME_PNG, size=len(part.data),
                    sha256=hashlib.sha256(part.data).hexdigest(), width=part.width, height=part.height,
                    storage_key=key, mask_colours_json=part.colours,
                )
            )
        db.flush()
    except Exception:
        drop_blobs(db, tenant_id, keys)
        raise
    return keys


def remove_other_revisions(db: Session, tenant_id: str, design_id: str, keep_revision: int) -> List[str]:
    """Delete (flush) the capture rows of every other revision; returns their keys for the
    caller to delete AFTER its commit (a storage hiccup must not undo a saved design)."""
    rows = (
        db.query(P3DesignCapture)
        .filter(
            P3DesignCapture.tenant_id == tenant_id,
            P3DesignCapture.design_id == design_id,
            P3DesignCapture.revision != keep_revision,
        )
        .all()
    )
    keys = [r.storage_key for r in rows]
    for row in rows:
        db.delete(row)
    db.flush()
    return keys


def drop_blobs(db: Session, tenant_id: str, keys: Sequence[str]) -> None:
    storage = storage_for_tenant(db, tenant_id)
    for key in keys:
        try:
            storage.delete(key)
        except Exception:  # noqa: BLE001 - best effort
            logger.warning("planner3d: could not delete a capture blob", exc_info=True)


def for_view(db: Session, tenant_id: str, design_id: str, revision: int, view: str) -> Dict[str, P3DesignCapture]:
    rows = (
        db.query(P3DesignCapture)
        .filter(
            P3DesignCapture.tenant_id == tenant_id,
            P3DesignCapture.design_id == design_id,
            P3DesignCapture.revision == revision,
            P3DesignCapture.view == view,
        )
        .all()
    )
    return {r.role: r for r in rows}


def fetch(db: Session, row: P3DesignCapture) -> bytes:
    data, _ = storage_for_tenant(db, row.tenant_id).fetch(row.storage_key)
    return data
