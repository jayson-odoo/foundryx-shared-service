"""Join the two core heads of the inbox automation release.

``connection_events`` is already on main and ``wf_secrets_s1486`` comes with the
release; both follow ``foss27_outbox_link_mask``. No schema change.

Revision ID: wf_main_merge_1228
Revises: connection_events, wf_secrets_s1486
Create Date: 2026-12-28
"""

revision = "wf_main_merge_1228"
down_revision = ("connection_events", "wf_secrets_s1486")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
