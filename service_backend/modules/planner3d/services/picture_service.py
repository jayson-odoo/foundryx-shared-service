"""AI room picture of a studio design (lane DESIGNER-3D-AI-RENDER; module contract 3.10 G6).

One press = one ``render`` job of the ``gemini`` engine = at most one paid call. The job row is the ledger: the
design, the person (``params_json``), provider (``engine``), model (``usage_json``), cost and times. The planned
cost is written BEFORE the call and replaced by the real one after it, so a call that dies still counts. Nothing
retries a call: the lease sweep fails a silent picture job, it never requeues one (``job_repository``).

Only the 3D view goes out, with a fixed sentence per style. No name, product text or typed text is ever sent.
Every product pixel of the view is put back over the answer, then ``job_service.finish`` checks that itself.
"""
from __future__ import annotations

import io
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from PIL import Image, ImageOps
from sqlalchemy.orm import Session

from app.integrations.base import ImageResult
from app.integrations.gemini_provider import GeminiProvider

from .. import schemas
from ..models import (
    DIRECTION_IN,
    ENGINE_GEMINI,
    KIND_RENDER,
    P3Job,
    P3StudioDesign,
    STATUS_CANCELLED,
    STATUS_FAILED,
    STATUS_SUCCEEDED,
)
from ..repositories import job_repository as repo
from . import job_service, render_service, settings_service, signed_files, sniff
from .capture_service import MAX_SIDE_PX, PART_MAX_BYTES
from .errors import P3Error

logger = logging.getLogger(__name__)

JOB_TYPE = "planner3d_studio_picture"
WORKER_NAME = "ss-picture"
MODEL = "gemini-nano-banana-3"
IMAGE_SIZE = "2K"
PLANNED_USD = 0.06
# US$ per token of MODEL: text and pictures in, picture out, other text out (thinking included).
USD_IN, USD_IMAGE_OUT, USD_OTHER_OUT = 1.5e-6, 30e-6, 7.5e-6

MIN_SIDE_PX = 256
PER_PERSON_PER_HOUR = 5
LIST_MAX = 100  # the highest "Renders per design": no picture of a design falls off its list
FAILED_MESSAGE = "The picture could not be made."

STYLES = (("daylight", "Daylight"), ("warm_evening", "Warm evening"), ("bright_white", "Bright white"))
DEFAULT_STYLE = "daylight"
_LIGHT = {
    "daylight": "Soft natural daylight comes in from outside the picture.",
    "warm_evening": "It is evening: warm, low lamp light with gentle shadows.",
    "bright_white": "Bright, even, neutral white light with very soft shadows.",
}
_PROMPT = (
    "Turn this 3D view of a bathroom into a realistic interior photograph. Keep the camera, the room shape and every "
    "fixture exactly where it is, with the same size, shape and colour. Do not add, remove or move any object. No "
    "people, no writing, no logos. Improve only the light, the shadows, the reflections and the wall and floor "
    "surfaces. "
)
_RATIOS = ("1:1", "2:3", "3:2", "3:4", "4:3", "4:5", "5:4", "9:16", "16:9", "21:9")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


# ── start ───────────────────────────────────────────────────────────────────

def _invalid(field: str, message: str) -> P3Error:
    return P3Error(422, "validation_error", message,
                   details=[{"loc": ["body", field], "msg": message, "type": "validation_error"}])


def _view(field: str, data: Optional[bytes]) -> Image.Image:
    """The decoded RGB pixels of one sent PNG. Sizes are read from the header before anything is decoded."""
    bad = _invalid(field, "The 3D view could not be read. Try again.")
    if not data or len(data) > PART_MAX_BYTES or not sniff.is_png(data):
        raise bad
    try:
        with Image.open(io.BytesIO(data), formats=["PNG"]) as img:
            if max(img.size) > MAX_SIDE_PX or min(img.size) < MIN_SIDE_PX:
                raise bad
            return img.convert("RGB")
    except P3Error:
        raise
    except Exception as exc:  # noqa: BLE001 - any decode failure is the sender's bad file
        raise bad from exc


