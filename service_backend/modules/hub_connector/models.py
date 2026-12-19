"""Hub Connector models - all in ``app_hub_connector``.

Every table carries ``tenant_id`` as a plain indexed column (no cross-schema FK,
BL-030). Hub signing secrets and delivery bodies are Fernet-encrypted with core
``app/secrets.py``; CRM push keys are stored as a sha256 hash only.

A hub = a partner platform (first: EcoHub) that shows our availability to its
own customer companies. What each customer sees is decided HERE, per
(hub, customer company): locations, brands; the hub decides price exposure.

The facts come from the CRM connector feed (sorento-crm #2801, frozen): this
module PULLS ``/locations``, ``/brands``, ``/products`` and ``/availability``
into ``hc_locations`` / ``hc_brands`` / ``hc_items`` on a sync tick.
"""

from __future__ import annotations
import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.sql import func
from sqlalchemy.types import JSON

from app.models.utc_datetime import UTCDateTime

from .db import HubConnectorBase

_JSON = JSON(none_as_null=True)

DELIVERY_PENDING = "PENDING"
DELIVERY_SUCCESS = "SUCCESS"
DELIVERY_FAILED = "FAILED"


def _uuid() -> str:
    return str(uuid.uuid4())


def _created() -> Column:
    return Column(UTCDateTime(), server_default=func.now(), nullable=False)


def _updated() -> Column:
    return Column(UTCDateTime(), server_default=func.now(), onupdate=func.now(), nullable=False)


class HcHub(HubConnectorBase):
    __tablename__ = "hc_hubs"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_hc_hubs_tenant_code"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    name = Column(String(200), nullable=False)
    code = Column(String(64), nullable=False)
    callback_url = Column(String(2000), nullable=True)
    secret_encrypted = Column(Text, nullable=False)
    # Owner ruling 26 Nov: price may sync to SS, but each hub has its own
    # expose switch, default OFF (EcoHub stays OFF).
    expose_price = Column(Boolean, nullable=False, default=False, server_default="false")
    # Events E2 (connector v1): pass CRM events to this hub, and send this
    # hub's winners back to the CRM. Both OFF by default - with a switch off
    # nothing is sent.
    send_events = Column(Boolean, nullable=False, default=False, server_default="false")
    send_wins = Column(Boolean, nullable=False, default=False, server_default="false")
    active = Column(Boolean, nullable=False, default=True, server_default="true")
    last_success_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()
    updated_at = _updated()


