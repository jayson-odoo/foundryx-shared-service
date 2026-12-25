"""Designer studio adapter ``/planner3d/studio`` (ECOHUB-DESIGNER-FORK; plan planner3d-studio s1).

The EDS fork's ``STUDIO_BACKEND_URL`` points here, so its proxy calls ``/v1/auth/me``, ``/v1/studio/*`` and
``/v1/leads``. Own auth (studio token, ``studio_adapter/auth.py``); errors are FastAPI ``{"detail": ...}``,
which the EDS proxy reads (plan D10). HTTP only: the work is in ``studio_adapter/``.
"""
from __future__ import annotations

import json
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.throttle import Throttled, ThrottleService

from ..services.capture_service import PART_MAX_BYTES
from ..services.errors import P3Error
from ..studio_adapter import auth, contact, designs, guest, leads, pricing, products, quotations, renders, suggest_layout, symbols, visitor

router = APIRouter()

EMPTY_PAGE = {"items": [], "total_count": 0}
EMPTY_MEP_VERSIONS = {"items": [], "total_count": 0}
# EDS FloorPlanPage (lib/floor-plan-library.ts): the studio home reads .items, so never a bare [].
EMPTY_FLOOR_PLANS = {"items": [], "total_items": 0, "limit": 0, "offset": 0}
FACTORY_LIMITS = {"maxDoorHeight": 2400, "maxDoorWidth": 600, "maxPanelLength": 2440, "maxPanelWidth": 1220, "minPanelWidth": 50}


def _error(exc: P3Error) -> JSONResponse:
    detail = exc.details if exc.details else exc.message
    return JSONResponse({"detail": detail}, status_code=exc.status_code)


async def _body(request: Request) -> Any:
    raw = await request.body()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


async def _run(fn: Callable[[], Any], status: int = 200) -> Response:
    try:
        out = await run_in_threadpool(fn)
    except P3Error as exc:
        return _error(exc)
    if isinstance(out, Response):
        return out
    return JSONResponse(out, status_code=status)


def _too_many(exc: Throttled) -> JSONResponse:
    return JSONResponse({"detail": "Too many requests. Try again shortly."}, status_code=429,
                        headers={"Retry-After": str(int(exc.retry_after_seconds))})


def _signed_in(db: Session, request: Request, work: Callable[[auth.StudioUser], Any], guest_scope: Any = None,
               *, returning: bool = False) -> Callable[[], Any]:
    """``guest_scope`` = what a guest token may reach here (G5): None (403), ``auth.GUEST_CATALOGUE``, or the
    design id of a design route (403 unless it is the guest's own design)."""

    def call() -> Any:
        user = auth.resolve(db, request.headers.get("authorization"), guest_scope, returning=returning)
        if user.guest:
            throttle = ThrottleService(db)
            # Per guest, not per address: every call comes from the studio server (``visitor``).
            ip = user.user_ref
            try:
                throttle.enforce_planner3d_studio_guest(ip=ip)
            except Throttled as exc:
                return _too_many(exc)
            throttle.record_planner3d_studio_guest(ip=ip)
        return work(user)

    return call


# ── sign-in ─────────────────────────────────────────────────────────────────

@router.post("/v1/sorento/launch")
async def launch(request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    ticket = body.get("ticket") if isinstance(body, dict) else None

    def work():
        out = auth.redeem(db, ticket)
        if out is None:
            raise P3Error(401, "unauthorized", "This sign-in link has expired or was already used.")
        answer = {"access_token": out.token, "expires_at": out.expires.isoformat().replace("+00:00", "Z")}
        design_id = leads.open_design(db, out)
        if design_id:
            answer["designId"] = design_id
        return answer

    return await _run(work)


@router.post("/v1/sorento/public/start")
async def public_start(request: Request, db: Session = Depends(get_db)):
    """G3: a public guest's first call. No bearer; every start counts in the visitor's own bucket
    (``visitor.address``: the address the studio signed; unsigned starts share one)."""
    body = await _body(request)
    ip = visitor.address(request)

    def work():
        try:
            throttle = ThrottleService(db)
            throttle.enforce_planner3d_studio_no_page(ip=ip)
            limit = guest.hourly_limit(db, body)
            if limit is None:
                throttle.take_planner3d_studio_no_page(ip=ip)
            else:
                throttle.take_planner3d_studio_start(ip=ip, limit=limit)
        except Throttled as exc:
            return _too_many(exc)
        return guest.start(db, body)

    return await _run(work)


@router.post("/v1/sorento/public/resume")
async def public_resume(request: Request, db: Session = Depends(get_db)):
    """The visitor's own token, ended or not, for a new one on the same design (``guest.resume``)."""
    return await _run(_signed_in(db, request, lambda u: guest.resume(db, u), returning=True))


@router.get("/v1/auth/me")
async def me(request: Request, db: Session = Depends(get_db)):
    def work(u: auth.StudioUser):
        extra = {"consentText": contact.consent_text(db, u), "detailsSent": contact.details_sent(db, u)} if u.guest else {}
        return {"user": {
            **extra, "id": u.user_ref, "name": u.name, "email": None, "role": u.role, "organization_id": u.company_code,
            "organization_count": 1, "studio_access": True, "can_view_cost_price": False, "mask_cost_price": True,
            "guest": u.guest,
        }}

    return await _run(_signed_in(db, request, work, auth.GUEST_CATALOGUE))


@router.get("/v1/leads")
async def list_leads(request: Request, db: Session = Depends(get_db)):
    q = request.query_params.get("q")
    return await _run(_signed_in(db, request, lambda u: leads.search(db, u, q)))


@router.get("/v1/leads/{lead_id}")
async def get_lead(lead_id: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: leads.get(db, u, lead_id)))


