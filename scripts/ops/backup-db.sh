#!/usr/bin/env bash
# Nightly Postgres backup to Google Drive (SS-BACKUP-GDRIVE). Nothing stays on the prod disk.
#
# Same mechanism and settings as sorento-crm's scripts/ops/backup-db.sh (root cron, rclone,
# 30 days on Drive): pg_dump -> gzip -> gzip -t -> (optional age) -> rclone copy ->
# rclone check -> delete local -> prune Drive.
# One rule differs: the local dump is deleted only after `rclone check` proves Drive holds the
# same bytes. When the upload fails the newest dump stays in BACKUP_DIR (never more than one).
# Runbook: documentation/ops/database-backups.md
#
# Config (env, or KEY=value lines in $BACKUP_ENV_FILE, default /etc/foundryx-backup/backup.env):
#   BACKUP_NAME      file prefix, also the prune filter        (default shared)
#   DB_CONTAINER     docker container running Postgres; empty = host pg_dump with libpq env
#                                                              (default foundryx_ss_db)
#   DB_USER, DB_NAME role and database to dump                 (default foundryx / foundryx_service)
#   RCLONE_DEST      rclone remote:path                        (default gdrive:db-backups/shared)
#   RETENTION_DAYS   prune dumps older than this on Drive      (default 30)
#   BACKUP_DIR       local scratch dir                         (default /var/backups/foundryx-ss-db)
#   LOCK_FILE        overlap lock                              (default /var/lib/foundryx-backup/backup-db-<name>.lock)
#   HC_BACKUP_URL    Healthchecks.io check URL; unset = no pings
#   BACKUP_ENCRYPT   empty (default, off) or "age"
#   AGE_RECIPIENT    age public key (age1...), required when BACKUP_ENCRYPT=age
#
# The env file must be owned by the running user and not group/other writable.
#
# Exit codes: 0 ok, 2 config, 3 dump, 4 gzip verify, 5 encrypt, 6 upload or its check, 7 prune,
# 75 already running.

set -euo pipefail
umask 077

BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-/etc/foundryx-backup/backup.env}"
if [ -e "$BACKUP_ENV_FILE" ]; then
  # Sourced as shell code, so only a file nobody else can write.
  if [ ! -f "$BACKUP_ENV_FILE" ] || [ ! -O "$BACKUP_ENV_FILE" ] \
    || [ -n "$(find "$BACKUP_ENV_FILE" -maxdepth 0 -perm /022)" ]; then
    echo "error: $BACKUP_ENV_FILE must be a regular file owned by $(id -un), not writable by group or others" >&2
    exit 2
  fi
  set -a
  # shellcheck disable=SC1090
  . "$BACKUP_ENV_FILE"
  set +a
fi

