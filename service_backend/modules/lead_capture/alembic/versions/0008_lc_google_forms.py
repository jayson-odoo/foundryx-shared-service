"""Google Forms as a lead source.

Additive only:
- ``lc_lead.is_backfill``: the lead came from ``import-existing``; every
  existing lead is false.
- ``lc_source.account_email`` (who signed in), ``problem_json`` (a source that
  still receives leads but needs a person), ``import_requested_at`` /
  ``import_started_at`` (an import of old answers and its claim). All null on
  existing sources.
- ``lc_connect_session.channel`` / ``stop_after`` and the Google Forms sign-in
  (Fernet), the same shape as the Facebook and Google Ads pairs. A session
  lives 30 minutes, so no backfill is needed.

Idempotent; Postgres-only.

Revision ID: 0008_lc_google_forms
Revises: 0007_lc_lead_clean_up_idx
Create Date: 2026-12-22
"""

from __future__ import annotations
from alembic import op

revision = "0008_lc_google_forms"
down_revision = "0007_lc_lead_clean_up_idx"
branch_labels = None
depends_on = None

_SCHEMA = '"app_lead_capture"'
_COLUMNS = (
    ("lc_lead", "is_backfill", "BOOLEAN NOT NULL DEFAULT false"),
    ("lc_source", "account_email", "VARCHAR(254)"),
    ("lc_source", "problem_json", "JSON"),
    ("lc_source", "import_requested_at", "TIMESTAMPTZ"),
    ("lc_source", "import_started_at", "TIMESTAMPTZ"),
    ("lc_connect_session", "channel", "VARCHAR(32)"),
    ("lc_connect_session", "stop_after", "VARCHAR(16)"),
    ("lc_connect_session", "google_forms_encrypted", "TEXT"),
    ("lc_connect_session", "google_forms_expires_at", "TIMESTAMPTZ"),
)


def upgrade() -> None:
    bind = op.get_bind()
    for table, column, kind in _COLUMNS:
        bind.exec_driver_sql(f"ALTER TABLE {_SCHEMA}.{table} ADD COLUMN IF NOT EXISTS {column} {kind}")


def downgrade() -> None:
    bind = op.get_bind()
    for table, column, _kind in reversed(_COLUMNS):
        bind.exec_driver_sql(f"ALTER TABLE {_SCHEMA}.{table} DROP COLUMN IF EXISTS {column}")
