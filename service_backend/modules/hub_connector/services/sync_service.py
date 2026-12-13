"""Pull the CRM connector feed into this tenant's facts (AC-17).

One run: ``/locations`` + ``/brands`` (catalogues for the policy pickers),
``/products``, then ``/availability`` for every known code in chunks of 200.
Afterwards every hub customer whose view changed gets one webhook.

Full vs incremental (lane HUB-SYNC-INCREMENTAL, crew card answers 30 Nov):
- FULL = every ``/products`` page; products the feed no longer lists are
  removed (hubs are told to drop them). Runs on the first run, when the feed
  address/company/key changed, when the last full pull is 24 h old, and on
  every manual Sync now / Run now.
- INCREMENTAL (the beat) = ``/products?updated_since=<watermark>``: only
  changed products are upserted, nothing is removed. Availability still covers
  every known code (stock moves without a product edit). The watermark is the
  CRM's own max ``updated_at`` minus a 5 minute overlap, so the SS clock never
  matters. A CRM that ignores ``updated_since`` answers with everything:
  still correct.

A run claims the tenant BEFORE any CRM call (``running_since``): a second
Sync now gets 409 "A sync is already running." and the beat skips the tenant.
A claim older than 15 minutes is stale (the client deadline is 10).

One bad row never fails the run: it is skipped and counted. A feed error
(401/403/429/unreachable) stops the run with a plain reason on the sync state
and changes nothing - the next tick tries again. Everything is written in ONE
transaction under the tenant lock.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.tenant import Tenant
from app.repositories.connection_repository import ConnectionRepository
from app.repositories.module_repository import ModuleRepository
from app.secrets import decrypt_secret

from .. import crm_feed
from ..models import MODEL_URL_MAX, HcBrand, HcItem, HcLocation, HcSyncState
from . import delivery_service
from .hub_service import HubError

logger = logging.getLogger(__name__)

MODULE_NAME = "hub_connector"
MAX_QTY = Decimal("1e12")
MAX_PRICE = Decimal("1e14")  # Numeric(18, 4)

# Owner 30 Nov: "i think 10 minutes is fine now" / "just make it configurable".
DEFAULT_INTERVAL_MINUTES = 10
MIN_INTERVAL_MINUTES = 1
MAX_INTERVAL_MINUTES = 1440
WATERMARK_OVERLAP = timedelta(minutes=5)
FULL_PULL_EVERY = timedelta(hours=24)
CLAIM_STALE_AFTER = timedelta(minutes=15)


def _text(value: Any, limit: int) -> Optional[str]:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    clean = str(value).strip()
    return clean[:limit] if clean else None


def _qty(value: Any) -> float:
    if value is None or isinstance(value, bool):
        return 0.0
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return 0.0
    if not number.is_finite() or abs(number) >= MAX_QTY:
        return 0.0
    return float(number)


def _price(value: Any) -> Optional[Decimal]:
    """``list_price`` is a string; zero / unknown = null (contract)."""
    if value is None or isinstance(value, bool) or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite() or number <= 0 or number >= MAX_PRICE:
        return None
    return number.quantize(Decimal("0.0001"))


def _availability(row: Optional[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
    if not row:
        return [], [], None
    locations = []
    for loc in row.get("locations") or []:
        code = _text(loc.get("code"), 64) if isinstance(loc, dict) else None
        if code:
            locations.append({"code": code, "available": _qty(loc.get("available_qty"))})
    incoming = []
    for line in row.get("incoming_lines") or []:
        if not isinstance(line, dict):
            continue
        allocations = []
        for alloc in line.get("locations") or []:
            code = _text(alloc.get("code"), 64) if isinstance(alloc, dict) else None
            if code:
                allocations.append({"code": code, "qty": _qty(alloc.get("qty"))})
        incoming.append({"eta": _text(line.get("eta"), 40), "qty": _qty(line.get("qty")), "locations": allocations})
    return locations, incoming, _text(row.get("as_of"), 40)


def _https_url(value: Any) -> Optional[str]:
    """An absolute https link a hub may load, or None (never truncated: a cut
    URL is a broken one)."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.lower().startswith("https://") or len(text) > MODEL_URL_MAX or not text.isprintable() or " " in text:
        return None
    return text


