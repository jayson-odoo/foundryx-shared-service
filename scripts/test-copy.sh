#!/usr/bin/env bash
# Test copy: one backend, one Celery worker and one frontend for a name, on a cloned database.
#
#   scripts/test-copy.sh up|down|env <name> [--drop-db]
#
# up claims the first free slot (1-12) for <name> and keeps it
# until down. A slot maps to backend 8100+slot, frontend 3100+slot, Redis db
# <slot> and database foundryx_service_t<slot>, cloned from TEMPLATE_DB. A
# clone made for another worktree or copy name is dropped and cloned again.
# Needs native Postgres and Redis, service_backend/.venv, and in the environment:
#   COPY_DATABASE_BASE  postgresql://user:password@host:port (no database name)
#   TEMPLATE_DB         a migrated database to clone (up only)
#   FERNET_KEY          key for the clone's stored credentials
# Slot claims (slot-<n> files), logs and pids live under TESTCOPY_DIR (default
# ~/.cache/test-copy), the folder sorento-crm's test copy script shares.
# The JWT and NextAuth secrets are generated per run and handed only to the
# processes that need them.
# AutoCount: AUTOCOUNT_WRITE_ALLOWED_BOOKS=db3 is the only writable book.
set -euo pipefail

die() { echo "test-copy: $*" >&2; exit 1; }

ROOT=$(cd "$(dirname "$0")/.." && pwd)
PY="$ROOT/service_backend/.venv/bin/python"
STATE="${TESTCOPY_DIR:-$HOME/.cache/test-copy}"

cmd=${1:-}
name=${2:-}
CLAIM="foundryx-shared-service:${name}"
drop_db=0
[ "${3:-}" = "--drop-db" ] && drop_db=1
[ -n "$name" ] || die "usage: scripts/test-copy.sh up|down|env <name> [--drop-db]"
case "$name" in
  *[!A-Za-z0-9._-]*) die "name may use letters, digits, dot, dash and underscore only" ;;
esac

# Each claimed slot is one file, slot-<n>, holding "<repo>:<name>". The repo
# prefix keeps a copy of this repo apart from a sorento-crm copy with the same
# name in the shared folder. set -C makes the create atomic, so two runs
# cannot take the same slot.
registry_slot() {
  local s
  for s in $(seq 1 12); do
    if [ -f "$STATE/slot-$s" ] && [ "$(cat "$STATE/slot-$s")" = "$CLAIM" ]; then
      echo "$s"
      return 0
    fi
  done
}

port_listening() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

claim_slot() {
  local s
  mkdir -p "$STATE"
  for s in $(seq 1 12); do
    ( set -C; printf '%s\n' "$CLAIM" >"$STATE/slot-$s" ) 2>/dev/null || continue
    if port_listening $((8100 + s)) || port_listening $((3100 + s)); then
      rm -f "$STATE/slot-$s"
      continue
    fi
    echo "$s"
    return 0
  done
  die "no free slot 1-12"
}

release_slot() {
  local s
  s=$(registry_slot)
  [ -n "$s" ] && rm -f "$STATE/slot-$s"
  return 0
}

init_slot() {
  BE=$((8100 + slot))
  FE=$((3100 + slot))
  DB="foundryx_service_t${slot}"
  RUN="$STATE/run/${slot}"
}

# A copy uses only the crew's Postgres (default localhost:15432) and Redis
# (default localhost:16379); scripts/crew_test_guard.py refuses anything not on
# this machine and ports 5432 / 6379. REDIS_BASE is the Redis URL without a db.
REDIS_BASE=""
guard_services() {
  [ -x "$PY" ] || die "service_backend/.venv is missing: create it first"
  REDIS_BASE=$(cd "$ROOT/service_backend" && "$PY" -c 'from scripts.crew_test_guard import crew_url; print(crew_url("redis").rstrip("/"))')
  (cd "$ROOT/service_backend" && "$PY" -m scripts.crew_test_guard "$COPY_DATABASE_BASE" "$REDIS_BASE") \
    || die "refusing services outside the crew's test Postgres and Redis"
}

