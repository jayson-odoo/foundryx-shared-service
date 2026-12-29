"""Issue #89 (prod 26 Sep 2026), W3 - `scripts/blue_green_deploy.sh` regression
guards, run against stub `docker` / `sudo` / `sleep` binaries (no Docker, no
Caddy). Pins the sorento-crm safeguards adopted here:

- the new colour gets a 4-minute health budget and a NAMED abort; an exited
  or restarting new colour aborts at once; the aborted colour is STOPPED;
  Caddy (sudo) is never touched and `.active_color` never flips;
- Celery workers are recreated only after the API colour is healthy and are
  gated on Celery's positive `celery@<host> ready.` line;
- `SKIP_MIGRATIONS=1` is announced.
"""
import ipaddress
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "blue_green_deploy.sh"

FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
args="$*"
case "$args" in
  *"studio_adapter.image_registry"*)
    [ -n "$FAKE_STUDIO_LOGIN" ] && echo "$FAKE_STUDIO_LOGIN"; exit 0 ;;
  "--config "*" login ghcr.io "*)
    [ "$(cat)" = "${FAKE_STUDIO_LOGIN#*:}" ] && echo "stub: registry token came on stdin" >> "$FAKE_LOG"
    [ -d "$2" ] || echo "stub: no private docker config" >> "$FAKE_LOG"
    echo "$FAKE_STUDIO_LOGIN" > "$2/config.json"
    [ -z "$FAKE_LOGIN_REFUSED" ] || { echo "Error response from daemon: denied" >&2; exit 1; }
    exit 0 ;;
  *"studio_adapter.session_secret"*)
    [ -n "$FAKE_STUDIO_SECRET" ] && echo "$FAKE_STUDIO_SECRET"; exit 0 ;;
  *"--profile studio up "*)
    # The cookie secret reaches compose in an override FILE, never on the command line.
    for a in "$@"; do
      if [ -f "$a" ] && [ -n "$FAKE_STUDIO_SECRET" ] && grep -q "AUTH_SECRET: .*$FAKE_STUDIO_SECRET" "$a"; then
        echo "stub: studio override carries the derived secret" >> "$FAKE_LOG"
      fi
    done
    [ -z "$FAKE_STUDIO_BREAKS" ] || touch "$FAKE_LOG.studio_died"
    [ -n "$FAKE_STUDIO_CRASHES$FAKE_STUDIO_BREAKS" ] || touch "$FAKE_LOG.studio_up"
    exit 0 ;;
  *"compose"*" pull "*)
    [ -z "$FAKE_PULL_REFUSED" ] || { echo "Error response from daemon: pull access denied, repository does not exist or may require 'docker login'" >&2; exit 1; }
    exit 0 ;;
  *"inspect --format={{.State.Status}} foundryx_ss_studio")
    [ -n "$FAKE_STUDIO_WAS_UP" ] && [ ! -e "$FAKE_LOG.studio_died" ] || [ -e "$FAKE_LOG.studio_up" ] || { echo "Error: No such object" >&2; exit 1; }
    echo running; exit 0 ;;
  *"compose up -d db pgbackups"*)
    if [ -n "$FAKE_DB_FAIL_MSG" ] && [ ! -e "$FAKE_LOG.db_failed" ]; then
      touch "$FAKE_LOG.db_failed"; echo "$FAKE_DB_FAIL_MSG" >&2; exit 1
    fi
    exit 0 ;;
  *"compose up -d --no-recreate redis"*)
    if [ -n "$FAKE_REDIS_FAIL_MSG" ] && [ ! -e "$FAKE_LOG.redis_failed" ]; then
      touch "$FAKE_LOG.redis_failed"; echo "$FAKE_REDIS_FAIL_MSG" >&2; exit 1
    fi
    exit 0 ;;
  *"compose exec"*"redis-cli ping"*)
    # Plan 39: auth is honoured ONLY when the exec forwards it with
    # `-e REDISCLI_AUTH` (a real container sees no host env otherwise), AND the
    # env var is set. Never echo the value.
    case "$args" in
      *" -a "*|*"--pass"*) echo "docker-stub: password on a command line" >> "$FAKE_LOG" ;;
    esac
    if [ -n "$REDISCLI_AUTH" ] && [[ " $args " == *" -e REDISCLI_AUTH "* ]]; then
      n=0; [ -f "$FAKE_LOG.authn" ] && n=$(cat "$FAKE_LOG.authn"); n=$((n + 1)); echo "$n" > "$FAKE_LOG.authn"
      if [ -n "$FAKE_REDIS_REFUSED_COUNT" ] && [ "$n" -le "$FAKE_REDIS_REFUSED_COUNT" ]; then
        echo "stub: authenticated ping #$n refused" >> "$FAKE_LOG"
        echo "Could not connect to Redis at redis:6379: Connection refused"; exit 0
      fi
      if [ "$n" = "1" ] && [ -n "$FAKE_REDIS_FIRST_REPLY" ]; then
        echo "stub: authenticated ping #1" >> "$FAKE_LOG"
        printf '%b\n' "$FAKE_REDIS_FIRST_REPLY"; exit 0
      fi
      if [ "$REDISCLI_AUTH" = "$FAKE_EXPECTED_PW" ]; then
        echo "stub: authenticated ping, REDISCLI_AUTH matched" >> "$FAKE_LOG"
      fi
      echo "${FAKE_REDIS_AUTH_REPLY:-PONG}"
    else
      echo "stub: unauthenticated ping" >> "$FAKE_LOG"
      echo "${FAKE_REDIS_NOAUTH_REPLY:-NOAUTH Authentication required.}"
    fi
    exit 0 ;;
  *"compose ps -q "*)
    echo "cid_${args##* }"; exit 0 ;;
  *"inspect --format={{.State.Health.Status}} "*)
    cid="${args##* }"
    if [ "$cid" = "cid_backend_green" ]; then echo "$FAKE_BACKEND_HEALTH"; else echo healthy; fi
    exit 0 ;;
  *"inspect --format={{.State.Status}} "*)
    cid="${args##* }"
    if [ "$cid" = "cid_backend_green" ]; then echo "$FAKE_BACKEND_STATUS"; else echo running; fi
    exit 0 ;;
  *"Config.Env"*)
    [ -n "${FAKE_RUNNING_SHA:-}" ] && echo "GIT_SHA=$FAKE_RUNNING_SHA"
    echo "PATH=/usr/bin"; exit 0 ;;
  *"inspect --format={{.RestartCount}} "*)
    echo 0; exit 0 ;;
  "logs "*)
    cid="${args##* }"
    if [ "$cid" != "cid_beat" ] && [ "$FAKE_WORKERS_READY" = "1" ]; then
      echo "[INFO/MainProcess] celery@abc123 ready."
      # A long log after the ready line: a reader that stops at the first
      # match closes the pipe and this writer dies of SIGPIPE (141).
      if [ "$FAKE_LONG_LOGS" = "1" ]; then
        yes "[INFO/MainProcess] Task done in 0.01s" | head -n 200000
        exit $?
      fi
    fi
    exit 0 ;;
