"""MEP symbols the studio offers: EDS's plumbing standard symbols, recorded from the EDS mock
(``standard_symbols.json``). Every symbol offers every placeable product (plan D8)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

_ITEMS: List[Dict[str, Any]] = json.loads((Path(__file__).with_name("standard_symbols.json")).read_text())["items"]


def page(page: Any, page_size: Any, discipline: Any) -> Dict[str, Any]:
    items = [s for s in _ITEMS if discipline in (None, "", s["discipline"])]
    p = _int(page, 1, 1, 10_000)
    size = _int(page_size, 50, 1, 100)
    start = (p - 1) * size
    return {"items": items[start:start + size], "total_count": len(items)}


def known(symbol_id: str) -> bool:
    return any(symbol_id in (s["id"], s["standard_key"]) for s in _ITEMS)


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(n, low), high)
