"""omnichannel - one shortcut per workspace, and the host's reference (#542).

Adds `quick_replies.created_by_ref` and `.shortcut_duplicate`, and a unique
index over the shortcut, letter case and one leading `/` ignored. Present duplicates keep their
text: the oldest row of a group stays as it is, the later ones are marked in
`shortcut_duplicate` and the index leaves them out. The new columns lock the
table until this migration commits, so no row arrives between the count and
the index. A version that does not know the columns keeps writing: both have a
database default. Idempotent guards.

Revision ID: 20261228_0700_omni_quick_replies
Revises: 20261228_0600_omni_key_items
Create Date: 2026-12-28
"""
import logging

from alembic import op
import sqlalchemy as sa

revision = "20261228_0700_omni_quick_replies"
down_revision = "20261228_0600_omni_key_items"
branch_labels = None
depends_on = None

SCHEMA = "app_omnichannel"
TABLE = "quick_replies"
INDEX = "uq_quick_replies_workspace_shortcut"
# What must be unique in a workspace: "/Hi" and "hi" are one shortcut.
KEY = "lower(CASE WHEN substr(shortcut, 1, 1) = '/' THEN substr(shortcut, 2) ELSE shortcut END)"

logger = logging.getLogger("foundryx.omnichannel.migration")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    present = {c["name"] for c in inspector.get_columns(TABLE, schema=SCHEMA)}
    if "created_by_ref" not in present:
        op.add_column(TABLE, sa.Column("created_by_ref", sa.String(100), nullable=True), schema=SCHEMA)
    if "shortcut_duplicate" not in present:
        op.add_column(
            TABLE,
            sa.Column("shortcut_duplicate", sa.Boolean(), server_default=sa.false(), nullable=False),
            schema=SCHEMA,
        )
    has_index = bind.execute(
        sa.text("SELECT 1 FROM pg_indexes WHERE schemaname = :s AND indexname = :i"),
        {"s": SCHEMA, "i": INDEX},
    ).first()
    if has_index:
        return
    groups, extra = bind.execute(
        sa.text(
            "SELECT count(*), coalesce(sum(n - 1), 0) FROM ("
            f'SELECT count(*) AS n FROM "{SCHEMA}".{TABLE} WHERE shortcut IS NOT NULL '
            f"GROUP BY workspace_id, {KEY} HAVING count(*) > 1) d"
        )
    ).one()
    logger.warning("quick replies: %s shortcut(s) used more than once, %s later row(s) marked", groups, extra)
    op.execute(
        f'UPDATE "{SCHEMA}".{TABLE} q SET shortcut_duplicate = true FROM ('
        "SELECT id, row_number() OVER ("
        f"PARTITION BY workspace_id, {KEY} ORDER BY created_at, id) AS rn "
        f'FROM "{SCHEMA}".{TABLE} WHERE shortcut IS NOT NULL) r '
        "WHERE r.id = q.id AND r.rn > 1"
    )
    # md5: an index entry has a size limit, a present shortcut has none.
    op.execute(
        f'CREATE UNIQUE INDEX {INDEX} ON "{SCHEMA}".{TABLE} (workspace_id, md5({KEY})) '
        "WHERE shortcut IS NOT NULL AND NOT shortcut_duplicate"
    )


def downgrade() -> None:
    op.execute(f'DROP INDEX IF EXISTS "{SCHEMA}".{INDEX}')
    op.drop_column(TABLE, "shortcut_duplicate", schema=SCHEMA)
    op.drop_column(TABLE, "created_by_ref", schema=SCHEMA)
