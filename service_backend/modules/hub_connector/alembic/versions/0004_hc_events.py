"""hub_connector: Events E2 (connector v1) - CRM events passed to hubs.

Additive only, safe to re-run: two switches on ``hc_hubs`` (both default OFF,
so every existing hub keeps sending nothing new), ``subject_code`` on
``hc_deliveries`` (NULL for every existing availability delivery), and three
NEW tables created with checkfirst. No backfill is needed: no existing row has
event data, and the switch defaults are the intended state for existing hubs.

Revision ID: 0004_hc_events
Revises: 0003_hc_pull_changes
Create Date: 2026-12-04
"""

from __future__ import annotations
from alembic import op

revision = "0004_hc_events"
down_revision = "0003_hc_pull_changes"
branch_labels = None
depends_on = None

_TABLES = ("hc_event_signals", "hc_event_standings", "hc_event_wins")
_HUB_COLUMNS = ("send_events", "send_wins")


def _tables():
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA, HubConnectorBase
    from modules.hub_connector import models  # noqa: F401

    return [HubConnectorBase.metadata.tables[f"{HUB_CONNECTOR_SCHEMA}.{name}"] for name in _TABLES]


def upgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA, HubConnectorBase

    for name in _HUB_COLUMNS:
        op.execute(
            f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_hubs ADD COLUMN IF NOT EXISTS {name} BOOLEAN NOT NULL DEFAULT false"
        )
    op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_deliveries ADD COLUMN IF NOT EXISTS subject_code VARCHAR(64)")
    HubConnectorBase.metadata.create_all(bind=op.get_bind(), tables=_tables(), checkfirst=True)


def downgrade() -> None:
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA, HubConnectorBase

    HubConnectorBase.metadata.drop_all(bind=op.get_bind(), tables=_tables(), checkfirst=True)
    op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_deliveries DROP COLUMN IF EXISTS subject_code")
    for name in _HUB_COLUMNS:
        op.execute(f"ALTER TABLE {HUB_CONNECTOR_SCHEMA}.hc_hubs DROP COLUMN IF EXISTS {name}")
