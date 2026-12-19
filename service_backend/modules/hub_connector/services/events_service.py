"""Events E2 - pass CRM events to hubs (connector v1, Shared Service half).

  S1  CRM -> SS  ``POST /crm/v1/signals``: check ``X-Connector-Signature``
                 against the CRM install's signing secret, dedupe on the
                 signal id, re-read the event from the CRM (R1, content is a
                 pull) and queue it to every hub of every tenant whose CRM
                 feed connection names that company and whose "Send events"
                 switch is on. The queue is the hub delivery ledger (signed,
                 retried, "Send again", listed on Scheduled Tasks).
  S1b CRM -> SS  ``POST /crm/v1/signals`` type ``model.ready`` (data: company,
                 codes): same signature + dedupe, re-read ``/products?codes=``
                 for those codes and queue the changed hub views.
  S2  CRM -> SS  ``GET /crm/v1/events/{company}/{code}/standing``: what the
                 hubs last pushed, aggregates only - never a bidder.
  H1  hub -> SS  ``PUT /api/v1/hub-connector/events/{code}/standing`` (hub key).
  H2  hub -> SS  ``POST /api/v1/hub-connector/events/{code}/wins`` (hub key):
                 each win stored (name + phone encrypted) and sent to the CRM
                 wins intake (R2), idempotent on order ref.

The company -> tenant map is the tenant's own CRM feed connection
(``company`` on Settings > Integrations); the CRM stores no tenant ids.

Every send sits behind a per-hub switch that is OFF by default. Nothing here
logs a body; a winner's name and phone exist in clear text only while the R2
request body is built.
"""
from __future__ import annotations

import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.auth_throttle import THROTTLE_SCOPE_HUB_API
from app.models.connection import Connection
from app.models.tenant import Tenant
from app.repositories.module_repository import ModuleRepository
from app.secrets import decrypt_secret, encrypt_secret
from app.services.throttle import ThrottleService

from .. import crm_feed, schemas
from ..models import (
    DELIVERY_FAILED,
    DELIVERY_PENDING,
    WIN_FAILED,
    WIN_HELD,
    WIN_PENDING,
    WIN_SENT,
    HcDelivery,
    HcEventSignal,
    HcEventStanding,
    HcEventWin,
    HcHub,
    HcItem,
)
from . import delivery_service, hub_service
from .hub_service import HubError

logger = logging.getLogger(__name__)

MODULE_NAME = "hub_connector"
EVENT_CHANGED = "event.changed"
MODEL_READY = "model.ready"
WINS_PER_CALL = 200  # R2 accepts 1..200
MAX_COMPANY_CONNECTIONS = 50  # candidate secrets per company, at most
WINNER_RETENTION_DAYS = 30  # name + phone wiped this long after a win is sent
WIN_RETRY_LADDER = [60, 300, 1800, 7200, 21600, 86400]
WIN_MAX_ATTEMPTS = len(WIN_RETRY_LADDER) + 1
SAFE_REASON = re.compile(r"[a-z][a-z_]{0,63}")  # a reason CODE, never free text

UNAUTHORIZED = HubError(401, "invalid_signature", "Invalid or missing signature.")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_z(dt: Optional[datetime]) -> Optional[str]:
    return None if dt is None else dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _enabled(db: Session, tenant_id: str) -> bool:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None or not tenant.signin_allowed:
        return False
    return ModuleRepository(db).is_active(tenant_id, MODULE_NAME)


def event_code(value: str) -> str:
    value = (value or "").strip()
    if not value or len(value) > 64:
        raise HubError(422, "invalid_code", "The event code must be 1-64 characters.")
    return value


def safe_errors(exc: ValidationError) -> str:
    """Field path + message only - NEVER the input value (it may be a phone)."""
    parts = []
    for err in exc.errors(include_input=False, include_url=False)[:5]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        msg = str(err.get("msg", "invalid"))
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts)[:300] or "Invalid."


# ── who sent this: the CRM install's signing secret ─────────────────────────
SIGNATURE_WINDOW_SECONDS = 300
CRM_THROTTLE_PREFIX = "crm:"


