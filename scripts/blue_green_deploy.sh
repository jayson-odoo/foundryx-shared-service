#!/usr/bin/env bash
# Foundryx EMS blue/green orchestration. Run on the server from the repo root
# (the dir holding docker-compose.yml + .env + .active_color).
#
# Single public domain (no extra DNS): Caddy fronts everything, auto-TLS.
#   UI  -> https://${APP_DOMAIN}/            -> reverse_proxy active frontend port
#   API -> https://${APP_DOMAIN}${BACKEND_PATH}/* -> strip prefix -> active backend port
# Frontend + backend share one host (api calls are same-origin); the backend
# lives under ${BACKEND_PATH} (default /be) which Caddy's handle_path strips, so
# the backend still sees root paths (/auth/login, /public/avatars/...). The
# backend's own absolute URLs are correct because PUBLIC_BASE_URL carries the
# prefix. The swap = rewrite the Caddy fragment to the new color's ports + reload.
#
# Container loopback ports alternate per color. This platform shares the host
# with the dreamz EMS stack (which owns 8000/8010/3001/3011), so foundryx-shared-
# service uses a DISTINCT range:
#   blue:  backend 127.0.0.1:8200 | frontend 127.0.0.1:3200
#   green: backend 127.0.0.1:8210 | frontend 127.0.0.1:3210
#
# Required env: IMAGE_TAG (git SHA, set by CI), APP_DOMAIN, TLS_EMAIL.
# Active color in .active_color (defaults to blue on first run).
set -euo pipefail

cd "$(dirname "$0")/.."   # repo root containing docker-compose.yml
: "${IMAGE_TAG:?must be set to the git SHA pushed by CI}"
: "${APP_DOMAIN:?must be set (the single domain, e.g. icp-demo.foundryx.my)}"
: "${TLS_EMAIL:?must be set (Caddy ACME email)}"
BACKEND_PATH="${BACKEND_PATH:-/be}"   # path prefix the backend is served under
# Sorento designer studio: hosted once its image is pinned in docker-compose.yml (services.studio.image;
# the tag "unset" = not hosted). Then it is pulled, started after the swap and routed at /studio/*.
# Who may open it is data: the two switches in 3D Planner settings.
STUDIO_PIN=$(awk '/^  studio:/{s=1;next} s&&/^  [^ ]/{exit} s&&$1=="image:"{gsub(/["\047]/,"",$2);print $2;exit}' docker-compose.yml 2>/dev/null || true)
STUDIO_ENABLED=0
case "$STUDIO_PIN" in ""|*:unset) ;; *) STUDIO_ENABLED=1 ;; esac
export IMAGE_TAG

