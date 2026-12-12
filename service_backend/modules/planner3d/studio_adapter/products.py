"""Studio products: the company's placeable CRM planner products in the EDS shapes (plan D4, D5).

Rows come from ``catalogue_service.products`` (the public planner's read path: tenant's own
``planner_catalogue`` connection, URL guard, placeable rows only). ``id`` = the CRM product code.
Model bytes are read server side from the row's ``model_url`` (https, URL guard, no redirects,
30 MB cap, glTF magic), so the browser never sees the storage link.
"""
from __future__ import annotations

import math
import threading
import time
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.orm import Session

from app.database import release_read_transactions
from app.services.url_guard import GuardedTransport, UrlGuardError, assert_deliverable

from ..services import catalogue_service
from ..services.catalogue_service import CatalogueUnavailable
from ..services.errors import P3Error
from .auth import StudioUser

MODEL_TIMEOUT_SECONDS = 15.0
MODEL_MAX_BYTES = 30 * 1024 * 1024
GLB_MAGIC = b"glTF"
GLB_TYPE = "model/gltf-binary"
PRODUCT_COLOUR = "#f2f2f2"
UNAVAILABLE = "The product catalogue is not available right now. Try again in a minute."

# Test seam: None = a guarded real transport.
TRANSPORT: Optional[httpx.BaseTransport] = None


def crm_rows(db: Session, user: StudioUser) -> List[Dict[str, Any]]:
    """Placeable public rows of the user's company, or 503."""
    try:
        return catalogue_service.products(db, user.tenant_id, user.company_code)["data"]
    except CatalogueUnavailable:
        raise P3Error(503, "service_unavailable", UNAVAILABLE) from None


def price_number(row: Dict[str, Any]) -> float:
    try:
        value = float(row.get("list_price") or 0)
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) and value > 0 else 0.0


def money(value: float) -> str:
    return f"{value:.2f}"


def eds_product(row: Dict[str, Any]) -> Dict[str, Any]:
    """EDS ``Product`` (lib/mock/seed.ts) + ``sorentoModel``. Width runs along the wall: the
    CRM's front side says which of length / width that is."""
    length, width, height = row["length_mm"], row["width_mm"], row["height_mm"]
    along, out = (width, length) if row.get("front_side") == "width" else (length, width)
    return {
        "id": row["code"], "code": row["code"], "name": row["name"], "category": "plumbing", "unit": "pcs",
        "sellPrice": price_number(row), "color": PRODUCT_COLOUR, "width": along, "depth": out, "height": height,
        "sorentoModel": {"mountMm": row.get("mounting_height_mm") or 0, "facingDeg": row.get("facing_deg") or 0},
    }


def mep_product(row: Dict[str, Any], sort_order: int) -> Dict[str, Any]:
    return {
        "product_id": row["code"], "sku": row["code"], "name": row["name"], "unit_price": money(price_number(row)),
        "cost_price": None, "uom_code": None, "uom_name": None, "sort_order": sort_order,
    }


def search(rows: List[Dict[str, Any]], q: Any, limit: int) -> List[Dict[str, Any]]:
    needle = q.strip().lower() if isinstance(q, str) else ""
    hits = [r for r in rows if not needle or needle in r["code"].lower() or needle in r["name"].lower()]
    return hits[:limit]


def model_bytes(db: Session, user: StudioUser, code: str) -> bytes:
    row = next((r for r in crm_rows(db, user) if r["code"] == code), None)
    if row is None:
        raise P3Error(404, "not_found", "No 3D model for this product.")
    if row["model_url"].startswith("/planner3d-samples/"):
        return _sample(row["model_url"])
    return _fetch(row["model_url"])


def _sample(url: str) -> bytes:
    """Development sandbox only: the sample catalogue's model, read from the repo."""
    data = catalogue_service.sample_model_bytes(url)
    if data is None or not data.startswith(GLB_MAGIC):
        raise P3Error(503, "service_unavailable", "The 3D model is not available right now.")
    return data


def _fetch(url: str) -> bytes:
    bad = P3Error(503, "service_unavailable", "The 3D model is not available right now.")
    if not url.lower().startswith("https://"):
        raise bad
    try:
        assert_deliverable(url, subject="Model URL")
    except UrlGuardError:
        raise bad from None
    deadline = time.monotonic() + MODEL_TIMEOUT_SECONDS
    guarded = GuardedTransport(subject="Model URL", budget=MODEL_TIMEOUT_SECONDS) if TRANSPORT is None else None
    stopper = threading.Timer(MODEL_TIMEOUT_SECONDS, guarded.abort_connections) if guarded is not None else None
    release_read_transactions()
    chunks: List[bytes] = []
    try:
        if stopper is not None:
            stopper.daemon = True
            stopper.start()
        with httpx.Client(transport=TRANSPORT or guarded, timeout=MODEL_TIMEOUT_SECONDS, follow_redirects=False) as client:
            with client.stream("GET", url) as resp:
                if resp.status_code != 200:
                    raise bad
                size = 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MODEL_MAX_BYTES or time.monotonic() > deadline:
                        raise bad
                    chunks.append(chunk)
    except (httpx.HTTPError, UrlGuardError, OSError):
        raise bad from None
    finally:
        if stopper is not None:
            stopper.cancel()
    data = b"".join(chunks)
    if not data.startswith(GLB_MAGIC):
        raise bad
    return data


def category_rows(db: Session, user: StudioUser) -> List[Dict[str, Any]]:
    """The company's catalogue categories (``code``, ``name``, ``display_order``), or 503."""
    try:
        return catalogue_service.categories(db, user.tenant_id, user.company_code)["data"]
    except CatalogueUnavailable:
        raise P3Error(503, "service_unavailable", UNAVAILABLE) from None


def catalog(db: Session, user: StudioUser) -> Dict[str, Any]:
    cats = category_rows(db, user)
    return {"folders": [{"id": c["code"], "label": c["name"], "tier": "public"} for c in cats], "items": []}
