"""The public planner's catalogue read (PLANNER-3D-PUBLIC-S1, contract 7.2).

The browser never calls the CRM and never sees its key: SS calls C1 server to server
with the tenant's OWN ``planner_catalogue`` connection (never the platform fall-back),
through the URL guard on every call (public https only, redirects not followed), 8 s
budget. Nothing is cached: each page request reads the live catalogue, so a newly
approved model shows on the next visit without a deploy.

Products: only PLACEABLE ones go to the page - an approved model (``model_url``) and all
three sizes - so the room never fills with grey boxes (slice 1 rule, contract v0.9). C1 has
no model filter yet, so SS reads up to ``MAX_PAGES`` pages of ``PAGE_SIZE`` and keeps the
placeable rows. Every row is rebuilt from a field whitelist: nothing else C1 might add
reaches the public page.

Sandbox only (``PLANNER3D_SAMPLE_CATALOGUE=true`` AND ``ENVIRONMENT=development``) with no connection: a small
sample catalogue with neutral sample models (``/planner3d-samples/*.glb`` on the frontend)
answers, so the sandbox page works. Never in any other environment.
"""
from __future__ import annotations

import json
import logging
import math
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Hashable, Iterator, List, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.database import release_read_transactions
from app.repositories.connection_repository import ConnectionRepository
from app.services.url_guard import GuardedTransport, UrlGuardError, assert_deliverable

logger = logging.getLogger(__name__)

PROVIDER_KEY = "planner_catalogue"
CONNECTION_TYPE = "catalogue"
PRODUCTS_PATH = "/api/v1/external/planner/products"
CATEGORIES_PATH = "/api/v1/external/planner/categories"
QUOTATIONS_PATH = "/api/v1/external/planner/quotations"
# ONE wall-clock budget for everything a public request asks of the CRM (all pages
# together), not a per-read timeout: a CRM that trickles bytes is cut off at the budget.
TIMEOUT_SECONDS = 8.0
# At most this many CRM reads at once per tenant (per backend process); one more answers
# 503 at once, so a slow CRM cannot hold the shared worker threads.
MAX_CONCURRENT_PER_TENANT = 4
# At most this many requests per tenant, over all its companies, wait for a read another request
# has started (``_shared_read``); one more answers 503 at once, for the same reason.
MAX_WAITING_PER_TENANT = 12
PAGE_SIZE = 200
MAX_PAGES = 3
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

# Test seam: None = a guarded real transport; tests set an ``httpx.MockTransport``.
TRANSPORT: Optional[httpx.BaseTransport] = None


class CatalogueUnavailable(Exception):
    """No connection, or the CRM did not answer usefully. The router answers 503."""


_slots_lock = threading.Lock()
_slots: Dict[str, threading.BoundedSemaphore] = {}


@contextmanager
def _tenant_slot(tenant_id: str) -> Iterator[None]:
    with _slots_lock:
        slot = _slots.setdefault(tenant_id, threading.BoundedSemaphore(MAX_CONCURRENT_PER_TENANT))
    if not slot.acquire(blocking=False):
        raise CatalogueUnavailable("busy")
    try:
        yield
    finally:
        slot.release()


_reads_lock = threading.Lock()
_reads: Dict[Hashable, Future] = {}
_waiting: Dict[str, int] = {}


