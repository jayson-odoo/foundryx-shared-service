"""planner3d: "AI room pictures" switch and its Gemini connection (DESIGNER-3D-AI-RENDER).

``p3_settings.studio_pictures_enabled`` is false on every existing row (nothing to backfill: off is the rule until
staff turn it on). ``gemini_connection_id`` points at a core ``connections`` row; the key stays there.

Idempotent (``IF NOT EXISTS``).

Revision ID: 0014_planner3d_ai_pictures   (26 chars <= 32)
Revises: 0013_planner3d_studio_quotation
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import op

revision = "0014_planner3d_ai_pictures"
down_revision = "0013_planner3d_studio_quotation"
branch_labels = None
depends_on = None

COLUMNS = (("studio_pictures_enabled", "BOOLEAN NOT NULL DEFAULT false"), ("gemini_connection_id", "VARCHAR"))


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    for column, kind in COLUMNS:
        op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_settings ADD COLUMN IF NOT EXISTS {column} {kind}'))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    for column, _ in COLUMNS:
        op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_settings DROP COLUMN IF EXISTS {column}'))
