"""Product lines of a studio design, in the ``design.saved`` shape the CRM reads
(``{productCode, quantity, zone}``, the same lines the public planner sends,
``services/design_service.py`` ``event_data``). The CRM prices them and a CRM user makes the
retail quotation from the lead (crew s10 Q2 a); nothing here is a price.

One line per product code: every MEP point with a ``productId`` (the CRM code) on any level
counts once. ``zone`` stays empty: a wall point sits on the room's edge, so which room holds it
is not a reliable answer.
"""
from __future__ import annotations

from typing import Any, Dict, List

from ..services.design_service import MAX_LINES, MAX_QUANTITY

MAX_CODE_LENGTH = 100


def design_lines(draft: Any) -> List[Dict[str, Any]]:
    levels = draft.get("levels") if isinstance(draft, dict) else None
    counts: Dict[str, int] = {}
    for level in levels if isinstance(levels, list) else []:
        points = level.get("mepPoints") if isinstance(level, dict) else None
        for point in points if isinstance(points, list) else []:
            code = point.get("productId") if isinstance(point, dict) else None
            code = code.strip() if isinstance(code, str) else ""
            if code and len(code) <= MAX_CODE_LENGTH:
                counts[code] = counts.get(code, 0) + 1
    return [
        {"productCode": code, "quantity": min(n, MAX_QUANTITY), "zone": None}
        for code, n in sorted(counts.items())
    ][:MAX_LINES]
