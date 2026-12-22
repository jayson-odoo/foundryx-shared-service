"""planner3d: public bathroom planner, slice 1 (PLANNER-3D-PUBLIC-S1).

- ``p3_settings.public_planner_enabled`` (NOT NULL, default false): every existing tenant
  keeps the public page OFF until staff turn it on, so no backfill beyond the default.
- ``p3_company``: the company codes that name a public planner page (contract 7.1).

Idempotent (``IF NOT EXISTS`` / ``checkfirst``).

Revision ID: 0007_planner3d_public_planner   (29 chars <= 32)
Revises: 0006_planner3d_retire_gpu_engine
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0007_planner3d_public_planner"
down_revision = "0006_planner3d_retire_gpu_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.db import PLANNER3D_SCHEMA, Planner3dBase

    bind = op.get_bind()
    s = PLANNER3D_SCHEMA
    bind.execute(
        text(
            f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS '
            "public_planner_enabled BOOLEAN NOT NULL DEFAULT false"
        )
    )
    Planner3dBase.metadata.create_all(
        bind=bind, tables=[Planner3dBase.metadata.tables[f"{s}.p3_company"]], checkfirst=True
    )


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".p3_company'))
    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_settings DROP COLUMN IF EXISTS public_planner_enabled'))
