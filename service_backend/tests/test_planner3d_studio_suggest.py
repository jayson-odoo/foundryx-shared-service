"""SS-STUDIO-ADAPTER-S4 red tests: G1 render-providers + the Python port of the planner's suggest rules (G2).

Parity: ``tests/fixtures/planner3d_suggest_parity.json`` is generated from the TypeScript reference
(``service_frontend/lib/planner3d/suggest.ts``); the same file is checked by
``service_frontend/lib/planner3d/suggest.parity.test.ts``, so both ports answer the same layouts.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from modules.planner3d.studio_adapter import suggest

FIXTURE = Path(__file__).parent / "fixtures" / "planner3d_suggest_parity.json"
CASES = json.loads(FIXTURE.read_text())["cases"]


def _counter():
    n = {"i": 0}

    def next_id() -> str:
        n["i"] += 1
        return f"s{n['i']}"

    return next_id


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_suggest_layout_matches_the_typescript_reference(case):
    inp, want = case["input"], case["expected"]
    out = suggest.suggest_layout(inp["design"], inp["products"], inp["categories"], _counter())
    assert out["addedIds"] == want["addedIds"]
    assert out["leftOut"] == want["leftOut"]
    assert out["design"] == want["design"]


def test_parity_fixture_is_not_trivial():
    # Kill guard: the goldens must exercise placement, left-out categories and openings.
    assert sum(len(c["expected"]["addedIds"]) for c in CASES) >= 40
    assert any(c["expected"]["leftOut"] for c in CASES)
    assert any(c["input"]["design"]["openings"] for c in CASES)


def test_input_is_not_mutated():
    case = CASES[0]
    before = json.dumps(case["input"], sort_keys=True)
    suggest.suggest_layout(case["input"]["design"], case["input"]["products"], case["input"]["categories"], _counter())
    assert json.dumps(case["input"], sort_keys=True) == before


# ── G1 render-providers (fork contract-shapes.json render-providers, crew ruling Q5) ──

from tests.planner3d_helpers import p3, worker_token  # noqa: E402,F401
from tests.test_planner3d_studio_adapter import BASE, _design, _h, crm, tok, world  # noqa: E402,F401

PROVIDER_KEYS = {
    "available": bool, "costHint": str, "defaultModel": str, "defaultOption": str, "id": str, "input": dict,
    "label": str, "lean": bool, "models": list, "optionLabel": str, "options": list, "reason": str,
}


def _providers(client, tok):
    res = client.get(f"{BASE}/v1/studio/render-providers", headers=_h(tok))
    assert res.status_code == 200, res.text
    return res.json()


def test_g1_render_providers_serve_the_contract_shape(client, tok):
    body = _providers(client, tok)
    assert isinstance(body, list) and len(body) == 1
    entry = body[0]
    assert set(entry) == set(PROVIDER_KEYS)
    for key, kind in PROVIDER_KEYS.items():
        assert isinstance(entry[key], kind), key
    assert set(entry["input"]) == {"width", "height"}
    assert all(isinstance(v, (int, float)) for v in entry["input"].values())
    assert all(set(o) == {"id", "label"} for o in entry["options"])


def test_g1_provider_is_unavailable_with_a_reason_while_room_pictures_are_off(client, tok, monkeypatch):
    # Even with renders switched on for the tenant: the studio's room pictures have their own switch.
    from modules.planner3d.services import settings_service

    monkeypatch.setattr(settings_service, "renders_enabled", lambda db, tenant_id: True)
    entry = _providers(client, tok)[0]
    assert entry["available"] is False
    assert entry["reason"].strip()


def test_g1_render_routes_refuse_while_room_pictures_are_off(client, tok):
    # The routes exist since DESIGNER-3D-AI-RENDER (contract 3.10 G6), behind a switch that is off by default.
    d = _design(client, tok)
    assert client.post(f"{BASE}/v1/studio/designs/{d['id']}/renders", json={}, headers=_h(tok)).status_code == 409


def test_g1_render_providers_need_the_studio_token(client, world):
    assert client.get(f"{BASE}/v1/studio/render-providers").status_code == 401


# ── G2 building blocks: catalogue -> suggest inputs, product -> symbol ──────

from modules.planner3d.studio_adapter import suggest_points  # noqa: E402
from tests.test_planner3d_studio_adapter import ROWS  # noqa: E402


def test_g2_crm_rows_map_to_suggest_products_like_the_public_planner():
    vanity = next(r for r in ROWS if r["code"] == "SRTBF11847")
    assert suggest_points.suggest_product(vanity) == {
        "code": "SRTBF11847", "categoryCode": "WC", "lengthMm": 780, "widthMm": 490, "heightMm": 450,
        "frontSide": "width", "mountingHeightMm": 800,
    }


def test_g2_categories_keep_display_order():
    cats = suggest_points.suggest_categories([{"code": "B", "name": "Basins", "display_order": 2}, {"code": "W", "name": "WC", "display_order": None}])
    assert cats == [{"code": "B", "name": "Basins", "displayOrder": 2}, {"code": "W", "name": "WC", "displayOrder": None}]


@pytest.mark.parametrize("name,code,symbol", [
    ("Wall hung toilet", "X1", "wc"),
    ("One piece", "SRTWC286-SH", "wc"),
    ("Water Closet set", "A", "wc"),
    ("Basin cabinet 800", "V8", "wb"),
    ("Vanity top", "V9", "wb"),
    ("Kitchen SINK", "K1", "wb"),
    ("Basin tap", "T1", "wb"),
    ("Faucet chrome", "F1", "wb"),
    ("Mirror cabinet", "M1", "wb"),
    ("Shower tray", "S1", "ft"),
    ("Bathtub", "B1", "ft"),
    ("Floor drain", "D1", "ft"),
])
def test_g2_symbol_follows_the_studio_place_fallback(name, code, symbol):
    # Mirrors the fork's sorento/simple/place.ts groupOf (case-insensitive on name + code), so a suggestion
    # and a manual place give a product the same symbol.
    assert suggest_points.symbol_for({"name": name, "code": code}) == symbol


def test_g2_every_suggested_symbol_is_a_served_standard_symbol():
    from modules.planner3d.studio_adapter import symbols

    for key in ("wc", "wb", "ft"):
        assert symbols.known(key)
        assert suggest_points.ref_prefix(key)


# ── G2 POST /v1/studio/designs/{id}/suggest-layout ───────────────────────────

import math  # noqa: E402

from tests.test_planner3d_studio_adapter import _crm_row  # noqa: E402


def _row(code, cat, dims, *, front="length", mount=None, name=None):
    row = _crm_row(code, length=dims[0], width=dims[1], height=dims[2], front=front, mount=mount)
    row.update(category_code=cat, category_name=cat, name=name or code)
    return row


CATALOGUE = [
    _row("TL-1", "TOILETS", (680, 380, 780), front="width", name="Floor toilet"),
    _row("VB-8", "BASINS", (800, 460, 850), name="Basin cabinet 800"),
    _row("MR-1", "MIRRORS", (600, 140, 700), mount=1150, name="Mirror cabinet"),
    _row("SH-1", "SHOWERS", (900, 900, 60), name="Shower tray"),
]
T = 100  # wall thickness: the room's inside is 2400 x 1800


def _rot(p, deg):
    r = math.radians(deg)
    return [p[0] * math.cos(r) - p[1] * math.sin(r), p[0] * math.sin(r) + p[1] * math.cos(r)]


def _room_draft(*, deg=0, polygon=None, openings=(), points=(), room_id="r1", extra_rooms=()):
    corners = polygon or [[0, 0], [2500, 0], [2500, 1900], [0, 1900]]
    pts = [_rot(c, deg) for c in corners]
    walls = [
        {"id": f"w{i}", "a": pts[i], "b": pts[(i + 1) % len(pts)], "thickness": T, "height": 2700}
        for i in range(len(pts))
    ]
    level = {
        "id": "l1", "name": "Ground", "elevation": 0, "floorToFloorHeight": 2700, "walls": walls,
        "rooms": [{"id": room_id, "name": "Bathroom", "polygon": pts}, *extra_rooms],
        "openings": list(openings), "mepPoints": list(points),
    }
    return {"schemaVersion": 1, "engineVersion": "x", "levels": [level], "outdoorAreas": []}


def _suggest(client, tok, design_id, body):
    return client.post(f"{BASE}/v1/studio/designs/{design_id}/suggest-layout", json=body, headers=_h(tok))


@pytest.fixture
def catalogue(crm):
    crm["rows"] = list(CATALOGUE)
    return crm


def _wall_point(draft, att):
    wall = next(w for w in draft["levels"][0]["walls"] if w["id"] == att["wallId"])
    (ax, ay), (bx, by) = wall["a"], wall["b"]
    length = math.hypot(bx - ax, by - ay)
    ux, uy = (bx - ax) / length, (by - ay) / length
    sign = 1 if att["face"] == "pos" else -1
    return [ax + ux * att["offset"] - uy * sign * wall["thickness"] / 2, ay + uy * att["offset"] + ux * sign * wall["thickness"] / 2], length


def _inside(poly, p):
    xs, ys = [q[0] for q in poly], [q[1] for q in poly]
    return min(xs) - 1 < p[0] < max(xs) + 1 and min(ys) - 1 < p[1] < max(ys) + 1


def test_g2_suggests_the_ported_layout_as_studio_points(client, tok, catalogue):
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    res = _suggest(client, tok, d["id"], {"draft": draft, "roomId": "r1"})
    assert res.status_code == 200, res.text
    body = res.json()
    # Same products, same order as the ported rules on the 2400 x 1800 inside.
    expected = suggest.suggest_layout(
        {"room": {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2700}, "openings": [], "items": []},
        [suggest_points.suggest_product(r) for r in CATALOGUE], [{"code": "WC", "name": "Water Closet", "displayOrder": 1}], _counter(),
    )
    want = [i["code"] for i in expected["design"]["items"]]
    assert [i["productId"] for i in body["items"]] == want and len(want) == 4
    by = {i["productId"]: i for i in body["items"]}
    assert by["TL-1"]["symbolId"] == "wc" and by["VB-8"]["symbolId"] == "wb" and by["MR-1"]["symbolId"] == "wb"
    assert by["SH-1"]["symbolId"] == "ft" and by["SH-1"]["attachment"]["kind"] == "free"
    assert by["MR-1"]["heightMm"] == 1150 and by["TL-1"]["heightMm"] == 0
    for item in body["items"]:
        assert set(item) == {"productId", "symbolId", "ref", "attachment", "heightMm", "facingDeg"}
        assert item["ref"]
        att = item["attachment"]
        if att["kind"] == "wall":
            assert set(att) == {"kind", "wallId", "offset", "face"}
            point, length = _wall_point(draft, att)
            assert 0 <= att["offset"] <= length
            # The room-side face: the point lies on the inside edge of the room.
            assert 49 <= point[0] <= 2451 and 49 <= point[1] <= 1851, point
        else:
            assert set(att) == {"kind", "position"}
            assert 50 <= att["position"][0] <= 2450 and 50 <= att["position"][1] <= 1850
        assert 0 <= item["facingDeg"] < 360
    assert len({i["ref"] for i in body["items"]}) == 4


def test_g2_faces_point_into_the_room(client, tok, catalogue):
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    items = _suggest(client, tok, d["id"], {"draft": draft}).json()["items"]
    centre = [1250, 950]
    for item in items:
        att = item["attachment"]
        if att["kind"] != "wall":
            continue
        point, _ = _wall_point(draft, att)
        r = math.radians(item["facingDeg"])
        facing = [-math.sin(r), math.cos(r)]  # 0 deg = facing +y, clockwise on the plan
        assert facing[0] * (centre[0] - point[0]) + facing[1] * (centre[1] - point[1]) > 0


def test_g2_a_rotated_room_gets_the_same_layout_turned(client, tok, catalogue):
    flat, turned = _room_draft(), _room_draft(deg=30)
    d = _design(client, tok, draft=flat)
    a = _suggest(client, tok, d["id"], {"draft": flat}).json()["items"]
    b = _suggest(client, tok, d["id"], {"draft": turned}).json()["items"]
    assert [i["productId"] for i in a] == [i["productId"] for i in b]
    for x, y in zip(a, b):
        assert x["attachment"]["kind"] == y["attachment"]["kind"]
        if x["attachment"]["kind"] == "wall":
            assert x["attachment"]["wallId"] == y["attachment"]["wallId"]
            assert x["attachment"]["face"] == y["attachment"]["face"]
            assert abs(x["attachment"]["offset"] - y["attachment"]["offset"]) < 0.01
        assert abs(((y["facingDeg"] - x["facingDeg"]) % 360) - 30) < 0.01


def test_g2_keeps_the_door_swing_clear(client, tok, catalogue):
    # A door on the first wall (centreline y = 0), 800 wide at its centre: nothing may land in its swing.
    door = {"id": "o1", "wallId": "w0", "kind": "door", "offset": 850, "width": 800, "height": 2100, "sill": 0}
    draft = _room_draft(openings=[door])
    d = _design(client, tok, draft=draft)
    items = _suggest(client, tok, d["id"], {"draft": draft}).json()["items"]
    expected = suggest.suggest_layout(
        {"room": {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2700},
         "openings": [{"kind": "door", "wall": "north", "centreMm": 1200, "widthMm": 800}], "items": []},
        [suggest_points.suggest_product(r) for r in CATALOGUE], [{"code": "WC", "name": "Water Closet", "displayOrder": 1}], _counter(),
    )
    assert [i["productId"] for i in items] == [i["code"] for i in expected["design"]["items"]]
    for item in items:
        att = item["attachment"]
        if att["kind"] == "wall" and att["wallId"] == "w0":
            assert abs(att["offset"] - 1250) >= 400


def test_g2_does_not_suggest_a_category_already_in_the_room(client, tok, catalogue):
    toilet = {"id": "p1", "ref": "WC1", "symbolId": "wc", "discipline": "P", "productId": "TL-1", "heightMm": 0,
              "attachment": {"kind": "free", "position": [400, 400]}}
    draft = _room_draft(points=[toilet])
    d = _design(client, tok, draft=draft)
    items = _suggest(client, tok, d["id"], {"draft": draft}).json()["items"]
    assert "TL-1" not in [i["productId"] for i in items] and items
    assert all(i["ref"] != "WC1" for i in items)


def test_g2_empty_when_nothing_to_add(client, tok, crm):
    crm["rows"] = []
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert res.status_code == 200 and res.json()["items"] == []


def test_g2_note_names_what_did_not_fit(client, tok, crm):
    crm["rows"] = [_row("BT-1", "BATHTUBS", (3000, 900, 600), name="Bathtub")]
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    body = _suggest(client, tok, d["id"], {"draft": draft}).json()
    assert body["items"] == [] and "BATHTUBS" in body["note"]


def test_g2_non_rectangular_room_answers_empty_with_a_note(client, tok, catalogue):
    draft = _room_draft(polygon=[[0, 0], [3000, 0], [3000, 1500], [1500, 1500], [1500, 3000], [0, 3000]])
    d = _design(client, tok, draft=draft)
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert res.status_code == 200 and res.json()["items"] == [] and res.json()["note"]


def test_g2_collinear_vertices_still_make_a_rectangle(client, tok, catalogue):
    draft = _room_draft(polygon=[[0, 0], [1200, 0], [2500, 0], [2500, 1900], [0, 1900]])
    d = _design(client, tok, draft=draft)
    assert len(_suggest(client, tok, d["id"], {"draft": draft}).json()["items"]) == 4


@pytest.mark.parametrize("mutate,loc", [
    (lambda dr: dr["levels"][0].update(rooms=[]), "roomId"),
    (lambda dr: dr["levels"][0].update(rooms=[{"id": "r1", "name": "x", "polygon": [[0, 0], [10, 0]]}]), "roomId"),
])
def test_g2_422_when_there_is_no_closed_room(client, tok, catalogue, mutate, loc):
    draft = _room_draft()
    mutate(draft)
    d = _design(client, tok, draft=_room_draft())
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert res.status_code == 422
    assert res.json()["detail"][0]["loc"] == ["body", loc]


def test_g2_422_for_an_unknown_room_or_an_unreadable_draft(client, tok, catalogue):
    d = _design(client, tok, draft=_room_draft())
    assert _suggest(client, tok, d["id"], {"draft": _room_draft(), "roomId": "nope"}).status_code == 422
    assert _suggest(client, tok, d["id"], {"draft": "x"}).status_code == 422
    assert _suggest(client, tok, d["id"], {}).status_code == 422


def test_g2_picks_the_named_room(client, tok, catalogue):
    small = {"id": "r2", "name": "Tiny", "polygon": [[3000, 0], [3500, 0], [3500, 500], [3000, 500]]}
    draft = _room_draft(extra_rooms=[small])
    d = _design(client, tok, draft=draft)
    assert _suggest(client, tok, d["id"], {"draft": draft, "roomId": "r2"}).json()["items"] == []
    assert len(_suggest(client, tok, d["id"], {"draft": draft, "roomId": "r1"}).json()["items"]) == 4


def test_g2_never_writes_the_draft(client, tok, catalogue):
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    before = client.get(f"{BASE}/v1/studio/designs/{d['id']}", headers=_h(tok)).json()
    _suggest(client, tok, d["id"], {"draft": draft})
    after = client.get(f"{BASE}/v1/studio/designs/{d['id']}", headers=_h(tok)).json()
    assert after == before


def test_g2_needs_the_token_and_the_own_design(client, tok, catalogue):
    draft = _room_draft()
    assert client.post(f"{BASE}/v1/studio/designs/x/suggest-layout", json={"draft": draft}).status_code == 401
    assert _suggest(client, tok, "sdn_not_mine", {"draft": draft}).status_code == 404


def test_g2_catalogue_down_is_503(client, tok, crm):
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    crm["status"] = 500
    assert _suggest(client, tok, d["id"], {"draft": draft}).status_code == 503


def _expected_offsets(draft_walls, openings=()):
    """Each rules item's offset on its wall, from the wall's a, for the 2500 x 1900 centreline fixture (T = 100)."""
    out = suggest.suggest_layout(
        {"room": {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2700}, "openings": list(openings), "items": []},
        [suggest_points.suggest_product(r) for r in CATALOGUE], [{"code": "WC", "name": "Water Closet", "displayOrder": 1}], _counter(),
    )
    want = {}
    for item in out["design"]["items"]:
        x, z = item["x"] + T / 2, item["z"] + T / 2  # centreline frame
        back = {"north": (x, 0), "south": (x, 1900), "west": (0, z), "east": (2500, z)}[item["wall"]]
        for w in draft_walls:
            (ax, ay), (bx, by) = w["a"], w["b"]
            on = (ay == by == back[1] and min(ax, bx) <= back[0] <= max(ax, bx)) or (ax == bx == back[0] and min(ay, by) <= back[1] <= max(ay, by))
            if on:
                want[item["code"]] = (w["id"], abs(back[0] - ax) + abs(back[1] - ay))
    return want


@pytest.mark.parametrize("polygon", [
    [[0, 0], [2500, 0], [2500, 1900], [0, 1900]],
    [[0, 0], [0, 1900], [2500, 1900], [2500, 0]],  # the other winding: the room is on each wall's negative side
])
def test_g2_wall_points_sit_exactly_on_the_room_face(client, tok, catalogue, polygon):
    draft = _room_draft(polygon=polygon)
    d = _design(client, tok, draft=draft)
    items = _suggest(client, tok, d["id"], {"draft": draft}).json()["items"]
    want = _expected_offsets(draft["levels"][0]["walls"])
    walled = [i for i in items if i["attachment"]["kind"] == "wall"]
    assert len(walled) == 3
    for item in walled:
        att = item["attachment"]
        assert (att["wallId"], att["offset"]) == (want[item["productId"]][0], pytest.approx(want[item["productId"]][1], abs=0.1))
        point, _ = _wall_point(draft, att)
        assert 49 <= point[0] <= 2451 and 49 <= point[1] <= 1851, (polygon, att, point)


# ── review round 1 (reviewer findings 1-4) ──────────────────────────────────

import time  # noqa: E402

from modules.planner3d.studio_adapter import suggest_layout  # noqa: E402


@pytest.mark.parametrize("mutate,status", [
    (lambda lv: lv.update(rooms=5), 422),
    (lambda lv: lv.update(walls=5), 200),
    (lambda lv: lv.update(openings=5), 200),
    (lambda lv: lv.update(mepPoints=7), 200),
    (lambda lv: lv.update(mepPoints=[{"productId": ["TL-1"], "attachment": {"kind": "free", "position": [1, 1]}}]), 200),
    (lambda lv: lv.update(mepPoints=[{"productId": {"a": 1}}, 3, None]), 200),
    (lambda lv: lv.update(openings=[{"kind": "door", "wallId": ["w0"], "offset": 1, "width": 800}]), 200),
])
def test_g2_malformed_draft_fields_never_500(client, tok, catalogue, mutate, status):
    draft = _room_draft()
    mutate(draft["levels"][0])
    d = _design(client, tok, draft=_room_draft())
    assert _suggest(client, tok, d["id"], {"draft": draft}).status_code == status


def test_g2_an_oversized_room_answers_fast_with_a_note(client, tok, catalogue):
    big = 1e10
    draft = _room_draft(polygon=[[0, 0], [big, 0], [big, big], [0, big]])
    for wall in draft["levels"][0]["walls"]:
        wall["height"] = 10  # nothing fits: the worst case for the wall search
    d = _design(client, tok, draft=_room_draft())
    start = time.monotonic()
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert time.monotonic() - start < 3
    assert res.status_code == 200 and res.json()["items"] == [] and res.json()["note"]


def _seated_frame(draft):
    level = draft["levels"][0]
    frame = suggest_layout._frame(suggest_layout._polygon(level["rooms"][0]))
    suggest_layout._seat_walls(frame, level)
    return frame, level


def test_g2_opening_offset_is_its_start_edge():
    door = {"id": "o1", "wallId": "w0", "kind": "door", "offset": 850, "width": 800}
    frame, level = _seated_frame(_room_draft(openings=[door]))
    assert suggest_layout._openings(frame, level) == [{"kind": "door", "wall": "north", "centreMm": pytest.approx(1200), "widthMm": 800.0}]


def test_g2_an_existing_wall_point_is_seated_against_its_wall():
    toilet = next(r for r in CATALOGUE if r["code"] == "TL-1")
    point = {"id": "p1", "ref": "WC1", "productId": "TL-1", "attachment": {"kind": "wall", "wallId": "w0", "offset": 1250, "face": "pos"}}
    frame, level = _seated_frame(_room_draft(points=[point]))
    room = {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2700}
    items = suggest_layout._existing_items(frame, level, {"TL-1": toilet}, room)
    assert len(items) == 1
    item = items[0]
    assert item["wall"] == "north" and item["rotation"] == 0
    assert item["x"] == pytest.approx(1200) and item["z"] == pytest.approx(item["depthMm"] / 2)


# ── review round 2: crowded drafts, cap boundary, empty category ────────────

def _window(i, wall="w0"):
    return {"id": f"o{i}", "wallId": wall, "kind": "window", "offset": 100 + (i % 2000), "width": 1}


def test_g2_too_many_openings_answers_fast_with_a_note(client, tok, catalogue):
    draft = _room_draft(polygon=[[0, 0], [20100, 0], [20100, 20100], [0, 20100]],
                        openings=[_window(i) for i in range(suggest_layout.MAX_OPENINGS + 1)])
    d = _design(client, tok, draft=_room_draft())
    start = time.monotonic()
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert time.monotonic() - start < 3
    assert res.status_code == 200 and res.json() == {"items": [], "note": suggest_layout.TOO_BUSY}


def test_g2_too_many_existing_points_answers_fast_with_a_note(client, tok, catalogue):
    pts = [{"id": f"p{i}", "ref": f"X{i}", "symbolId": "ft", "productId": "SH-1",
            "attachment": {"kind": "free", "position": [500, 500]}, "heightMm": 0}
           for i in range(suggest_layout.MAX_EXISTING + 1)]
    draft = _room_draft(points=pts)
    d = _design(client, tok, draft=_room_draft())
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert res.status_code == 200 and res.json() == {"items": [], "note": suggest_layout.TOO_BUSY}


def test_g2_at_the_opening_cap_it_still_suggests(client, tok, catalogue):
    draft = _room_draft(openings=[_window(i, wall="w2") for i in range(suggest_layout.MAX_OPENINGS)])
    d = _design(client, tok, draft=draft)
    body = _suggest(client, tok, d["id"], {"draft": draft}).json()
    assert body["items"]


@pytest.mark.parametrize("inside,capped", [(20_000, False), (20_001, True)])
def test_g2_size_cap_boundary(client, tok, catalogue, inside, capped):
    side = inside + T
    draft = _room_draft(polygon=[[0, 0], [side, 0], [side, side], [0, side]])
    d = _design(client, tok, draft=_room_draft())
    body = _suggest(client, tok, d["id"], {"draft": draft}).json()
    if capped:
        assert body == {"items": [], "note": suggest_layout.TOO_LARGE}
    else:
        assert body["items"] and body.get("note") != suggest_layout.TOO_LARGE


def test_g2_a_product_with_no_category_never_makes_an_empty_note(client, tok, crm):
    big = _row("BIG-1", "", (3000, 900, 600), name="Too big")
    crm["rows"] = [big]
    draft = _room_draft()
    d = _design(client, tok, draft=draft)
    body = _suggest(client, tok, d["id"], {"draft": draft}).json()
    assert body["items"] == [] and "note" not in body


# ── review round 3: crowded wall lists, odd wall ids, pinned caps ───────────

def test_g2_caps_are_the_documented_values():
    assert (suggest_layout.MAX_INSIDE_MM, suggest_layout.MAX_OPENINGS, suggest_layout.MAX_EXISTING) == (20_000, 100, 200)


class _CountingId(str):
    """A wall id that counts how often it is compared: an index answers in about one compare per lookup."""
    compares = 0

    def __eq__(self, other):
        type(self).compares += 1
        return str.__eq__(self, other)

    __hash__ = str.__hash__


def test_g2_wall_lookups_stay_linear_on_a_crowded_draft():
    n = 400
    draft = _room_draft()
    level = draft["levels"][0]
    level["walls"] += [{"id": _CountingId(f"x{i}"), "a": [0, 0], "b": [2500, 0], "thickness": 1, "height": 2700}
                       for i in range(n)]
    level["openings"] = [{"id": f"o{i}", "wallId": _CountingId(f"x{n - 1 - i}"), "kind": "window", "offset": 0, "width": 1}
                         for i in range(n)]
    level["mepPoints"] = [{"id": f"p{i}", "productId": "SH-1",
                           "attachment": {"kind": "wall", "wallId": _CountingId(f"x{n - 1 - i}"), "offset": 1e7, "face": "pos"}}
                          for i in range(n)]
    frame = suggest_layout._frame(suggest_layout._polygon(level["rooms"][0]))
    suggest_layout._seat_walls(frame, level)
    assert sum(len(v) for v in frame.walls.values()) > n  # the crowd is seated, so every lookup walks it
    _CountingId.compares = 0
    suggest_layout._openings(frame, level)
    room = {"widthMm": 2400.0, "lengthMm": 1800.0, "heightMm": 2700.0}
    suggest_layout._existing_items(frame, level, {"SH-1": CATALOGUE[3]}, room)
    assert _CountingId.compares < 10 * n


@pytest.mark.parametrize("wall_id", [["w0"], {"a": 1}, 5, None])
def test_g2_odd_wall_ids_match_no_wall(client, tok, catalogue, wall_id):
    draft = _room_draft(openings=[{"id": "o1", "wallId": wall_id, "kind": "door", "offset": 100, "width": 800}],
                        points=[{"id": "p1", "productId": "SH-1", "attachment": {"kind": "wall", "wallId": wall_id, "offset": 1, "face": "pos"}}])
    draft["levels"][0]["walls"].append({"id": ["w9"], "a": [0, 0], "b": [10, 0], "thickness": 1, "height": 2700})
    d = _design(client, tok, draft=_room_draft())
    res = _suggest(client, tok, d["id"], {"draft": draft})
    assert res.status_code == 200 and len(res.json()["items"]) == 4