def _png(img: Image.Image) -> bytes:
    """Pixels only: Pillow writes a colour profile it read back out unless ``info`` is emptied."""
    img = img.copy()
    img.info.clear()
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _product_mask(mask: Image.Image) -> Image.Image:
    return mask.convert("RGB").getchannel("R").point(lambda v: 255 if v > 0 else 0)  # the paste_back rule


def _style(payload: Any) -> str:
    if not isinstance(payload, dict) or set(payload) != {"style"}:
        raise _invalid("payload", "Choose a style.")
    if not isinstance(payload["style"], str) or payload["style"] not in _LIGHT:
        raise _invalid("style", "Choose a style from the list.")
    return payload["style"]


def _check_caps(db: Session, tenant_id: str, design_id: str, user_ref: str) -> None:
    render_service.check_budgets(db, tenant_id, design_id)
    _check_person(db, tenant_id, user_ref)


def _check_person(db: Session, tenant_id: str, user_ref: str) -> None:
    rows = (
        db.query(P3Job.params_json)
        .filter(P3Job.tenant_id == tenant_id, P3Job.kind == KIND_RENDER, P3Job.engine == ENGINE_GEMINI,
                P3Job.created_at >= _now() - timedelta(hours=1))
        .all()
    )
    if sum(1 for (p,) in rows if (p or {}).get("userRef") == user_ref) >= PER_PERSON_PER_HOUR:
        raise P3Error(429, "rate_limited", "You made several pictures in the last hour. Try again later.")


def start(
    db: Session, design: P3StudioDesign, *, user_ref: str, user_name: str,
    payload: Any, scene: Optional[bytes], mask: Optional[bytes],
) -> P3Job:
    """Queue one picture of ``design`` (a row the caller already scoped to its company)."""
    tenant_id = design.tenant_id
    if not settings_service.pictures_ready(db, tenant_id):
        raise P3Error(409, "pictures_unavailable", "Room pictures are not available right now.")
    style = _style(payload)
    _check_caps(db, tenant_id, design.id, user_ref)  # before any picture work; decided again under the lock
    scene_img, mask_img = _view("scene", scene), _view("mask", mask)
    if scene_img.size != mask_img.size:
        raise _invalid("mask", "The 3D view could not be read. Try again.")
    if _product_mask(mask_img).getbbox() is None:
        raise _invalid("mask", "Place a product in the view first.")
    # Pixels only from here on: text chunks and trailing bytes of the sent files are dropped.
    inputs = [
        ("scene.png", "scene.png", _png(scene_img), sniff.MIME_PNG),
        ("mask.png", "mask.png", _png(mask_img), sniff.MIME_PNG),
    ]
    # Count and insert under the tenant's settings row, so two presses at once cannot both take the last
    # place of a cap (Postgres holds the lock to the commit in ``_create_with_inputs``).
    settings_service.lock_tenant(db, tenant_id)
    _check_caps(db, tenant_id, design.id, user_ref)
    out = job_service._create_with_inputs(
        db, tenant_id, None, KIND_RENDER, {"style": style, "userRef": user_ref, "userName": user_name}, inputs,
        design=(design.id, design.draft_version, None), engine=ENGINE_GEMINI,
    )
    job = repo.get_by_id(db, out.id)
    enqueue(db, job)
    db.expire_all()
    return repo.get_by_id(db, out.id)


def enqueue(db: Session, job: P3Job) -> None:
    """Hand the job to the background worker. A job that cannot be handed over ends as failed, unpaid."""
    from app.jobs.service import JobService

    job_id, tenant_id = job.id, job.tenant_id
    try:
        JobService(db).create_and_enqueue(type=JOB_TYPE, tenant_id=tenant_id, payload={"pictureJobId": job_id})
    except Exception as exc:  # noqa: BLE001 - the person reads "failed", never a 500
        db.rollback()
        logger.warning("planner3d: picture %s could not be queued (%s)", job_id, type(exc).__name__)
        if repo.claim_by_id(db, job_id, WORKER_NAME):
            db.commit()
            _fail(db, job_id, "worker_failed")


