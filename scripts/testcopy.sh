#!/usr/bin/env bash
# Test copy: one backend and one frontend for a slot, on a cloned database.
#
#   scripts/testcopy.sh up|down|env <slot> [--drop-db]
#
# slot 1-12 maps to backend 8100+slot, frontend 3100+slot, Redis db <slot>,
# database foundryx_service_t<slot>. Needs native Postgres and Redis, the
# backend venv at service_backend/.venv, and in the environment:
#   COPY_DATABASE_BASE  postgresql://user:password@host:port (no database name)
#   TEMPLATE_DB         a migrated database to clone (up only)
#   FERNET_KEY          the key the clone's stored credentials are encrypted with
# Run state (pids, logs, the dev auth secret) lives under TESTCOPY_DIR
# (default ~/.cache/foundryx-testcopy), never in the working copy.
# AutoCount: AUTOCOUNT_WRITE_ALLOWED_BOOKS=db3 is the only writable book; live
# books are read with SELECT only.
set -euo pipefail

die() { echo "testcopy: $*" >&2; exit 1; }

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cmd=${1:-}
slot=${2:-}
drop_db=0
[ "${3:-}" = "--drop-db" ] && drop_db=1

case "$slot" in
  ''|*[!0-9]*) die "slot must be a number 1-12" ;;
esac
[ "$slot" -ge 1 ] && [ "$slot" -le 12 ] || die "slot must be 1-12"

BE=$((8100 + slot))
FE=$((3100 + slot))
DB="foundryx_service_t${slot}"
RUN_DIR="${TESTCOPY_DIR:-$HOME/.cache/foundryx-testcopy}/${slot}"
PY="$ROOT/service_backend/.venv/bin/python"

copy_env() {
  # Non-secret settings of this copy. FERNET_KEY is passed separately.
  cat <<EOF
DATABASE_URL=${COPY_DATABASE_BASE}/${DB}
REDIS_URL=redis://localhost:6379/${slot}
CELERY_TASK_ALWAYS_EAGER=true
FRONTEND_URL=http://localhost:${FE}
CORS_ORIGINS=http://localhost:${FE}
EMAIL_DISPATCHER_ENABLED=false
PUBLIC_BASE_URL=http://localhost:${BE}
ENVIRONMENT=staging
AUTOCOUNT_WRITE_ALLOWED_BOOKS=db3
EOF
}

require_base() {
  [ -n "${COPY_DATABASE_BASE:-}" ] || die "set COPY_DATABASE_BASE to postgresql://user:password@host:port"
}

db_exists() {
  psql "${COPY_DATABASE_BASE}/postgres" -Atq -c "select 1 from pg_database where datname='${DB}'" | grep -q 1
}

port_listening() {
  lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
}

wait_http() {
  # wait_http <url> <name> <seconds>
  local url=$1 name=$2 left=$3
  until curl -fsS -o /dev/null --max-time 5 "$url"; do
    left=$((left - 2))
    [ "$left" -gt 0 ] || die "$name did not answer at $url in time; see $RUN_DIR"
    sleep 2
  done
}

case "$cmd" in
  env)
    copy_env
    ;;

  up)
    require_base
    [ -n "${TEMPLATE_DB:-}" ] || die "set TEMPLATE_DB to a migrated database to clone"
    [ -n "${FERNET_KEY:-}" ] || die "FERNET_KEY must be set"
    [ -x "$PY" ] || die "service_backend/.venv is missing: create it first"
    [ ! -f "$RUN_DIR/pids" ] || die "copy ${slot} is already up: run down first"
    port_listening "$BE" && die "port ${BE} is already in use"
    port_listening "$FE" && die "port ${FE} is already in use"
    mkdir -p "$RUN_DIR"

    if ! db_exists; then
      psql "${COPY_DATABASE_BASE}/postgres" -v ON_ERROR_STOP=1 -q \
        -c "CREATE DATABASE \"${DB}\" TEMPLATE \"${TEMPLATE_DB}\"" \
        || die "could not clone ${TEMPLATE_DB} (is it in use by another session?)"
    fi

    # Migrate and seed this clone only, the same bootstrap the app runs locally.
    (cd "$ROOT/service_backend" && env $(copy_env | tr '\n' ' ') FERNET_KEY="$FERNET_KEY" \
      "$PY" -m scripts.bootstrap_db) >"$RUN_DIR/bootstrap.log" 2>&1 \
      || die "bootstrap failed, see $RUN_DIR/bootstrap.log"

    (cd "$ROOT/service_backend" && nohup env $(copy_env | tr '\n' ' ') FERNET_KEY="$FERNET_KEY" \
      "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$BE" \
      >"$RUN_DIR/backend.log" 2>&1 & echo "backend $!" >>"$RUN_DIR/pids")

    if [ ! -d "$ROOT/service_frontend/node_modules" ]; then
      (cd "$ROOT/service_frontend" && npm install --force --no-audit --no-fund) \
        >"$RUN_DIR/npm.log" 2>&1 || die "npm install failed, see $RUN_DIR/npm.log"
    fi
    (cd "$ROOT/service_frontend" && nohup env \
      NEXT_PUBLIC_BACKEND_API_URL="http://localhost:${BE}" \
      BACKEND_API_URL="http://127.0.0.1:${BE}" \
      NEXTAUTH_URL="http://127.0.0.1:${FE}" \
      NEXTAUTH_SECRET="$(openssl rand -hex 16)" \
      ./node_modules/.bin/next dev -p "$FE" -H 127.0.0.1 \
      >"$RUN_DIR/frontend.log" 2>&1 & echo "frontend $!" >>"$RUN_DIR/pids")

    wait_http "http://127.0.0.1:${BE}/health" backend 120
    wait_http "http://127.0.0.1:${FE}/" frontend 300
    echo "copy ${slot} up: backend 127.0.0.1:${BE}, frontend 127.0.0.1:${FE}, database ${DB}"
    ;;

  down)
    if [ -f "$RUN_DIR/pids" ]; then
      while read -r name pid; do
        kill "$pid" 2>/dev/null || true
      done <"$RUN_DIR/pids"
      rm -f "$RUN_DIR/pids"
    fi
    for port in "$BE" "$FE"; do
      left=20
      while port_listening "$port"; do
        left=$((left - 1))
        [ "$left" -gt 0 ] || die "port ${port} still listening after stop"
        sleep 1
      done
    done
    if [ "$drop_db" -eq 1 ]; then
      require_base
      psql "${COPY_DATABASE_BASE}/postgres" -v ON_ERROR_STOP=1 -q \
        -c "DROP DATABASE IF EXISTS \"${DB}\" WITH (FORCE)"
    fi
    echo "copy ${slot} down (database ${DB} $([ "$drop_db" -eq 1 ] && echo dropped || echo kept))"
    ;;

  *)
    die "usage: scripts/testcopy.sh up|down|env <slot> [--drop-db]"
    ;;
esac
