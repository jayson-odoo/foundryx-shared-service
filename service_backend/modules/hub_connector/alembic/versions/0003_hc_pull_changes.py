"""hub_connector: change tracking for the pull API's ``updated_since``.

Additive only: two NEW tables (``hc_view_states``, ``hc_pull_states``),
created with checkfirst, so a re-run is a no-op. No backfill is needed: a
customer's state is built on its first ``updated_since`` pull, and that first
answer says ``full_resync_required: true`` (its tracking starts then).

Revision ID: 0003_hc_pull_changes
Revises: 0002_hc_sync_incremental
Create Date: 2026-12-02
"""

from __future__ import annotations
from alembic import op

revision = "0003_hc_pull_changes"
down_revision = "0002_hc_sync_incremental"
branch_labels = None
depends_on = None

_TABLES = ("hc_view_states", "hc_pull_states")


def _tables():
    from modules.hub_connector.db import HUB_CONNECTOR_SCHEMA, HubConnectorBase
    from modules.hub_connector import models  # noqa: F401

    return [HubConnectorBase.metadata.tables[f"{HUB_CONNECTOR_SCHEMA}.{name}"] for name in _TABLES]


def upgrade() -> None:
    from modules.hub_connector.db import HubConnectorBase

    HubConnectorBase.metadata.create_all(bind=op.get_bind(), tables=_tables(), checkfirst=True)


def downgrade() -> None:
    from modules.hub_connector.db import HubConnectorBase

    HubConnectorBase.metadata.drop_all(bind=op.get_bind(), tables=_tables(), checkfirst=True)