esac
exit 0
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


FAKE_REDIS_PW = "deadbeef" * 8  # obvious fake (64 hex chars, valid form), never a real secret


def _run(tmp_path, dotenv=None, compose=None, **env_over):
    if shutil.which("bash") is None:
        pytest.skip("bash not available")
    root = tmp_path / "deploy"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / "blue_green_deploy.sh")
    (root / ".env").write_text(
        f"REDIS_PASSWORD={FAKE_REDIS_PW}\n" if dotenv is None else dotenv
    )
    if compose is not None:
        (root / "docker-compose.yml").write_text(compose)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    log.write_text("")
    _exe(bin_dir / "docker", FAKE_DOCKER)
    # `sudo install` really copies (so a test can read the Caddy site file); nothing else runs. The site
    # as Caddy last loaded it is kept, and Caddy can refuse a site with the studio in it.
    _exe(bin_dir / "sudo", '#!/bin/sh\necho "sudo $*" >> "$FAKE_LOG"\nif [ "$1" = install ]; then shift; exec install "$@"; fi\n'
         'if [ "$2" = validate ] && [ -n "$FAKE_CADDY_REFUSES_STUDIO" ] && grep -q @studio "$CADDY_SITE_FILE"; then exit 1; fi\n'
         'if [ "$2" = reload ]; then cp "$CADDY_SITE_FILE" "$CADDY_SITE_FILE.live"; grep -q @studio "$CADDY_SITE_FILE" && echo "stub: live [with studio]" >> "$FAKE_LOG" || echo "stub: live [without studio]" >> "$FAKE_LOG"; '
         'if [ -n "$FAKE_RELOAD_FAILS_LATE" ] && grep -q @studio "$CADDY_SITE_FILE"; then exit 1; fi; fi\nexit 0\n')
    # The studio's own health page, asked on the loopback port the site forwards to.
    _exe(bin_dir / "curl", '#!/bin/sh\necho "curl $*" >> "$FAKE_LOG"\ncase "$*" in *http://127.0.0.1:3300/studio/api/health*) ;; *) exit 7 ;; esac\n'
         '[ -n "$FAKE_STUDIO_SILENT" ] && exit 7\n'
         'if [ -n "$FAKE_STUDIO_SLOW" ]; then n=$(cat "$FAKE_LOG.asked" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$FAKE_LOG.asked"; [ $((n % 2)) = 0 ] || exit 28; fi\n'
         '[ -e "$FAKE_LOG.studio_died" ] && exit 7\n[ -n "$FAKE_STUDIO_WAS_UP" ] || [ -e "$FAKE_LOG.studio_up" ] || exit 7\n')
    _exe(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    _exe(bin_dir / "timeout", '#!/bin/sh\n[ -z "$FAKE_TIMEOUT_LOG" ] || echo "timeout $*" >> "$FAKE_LOG"\n[ "$1" != -k ] || shift 2\nshift\nexec "$@"\n')
    env = {
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "HOME": str(tmp_path),
        "IMAGE_TAG": "abc123",
        "APP_DOMAIN": "example.test",
        "TLS_EMAIL": "ops@example.test",
        "CADDY_SITE_FILE": str(tmp_path / "site.caddy"),
        "CADDY_CONFIG": str(tmp_path / "Caddyfile"),
        "DRAIN_SECONDS": "0",
        "FAKE_LOG": str(log),
        "FAKE_BACKEND_HEALTH": "healthy",
        "FAKE_BACKEND_STATUS": "running",
        "FAKE_WORKERS_READY": "1",
        "FAKE_LONG_LOGS": "0",
        "FAKE_EXPECTED_PW": FAKE_REDIS_PW,
    }
    env.update(env_over)
    result = subprocess.run(
        ["bash", str(root / "scripts" / "blue_green_deploy.sh")],
        env=env, capture_output=True, text=True, timeout=60,
    )
    active = root / ".active_color"
    return result, log.read_text(), (active.read_text().strip() if active.exists() else None)


def test_the_health_budget_defaults_to_sorento_crms_four_minutes():
    text = SCRIPT.read_text()
    assert 'HEALTH_WAIT_TICKS="${HEALTH_WAIT_TICKS:-120}"' in text
    assert "TICK_SECONDS=2" in text


def test_a_new_colour_that_exits_during_start_aborts_at_once_and_is_stopped(tmp_path):
    result, calls, active = _run(
        tmp_path, FAKE_BACKEND_HEALTH="starting", FAKE_BACKEND_STATUS="exited"
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DEPLOY ABORTED (backend_green exited during start (status=exited" in out
    assert "Swap NOT performed - blue keeps serving" in out
    assert "stop backend_green frontend_green" in calls
    assert "sudo" not in calls  # Caddy never touched
    assert "--force-recreate" not in calls  # workers never recreated
    assert active is None


def test_a_new_colour_never_healthy_within_budget_aborts_with_a_named_error(tmp_path):
    result, calls, active = _run(
        tmp_path, FAKE_BACKEND_HEALTH="starting", HEALTH_WAIT_TICKS="3"
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DEPLOY ABORTED (backend_green not healthy after 6s)" in out
    assert "stop backend_green frontend_green" in calls
    assert "sudo" not in calls
    assert "--force-recreate" not in calls
    assert active is None


def test_a_healthy_deploy_swaps_then_recreates_and_gates_workers(tmp_path):
    result, calls, active = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == "green"
    # workers recreated only after the swap (Caddy reload) happened
    assert calls.index("sudo caddy reload") < calls.index("--force-recreate")
    for svc in ("worker_workflow", "worker_jobs", "worker_omni"):
        assert f"{svc} ready after" in result.stdout
    assert "beat running (no restarts" in result.stdout


def test_a_worker_that_never_logs_ready_fails_the_deploy_after_the_swap(tmp_path):
    result, calls, active = _run(tmp_path, FAKE_WORKERS_READY="0", WORKER_WAIT_TICKS="2")
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DEPLOY FAILED AFTER SWAP (worker_workflow did not prove startup" in out
    # old colour left running for rollback: step 7 never reached
    assert "stop backend_blue" not in calls


def test_a_refused_image_download_aborts_with_a_named_reason_and_touches_nothing(tmp_path):
    """F246: once the image repository is private, a server that is not signed in must say so."""
    result, calls, active = _run(tmp_path, FAKE_PULL_REFUSED="1")
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "DEPLOY ABORTED (the app images could not be downloaded" in out
    assert "blue keeps serving" in out and "DEPLOY.md 'Private images'" in out
    assert " up -d" not in calls and "sudo" not in calls
    assert active is None


def test_skip_migrations_is_announced(tmp_path):
    result, _calls, _active = _run(tmp_path, SKIP_MIGRATIONS="1")
    assert "SKIP_MIGRATIONS=1" in result.stdout + result.stderr


def test_compose_passes_the_bootstrap_controls_into_the_backend_env():
    """The compose env block is an allow-list: without these the documented
    SKIP_MIGRATIONS=1 bypass never reached the container."""
    import yaml

    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    env = compose["services"]["backend_green"]["environment"]
    for key in ("SKIP_MIGRATIONS", "BOOTSTRAP_LOCK_TIMEOUT", "BOOTSTRAP_ATTEMPTS", "BOOTSTRAP_RETRY_DELAY"):
        assert key in env, key


def test_a_ready_worker_with_a_long_log_is_not_misread_as_never_ready(tmp_path):
    """Review S3: `docker logs | grep` under `set -o pipefail` can report a
    started worker as not ready when grep stops at the first match and the
    writer dies of SIGPIPE. The gate captures the log first."""
    result, _calls, active = _run(tmp_path, FAKE_LONG_LOGS="1", WORKER_WAIT_TICKS="5")
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == "green"
    assert "worker_workflow ready after" in result.stdout


def test_bootstrap_attempts_fit_the_health_budget():
    """Review S4: start.sh's default retries must fit the 240s budget."""
    start_sh = (REPO / "service_backend" / "start.sh").read_text()
    assert 'BOOTSTRAP_ATTEMPTS="${BOOTSTRAP_ATTEMPTS:-4}"' in start_sh
    assert "BOOTSTRAP_ATTEMPTS: ${BOOTSTRAP_ATTEMPTS:-4}" in (REPO / "docker-compose.yml").read_text()


# ── Sorento designer studio: hosted once its image is pinned in docker-compose.yml ──

STUDIO_PIN = "ghcr.io/example/private-studio:0123abc"
STUDIO_TOKEN = "ghp_zztmadeup0000000000000000000000000000"
STUDIO = {"FAKE_STUDIO_SECRET": "ab" * 32, "FAKE_STUDIO_LOGIN": f"zzt-robot:{STUDIO_TOKEN}"}


def _studio_compose(image):
    return f"services:\n  web:\n    image: example/web:1\n  studio:\n    container_name: x\n    image: {image}\n"


@pytest.mark.parametrize("compose", [None, _studio_compose("example/private-studio:unset"), _studio_compose('"example/private-studio:unset"')])
def test_without_a_pinned_image_no_studio_route_and_no_studio_container(tmp_path, compose):
    result, calls, _active = _run(tmp_path, compose=compose)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "/studio" not in (tmp_path / "site.caddy").read_text()
    assert "--profile studio" not in calls and " studio\n" not in calls


def _live(calls):
    """What the site had each time Caddy loaded it."""
    return [line.removeprefix("stub: live [").removesuffix("]") for line in calls.splitlines() if line.startswith("stub: live [")]


def test_the_studio_is_routed_only_once_it_answers(tmp_path):
    """Before its first start nothing listens on its port: /studio stays the platform's own not-found page."""
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _live(calls) == ["without studio", "with studio"]
    assert _line_index(calls, "--profile studio up") < _line_index(calls, "/studio/api/health") < _line_index(calls, "stub: live [with studio]")


def test_a_running_studio_keeps_its_route_through_the_whole_deploy(tmp_path):
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, FAKE_STUDIO_WAS_UP="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _live(calls) == ["with studio"]


@pytest.mark.parametrize("over", [{"FAKE_STUDIO_LOGIN": ""}, {"FAKE_STUDIO_CRASHES": "1"}, {"FAKE_STUDIO_SILENT": "1"}])
def test_a_studio_that_does_not_run_or_answer_gets_no_route(tmp_path, over):
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **{**STUDIO, **over})
    assert result.returncode == 0 and active == "green"
    assert "studio" not in (tmp_path / "site.caddy").read_text() and _live(calls) == ["without studio"]
    assert "::warning::" in result.stdout + result.stderr


def test_a_studio_that_stops_answering_loses_its_route(tmp_path):
    """It ran when the site was written, and the new image does not come up."""
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, FAKE_STUDIO_WAS_UP="1", FAKE_STUDIO_BREAKS="1")
    assert result.returncode == 0 and active == "green"
    assert _live(calls) == ["with studio", "without studio"]


def test_a_studio_route_that_caddy_refuses_leaves_the_release_and_the_old_site(tmp_path):
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, FAKE_CADDY_REFUSES_STUDIO="1")
    assert result.returncode == 0 and active == "green"
    assert set(_live(calls)) == {"without studio"}
    assert "studio" not in (tmp_path / "site.caddy").read_text()  # a later reload or restart of Caddy still works
    assert "/studio is not routed" in result.stdout
    assert "::warning::" in result.stdout + result.stderr


def test_a_reload_that_fails_after_caddy_took_the_file_is_taken_back_in_both_places(tmp_path):
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, FAKE_RELOAD_FAILS_LATE="1")
    assert result.returncode == 0 and active == "green"
    assert _live(calls) == ["without studio", "with studio", "without studio"]
    assert (tmp_path / "site.caddy").read_text() == (tmp_path / "site.caddy.live").read_text()
    assert "/studio is not routed" in result.stdout


def test_a_running_studio_that_answers_slowly_keeps_its_route_when_the_sign_in_is_missing(tmp_path):
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **{**STUDIO, "FAKE_STUDIO_LOGIN": ""},
                                 FAKE_STUDIO_WAS_UP="1", FAKE_STUDIO_SLOW="1")
    assert result.returncode == 0 and active == "green"
    assert _live(calls) == ["with studio"]


def test_a_pinned_image_adds_the_studio_route_and_starts_it_after_the_swap(tmp_path):
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    assert result.returncode == 0, result.stdout + result.stderr
    site = (tmp_path / "site.caddy").read_text()
    # handle (not handle_path): the app's basePath is /studio, so the prefix must reach it.
    assert "\t@studio path /studio /studio/*\n\thandle @studio {\n" in site and "\t\treverse_proxy 127.0.0.1:3300 {\n" in site
    assert site.index("handle @studio") < site.index("\thandle {\n")
    assert calls.index("sudo caddy reload") < calls.index("--profile studio up -d --no-deps studio")
    assert f" pull {STUDIO_PIN}\n" in calls


def test_the_studio_refuses_a_body_larger_than_it_reads(tmp_path):
    """The studio reads at most 40 MB of a request (its next.config.ts), so a larger one is refused before it."""
    _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    site = (tmp_path / "site.caddy").read_text()
    block = site[site.index("handle @studio"):site.index("# Everything else")]
    assert "\t\trequest_body {\n\t\t\tmax_size 40MiB\n\t\t}\n" in block
    assert site.count("max_size") == 1  # nothing else on the site is limited here


def test_the_studio_is_told_the_visitors_own_address_and_never_one_the_visitor_wrote(tmp_path):
    """Every request sets the header: Cloudflare's client address from Cloudflare's own servers, else the connection's."""
    _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    site = (tmp_path / "site.caddy").read_text()
    block = site[site.index("handle @studio"):site.index("# Everything else")]
    [ranges] = re.findall(r"^\t\t@cloudflare remote_ip (.+)$", block, re.M)
    [others] = re.findall(r"^\t\t@direct not remote_ip (.+)$", block, re.M)
    assert ranges == others and {"173.245.48.0/20", "2606:4700::/32"} <= set(ranges.split())
    assert all(ipaddress.ip_network(r).is_global for r in ranges.split())
    assert "\t\trequest_header @cloudflare X-Studio-Client {http.request.header.CF-Connecting-IP}\n" in block
    assert "\t\trequest_header @direct X-Studio-Client {remote_host}\n" in block
    assert block.index("X-Studio-Client") < block.index("reverse_proxy")


def test_the_studio_gets_a_derived_cookie_secret_that_never_shows(tmp_path):
    secret = "ab" * 32
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "exec cid_backend_green python -m modules.planner3d.studio_adapter.session_secret" in calls
    assert "stub: studio override carries the derived secret" in calls
    assert secret not in calls and secret not in result.stdout + result.stderr
    # The image is pulled before the secret exists on disk, and the file goes even when the deploy is killed.
    assert calls.index(f" pull {STUDIO_PIN}") < calls.index("studio_adapter.session_secret")
    assert "trap cleanup EXIT" in SCRIPT.read_text()
    assert not [p for p in (tmp_path / "deploy").rglob("*") if p.is_file() and secret in p.read_text(errors="ignore")]


def test_no_cookie_secret_means_a_warning_not_a_failed_release_or_an_open_studio(tmp_path):
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **{**STUDIO, "FAKE_STUDIO_SECRET": ""})
    assert result.returncode == 0 and active == "green"
    assert "--profile studio up" not in calls
    assert "::warning::studio did not start" in result.stdout + result.stderr


