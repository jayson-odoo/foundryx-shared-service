"""Python port of the public planner's "Suggest a layout" (SS-STUDIO-ADAPTER-S4, G2; crew ruling Q2 (a)).

A 1:1 port of ``service_frontend/lib/planner3d/suggest.ts`` and the parts of ``room.ts`` it uses, on the same
camelCase dicts (room in mm, x along the width, z along the length, y up; an item's (x, z) is its footprint
centre). No new rule lives here: the parity goldens ``tests/fixtures/planner3d_suggest_parity.json`` are
generated from the TypeScript and checked by both suites, so a change to one port fails until the other follows.

- One product per catalogue category, at its real size, floor items first (largest footprint first, back to a
  wall), then wall-mounted items (above the narrowest floor item at least as wide, else a free wall spot with
  no floor item under it, else any free wall spot).
- Additive and deterministic; the input is never mutated.
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional

Item = Dict[str, Any]
Design = Dict[str, Any]

WALLS = ("north", "west", "east", "south")
WALL_ROTATION = {"north": 0, "west": 90, "south": 180, "east": 270}
DOOR_HEIGHT_MM = 2100
WINDOW_SILL_MM = 900
WINDOW_TOP_MM = 2100
SEARCH_STEP_MM = 50
EPS = 0.5
_MAX_SAFE_INTEGER = 9007199254740991


# ── room.ts ─────────────────────────────────────────────────────────────────

def _positive(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def is_placeable(product: Dict[str, Any]) -> bool:
    return _positive(product.get("lengthMm")) and _positive(product.get("widthMm")) and _positive(product.get("heightMm"))


def item_from_product(product: Dict[str, Any], item_id: str) -> Item:
    length = product.get("lengthMm") or 0
    width = product.get("widthMm") or 0
    width_front = product.get("frontSide") == "width"
    mount = product.get("mountingHeightMm")
    return {
        "id": item_id,
        "code": product.get("code"),
        "categoryCode": product.get("categoryCode"),
        "alongMm": width if width_front else length,
        "depthMm": length if width_front else width,
        "heightMm": product.get("heightMm") or 0,
        "mountMm": mount if _positive(mount) else 0,
        "x": 0,
        "z": 0,
        "rotation": 0,
        "wall": None,
    }


def box_of(item: Item) -> Dict[str, float]:
    sideways = item["rotation"] in (90, 270)
    sx = item["depthMm"] if sideways else item["alongMm"]
    sz = item["alongMm"] if sideways else item["depthMm"]
    return {
        "minX": item["x"] - sx / 2, "maxX": item["x"] + sx / 2,
        "minZ": item["z"] - sz / 2, "maxZ": item["z"] + sz / 2,
        "minY": item["mountMm"], "maxY": item["mountMm"] + item["heightMm"],
    }


def _overlaps(a: Dict[str, float], b: Dict[str, float]) -> bool:
    return (
        a["minX"] < b["maxX"] - EPS and b["minX"] < a["maxX"] - EPS
        and a["minZ"] < b["maxZ"] - EPS and b["minZ"] < a["maxZ"] - EPS
        and a["minY"] < b["maxY"] - EPS and b["minY"] < a["maxY"] - EPS
    )


def wall_length(room: Dict[str, Any], wall: str) -> float:
    return room["widthMm"] if wall in ("north", "south") else room["lengthMm"]


def _clamp(value: float, low: float, high: float) -> float:
    if high < low:
        return (low + high) / 2
    return min(max(value, low), high)


def opening_zone(room: Dict[str, Any], opening: Dict[str, Any]) -> Dict[str, float]:
    """The space an opening keeps clear: the door swing on the floor, the window glass on the wall."""
    door = opening["kind"] == "door"
    half = opening["widthMm"] / 2
    depth = opening["widthMm"] if door else 60
    min_y = 0 if door else WINDOW_SILL_MM
    max_y = DOOR_HEIGHT_MM if door else WINDOW_TOP_MM
    a0, a1 = opening["centreMm"] - half, opening["centreMm"] + half
    wall = opening["wall"]
    if wall == "north":
        return {"minX": a0, "maxX": a1, "minZ": 0, "maxZ": depth, "minY": min_y, "maxY": max_y}
    if wall == "south":
        return {"minX": a0, "maxX": a1, "minZ": room["lengthMm"] - depth, "maxZ": room["lengthMm"], "minY": min_y, "maxY": max_y}
    if wall == "west":
        return {"minX": 0, "maxX": depth, "minZ": a0, "maxZ": a1, "minY": min_y, "maxY": max_y}
    return {"minX": room["widthMm"] - depth, "maxX": room["widthMm"], "minZ": a0, "maxZ": a1, "minY": min_y, "maxY": max_y}


def _inside_room(room: Dict[str, Any], box: Dict[str, float]) -> bool:
    return (
        box["minX"] >= -EPS and box["minZ"] >= -EPS
        and box["maxX"] <= room["widthMm"] + EPS and box["maxZ"] <= room["lengthMm"] + EPS
        and box["maxY"] <= room["heightMm"] + EPS
    )


def fits(design: Design, item: Item) -> bool:
    """Inside the room, clear of every other item and every opening."""
    box = box_of(item)
    if not _inside_room(design["room"], box):
        return False
    if any(_overlaps(box, opening_zone(design["room"], o)) for o in design["openings"]):
        return False
    return not any(other["id"] != item["id"] and _overlaps(box, box_of(other)) for other in design["items"])


def against_wall(room: Dict[str, Any], item: Item, wall: str, along: float) -> Item:
    half = item["alongMm"] / 2
    a = _clamp(along, half, wall_length(room, wall) - half)
    d = item["depthMm"] / 2
    out = {**item, "rotation": WALL_ROTATION[wall], "wall": wall}
    if wall == "north":
        out.update(x=a, z=d)
    elif wall == "south":
        out.update(x=a, z=room["lengthMm"] - d)
    elif wall == "west":
        out.update(x=d, z=a)
    else:
        out.update(x=room["widthMm"] - d, z=a)
    return out


def along_of(wall: str, point: Dict[str, Any]) -> float:
    return point["x"] if wall in ("north", "south") else point["z"]


def wall_spot(design: Design, item: Item, accept: Callable[[Item], bool] = lambda _c: True) -> Optional[Item]:
    """The first spot with the item's back to a wall (north, west, east, south, each from its start), or None."""
    probe = {**design, "items": [o for o in design["items"] if o["id"] != item["id"]]}
    for wall in WALLS:
        length = wall_length(design["room"], wall)
        along = item["alongMm"] / 2
        while along <= length - item["alongMm"] / 2 + EPS:
            candidate = against_wall(design["room"], item, wall, along)
            if fits(probe, candidate) and accept(candidate):
                return candidate
            along += SEARCH_STEP_MM
    return None