def apply_product(row: HcItem, raw: Dict[str, Any]) -> None:
    """Copy one CRM /products row onto the stored item (the ONE mapping, used
    by the sync run and by a ``model.ready`` re-read)."""
    row.name = _text(raw.get("name"), 300) or row.code
    row.brand_code = _text(raw.get("brand_code"), 64)
    row.brand_name = _text(raw.get("brand_name"), 200)
    row.price = _price(raw.get("list_price"))
    row.currency = _text(raw.get("currency"), 8)
    row.model_url = _https_url(raw.get("model_url"))


def feed_config(db: Session, tenant_id: str) -> Optional[crm_feed.FeedConfig]:
    """The tenant's own CRM feed connection (never the platform's)."""
    conn = ConnectionRepository(db).get_by_type(tenant_id, crm_feed.CONNECTION_TYPE)
    if conn is None or conn.provider != crm_feed.PROVIDER_KEY:
        return None
    try:
        credentials = decrypt_secret(conn.credentials_json) or {}
    except Exception:  # noqa: BLE001 - undecryptable = not configured
        raise crm_feed.FeedError("The stored CRM key can no longer be read. Enter it again.") from None
    return crm_feed.config_from(conn.config_json or {}, credentials)


def _state(db: Session, tenant_id: str) -> HcSyncState:
    row = db.get(HcSyncState, tenant_id)
    if row is None:
        row = HcSyncState(tenant_id=tenant_id, products=0, queued=0)
        db.add(row)
    return row


def _upsert_catalog(db: Session, model, tenant_id: str, rows: List[Dict[str, Any]], extra=None) -> None:
    existing = {r.code: r for r in db.query(model).filter(model.tenant_id == tenant_id).all()}
    seen = set()
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        code = _text(raw.get("code"), 64)
        if not code or code in seen:
            continue
        seen.add(code)
        row = existing.get(code)
        if row is None:
            row = model(tenant_id=tenant_id, code=code)
            db.add(row)
        row.name = _text(raw.get("name"), 300) or code
        if extra:
            extra(row, raw)
    for code, row in existing.items():
        if code not in seen:
            db.delete(row)


def interval_minutes(state: Optional[HcSyncState]) -> int:
    value = state.interval_minutes if state is not None else None
    return value if isinstance(value, int) and value > 0 else DEFAULT_INTERVAL_MINUTES


def set_interval(db: Session, tenant_id: str, minutes: Any) -> HcSyncState:
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not (
        MIN_INTERVAL_MINUTES <= minutes <= MAX_INTERVAL_MINUTES
    ):
        raise HubError(
            422,
            "invalid_interval",
            f"Enter a number of minutes from {MIN_INTERVAL_MINUTES} to {MAX_INTERVAL_MINUTES}.",
        )
    state = _ensure_state(db, tenant_id)
    state.interval_minutes = minutes
    db.commit()
    db.refresh(state)
    return state


def _ensure_state(db: Session, tenant_id: str) -> HcSyncState:
    """The tenant's state row, created (and committed) when missing. Two
    concurrent first runs both trying to insert: the loser re-reads."""
    row = db.get(HcSyncState, tenant_id)
    if row is not None:
        return row
    try:
        db.add(HcSyncState(tenant_id=tenant_id, products=0, queued=0))
        db.commit()
    except IntegrityError:
        db.rollback()
    return db.get(HcSyncState, tenant_id)


def _claim(db: Session, tenant_id: str) -> Optional[datetime]:
    """Atomic compare-and-set on ``running_since``. Returns the claim stamp
    this run owns (None = another run holds it). Only the owner of that exact
    stamp may clear it, so a run that outlived a stale takeover never frees
    the newer run's claim."""
    _ensure_state(db, tenant_id)
    now = datetime.now(timezone.utc)
    claimed = (
        db.query(HcSyncState)
        .filter(
            HcSyncState.tenant_id == tenant_id,
            or_(HcSyncState.running_since.is_(None), HcSyncState.running_since < now - CLAIM_STALE_AFTER),
        )
        .update({HcSyncState.running_since: now}, synchronize_session=False)
    )
    db.commit()
    return now if claimed == 1 else None


def _owned(claim: datetime):
    return HcSyncState.running_since == claim