def test_the_image_is_pulled_as_the_robot_and_its_token_never_shows(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, TMPDIR=str(scratch))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "exec cid_backend_green python -m modules.planner3d.studio_adapter.image_registry" in calls
    assert "stub: registry token came on stdin" in calls and "stub: no private docker config" not in calls
    login = next(line for line in calls.splitlines() if line.startswith("docker ") and " login ghcr.io " in line)
    pull = next(line for line in calls.splitlines() if line.startswith("docker ") and line.endswith(f" pull {STUDIO_PIN}"))
    config = login.split()[2]
    assert login == f"docker --config {config} login ghcr.io -u zzt-robot --password-stdin"
    assert pull == f"docker --config {config} pull {STUDIO_PIN}"
    # Never the host's own docker sign-in, and nothing is left behind.
    assert config.startswith(str(scratch)) and list(scratch.iterdir()) == []
    assert STUDIO_TOKEN not in calls and STUDIO_TOKEN not in result.stdout + result.stderr


def test_the_studio_comes_after_everything_the_release_needs_and_every_step_has_a_time_limit(tmp_path):
    """A registry that never answers must not hold the workers, the active color or the deploy lock."""
    scratch = tmp_path / "scratch"
    (scratch / "foundryx-studio.killed").mkdir(parents=True)  # left by a deploy killed the hard way
    result, calls, _active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **STUDIO, TMPDIR=str(scratch), FAKE_TIMEOUT_LOG="1")
    assert result.returncode == 0, result.stdout + result.stderr
    first = _line_index(calls, "studio_adapter.image_registry")
    assert _line_index(calls, "--no-deps worker_workflow") < _line_index(calls, "stub: unauthenticated ping", last=True) < first
    limited = [line for line in calls.splitlines() if line.startswith("timeout ")]
    for step in ("image_registry", " login ghcr.io ", f" pull {STUDIO_PIN}", "session_secret", "--profile studio up ", "/studio/api/health", "caddy validate", "caddy reload"):
        assert any(step in line for line in limited), step
    assert _line_index(calls, " logout ghcr.io") > _line_index(calls, f" pull {STUDIO_PIN}")
    # `timeout -k <grace> <limit> ...` (0 = no limit). A wait for the ssh port and the lock, the slowest release and the
    # slowest studio together fit the CI step, or a stalled download turns a finished release red.
    steps_with_limit = [line.split() for line in limited if line.split()[1] == "-k"]
    counts = [words for words in steps_with_limit if "modules.ideation.release_check" in words]  # before the swap
    studio = [words for words in steps_with_limit if words not in counts]
    assert len(counts) == 1 and len(studio) == 10 and all(int(words[3]) > 0 for words in steps_with_limit)

    def longest(steps):
        return sum(int(words[2]) + int(words[3]) for words in steps)

    slowest = longest(studio)
    text = SCRIPT.read_text()

    def default(name):
        return int(re.search(name + r":-(\d+)", text)[1])

    def waited_for(first):  # how many containers the loop that starts with `first` waits for, one after the other
        return len(re.search(rf"^for svc in ({first} [^;]+); do", text, re.M)[1].split())

    lock_wait, tick = default("DEPLOY_LOCK_TIMEOUT_SECONDS"), int(re.search(r"^TICK_SECONDS=(\d+)", text, re.M)[1])
    release = longest(counts) + default("DRAIN_SECONDS") + tick * (
        waited_for("backend") * default("HEALTH_WAIT_TICKS") + waited_for("worker_workflow") * default("WORKER_WAIT_TICKS"))
    assert slowest <= lock_wait  # so a CI retry gets the lock from a first attempt that is still at the studio
    steps = [s for job in yaml.safe_load((REPO / ".github/workflows/deploy.yml").read_text())["jobs"].values() for s in job.get("steps", [])]
    [step] = [s for s in steps if "scripts/blue_green_deploy.sh" in str(s.get("with", {}).get("command", "")) and "IMAGE_TAG" in s["with"]["command"]]
    assert int(step["with"]["timeout_minutes"]) * 60 >= 120 + lock_wait + release + slowest
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("over", [{"FAKE_STUDIO_LOGIN": ""}, {"FAKE_STUDIO_LOGIN": "Traceback: boom"}, {"FAKE_LOGIN_REFUSED": "1"}])
def test_no_sign_in_or_a_refused_one_keeps_the_running_studio_and_the_release(tmp_path, over):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result, calls, active = _run(tmp_path, compose=_studio_compose(STUDIO_PIN), **{**STUDIO, **over}, TMPDIR=str(scratch))
    assert result.returncode == 0 and active == "green"
    assert "::warning::studio did not start" in result.stdout + result.stderr
    assert f"pull {STUDIO_PIN}" not in calls and "--profile studio up" not in calls and "rm -f studio" not in calls
    assert list(scratch.iterdir()) == [] and STUDIO_TOKEN not in calls + result.stdout + result.stderr


