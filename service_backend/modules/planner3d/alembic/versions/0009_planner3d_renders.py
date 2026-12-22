"""planner3d: render after Save (PLANNER-3D-PUB-S5).

Additive only:

- ``p3_design_capture``: the capture PNGs of a saved revision (contract 3.4 / 7.3).
- ``p3_job.design_id`` / ``design_revision`` / ``view`` (nullable) + index ``(tenant_id, design_id)``:
  old jobs belong to no design, so NULL is their true value and no backfill is needed.
- ``p3_settings.public_renders_per_design`` (3), ``public_daily_renders`` (20),
  ``stub_renders_on_public_page`` (false): NOT NULL with server defaults, so existing rows get the
  contract defaults without a separate backfill.

Idempotent (``IF NOT EXISTS`` / ``checkfirst``).

Revision ID: 0009_planner3d_renders   (22 chars <= 32)
Revises: 0008_planner3d_designs
Create Date: 2026-12-05
"""

from __future__ import annotations

from alembic import op

revision = "0009_planner3d_renders"
down_revision = "0008_planner3d_designs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.db import PLANNER3D_SCHEMA, Planner3dBase

    bind = op.get_bind()
    s = PLANNER3D_SCHEMA
    for ddl in (
        f'ALTER TABLE "{s}".p3_job ADD COLUMN IF NOT EXISTS design_id VARCHAR(64)',
        f'ALTER TABLE "{s}".p3_job ADD COLUMN IF NOT EXISTS design_revision INTEGER',
        f'ALTER TABLE "{s}".p3_job ADD COLUMN IF NOT EXISTS view VARCHAR(16)',
        f'CREATE INDEX IF NOT EXISTS ix_p3_job_design ON "{s}".p3_job (tenant_id, design_id)',
        f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS '
        "public_renders_per_design INTEGER NOT NULL DEFAULT 3",
        f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS '
        "public_daily_renders INTEGER NOT NULL DEFAULT 20",
        f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS '
        "stub_renders_on_public_page BOOLEAN NOT NULL DEFAULT false",
    ):
        bind.execute(text(ddl))
    Planner3dBase.metadata.create_all(
        bind=bind, tables=[Planner3dBase.metadata.tables[f"{s}.p3_design_capture"]], checkfirst=True
    )


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    bind = op.get_bind()
    bind.execute(text(f'DROP TABLE IF EXISTS "{s}".p3_design_capture'))
    bind.execute(text(f'DROP INDEX IF EXISTS "{s}".ix_p3_job_design'))
    for col in ("design_id", "design_revision", "view"):
        bind.execute(text(f'ALTER TABLE "{s}".p3_job DROP COLUMN IF EXISTS {col}'))
    for col in ("public_renders_per_design", "public_daily_renders", "stub_renders_on_public_page"):
        bind.execute(text(f'ALTER TABLE "{s}".p3_settings DROP COLUMN IF EXISTS {col}'))