def _fresh_header(header: Optional[str]) -> bool:
    """Shape + 300 s window, checked BEFORE any database read: a stale or
    malformed header never costs a connection scan."""
    parts = dict(p.split("=", 1) for p in (header or "").split(",") if "=" in p)
    t, v1 = parts.get("t", ""), parts.get("v1", "")
    if not (t.isascii() and t.isdigit() and 0 < len(t) <= 12) or not v1:
        return False
    return abs(int(time.time()) - int(t)) <= SIGNATURE_WINDOW_SECONDS


def _crm_sources(
    db: Session, company: str, header: Optional[str], payload: bytes, ip: str
) -> List[Tuple[str, crm_feed.FeedConfig]]:
    """Every tenant whose CRM feed connection names ``company`` AND whose
    signing secret verifies the request. The connection scan only picks
    candidate secrets; nothing is read or written for a tenant until its own
    secret has verified the request. Failures are throttled per IP."""
    store = ThrottleService(db).store
    throttle_key = CRM_THROTTLE_PREFIX + ip
    if store.check(THROTTLE_SCOPE_HUB_API, throttle_key) is not None:
        raise HubError(429, "rate_limited", "Too many failed attempts. Try again shortly.")
    out: List[Tuple[str, crm_feed.FeedConfig]] = []
    if _fresh_header(header):
        wanted = company.strip().lower()
        rows = (
            db.query(Connection)
            .filter(
                Connection.provider == crm_feed.PROVIDER_KEY,
                Connection.is_active.is_(True),
                func.lower(func.trim(Connection.config_json["company"].as_string())) == wanted,
            )
            .limit(MAX_COMPANY_CONNECTIONS)
            .all()
        )
        for conn in rows:
            try:
                credentials = decrypt_secret(conn.credentials_json) or {}
            except Exception:  # noqa: BLE001 - undecryptable = cannot verify
                continue
            secret = str(credentials.get("signingSecret") or "")
            if not secret or not delivery_service.verify(secret, header or "", payload):
                continue
            if not _enabled(db, conn.tenant_id):
                continue
            try:
                cfg = crm_feed.config_from(conn.config_json or {}, credentials)
            except crm_feed.FeedError:
                continue
            out.append((conn.tenant_id, cfg))
    if not out:
        store.record_failure(THROTTLE_SCOPE_HUB_API, throttle_key)
        db.commit()
    return out


# ── S1: the CRM says an event changed ────────────────────────────────────────
def _event_hubs(db: Session, tenant_id: str) -> List[HcHub]:
    return (
        db.query(HcHub)
        .filter(
            HcHub.tenant_id == tenant_id,
            HcHub.active.is_(True),
            HcHub.send_events.is_(True),
            HcHub.callback_url.isnot(None),
        )
        .order_by(HcHub.created_at.asc(), HcHub.id.asc())
        .all()
    )


def queue_event(db: Session, hub: HcHub, company: str, code: str, event: Dict[str, Any]) -> str:
    """Queue ONE ``event.changed`` delivery for this hub. An older one for the
    same event still waiting is replaced (a late retry must never overwrite
    newer content on the hub). Flushes, never commits."""
    now = _now()
    last_seq = (
        db.query(func.max(HcDelivery.seq))
        .filter(HcDelivery.tenant_id == hub.tenant_id, HcDelivery.hub_id == hub.id,
                HcDelivery.event == EVENT_CHANGED, HcDelivery.subject_code == code)
        .scalar()
    )
    seq = (last_seq or 0) + 1
    db.query(HcDelivery).filter(
        HcDelivery.tenant_id == hub.tenant_id,
        HcDelivery.hub_id == hub.id,
        HcDelivery.event == EVENT_CHANGED,
        HcDelivery.subject_code == code,
        HcDelivery.status == DELIVERY_PENDING,
    ).update(
        {"status": DELIVERY_FAILED, "next_at": None, "last_error": "Replaced by a newer change."},
        synchronize_session=False,
    )
    envelope = {
        "v": 1,
        "id": "evt_" + uuid.uuid4().hex,
        "type": EVENT_CHANGED,
        "created_at": _iso_z(now),
        "data": {"hub": {"code": hub.code}, "company": company, "code": code, "seq": seq, "event": event},
    }
    row = HcDelivery(
        tenant_id=hub.tenant_id,
        hub_id=hub.id,
        event=EVENT_CHANGED,
        subject_code=code,
        seq=seq,
        full=True,
        body_encrypted=encrypt_secret({"body": json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)}),
        item_count=len(event.get("items") or []),
        attempt=0,
        next_at=now,
        status=DELIVERY_PENDING,
    )
    db.add(row)
    db.flush()
    return row.id


