"""SS-PLANNER3D-CLAUDE-WORKER deploy invariants (real repo-root docker-compose.yml +
blue_green_deploy.sh): the script runner holds no secrets and has no route out; the
Claude worker has its own single-slot queue and is the only service that reaches it."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text())


def test_runner_is_locked_down(compose):
    runner = compose["services"]["planner3d_runner"]
    assert not runner.get("environment") and not runner.get("env_file")  # no secrets at all
    assert runner["read_only"] is True and runner["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in runner["security_opt"]
    assert list(runner["networks"]) == ["foundryx_ss_p3runner"]
    assert compose["networks"]["foundryx_ss_p3runner"]["internal"] is True
    assert "ports" not in runner and "volumes" not in runner
    assert runner["init"] is True


def test_only_the_claude_worker_reaches_the_runner(compose):
    on_net = sorted(n for n, s in compose["services"].items() if "foundryx_ss_p3runner" in (s.get("networks") or []))
    assert on_net == ["planner3d_runner", "worker_planner3d"]


def test_claude_worker_runs_one_job_at_a_time_on_its_queue(compose):
    cmd = compose["services"]["worker_planner3d"]["command"]
    assert cmd[cmd.index("-Q") + 1] == "planner3d" and cmd[cmd.index("-c") + 1] == "1"
    assert compose["services"]["worker_planner3d"]["mem_limit"]


def test_deploy_recreates_the_claude_worker_and_runner():
    script = (REPO_ROOT / "scripts" / "blue_green_deploy.sh").read_text()
    assert "planner3d_runner" in script
    assert script.count("worker_planner3d") >= 3  # pull, recreate, health-gate
