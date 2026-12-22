"""hub_connector: incremental CRM pull + configurable interval + run claim.

Additive only: five nullable/defaulted columns on ``hc_sync_state``
(``ADD COLUMN IF NOT EXISTS``, safe to re-run). Existing rows need no
backfill: a NULL watermark makes the next run a full pull, a NULL interval
reads as the 10 minute default, a NULL claim means "not running".

Revision ID: 0002_hc_sync_incremental
Revises: 0001_hub_connector_init
Create Date: 2026-11-30
"""

from __future__ import annotations
from alembic import op

revision = "0002_hc_sync_incremental"
down_revision = "0001_hub_connector_init"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("watermark", "TIMESTAMP WITH TIME ZONE"),
    ("last_full_at", "TIMESTAMP WITH TIME ZONE"),
    ("feed_fingerprint", "VARCHAR(64)"),
    ("running_since", "TIMESTAMP WITH TIME ZONE"),
    ("interval_minutes", "INTEGER"),
)


def upgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA

    for name, kind in _COLUMNS:
        op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_sync_state ADD COLUMN IF NOT EXISTS {name} {kind}")


def downgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA

    for name, _ in reversed(_COLUMNS):
        op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_sync_state DROP COLUMN IF EXISTS {name}")
