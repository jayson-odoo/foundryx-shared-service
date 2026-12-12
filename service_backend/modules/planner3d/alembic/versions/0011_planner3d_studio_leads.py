"""planner3d: designer studio opened from a CRM lead (ECOHUB-DESIGNER-FORK, plan planner3d-studio s3).

Additive only, no backfill:

- ``p3_studio_lead``: CRM leads the studio was opened from (what the ticket carried).
- ``p3_studio_ticket.lead_json``: the lead a ticket carries (nullable; old tickets have none).

Idempotent (``checkfirst`` / ``IF NOT EXISTS``).

Revision ID: 0011_planner3d_studio_leads   (27 chars <= 32)
Revises: 0010_planner3d_studio
Create Date: 2026-12-08
"""

from __future__ import annotations

from alembic import op

revision = "0011_planner3d_studio_leads"
down_revision = "0010_planner3d_studio"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.db import PLANNER3D_SCHEMA, Planner3dBase

    s = PLANNER3D_SCHEMA
    Planner3dBase.metadata.create_all(
        bind=op.get_bind(), tables=[Planner3dBase.metadata.tables[f"{s}.p3_studio_lead"]], checkfirst=True
    )
    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_studio_ticket ADD COLUMN IF NOT EXISTS lead_json JSON'))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_studio_ticket DROP COLUMN IF EXISTS lead_json'))
    op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".p3_studio_lead'))
