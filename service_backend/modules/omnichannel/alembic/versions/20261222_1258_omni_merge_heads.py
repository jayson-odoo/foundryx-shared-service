"""omnichannel - merge the two heads that both sit on 0033.

``0034_omni_host_connections`` (the signed host step) and the 0034/0035 pair
from the Meta ad referral and run-retention work each extend 0033, leaving two
heads, so ``alembic upgrade head`` would abort with "Multiple head revisions".
This no-op revision joins them. It alters no schema.

Revision ID: 20261222_1258_omni_merge_heads
Revises: 0034_omni_host_connections, 0035_omni_msg_referral
Create Date: 2026-12-22
"""

# revision identifiers, used by Alembic.
revision = "20261222_1258_omni_merge_heads"
down_revision = ("0034_omni_host_connections", "0035_omni_msg_referral")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op - this revision only reconciles the two heads."""
    pass


def downgrade() -> None:
    """No-op."""
    pass