class HcHubCustomer(HubConnectorBase):
    """The transparency policy for ONE customer company on ONE hub. A new
    customer sees nothing until the admin picks its locations and brands."""

    __tablename__ = "hc_hub_customers"
    __table_args__ = (UniqueConstraint("hub_id", "customer_code", name="uq_hc_hub_customers_hub_customer"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, ForeignKey("hc_hubs.id", ondelete="CASCADE"), nullable=False, index=True)
    customer_code = Column(String(64), nullable=False)
    customer_name = Column(String(300), nullable=False, default="")
    location_codes_json = Column(_JSON, nullable=True)
    brand_codes_json = Column(_JSON, nullable=True)
    active = Column(Boolean, nullable=False, default=True, server_default="true")
    created_at = _created()
    updated_at = _updated()


class HcLocation(HubConnectorBase):
    """Active dealer locations from the CRM feed ``GET /locations``."""

    __tablename__ = "hc_locations"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_hc_locations_tenant_code"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    code = Column(String(64), nullable=False)
    name = Column(String(300), nullable=False)
    sellable = Column(Boolean, nullable=False, default=True, server_default="true")
    updated_at = _updated()


class HcBrand(HubConnectorBase):
    """Dealer-open brands from the CRM feed ``GET /brands``."""

    __tablename__ = "hc_brands"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_hc_brands_tenant_code"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    code = Column(String(64), nullable=False)
    name = Column(String(300), nullable=False)
    updated_at = _updated()


MODEL_URL_MAX = 2048


class HcItem(HubConnectorBase):
    """One product as the CRM feed last described it.

    ``locations_json`` = ``[{code, available}]`` (``available_qty`` = on hand
    minus reserved, a real 0 stays 0); ``incoming_json`` =
    ``[{eta|None, qty, locations: [{code, qty}]}]`` - not-yet-arrived
    remainders, an empty ``locations`` list = not yet allocated.
    """

    __tablename__ = "hc_items"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_hc_items_tenant_code"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    code = Column(String(64), nullable=False)
    name = Column(String(300), nullable=False)
    brand_code = Column(String(64), nullable=True)
    brand_name = Column(String(200), nullable=True)
    price = Column(Numeric(18, 4), nullable=True)
    currency = Column(String(8), nullable=True)
    locations_json = Column(_JSON, nullable=True)
    incoming_json = Column(_JSON, nullable=True)
    as_of = Column(String(40), nullable=True)
    model_url = Column(String(MODEL_URL_MAX), nullable=True)  # https only; NULL = no 3D model
    updated_at = _updated()


class HcSyncState(HubConnectorBase):
    """Last CRM feed sync per tenant (shown on the screen, read by the tick)."""

    __tablename__ = "hc_sync_state"

    tenant_id = Column(String, primary_key=True)
    last_run_at = Column(UTCDateTime(), nullable=True)
    last_success_at = Column(UTCDateTime(), nullable=True)
    last_error = Column(String(500), nullable=True)
    products = Column(Integer, nullable=False, default=0)
    queued = Column(Integer, nullable=False, default=0)
    # Incremental pull (lane HUB-SYNC-INCREMENTAL): the CRM's own max
    # ``updated_at`` seen, minus an overlap; NULL = next run is a full pull.
    watermark = Column(UTCDateTime(), nullable=True)
    last_full_at = Column(UTCDateTime(), nullable=True)
    # sha256 of address + company + key: a changed feed forces a full pull.
    feed_fingerprint = Column(String(64), nullable=True)
    # Run claim taken BEFORE the pull (Sync now + beat never overlap).
    running_since = Column(UTCDateTime(), nullable=True)
    # Owner 30 Nov: "just make it configurable"; NULL = the 10 minute default.
    interval_minutes = Column(Integer, nullable=True)


class HcSentView(HubConnectorBase):
    """The last view of an item delivered to a hub customer (only changes go out)."""

    __tablename__ = "hc_sent_views"
    __table_args__ = (UniqueConstraint("hub_customer_id", "item_code", name="uq_hc_sent_views_customer_item"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_customer_id = Column(
        String, ForeignKey("hc_hub_customers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_code = Column(String(64), nullable=False)
    view_hash = Column(String(64), nullable=False)
    updated_at = _updated()


class HcViewState(HubConnectorBase):
    """When this hub customer's view of an item last changed (the pull API's
    ``updated_since``). Kept apart from ``hc_sent_views`` on purpose: that is
    DELIVERY state and exists only for hubs with a receiver URL; this is what
    the customer could see, for every hub. Same detector though: the hash is
    ``availability.view_hash(view_for(...))``. A hidden row (``removed``) is a
    tombstone, kept while the customer stays on the hub.

    ``changed_at`` is stamped explicitly and is unique per customer (strictly
    increasing), so ``(changed_at, item_code)`` is a stable keyset."""

    __tablename__ = "hc_view_states"
    __table_args__ = (
        UniqueConstraint("hub_customer_id", "item_code", name="uq_hc_view_states_customer_item"),
        Index("ix_hc_view_states_stream", "hub_customer_id", "changed_at", "item_code"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_customer_id = Column(String, ForeignKey("hc_hub_customers.id", ondelete="CASCADE"), nullable=False)
    item_code = Column(String(64), nullable=False)
    view_hash = Column(String(64), nullable=False)
    removed = Column(Boolean, nullable=False, default=False, server_default="false")
    changed_at = Column(UTCDateTime(), nullable=False)


class HcPullState(HubConnectorBase):
    """Per hub customer bookkeeping for the pull API: ``marker`` = fingerprint
    of every input of the view (skip the diff when nothing moved); ``clock`` =
    the last instant handed out (stamp or ``as_of``), so stamps never go back;
    ``horizon`` = tracking start: the earliest cursor that still sees every
    removal."""

    __tablename__ = "hc_pull_states"

    hub_customer_id = Column(String, ForeignKey("hc_hub_customers.id", ondelete="CASCADE"), primary_key=True)
    tenant_id = Column(String, nullable=False, index=True)
    marker = Column(String(64), nullable=True)
    clock = Column(UTCDateTime(), nullable=False)
    horizon = Column(UTCDateTime(), nullable=False)


class HcApiKey(HubConnectorBase):
    """A hub's key for the hub-facing read API (one hub per key)."""

    __tablename__ = "hc_api_keys"

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, ForeignKey("hc_hubs.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(200), nullable=False, default="")
    key_prefix = Column(String(16), nullable=False, index=True)
    key_hash = Column(String(64), nullable=False)
    key_last4 = Column(String(4), nullable=False, default="")
    created_by = Column(String, nullable=True)
    created_at = _created()
    last_used_at = Column(UTCDateTime(), nullable=True)
    revoked_at = Column(UTCDateTime(), nullable=True)


class HcDelivery(HubConnectorBase):
    __tablename__ = "hc_deliveries"
    __table_args__ = (Index("ix_hc_deliveries_due", "status", "next_at"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, ForeignKey("hc_hubs.id", ondelete="CASCADE"), nullable=False, index=True)
    hub_customer_id = Column(String, nullable=True)
    customer_code = Column(String(64), nullable=True)
    customer_name = Column(String(300), nullable=True)
    event = Column(String(32), nullable=False)
    # Events E2: the event code of an ``event.changed`` delivery (no customer).
    subject_code = Column(String(64), nullable=True)
    # Per hub customer, increasing: deliveries to one customer go out in this
    # order, and the hub can ignore anything older than what it applied.
    seq = Column(Integer, nullable=False, default=0)
    full = Column(Boolean, nullable=False, default=False, server_default="false")
    body_encrypted = Column(Text, nullable=False)
    item_count = Column(Integer, nullable=False, default=0)
    attempt = Column(Integer, nullable=False, default=0)
    next_at = Column(UTCDateTime(), nullable=True)
    status = Column(String(16), nullable=False, default=DELIVERY_PENDING)
    last_code = Column(Integer, nullable=True)
    last_error = Column(String(500), nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()


class HcHistory(HubConnectorBase):
    """One tracked action on a hub (owner standing rule: who, on behalf of,
    when, plain action, old -> new). Display text only, written at the time
    of the action so a later rename never rewrites history."""

    __tablename__ = "hc_history"
    __table_args__ = (Index("ix_hc_history_hub_at", "tenant_id", "hub_id", "at"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, nullable=False)
    at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    who = Column(String(300), nullable=True)
    on_behalf_of = Column(String(300), nullable=True)
    action = Column(String(200), nullable=False)
    from_text = Column(String(1000), nullable=True)
    to_text = Column(String(1000), nullable=True)


class HcJobRun(HubConnectorBase):
    """Last run of a platform-wide tick (no tenant data in it)."""

    __tablename__ = "hc_job_runs"

    job = Column(String(64), primary_key=True)
    last_run_at = Column(UTCDateTime(), nullable=True)
    last_error = Column(String(500), nullable=True)


# ── Events E2: connector v1 (CRM events passed to hubs) ─────────────────────
WIN_HELD = "HELD"  # the hub's "send winners" switch was off
WIN_PENDING = "PENDING"
WIN_SENT = "SENT"
WIN_FAILED = "FAILED"


class HcEventSignal(HubConnectorBase):
    """A CRM ``event.changed`` signal this tenant passed on (dedupe on its id)."""

    __tablename__ = "hc_event_signals"
    __table_args__ = (UniqueConstraint("tenant_id", "signal_id", name="uq_hc_event_signals_tenant_signal"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    signal_id = Column(String(64), nullable=False)
    event_code = Column(String(64), nullable=False)
    received_at = _created()


class HcEventStanding(HubConnectorBase):
    """The live standing of one event on one hub, as the hub last pushed it.
    Aggregates only (bids, lowest/highest winning bid, units) - never a bidder."""

    __tablename__ = "hc_event_standings"
    __table_args__ = (UniqueConstraint("hub_id", "event_code", name="uq_hc_event_standings_hub_event"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, ForeignKey("hc_hubs.id", ondelete="CASCADE"), nullable=False, index=True)
    event_code = Column(String(64), nullable=False)
    items_json = Column(_JSON, nullable=False)
    as_of = Column(UTCDateTime(), nullable=False)
    updated_at = _updated()


class HcEventWin(HubConnectorBase):
    """One won order line from a hub, idempotent on (order ref, product), with its send to
    the CRM. Holds the CURRENT state; a send always reads it fresh.

    Personal data (security review): the winner's name and phone are the only
    personal data, held only for winners, Fernet-encrypted in
    ``winner_encrypted``; never logged, never listed, never in an error."""

    __tablename__ = "hc_event_wins"
    __table_args__ = (
        UniqueConstraint("tenant_id", "order_ref", "product_code", name="uq_hc_event_wins_tenant_line"),
        Index("ix_hc_event_wins_due", "send_status", "next_at"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    hub_id = Column(String, ForeignKey("hc_hubs.id", ondelete="CASCADE"), nullable=False, index=True)
    event_code = Column(String(64), nullable=False)
    order_ref = Column(String(64), nullable=False)
    product_code = Column(String(64), nullable=False)
    qty = Column(String(32), nullable=False)  # "1.0000" (contract: 4 places)
    price = Column(String(32), nullable=False)  # "130.00" (contract: 2 places)
    status = Column(String(16), nullable=False)  # won | paid | lapsed | cancelled
    won_at = Column(String(40), nullable=False)  # ISO 8601 with offset, as received
    paid_at = Column(String(40), nullable=True)
    lapsed_at = Column(String(40), nullable=True)
    channel = Column(String(16), nullable=True)  # counter | online | bidding; NULL = the hub did not say
    winner_encrypted = Column(Text, nullable=False)
    send_status = Column(String(16), nullable=False, default=WIN_HELD)
    # One send at a time: set when a send takes the row, cleared when the hub
    # reports a new state; an outcome is written only while it still holds.
    claim = Column(String(32), nullable=True)
    attempt = Column(Integer, nullable=False, default=0)
    next_at = Column(UTCDateTime(), nullable=True)
    last_error = Column(String(500), nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    sent_at = Column(UTCDateTime(), nullable=True)
    created_at = _created()
    updated_at = _updated()