def _seen(db: Session, tenant_id: str, signal_id: str) -> bool:
    return (
        db.query(HcEventSignal.id)
        .filter(HcEventSignal.tenant_id == tenant_id, HcEventSignal.signal_id == signal_id)
        .first()
        is not None
    )


def _record_signal(db: Session, tenant_id: str, signal_id: str, subject: str) -> bool:
    """Insert the dedupe row first; False = a racing copy of the same signal
    already holds it (rolled back, nothing queued)."""
    db.add(HcEventSignal(tenant_id=tenant_id, signal_id=signal_id, event_code=subject[:64]))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return False
    return True


def receive_signal(db: Session, raw: bytes, header: Optional[str], ip: str = "") -> Tuple[int, Dict[str, Any]]:
    try:
        signal = schemas.CRM_SIGNAL.validate_json(raw)
    except ValidationError:
        # The body names the company whose secret verifies it; a body we
        # cannot read cannot be authenticated either.
        raise HubError(422, "invalid_body", "The body is not a v1 event.changed or model.ready signal.")
    sources = _crm_sources(db, signal.data.company, header, raw, ip)
    if not sources:
        raise UNAUTHORIZED
    if isinstance(signal, schemas.ModelReadySignal):
        return _receive_model_ready(db, signal, sources)
    code = signal.data.code

    queued: List[str] = []
    duplicate = switched_off = 0
    read_errors: List[str] = []
    for tenant_id, cfg in sources:
        if _seen(db, tenant_id, signal.id):
            duplicate += 1
            continue
        hubs = _event_hubs(db, tenant_id)
        if not hubs:
            switched_off += 1
            continue
        try:
            event = crm_feed.read_event(cfg, code)
        except crm_feed.FeedError as exc:
            read_errors.append(exc.message)
            logger.info("hub_connector event read failed for tenant %s (%s)", tenant_id, exc.status)
            continue
        delivery_service.tenant_lock(db, tenant_id)
        # The signal row goes in first: a second copy of the same signal
        # racing this one hits the unique key and queues nothing.
        if not _record_signal(db, tenant_id, signal.id, code):
            duplicate += 1
            continue
        ids = [queue_event(db, hub, cfg.company, code, event) for hub in hubs]
        db.commit()
        queued.extend(ids)
    delivery_service.enqueue(queued)

    body: Dict[str, Any] = {"v": 1, "id": signal.id}
    if read_errors and not queued:
        return 502, {**body, "code": "event_read_failed", "message": read_errors[0]}
    if switched_off and not queued and not duplicate:
        return 503, {**body, "code": "relay_switched_off",
                     "message": "Sending events to EcoHub is switched off."}
    return 200, {**body, "queued": len(queued), "duplicate": duplicate > 0}


