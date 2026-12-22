"""``GET /products?updated_since=`` - a hub customer's change stream.

The change detector is the webhook's own: ``availability.view_for`` +
``availability.view_hash`` over the same ``hub_service.policy_for`` /
``item_facts``. What it records is kept per hub customer in
``hc_view_states`` (NOT ``hc_sent_views``: that is delivery state, written
only for hubs with a receiver URL, and a pull-only hub has none).

How it stays correct without hooking every writer:

- every pull locks ONLY this customer's ``hc_pull_states`` row (never the
  tenant lock, so the CRM sync, policy edits and other hubs never wait on a
  pull), then re-diffs this customer's view when any input moved
  (``marker`` = item count + newest item change + Show price + the policy);
- a changed / new / gone row gets a fresh ``changed_at``: strictly increasing
  per customer (one microsecond apart), never below anything handed out
  before (``clock``), so ``(updated_at, code)`` is a stable keyset and a
  stored ``as_of`` never misses or repeats a change, whatever the client's
  clock says;
- a row the customer can no longer see is a tombstone (``removed``). It is
  never pruned while the customer stays on the hub (one row per item code,
  so it is bounded by the catalogue; the contract promises >= 30 days).
  ``horizon`` = when tracking started for this customer (first
  ``updated_since`` pull, or re-added to the hub): an older cursor is
  answered with ``full_resync_required: true`` + the full list (tombstones
  left out). Pruning by age was rejected on purpose: it would lift the
  horizon above old unchanged rows and a keyset pager would loop on
  "full resync".

A policy change or Show price flip needs nothing special: it changes the
hash of exactly the rows whose view changed (price: every visible row).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import HcHub, HcHubCustomer, HcItem, HcPullState, HcViewState
from . import availability, hub_service
from .delivery_service import HIDDEN_HASH

TOMBSTONE_MIN_DAYS = 30  # contract floor; actual: while the customer stays on the hub
VIEW_VERSION = "1"  # bump when view_for's output changes shape: forces a re-diff
TICK = timedelta(microseconds=1)


class InvalidSince(ValueError):
    pass


def parse_since(raw: str) -> datetime:
    """ISO 8601 with an offset (``Z`` or ``+08:00``); a time without one is
    ambiguous and refused."""
    value = (raw or "").strip()
    if not value:
        raise InvalidSince("Enter an ISO 8601 date-time with a time zone, e.g. 2026-12-02T01:50:00Z.")
    if "\x00" in value:
        raise InvalidSince("Not an ISO 8601 date-time, e.g. 2026-12-02T01:50:00Z.")
    try:
        parsed = datetime.fromisoformat(value.replace("z", "Z"))
        if parsed.tzinfo is None:
            raise InvalidSince("Add the time zone (Z for UTC), e.g. 2026-12-02T01:50:00Z.")
        # An offset can push year 1 / 9999 out of range (OverflowError).
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        if isinstance(exc, InvalidSince):
            raise
        raise InvalidSince("Not an ISO 8601 date-time, e.g. 2026-12-02T01:50:00Z.") from None


def iso(dt: datetime) -> str:
    """Fixed width (microseconds, ``Z``) so the strings also sort as instants."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _marker(db: Session, hub: HcHub, customer: HcHubCustomer) -> str:
    count, newest = (
        db.query(func.count(HcItem.id), func.max(HcItem.updated_at)).filter(HcItem.tenant_id == hub.tenant_id).one()
    )
    raw = json.dumps(
        [
            VIEW_VERSION,
            int(count or 0),
            str(newest),
            bool(hub.expose_price),
            bool(customer.active),
            sorted(customer.location_codes_json or []),
            sorted(customer.brand_codes_json or []),
        ],
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _locked_state(db: Session, customer: HcHubCustomer, now: datetime) -> HcPullState:
    """This customer's state row, locked (``FOR UPDATE``) until the request's
    transaction ends: two pulls of ONE customer serialise; other customers,
    other hubs, the CRM sync and policy edits never wait on a pull."""

    def _get() -> Optional[HcPullState]:
        return (
            db.query(HcPullState)
            .filter(HcPullState.hub_customer_id == customer.id, HcPullState.tenant_id == customer.tenant_id)
            .with_for_update()
            .populate_existing()
            .first()
        )

    state = _get()
    if state is None:
        # Tracking starts now: removals before this instant are unknown.
        try:
            with db.begin_nested():
                db.add(HcPullState(hub_customer_id=customer.id, tenant_id=customer.tenant_id, clock=now, horizon=now))
        except IntegrityError:
            pass  # a concurrent first pull created it; lock that one
        state = _get()
    return state


def _rediff(db: Session, hub: HcHub, customer: HcHubCustomer, state: HcPullState, now: datetime) -> None:
    """Record every row whose view changed since the last diff (same function
    and hash as the webhook)."""
    policy = hub_service.policy_for(hub, customer)
    hashes: Dict[str, str] = {}
    brands = list(policy.brand_codes)
    if brands and customer.active:
        items = db.query(HcItem).filter(HcItem.tenant_id == hub.tenant_id, HcItem.brand_code.in_(brands)).all()
        for item in items:
            view = availability.view_for(hub_service.item_facts(item), policy)
            if view is not None:
                hashes[item.code] = availability.view_hash(view)
    existing = {
        row.item_code: row
        for row in db.query(HcViewState).filter(
            HcViewState.tenant_id == hub.tenant_id, HcViewState.hub_customer_id == customer.id
        )
    }
    clock = max(now, state.clock + TICK)
    stamped = False
    for code in sorted(set(hashes) | set(existing)):
        new_hash = hashes.get(code)
        row = existing.get(code)
        if new_hash is None:
            if row is None or row.removed:
                continue
            row.removed, row.view_hash = True, HIDDEN_HASH
        elif row is None:
            row = HcViewState(tenant_id=hub.tenant_id, hub_customer_id=customer.id, item_code=code, view_hash=new_hash)
            db.add(row)
        elif row.removed or row.view_hash != new_hash:
            row.removed, row.view_hash = False, new_hash
        else:
            continue
        row.changed_at = clock
        clock += TICK
        stamped = True
    if stamped:
        state.clock = clock - TICK


def refresh(db: Session, hub: HcHub, customer: HcHubCustomer, now: Optional[datetime] = None) -> Tuple[HcPullState, datetime]:
    """Bring this customer's change state up to date; returns ``(state, as_of)``.
    Flushes, never commits (the caller owns the transaction)."""
    now = now or datetime.now(timezone.utc)
    state = _locked_state(db, customer, now)
    marker = _marker(db, hub, customer)
    if state.marker != marker:
        _rediff(db, hub, customer, state, now)
        state.marker = marker
    as_of = max(now, state.clock)
    state.clock = as_of
    db.flush()
    return state, as_of


def changes(
    db: Session,
    hub: HcHub,
    customer: HcHubCustomer,
    since: datetime,
    *,
    codes: Optional[Sequence[str]],
    limit: int,
    offset: int,
) -> Dict[str, Any]:
    state, as_of = refresh(db, hub, customer)
    full_resync = since < state.horizon
    q = db.query(HcViewState).filter(
        HcViewState.tenant_id == hub.tenant_id, HcViewState.hub_customer_id == customer.id
    )
    if full_resync:
        q = q.filter(HcViewState.removed.is_(False))  # the full list to replace with
    else:
        q = q.filter(HcViewState.changed_at > since)
    if codes:
        q = q.filter(HcViewState.item_code.in_(list(codes)))
    total = q.count()
    entries = q.order_by(HcViewState.changed_at.asc(), HcViewState.item_code.asc()).offset(offset).limit(limit).all()

    visible = [e.item_code for e in entries if not e.removed]
    items = {
        r.code: r
        for r in (
            db.query(HcItem).filter(HcItem.tenant_id == hub.tenant_id, HcItem.code.in_(visible)).all() if visible else []
        )
    }
    policy = hub_service.policy_for(hub, customer)
    data: List[Dict[str, Any]] = []
    removed: List[str] = []
    for entry in entries:
        item = items.get(entry.item_code)
        view = availability.view_for(hub_service.item_facts(item), policy) if item is not None and not entry.removed else None
        if view is None:
            removed.append(entry.item_code)
            continue
        view["updated_at"] = iso(entry.changed_at)
        data.append(view)
    more = offset + len(entries) < total
    return {
        "data": data,
        "total": total,
        "limit": limit,
        "offset": offset,
        "removed": removed,
        "as_of": iso(as_of),
        "full_resync_required": full_resync,
        "next_updated_since": iso(entries[-1].changed_at) if more and entries else None,
    }
