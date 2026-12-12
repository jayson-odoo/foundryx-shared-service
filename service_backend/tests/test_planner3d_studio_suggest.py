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
