"""PLANNER-3D-PUB-S4 red tests: the four lows of the slice 3 security review (#392).

UAC: documentation/plans/planner3d-public/s4-salesperson-quotation-acceptance-criteria.md (S4-AC-01..04).
"""
from __future__ import annotations

import json

import pytest

from app.secrets import decrypt_secret
from tests.planner3d_helpers import err_code, login, p3, worker_token  # noqa: F401
from tests.test_planner3d_designs import BASE, _designs, _payload, _receiver, _save, planner, sent  # noqa: F401
from tests.test_planner3d_designs import staff  # noqa: F401
from tests.test_planner3d_public import _company, _connection, _row, crm, dev_env, prod_env  # noqa: F401

from modules.planner3d.services import design_service


def _item(**over):
    item = {
        "id": "i1", "code": "SMP-VAN-80", "categoryCode": "vanity",
        "alongMm": 800, "depthMm": 460, "heightMm": 850, "mountMm": 0,
        "x": 400, "z": 230, "rotation": 0, "wall": "north",
    }
    item.update(over)
    return item


def _scene(**over):
    scene = {
        "room": {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2600},
        "openings": [{"kind": "door", "wall": "south", "centreMm": 1200, "widthMm": 800}],
        "items": [_item()],
    }
    scene.update(over)
    return scene


def _read(client, design_id):
    res = client.get(f"{BASE}/designs/{design_id}")
    assert res.status_code == 200, res.text
    return res.json()["scene"]


# ── S4-AC-01 scene rebuilt from a whitelist ─────────────────────────────────

def test_ac01_unknown_keys_are_dropped_at_every_level(client, planner):
    scene = _scene(
        extra={"html": "<script>x</script>"},
        openings=[{"kind": "door", "wall": "south", "centreMm": 1200, "widthMm": 800, "onclick": "x"}],
        items=[_item(price="999.00", name="<b>x</b>")],
    )
    scene["room"]["note"] = "x"
    first = _save(client, scene=scene).json()
    got = _read(client, first["designId"])
    assert got == _scene()
    stored = _designs(planner)[0].scene_json
    assert stored == _scene()


def test_ac01_entries_with_a_wrong_type_are_dropped(client, planner):
    scene = _scene(
        openings=[
            {"kind": "skylight", "wall": "south", "centreMm": 1, "widthMm": 800},
            {"kind": "window", "wall": "up", "centreMm": 1, "widthMm": 600},
            {"kind": "window", "wall": "east", "centreMm": 900, "widthMm": 600},
            {"kind": "window", "wall": "west", "centreMm": 900, "widthMm": 600},
            "door",
        ],
        items=[
            _item(),
            _item(id="i2", x="400"),
            _item(id="i3", rotation=45),
            _item(id="i4", alongMm=-1),
            _item(id="i5", wall="roof"),
            _item(id="i1"),  # duplicate id
            "SMP-VAN-80",
        ],
    )
    got = _read(client, _save(client, scene=scene).json()["designId"])
    assert got["openings"] == [{"kind": "window", "wall": "east", "centreMm": 900, "widthMm": 600}]
    assert [i["id"] for i in got["items"]] == ["i1"]


def test_ac01_non_finite_numbers_are_dropped(client, planner):
    raw = json.dumps(_payload(scene=_scene(items=[_item(), _item(id="i2", z=1)]))).replace('"z": 1', '"z": Infinity')
    res = client.post(f"{BASE}/designs", content=raw, headers={"content-type": "application/json"})
    assert res.status_code == 201, res.text
    assert [i["id"] for i in _read(client, res.json()["designId"])["items"]] == ["i1"]


def test_ac01_scene_room_is_the_checked_room(client, planner):
    scene = _scene(room={"widthMm": 99999, "lengthMm": "x", "heightMm": 2600})
    got = _read(client, _save(client, scene=scene).json()["designId"])
    assert got["room"] == {"widthMm": 2400, "lengthMm": 1800, "heightMm": 2600}


def test_ac01_a_scene_that_is_not_an_object_is_still_refused(client, planner):
    res = _save(client, scene=["x"])
    assert res.status_code == 422 and res.json()["error"]["details"]["fields"] == ["scene"]