def _release(db: Session, tenant_id: str, claim: datetime) -> None:
    db.rollback()
    db.query(HcSyncState).filter(HcSyncState.tenant_id == tenant_id, _owned(claim)).update(
        {HcSyncState.running_since: None}, synchronize_session=False
    )
    db.commit()


def is_running(state: Optional[HcSyncState]) -> bool:
    since = state.running_since if state is not None else None
    return since is not None and since >= datetime.now(timezone.utc) - CLAIM_STALE_AFTER


def _fingerprint(cfg: Optional[crm_feed.FeedConfig]) -> Optional[str]:
    """Keyed HMAC of address + company + key: only "did the feed change?",
    never a hash a leaked DB could test key guesses against."""
    if cfg is None:
        return None
    raw = "\n".join((cfg.base_url.rstrip("/").lower(), cfg.company, cfg.api_key))
    pepper = hashlib.sha256(f"hub_connector.feed_fingerprint:{settings.jwt_secret}".encode("utf-8")).digest()
    return hmac.new(pepper, raw.encode("utf-8"), hashlib.sha256).hexdigest()


def _needs_full(state: HcSyncState, fingerprint: Optional[str], now: datetime) -> bool:
    if state.watermark is None or state.last_full_at is None:
        return True
    if state.last_full_at < now - FULL_PULL_EVERY:
        return True
    return fingerprint is not None and state.feed_fingerprint != fingerprint


def _crm_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None  # no offset = unknown clock; never guess
    return parsed.astimezone(timezone.utc)


def _since_param(watermark: datetime) -> str:
    return watermark.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def sync_tenant(
    db: Session, tenant_id: str, *, client: Optional[crm_feed.FeedClient] = None, full: bool = False
) -> HcSyncState:
    """One run (``full=True`` for a person's Sync now / Run now). Raises
    ``HubError`` 409 when no feed is configured or a run is already going."""
    try:
        cfg = feed_config(db, tenant_id)
    except crm_feed.FeedError as exc:
        return _record_failure(db, tenant_id, exc.message)
    if cfg is None and client is None:
        raise HubError(409, "no_feed", "Connect the CRM stock feed in Settings, Integrations first.")
    claim = _claim(db, tenant_id)
    if claim is None:
        raise HubError(409, "sync_running", "A sync is already running.")
    try:
        return _run(db, tenant_id, client or crm_feed.FeedClient(cfg), _fingerprint(cfg), full, claim)
    except BaseException:
        _release(db, tenant_id, claim)
        raise


