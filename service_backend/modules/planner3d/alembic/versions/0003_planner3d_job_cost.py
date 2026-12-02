"""planner3d job cost (SS-PLANNER3D-JOBS-LIST): p3_job.cost_usd + backfill from
the stored candidate reports. Additive, idempotent.

The backfill runs on Alembic's OWN connection inside a SAVEPOINT session
(``join_transaction_mode="create_savepoint"``): ``session.commit()`` only releases
the savepoint, so it never COMMITs Alembic's transaction mid-run (the
storage-migration lesson in CLAUDE.md), and it sees the column added just above.

Chained AFTER the planner3d tip on main (0006_planner3d_retire_gpu_engine; 0004-0006
landed on main first, so this one is re-pointed to keep a single head). 0004 already adds ``cost_usd`` with
IF NOT EXISTS; this revision's ADD COLUMN is a no-op then, and its job is the
backfill of jobs whose cost is still NULL (an engine-set cost is never touched).

Revision ID: 0003_planner3d_job_cost
Revises: 0006_planner3d_retire_gpu_engine
Create Date: 2026-12-01
"""

from __future__ import annotations
from alembic import op

revision = "0003_planner3d_job_cost"
down_revision = "0006_planner3d_retire_gpu_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from modules.planner3d.db import PLANNER3D_SCHEMA
    from modules.planner3d.services.job_service import backfill_costs

    bind = op.get_bind()
    bind.execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_job ADD COLUMN IF NOT EXISTS cost_usd DOUBLE PRECISION'))
    session = Session(bind=bind, join_transaction_mode="create_savepoint")
    try:
        backfill_costs(session)
        session.commit()
    finally:
        session.close()


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA

    op.get_bind().execute(text(f'ALTER TABLE "{PLANNER3D_SCHEMA}".p3_job DROP COLUMN IF EXISTS cost_usd'))
