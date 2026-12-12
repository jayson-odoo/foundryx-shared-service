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


def test_g1_provider_is_unavailable_with_a_reason_while_studio_renders_are_not_offered(client, tok, monkeypatch):
    # Even with renders switched on for the tenant: the studio sends no captures, so a live button would always fail.
    from modules.planner3d.services import settings_service

    monkeypatch.setattr(settings_service, "renders_enabled", lambda db, tenant_id: True)
    entry = _providers(client, tok)[0]
    assert entry["available"] is False
    assert entry["reason"].strip()


def test_g1_render_routes_stay_not_offered(client, tok):
    d = _design(client, tok)
    assert client.post(f"{BASE}/v1/studio/designs/{d['id']}/renders", json={}, headers=_h(tok)).status_code == 404


def test_g1_render_providers_need_the_studio_token(client, world):
    assert client.get(f"{BASE}/v1/studio/render-providers").status_code == 401
