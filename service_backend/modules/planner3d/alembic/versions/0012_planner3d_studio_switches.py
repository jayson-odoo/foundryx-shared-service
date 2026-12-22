"""planner3d: the designer studio's two switches (DESIGNER-3D-FINISH S2).

``p3_settings.studio_staff_enabled`` and ``p3_settings.studio_public_enabled`` (NOT NULL, default false): the
studio was never hosted, so every existing tenant starts with both OFF and there is nothing to backfill.

Idempotent (``IF NOT EXISTS``).

Revision ID: 0012_planner3d_studio_switches   (30 chars <= 32)
Revises: 0011_planner3d_studio_leads
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0012_planner3d_studio_switches"
down_revision = "0011_planner3d_studio_leads"
branch_labels = None
depends_on = None

COLUMNS = ("studio_staff_enabled", "studio_public_enabled")


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    for column in COLUMNS:
        op.get_bind().execute(
            text(
                f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_settings ADD COLUMN IF NOT EXISTS '
                f"{column} BOOLEAN NOT NULL DEFAULT false"
            )
        )


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    for column in COLUMNS:
        op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_settings DROP COLUMN IF EXISTS {column}'))