# ── S1b: the CRM says a product's 3D model is ready ─────────────────────────
def _receive_model_ready(
    db: Session, signal: "schemas.ModelReadySignal", sources: List[Tuple[str, crm_feed.FeedConfig]]
) -> Tuple[int, Dict[str, Any]]:
    """Re-read ``/products?codes=`` for exactly those codes and update the
    stored items; hubs whose customers see a changed item get one delivery on
    the existing ledger. Only items SS already holds are touched: a new
    product (no stock read yet) and a removal stay with the scheduled sync."""
    from .sync_service import apply_product

    codes = list(dict.fromkeys(signal.data.codes))
    queued: List[str] = []
    updated = duplicate = 0
    read_errors: List[str] = []
    for tenant_id, cfg in sources:
        if _seen(db, tenant_id, signal.id):
            duplicate += 1
            continue
        try:
            rows = crm_feed.FeedClient(cfg).products_for(codes)
        except crm_feed.FeedError as exc:
            read_errors.append(exc.message)
            logger.info("hub_connector model.ready read failed for tenant %s (%s)", tenant_id, exc.status)
            continue
        wanted = set(codes)
        by_code: Dict[str, Dict[str, Any]] = {}
        for raw_row in rows:
            code = raw_row.get("code") if isinstance(raw_row, dict) else None
            if isinstance(code, str) and code in wanted and code not in by_code:
                by_code[code] = raw_row
        delivery_service.tenant_lock(db, tenant_id)
        if not _record_signal(db, tenant_id, signal.id, MODEL_READY):
            duplicate += 1
            continue
        items = (
            db.query(HcItem).filter(HcItem.tenant_id == tenant_id, HcItem.code.in_(list(by_code))).all()
            if by_code
            else []
        )
        for item in items:
            apply_product(item, by_code[item.code])
        db.flush()
        ids = delivery_service.queue_item_changes(db, tenant_id, [i.code for i in items])
        db.commit()
        updated += len(items)
        queued.extend(ids)
    delivery_service.enqueue(queued)

    body: Dict[str, Any] = {"v": 1, "id": signal.id}
    if read_errors and not updated and not duplicate:
        return 502, {**body, "code": "products_read_failed", "message": read_errors[0]}
    return 200, {**body, "updated": updated, "queued": len(queued), "duplicate": duplicate > 0}


def resend_event(db: Session, delivery: HcDelivery) -> str:
    """"Send again" for an event delivery: re-read the CURRENT event (never the
    old body) and queue it. Commits."""
    hub = hub_service.get_hub(db, delivery.tenant_id, delivery.hub_id)
    if not hub.active or not hub.callback_url or not hub.send_events:
        raise HubError(409, "hub_inactive", "Switch the hub and Send events on, and add a receiver URL first.")
    from .sync_service import feed_config

    try:
        cfg = feed_config(db, delivery.tenant_id)
        if cfg is None:
            raise HubError(409, "feed_missing", "Connect the CRM feed under Settings > Integrations first.")
        event = crm_feed.read_event(cfg, delivery.subject_code or "")
    except crm_feed.FeedError as exc:
        raise HubError(502, "event_read_failed", exc.message)
    new_id = queue_event(db, hub, cfg.company, delivery.subject_code or "", event)
    db.commit()
    return new_id


# ── S2: the CRM reads the live standing ─────────────────────────────────────
def read_standing(db: Session, company: str, code: str, path: str, header: Optional[str], ip: str = "") -> Dict[str, Any]:
    sources = _crm_sources(db, company, header, path.encode("utf-8"), ip)
    if not sources:
        raise UNAUTHORIZED
    tenant_ids = [t for t, _ in sources]
    rows = (
        db.query(HcEventStanding)
        .join(HcHub, HcHub.id == HcEventStanding.hub_id)
        .filter(HcEventStanding.tenant_id.in_(tenant_ids), HcEventStanding.event_code == code,
                HcHub.tenant_id == HcEventStanding.tenant_id, HcHub.active.is_(True))
        .all()
    )
    latest = max((r.as_of for r in rows), default=None)
    return schemas.EventStandingOut(
        company=sources[0][1].company,
        code=code,
        as_of=_iso_z(latest),
        items=merge_standing([r.items_json or [] for r in rows]),
    ).model_dump()


def merge_standing(snapshots: Sequence[Sequence[Dict[str, Any]]]) -> List[schemas.EventStandingItem]:
    """One row per product across every hub: bids and units add up, the
    lowest / highest winning bid is the min / max. One snapshot passes through."""
    merged: Dict[str, Dict[str, Any]] = {}
    for items in snapshots:
        for raw in items:
            item = schemas.EventStandingItem.model_validate(raw)
            cur = merged.get(item.product_code)
            if cur is None:
                merged[item.product_code] = item.model_dump()
                continue
            cur["bids"] += item.bids
            cur["units_with_winning_bid"] = format(
                Decimal(cur["units_with_winning_bid"]) + Decimal(item.units_with_winning_bid), "f"
            )
            for key, pick in (("lowest_winning_bid", min), ("highest_winning_bid", max)):
                values = [Decimal(v) for v in (cur[key], getattr(item, key)) if v is not None]
                cur[key] = format(pick(values), "f") if values else None
    return [schemas.EventStandingItem.model_validate(v) for v in merged.values()]