# ── suggest.ts ──────────────────────────────────────────────────────────────

def _is_mounted(product: Dict[str, Any]) -> bool:
    return _positive(product.get("mountingHeightMm"))


def _footprint(product: Dict[str, Any]) -> float:
    item = item_from_product(product, "")
    return item["alongMm"] * item["depthMm"]


def _category_rank(categories: List[Dict[str, Any]]) -> Dict[str, int]:
    keyed = []
    for index, category in enumerate(categories):
        order = category.get("displayOrder")
        keyed.append((order if order is not None else _MAX_SAFE_INTEGER, index, category.get("code")))
    keyed.sort(key=lambda entry: (entry[0], entry[1]))
    return {code: rank for rank, (_k, _i, code) in enumerate(keyed)}


def _candidates(design: Design, products: List[Dict[str, Any]], categories: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    present = {item["categoryCode"] for item in design["items"]}
    rank = _category_rank(categories)
    by_category: Dict[str, List[Dict[str, Any]]] = {}
    for product in products:
        if product.get("categoryCode") in present or not is_placeable(product):
            continue
        by_category.setdefault(product["categoryCode"], []).append(product)
    unknown = len(rank)
    out = []
    for code, group in by_category.items():
        if code in rank:
            order = rank[code]
        else:
            order, unknown = unknown, unknown + 1
        out.append({"categoryCode": code, "order": order, "products": group,
                    "mounted": _is_mounted(group[0]), "footprint": _footprint(group[0])})
    floor = sorted((c for c in out if not c["mounted"]), key=lambda c: (-c["footprint"], c["order"]))
    mounted = sorted((c for c in out if c["mounted"]), key=lambda c: c["order"])
    return floor + mounted


def _above_floor_item(design: Design, item: Item) -> Optional[Item]:
    hosts = [h for h in design["items"] if h["wall"] is not None and h["mountMm"] == 0 and h["alongMm"] + EPS >= item["alongMm"]]
    if not hosts:
        return None
    narrowest = min(h["alongMm"] for h in hosts)
    for host in (h for h in hosts if h["alongMm"] <= narrowest + EPS):
        candidate = against_wall(design["room"], item, host["wall"], along_of(host["wall"], host))
        if fits(design, candidate):
            return candidate
    return None


def _clear_of_floor_items(design: Design, spot: Item) -> bool:
    a = box_of(spot)
    for other in design["items"]:
        if other["mountMm"] > 0:
            continue
        b = box_of(other)
        if a["minX"] < b["maxX"] - EPS and b["minX"] < a["maxX"] - EPS and a["minZ"] < b["maxZ"] - EPS and b["minZ"] < a["maxZ"] - EPS:
            return False
    return True


def suggest_layout(
    design: Design, products: List[Dict[str, Any]], categories: List[Dict[str, Any]], new_id: Callable[[], str]
) -> Dict[str, Any]:
    """``{design, addedIds, leftOut}`` exactly as ``suggestLayout`` (the input design when nothing was added)."""
    nxt = design
    added: List[str] = []
    left_out: List[tuple] = []
    for candidate in _candidates(design, products, categories):
        placed: Optional[Item] = None
        for product in candidate["products"]:
            item = item_from_product(product, "")
            if _is_mounted(product):
                current = nxt
                placed = (
                    _above_floor_item(current, item)
                    or wall_spot(current, item, lambda spot: _clear_of_floor_items(current, spot))
                    or wall_spot(current, item)
                )
            else:
                placed = wall_spot(nxt, item)
            if placed:
                break
        if not placed:
            left_out.append((candidate["order"], candidate["categoryCode"]))
            continue
        item_id = new_id()
        nxt = {**nxt, "items": [*nxt["items"], {**placed, "id": item_id}]}
        added.append(item_id)
    left_out.sort(key=lambda entry: entry[0])
    return {"design": nxt if added else design, "addedIds": added, "leftOut": [code for _o, code in left_out]}