def test_compose_studio_service_is_loopback_only_and_takes_nothing_from_env():
    import yaml
    svc = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]["studio"]
    assert svc["profiles"] == ["studio"] and "env_file" not in svc
    assert svc["ports"] == ["127.0.0.1:3300:4620"]
    # The image is pinned here, never in env, and never under a public repository.
    assert svc["image"].startswith("ghcr.io/jayson-odoo/sorento-designer:")
    assert "$" not in svc["image"] and "foundryx-shared-service" not in svc["image"] and "jayden" not in svc["image"]
    assert "AUTH_SECRET" not in svc["environment"]  # blue_green_deploy.sh adds the derived one
    # Never empty: an empty URL would put the studio on its mock data.
    assert svc["environment"]["STUDIO_BACKEND_URL"] == "https://${APP_DOMAIN:-localhost}${BACKEND_PATH:-/be}/planner3d/studio"
    assert svc["environment"]["EN_URL"] == ""
    assert "mem_limit" in svc and svc["networks"] == ["foundryx_ss_web"]


def test_no_studio_setting_is_read_from_env_anywhere():
    import re
    for name in ("docker-compose.yml", ".env.example", "scripts/blue_green_deploy.sh", ".github/workflows/deploy.yml", "DEPLOY.md"):
        text = (REPO / name).read_text()
        for key in ("STUDIO_IMAGE", "STUDIO_AUTH_SECRET", "STUDIO_EN_ORIGINS", "STUDIO_HOST_PORT"):
            assert not re.search(rf"\b{key}\b", text), f"{name} still names {key}"