def _commit_or_busy(db: Session) -> None:
    """Two pushes of the same new row at once: the loser gets a plain 409 to
    send again (the next attempt sees the row), never a 500."""
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HubError(409, "busy", "Another push for the same rows is in progress. Send it again.")


# ── H1: a hub pushes the standing ────────────────────────────────────────────
def push_standing(db: Session, tenant_id: str, hub_id: str, code: str, raw: bytes) -> Dict[str, Any]:
    try:
        push = schemas.EventStandingPush.model_validate_json(raw)
    except ValidationError as exc:
        raise HubError(422, "invalid_body", safe_errors(exc))
    as_of = datetime.fromisoformat(push.as_of.replace("Z", "+00:00")).astimezone(timezone.utc)
    row = (
        db.query(HcEventStanding)
        .filter(HcEventStanding.tenant_id == tenant_id, HcEventStanding.hub_id == hub_id,
                HcEventStanding.event_code == code)
        .first()
    )
    items = [item.model_dump() for item in push.items]
    if row is None:
        db.add(HcEventStanding(tenant_id=tenant_id, hub_id=hub_id, event_code=code, items_json=items, as_of=as_of))
    elif as_of >= row.as_of:
        # An older snapshot arriving late never overwrites a newer one.
        row.items_json, row.as_of = items, as_of
    _commit_or_busy(db)
    return {"v": 1, "accepted": True}


# ── H2: a hub reports wins ───────────────────────────────────────────────────
def _differs(win: HcEventWin, line: schemas.EventWinLine) -> bool:
    try:
        winner = decrypt_secret(win.winner_encrypted) or {}
    except Exception:  # noqa: BLE001
        return True
    return (
        (win.qty, win.price, win.status, win.won_at, win.paid_at, win.lapsed_at, win.channel)
        != (line.qty, line.price, line.status, line.won_at, line.paid_at, line.lapsed_at, line.channel or win.channel)
        or winner.get("name") != line.winner_name
        or winner.get("phone") != line.winner_phone
    )


def receive_wins(db: Session, tenant_id: str, hub_id: str, code: str, raw: bytes) -> Dict[str, Any]:
    """Store each win line on its own: one bad line never fails the batch."""
    try:
        push = schemas.EventWinsPush.model_validate_json(raw)
    except ValidationError as exc:
        raise HubError(422, "invalid_body", safe_errors(exc))
    hub = hub_service.get_hub(db, tenant_id, hub_id)

    results: List[Dict[str, Any]] = []
    lines: List[Tuple[int, schemas.EventWinLine]] = []
    for index, payload in enumerate(push.wins):
        try:
            lines.append((index, schemas.EventWinLine.model_validate(payload)))
        except ValidationError as exc:
            ref = payload.get("order_ref") if isinstance(payload, dict) else None
            results.append({"index": index, "order_ref": str(ref)[:64] if ref else None,
                            "outcome": "rejected", "reason": safe_errors(exc)})
    refs = list(dict.fromkeys(line.order_ref for _, line in lines))
    rows = db.query(HcEventWin).filter(HcEventWin.tenant_id == tenant_id, HcEventWin.order_ref.in_(refs)).all() if refs else []
    existing = {(w.order_ref, w.product_code): w for w in rows}
    # A ref is one order: all its lines belong to one hub and event.
    owner = {w.order_ref: (w.hub_id, w.event_code) for w in rows}
    now = _now()
    changed: List[HcEventWin] = []
    for index, line in lines:
        key = (line.order_ref, line.product_code)
        win = existing.get(key)
        held_by = owner.get(line.order_ref)
        if held_by is not None and held_by != (hub.id, code):
            results.append({"index": index, "order_ref": line.order_ref, "outcome": "rejected",
                            "reason": "This order ref belongs to another event."})
            continue
        if win is not None and not _differs(win, line):
            results.append({"index": index, "order_ref": line.order_ref, "outcome": "unchanged", "reason": None})
            continue
        if win is None:
            win = HcEventWin(tenant_id=tenant_id, hub_id=hub.id, event_code=code, order_ref=line.order_ref)
            db.add(win)
            existing[key] = win
            owner[line.order_ref] = (hub.id, code)
        win.product_code, win.qty, win.price = line.product_code, line.qty, line.price
        # A line without a channel (a bid win, or a row backfilled to bidding) keeps the stored one.
        win.channel = line.channel or win.channel
        win.status, win.won_at, win.paid_at, win.lapsed_at = line.status, line.won_at, line.paid_at, line.lapsed_at
        win.winner_encrypted = encrypt_secret({"name": line.winner_name, "phone": line.winner_phone})
        win.attempt, win.last_error, win.claim = 0, None, None
        win.send_status = WIN_PENDING if hub.send_wins else WIN_HELD
        win.next_at = now if hub.send_wins else None
        changed.append(win)
        results.append({"index": index, "order_ref": line.order_ref, "outcome": "accepted", "reason": None})
    _commit_or_busy(db)
    if changed and hub.send_wins:
        send_wins(db, changed)
    results.sort(key=lambda r: r["index"])
    return {"v": 1, "results": results}


