"""planner3d: public planner Save, lead and share link (PLANNER-3D-PUB-S3).

Additive only:

- ``p3_design``: designs saved from the public planner (contract 7.3).
- ``p3_settings.public_daily_saves`` (NOT NULL, server default 200): existing rows get the
  contract default through the server default, so no separate backfill is needed.

Idempotent (``IF NOT EXISTS`` / ``checkfirst``).

Revision ID: 0008_planner3d_designs   (22 chars <= 32)
Revises: 0003_planner3d_job_cost (chained after the job-cost revision from #372 so planner3d keeps a single head)
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0008_planner3d_designs"
down_revision = "0003_planner3d_job_cost"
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
            "public_daily_saves INTEGER NOT NULL DEFAULT 200"
        )
    )
    Planner3dBase.metadata.create_all(
        bind=bind, tables=[Planner3dBase.metadata.tables[f"{s}.p3_design"]], checkfirst=True
    )


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".p3_design'))
    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_settings DROP COLUMN IF EXISTS public_daily_saves'))