def test_ac01_scene_item_codes_must_still_be_lines(client, planner):
    res = _save(client, scene=_scene(items=[_item(code="NOT-IN-LINES")]))
    assert res.status_code == 422 and res.json()["error"]["details"]["fields"] == ["scene"]


def test_ac01_long_strings_are_dropped(client, planner):
    got = _read(client, _save(client, scene=_scene(items=[_item(), _item(id="x" * 65)])).json()["designId"])
    assert [i["id"] for i in got["items"]] == ["i1"]


# ── S4-AC-02 name cleaned of control and bidi characters ────────────────────

@pytest.mark.parametrize(
    "raw",
    [
        "Test‮Person",       # right-to-left override
        "Test​Person",       # zero-width space
        "Test\x00Person",         # NUL
        "Test\x1bPerson",         # escape
        "Test⁦Person⁩",  # isolates
        "Test\u0085Person",       # C1 next line
        "﻿TestPerson",       # BOM
    ],
)
def test_ac02_control_and_bidi_characters_are_stripped(client, planner, raw):
    res = _save(client, person={"name": raw, "mobile": "+60120000000", "email": ""})
    assert res.status_code == 201, res.text
    assert decrypt_secret(_designs(planner)[0].person_encrypted)["name"] == "TestPerson"


def test_ac02_name_of_only_control_characters_is_refused(client, planner):
    res = _save(client, person={"name": "‮​\x07", "mobile": "+60120000000"})
    assert res.status_code == 422 and res.json()["error"]["details"]["fields"] == ["name"]
    assert _designs(planner) == []


def test_ac02_ordinary_names_are_kept(client, planner):
    _save(client, person={"name": "Nur Aisyah binti Ali 林 José", "mobile": "+60120000000"})
    assert decrypt_secret(_designs(planner)[0].person_encrypted)["name"] == "Nur Aisyah binti Ali 林 José"


# ── S4-AC-03 PUT without a token never reaches the catalogue ────────────────

@pytest.mark.parametrize("headers", [{}, {"X-Planner3d-Edit-Token": ""}, {"X-Planner3d-Edit-Token": "   "}])
def test_ac03_put_without_token_is_404_before_the_catalogue(client, planner, monkeypatch, headers):
    first = _save(client).json()
    calls = []
    real = design_service.catalogue_service.products
    monkeypatch.setattr(
        design_service.catalogue_service, "products", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    res = client.put(f"{BASE}/designs/{first['designId']}", json=_payload(), headers=headers)
    assert res.status_code == 404 and err_code(res) == "not_found"
    assert calls == []


def test_ac03_put_with_a_token_still_checks_the_catalogue(client, planner, monkeypatch):
    first = _save(client).json()
    calls = []
    real = design_service.catalogue_service.products
    monkeypatch.setattr(
        design_service.catalogue_service, "products", lambda *a, **k: calls.append(1) or real(*a, **k)
    )
    res = client.put(
        f"{BASE}/designs/{first['designId']}", json=_payload(),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.status_code == 200 and calls == [1]


# ── S4-AC-04 ref fixed at the first Save ────────────────────────────────────

@pytest.mark.parametrize("new_ref", ["OTHER9", None])
def test_ac04_save_again_keeps_the_first_ref(client, planner, staff, sent, new_ref):
    _receiver(client, staff, ["design.saved"])
    first = _save(client).json()
    res = client.put(
        f"{BASE}/designs/{first['designId']}", json=_payload(ref=new_ref),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.status_code == 200, res.text
    assert res.json()["shareUrl"] == first["shareUrl"]
    assert _designs(planner)[0].planner_code == "K7QX2"
    assert client.get(f"{BASE}/designs/{first['designId']}").json()["ref"] == "K7QX2"
    assert len(sent) == 2
    last = json.loads(sent[-1]["body"])
    assert last["data"]["plannerCode"] == "K7QX2" and last["data"]["revision"] == 2


def test_ac04_first_save_without_ref_stays_without_ref(client, planner):
    first = _save(client, ref=None).json()
    res = client.put(
        f"{BASE}/designs/{first['designId']}", json=_payload(ref="LATE1"),
        headers={"X-Planner3d-Edit-Token": first["editToken"]},
    )
    assert res.json()["shareUrl"] == first["shareUrl"]
    assert _designs(planner)[0].planner_code is None