# ── R2: send wins to the CRM ─────────────────────────────────────────────────
_SENDABLE = (WIN_HELD, WIN_PENDING, WIN_FAILED)
UNREADABLE = "The stored win could not be read."


def _failure_values(attempt: int, message: str, now: datetime) -> Dict[str, Any]:
    if attempt < WIN_MAX_ATTEMPTS:
        return {"send_status": WIN_PENDING, "next_at": now + timedelta(seconds=WIN_RETRY_LADDER[attempt - 1]),
                "last_error": message[:500]}
    return {"send_status": WIN_FAILED, "next_at": None, "last_error": message[:500]}


def _claim(db: Session, win: HcEventWin, now: datetime) -> Optional[Tuple[str, str, int]]:
    """Take the row for ONE send: only if nobody claimed or changed it since it
    was read (a new state from the hub clears ``claim``). Returns
    ``(id, token, attempt)``; the outcome is written only while the token
    still holds, so a slow send never overwrites a newer state."""
    token = uuid.uuid4().hex
    seen = win.claim
    taken = (
        db.query(HcEventWin)
        .filter(
            HcEventWin.id == win.id,
            HcEventWin.send_status.in_(_SENDABLE),
            HcEventWin.claim.is_(None) if seen is None else HcEventWin.claim == seen,
            HcEventWin.attempt == win.attempt,
        )
        .update({"claim": token, "attempt": HcEventWin.attempt + 1, "last_attempt_at": now},
                synchronize_session=False)
    )
    return (win.id, token, (win.attempt or 0) + 1) if taken == 1 else None


def _settle(db: Session, claimed: Tuple[str, str, int], values: Dict[str, Any]) -> None:
    win_id, token, _ = claimed
    db.query(HcEventWin).filter(HcEventWin.id == win_id, HcEventWin.claim == token).update(
        values, synchronize_session=False
    )