def _shared_read(tenant_id: str, key: Hashable, read: Callable[[], List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """``read()``, or the answer of the tenant's equal read already under way in this process:
    opening the designer asks for the same list many times at once. Nothing is kept after the read
    has ended, so the next request asks the CRM again. A failure is everyone's failure."""
    key = (tenant_id, key)
    mine: Future = Future()
    with _reads_lock:
        shared = _reads.setdefault(key, mine)
        if shared is not mine:
            if _waiting.get(tenant_id, 0) >= MAX_WAITING_PER_TENANT:
                raise CatalogueUnavailable("busy")
            _waiting[tenant_id] = _waiting.get(tenant_id, 0) + 1
    if shared is not mine:
        try:
            release_read_transactions()
            rows = shared.result(TIMEOUT_SECONDS)
        except FutureTimeout:
            raise CatalogueUnavailable("over budget") from None
        finally:
            with _reads_lock:
                _waiting[tenant_id] -= 1
                if not _waiting[tenant_id]:
                    del _waiting[tenant_id]
        if rows is None:
            raise CatalogueUnavailable("shared read failed")
        return [dict(row) for row in rows]
    rows = None
    try:
        rows = read()
    finally:
        with _reads_lock:
            del _reads[key]
        mine.set_result(rows)  # None = it failed; the reader itself raises the cause
    return [dict(row) for row in rows]


def _no_constants(name: str) -> Any:
    """``NaN`` / ``Infinity`` in the CRM's JSON read as ``null``: that row is dropped, not the list."""
    return None


# ── source ──────────────────────────────────────────────────────────────────

class _Source:
    # What tells two sources apart: equal identity = the same CRM, asked with the same key.
    identity: Hashable = "sample"

    def products_page(self, company: str, offset: int) -> Dict[str, Any]:
        raise NotImplementedError

    def categories(self, company: str) -> Dict[str, Any]:
        raise NotImplementedError


class _CrmSource(_Source):
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.identity = (self.base_url, api_key)
        self.deadline = time.monotonic() + TIMEOUT_SECONDS

    def _get(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        status, body = self._call("GET", path, params=params)
        if status != 200:
            raise CatalogueUnavailable(f"status {status}")
        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise CatalogueUnavailable("unexpected shape")
        return body

    def _call(self, method: str, path: str, **sent: Any) -> Tuple[int, Any]:
        """One guarded CRM call: the status and the JSON body (None on a refusal that is not JSON)."""
        url = f"{self.base_url}{path}"
        try:
            assert_deliverable(url, subject="Catalogue base URL")
        except UrlGuardError:
            raise CatalogueUnavailable("blocked target") from None
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CatalogueUnavailable("over budget")
        guarded = None
        if TRANSPORT is None:
            guarded = GuardedTransport(subject="Catalogue base URL", budget=remaining)
        transport = TRANSPORT if TRANSPORT is not None else guarded
        # The budget is total: when it runs out, every socket is shut, so a read that
        # trickles one byte at a time fails at once instead of resetting a read timeout.
        stopper = threading.Timer(remaining, guarded.abort_connections) if guarded is not None else None
        release_read_transactions()
        try:
            if stopper is not None:
                stopper.daemon = True
                stopper.start()
            with httpx.Client(transport=transport, timeout=remaining, follow_redirects=False) as client:
                with client.stream(
                    method, url, headers={"X-API-Key": self.api_key, "Accept": "application/json"}, **sent
                ) as resp:
                    status = resp.status_code
                    chunks: List[bytes] = []
                    size = 0
                    for chunk in resp.iter_bytes():
                        size += len(chunk)
                        if size > MAX_RESPONSE_BYTES:
                            raise CatalogueUnavailable("response too large")
                        if time.monotonic() > self.deadline:
                            raise CatalogueUnavailable("over budget")
                        chunks.append(chunk)
        except (httpx.HTTPError, UrlGuardError, OSError):
            raise CatalogueUnavailable("transport") from None
        finally:
            if stopper is not None:
                stopper.cancel()
        try:
            body = json.loads(b"".join(chunks), parse_constant=_no_constants)
        except ValueError:
            if status != 200:
                return status, None
            raise CatalogueUnavailable("not json") from None
        return status, body

    def products_page(self, company: str, offset: int) -> Dict[str, Any]:
        return self._get(PRODUCTS_PATH, {"company": company, "limit": PAGE_SIZE, "offset": offset})

    def categories(self, company: str) -> Dict[str, Any]:
        return self._get(CATEGORIES_PATH, {"company": company})


def _sample(code, name, cat, cat_name, length, width, height, file, **extra) -> Dict[str, Any]:
    row = {
        "code": code,
        "name": name,
        "category_code": cat,
        "category_name": cat_name,
        "length_mm": length,
        "width_mm": width,
        "height_mm": height,
        "thumbnail_url": None,
        "model_url": f"/planner3d-samples/{file}",
        "front_side": None,
        "mounting_height_mm": None,
        "facing_deg": 0,
        "list_price": None,
        "currency": None,
    }
    row.update(extra)
    return row


# Mirrors ``service_frontend/services/planner-public-service.mock.ts``. Neutral sample
# models built by ``scripts/planner3d/make_sample_models.py``; one row has no model and
# one has no height, to prove both are never offered.
SAMPLE_PRODUCTS: List[Dict[str, Any]] = [
    _sample("SMP-WC-01", "Sample floor toilet", "toilets", "Toilets", 680, 380, 780, "sample-toilet.glb",
            front_side="width", list_price="890.00", currency="MYR"),
    _sample("SMP-VAN-80", "Sample basin cabinet 800", "basins", "Basin cabinets", 800, 460, 850,
            "sample-vanity-800.glb", list_price="1450.00", currency="MYR"),
    _sample("SMP-VAN-60", "Sample basin cabinet 600", "basins", "Basin cabinets", 600, 460, 850,
            "sample-vanity-600.glb", list_price="1190.00", currency="MYR"),
    _sample("SMP-MIR-01", "Sample mirror cabinet", "mirrors", "Mirrors", 600, 140, 700, "sample-mirror.glb",
            mounting_height_mm=1150, list_price="520.00", currency="MYR"),
    _sample("SMP-SHW-01", "Sample shower tray", "showers", "Showers", 900, 900, 60, "sample-shower-tray.glb",
            list_price="640.00", currency="MYR"),
    _sample("SMP-BTH-01", "Sample bathtub", "bathtubs", "Bathtubs", 1700, 750, 580, "sample-bathtub.glb",
            list_price="2390.00", currency="MYR"),
    _sample("SMP-TAL-01", "Sample tall cabinet", "storage", "Storage", 400, 350, 1800, "sample-tall-cabinet.glb"),
    _sample("SMP-TAP-01", "Sample basin tap (no model)", "taps", "Taps", 150, 50, 180, "unused.glb",
            model_url=None, list_price="210.00", currency="MYR"),
    _sample("SMP-RAIL-01", "Sample towel rail (no height)", "storage", "Storage", 600, 100, None, "unused.glb"),
]
SAMPLE_CATEGORIES: List[Dict[str, Any]] = [
    {"code": c, "name": n, "parent_code": None, "display_order": i}
    for i, (c, n) in enumerate(
        [("toilets", "Toilets"), ("basins", "Basin cabinets"), ("mirrors", "Mirrors"), ("showers", "Showers"),
         ("bathtubs", "Bathtubs"), ("storage", "Storage"), ("taps", "Taps")]
    )
]


class _SampleSource(_Source):
    def products_page(self, company: str, offset: int) -> Dict[str, Any]:
        page = SAMPLE_PRODUCTS[offset: offset + PAGE_SIZE]
        return {"data": page, "total": len(SAMPLE_PRODUCTS), "limit": PAGE_SIZE, "offset": offset}

    def categories(self, company: str) -> Dict[str, Any]:
        return {"data": list(SAMPLE_CATEGORIES)}


# The frontend serves these files at ``/planner3d-samples/``; the studio adapter reads them here.
SAMPLE_MODEL_DIR = Path(__file__).resolve().parents[4] / "service_frontend" / "public" / "planner3d-samples"
_SAMPLE_MODEL_URLS = {row["model_url"] for row in SAMPLE_PRODUCTS if row["model_url"]}


def _sandbox() -> bool:
    # Sandbox only: an explicit opt-in AND a development environment, never the default alone.
    return bool(settings.planner3d_sample_catalogue and settings.environment == "development")


def sample_model_bytes(model_url: str) -> Optional[bytes]:
    """Sandbox only: the file of a model the sample catalogue lists, else None. The name comes
    from ``SAMPLE_PRODUCTS``, never from the caller, so no other path is ever read."""
    if not _sandbox() or model_url not in _SAMPLE_MODEL_URLS:
        return None
    try:
        return (SAMPLE_MODEL_DIR / model_url.rsplit("/", 1)[1]).read_bytes()
    except OSError:
        return None


def _source(db: Session, tenant_id: str) -> _Source:
    # Tenant's own connection only - the platform fall-back would show one tenant's
    # catalogue on another tenant's planner (contract 7.2, 9).
    conn = ConnectionRepository(db).get_by_type(tenant_id, CONNECTION_TYPE)
    if conn is not None and conn.provider == PROVIDER_KEY:
        from app.secrets import decrypt_secret

        try:
            creds = decrypt_secret(conn.credentials_json) if conn.credentials_json else {}
        except Exception:  # noqa: BLE001 - an undecryptable key is "unavailable", never a 500
            creds = {}
        base_url = str((conn.config_json or {}).get("baseUrl") or "").strip()
        api_key = str((creds or {}).get("apiKey") or "").strip()
        if not base_url or not api_key:
            raise CatalogueUnavailable("incomplete connection")
        # The key travels in a header: https only (the URL guard refuses anything else too).
        if not base_url.lower().startswith("https://"):
            raise CatalogueUnavailable("not https")
        return _CrmSource(base_url, api_key)
    if _sandbox():
        return _SampleSource()
    raise CatalogueUnavailable("no connection")


# ── public rows ─────────────────────────────────────────────────────────────

def _text(value: Any, limit: int) -> Optional[str]:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] if value else None


def _mm(value: Any) -> Optional[int]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    number = int(round(value))
    return number if 0 < number <= 20000 else None


def _link(value: Any, *, allow_relative: bool) -> Optional[str]:
    """A link the page may load: absolute https, or (sample only) a same-origin path."""
    text = _text(value, 2048)
    if text is None:
        return None
    if text.lower().startswith("https://"):
        return text
    if allow_relative and text.startswith("/planner3d-samples/"):
        return text
    return None


def _price(value: Any) -> Optional[str]:
    text = _text(value, 32)
    if text is None:
        return None
    try:
        amount = float(text)
    except ValueError:
        return None
    return f"{amount:.2f}" if amount > 0 else None


def public_product(row: Any, *, allow_relative: bool = False) -> Optional[Dict[str, Any]]:
    """The whitelisted public row, or ``None`` when the product cannot be placed."""
    if not isinstance(row, dict):
        return None
    code = _text(row.get("code"), 100)
    name = _text(row.get("name"), 300)
    model_url = _link(row.get("model_url"), allow_relative=allow_relative)
    sizes = [_mm(row.get(k)) for k in ("length_mm", "width_mm", "height_mm")]
    if not code or not name or not model_url or any(s is None for s in sizes):
        return None
    front = row.get("front_side")
    facing = row.get("facing_deg")
    mount = _mm(row.get("mounting_height_mm"))
    price = _price(row.get("list_price"))
    return {
        "code": code,
        "name": name,
        "category_code": _text(row.get("category_code"), 100) or "",
        "category_name": _text(row.get("category_name"), 200) or "",
        "length_mm": sizes[0],
        "width_mm": sizes[1],
        "height_mm": sizes[2],
        "thumbnail_url": _link(row.get("thumbnail_url"), allow_relative=False),
        "model_url": model_url,
        "front_side": front if front in ("length", "width") else None,
        "mounting_height_mm": mount if mount is not None and mount <= 3000 else None,
        "facing_deg": facing if facing in (0, 90, 180, 270) else None,
        "list_price": price,
        "currency": (_text(row.get("currency"), 8) if price else None),
    }


def products(db: Session, tenant_id: str, company: str) -> Dict[str, Any]:
    source = _source(db, tenant_id)

    def read() -> List[Dict[str, Any]]:
        with _tenant_slot(tenant_id):
            return placeable_rows(source, company)

    rows = _shared_read(tenant_id, (company, source.identity), read)
    return {"data": rows, "total": len(rows), "limit": len(rows), "offset": 0}


def send_quotation(db: Session, tenant_id: str, payload: Dict[str, Any]) -> Tuple[int, Any]:
    """The studio's Send to lead quotation, over the same connection, guard, budget and per-tenant cap as the
    catalogue reads. The CRM's status and body; a CRM that cannot be asked is ``CatalogueUnavailable``."""
    source = _source(db, tenant_id)
    if not isinstance(source, _CrmSource):
        raise CatalogueUnavailable("sample catalogue")
    with _tenant_slot(tenant_id):
        return source._call("POST", QUOTATIONS_PATH, json=payload)


def crm_source(base_url: str, api_key: str) -> _Source:
    """The CRM source for a connection Test (``catalogue_provider``)."""
    return _CrmSource(base_url, api_key)


def placeable_rows(source: _Source, company: str) -> List[Dict[str, Any]]:
    sample = isinstance(source, _SampleSource)
    rows: List[Dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        body = source.products_page(company, offset)
        page = body.get("data") or []
        for raw in page:
            row = public_product(raw, allow_relative=sample)
            if row is not None:
                rows.append(row)
        offset += len(page)
        total = body.get("total")
        if not page or len(page) < PAGE_SIZE or (isinstance(total, int) and offset >= total):
            break
    return rows


def categories(db: Session, tenant_id: str, company: str) -> Dict[str, Any]:
    source = _source(db, tenant_id)
    with _tenant_slot(tenant_id):
        body = source.categories(company)
    out: List[Dict[str, Any]] = []
    for raw in body.get("data") or []:
        if not isinstance(raw, dict):
            continue
        code = _text(raw.get("code"), 100)
        name = _text(raw.get("name"), 200)
        if not code or not name:
            continue
        order = raw.get("display_order")
        out.append({
            "code": code,
            "name": name,
            "parent_code": _text(raw.get("parent_code"), 100),
            "display_order": order if isinstance(order, int) and not isinstance(order, bool) else None,
        })
    return {"data": out}
