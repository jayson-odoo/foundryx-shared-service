"""``POST /v1/studio/designs/{id}/suggest-layout`` (SS-STUDIO-ADAPTER-S4 G2).

Maps a studio room onto the ported "Suggest a layout" rules (``suggest.py``) and the result back to
studio MEP points. No placement rule lives here, only geometry (fork facts, PR #425):

- Room = ``levels[].rooms[].polygon`` (wall centreline points). The rules work on a rectangle, so the
  polygon (collinear points merged) must be a rectangle in any orientation; any other shape answers
  200 ``items: []`` with a note. The inside is the polygon minus half of each side wall's thickness.
- Openings on the room's walls become the rules' door / window zones; existing points of catalogue
  products inside the room are placed items (their category is not suggested again).
- Out: ``attachment`` ``{kind: "wall", wallId, offset, face}`` (offset = item centre along the wall
  from ``a``; face = the room side) or ``{kind: "free", position}`` for floor symbols (``ft``);
  ``facingDeg`` = the direction the item faces into the room, clockwise from facing +y on the plan.

Read-only: the stored draft is never written.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from . import designs, products, suggest, suggest_points
from .auth import StudioUser

EPS_MM = 1.0  # the studio's own node tolerance (fork lib/rooms.ts EPS)
DEFAULT_ROOM_HEIGHT_MM = 2600
NOT_RECTANGLE = "Suggestions work on rectangular rooms for now."
TOO_LARGE = "This room is too large for suggestions."
TOO_BUSY = "This room has too many doors, windows or items for suggestions."
# The rules search each wall in 50 mm steps; an unbounded room would hold a worker for minutes. The hosted
# planner caps a room side at 6000 mm (room.ts MAX_ROOM_MM); a studio room may be larger, so allow more.
MAX_INSIDE_MM = 20_000
# Each fit check walks every opening and item, so their counts bound the work like the size does.
MAX_OPENINGS = 100
MAX_EXISTING = 200
FREE_SYMBOLS = {"ft"}
SIDES = ("north", "south", "west", "east")
# Inward normal of each side in the room's local (x, z) frame.
_INWARD = {"north": (0.0, 1.0), "south": (0.0, -1.0), "west": (1.0, 0.0), "east": (-1.0, 0.0)}

Pt = Tuple[float, float]


def _num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _list(value: Any) -> List[Any]:
    """A draft list field, or [] when it is missing or not a list (the draft is the client's document)."""
    return value if isinstance(value, list) else []


def _pt(value: Any) -> Optional[Pt]:
    if isinstance(value, (list, tuple)) and len(value) >= 2 and _num(value[0]) and _num(value[1]):
        return float(value[0]), float(value[1])
    return None


def _sub(a: Pt, b: Pt) -> Pt:
    return a[0] - b[0], a[1] - b[1]


def _dot(a: Pt, b: Pt) -> float:
    return a[0] * b[0] + a[1] * b[1]


def _len(a: Pt) -> float:
    return math.hypot(a[0], a[1])


def _polygon(room: Any) -> Optional[List[Pt]]:
    raw = room.get("polygon") if isinstance(room, dict) else None
    if not isinstance(raw, list) or len(raw) < 3:
        return None
    pts = [_pt(p) for p in raw]
    return None if any(p is None for p in pts) else pts  # type: ignore[return-value]


# ── room ────────────────────────────────────────────────────────────────────

def _pick_room(draft: Dict[str, Any], room_id: Any) -> Tuple[Dict[str, Any], Dict[str, Any], List[Pt]]:
    if room_id is not None and not isinstance(room_id, str):
        raise designs.invalid("roomId", "Choose one of the rooms in the design.")
    for level in draft["levels"]:
        if not isinstance(level, dict):
            continue
        for room in _list(level.get("rooms")):
            if room_id is not None and (not isinstance(room, dict) or room.get("id") != room_id):
                continue
            poly = _polygon(room)
            if poly is not None:
                return level, room, poly
    if room_id is not None:
        raise designs.invalid("roomId", "This room is not in the design or its walls do not close.")
    raise designs.invalid("roomId", "Close the walls around a room first.")


def _simplify(poly: List[Pt]) -> List[Pt]:
    """Drops repeated points and points on a straight line between their neighbours."""
    pts = list(poly)
    changed = True
    while changed and len(pts) >= 3:
        changed = False
        for i in range(len(pts)):
            prev, cur, nxt = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            base = _sub(nxt, prev)
            span = _len(base)
            off = abs(base[0] * (cur[1] - prev[1]) - base[1] * (cur[0] - prev[0])) / span if span > EPS_MM else 0.0
            if _len(_sub(cur, prev)) <= EPS_MM or off <= EPS_MM:
                del pts[i]
                changed = True
                break
    return pts


class _Frame:
    """The rectangle's local frame: origin ``c0``, x along ``c0 -> c1``, z along ``c0 -> c3``."""

    def __init__(self, c0: Pt, ux: Pt, uz: Pt, lx: float, lz: float) -> None:
        self.c0, self.ux, self.uz, self.lx, self.lz = c0, ux, uz, lx, lz
        self.thick = {s: 0.0 for s in SIDES}
        self.walls: Dict[str, List[Dict[str, Any]]] = {s: [] for s in SIDES}
        self.ox = self.oz = 0.0
        self.by_id: Optional[Dict[str, Tuple[str, Dict[str, Any]]]] = None

    def local(self, p: Pt) -> Pt:
        d = _sub(p, self.c0)
        return _dot(d, self.ux), _dot(d, self.uz)

    def world(self, x: float, z: float) -> Pt:
        return (self.c0[0] + self.ux[0] * x + self.uz[0] * z, self.c0[1] + self.ux[1] * x + self.uz[1] * z)

    def inner_to_world(self, x: float, z: float) -> Pt:
        return self.world(x + self.ox, z + self.oz)

    def world_to_inner(self, p: Pt) -> Pt:
        x, z = self.local(p)
        return x - self.ox, z - self.oz

    def direction(self, side: str) -> Pt:
        ix, iz = _INWARD[side]
        return (self.ux[0] * ix + self.uz[0] * iz, self.ux[1] * ix + self.uz[1] * iz)

    def side_of(self, a: Pt, b: Pt) -> Optional[str]:
        (xa, za), (xb, zb) = self.local(a), self.local(b)
        for side, fixed, ends, length in (
            ("north", (za, zb), (xa, xb), self.lx), ("south", (za - self.lz, zb - self.lz), (xa, xb), self.lx),
            ("west", (xa, xb), (za, zb), self.lz), ("east", (xa - self.lx, xb - self.lx), (za, zb), self.lz),
        ):
            if abs(fixed[0]) <= EPS_MM and abs(fixed[1]) <= EPS_MM and min(ends) < length - EPS_MM and max(ends) > EPS_MM:
                return side
        return None


def _frame(poly: List[Pt]) -> Optional[_Frame]:
    pts = _simplify(poly)
    if len(pts) != 4:
        return None
    c0, c1, c2, c3 = pts
    e1, e3 = _sub(c1, c0), _sub(c3, c0)
    lx, lz = _len(e1), _len(e3)
    if lx <= EPS_MM or lz <= EPS_MM:
        return None
    ux, uz = (e1[0] / lx, e1[1] / lx), (e3[0] / lz, e3[1] / lz)
    if abs(_dot(ux, uz)) > 1e-3 or _len(_sub(c2, (c0[0] + e1[0] + e3[0], c0[1] + e1[1] + e3[1]))) > EPS_MM:
        return None
    if ux[0] * uz[1] - ux[1] * uz[0] < 0:
        # One frame whichever way the polygon winds (clockwise or not). The starting corner still sets
        # which side the rules fill first, so the layout is deterministic per draft, not per room shape.
        ux, uz, lx, lz = uz, ux, lz, lx
    return _Frame(c0, ux, uz, lx, lz)


def _wall_segment(wall: Any) -> Optional[Tuple[Pt, Pt]]:
    if not isinstance(wall, dict) or wall.get("arc") or not isinstance(wall.get("id"), str):
        return None
    a, b = _pt(wall.get("a")), _pt(wall.get("b"))
    if a is None or b is None or _len(_sub(b, a)) <= EPS_MM:
        return None
    return a, b


def _seat_walls(frame: _Frame, level: Dict[str, Any]) -> float:
    """Assigns the level's straight walls to the room's sides; answers the room height."""
    heights: List[float] = []
    for wall in _list(level.get("walls")):
        seg = _wall_segment(wall)
        side = frame.side_of(*seg) if seg else None
        if side is None:
            continue
        frame.walls[side].append(wall)
        if _num(wall.get("thickness")) and wall["thickness"] > 0:
            frame.thick[side] = max(frame.thick[side], float(wall["thickness"]))
        if _num(wall.get("height")) and wall["height"] > 0:
            heights.append(float(wall["height"]))
    frame.ox, frame.oz = frame.thick["west"] / 2, frame.thick["north"] / 2
    if heights:
        return min(heights)
    f2f = level.get("floorToFloorHeight")
    return float(f2f) if _num(f2f) and f2f > 0 else float(DEFAULT_ROOM_HEIGHT_MM)


# ── draft -> rules ──────────────────────────────────────────────────────────

def _along(side: str, inner: Pt) -> float:
    return inner[0] if side in ("north", "south") else inner[1]


def _key(wall_id: Any) -> Optional[str]:
    """A wall id usable as a lookup key; anything else matches no wall."""
    return wall_id if isinstance(wall_id, str) else None


def _wall_side(frame: _Frame, wall_id: Any) -> Optional[Tuple[str, Dict[str, Any]]]:
    if frame.by_id is None:  # one index per request: lookups stay O(1) on a crowded draft
        frame.by_id = {}
        for side in SIDES:
            for wall in frame.walls[side]:
                if _key(wall["id"]) is not None:
                    frame.by_id.setdefault(wall["id"], (side, wall))
    key = _key(wall_id)
    return frame.by_id.get(key) if key is not None else None


def _openings(frame: _Frame, level: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for o in _list(level.get("openings")):
        if not isinstance(o, dict) or o.get("kind") not in ("door", "window"):
            continue
        found = _wall_side(frame, o.get("wallId"))
        if found is None or not _num(o.get("offset")) or not _num(o.get("width")) or o["width"] <= 0:
            continue
        side, wall = found
        a, b = _wall_segment(wall)  # type: ignore[misc]
        u = _sub(b, a)
        n = _len(u)
        c = o["offset"] + o["width"] / 2
        centre = (a[0] + u[0] / n * c, a[1] + u[1] / n * c)
        out.append({"kind": o["kind"], "wall": side, "centreMm": _along(side, frame.world_to_inner(centre)), "widthMm": float(o["width"])})
    return out


def _level_walls(level: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for w in _list(level.get("walls")):
        if isinstance(w, dict) and _key(w.get("id")) is not None:
            out.setdefault(w["id"], w)
    return out


def _point_position(walls: Dict[str, Dict[str, Any]], point: Dict[str, Any]) -> Optional[Tuple[Pt, Any]]:
    att = point.get("attachment")
    if not isinstance(att, dict):
        return None
    if att.get("kind") == "free":
        p = _pt(att.get("position"))
        return (p, None) if p else None
    if att.get("kind") != "wall" or not _num(att.get("offset")):
        return None
    key = _key(att.get("wallId"))
    wall = walls.get(key) if key is not None else None
    seg = _wall_segment(wall)
    if seg is None:
        return None
    a, b = seg
    d = _sub(b, a)
    n = _len(d)
    u = (d[0] / n, d[1] / n)
    sign = 1.0 if att.get("face") == "pos" else -1.0
    half = float(wall.get("thickness") or 0) / 2 if _num(wall.get("thickness")) else 0.0  # type: ignore[union-attr]
    return (a[0] + u[0] * att["offset"] - u[1] * sign * half, a[1] + u[1] * att["offset"] + u[0] * sign * half), att.get("wallId")


def _existing_items(frame: _Frame, level: Dict[str, Any], by_code: Dict[str, Dict[str, Any]], room: Dict[str, Any]) -> List[Dict[str, Any]]:
    items = []
    walls = _level_walls(level)
    for i, point in enumerate(_list(level.get("mepPoints"))):
        if not isinstance(point, dict) or not isinstance(point.get("productId"), str) or point["productId"] not in by_code:
            continue
        pos = _point_position(walls, point)
        if pos is None:
            continue
        x, z = frame.world_to_inner(pos[0])
        if not (-EPS_MM <= x <= room["widthMm"] + EPS_MM and -EPS_MM <= z <= room["lengthMm"] + EPS_MM):
            continue
        product = suggest_points.suggest_product(by_code[point["productId"]])
        if not suggest.is_placeable(product):
            continue
        item = suggest.item_from_product(product, f"existing-{i}")
        seated = _wall_side(frame, pos[1]) if pos[1] is not None else None
        if seated is not None:
            item = suggest.against_wall(room, item, seated[0], _along(seated[0], (x, z)))
        else:
            item = {**item, "x": x, "z": z}
        items.append(item)
    return items


# ── rules -> studio points ──────────────────────────────────────────────────

def _facing(d: Pt) -> float:
    return round(math.degrees(math.atan2(-d[0], d[1])) % 360.0, 3) % 360.0


def _wall_attachment(frame: _Frame, side: str, back: Pt, centre: Pt) -> Optional[Dict[str, Any]]:
    for wall in frame.walls[side]:
        a, b = _wall_segment(wall)  # type: ignore[misc]
        d = _sub(b, a)
        length = _len(d)
        u = (d[0] / length, d[1] / length)
        t = _dot(_sub(back, a), u)
        if -EPS_MM <= t <= length + EPS_MM:
            n = (-u[1], u[0])
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            face = "pos" if _dot(n, _sub(centre, mid)) > 0 else "neg"
            return {"kind": "wall", "wallId": wall["id"], "offset": round(min(max(t, 0.0), length), 1), "face": face}
    return None


def _refs(level: Dict[str, Any]) -> set:
    return {p.get("ref") for p in _list(level.get("mepPoints")) if isinstance(p, dict) and isinstance(p.get("ref"), str)}


def _next_ref(prefix: str, used: set) -> str:
    n = 1
    while f"{prefix}{n}" in used:
        n += 1
    ref = f"{prefix}{n}"
    used.add(ref)
    return ref


def _note(codes: List[str], names: Dict[str, str]) -> Optional[str]:
    codes = [c for c in codes if isinstance(c, str) and c.strip()]
    if not codes:
        return None
    return "No space for: " + ", ".join(names.get(c) or c for c in codes) + "."


def run(db: Session, user: StudioUser, design_id: str, body: Any) -> Dict[str, Any]:
    designs.get_row(db, user, design_id)
    if not isinstance(body, dict):
        raise designs.invalid("draft", "The design document is not readable.")
    draft = designs.check_draft(body.get("draft"))
    level, _room, poly = _pick_room(draft, body.get("roomId"))
    rows = products.crm_rows(db, user)
    categories = suggest_points.suggest_categories(products.category_rows(db, user))
    frame = _frame(poly)
    if frame is None:
        return {"items": [], "note": NOT_RECTANGLE}
    height = _seat_walls(frame, level)
    width = frame.lx - frame.thick["west"] / 2 - frame.thick["east"] / 2
    length = frame.lz - frame.thick["north"] / 2 - frame.thick["south"] / 2
    if width <= 0 or length <= 0:
        return {"items": [], "note": NOT_RECTANGLE}
    if width > MAX_INSIDE_MM or length > MAX_INSIDE_MM:
        return {"items": [], "note": TOO_LARGE}

    by_code = {r["code"]: r for r in rows}
    room = {"widthMm": width, "lengthMm": length, "heightMm": height}
    design = {"room": room, "openings": _openings(frame, level), "items": []}
    if len(design["openings"]) > MAX_OPENINGS:
        return {"items": [], "note": TOO_BUSY}
    design["items"] = _existing_items(frame, level, by_code, room)
    if len(design["items"]) > MAX_EXISTING:
        return {"items": [], "note": TOO_BUSY}
    counter = iter(range(1, 10_000))
    out = suggest.suggest_layout(design, [suggest_points.suggest_product(r) for r in rows], categories, lambda: f"s{next(counter)}")

    names = {c["code"]: c["name"] for c in categories if c.get("code")}
    names.update({r["category_code"]: r.get("category_name") or r["category_code"] for r in rows if r.get("category_code")})
    left_out = list(out["leftOut"])
    added = set(out["addedIds"])
    used = _refs(level)
    centre = frame.inner_to_world(width / 2, length / 2)
    items = []
    for item in out["design"]["items"]:
        if item["id"] not in added:
            continue
        row = by_code[item["code"]]
        symbol = suggest_points.symbol_for(row)
        side = item["wall"]
        world_centre = frame.inner_to_world(item["x"], item["z"])
        d = frame.direction(side)
        if symbol in FREE_SYMBOLS:
            attachment: Optional[Dict[str, Any]] = {"kind": "free", "position": [round(world_centre[0], 1), round(world_centre[1], 1)]}
        else:
            back = (world_centre[0] - d[0] * item["depthMm"] / 2, world_centre[1] - d[1] * item["depthMm"] / 2)
            attachment = _wall_attachment(frame, side, back, centre)
        if attachment is None:
            left_out.append(item["categoryCode"])
            continue
        items.append({
            "productId": row["code"], "symbolId": symbol,
            "ref": _next_ref(suggest_points.ref_prefix(symbol) or symbol.upper(), used),
            "attachment": attachment, "heightMm": item["mountMm"], "facingDeg": _facing(d),
        })
    answer: Dict[str, Any] = {"items": items}
    note = _note(left_out, names)
    if note:
        answer["note"] = note
    return answer