require_base() {
  [ -n "${COPY_DATABASE_BASE:-}" ] || die "set COPY_DATABASE_BASE to postgresql://user:password@localhost:15432"
  guard_services
}

copy_env() {
  cat <<EOF
DATABASE_URL=${COPY_DATABASE_BASE}/${DB}
REDIS_URL=${REDIS_BASE}/${slot}
CELERY_TASK_ALWAYS_EAGER=false
FRONTEND_URL=http://localhost:${FE}
CORS_ORIGINS=http://localhost:${FE}
EMAIL_DISPATCHER_ENABLED=false
PUBLIC_BASE_URL=http://localhost:${BE}
ENVIRONMENT=staging
AUTOCOUNT_WRITE_ALLOWED_BOOKS=db3
CREW_TEST_GUARD=1
POSTGRES_ADMIN_URL=${COPY_DATABASE_BASE}/postgres
EOF
}

db_exists() {
  psql "${COPY_DATABASE_BASE}/postgres" -Atq -c "select 1 from pg_database where datname='${DB}'" | grep -q 1
}

drop_clone() {
  psql "${COPY_DATABASE_BASE}/postgres" -v ON_ERROR_STOP=1 -q \
    -c "DROP DATABASE IF EXISTS \"${DB}\" WITH (FORCE)"
}

clone_db() {
  psql "${COPY_DATABASE_BASE}/postgres" -v ON_ERROR_STOP=1 -q \
    -c "CREATE DATABASE \"${DB}\" TEMPLATE \"${TEMPLATE_DB}\"" \
    || { release_slot; die "could not clone ${TEMPLATE_DB} (is it in use by another session?)"; }
}

start_group() {
  # start_group <label> <dir> <log> <command...>
  # The server runs as its group's leader, so its pid is the group id and
  # down can signal the whole group, including the dev server's children.
  local label=$1 dir=$2 log=$3 pid
  shift 3
  set -m
  ( cd "$dir" && exec "$@" ) >"$log" 2>&1 &
  pid=$!
  set +m
  echo "$label $pid" >>"$RUN/pids"
}

stop_groups() {
  # Done only when every recorded group is gone and both ports are free: the
  # worker listens on no port, so ports alone cannot show it has stopped.
  local left label pid alive
  while read -r label pid; do kill -TERM -- "-$pid" 2>/dev/null || true; done <"$RUN/pids"
  left=20
  while :; do
    alive=0
    while read -r label pid; do
      kill -0 -- "-$pid" 2>/dev/null && alive=1
    done <"$RUN/pids"
    if [ "$alive" -eq 0 ] && ! port_listening "$BE" && ! port_listening "$FE"; then
      break
    fi
    left=$((left - 1))
    if [ "$left" -le 0 ]; then
      while read -r label pid; do kill -KILL -- "-$pid" 2>/dev/null || true; done <"$RUN/pids"
      sleep 3
      alive=0
      while read -r label pid; do
        kill -0 -- "-$pid" 2>/dev/null && alive=1
      done <"$RUN/pids"
      if [ "$alive" -ne 0 ] || port_listening "$BE" || port_listening "$FE"; then
        die "copy still running after KILL; see $RUN"
      fi
      break
    fi
    sleep 1
  done
  rm -f "$RUN/pids"
}

wait_log() {
  # wait_log <file> <text> <seconds>: waits until the log holds the text.
  local file=$1 text=$2 left=$3
  until grep -q "$text" "$file" 2>/dev/null; do
    left=$((left - 2))
    [ "$left" -gt 0 ] || die "no '$text' in $file in time; see $RUN"
    sleep 2
  done
}

wait_http() {
  # wait_http <url> <label> <seconds>
  local url=$1 label=$2 left=$3
  until curl -fsS -o /dev/null --max-time 5 "$url"; do
    left=$((left - 2))
    [ "$left" -gt 0 ] || die "$label did not answer at $url in time; see $RUN"
    sleep 2
  done
}