# ── Plan 39: Redis password step (7a-7c) ─────────────────────────────────────
def _line_index(calls: str, needle: str, *, last=False) -> int:
    lines = calls.splitlines()
    hits = [i for i, ln in enumerate(lines) if needle in ln]
    assert hits, f"control: {needle!r} not found in recorded calls:\n{calls}"
    return hits[-1] if last else hits[0]


def test_plan39_healthy_deploy_recreates_redis_after_old_color_then_checks(tmp_path):
    result, calls, active = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert active == "green"
    rm_old = _line_index(calls, "compose rm -f backend_blue frontend_blue")
    redis_up = _line_index(calls, "docker compose up -d redis", last=True)
    authed = _line_index(calls, "stub: authenticated ping, REDISCLI_AUTH matched", last=True)
    unauthed = _line_index(calls, "stub: unauthenticated ping")
    assert rm_old < redis_up < authed < unauthed
    # AC-39-14: one authenticated ping BEFORE the new color starts, one AFTER redis is recreated
    first_authed = _line_index(calls, "stub: authenticated ping, REDISCLI_AUTH matched")
    new_color_up = _line_index(calls, "up -d --no-deps backend_green")
    assert first_authed < new_color_up < redis_up < authed
    # the infra step did not recreate redis (the only plain `up -d redis` is the late one)
    assert sum(1 for ln in calls.splitlines() if ln.endswith("compose up -d redis")) == 1
    assert "--no-recreate redis" in calls


