"""planner3d: the settings history keeps which connection a row names (F1165), so the name can link to it.

``p3_settings_event.old_connection_id`` / ``new_connection_id``. Existing rows hold only the name: they get the
id when exactly one Gemini connection of the same tenant has that name, else stay without a link. Idempotent.

Revision ID: 0017_planner3d_history_links   (28 chars <= 32)
Revises: 0016_planner3d_studio_hourly
Create Date: 2026-12-25
"""

from __future__ import annotations

from alembic import op

revision = "0017_planner3d_history_links"
down_revision = "0016_planner3d_studio_hourly"
branch_labels = None
depends_on = None

COLUMNS = (("old_connection_id", "old_value"), ("new_connection_id", "new_value"))


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    bind = op.get_bind()
    for column, name in COLUMNS:
        bind.execute(text(f'ALTER TABLE "{s}".p3_settings_event ADD COLUMN IF NOT EXISTS {column} VARCHAR'))
        bind.execute(text(
            f'UPDATE "{s}".p3_settings_event e SET {column} = c.id FROM ('
            " SELECT tenant_id, name, min(id) AS id FROM public.connections"
            " WHERE provider = 'gemini' GROUP BY tenant_id, name HAVING count(*) = 1"
            f") c WHERE e.{column} IS NULL AND e.action = 'Gemini connection'"
            f" AND c.tenant_id = e.tenant_id AND c.name = e.{name}"
        ))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    for column, _ in COLUMNS:
        op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_settings_event DROP COLUMN IF EXISTS {column}'))