# REDIS_PASSWORD: ONE reader used by the pre-flight check below and by the Redis
# authentication steps. Environment first (as compose resolves it), else the last
# REDIS_PASSWORD= line of .env. It is only ever read as text, never evaluated, and
# never printed. Prints nothing when unset.
read_redis_password() {
  local v="${REDIS_PASSWORD:-}"
  if [ -z "$v" ] && [ -f .env ]; then
    v=$(grep -E '^REDIS_PASSWORD=' .env | tail -n 1 | cut -d= -f2- | tr -d '\r' | sed -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'\$/\1/" || true)
  fi
  printf '%s' "$v"
}

# Pre-flight, before the first docker compose call: the value is embedded in
# REDIS_URL, so it must be present, at least 32 characters, and URL-safe
# ([A-Za-z0-9_-]). The value is never echoed.
REDIS_PW=$(read_redis_password)
if [ -z "$REDIS_PW" ]; then
  echo "::error::REDIS_PASSWORD is not set in the environment or .env - aborting before any container is touched" >&2
  exit 1
fi
if [ "${#REDIS_PW}" -lt 32 ]; then
  echo "::error::REDIS_PASSWORD is shorter than 32 characters - use: openssl rand -hex 32 (aborting before any container is touched)" >&2
  exit 1
fi
if ! [[ "$REDIS_PW" =~ ^[A-Za-z0-9_-]+$ ]]; then
  echo "::error::REDIS_PASSWORD contains characters outside [A-Za-z0-9_-] (it is embedded in a URL) - use: openssl rand -hex 32 (aborting before any container is touched)" >&2
  exit 1
fi
REDIS_WAIT_TICKS="${REDIS_WAIT_TICKS:-15}"   # 15 * 2s = 30s for redis to load its AOF and answer

# `docker compose exec ... redis-cli ping`, bounded by `timeout` when the host
# has it. Authenticated ping, password via REDISCLI_AUTH (never a command-line
# argument). Always exits 0; the caller inspects the reply.
_exec_timeout=()
if command -v timeout >/dev/null 2>&1; then _exec_timeout=(timeout 15); fi
redis_ping() {
  REDISCLI_AUTH="$REDIS_PW" ${_exec_timeout[@]+"${_exec_timeout[@]}"} docker compose exec -T -e REDISCLI_AUTH redis redis-cli ping </dev/null 2>&1 || true
}

# Caddy: the script rewrites CADDY_SITE_FILE (a self-contained fragment with both
# site blocks pointing at the active color) then reloads CADDY_CONFIG. The main
# Caddyfile must `import` the fragment (see DEPLOY.md). If foundryx is the ONLY site,
# set CADDY_SITE_FILE=CADDY_CONFIG=/etc/caddy/Caddyfile.
CADDY_SITE_FILE="${CADDY_SITE_FILE:-/etc/caddy/foundryx.caddy}"
CADDY_CONFIG="${CADDY_CONFIG:-/etc/caddy/Caddyfile}"
DRAIN_SECONDS="${DRAIN_SECONDS:-30}"
# Health budget for the NEW colour = sorento-crm's 4 minutes (issue #89). The
# API container runs bootstrap_db (core + module migrations + seed) before
# gunicorn; start.sh retries it BOOTSTRAP_ATTEMPTS times under a lock_timeout,
# then exits non-zero. Past this budget, or on the first crash of the new
# colour, the deploy aborts with a NAMED error and the old colour keeps serving.
HEALTH_WAIT_TICKS="${HEALTH_WAIT_TICKS:-120}"   # 120 * 2s = 4 min max
WORKER_WAIT_TICKS="${WORKER_WAIT_TICKS:-45}"    # 45 * 2s = 90s for each celery container to prove it started
TICK_SECONDS=2

# ONE deploy at a time on this host (SS-DEPLOY-LOCK-SHA). Two overlapping runs
# both read the same .active_color and bring up the SAME standby colour. The CI
# workflow queues deploys (concurrency: deploy-prod); this lock also covers a
# manual run on the server, and a CI retry whose first attempt is still running
# remotely. Taken BEFORE .active_color is read. The kernel drops the lock when
# this process exits, however it exits (no stale-lock cleanup needed).
DEPLOY_LOCK_FILE="${DEPLOY_LOCK_FILE:-.blue_green_deploy.lock}"
# 6 min: a full deploy itself can wait 18 min worst case (2 x 4 min health +
# release counts + drain + 6 x 90s worker gates), the designer studio after it at most 6 min (step
# 7d), and ssh port + lock + deploy + studio must fit the CI step's 35 min, with
# the rest left for the image pulls.
DEPLOY_LOCK_TIMEOUT_SECONDS="${DEPLOY_LOCK_TIMEOUT_SECONDS:-360}"
if ! command -v flock >/dev/null 2>&1; then
  echo "::error::DEPLOY ABORTED (flock not found - install util-linux). Refusing to deploy without the deploy lock." >&2
  exit 1
fi
exec 9>>"$DEPLOY_LOCK_FILE"
echo "==> Waiting up to ${DEPLOY_LOCK_TIMEOUT_SECONDS}s for the deploy lock ${DEPLOY_LOCK_FILE}"
if ! flock -w "$DEPLOY_LOCK_TIMEOUT_SECONDS" 9; then
  echo "::error::DEPLOY ABORTED (another blue/green deploy holds ${DEPLOY_LOCK_FILE} after ${DEPLOY_LOCK_TIMEOUT_SECONDS}s; holder: $(cat "$DEPLOY_LOCK_FILE" 2>/dev/null || echo unknown)). Nothing pulled, started or swapped." >&2
  exit 1
fi
# Record the holder for whoever waits next (truncating keeps the lock: it is
# held on the open file, not the contents).
printf 'pid=%s image_tag=%s started=%s\n' "$$" "$IMAGE_TAG" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$DEPLOY_LOCK_FILE"

ACTIVE=$(cat .active_color 2>/dev/null || echo blue)
if [ "$ACTIVE" = "blue" ]; then
  NEW=green; OLD=blue
  NEW_BE_PORT=8210; NEW_FE_PORT=3210
else
  NEW=blue;  OLD=green
  NEW_BE_PORT=8200; NEW_FE_PORT=3200
fi

# Stale-sha re-check INSIDE the lock (SS-DEPLOY-SKIP-STALE). CI skips a run
# whose sha is not main's head before it gets here, but that check is racy: a
# newer deploy can finish while this one waits for the lock. CI passes
# DEPLOY_NEWER_SHAS = every main commit newer than IMAGE_TAG (the host has no
# git history); if the RUNNING backend's GIT_SHA is one of them, prod already
# carries this change and more, so skip (exit 0, touch nothing). Exact match
# only. DEPLOY_FORCE=1 (workflow_dispatch force_sha) deploys on purpose. An
# unknown running sha (first deploy, container gone) deploys as before.
if [ "${DEPLOY_FORCE:-0}" != "1" ] && [ -n "${DEPLOY_NEWER_SHAS:-}" ]; then
  running_cid=$(docker compose ps -q "backend_${ACTIVE}" 2>/dev/null || true)
  running_sha=""
  if [ -n "$running_cid" ]; then
    running_env=$(docker inspect --format='{{range .Config.Env}}{{println .}}{{end}}' "$running_cid" 2>/dev/null || true)
    running_sha=$(sed -n 's/^GIT_SHA=//p' <<<"$running_env" | head -n 1)
  fi
  if [ -n "$running_sha" ] && [ "$running_sha" != "$IMAGE_TAG" ]; then
    for newer in $DEPLOY_NEWER_SHAS; do
      if [ "$newer" = "$running_sha" ]; then
        echo "skip: ${IMAGE_TAG} is older than the running ${running_sha}; newer deploy owns prod"
        echo "DEPLOY_SKIPPED_STALE_SHA"   # exact marker the CI step greps for
        exit 0
      fi
    done
  fi
fi

echo "==> Active=${ACTIVE} New=${NEW} IMAGE_TAG=${IMAGE_TAG}"

# SKIP_MIGRATIONS=1 is the ONLY bypass of the container-start bootstrap (and it
# does not bypass the module schema drift guard: an API or worker whose module
# schema is BEHIND its code still refuses to start). Say so loudly when set.
if [ "${SKIP_MIGRATIONS:-0}" = "1" ] || grep -qE '^SKIP_MIGRATIONS=1' .env 2>/dev/null; then
  echo "::warning::SKIP_MIGRATIONS=1 - the ${NEW} API will NOT run bootstrap_db. It still refuses to start if a module schema is behind its code (ModuleSchemaDrift)."
fi

# Named abort for a NEW colour that never became healthy: dump its logs, STOP it
# (a crash-looping container would otherwise re-run bootstrap, and its blocked
# DDL, against the live database on every restart), never touch Caddy.
abort_new_color() {
  local svc="$1" reason="$2"
  echo "::error::DEPLOY ABORTED (${svc}_${NEW} ${reason}). Swap NOT performed - ${OLD} keeps serving. Module migration lock timeout? See DEPLOY.md 'Module migration lock timeout'." >&2
  docker compose logs --tail=200 "${svc}_${NEW}" || true
  docker compose --profile "${NEW}" stop "backend_${NEW}" "frontend_${NEW}" || true
  exit 1
}

# 1. Pull new images for the incoming color + the shared backend image (workers).
#    A private image repository needs this host signed in (DEPLOY.md "Private images").
echo "==> Pulling images"
images_refused() {
  echo "::error::DEPLOY ABORTED (the app images could not be downloaded; the reason is above). Nothing started or swapped - ${OLD} keeps serving. 'denied' or 'repository does not exist' = this server is not signed in to a private image repository: see DEPLOY.md 'Private images'." >&2
  exit 1
}
docker compose --profile "${NEW}" pull "backend_${NEW}" "frontend_${NEW}" || images_refused
docker compose pull worker_workflow worker_jobs worker_jobs_docs worker_omni worker_planner3d beat planner3d_runner || images_refused

# 1b. Ensure shared infra is up (db/redis/pgbackups are profile-less, NOT
#     blue/green). The color is started with --no-deps below, so its depends_on
#     does NOT auto-start these - without this the API container waits on `db`
#     forever ("db not ready"). Idempotent: already-running = no-op.
#
#     A change to the compose NETWORK definition (the pinned ipam subnet for the
#     Sorento SQL relay, 2026-09-04) makes compose recreate
#     foundryx_ss_network, which is impossible while the live color, the
#     workers or a stale orphan still hold endpoints on it: `up -d` STOPS
#     db/redis/pgbackups first, then dies on "has active endpoints", and the
#     retry finds redis "not connected to the network" - production left
#     without its database (run 34011403918, 2026-09-06). So: try the normal
#     no-op path; if it fails with the network-recreate signature, take the
#     whole stack down ONCE (every profile, orphans included, so nothing holds
#     the old network), then bring infra up on the recreated network and
#     continue the normal blue/green flow. A brief full outage, only on the
#     deploy that changes the network; later deploys never enter this branch.
#     Any other failure still aborts here, before a color is touched.
#
#     Redis is started with --no-recreate: a running redis is left exactly as it
#     is until the clients have moved to the password URL (steps 2-7); it is then
#     recreated with its password in step 7b. db and pgbackups behave as before.
echo "==> Ensuring infra (db/redis/pgbackups) is up"
NETWORK_RECREATE_SIGNATURE='has active endpoints|is not connected to the network|needs to be recreated'
if ! infra_out=$({ docker compose up -d db pgbackups && docker compose up -d --no-recreate redis; } 2>&1); then
  echo "$infra_out"
  if grep -qE "$NETWORK_RECREATE_SIGNATURE" <<<"$infra_out"; then
    echo "==> Network recreate pending: taking the whole stack down once (brief full outage)"
    docker compose --profile blue --profile green down --remove-orphans
    docker compose up -d db pgbackups
    docker compose up -d --no-recreate redis
  else
    echo "::error::infra up failed for a reason other than a pending network recreate - aborting before touching any color"
    exit 1
  fi
else
  echo "$infra_out"
fi

# 1c. Rotation guard. The infra step never recreates a running redis, so if the
#     REDIS_PASSWORD secret was changed, redis still holds the previous value and
#     every client on the new URL would be refused. An authenticated ping that
#     is answered WRONGPASS stops the deploy here, before any color moves (see
#     DEPLOY.md "Rotating REDIS_PASSWORD"). An open server (no password yet)
#     answers PONG and passes. Redis still starting is waited for; any other
#     failure does not abort here, the later steps catch a dead redis.
echo "==> Checking the redis password"
chk_reply=""; chk_i=0
while [ "$chk_i" -lt "$REDIS_WAIT_TICKS" ]; do
  chk_reply=$(redis_ping)
  if grep -qE 'PONG|WRONGPASS' <<<"$chk_reply"; then break; fi
  sleep $TICK_SECONDS; chk_i=$((chk_i + 1))
done
if grep -q 'WRONGPASS' <<<"$chk_reply"; then
  echo "::error::DEPLOY ABORTED (the running redis rejected REDIS_PASSWORD with WRONGPASS). No color was touched. Add the new password to the live redis first: see DEPLOY.md 'Rotating REDIS_PASSWORD' (ACL SETUSER default >NEW), then redeploy." >&2
  exit 1
fi
if ! grep -q 'PONG' <<<"$chk_reply"; then
  echo "::warning::redis did not answer within $((REDIS_WAIT_TICKS * TICK_SECONDS))s - the early password check could not run; continuing (later steps verify redis)" >&2
fi

# 2. Bring up the new color. The API container's start.sh runs
#    `python -m scripts.bootstrap_db` (alembic upgrade + seed + modules) before
#    gunicorn, so it only goes healthy once schema is at HEAD. A migration
#    failure exits the container → healthcheck never passes → step 3 aborts and
#    the OLD color keeps serving. SKIP_MIGRATIONS=1 (backend env) bypasses.
echo "==> Starting ${NEW} color"
docker compose --profile "${NEW}" up -d --no-deps "backend_${NEW}" "frontend_${NEW}"

# 3. Wait for both new containers to report healthy. A container that EXITS or
#    restarts is a failed bootstrap (start.sh already retried inside it) or a
#    ModuleSchemaDrift refusal: abort at once instead of burning the budget.
echo "==> Waiting for healthchecks"
for svc in backend frontend; do
  cid=$(docker compose ps -q "${svc}_${NEW}")
  if [ -z "$cid" ]; then
    abort_new_color "$svc" "container not found"
  fi
  i=0; state=starting
  while [ "$i" -lt "$HEALTH_WAIT_TICKS" ]; do
    state=$(docker inspect --format='{{.State.Health.Status}}' "$cid" 2>/dev/null || echo starting)
    if [ "$state" = "healthy" ]; then
      echo "    ${svc}_${NEW} healthy after $((i * TICK_SECONDS))s"; break
    fi
    status=$(docker inspect --format='{{.State.Status}}' "$cid" 2>/dev/null || echo unknown)
    restarts=$(docker inspect --format='{{.RestartCount}}' "$cid" 2>/dev/null || echo 0)
    if [ "$status" = "exited" ] || [ "$status" = "dead" ] || [ "$restarts" -gt 0 ]; then
      abort_new_color "$svc" "exited during start (status=${status} restarts=${restarts}) - bootstrap_db failed or ModuleSchemaDrift"
    fi
    sleep $TICK_SECONDS; i=$((i + 1))
  done
  if [ "$state" != "healthy" ]; then
    abort_new_color "$svc" "not healthy after $((HEALTH_WAIT_TICKS * TICK_SECONDS))s"
  fi
done

# 3b. Plan 73 release guard: a write-enabled company whose line notes database is set must be able to read it (one with
#     none set runs in legacy mode and only warns). Run in the NEW backend container; on failure the new color is
#     stopped and the old one keeps serving.
echo "==> Checking AutoCount line notes databases"
NEW_BACKEND_CID=$(docker compose ps -q "backend_${NEW}")
docker exec "$NEW_BACKEND_CID" python -m modules.autocount.write_back.admin check-line-notes \
  || abort_new_color backend "AutoCount line notes check failed"

# 3c. Report only: count of embed connections and Feedback tenants to check before the next releases. Two lines of
#     numbers (public logs). timeout ends the docker client; the counts set their own statement and lock timeouts in
#     the container. A failure or a count out of time prints "unknown"; it never stops the deploy.
echo "==> Counting embed connections and Feedback tenants"
timeout -k 5 15 docker exec "$NEW_BACKEND_CID" python -m modules.ideation.release_check 2>/dev/null || { echo "EMBED_PRODUCT_OTHER_TENANT unknown"; echo "FEEDBACK_WILL_BE_ADDED unknown"; }

# `within <seconds> <command>`: the command with a time limit, killed 2 s after it.
within() { if command -v timeout >/dev/null 2>&1; then timeout -k 2 "$@"; else shift; "$@"; fi; }
# `studio_answers <seconds> <tries>`: the designer studio's container runs and its own health page answers.
studio_answers() {
  within "$1" bash -c 'for i in $(seq 1 "$1"); do [ "$i" = 1 ] || sleep 2; [ "$(docker inspect --format="{{.State.Status}}" "$2" 2>/dev/null)" = running ] && curl -fsS -o /dev/null --max-time 2 "$3" 2>/dev/null && exit 0; done; exit 1' \
    _ "$2" foundryx_ss_studio http://127.0.0.1:3300/studio/api/health
}

# 4. Swap Caddy to the new color (rewrite fragment + graceful reload).
echo "==> Swapping Caddy to ${NEW} (frontend:${NEW_FE_PORT} backend:${NEW_BE_PORT} under ${BACKEND_PATH})"
# The studio keeps the /studio prefix (handle, not handle_path): its basePath is /studio. The bare /studio is its home page.
# It reads at most 40 MB of a request (a 30 MB plan file, or a 15 MB picture as text), so a larger body is refused here.
# X-Studio-Client = the visitor's own address, for the public page's limits. Every request sets it (one of the two
# matchers always fits), so a copy the visitor sends never gets through.
# Cloudflare's own servers (published at https://www.cloudflare.com/ips/, read 2026-12-22) name the client in
# CF-Connecting-IP; anyone else is the client. The site block below hands the same address to the backend and the
# frontend as X-Forwarded-For (F348): Caddy alone would name Cloudflare's server, so all visitors shared its limits.
CLOUDFLARE_RANGES="173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18 108.162.192.0/18 190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17 162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13 131.0.72.0/22 2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32"
STUDIO_CADDY=$(cat <<EOF
	# Sorento designer studio.
	@studio path /studio /studio/*
	handle @studio {
		request_body {
			max_size 40MiB
		}
		@cloudflare remote_ip ${CLOUDFLARE_RANGES}
		@direct not remote_ip ${CLOUDFLARE_RANGES}
		request_header @cloudflare X-Studio-Client {http.request.header.CF-Connecting-IP}
		request_header @direct X-Studio-Client {remote_host}
		reverse_proxy 127.0.0.1:3300 {
			header_up Host {host}
		}
	}
_
EOF
)
STUDIO_CADDY="${STUDIO_CADDY%_}"
# `write_site <0|1>`: the site file, with the studio's route or without it. /studio is routed only while the studio
# answers; without the route it is the platform's own not-found page.
write_site() {
  local tmp studio=""
  [ "$1" = 0 ] || studio="$STUDIO_CADDY"
  tmp=$(mktemp) || return 1
  cat > "$tmp" <<EOF || { rm -f "$tmp"; return 1; }
# Managed by blue_green_deploy.sh - do not edit by hand. Active color: ${NEW}.
${APP_DOMAIN} {
	@via_cloudflare remote_ip ${CLOUDFLARE_RANGES}
	@not_via_cloudflare not remote_ip ${CLOUDFLARE_RANGES}
	vars @via_cloudflare visitor_ip {http.request.header.CF-Connecting-IP}
	vars @not_via_cloudflare visitor_ip {remote_host}
	# Claude connector OAuth discovery (RFC 9728 / RFC 8414 path insertion): for
	# the resource/issuer ${BACKEND_PATH}/mcp/<p> an MCP client asks the host ROOT
	# for /.well-known/oauth-*${BACKEND_PATH}/mcp/<p>. Forward those to the backend
	# UNSTRIPPED (it checks the prefix against its public base URL).
	@connector_wellknown path /.well-known/oauth-authorization-server${BACKEND_PATH}/* /.well-known/oauth-protected-resource${BACKEND_PATH}/*
	handle @connector_wellknown {
		reverse_proxy 127.0.0.1:${NEW_BE_PORT} {
			header_up Host {host}
			header_up X-Forwarded-For {vars.visitor_ip}
		}
	}
	# Backend under ${BACKEND_PATH} - handle_path STRIPS the prefix so the
	# backend receives root paths (/auth/login, /public/avatars/...).
	# (Caddy already sets X-Forwarded-Proto/Host upstream; Host is overridden to
	# the public host so tenant resolution + links are correct.)
	handle_path ${BACKEND_PATH}/* {
		reverse_proxy 127.0.0.1:${NEW_BE_PORT} {
			header_up Host {host}
			header_up X-Forwarded-For {vars.visitor_ip}
		}
	}
${studio}	# Everything else -> frontend (Next pages + /api/auth NextAuth).
	handle {
		reverse_proxy 127.0.0.1:${NEW_FE_PORT} {
			header_up Host {host}
			header_up X-Forwarded-For {vars.visitor_ip}
		}
	}
	encode gzip
	header {
		Strict-Transport-Security "max-age=31536000; includeSubDomains"
		X-Content-Type-Options "nosniff"
		Referrer-Policy "no-referrer-when-downgrade"
	}
	tls ${TLS_EMAIL}
}
EOF
  sudo install -m 0644 "$tmp" "$CADDY_SITE_FILE" || { rm -f "$tmp"; return 1; }
  rm -f "$tmp"
}
STUDIO_ROUTED=0
if [ "$STUDIO_ENABLED" = "1" ] && studio_answers 10 3; then STUDIO_ROUTED=1; fi
write_site "$STUDIO_ROUTED"
sudo caddy validate --config "$CADDY_CONFIG" --adapter caddyfile
sudo caddy reload --config "$CADDY_CONFIG" --adapter caddyfile

# 5. Drain - let nginx finish in-flight requests on the OLD color.
echo "==> Draining ${DRAIN_SECONDS}s"
sleep "$DRAIN_SECONDS"

# 6. Recreate the Celery workers + beat on the new image (brief background-job
#    blip; safe - tasks pull atomically off Redis). Only reached once the NEW
#    API colour is healthy, i.e. migrations already ran via the API container,
#    so these skip bootstrap (command override in start.sh). Each worker/beat
#    runs the module schema drift guard at start and exits if a module schema
#    is behind its code.
echo "==> Recreating Celery workers + beat on new image"
# The Planner 3D script runner first (no db/redis/env; NOT health-gated: a runner
# problem only fails Claude 3D jobs with a plain message, never the release).
docker compose up -d --force-recreate --no-deps planner3d_runner || echo "::warning::planner3d_runner did not start - Claude 3D jobs will fail until it does"
docker compose up -d --force-recreate --no-deps worker_workflow worker_jobs worker_jobs_docs worker_omni worker_planner3d beat

# 6b. Health-gate the celery containers (sorento-crm pattern: a positive
#     startup line, not just "the process exists"). They have no HTTP
#     healthcheck. A worker must log Celery's "celery@<host> ready." line,
#     which prints only AFTER worker_init (the drift guard) passed and the
#     broker connected. Beat has no later startup line than its guard, so it
#     must stay running with zero restarts for 5 consecutive ticks. Any
#     restart/exit fails the gate. A failure here is AFTER the swap: ${NEW}
#     serves, ${OLD} is left running (step 7 not reached) for a rollback.
worker_gate_failed() {
  local svc="$1" cid="$2" reason="$3"
  echo "::error::DEPLOY FAILED AFTER SWAP (${svc} ${reason}). ${NEW} is serving; ${OLD} left running for rollback: IMAGE_TAG=<previous sha> ./scripts/blue_green_deploy.sh (a MODULE schema ahead of the old image is skipped with a warning; a rollback across a CORE migration fails its bootstrap - see DEPLOY.md 'Rollback')" >&2
  docker logs --tail=120 "$cid" || true
  exit 1
}
echo "==> Verifying Celery containers"
for svc in worker_workflow worker_jobs worker_jobs_docs worker_omni worker_planner3d beat; do
  cid=$(docker compose ps -q "$svc")
  if [ -z "$cid" ]; then echo "::error::DEPLOY FAILED AFTER SWAP (${svc} not found after recreate)" >&2; exit 1; fi
  i=0; ok=""; up_ticks=0
  while [ $i -lt "$WORKER_WAIT_TICKS" ]; do
    status=$(docker inspect --format='{{.State.Status}}' "$cid" 2>/dev/null || echo unknown)
    restarts=$(docker inspect --format='{{.RestartCount}}' "$cid" 2>/dev/null || echo 0)
    if [ "$restarts" -gt 0 ] || { [ "$status" != "running" ] && [ "$status" != "created" ]; }; then
      worker_gate_failed "$svc" "$cid" "unhealthy: status=${status} restarts=${restarts} - ModuleSchemaDrift or a boot error"
    fi
    if [ "$svc" = "beat" ]; then
      if [ "$status" = "running" ]; then up_ticks=$((up_ticks + 1)); fi
      if [ "$up_ticks" -ge 5 ]; then ok=1; echo "    $svc running (no restarts for ${up_ticks} ticks)"; break; fi
    else
      # Capture first, then match: `docker logs | grep` under pipefail can die
      # of SIGPIPE (141) when grep stops at the first match, reading a
      # started worker as "never ready" (a false post-swap failure).
      logs=$(docker logs "$cid" 2>&1 || true)
      if grep -qE 'celery@[^ ]+ ready\.' <<<"$logs"; then
        ok=1; echo "    $svc ready after $((i * TICK_SECONDS))s"; break
      fi
    fi
    sleep $TICK_SECONDS; i=$((i + 1))
  done
  if [ -z "$ok" ]; then
    worker_gate_failed "$svc" "$cid" "did not prove startup within $((WORKER_WAIT_TICKS * TICK_SECONDS))s"
  fi
done

# 7. Stop + remove the OLD color (tolerate first deploy where it doesn't exist).
echo "==> Stopping ${OLD} color"
docker compose stop "backend_${OLD}" "frontend_${OLD}" || true
docker compose rm -f "backend_${OLD}" "frontend_${OLD}" || true

# 7a. Persist the new active color NOW. The swap already happened (step 4) and
#     the old color is gone, so ${NEW} is what is really serving. Writing it
#     after the Redis check instead would leave a stale file on a failed check,
#     and the next deploy would target the live color in place instead of
#     swapping.
echo "${NEW}" > .active_color

# 7b. Apply the Redis password. Only now: every client already uses the
#     `redis://default:<password>@` URL, which works with or without a password
#     on the server, so recreating redis here cannot lock anyone out. Clients
#     reconnect within seconds; the append-only file keeps queued tasks.
echo "==> Recreating redis with its password"
docker compose up -d redis

# 7c. Prove it. Authenticated PING must return PONG and an unauthenticated one
#     must be refused. The password travels in REDISCLI_AUTH (never on a command
#     line, never echoed), read by the same helper as the pre-flight check.
REDIS_PW=$(read_redis_password)
if [ -z "$REDIS_PW" ]; then
  echo "::error::REDIS_PASSWORD is not set in the environment or .env - cannot verify redis authentication" >&2
  exit 1
fi
echo "==> Verifying redis authentication"
auth_reply=""; i=0
while [ "$i" -lt "$REDIS_WAIT_TICKS" ]; do
  auth_reply=$(REDISCLI_AUTH="$REDIS_PW" ${_exec_timeout[@]+"${_exec_timeout[@]}"} docker compose exec -T -e REDISCLI_AUTH redis redis-cli ping </dev/null 2>&1 || true)
  if grep -q 'PONG' <<<"$auth_reply"; then break; fi
  sleep $TICK_SECONDS; i=$((i + 1))
done
if ! grep -q 'PONG' <<<"$auth_reply"; then
  echo "::error::DEPLOY FAILED AFTER SWAP (redis did not answer an authenticated PING with PONG within $((REDIS_WAIT_TICKS * TICK_SECONDS))s). ${NEW} is serving; check redis logs and REDIS_PASSWORD." >&2
  exit 1
fi
noauth_reply=$(${_exec_timeout[@]+"${_exec_timeout[@]}"} docker compose exec -T redis redis-cli ping </dev/null 2>&1 || true)
if grep -q 'PONG' <<<"$noauth_reply"; then
  echo "::error::DEPLOY FAILED AFTER SWAP (redis accepted an unauthenticated PING, so its password is not applied). ${NEW} is serving." >&2
  exit 1
fi
if ! grep -q 'NOAUTH' <<<"$noauth_reply"; then
  echo "::error::DEPLOY FAILED AFTER SWAP (the unauthenticated redis check could not run: no NOAUTH refusal was returned). ${NEW} is serving; check redis logs." >&2
  exit 1
fi
echo "    redis authenticated PING ok, unauthenticated refused"

# 7d. The designer studio, last: everything the release itself needs is done, so a slow or refusing registry can only
#     cost the studio. NOT health-gated, a studio problem never fails the release. Its cookie secret is derived from
#     the master secret inside the new backend and reaches compose in a private file that is removed at once: never in
#     .env, on a command line or in the log. The image is private: it is pulled as the robot account saved in the
#     Settings > Integrations ("Designer image", see DEPLOY.md), under a throwaway docker config, never the host's own.
start_studio() (
  # A subshell, so the trap removes the folder on every way out, a killed deploy included. A deploy killed the hard
  # way (KILL, power) runs no trap: the next one, which holds the deploy lock, removes what it left.
  rm -rf "${TMPDIR:-/tmp}"/foundryx-studio.* || true
  work=$(mktemp -d "${TMPDIR:-/tmp}/foundryx-studio.XXXXXX") || exit 1
  # These limits and route_studio's add up to less than the lock wait above: a CI retry then gets the lock.
  # Signed out too: a host with its own credential store keeps the token there, not in the folder.
  cleanup() { within 8 docker --config "$work/docker" logout ghcr.io >/dev/null 2>&1; rm -rf "$work"; }
  trap cleanup EXIT
  trap 'exit 1' HUP INT TERM
  mkdir "$work/docker" || exit 1
  login=$(within 20 docker exec "$NEW_BACKEND_CID" python -m modules.planner3d.studio_adapter.image_registry | tail -1)
  if ! [[ "$login" =~ ^[A-Za-z0-9-]+:[A-Za-z0-9_]+$ ]]; then
    echo "::warning::no sign-in for the designer image - add \"Designer image\" in Settings > Integrations"
    exit 1
  fi
  printf '%s' "${login#*:}" | within 20 docker --config "$work/docker" login ghcr.io -u "${login%%:*}" --password-stdin >/dev/null || exit 1
  within 160 docker --config "$work/docker" pull "$STUDIO_PIN" || exit 1
  secret=$(within 20 docker exec "$NEW_BACKEND_CID" python -m modules.planner3d.studio_adapter.session_secret | tail -1)
  [[ "$secret" =~ ^[0-9a-f]{64}$ ]] || exit 1
  override="$work/override.yml"
  printf 'services:\n  studio:\n    environment:\n      AUTH_SECRET: "%s"\n' "$secret" > "$override" || exit 1
  within 60 docker compose -f docker-compose.yml -f "$override" --profile studio up -d --no-deps studio
)
# The route follows the studio: written once it answers, taken out when it no longer does. When Caddy refuses the new
# file, or the reload does not end well, the old one goes back and is loaded again: the file is always what Caddy runs.
route_studio() (
  old=$(mktemp) || exit 1
  trap 'rm -f "$old"' EXIT
  cat "$CADDY_SITE_FILE" > "$old" || exit 1
  write_site "$1" && within 5 sudo caddy validate --config "$CADDY_CONFIG" --adapter caddyfile \
    && within 5 sudo caddy reload --config "$CADDY_CONFIG" --adapter caddyfile && exit 0
  sudo install -m 0644 "$old" "$CADDY_SITE_FILE"
  within 5 sudo caddy reload --config "$CADDY_CONFIG" --adapter caddyfile
  exit 1
)
if [ "$STUDIO_ENABLED" = "1" ]; then
  echo "==> Starting the designer studio"
  started=1
  start_studio || { started=0; echo "::warning::studio did not start - the release itself is complete; check foundryx_ss_studio on the host, then deploy again"; }
  answers=0
  if studio_answers 25 "$([ "$started" = 1 ] && echo 12 || echo 3)"; then answers=1; fi
  if [ "$answers" = 0 ] && [ "$started" = 1 ]; then echo "::warning::the studio was started but does not answer - check foundryx_ss_studio on the host"; fi
  if [ "$answers" != "$STUDIO_ROUTED" ]; then
    if route_studio "$answers"; then STUDIO_ROUTED=$answers; else echo "::warning::the studio route was not changed - the release itself is complete; run caddy validate on the host"; fi
  fi
  case "$STUDIO_ROUTED$answers" in
    11) echo "    /studio is served by the studio" ;;
    10) echo "    /studio is still routed, but the studio does not answer" ;;
    *) echo "    /studio is not routed" ;;
  esac
fi

# 8. Prune dangling images.
docker image prune -f >/dev/null || true

echo "==> Deploy complete. Active=${NEW}"