@pytest.mark.parametrize(
    "case,kwargs,message",
    [
        ("auth_ping_not_pong", {"FAKE_REDIS_AUTH_REPLY": "ERR invalid password", "REDIS_WAIT_TICKS": "2"}, "did not answer an authenticated PING"),
        ("unauth_not_refused", {"FAKE_REDIS_NOAUTH_REPLY": "PONG"}, "accepted an unauthenticated PING"),
    ],
)
def test_plan39_redis_check_failures_exit_nonzero_with_new_color_already_active(
    tmp_path, case, kwargs, message
):
    result, calls, active = _run(tmp_path, **kwargs)
    out = result.stdout + result.stderr
    assert result.returncode != 0, f"{case}: {out}"
    assert message in out, f"{case}: {out}"
    # the swap already happened, so the file must already say green
    assert active == "green", case
    # control: it really got past the swap and the old-color removal
    assert "sudo caddy reload" in calls
    assert "compose rm -f backend_blue frontend_blue" in calls
    assert FAKE_REDIS_PW not in out


def test_plan39_password_never_logged_and_reaches_the_stub_only_via_env(tmp_path):
    result, calls, active = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    # control: the fake value really was set in the fixture and DID reach the stub (env path)
    assert FAKE_REDIS_PW in (tmp_path / "deploy" / ".env").read_text()
    assert "stub: authenticated ping, REDISCLI_AUTH matched" in calls
    # ... but is never printed, nor recorded in any stub call line
    assert FAKE_REDIS_PW not in result.stdout + result.stderr
    assert FAKE_REDIS_PW not in calls
    assert "password on a command line" not in calls
    assert not any("redis-cli" in ln and " -a " in ln for ln in calls.splitlines())


