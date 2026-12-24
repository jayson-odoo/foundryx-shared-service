"""planner3d: the CRM quotation a studio design was sent to (DESIGNER-3D-FINISH S4).

``p3_studio_design.quotation_json`` (nullable): number, status, total and version of the last Send. Send never worked
before this, so no design has one and there is nothing to backfill.

Idempotent (``IF NOT EXISTS``).

Revision ID: 0013_planner3d_studio_quotation   (31 chars <= 32)
Revises: 0012_planner3d_studio_switches
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0013_planner3d_studio_quotation"
down_revision = "0012_planner3d_studio_switches"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_studio_design ADD COLUMN IF NOT EXISTS quotation_json JSON'))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_studio_design DROP COLUMN IF EXISTS quotation_json'))