case "$cmd" in
  up)
    require_base
    [ -n "${TEMPLATE_DB:-}" ] || die "set TEMPLATE_DB to a migrated database to clone"
    [ -n "${FERNET_KEY:-}" ] || die "FERNET_KEY must be set"
    export FERNET_KEY
    [ -x "$PY" ] || die "service_backend/.venv is missing: create it first"

    slot=$(registry_slot)
    [ -n "$slot" ] || slot=$(claim_slot)
    init_slot
    [ ! -f "$RUN/pids" ] || die "copy ${name} is already up: run down first"
    port_listening "$BE" && die "port ${BE} is in use by another process"
    port_listening "$FE" && die "port ${FE} is in use by another process"
    mkdir -p "$RUN"

    owner="$ROOT|$name"
    if db_exists && [ "$(cat "$RUN/owner" 2>/dev/null || true)" != "$owner" ]; then
      drop_clone
    fi
    if ! db_exists; then
      clone_db
      echo "$owner" >"$RUN/owner"
    fi

    JWT_SECRET=$(openssl rand -hex 32)
    NEXTAUTH_SECRET=$(openssl rand -hex 16)

    # Migrate and seed this clone only, the same bootstrap the app runs locally.
    (cd "$ROOT/service_backend" && env $(copy_env | tr '\n' ' ') JWT_SECRET="$JWT_SECRET" \
      "$PY" -m scripts.bootstrap_db) >"$RUN/bootstrap.log" 2>&1 \
      || die "bootstrap failed, see $RUN/bootstrap.log"

    : >"$RUN/pids"
    start_group backend "$ROOT/service_backend" "$RUN/backend.log" \
      env $(copy_env | tr '\n' ' ') JWT_SECRET="$JWT_SECRET" \
      "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$BE"

    # One Celery worker on the copy's Redis db, on the queues production's
    # workflow, jobs and jobs_docs workers consume (docker-compose.yml). The
    # macOS fork-safety prefix is the one DEPLOY.md gives for this app's workers:
    # without it a forked child dies in libpq on its first database connection.
    start_group worker "$ROOT/service_backend" "$RUN/worker.log" \
      env no_proxy="*" PGGSSENCMODE=disable OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES \
      $(copy_env | tr '\n' ' ') JWT_SECRET="$JWT_SECRET" \
      "$PY" -m celery -A app.workflow_engine.worker worker \
      -Q workflow,jobs,jobs_docs -c 2 --loglevel info
    wait_log "$RUN/worker.log" "ready" 120

    if [ ! -d "$ROOT/service_frontend/node_modules" ]; then
      (cd "$ROOT/service_frontend" && npm install --force --no-audit --no-fund) \
        >"$RUN/npm.log" 2>&1 || die "npm install failed, see $RUN/npm.log"
    fi
    start_group frontend "$ROOT/service_frontend" "$RUN/frontend.log" \
      env NEXT_PUBLIC_BACKEND_API_URL="http://localhost:${BE}" \
      BACKEND_API_URL="http://127.0.0.1:${BE}" \
      NEXTAUTH_URL="http://localhost:${FE}" \
      NEXTAUTH_SECRET="$NEXTAUTH_SECRET" \
      ./node_modules/.bin/next dev -p "$FE" -H 127.0.0.1

    wait_http "http://localhost:${BE}/health" backend 120
    wait_http "http://localhost:${FE}/" frontend 300
    echo "copy ${name} up on slot ${slot}: frontend http://localhost:${FE}, backend port ${BE}, database ${DB}"
    ;;

  down)
    slot=$(registry_slot)
    [ -n "$slot" ] || die "no copy named ${name} is claimed"
    init_slot
    if [ -f "$RUN/pids" ]; then stop_groups; fi
    release_slot
    if [ "$drop_db" -eq 1 ]; then
      require_base
      drop_clone
    fi
    echo "copy ${name} down (database ${DB} $([ "$drop_db" -eq 1 ] && echo dropped || echo kept))"
    ;;

  env)
    require_base
    slot=$(registry_slot)
    [ -n "$slot" ] || die "no copy named ${name} is claimed"
    init_slot
    # The password in COPY_DATABASE_BASE is masked on screen.
    copy_env | sed -E 's#(://[^:/]+:)[^@]*@#\1***@#'
    ;;

  *)
    die "usage: scripts/test-copy.sh up|down|env <name> [--drop-db]"
    ;;
esac
