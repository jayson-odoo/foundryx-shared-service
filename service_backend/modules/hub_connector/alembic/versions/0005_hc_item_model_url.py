"""hub_connector: carry a product's 3D model link to hubs (R78).

Additive only, safe to re-run: one nullable ``model_url`` on ``hc_items``.
No backfill: NULL = no 3D model, which is the truth for every existing row
until the CRM sends ``model.ready`` (or the next sync reads the link). The
hub view adds ``model`` only when set, so existing rows re-send nothing.

Revision ID: 0005_hc_item_model_url
Revises: 0004_hc_events
Create Date: 2026-12-13
"""

from __future__ import annotations
from alembic import op

revision = "0005_hc_item_model_url"
down_revision = "0004_hc_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA

    op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_items ADD COLUMN IF NOT EXISTS model_url VARCHAR(2048)")


def downgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA

    op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_items DROP COLUMN IF EXISTS model_url")