# ── run (background worker) ─────────────────────────────────────────────────

def _fail(db: Session, job_id: str, code: str) -> None:
    db.rollback()
    try:
        job_service.finish(db, WORKER_NAME, job_id, "failed", schemas.FinishError(code=code, message=FAILED_MESSAGE), None, None)
    except P3Error:  # cancelled or swept meanwhile: already final
        db.rollback()


def _ratio(size: Tuple[int, int]) -> str:
    want = size[0] / size[1]

    def gap(name: str) -> float:
        w, h = name.split(":")
        return abs(int(w) / int(h) - want) / want

    return min(_RATIOS, key=gap)


def _real_cost(res: ImageResult) -> float:
    if not res.image_tokens:  # a picture came back with no count of its own: keep the planned cost
        return PLANNED_USD
    usd = res.tokens_in * USD_IN + res.image_tokens * USD_IMAGE_OUT + res.other_tokens * USD_OTHER_OUT
    return round(usd, 6)


def _finished_picture(answer: bytes, scene_png: bytes, mask_png: bytes) -> bytes:
    """The answer at the view's size with every product pixel of the view put back."""
    if sniff.sniff_image(answer) is None:
        raise ValueError("not a picture")
    with Image.open(io.BytesIO(answer), formats=["PNG", "JPEG", "WEBP"]) as img:
        if max(img.size) > job_service.MAX_SIDE_PX or min(img.size) < 1:
            raise ValueError("picture size")
        made = img.convert("RGB")
    scene = Image.open(io.BytesIO(scene_png)).convert("RGB")
    mask = _product_mask(Image.open(io.BytesIO(mask_png)))
    return _png(Image.composite(scene, ImageOps.fit(made, scene.size, Image.Resampling.LANCZOS), mask))


def sweep_lost(db: Session) -> int:
    """The minute tick's part (``planner3d.deliveries_due``): a picture never stays running for ever, also on
    a server where no worker claims 3D model or render jobs."""
    from app.config import settings

    ended = repo.fail_lost_pictures(db, int(getattr(settings, "planner3d_lease_minutes", 10) or 10))
    db.commit()
    return ended


def run(db: Session, job_id: str) -> None:
    """Take one queued picture job to a final state with at most one paid call. A job that is not queued
    any more (done, failed, or running somewhere) is left alone: running it again could pay twice."""
    if not repo.claim_by_id(db, job_id, WORKER_NAME):
        db.rollback()
        return
    db.commit()
    db.expire_all()
    job = repo.get_by_id(db, job_id)
    tenant_id, style = job.tenant_id, (job.params_json or {}).get("style")
    try:
        # Asked again now: the switch, the connection or the module may have gone since the press.
        key = settings_service.pictures_key(db, tenant_id)
        late = job.created_at < _now() - timedelta(minutes=repo.PICTURE_QUEUE_MINUTES)
        if key is None or late or style not in _LIGHT:
            _fail(db, job_id, "pictures_unavailable")
            return
        scene_png, mask_png = (
            job_service._fetch(db, tenant_id, repo.find_file(db, tenant_id, job_id, name, DIRECTION_IN))[0]
            for name in ("scene.png", "mask.png")
        )
        size = Image.open(io.BytesIO(scene_png)).size
        plan = {"provider": ENGINE_GEMINI, "model": MODEL, "planned": True}
        if not repo.plan_cost(db, job_id, WORKER_NAME, PLANNED_USD, plan):
            db.rollback()  # cancelled or swept since the claim: nothing to pay for
            return
        db.commit()  # the ledger row stands before any money is spent
        res = GeminiProvider().generate_image(
            {"apiKey": key}, model=MODEL, prompt=_PROMPT + _LIGHT[style], images=[(sniff.MIME_PNG, scene_png)],
            aspect_ratio=_ratio(size), size=IMAGE_SIZE,
        )
        repo.set_cost(db, job_id, _real_cost(res), {
            "provider": ENGINE_GEMINI, "model": MODEL, "tokensIn": res.tokens_in,
            "imageTokens": res.image_tokens, "otherTokens": res.other_tokens,
        })
        db.commit()
        job_service.put_output(db, WORKER_NAME, job_id, "render.png", "render", _finished_picture(res.data, scene_png, mask_png))
        job_service.finish(db, WORKER_NAME, job_id, "succeeded", None, None, None)
    except Exception as exc:  # noqa: BLE001 - every failure ends the job; the type only, never the vendor's text
        logger.warning("planner3d: picture %s failed (%s)", job_id, type(exc).__name__)
        _fail(db, job_id, "worker_failed")


