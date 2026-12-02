"""planner3d: retire the GPU / TripoSR model engine (SS-PLANNER3D-REMOVE-GPU-ENGINE,
owner 2 Dec). Data only, idempotent:

- every ``p3_settings`` row with a Model engine other than Claude -> ``claude``;
- every QUEUED model job not stamped ``claude`` (``gpu`` or NULL) -> ``claude``, so the
  in-SS Claude worker claims it. Those jobs now run under the tenant's Claude spend caps
  (per job + monthly) and need its Anthropic connection; without one they fail with the
  existing "no API key" message.

Running and finished jobs keep their ``engine`` label (history); render / convert jobs
(Mac pull worker) are never touched. The ``engine`` column stays.

Reverse: ``downgrade`` is a no-op by design (the GPU engine no longer exists in code, so
restoring ``gpu`` stamps would strand jobs again). A row-level undo is possible only from
the log line this step writes (moved job ids) and a backup; there is no automatic one.

Revision ID: 0006_planner3d_retire_gpu_engine   (32 chars <= 32)
Revises: 0005_planner3d_engine_restamp
Create Date: 2026-12-02
"""

from __future__ import annotations

from alembic import op

revision = "0006_planner3d_retire_gpu_engine"
down_revision = "0005_planner3d_engine_restamp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy.orm import Session

    from modules.planner3d import models  # noqa: F401
    from modules.planner3d.services.settings_service import retire_gpu_engine

    # Same pattern as 0004/0005: a savepoint on Alembic's own connection, never a real COMMIT.
    session = Session(bind=op.get_bind(), join_transaction_mode="create_savepoint")
    try:
        retire_gpu_engine(session)
        session.commit()
    finally:
        session.close()


def downgrade() -> None:
    # data step only: the dropped engine's stamps are not restored (see the docstring)
    pass
