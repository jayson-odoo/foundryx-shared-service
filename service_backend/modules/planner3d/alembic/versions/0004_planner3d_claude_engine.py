"""planner3d Claude engine in Shared Service (SS-PLANNER3D-CLAUDE-WORKER): p3_settings
(model engine, Anthropic connection, spend caps), p3_job_run (Scheduled tasks list),
p3_job.usage_json, and the engine label
backfill (NULL -> gpu; Mac claude runs -> claude), and a GPU-worker settings row for every
tenant that already has the module (owner 1 Dec). Additive + idempotent.

``cost_usd`` is also added by 0003 (SS-PLANNER3D-JOBS-LIST, #372); repeated here with
IF NOT EXISTS so either deploy order is safe. Chained on 0002 while #372 is not on main;
whichever of the two lands second re-points its ``down_revision`` at the other (one head).
Since 0005 (SS-PLANNER3D-ENGINE-SWITCH-QUEUED) revises 0004, a later 0003 must revise
the current head (0005), not 0004, or there are two heads.

Revision ID: 0004_planner3d_claude_engine   (28 chars <= 32)
Revises: 0002_planner3d_s1_gateway
Create Date: 2026-12-01
"""

from __future__ import annotations

from alembic import op

revision = "0004_planner3d_claude_engine"
down_revision = "0002_planner3d_s1_gateway"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.db import PLANNER3D_SCHEMA, Planner3dBase
    from modules.planner3d.services.job_service import backfill_engine_labels
    from modules.planner3d.services.settings_service import keep_existing_tenants_on_gpu

    bind = op.get_bind()
    s = PLANNER3D_SCHEMA
    bind.execute(text(f'ALTER TABLE "{s}".p3_job ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_job ADD COLUMN IF NOT EXISTS usage_json JSON'))
    Planner3dBase.metadata.create_all(
        bind=bind,
        tables=[Planner3dBase.metadata.tables[f"{s}.{t}"] for t in ("p3_settings", "p3_job_run")],
        checkfirst=True,
    )
    # Same pattern as 0003: a savepoint on Alembic's own connection, never a real COMMIT.
    session = Session(bind=bind, join_transaction_mode="create_savepoint")
    try:
        backfill_engine_labels(session)
        # tenants that already have 3D Planner stay on the GPU worker until an admin
        # switches them to Claude (owner 1 Dec); new tenants default to Claude
        keep_existing_tenants_on_gpu(session)
        session.commit()
    finally:
        session.close()


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    s = PLANNER3D_SCHEMA
    op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".p3_settings'))
    op.get_bind().execute(text(f'DROP TABLE IF EXISTS "{s}".p3_job_run'))
    op.get_bind().execute(text(f'ALTER TABLE "{s}".p3_job DROP COLUMN IF EXISTS usage_json'))
