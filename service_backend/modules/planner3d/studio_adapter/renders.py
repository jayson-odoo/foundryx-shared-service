"""Studio render providers (SS-STUDIO-ADAPTER-S4 G1; fork ``contract-shapes.json`` render-providers).

One entry, the planner3d room picture, always ``available: false`` with the reason shown on the panel:
the planner3d render draws from captures stored at a public-planner Save (``services/render_service.py``)
and the studio sends none, so ``designs/{id}/renders`` stay not offered (404). A live button there would
always fail. Flip ``available`` only together with real studio render routes.
"""
from __future__ import annotations

from typing import Any, Dict, List

from ..services.capture_service import MAX_SIDE_PX

PROVIDER_ID = "planner3d"
UNAVAILABLE_REASON = "Room pictures are not available in the studio yet."


def providers() -> List[Dict[str, Any]]:
    return [{
        "id": PROVIDER_ID, "label": "Room picture", "available": False, "reason": UNAVAILABLE_REASON,
        "costHint": "", "defaultModel": "", "models": [], "defaultOption": "", "optionLabel": "", "options": [],
        "lean": False, "input": {"width": MAX_SIDE_PX, "height": MAX_SIDE_PX * 2 // 3},
    }]