def _run(
    db: Session,
    tenant_id: str,
    feed: crm_feed.FeedClient,
    fingerprint: Optional[str],
    force_full: bool,
    claim: datetime,
) -> HcSyncState:
    started = datetime.now(timezone.utc)
    state = db.get(HcSyncState, tenant_id)
    full = force_full or _needs_full(state, fingerprint, started)
    since = None if full else _since_param(state.watermark)
    existing = {r.code: r for r in db.query(HcItem).filter(HcItem.tenant_id == tenant_id).all()}
    try:
        locations = feed.locations()
        brands = feed.brands()
        products = feed.products(updated_since=since)
        listed = list(dict.fromkeys(c for c in (_text(p.get("code"), 64) for p in products if isinstance(p, dict)) if c))
        codes = listed if full else list(dict.fromkeys(list(existing) + listed))
        availability = feed.availability(codes) if codes else {}
    except crm_feed.FeedError as exc:
        return _record_failure(db, tenant_id, exc.message, started=started, claim=claim)

    # An empty list where there was data is far more likely a wrong company code
    # or a CRM misconfiguration than a real "everything is gone": refuse it, so
    # hubs never see all stock vanish. (Starting from nothing, empty is fine.)
    # An incremental run listing no products is normal (nothing changed).
    had_locations = db.query(HcLocation.id).filter(HcLocation.tenant_id == tenant_id).first() is not None
    if (full and existing and not listed) or (had_locations and not locations):
        return _record_failure(
            db, tenant_id, "The CRM listed no products or no locations; nothing was changed.", started=started, claim=claim
        )

    delivery_service.tenant_lock(db, tenant_id)
    _upsert_catalog(db, HcLocation, tenant_id, locations, extra=lambda row, raw: setattr(row, "sellable", raw.get("sellable") is not False))
    _upsert_catalog(db, HcBrand, tenant_id, brands)

    seen = set()
    newest: Optional[datetime] = None
    for raw in products:
        if not isinstance(raw, dict):
            continue
        code = _text(raw.get("code"), 64)
        if not code or code in seen:
            continue
        seen.add(code)
        stamp = _crm_time(raw.get("updated_at"))
        if stamp is not None and stamp > started + WATERMARK_OVERLAP:
            stamp = None  # a future CRM time would stall every later incremental run
        if stamp is not None and (newest is None or stamp > newest):
            newest = stamp
        row = existing.get(code)
        if row is None:
            row = HcItem(tenant_id=tenant_id, code=code)
            db.add(row)
            existing[code] = row
        apply_product(row, raw)
    removed = [code for code in existing if code not in seen] if full else []
    for code in removed:
        db.delete(existing.pop(code))
    for code, row in existing.items():
        facts = _availability(availability.get(code))
        if code in seen or (row.locations_json, row.incoming_json, row.as_of) != facts:
            row.locations_json, row.incoming_json, row.as_of = facts
            row.updated_at = started  # untouched rows cost no UPDATE
    db.flush()
    delivery_ids = delivery_service.queue_item_changes(db, tenant_id, list(existing), removed_codes=removed)
    state = _state(db, tenant_id)
    candidate = newest - WATERMARK_OVERLAP if newest is not None else None
    if full:
        state.watermark = candidate
        state.last_full_at = started
        state.feed_fingerprint = fingerprint
    elif candidate is not None and (state.watermark is None or candidate > state.watermark):
        state.watermark = candidate  # never moves back (a CRM ignoring updated_since)
    state.last_run_at = started
    state.last_success_at = datetime.now(timezone.utc)
    state.last_error = None
    state.products = len(existing)
    state.queued = len(delivery_ids)
    if state.running_since == claim:
        state.running_since = None
    db.commit()
    delivery_service.enqueue(delivery_ids)
    db.refresh(state)
    return state


def _record_failure(
    db: Session,
    tenant_id: str,
    message: str,
    *,
    started: Optional[datetime] = None,
    claim: Optional[datetime] = None,
) -> HcSyncState:
    db.rollback()
    state = _state(db, tenant_id)
    state.last_run_at = started or datetime.now(timezone.utc)
    state.last_error = message[:500]
    if claim is not None and state.running_since == claim:
        state.running_since = None  # only ever our own claim
    db.commit()
    db.refresh(state)
    return state


def get_state(db: Session, tenant_id: str) -> Optional[HcSyncState]:
    return db.get(HcSyncState, tenant_id)


def _due(state: Optional[HcSyncState], now: datetime) -> bool:
    if state is None or state.last_run_at is None:
        return True
    return state.last_run_at + timedelta(minutes=interval_minutes(state)) <= now


def run_due(db: Session) -> int:
    """Beat tick (every minute): one run per tenant with the module ACTIVE, a
    feed connection and its own interval passed since the last run. A tenant
    already running is skipped. One tenant's failure never stops the others."""
    from app.models.connection import Connection

    tenant_ids = [
        t for (t,) in db.query(Connection.tenant_id)
        .filter(Connection.provider == crm_feed.PROVIDER_KEY, Connection.is_active.is_(True))
        .distinct()
        .all()
    ]
    ran = 0
    now = datetime.now(timezone.utc)
    for tenant_id in tenant_ids:
        tenant = db.get(Tenant, tenant_id)
        if tenant is None or not tenant.signin_allowed or not ModuleRepository(db).is_active(tenant_id, MODULE_NAME):
            continue
        state = get_state(db, tenant_id)
        if not _due(state, now) or is_running(state):
            continue
        try:
            sync_tenant(db, tenant_id)
            ran += 1
        except HubError as exc:
            if exc.code != "sync_running":
                logger.warning("hub_connector sync skipped for tenant %s: %s", tenant_id, exc.code)
            db.rollback()
        except Exception:  # noqa: BLE001 - one tenant never stops the rest
            logger.exception("hub_connector sync failed for tenant %s", tenant_id)
            db.rollback()
    return ran
