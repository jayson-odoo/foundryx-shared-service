"""SS-PLANNER3D-ENGINE-SWITCH-QUEUED: saving 3D Planner > Settings > Model engine moves
every QUEUED model job of that tenant onto the saved engine, so the new engine's worker
claims it on its next tick. A job queued under the old engine no longer waits forever.
Running jobs, render / convert jobs and other tenants' jobs are never touched."""

from __future__ import annotations

import pytest

from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    TENANT_B,
    claim,
    p3,
    staff,
    staff_b,
    submit_model,
    submit_render,
    worker_token,
)
from tests.test_planner3d_claude_worker import (  # noqa: F401 - fakes is a fixture
    FakeClient,
    _connection,
    _job,
    _run_next,
    box,
    fakes,
    reply,
)

CAPS = {"jobCapUsd": 2, "monthlyCapUsd": 50}


def _save(client, headers, engine, connection_id=None):
    res = client.put(
        "/planner3d/settings",
        headers=headers,
        json={"modelEngine": engine, "anthropicConnectionId": connection_id, **CAPS},
    )
    assert res.status_code == 200, res.text
    return res


def _set_engine(session_factory, job_id, engine):
    from modules.planner3d.models import P3Job

    db = session_factory()
    try:
        db.get(P3Job, job_id).engine = engine
        db.commit()
    finally:
        db.close()


def test_switch_to_claude_moves_a_queued_gpu_job_to_the_claude_tick(client, staff, p3, fakes):
    from app.models import DEFAULT_TENANT_ID

    job_id = submit_model(client, staff).json()["id"]
    assert _job(p3, job_id).engine == "gpu"  # queued under the GPU worker (the p3 fixture setting)
    assert _run_next(p3) is None  # the Claude tick does not see it yet

    conn = _connection(p3, DEFAULT_TENANT_ID)
    _save(client, staff, "claude", conn)

    assert _job(p3, job_id).engine == "claude"
    assert claim(client, ["model"]).status_code == 204  # the GPU worker no longer gets it
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    assert _run_next(p3) == job_id
    assert _job(p3, job_id).status == "succeeded"


def test_switch_without_a_connection_fails_the_moved_job_with_the_existing_message(client, staff, p3, fakes):
    job_id = submit_model(client, staff).json()["id"]
    _save(client, staff, "claude")  # no Anthropic connection chosen
    assert _run_next(p3) == job_id
    job = _job(p3, job_id)
    assert job.status == "failed" and job.error_code == "no_api_key"


def test_a_running_job_is_left_alone(client, staff, p3):
    running_id = submit_model(client, staff).json()["id"]
    queued_id = submit_model(client, staff).json()["id"]
    res = claim(client, ["model"])
    assert res.status_code == 200 and res.json()["jobId"] == running_id

    _save(client, staff, "claude")

    running = _job(p3, running_id)
    assert running.status == "running" and running.engine == "gpu"
    assert _job(p3, queued_id).engine == "claude"


def test_render_jobs_stay_on_the_gpu_worker(client, staff, p3):
    render_id = submit_render(client, staff).json()["id"]
    _save(client, staff, "claude")
    assert _job(p3, render_id).engine == "gpu"
    res = claim(client, ["render"])
    assert res.status_code == 200 and res.json()["jobId"] == render_id


def test_another_tenants_queued_job_is_untouched(client, staff, staff_b, p3):
    b_job = submit_model(client, staff_b).json()["id"]
    _save(client, staff, "claude")
    assert _job(p3, b_job).engine == "gpu"
    assert _job(p3, b_job).status == "queued"


def test_switch_back_to_gpu_returns_the_queued_job_to_the_gpu_worker(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    _save(client, staff, "claude")
    assert _job(p3, job_id).engine == "claude"
    _save(client, staff, "gpu")
    assert _job(p3, job_id).engine == "gpu"
    res = claim(client, ["model"])
    assert res.status_code == 200 and res.json()["jobId"] == job_id


def test_resaving_the_same_engine_moves_a_job_stamped_with_another(client, staff, p3):
    """The post-deploy repair: the owner re-saves settings once and an old job queued
    under the other engine is moved, even though the setting itself did not change."""
    _save(client, staff, "claude")
    job_id = submit_model(client, staff).json()["id"]
    _set_engine(p3, job_id, "gpu")  # queued before the switch, under the GPU worker
    _save(client, staff, "claude")
    assert _job(p3, job_id).engine == "claude"


def test_a_null_engine_job_counts_as_gpu(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    _set_engine(p3, job_id, None)  # rows from before the engine column
    _save(client, staff, "claude")
    assert _job(p3, job_id).engine == "claude"


def test_one_off_repair_moves_stuck_jobs_for_every_tenant_and_is_idempotent(client, staff, staff_b, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings
    from modules.planner3d.services import settings_service

    mine = submit_model(client, staff).json()["id"]
    b_job = submit_model(client, staff_b).json()["id"]
    db = p3()
    db.get(P3Settings, DEFAULT_TENANT_ID).model_engine = "claude"  # switched before this fix
    db.commit()
    try:
        assert settings_service.restamp_all_queued(db) == 1
        db.commit()
        assert settings_service.restamp_all_queued(db) == 0
        db.commit()
    finally:
        db.close()
    assert _job(p3, mine).engine == "claude"
    assert _job(p3, b_job).engine == "gpu"  # tenant B is still on the GPU worker


def test_the_repair_migration_is_chained_on_the_head():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "modules/planner3d/alembic/versions/0005_planner3d_engine_restamp.py"
    spec = importlib.util.spec_from_file_location("m0005", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.down_revision == "0004_planner3d_claude_engine"
    assert len(mod.revision) <= 32


@pytest.mark.parametrize("engine", ["claude", "gpu"])
def test_settings_save_still_returns_the_settings(client, staff, p3, engine):
    assert _save(client, staff, engine).json()["modelEngine"] == engine


# ── review round 1 ──────────────────────────────────────────────────────────

def test_a_job_running_at_the_switch_requeues_under_the_new_engine(client, staff, p3):
    from tests.planner3d_helpers import age_job

    job_id = submit_model(client, staff).json()["id"]
    assert claim(client, ["model"]).json()["jobId"] == job_id  # running on the GPU worker
    _save(client, staff, "claude")
    assert _job(p3, job_id).engine == "gpu"  # still running: left alone
    age_job(p3, job_id, heartbeat_minutes_ago=11)  # the GPU worker died

    assert claim(client, ["model"]).status_code == 204  # requeued, but not for the GPU worker
    job = _job(p3, job_id)
    assert job.status == "queued" and job.engine == "claude"


def test_a_save_during_the_upload_does_not_strand_the_new_job(client, staff, p3, monkeypatch):
    """The engine is read again, under the settings row lock, just before the submit commits."""
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings
    from modules.planner3d.services import job_service

    real_store = job_service._store

    def store_then_admin_switches(db, *args, **kwargs):
        db.get(P3Settings, DEFAULT_TENANT_ID).model_engine = "claude"  # the save lands mid-upload
        return real_store(db, *args, **kwargs)

    monkeypatch.setattr(job_service, "_store", store_then_admin_switches)
    job_id = submit_model(client, staff).json()["id"]
    assert _job(p3, job_id).engine == "claude"