# ── AC-39-13: REDIS_PASSWORD is validated before the first compose call ──────
BAD_PASSWORDS = [
    pytest.param("", id="missing"),
    pytest.param("abc123", id="too_short"),
    pytest.param("ab%41cd" + "a" * 30, id="percent_padded"),
    pytest.param("a" * 20 + "/" + "b" * 20, id="slash"),
    pytest.param("a" * 20 + "#" + "b" * 20, id="hash"),
    pytest.param("a" * 20 + "?" + "b" * 20, id="question"),
    pytest.param("$(touch PWNED)" + "a" * 30, id="command_substitution"),
]


@pytest.mark.parametrize("bad", BAD_PASSWORDS)
def test_ac_39_13_bad_password_rejected_before_any_compose_call(tmp_path, bad):
    dotenv = f"REDIS_PASSWORD={bad}\n" if bad else ""
    cwd_before = set(os.listdir(os.getcwd()))
    result, calls, active = _run(tmp_path, dotenv=dotenv)
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert "::error::" in out, out
    assert "docker compose" not in calls, f"something was touched:\n{calls}"
    if bad:
        assert bad not in out, "the bad value was printed"
    assert active is None
    # no command substitution ever ran
    assert not (tmp_path / "deploy" / "PWNED").exists()
    assert not (tmp_path / "PWNED").exists()
    assert "PWNED" not in set(os.listdir(os.getcwd())) - cwd_before


def test_ac_39_13_control_good_64_hex_password_runs_the_deploy(tmp_path):
    good = "0123456789abcdef" * 4
    result, calls, active = _run(tmp_path, dotenv=f"REDIS_PASSWORD={good}\n", FAKE_EXPECTED_PW=good)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "docker compose" in calls
    assert active == "green"


