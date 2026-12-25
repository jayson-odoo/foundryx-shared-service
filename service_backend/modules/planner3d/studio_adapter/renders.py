"""Studio room pictures (module contract 3.10 G1 and G6; fork ``contract-shapes.json`` render-providers).

One provider, the planner3d room picture. ``available`` is true only for a signed-in salesperson while the
"AI room pictures" setting is on with a working Gemini connection; a guest always reads false. The work is in
``services/picture_service.py``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..services import picture_service, settings_service
from ..services.capture_service import MAX_SIDE_PX
from . import designs
from .auth import StudioUser

PROVIDER_ID = "planner3d"
UNAVAILABLE_REASON = "Room pictures are not available in the studio yet."


def providers(db: Session, user: StudioUser) -> List[Dict[str, Any]]:
    on = not user.guest and settings_service.pictures_ready(db, user.tenant_id)
    return [{
        "id": PROVIDER_ID, "label": "Room picture", "available": on, "reason": "" if on else UNAVAILABLE_REASON,
        "costHint": "", "defaultModel": "", "models": [],
        "defaultOption": picture_service.DEFAULT_STYLE if on else "", "optionLabel": "Style" if on else "",
        "options": [{"id": i, "label": label} for i, label in picture_service.STYLES] if on else [],
        "lean": False, "input": {"width": MAX_SIDE_PX, "height": MAX_SIDE_PX * 2 // 3},
    }]


def start(
    db: Session, user: StudioUser, design_id: str, payload: Any, scene: Optional[bytes], mask: Optional[bytes]
) -> Dict[str, Any]:
    design = designs.get_row(db, user, design_id)
    job = picture_service.start(
        db, design, user_ref=user.user_ref, user_name=user.name, payload=payload, scene=scene, mask=mask
    )
    return picture_service.read(db, designs.get_row(db, user, design_id), job.id)


def list_(db: Session, user: StudioUser, design_id: str) -> List[Dict[str, Any]]:
    return picture_service.list_(db, designs.get_row(db, user, design_id))


def read(db: Session, user: StudioUser, design_id: str, job_id: str) -> Dict[str, Any]:
    return picture_service.read(db, designs.get_row(db, user, design_id), job_id)