def _send_chunk(db: Session, cfg: Optional[crm_feed.FeedConfig], hub_code: str, code: str,
                chunk: List[HcEventWin]) -> None:
    """ONE R2 call for up to 200 wins. Claims each row first (committed), sends,
    then settles each row only if its claim still holds. Commits."""
    now = _now()
    claimed = [c for c in (_claim(db, w, now) for w in chunk) if c is not None]
    db.commit()
    if not claimed:
        return
    if cfg is None:
        for c in claimed:
            _settle(db, c, {"send_status": WIN_FAILED, "next_at": None,
                            "last_error": "Connect the CRM feed under Settings > Integrations first."})
        db.commit()
        return
    rows = {w.id: w for w in db.query(HcEventWin).filter(HcEventWin.id.in_([c[0] for c in claimed])).all()}
    sendable: List[Tuple[Tuple[str, str, int], HcEventWin]] = []
    lines: List[Dict[str, Any]] = []
    for c in claimed:
        win = rows.get(c[0])
        if win is None or win.claim != c[1]:
            continue
        try:
            winner = decrypt_secret(win.winner_encrypted) or {}
            name, phone = winner["name"], winner.get("phone")
        except Exception:  # noqa: BLE001 - undecryptable or wiped
            _settle(db, c, {"send_status": WIN_FAILED, "next_at": None, "last_error": UNREADABLE})
            continue
        sendable.append((c, win))
        lines.append({
            "order_ref": win.order_ref, "product_code": win.product_code, "qty": win.qty, "price": win.price,
            "winner_name": name, "winner_phone": phone,
            "status": win.status, "won_at": win.won_at, "paid_at": win.paid_at, "lapsed_at": win.lapsed_at,
            **({"channel": win.channel} if win.channel else {}),
        })
    db.commit()  # ends the read transaction before the network call
    if not sendable:
        return
    try:
        results = crm_feed.send_wins(cfg, code, lines)
    except crm_feed.FeedError as exc:
        now = _now()
        for c, _ in sendable:
            _settle(db, c, _failure_values(c[2], exc.message, now))
        db.commit()
        logger.info("hub_connector wins to the CRM failed (hub %s, %s wins, status %s)", hub_code, len(sendable), exc.status)
        return
    finally:
        lines.clear()  # the only clear-text copy of names and phones
    now = _now()
    # A line's answer is found by (order_ref, product_code) when the CRM
    # returns the product, else by position: the CRM answers in the order sent.
    by_line = {(str(r.get("order_ref")), str(r["product_code"])): r for r in results if r.get("product_code")}
    for position, (c, win) in enumerate(sendable):
        result = by_line.get((win.order_ref, win.product_code))
        if result is None and position < len(results):
            at = results[position]
            if not at.get("product_code") and str(at.get("order_ref")) == win.order_ref:
                result = at
        result = result or {}
        outcome = result.get("outcome")
        if outcome in ("created", "updated", "unchanged"):
            _settle(db, c, {"send_status": WIN_SENT, "next_at": None, "last_error": None, "sent_at": now})
        elif outcome == "skipped":
            # A refusal, not a fault: sending the same state again cannot help.
            # Only a code-like reason is kept: free text from the CRM may name
            # the value it refused.
            reason = str(result.get("reason") or "")
            safe = reason if SAFE_REASON.fullmatch(reason) else ""
            _settle(db, c, {"send_status": WIN_FAILED, "next_at": None,
                            "last_error": f"The CRM skipped it: {safe}" if safe else "The CRM skipped it."})
        else:
            _settle(db, c, _failure_values(c[2], "The CRM did not report a result for it.", now))
    db.commit()
    logger.info("hub_connector wins to the CRM: %s in one call (hub %s)", len(sendable), hub_code)


def send_wins(db: Session, wins: Sequence[HcEventWin]) -> None:
    """Send these wins: grouped per (tenant, hub, event), chunked at the R2
    limit - one request per chunk, never one per win. Commits."""
    from .sync_service import feed_config

    groups: Dict[Tuple[str, str, str], List[HcEventWin]] = {}
    for win in wins:
        groups.setdefault((win.tenant_id, win.hub_id, win.event_code), []).append(win)
    configs: Dict[str, Optional[crm_feed.FeedConfig]] = {}
    for (tenant_id, hub_id, code), group in groups.items():
        if tenant_id not in configs:
            try:
                configs[tenant_id] = feed_config(db, tenant_id)
            except crm_feed.FeedError:
                configs[tenant_id] = None
        hub = db.query(HcHub).filter(HcHub.id == hub_id, HcHub.tenant_id == tenant_id).first()
        hub_code = hub.code if hub else ""
        for start in range(0, len(group), WINS_PER_CALL):
            _send_chunk(db, configs[tenant_id], hub_code, code, group[start:start + WINS_PER_CALL])
    db.expire_all()


def purge_old_winners(db: Session, *, now: Optional[datetime] = None) -> int:
    """Wipe the winner's name and phone WINNER_RETENTION_DAYS after the win
    reached the CRM (the CRM holds it from then on). Commits."""
    cutoff = (now or _now()) - timedelta(days=WINNER_RETENTION_DAYS)
    count = (
        db.query(HcEventWin)
        .filter(HcEventWin.send_status == WIN_SENT, HcEventWin.sent_at < cutoff, HcEventWin.winner_encrypted != "")
        .update({"winner_encrypted": ""}, synchronize_session=False)
    )
    db.commit()
    return count