BACKUP_NAME="${BACKUP_NAME:-shared}"
[[ "$BACKUP_NAME" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "error: BACKUP_NAME must be letters, digits, _ or -" >&2; exit 2; }
DB_CONTAINER="${DB_CONTAINER-foundryx_ss_db}"
DB_USER="${DB_USER:-foundryx}"
DB_NAME="${DB_NAME:-foundryx_service}"
RCLONE_DEST="${RCLONE_DEST:-gdrive:db-backups/shared}"
RETENTION_DAYS="${RETENTION_DAYS:-30}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/foundryx-ss-db}"
LOCK_FILE="${LOCK_FILE:-/var/lib/foundryx-backup/backup-db-${BACKUP_NAME}.lock}"
HC_BACKUP_URL="${HC_BACKUP_URL:-}"
BACKUP_ENCRYPT="${BACKUP_ENCRYPT:-}"
AGE_RECIPIENT="${AGE_RECIPIENT:-}"
# This job's dumps only (name + stamp); used for the Drive prune and for local leftovers.
D='[0-9]'
DUMP_GLOB="${BACKUP_NAME}_$D$D$D$D$D$D$D${D}T$D$D$D$D$D${D}Z.sql.gz*"

log() { printf '%s backup-db[%s] %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$BACKUP_NAME" "$*"; }

hc_ping() {
  [ -n "$HC_BACKUP_URL" ] || return 0
  curl -fsS -m 10 --retry 3 -o /dev/null "${HC_BACKUP_URL}$1" || log "warn: healthchecks ping ${1:-success} failed"
}

STARTED=0
PARTIAL=""   # an unfinished file, worthless: removed on every exit
cleanup() {
  local rc=$?
  [ -z "$PARTIAL" ] || rm -f -- "$PARTIAL"
  if [ "$rc" -ne 0 ] && [ "$rc" -ne 75 ] && [ "$STARTED" -eq 1 ]; then
    log "FAILED exit=$rc"
    hc_ping /fail
  fi
  exit "$rc"
}
trap cleanup EXIT

die() { local code="$1"; shift; log "error: $*"; exit "$code"; }

mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  log "another backup holds $LOCK_FILE, skipping"
  exit 75
fi

STARTED=1
hc_ping /start
log "start dest=$RCLONE_DEST retention=${RETENTION_DAYS}d encrypt=${BACKUP_ENCRYPT:-off}"

[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] && [ "$RETENTION_DAYS" -ge 1 ] || die 2 "RETENTION_DAYS must be a whole number >= 1"
case "$BACKUP_ENCRYPT" in
  "") ;;
  age)
    [ -n "$AGE_RECIPIENT" ] || die 2 "BACKUP_ENCRYPT=age needs AGE_RECIPIENT"
    command -v age >/dev/null || die 2 "BACKUP_ENCRYPT=age but age is not installed"
    ;;
  *) die 2 "BACKUP_ENCRYPT must be empty or age" ;;
esac

mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FILE="$BACKUP_DIR/${BACKUP_NAME}_${STAMP}.sql.gz"
PARTIAL="$FILE"

log "dumping ${DB_NAME}${DB_CONTAINER:+ from container $DB_CONTAINER}"
if [ -n "$DB_CONTAINER" ]; then
  docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" "$DB_NAME" | gzip > "$FILE" || die 3 "pg_dump failed"
else
  pg_dump -U "$DB_USER" "$DB_NAME" | gzip > "$FILE" || die 3 "pg_dump failed"
fi

gzip -t "$FILE" || die 4 "gzip -t failed on $FILE"
log "dump ok size=$(wc -c < "$FILE") bytes"

# From here the dump is a real backup: kept until Drive is proven to hold it. It replaces the
# one an earlier failed upload left behind, so failures never pile up on the disk.
PARTIAL=""
find "$BACKUP_DIR" -maxdepth 1 -type f -name "$DUMP_GLOB" ! -name "$(basename "$FILE")" -delete

UPLOAD="$FILE"
if [ "$BACKUP_ENCRYPT" = "age" ]; then
  UPLOAD="$FILE.age"
  PARTIAL="$UPLOAD"
  age -r "$AGE_RECIPIENT" -o "$UPLOAD" "$FILE" || die 5 "age encryption failed, dump kept at $FILE"
  PARTIAL=""
  rm -f -- "$FILE"
  log "encrypted with age"
fi

BASE="$(basename "$UPLOAD")"
rclone copy "$UPLOAD" "$RCLONE_DEST" || die 6 "rclone copy to $RCLONE_DEST failed, dump kept at $UPLOAD"
rclone check "$BACKUP_DIR" "$RCLONE_DEST" --one-way --max-depth 1 --include "/$BASE" \
  || die 6 "$BASE on $RCLONE_DEST does not match, dump kept at $UPLOAD"
rm -f -- "$UPLOAD"
log "uploaded and checked $BASE, local copy deleted"

# Prune only this job's dumps, top level only, and only after a checked upload.
# On Google Drive, rclone moves them to the Drive trash; Google empties it after 30 days.
rclone delete "$RCLONE_DEST" --max-depth 1 --min-age "${RETENTION_DAYS}d" --include "$DUMP_GLOB" \
  || die 7 "rclone prune failed (today's upload is on Drive)"
log "pruned older than ${RETENTION_DAYS}d"

hc_ping ""
log "done"