# ── catalogue ───────────────────────────────────────────────────────────────

@router.get("/v1/studio/products")
async def list_products(request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: [products.eds_product(r) for r in products.crm_rows(db, u)], auth.GUEST_CATALOGUE))


@router.get("/v1/studio/products/{code}/model")
async def product_model(code: str, request: Request, db: Session = Depends(get_db)):
    def work(u: auth.StudioUser):
        data = products.model_bytes(db, u, code)
        return Response(data, media_type=products.GLB_TYPE, headers={"cache-control": "private, max-age=600", "x-content-type-options": "nosniff"})

    return await _run(_signed_in(db, request, work, auth.GUEST_CATALOGUE))


@router.get("/v1/studio/catalog")
async def catalog(request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: products.catalog(db, u), auth.GUEST_CATALOGUE))


_EMPTY = {
    "option-lists": {"factoryRules": [], "hingeCount": [], "lists": []},
    "factory-settings": {"boardSizes": [], "edgeBands": [], "processes": [], "limits": FACTORY_LIMITS},
    "material-packages": [],
    "templates": EMPTY_PAGE,
    "floor-plans": EMPTY_FLOOR_PLANS,
    "floor-plans/pending-promotions": EMPTY_FLOOR_PLANS,
}


def _empty_route(name: str):
    async def handler(request: Request, db: Session = Depends(get_db)):
        # Constant empty shapes the editor loads at start: no tenant data, so a guest may read them.
        return await _run(_signed_in(db, request, lambda u: _EMPTY[name], auth.GUEST_CATALOGUE))

    return handler


for _name in _EMPTY:
    router.add_api_route(f"/v1/studio/{_name}", _empty_route(_name), methods=["GET"])


@router.get("/v1/studio/render-providers")
async def render_providers(request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: renders.providers(db, u), auth.GUEST_CATALOGUE))


# ── MEP ─────────────────────────────────────────────────────────────────────

@router.get("/v1/studio/mep/symbols")
async def mep_symbols(request: Request, db: Session = Depends(get_db)):
    q = request.query_params
    return await _run(_signed_in(db, request, lambda u: symbols.page(q.get("page"), q.get("page_size"), q.get("discipline")), auth.GUEST_CATALOGUE))


@router.get("/v1/studio/mep/symbols/{symbol_id}/products")
async def mep_symbol_products(symbol_id: str, request: Request, db: Session = Depends(get_db)):
    def work(u: auth.StudioUser):
        if not symbols.known(symbol_id):
            raise P3Error(404, "not_found", "Symbol not found.")
        return {"products": [products.mep_product(r, i) for i, r in enumerate(products.crm_rows(db, u))]}

    return await _run(_signed_in(db, request, work, auth.GUEST_CATALOGUE))


@router.get("/v1/studio/mep/products/search")
async def mep_product_search(request: Request, db: Session = Depends(get_db)):
    q = request.query_params
    limit = symbols._int(q.get("limit"), 20, 1, 50)

    def work(u: auth.StudioUser):
        rows = products.search(products.crm_rows(db, u), q.get("q"), limit)
        return [{**{k: v for k, v in products.mep_product(r, i).items() if k not in ("uom_name", "sort_order")}, "discipline": "P"} for i, r in enumerate(rows)]

    return await _run(_signed_in(db, request, work, auth.GUEST_CATALOGUE))


@router.get("/v1/studio/mep/title-blocks")
async def mep_title_blocks(request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: EMPTY_PAGE, auth.GUEST_CATALOGUE))


# ── designs ─────────────────────────────────────────────────────────────────

@router.get("/v1/studio/designs")
async def list_designs(request: Request, db: Session = Depends(get_db)):
    q = request.query_params
    return await _run(_signed_in(db, request, lambda u: designs.list_(db, u, q=q.get("q"), lead_id=q.get("leadId"), unlinked=q.get("unlinked") == "1")))


@router.post("/v1/studio/designs")
async def create_design(request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: designs.create(db, u, body)), status=201)


@router.get("/v1/studio/designs/{design_id}")
async def get_design(design_id: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: designs.full(db, u, designs.get_row(db, u, design_id)), design_id))