# ── AC-39-14: wrong password on live redis stops the deploy before anything moves
def test_ac_39_14_wrongpass_aborts_before_new_color_and_names_rotation(tmp_path):
    result, calls, active = _run(
        tmp_path, FAKE_REDIS_FIRST_REPLY="WRONGPASS invalid username-password pair", REDIS_WAIT_TICKS="2"
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert "::error::" in out
    assert "ACL SETUSER" in out or "rotat" in out.lower(), out
    # control: the infra step did run and the authenticated ping was attempted
    assert "compose up -d --no-recreate redis" in calls
    assert "stub: authenticated ping #1" in calls
    # nothing moved
    assert "up -d --no-deps" not in calls, "new color was started"
    assert "stop backend_blue" not in calls and "rm -f backend_blue" not in calls
    assert "sudo" not in calls
    assert active is None


def test_ac_39_14_open_server_auth_failed_then_pong_continues(tmp_path):
    first = "AUTH failed: ERR AUTH <password> called without any password configured for the default user.\\nPONG"
    result, calls, active = _run(tmp_path, FAKE_REDIS_FIRST_REPLY=first)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stub: authenticated ping #1" in calls  # control: the open-server reply was served
    assert "up -d --no-deps" in calls and active == "green"


# ── Fallback branch (X6/X7/X8), run for real through the stub ────────────────
SIGNATURE_MSG = "network foundryx_ss_network has active endpoints"


def test_x6_x8_infra_failure_with_signature_takes_the_network_recreate_fallback(tmp_path):
    result, calls, active = _run(tmp_path, FAKE_REDIS_FAIL_MSG=SIGNATURE_MSG)
    assert result.returncode == 0, result.stdout + result.stderr
    down = _line_index(calls, "compose --profile blue --profile green down --remove-orphans")
    redis_after = _line_index(calls, "compose up -d --no-recreate redis", last=True)
    assert down < redis_after, "redis must be started after the stack down"
    assert active == "green"


def test_x7_db_pgbackups_failure_with_signature_also_enters_the_fallback(tmp_path):
    # `a && b` -> `a ; b` would swallow the first failure: redis would start,
    # the group would succeed and `down` would never run.
    result, calls, active = _run(tmp_path, FAKE_DB_FAIL_MSG=SIGNATURE_MSG)
    assert result.returncode == 0, result.stdout + result.stderr
    down = _line_index(calls, "compose --profile blue --profile green down --remove-orphans")
    redis_after = _line_index(calls, "compose up -d --no-recreate redis", last=True)
    assert down < redis_after
    assert active == "green"


@pytest.mark.parametrize("which", ["FAKE_DB_FAIL_MSG", "FAKE_REDIS_FAIL_MSG"])
def test_x8_non_signature_infra_failure_aborts_before_any_color_starts(tmp_path, which):
    result, calls, active = _run(tmp_path, **{which: "no space left on device"})
    out = result.stdout + result.stderr
    assert result.returncode != 0
    assert "::error::infra up failed" in out
    assert "down --remove-orphans" not in calls
    assert "up -d --no-deps" not in calls, "a color was started"
    assert "sudo" not in calls
    assert active is None


# ── Plan 39 re-review round ──────────────────────────────────────────────────
def test_ac_39_14_refused_first_then_wrongpass_still_aborts_before_new_color(tmp_path):
    # Closes the mutation "a single ping with no wait": the first reply is a
    # connection refusal (redis still starting), WRONGPASS only comes later.
    result, calls, active = _run(
        tmp_path,
        FAKE_REDIS_REFUSED_COUNT="1",
        FAKE_REDIS_AUTH_REPLY="WRONGPASS invalid username-password pair",
        REDIS_WAIT_TICKS="5",
    )
    out = result.stdout + result.stderr
    assert result.returncode != 0, out
    assert "::error::" in out
    assert "stub: authenticated ping #1 refused" in calls  # control: the refusal was served
    assert "up -d --no-deps" not in calls, "new color started despite WRONGPASS"
    assert "sudo" not in calls
    assert active is None


def test_ac_39_14_redis_never_answers_early_check_warns_and_continues(tmp_path):
    result, calls, active = _run(
        tmp_path, FAKE_REDIS_REFUSED_COUNT="3", REDIS_WAIT_TICKS="3"
    )
    out = result.stdout + result.stderr
    assert "stub: authenticated ping #3 refused" in calls  # control: pings were refused
    warn = [ln for ln in out.splitlines() if "::warning::" in ln and "password" in ln.lower()]
    assert warn, f"no ::warning:: about the password check could not run:\n{out}"
    assert "up -d --no-deps backend_green" in calls, "must not become a silent abort"
    assert result.returncode == 0, out
    assert active == "green"

