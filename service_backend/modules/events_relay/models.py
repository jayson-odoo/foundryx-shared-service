"""Events relay tables (``app_events_relay``) - connector contract v1.

The CRM side of a tenant is ONE core integration connection (provider
``crm_events``): base URL, the signing secret of that CRM install, the read key
(R1) and the wins key (R2) - Fernet-encrypted in core ``connections``. This
module only adds what core has no home for: which CRM company codes feed this
tenant (``EvCompanyMap``), the signals seen (dedupe), the live standing, the
wins, and every outbound send (``EvDelivery``).

Personal data rule (security review, plan D8): the ONLY personal data held is a
winner's name + phone, only for winners, stored Fernet-encrypted in
``EvWin.winner_enc``. It never appears in a log line, a delivery row, an admin
list or an error message; it is decrypted only to build the R2 request body.

Bidder identity is never stored: the standing intake schema has no field for it,
so anything beyond the whitelisted aggregate is dropped at the boundary.
"""
import uuid

from sqlalchemy import JSON, Boolean, Column, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from app.models.utc_datetime import UTCDateTime

from .db import EventsRelayBase


def _uuid() -> str:
    return str(uuid.uuid4())


# ── delivery lifecycle ────────────────────────────────────────────────────────
# HELD    = the company's switch was OFF; nothing was sent.
# PENDING = about to be sent.
# SENT    = the receiver accepted it (2xx; for a win, outcome created/updated/unchanged).
# FAILED  = refused or unreachable; ``last_error`` says why, Retry re-sends it.
DELIVERY_HELD = "HELD"
DELIVERY_PENDING = "PENDING"
DELIVERY_SENT = "SENT"
DELIVERY_FAILED = "FAILED"
DELIVERY_STATUSES = (DELIVERY_HELD, DELIVERY_PENDING, DELIVERY_SENT, DELIVERY_FAILED)

KIND_EVENT_CHANGED = "event.changed"  # CRM signal -> SS reads R1 -> EcoHub
KIND_WIN = "win"  # EcoHub -> SS -> CRM wins intake (R2)
DELIVERY_KINDS = (KIND_EVENT_CHANGED, KIND_WIN)

WIN_STATUSES = ("won", "paid", "lapsed")


class EvCompanyMap(EventsRelayBase):
    """One CRM company code mapped to this tenant (the company -> tenant map).

    An explicit row a person creates - nothing is matched by name. The CRM
    stores no tenant ids, so several tenants may map the same company code; a
    signal is delivered to every mapped tenant whose CRM connection's signing
    secret verifies it.

    ``ecohub_secret_enc`` is minted by SS, shown once: SS signs what it sends
    EcoHub with it, and EcoHub signs its standing / wins calls with it.
    Both switches are OFF by default: OFF = recorded as HELD, nothing sent.
    """

    __tablename__ = "ev_company_map"
    __table_args__ = (
        UniqueConstraint("tenant_id", "company_code", name="uq_ev_map_tenant_company"),
        Index("ix_ev_map_company", "company_code"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    company_code = Column(String, nullable=False)
    ecohub_url = Column(String, nullable=False, default="")
    ecohub_secret_enc = Column(Text, nullable=False)
    send_to_ecohub = Column(Boolean, nullable=False, default=False, server_default="false")
    send_wins_to_crm = Column(Boolean, nullable=False, default=False, server_default="false")
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(UTCDateTime(), server_default=func.now(), onupdate=func.now())


class EvSignal(EventsRelayBase):
    """A CRM ``event.changed`` signal seen by this tenant - dedupe on its id."""

    __tablename__ = "ev_signal"
    __table_args__ = (UniqueConstraint("tenant_id", "signal_id", name="uq_ev_signal"),)

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    signal_id = Column(String, nullable=False)
    company_code = Column(String, nullable=False)
    event_code = Column(String, nullable=False)
    received_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)


class EvStanding(EventsRelayBase):
    """The live standing of one event as EcoHub last pushed it (aggregates only)."""

    __tablename__ = "ev_standing"
    __table_args__ = (
        UniqueConstraint("tenant_id", "company_code", "event_code", name="uq_ev_standing"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    company_code = Column(String, nullable=False)
    event_code = Column(String, nullable=False)
    items_json = Column(JSON(none_as_null=True), nullable=False, default=list)
    as_of = Column(UTCDateTime(), nullable=False)
    updated_at = Column(UTCDateTime(), server_default=func.now(), onupdate=func.now())


class EvWin(EventsRelayBase):
    """One won line, idempotent on EcoHub's order ref. Holds the CURRENT state;
    a send always reads it fresh, so a retry never sends a stale status."""

    __tablename__ = "ev_win"
    __table_args__ = (
        UniqueConstraint("tenant_id", "company_code", "order_ref", name="uq_ev_win_order"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    company_code = Column(String, nullable=False)
    event_code = Column(String, nullable=False)
    order_ref = Column(String, nullable=False)
    product_code = Column(String, nullable=False)
    qty = Column(String, nullable=False)  # "1.0000" - contract: 4 places, string
    price = Column(String, nullable=False)  # "130.00" - contract: 2 places, string
    status = Column(String, nullable=False)  # won | paid | lapsed
    won_at = Column(String, nullable=False)  # ISO 8601 with offset, as received
    paid_at = Column(String, nullable=True)
    lapsed_at = Column(String, nullable=True)
    winner_enc = Column(Text, nullable=False)  # Fernet {"name","phone"}
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
    updated_at = Column(UTCDateTime(), server_default=func.now(), onupdate=func.now())


class EvDelivery(EventsRelayBase):
    """One outbound send and its outcome. Never holds personal data."""

    __tablename__ = "ev_delivery"
    __table_args__ = (
        Index("ix_ev_delivery_scope", "tenant_id", "map_id"),
        Index("ix_ev_delivery_status", "tenant_id", "status"),
        Index("ix_ev_delivery_order", "tenant_id", "map_id", "order_ref"),
    )

    id = Column(String, primary_key=True, default=_uuid)
    tenant_id = Column(String, nullable=False, index=True)
    map_id = Column(String, nullable=False)
    kind = Column(String, nullable=False)
    event_code = Column(String, nullable=False)
    signal_id = Column(String, nullable=True)  # event.changed only
    order_ref = Column(String, nullable=True)  # win only
    status = Column(String, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String, nullable=True)
    last_attempt_at = Column(UTCDateTime(), nullable=True)
    sent_at = Column(UTCDateTime(), nullable=True)
    created_at = Column(UTCDateTime(), server_default=func.now(), nullable=False)
