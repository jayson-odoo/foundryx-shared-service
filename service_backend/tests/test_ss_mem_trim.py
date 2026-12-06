"""SS-MEM-TRIM - prod memory / idle CPU bounds (owner 6 Dec docker stats).

Parses the REAL repo-root ``docker-compose.yml`` and ``start.sh`` plus the
live Celery app configs, so a later edit that drops a bound fails here
instead of silently growing the prod box again.
"""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"
START_SH = REPO_ROOT / "service_backend" / "start.sh"

CELERY_WORKERS = (
    "worker_workflow",
    "worker_jobs",
    "worker_jobs_docs",
    "worker_planner3d",
    "worker_omni",
)

# docker stats on the prod box, 6 Dec ~20:45 MYT (MiB). A mem_limit is never
# set below 1.5x what the container used then (lane rule).
OBSERVED_MIB = {
    "db": 1942,
    "redis": 737,
    "pgbackups": 9,
    "beat": 122,
    "worker_workflow": 2730,
    "worker_jobs": 708,
    "worker_jobs_docs": 543,
    "worker_omni": 376,
    "worker_planner3d": 329,
    "planner3d_runner": 22,
    "backend_blue": 936,
    "backend_green": 936,
    "frontend_blue": 149,
    "frontend_green": 149,
}

CELERY_APPS = (
    "app.workflow_engine.worker",
    "modules.omnichannel.worker",
    "modules.meetings.worker",
    "app.services.payment_worker",
)


@pytest.fixture(scope="module")
def services():
    with open(COMPOSE_PATH) as f:
        return yaml.safe_load(f)["services"]


def _flag(command: list, name: str) -> str:
    assert name in command, f"{name} missing from {command}"
    return command[command.index(name) + 1]


def _mib(limit: str) -> float:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([kmg])", str(limit).lower())
    assert m, f"unparseable mem_limit {limit!r}"
    return float(m.group(1)) * {"k": 1 / 1024, "m": 1, "g": 1024}[m.group(2)]


@pytest.mark.parametrize("name", CELERY_WORKERS)
def test_every_celery_worker_recycles_its_children(services, name):
    command = services[name]["command"]
    assert int(_flag(command, "--max-tasks-per-child")) > 0
    # KB; checked only AFTER a task ends, so a long build is never cut short.
    assert int(_flag(command, "--max-memory-per-child")) >= 400_000


def test_worker_workflow_has_explicit_concurrency_2(services):
    """No -c = one child per CPU; the beat ticks it runs need two."""
    assert _flag(services["worker_workflow"]["command"], "-c") == "2"


@pytest.mark.parametrize("name", sorted(OBSERVED_MIB))
def test_every_container_has_a_mem_limit_with_headroom(services, name):
    limit = services[name].get("mem_limit")
    assert limit, f"{name} has no mem_limit"
    assert _mib(limit) >= 1.5 * OBSERVED_MIB[name], (
        f"{name}: mem_limit {limit} is below 1.5x the observed {OBSERVED_MIB[name]} MiB"
    )


def test_gunicorn_recycles_web_workers():
    text = START_SH.read_text()
    assert "--max-requests" in text and "--max-requests-jitter" in text


@pytest.mark.parametrize("module", CELERY_APPS)
def test_celery_results_are_not_stored(module):
    """No code reads a Celery AsyncResult, so every stored result was a dead
    Redis key for a day (~35k/day from the beat ticks alone)."""
    app = importlib.import_module(module).celery_app
    assert app.conf.task_ignore_result is True
    expires = app.conf.result_expires
    seconds = expires.total_seconds() if hasattr(expires, "total_seconds") else expires
    assert seconds <= 3600


def test_db_loads_pg_stat_statements(services):
    """The owner's before/after reads the top queries from it."""
    command = services["db"]["command"]
    assert "shared_preload_libraries=pg_stat_statements" in command
