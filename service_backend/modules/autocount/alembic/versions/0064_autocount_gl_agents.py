"""GL journal lines feed carries debtor and salesperson (SALES-CN-AGENT-8DEC)

Contract 2.21: each ``gl_journal_lines`` line may carry ``debtor_code`` and
``agent_code``. This migration runs ``backfill_gl_journal_agents``
(``modules/autocount/backfill.py``) for every ``gl_journal_lines`` task across
every tenant: stored queries still on the stock 0.35.0 texts move onto the
debtor / agent preset, and every task gets the four line rows the new columns
map to. A hand-edited task keeps its queries with one WARNING.

Pure DATA, no column added; does not commit (Alembic's transaction owns that).

Revision ID: 0064_autocount_gl_agents   (25 chars <= 32)
Revises: 0063_autocount_gl_ar_notes
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

from modules.autocount.backfill import backfill_gl_journal_agents

revision: str = "0064_autocount_gl_agents"
down_revision: Union[str, Sequence[str], None] = "0063_autocount_gl_ar_notes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    backfill_gl_journal_agents(bind, schema="app_autocount")


def downgrade() -> None:
    # A rewritten query / added row is ordinary operator-editable state once written.
    pass
