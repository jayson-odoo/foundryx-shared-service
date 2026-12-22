"""planner3d: designer studio adapter (ECOHUB-DESIGNER-FORK, plan planner3d-studio s1).

Additive only: three new tables, no change to an existing one, so no backfill.

- ``p3_studio_ticket``: one-time launch tickets (sha256 only).
- ``p3_studio_design``: designs made in the designer studio.
- ``p3_studio_design_version``: frozen versions of those designs.

Idempotent (``checkfirst``).

Revision ID: 0010_planner3d_studio   (21 chars <= 32)
Revises: 0009_planner3d_renders
Create Date: 2026-12-08
"""

from __future__ import annotations

from alembic import op

revision = "0010_planner3d_studio"
down_revision = "0009_planner3d_renders"
branch_labels = None
depends_on = None

TABLES = ("p3_studio_ticket", "p3_studio_design", "p3_studio_design_version")


def upgrade() -> None:
    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.db import PLANNER3D_SCHEMA, Planner3dBase

    s = PLANNER3D_SCHEMA
    Planner3dBase.metadata.create_all(
        bind=op.get_bind(), tables=[Planner3dBase.metadata.tables[f"{s}.{t}"] for t in TABLES], checkfirst=True
    )


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    for t in reversed(TABLES):
        op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".{t}'))
