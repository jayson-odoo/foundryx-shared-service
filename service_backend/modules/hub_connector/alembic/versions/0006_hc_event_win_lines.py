"""hub_connector: one event win per order LINE, with its sales channel.

``hc_event_wins`` was unique on (tenant_id, order_ref), so line 2 of an order
overwrote line 1. It becomes unique on (tenant_id, order_ref, product_code):
existing rows were unique on a subset of the new key, so the swap cannot
collide. A nullable ``channel`` column is added and every existing row is
backfilled to ``bidding`` (before this, every win came from an auction).
Safe to re-run.

Revision ID: 0006_hc_event_win_lines
Revises: 0005_hc_item_model_url
Create Date: 2026-12-18
"""

from __future__ import annotations
from alembic import op

revision = "0006_hc_event_win_lines"
down_revision = "0005_hc_item_model_url"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA as S

    op.execute(f"ALTER TABLE {S}.hc_event_wins ADD COLUMN IF NOT EXISTS channel VARCHAR(16)")
    op.execute(f"UPDATE {S}.hc_event_wins SET channel = 'bidding' WHERE channel IS NULL")
    op.execute(f"ALTER TABLE {S}.hc_event_wins DROP CONSTRAINT IF EXISTS uq_hc_event_wins_tenant_order")
    op.execute(f"ALTER TABLE {S}.hc_event_wins DROP CONSTRAINT IF EXISTS uq_hc_event_wins_tenant_line")
    op.execute(
        f"ALTER TABLE {S}.hc_event_wins ADD CONSTRAINT uq_hc_event_wins_tenant_line "
        "UNIQUE (tenant_id, order_ref, product_code)"
    )


def downgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA as S

    # Narrowing the key fails if an order now has several lines; that is the truth.
    op.execute(f"ALTER TABLE {S}.hc_event_wins DROP CONSTRAINT IF EXISTS uq_hc_event_wins_tenant_line")
    op.execute(
        f"ALTER TABLE {S}.hc_event_wins ADD CONSTRAINT uq_hc_event_wins_tenant_order UNIQUE (tenant_id, order_ref)"
    )
    op.execute(f"ALTER TABLE {S}.hc_event_wins DROP COLUMN IF EXISTS channel")
