"""events_relay baseline - the module's tables (connector v1)

Revision ID: 0001_events_relay_baseline
Revises:
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

import app.models.utc_datetime  # noqa: F401
from app.models.utc_datetime import UTCDateTime

revision: str = "0001_events_relay_baseline"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

S = "app_events_relay"


def upgrade() -> None:
    op.create_table(
        "ev_company_map",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False, index=True),
        sa.Column("company_code", sa.String(), nullable=False),
        sa.Column("ecohub_url", sa.String(), nullable=False),
        sa.Column("ecohub_secret_enc", sa.Text(), nullable=False),
        sa.Column("send_to_ecohub", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("send_wins_to_crm", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "company_code", name="uq_ev_map_tenant_company"),
        schema=S,
    )
    op.create_index("ix_ev_map_company", "ev_company_map", ["company_code"], schema=S)
    op.create_table(
        "ev_signal",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False, index=True),
        sa.Column("signal_id", sa.String(), nullable=False),
        sa.Column("company_code", sa.String(), nullable=False),
        sa.Column("event_code", sa.String(), nullable=False),
        sa.Column("received_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tenant_id", "signal_id", name="uq_ev_signal"),
        schema=S,
    )
    op.create_table(
        "ev_standing",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False, index=True),
        sa.Column("company_code", sa.String(), nullable=False),
        sa.Column("event_code", sa.String(), nullable=False),
        sa.Column("items_json", sa.JSON(none_as_null=True), nullable=False),
        sa.Column("as_of", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "company_code", "event_code", name="uq_ev_standing"),
        schema=S,
    )
    op.create_table(
        "ev_win",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False, index=True),
        sa.Column("company_code", sa.String(), nullable=False),
        sa.Column("event_code", sa.String(), nullable=False),
        sa.Column("order_ref", sa.String(), nullable=False),
        sa.Column("product_code", sa.String(), nullable=False),
        sa.Column("qty", sa.String(), nullable=False),
        sa.Column("price", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("won_at", sa.String(), nullable=False),
        sa.Column("paid_at", sa.String(), nullable=True),
        sa.Column("lapsed_at", sa.String(), nullable=True),
        sa.Column("winner_enc", sa.Text(), nullable=False),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "company_code", "order_ref", name="uq_ev_win_order"),
        schema=S,
    )
    op.create_table(
        "ev_delivery",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("tenant_id", sa.String(), nullable=False, index=True),
        sa.Column("map_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("event_code", sa.String(), nullable=False),
        sa.Column("signal_id", sa.String(), nullable=True),
        sa.Column("order_ref", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.String(), nullable=True),
        sa.Column("last_attempt_at", UTCDateTime(), nullable=True),
        sa.Column("sent_at", UTCDateTime(), nullable=True),
        sa.Column("created_at", UTCDateTime(), server_default=sa.func.now(), nullable=False),
        schema=S,
    )
    op.create_index("ix_ev_delivery_scope", "ev_delivery", ["tenant_id", "map_id"], schema=S)
    op.create_index("ix_ev_delivery_status", "ev_delivery", ["tenant_id", "status"], schema=S)
    op.create_index("ix_ev_delivery_order", "ev_delivery", ["tenant_id", "map_id", "order_ref"], schema=S)


def downgrade() -> None:
    for name in ("ev_delivery", "ev_win", "ev_standing", "ev_signal", "ev_company_map"):
        op.drop_table(name, schema=S)
