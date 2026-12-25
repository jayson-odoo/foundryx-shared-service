"""planner3d: guest designs of the public designer page (DESIGNER-3D-FINISH S6, BL-SS-384).

- ``p3_studio_design.guest`` (NOT NULL, default false) replaces the ``guest:`` prefix of ``created_by_ref`` as the mark of
  a guest design. Backfill: rows with the prefix become true.
- ``p3_studio_design.planner_code`` (nullable): the salesperson code on the public link. No design has one yet.
- ``p3_studio_design.person_encrypted`` and ``consent_json`` (nullable): the visitor's details, once sent.
- ``p3_studio_design.handover_json`` (nullable): what the visitor keeps seeing once a salesperson works on the design. No
  backfill: the public page was never switched on, so no guest design has a lead yet.
- ``p3_settings.studio_daily_starts`` (NOT NULL, default 200): existing rows get the default.

Idempotent (``IF NOT EXISTS``; the backfill only turns rows on).

Revision ID: 0014_planner3d_studio_guests   (28 chars <= 32)
Revises: 0013_planner3d_studio_quotation
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0014_planner3d_studio_guests"
down_revision = "0013_planner3d_studio_quotation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    bind = op.get_bind()
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design ADD COLUMN IF NOT EXISTS guest BOOLEAN NOT NULL DEFAULT false'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design ADD COLUMN IF NOT EXISTS planner_code VARCHAR(64)'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design ADD COLUMN IF NOT EXISTS person_encrypted TEXT'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design ADD COLUMN IF NOT EXISTS consent_json JSON'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design ADD COLUMN IF NOT EXISTS handover_json JSON'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_settings ADD COLUMN IF NOT EXISTS studio_daily_starts INTEGER NOT NULL DEFAULT 200'))
    bind.execute(text(f"UPDATE \"{s}\".p3_studio_design SET guest = true WHERE NOT guest AND created_by_ref LIKE 'guest:%'"))


def downgrade() -> None:
    from sqlalchemy import text

    from modules.planner3d.db import PLANNER3D_SCHEMA as s

    bind = op.get_bind()
    bind.execute(text(f'ALTER TABLE "{s}".p3_settings DROP COLUMN IF EXISTS studio_daily_starts'))
    for column in ("handover_json", "consent_json", "person_encrypted", "planner_code"):
        bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design DROP COLUMN IF EXISTS {column}'))
    bind.execute(text(f'ALTER TABLE "{s}".p3_studio_design DROP COLUMN IF EXISTS guest'))
