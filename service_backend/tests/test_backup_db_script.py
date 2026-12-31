"""SS-BACKUP-GDRIVE - `scripts/ops/backup-db.sh`, the nightly dump to Google Drive.

Same mechanism as sorento-crm's `scripts/ops/backup-db.sh`, plus one rule: the
local dump goes only after Drive is proven to hold the same bytes, so a failed
upload never loses the only backup. Runs against stub `docker` / `rclone` /
`curl` / `age` binaries (no network, no Docker); the fake Drive is a folder.
"""
import fcntl
import gzip
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ops" / "backup-db.sh"
DEPLOY_SCRIPT = REPO / "scripts" / "blue_green_deploy.sh"
DUMP_SQL = "-- PostgreSQL database dump\nCREATE TABLE public.users (id integer);\n"
HC = "https://hc.example/uuid"
NAME_RE = re.compile(r"shared_\d{8}T\d{6}Z\.sql\.gz")

FAKES = {
    "docker": r"""#!/usr/bin/env bash
echo "docker $*" >> "$FAKE_LOG"
[ -n "$FAKE_DUMP_FAIL" ] && { echo partial; exit 1; }
cat "$FAKE_DUMP_SQL"
""",
    # copy / check / delete against $FAKE_REMOTE. FAKE_COPY_TRUNCATES = copy says
    # ok but Drive holds other bytes; FAKE_COPY_LOST = copy says ok, no file.
    "rclone": r"""#!/usr/bin/env bash
echo "rclone $*" >> "$FAKE_LOG"
map() { case "$1" in *:*) echo "$FAKE_REMOTE/${1#*:}" ;; *) echo "$1" ;; esac; }
cmd="$1"; shift; args=(); inc=""
while [ $# -gt 0 ]; do
  case "$1" in
    --include) inc="$2"; shift 2 ;;
    --max-depth|--min-age) shift 2 ;;
    -*) shift ;;
    *) args+=("$1"); shift ;;
  esac
done
case "$cmd" in
  copy)
    [ -n "$FAKE_COPY_FAIL" ] && exit 1
    [ -n "$FAKE_COPY_LOST" ] && exit 0
    dst="$(map "${args[1]}")"; mkdir -p "$dst"; cp "${args[0]}" "$dst/"
    [ -n "$FAKE_COPY_TRUNCATES" ] && echo x > "$dst/$(basename "${args[0]}")"
    exit 0 ;;
  check)
    [ -n "$inc" ] || exit 9
    [ -f "${args[0]}$inc" ] || exit 9
    cmp -s "${args[0]}$inc" "$(map "${args[1]}")$inc" ;;
  delete) [ -z "$FAKE_PRUNE_FAIL" ] ;;
esac
""",
    "curl": '#!/usr/bin/env bash\necho "curl ${@: -1}" >> "$FAKE_LOG"\n[ -z "$FAKE_CURL_FAIL" ]\n',
    "age": '#!/usr/bin/env bash\necho "age $*" >> "$FAKE_LOG"\n[ -n "$FAKE_AGE_FAIL" ] && exit 1\ncat "$5" > "$4"\n',
}


class Box:
    def __init__(self, tmp: Path):
        self.tmp, self.work, self.drive = tmp, tmp / "work", tmp / "remote" / "db-backups" / "shared"
        self.lock = tmp / "state" / "backup.lock"
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for name, body in FAKES.items():
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        (tmp / "dump.sql").write_text(DUMP_SQL)
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "HOME": str(tmp),
            "FAKE_LOG": str(tmp / "calls.log"),
            "FAKE_REMOTE": str(tmp / "remote"),
            "FAKE_DUMP_SQL": str(tmp / "dump.sql"),
            "BACKUP_ENV_FILE": str(tmp / "none.env"),
            "BACKUP_DIR": str(self.work),
            "LOCK_FILE": str(self.lock),
            "HC_BACKUP_URL": HC,
        }

    def run(self, **extra):
        return subprocess.run(
            ["bash", str(SCRIPT)], env={**self.env, **{k: str(v) for k, v in extra.items()}},
            capture_output=True, text=True, timeout=60,
        )

    def calls(self, prefix=""):
        log = self.tmp / "calls.log"
        return [c for c in log.read_text().splitlines() if c.startswith(prefix)] if log.exists() else []

    @staticmethod
    def names(folder: Path):
        return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_good_run_puts_the_dump_on_drive_and_leaves_nothing_on_disk(box):
    r = box.run()
    assert r.returncode == 0, r.stdout + r.stderr
    (name,) = box.names(box.drive)
    assert NAME_RE.fullmatch(name)
    with gzip.open(box.drive / name, "rt") as fh:
        assert fh.read() == DUMP_SQL
    assert box.names(box.work) == []
    assert box.calls("docker") == ["docker exec foundryx_ss_db pg_dump -U foundryx foundryx_service"]
    assert box.calls("curl") == [f"curl {HC}/start", f"curl {HC}"]


