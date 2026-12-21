"""FOSS-27 migration steps for hashed link tokens (Postgres only).

FROZEN: applied migrations call these functions (core
``alembic/versions/foss27_link_token_hash.py`` and ideation
``0027_ideation_link_token_hash.py``). Never change what an existing call does;
a later release adds its own function.

Per token column ``<plain>`` this adds ``<plain>_hash`` (and ``<plain>_enc`` for
links shown again), makes ``<plain>`` nullable, backfills the hash in keyset
batches, and installs a trigger that hashes any plaintext still written by the
OLD code during a blue/green deploy (the old colour keeps serving while the new
one migrates). ``null_plain=True`` (links mailed once: invite/reset, email
change) also clears the plaintext, in the backfill and in the trigger.

Order: ``add_columns`` -> ``backfill`` -> ``add_indexes`` -> ``install_triggers``.
Everything runs on Alembic's own connection (``op.get_bind()``) and commits with
the migration: no side connection, no mid-run COMMIT (process-lessons: a side
commit corrupts ``alembic_version``). Batching bounds each statement; the row
locks of updated rows are held until the migration commits (stated in the PR).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence

import time

import sqlalchemy as sa

BATCH = 10_000
_HASH_SQL = "encode(sha256(convert_to({col}, 'UTF8')), 'hex')"


@dataclass(frozen=True)
class TokenColumn:
    table: str  # bare table name
    plain: str  # existing plaintext column
    reshown: bool  # True = also keep a Fernet-sealed copy (<plain>_enc)
    null_plain: bool  # True = clear the plaintext once hashed
    index_name: str  # unique index on <plain>_hash (matches the model)

    @property
    def hash_col(self) -> str:
        return f"{self.plain}_hash"

    @property
    def enc_col(self) -> str:
        return f"{self.plain}_enc"


def _q(schema: Optional[str], table: str) -> str:
    return f'"{schema}"."{table}"' if schema else f'"{table}"'


def add_columns(bind, schema: Optional[str], cols: Sequence[TokenColumn]) -> None:
    """New nullable columns only (metadata-only in Postgres 11+). The unique
    hash index is built AFTER the backfill (``add_indexes``): one index build
    is far cheaper than maintaining it row by row during the UPDATEs."""
    for c in cols:
        t = _q(schema, c.table)
        bind.exec_driver_sql(f'ALTER TABLE {t} ADD COLUMN IF NOT EXISTS "{c.hash_col}" VARCHAR(64) NULL')
        if c.reshown:
            bind.exec_driver_sql(f'ALTER TABLE {t} ADD COLUMN IF NOT EXISTS "{c.enc_col}" TEXT NULL')
        bind.exec_driver_sql(f'ALTER TABLE {t} ALTER COLUMN "{c.plain}" DROP NOT NULL')


def add_indexes(bind, schema: Optional[str], cols: Sequence[TokenColumn]) -> None:
    for c in cols:
        bind.exec_driver_sql(
            f'CREATE UNIQUE INDEX IF NOT EXISTS "{c.index_name}" ON {_q(schema, c.table)} ("{c.hash_col}")'
        )


def backfill(bind, schema: Optional[str], cols: Sequence[TokenColumn], batch: int = BATCH) -> dict:
    """Keyset-batched (by ``id``) hash backfill. Returns ``{column: (rows, seconds)}``.

    Runs BEFORE the triggers exist (a trigger would re-hash every updated
    row). No row can slip past: the ``ALTER TABLE`` in ``add_columns`` holds
    the table's ACCESS EXCLUSIVE lock until the migration commits, so no other
    session writes these tables while the backfill runs."""
    out = {}
    for c in cols:
        t = _q(schema, c.table)
        sets = [f'"{c.hash_col}" = {_HASH_SQL.format(col=chr(34) + c.plain + chr(34))}']
        if c.null_plain:
            sets.append(f'"{c.plain}" = NULL')
        last = ""
        done = 0
        started = time.monotonic()
        while True:
            ids: List[str] = [
                r[0]
                for r in bind.execute(
                    sa.text(
                        f'SELECT id FROM {t} WHERE id > :last AND "{c.plain}" IS NOT NULL '
                        + ("" if c.null_plain else f'AND "{c.hash_col}" IS NULL ')
                        + "ORDER BY id LIMIT :n"
                    ),
                    {"last": last, "n": batch},
                )
            ]
            if not ids:
                break
            bind.execute(
                sa.text(f"UPDATE {t} SET {', '.join(sets)} WHERE id = ANY(:ids)"),
                {"ids": ids},
            )
            done += len(ids)
            last = ids[-1]
        out[f"{c.table}.{c.plain}"] = (done, round(time.monotonic() - started, 1))
    return out


def _fn_name(table: str) -> str:
    return f"foss27_hash_{table}"


def install_triggers(bind, schema: Optional[str], cols: Sequence[TokenColumn]) -> None:
    by_table: dict = {}
    for c in cols:
        by_table.setdefault(c.table, []).append(c)
    for table, tcols in by_table.items():
        fn = f'"{schema}".{_fn_name(table)}' if schema else _fn_name(table)
        body = []
        for c in tcols:
            body.append(
                f'  IF NEW."{c.plain}" IS NOT NULL THEN\n'
                f'    NEW."{c.hash_col}" := {_HASH_SQL.format(col="NEW." + chr(34) + c.plain + chr(34))};\n'
                + (f'    NEW."{c.plain}" := NULL;\n' if c.null_plain else "")
                + "  END IF;\n"
            )
        bind.exec_driver_sql(
            f"CREATE OR REPLACE FUNCTION {fn}() RETURNS trigger LANGUAGE plpgsql AS $$\nBEGIN\n"
            + "".join(body)
            + "  RETURN NEW;\nEND $$"
        )
        bind.exec_driver_sql(f'DROP TRIGGER IF EXISTS {_fn_name(table)} ON {_q(schema, table)}')
        watched = ", ".join(f'"{c.plain}"' for c in tcols)
        bind.exec_driver_sql(
            f"CREATE TRIGGER {_fn_name(table)} BEFORE INSERT OR UPDATE OF {watched} "
            f"ON {_q(schema, table)} FOR EACH ROW EXECUTE FUNCTION {fn}()"
        )


def downgrade(bind, schema: Optional[str], cols: Sequence[TokenColumn]) -> None:
    """Drop triggers and the new columns. The plaintext column stays nullable:
    rows minted after the upgrade have no plaintext (those links stop working
    after a rollback; legacy links still work, except the mailed-once ones
    whose plaintext was cleared: re-send them)."""
    for table in {c.table for c in cols}:
        bind.exec_driver_sql(f'DROP TRIGGER IF EXISTS {_fn_name(table)} ON {_q(schema, table)}')
        fn = f'"{schema}".{_fn_name(table)}' if schema else _fn_name(table)
        bind.exec_driver_sql(f"DROP FUNCTION IF EXISTS {fn}()")
    for c in cols:
        t = _q(schema, c.table)
        idx = f'"{schema}"."{c.index_name}"' if schema else f'"{c.index_name}"'
        bind.exec_driver_sql(f"DROP INDEX IF EXISTS {idx}")
        bind.exec_driver_sql(f'ALTER TABLE {t} DROP COLUMN IF EXISTS "{c.hash_col}"')
        if c.reshown:
            bind.exec_driver_sql(f'ALTER TABLE {t} DROP COLUMN IF EXISTS "{c.enc_col}"')


# ── stored mail (email_outbox) ───────────────────────────────────────────────

# Same placeholder and token pattern as ``app.link_tokens`` (copied: frozen).
_OUTBOX_PLACEHOLDER = "link-token-hidden"
_OUTBOX_TOKEN_RE = "(?<![A-Za-z0-9_])token=[A-Za-z0-9_-]+"
OUTBOX_LINK_TEMPLATES = (
    "invite",
    "password_reset",
    "verification",
    "email_change_approve",
    "email_change_verify",
    "auth.invite",
    "auth.password_reset",
    "auth.verification",
    "account.email_change_approve",
    "account.email_change_verify",
)


def add_outbox_link_column(bind) -> None:
    bind.exec_driver_sql('ALTER TABLE "email_outbox" ADD COLUMN IF NOT EXISTS "link_enc" TEXT NULL')


def mask_sent_outbox(bind, batch: int = BATCH) -> tuple:
    """Mask the link token in every SENT link mail (keyset batches by ``id``).
    FAILED / CANCELLED rows (retryable) are sealed by the app's housekeeping
    sweep, which has the Fernet key; PENDING rows are masked once sent.
    Returns ``(rows, seconds)``."""
    masked = f"regexp_replace({{col}}, '{_OUTBOX_TOKEN_RE}', 'token={_OUTBOX_PLACEHOLDER}', 'g')"
    last = ""
    done = 0
    started = time.monotonic()
    while True:
        ids: List[str] = [
            r[0]
            for r in bind.execute(
                sa.text(
                    'SELECT id FROM "email_outbox" WHERE id > :last AND status = \'sent\' '
                    "AND template_key = ANY(:keys) AND html_body ~ :pat "
                    "AND strpos(html_body, :done) = 0 ORDER BY id LIMIT :n"
                ),
                {
                    "last": last,
                    "keys": list(OUTBOX_LINK_TEMPLATES),
                    "pat": _OUTBOX_TOKEN_RE,
                    "done": f"token={_OUTBOX_PLACEHOLDER}",
                    "n": batch,
                },
            )
        ]
        if not ids:
            break
        bind.execute(
            sa.text(
                f'UPDATE "email_outbox" SET html_body = {masked.format(col="html_body")}, '
                f'text_body = {masked.format(col="text_body")} WHERE id = ANY(:ids)'
            ),
            {"ids": ids},
        )
        done += len(ids)
        last = ids[-1]
    return done, round(time.monotonic() - started, 1)


def drop_outbox_link_column(bind) -> None:
    """Masked bodies stay masked (the token is gone by design)."""
    bind.exec_driver_sql('ALTER TABLE "email_outbox" DROP COLUMN IF EXISTS "link_enc"')


# ── lock timeout ─────────────────────────────────────────────────────────────

LOCK_TIMEOUT = "5s"


def set_lock_timeout(bind) -> None:
    """First statement of each FOSS-27 upgrade. ``ADD COLUMN`` waits for
    ACCESS EXCLUSIVE, and while it waits every new request on that table
    queues behind it. With a timeout the deploy fails fast (and is retried)
    instead of stalling the site behind a long transaction. ``SET LOCAL`` ends
    with the migration's transaction."""
    bind.exec_driver_sql(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