@router.patch("/v1/studio/designs/{design_id}")
async def rename_design(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: designs.rename(db, u, design_id, body), design_id))


@router.put("/v1/studio/designs/{design_id}/draft")
async def save_draft(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    if_match: Optional[str] = request.headers.get("if-match")
    return await _run(_signed_in(db, request, lambda u: designs.save_draft(db, u, design_id, body, if_match), design_id))


@router.get("/v1/studio/designs/{design_id}/versions/{number}")
async def version_document(design_id: str, number: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: designs.version_document(db, u, design_id, number), design_id))


@router.post("/v1/studio/designs/{design_id}/versions")
async def save_version(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: designs.save_version(db, u, design_id, body), design_id), status=201)


@router.post("/v1/studio/designs/{design_id}/price-preview")
async def price_preview(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)

    def work(u: auth.StudioUser):
        designs.get_row(db, u, design_id)
        return pricing.preview(products.crm_rows(db, u), body)

    return await _run(_signed_in(db, request, work, design_id))


@router.post("/v1/studio/designs/{design_id}/suggest-layout")
async def suggest_layout_route(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: suggest_layout.run(db, u, design_id, body), design_id))


@router.post("/v1/studio/designs/{design_id}/contact")
async def send_contact(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: contact.send(db, u, design_id, body), design_id))


@router.get("/v1/studio/designs/{design_id}/quotation")
async def quotation(design_id: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: quotations.link(db, u, design_id), design_id))


@router.post("/v1/studio/designs/{design_id}/sync-quotation")
async def sync_quotation(design_id: str, request: Request, db: Session = Depends(get_db)):
    body = await _body(request)
    return await _run(_signed_in(db, request, lambda u: quotations.send(db, u, design_id, body), design_id))


# ── AI room pictures (contract 3.10 G6): staff only, a guest token is 403 ──

async def _picture_form(request: Request):
    """``(payload, scene, mask)`` of the multipart body; the body cap already bounds it (gateway_body_cap)."""
    try:
        form = await request.form(max_files=2, max_fields=1, max_part_size=1024)
        raw, scene, mask = form.get("payload"), form.get("scene"), form.get("mask")
        payload = json.loads(raw) if isinstance(raw, str) else None
        files = [await f.read(PART_MAX_BYTES + 1) if hasattr(f, "read") else None for f in (scene, mask)]
    except Exception:  # noqa: BLE001 - an unreadable form is the 422 of the missing parts
        return None, None, None
    return payload, files[0], files[1]


@router.post("/v1/studio/designs/{design_id}/renders")
async def start_picture(design_id: str, request: Request, db: Session = Depends(get_db)):
    # Sign-in first: nobody without a staff token gets a 10 MB form parsed.
    refused = await _run(_signed_in(db, request, lambda u: db.rollback()))  # no transaction held during the upload
    if refused.status_code != 200:
        return refused
    payload, scene, mask = await _picture_form(request)
    return await _run(_signed_in(db, request, lambda u: renders.start(db, u, design_id, payload, scene, mask)), status=202)


@router.get("/v1/studio/designs/{design_id}/renders")
async def list_pictures(design_id: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: renders.list_(db, u, design_id)))


@router.get("/v1/studio/designs/{design_id}/renders/{job_id}")
async def get_picture(design_id: str, job_id: str, request: Request, db: Session = Depends(get_db)):
    return await _run(_signed_in(db, request, lambda u: renders.read(db, u, design_id, job_id)))


# ── reads EDS needs in a shape, never the catch-all's bare [] ──────────────

@router.get("/v1/studio/mep/designs/{design_id}/versions")
async def mep_versions(design_id: str, request: Request, db: Session = Depends(get_db)):
    # MEP history is not offered: an empty page (lib/mep-versions.ts reads .items).
    return await _run(_signed_in(db, request, lambda u: EMPTY_MEP_VERSIONS, design_id))


def _not_found(u: auth.StudioUser):
    raise P3Error(404, "not_found", "Not available in this studio.")


@router.get("/v1/studio/designs/{design_id}/quotation/parity-report")
async def parity_report(design_id: str, request: Request, db: Session = Depends(get_db)):
    # 404 = "never synced" for EDS (lib/design-quotation-sync.ts): no parity report is offered.
    return await _run(_signed_in(db, request, _not_found, design_id))


@router.get("/v1/studio/floor-plans/{plan_id}")
async def floor_plan(plan_id: str, request: Request, db: Session = Depends(get_db)):
    # No floor plans in this studio (the lists are empty): a single one is 404, never [].
    return await _run(_signed_in(db, request, _not_found))


# ── everything else under a routed EDS prefix ───────────────────────────────

@router.api_route("/v1/studio/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def not_offered(rest: str, request: Request, db: Session = Depends(get_db)):
    def work(u: auth.StudioUser):
        if request.method == "GET":
            return []
        raise P3Error(404, "not_found", "Not available in this studio.")

    return await _run(_signed_in(db, request, work))