def test_prune_is_30_days_and_only_this_jobs_files_after_the_check(box):
    assert box.run().returncode == 0
    verbs = [c.split()[1] for c in box.calls("rclone")]
    assert verbs == ["copy", "check", "delete"]
    (prune,) = box.calls("rclone delete")
    assert "gdrive:db-backups/shared --max-depth 1 --min-age 30d" in prune
    assert "--include shared_[0-9]" in prune


@pytest.mark.parametrize("fault", ["FAKE_COPY_FAIL", "FAKE_COPY_TRUNCATES", "FAKE_COPY_LOST"])
def test_unproven_upload_keeps_the_local_dump_and_never_prunes(box, fault):
    r = box.run(**{fault: 1})
    assert r.returncode == 6, r.stdout + r.stderr
    (name,) = box.names(box.work)
    with gzip.open(box.work / name, "rt") as fh:
        assert fh.read() == DUMP_SQL
    assert box.calls("rclone delete") == []
    assert box.calls("curl")[-1] == f"curl {HC}/fail"


OLD = "shared_20260101T000000Z.sql.gz"


def _leftover(box):
    box.work.mkdir()
    (box.work / OLD).write_bytes(gzip.compress(b"old"))
    (box.work / "someone-elses.sql.gz").write_text("keep")


def test_repeated_upload_failures_keep_only_the_newest_dump(box):
    _leftover(box)
    assert box.run(FAKE_COPY_FAIL=1).returncode == 6
    kept = box.names(box.work)
    assert len(kept) == 2 and "someone-elses.sql.gz" in kept and OLD not in kept


def test_good_run_clears_the_dump_a_failed_run_left(box):
    _leftover(box)
    assert box.run().returncode == 0
    assert box.names(box.work) == ["someone-elses.sql.gz"]


def test_failed_dump_keeps_the_earlier_dump_and_uploads_nothing(box):
    _leftover(box)
    assert box.run(FAKE_DUMP_FAIL=1).returncode == 3
    assert box.names(box.work) == sorted([OLD, "someone-elses.sql.gz"])
    assert box.calls("rclone") == []


def test_prune_failure_alarms_but_the_dump_is_on_drive(box):
    assert box.run(FAKE_PRUNE_FAIL=1).returncode == 7
    assert len(box.names(box.drive)) == 1 and box.names(box.work) == []
    assert box.calls("curl")[-1] == f"curl {HC}/fail"


def test_a_second_run_at_the_same_time_skips_quietly(box):
    box.lock.parent.mkdir()
    with open(box.lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert box.run().returncode == 75
    assert box.calls() == []


def test_a_failed_ping_never_fails_the_backup(box):
    assert box.run(FAKE_CURL_FAIL=1).returncode == 0
    assert len(box.names(box.drive)) == 1


def test_encrypted_mode_uploads_only_the_encrypted_file(box):
    r = box.run(BACKUP_ENCRYPT="age", AGE_RECIPIENT="age1example")
    assert r.returncode == 0, r.stdout + r.stderr
    (name,) = box.names(box.drive)
    assert name.endswith(".sql.gz.age") and box.names(box.work) == []


def test_failed_encryption_keeps_the_dump_and_uploads_nothing(box):
    assert box.run(BACKUP_ENCRYPT="age", AGE_RECIPIENT="age1example", FAKE_AGE_FAIL=1).returncode == 5
    (name,) = box.names(box.work)
    assert NAME_RE.fullmatch(name) and box.calls("rclone") == []


@pytest.mark.parametrize(
    "bad", [{"RETENTION_DAYS": "0"}, {"BACKUP_ENCRYPT": "rot13"}, {"BACKUP_ENCRYPT": "age"}, {"BACKUP_NAME": "../x"}]
)
def test_bad_settings_stop_before_the_dump(box, bad):
    assert box.run(**bad).returncode == 2
    assert box.calls("docker") == []


def test_env_file_is_read_but_not_when_others_can_write_it(box):
    env_file = box.tmp / "backup.env"
    env_file.write_text("RCLONE_DEST=gdrive:db-backups/other\n")
    env_file.chmod(0o600)
    assert box.run(BACKUP_ENV_FILE=env_file).returncode == 0
    assert len(box.names(box.drive.parent / "other")) == 1
    env_file.chmod(0o622)
    assert box.run(BACKUP_ENV_FILE=env_file).returncode == 2


def test_nothing_in_the_stack_writes_backups_to_the_prod_disk():
    services = yaml.safe_load((REPO / "docker-compose.yml").read_text())["services"]
    assert "pgbackups" not in services
    for name, svc in services.items():
        assert not [v for v in svc.get("volumes") or [] if "backup" in str(v)], name
    assert "pgbackups" not in DEPLOY_SCRIPT.read_text()
    assert services["db"]["container_name"] == "foundryx_ss_db"  # the script's default
