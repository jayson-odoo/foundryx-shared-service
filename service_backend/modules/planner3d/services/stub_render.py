"""In-process CPU stub for render jobs (contract 6.3, PLANNER-3D-PUB-S5).

Runs when no pull worker is configured (``PLANNER3D_WORKER_TOKEN_SHA256`` unset): the
same job handler a worker drives (claim, outputs, finish), so SS's own ``product_diff``
check, the events and the stored files are the real path. Deterministic: the same
inputs give the same bytes. No money, no network.

The "render" is the scene with a warm wash over the room; every product pixel (mask
red > 0, the ``paste_back`` rule) is pasted back from the scene unchanged.
"""
from __future__ import annotations

import io
import json
import logging

from PIL import Image
from sqlalchemy.orm import Session

from ..models import DIRECTION_IN, P3Job
from ..repositories import job_repository as repo
from . import paste_back

logger = logging.getLogger(__name__)

STUB_WORKER = "ss-stub"
WASH = (255, 214, 170)  # warm evening light
WASH_ALPHA = 0.35


def make_render(scene_png: bytes, mask_png: bytes) -> bytes:
    scene = Image.open(io.BytesIO(scene_png)).convert("RGB")
    mask = Image.open(io.BytesIO(mask_png)).convert("RGB")
    if mask.size != scene.size:
        raise ValueError("mask size differs from the scene")
    washed = Image.blend(scene, Image.new("RGB", scene.size, WASH), WASH_ALPHA)
    product = mask.getchannel("R").point(lambda v: 255 if v > 0 else 0)
    out = Image.composite(scene, washed, product)
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=False, compress_level=6)
    return buf.getvalue()


def run(db: Session, job: P3Job) -> None:
    """Run one queued render job of the stub engine to a final state."""
    from . import job_service  # late: job_service imports this module

    if not repo.claim_by_id(db, job.id, STUB_WORKER):
        db.rollback()
        return
    db.commit()
    try:
        scene = repo.find_file(db, job.tenant_id, job.id, "scene.png", DIRECTION_IN)
        mask = repo.find_file(db, job.tenant_id, job.id, "mask.png", DIRECTION_IN)
        scene_png = job_service._fetch(db, job.tenant_id, scene)[0]
        mask_png = job_service._fetch(db, job.tenant_id, mask)[0]
        render = make_render(scene_png, mask_png)
        diff = paste_back.product_diff(scene_png, render, mask_png)
        job_service.put_output(db, STUB_WORKER, job.id, "render.png", "render", render)
        job_service.put_output(
            db, STUB_WORKER, job.id, "diff.json", "diff",
            json.dumps(diff, sort_keys=True).encode("utf-8"),
        )
        job_service.finish(db, STUB_WORKER, job.id, "succeeded", None, 0.0, None)
    except Exception as exc:  # noqa: BLE001 - a stub failure ends the job, never the request
        db.rollback()
        logger.warning("planner3d: stub render failed (%s)", type(exc).__name__)
        from .. import schemas

        try:
            job_service.finish(
                db, STUB_WORKER, job.id, "failed",
                schemas.FinishError(code="worker_failed", message="The picture could not be made."), 0.0, None,
            )
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.warning("planner3d: stub render could not be closed", exc_info=True)