def send_due_wins(db: Session, *, tenant_id: Optional[str] = None, limit: int = 1000) -> int:
    """Send every PENDING win whose time has come, on hubs whose "Send
    winners" switch is on, for tenants with the service enabled. The beat
    tick runs it for every tenant (and wipes old winner data); ``tenant_id``
    limits it to one."""
    now = _now()
    q = (
        db.query(HcEventWin)
        .join(HcHub, HcHub.id == HcEventWin.hub_id)
        .filter(HcEventWin.send_status == WIN_PENDING, HcEventWin.next_at <= now, HcHub.send_wins.is_(True),
                HcHub.tenant_id == HcEventWin.tenant_id)
    )
    if tenant_id is not None:
        q = q.filter(HcEventWin.tenant_id == tenant_id)
    due = [w for w in q.order_by(HcEventWin.next_at.asc()).limit(limit).all() if _enabled(db, w.tenant_id)]
    error = None
    try:
        send_wins(db, due)
        if tenant_id is None:
            purge_old_winners(db)
    except Exception:  # noqa: BLE001 - the tick must stamp and survive
        logger.exception("hub_connector wins run failed")
        db.rollback()
        error = "Some winners could not be sent."
    if tenant_id is None:
        from . import jobs_service

        jobs_service.stamp(db, jobs_service.JOB_WINS, error)
    return len(due)


def send_now(db: Session, tenant_id: str, hub_id: str, ids: Sequence[str]) -> Dict[str, int]:
    """Staff "Send now" on chosen wins not yet sent. Skipped while the hub's
    "Send winners" switch is off. One set-based read."""
    hub = hub_service.get_hub(db, tenant_id, hub_id)
    unique = list(dict.fromkeys(ids))
    rows = (
        db.query(HcEventWin)
        .filter(HcEventWin.tenant_id == tenant_id, HcEventWin.hub_id == hub.id, HcEventWin.id.in_(unique))
        .all()
    ) if unique else []
    picked = [w for w in rows if hub.send_wins and w.send_status != WIN_SENT]
    skipped = len(unique) - len(picked)
    picked_ids = [w.id for w in picked]
    send_wins(db, picked)
    sent = (
        db.query(HcEventWin).filter(HcEventWin.id.in_(picked_ids), HcEventWin.send_status == WIN_SENT).count()
        if picked_ids else 0
    )
    return {"sent": sent, "skipped": skipped, "failed": len(picked) - sent}


_WIN_SORT = {
    "createdAt": HcEventWin.created_at,
    "updatedAt": HcEventWin.updated_at,
    "eventCode": HcEventWin.event_code,
    "orderRef": HcEventWin.order_ref,
    "productCode": HcEventWin.product_code,
    "status": HcEventWin.status,
    "sendStatus": HcEventWin.send_status,
    "attempt": HcEventWin.attempt,
    "sentAt": HcEventWin.sent_at,
}


def list_wins(db: Session, tenant_id: str, hub_id: str, *, statuses: Sequence[str] = (),
              send_statuses: Sequence[str] = (), search: Optional[str] = None, sort: Optional[str] = None,
              order: str = "desc", page: int = 0, page_size: int = 25):
    from sqlalchemy import func, or_

    hub_service.get_hub(db, tenant_id, hub_id)
    q = db.query(HcEventWin).filter(HcEventWin.tenant_id == tenant_id, HcEventWin.hub_id == hub_id)
    if statuses:
        q = q.filter(HcEventWin.status.in_(list(statuses)))
    if send_statuses:
        q = q.filter(HcEventWin.send_status.in_(list(send_statuses)))
    if search and search.strip():
        pattern = hub_service._like(search.strip())
        q = q.filter(or_(
            func.lower(HcEventWin.order_ref).like(pattern, escape="\\"),
            func.lower(HcEventWin.event_code).like(pattern, escape="\\"),
            func.lower(HcEventWin.product_code).like(pattern, escape="\\"),
        ))
    total = q.count()
    offset, size = hub_service._page(page, page_size)
    column = _WIN_SORT.get(sort or "", HcEventWin.created_at)
    primary = column.asc() if order == "asc" else column.desc()
    return q.order_by(primary, HcEventWin.id.asc()).offset(offset).limit(size).all(), total