def _handle(db: Session, bg_job) -> None:
    from app.jobs.service import JobService
    from app.models.background_job import JOB_DONE, JOB_FAILED

    job_id = (bg_job.payload_json or {}).get("pictureJobId")
    bg_id = bg_job.id
    run(db, job_id)
    db.expire_all()
    done = repo.get_for_tenant(db, bg_job.tenant_id, job_id)
    ok = done is not None and done.status == STATUS_SUCCEEDED
    service = JobService(db)
    service.finish(service.repo.get_unscoped(bg_id), status=JOB_DONE if ok else JOB_FAILED, error=None if ok else FAILED_MESSAGE)


def register_job_handler() -> None:
    from app.jobs.registry import register_job_handler as register

    register(_HANDLER)


def _handler_def():
    from app.jobs.registry import JobHandlerDef

    # module_read: the pictures are read on the design (studio) and in the 3D Planner jobs list.
    return JobHandlerDef(JOB_TYPE, _handle, "Room picture", module_read=True)


_HANDLER = _handler_def()


# ── read ────────────────────────────────────────────────────────────────────

def _jobs(db: Session, design: P3StudioDesign):
    return db.query(P3Job).filter(
        P3Job.tenant_id == design.tenant_id, P3Job.design_id == design.id, P3Job.kind == KIND_RENDER,
        P3Job.engine == ENGINE_GEMINI,
    )


def present_many(db: Session, design: P3StudioDesign, jobs: Sequence[P3Job]) -> List[Dict[str, Any]]:
    done = [j.id for j in jobs if j.status == STATUS_SUCCEEDED]
    pictures = {f.job_id: f.id for f in repo.files_for_jobs(db, design.tenant_id, done) if f.name == "render.png"}
    out = []
    for job in jobs:
        params = job.params_json or {}
        failed = job.status in (STATUS_FAILED, STATUS_CANCELLED)
        url = expires = None
        if job.id in pictures:
            url, expires = signed_files.signed_url(pictures[job.id])
        out.append({
            "id": job.id,
            "status": STATUS_FAILED if failed else job.status,
            "style": params.get("style") or "",
            "createdAt": _iso(job.created_at),
            "createdBy": params.get("userName") or "",
            "outdated": job.design_revision != design.draft_version,
            "url": url,
            "expiresAt": _iso(expires) if expires else None,
            "error": FAILED_MESSAGE if failed else None,
        })
    return out


def list_(db: Session, design: P3StudioDesign) -> List[Dict[str, Any]]:
    rows = _jobs(db, design).order_by(P3Job.created_at.desc(), P3Job.id.desc()).limit(LIST_MAX).all()
    return present_many(db, design, rows)


def read(db: Session, design: P3StudioDesign, job_id: str) -> Dict[str, Any]:
    job = _jobs(db, design).filter(P3Job.id == job_id).first()
    if job is None:
        raise P3Error(404, "not_found", "Picture not found.")
    return present_many(db, design, [job])[0]
