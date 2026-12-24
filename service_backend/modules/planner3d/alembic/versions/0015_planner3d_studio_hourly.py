"""planner3d: designs one connection may start per hour on the public designer page (DESIGNER-3D-FINISH S6, crew s49).

``p3_settings.studio_hourly_starts`` (NOT NULL, default 30): existing rows get the default. Idempotent.

Revision ID: 0015_planner3d_studio_hourly   (28 chars <= 32)
Revises: 0014_planner3d_studio_guests
Create Date: 2026-12-25
"""

from __future__ import annotations

from alembic import op

revision = "0015_planner3d_studio_hourly"
down_revision = "0014_planner3d_studio_guests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS studio_hourly_starts INTEGER NOT NULL DEFAULT 30'))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_settings DROP COLUMN IF EXISTS studio_hourly_starts'))
