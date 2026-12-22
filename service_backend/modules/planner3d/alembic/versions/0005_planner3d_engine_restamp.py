"""planner3d one-off repair (SS-PLANNER3D-ENGINE-SWITCH-QUEUED): every queued model job
follows its tenant's current Model engine setting, as a settings save now does. A job
queued under the GPU worker before the tenant switched to Claude stayed queued forever
(each worker only claims its own engine). Data only, idempotent; running jobs untouched.

Revision ID: 0005_planner3d_engine_restamp   (29 chars <= 32)
Revises: 0004_planner3d_claude_engine
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0005_planner3d_engine_restamp"
down_revision = "0004_planner3d_claude_engine"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy.orm import Session

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.services.settings_service import restamp_all_queued

    # Same pattern as 0004: a savepoint on Alembic's own connection, never a real COMMIT.
    session = Session(bind=op.get_bind(), join_transaction_mode="create_savepoint")
    try:
        restamp_all_queued(session)
        session.commit()
    finally:
        session.close()


def downgrade() -> None:
    # data repair only: the old (stuck) engine stamps are not restored
    pass
