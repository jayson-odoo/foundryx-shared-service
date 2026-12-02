"""SS-PLANNER3D-ENGINE-SWITCH-QUEUED, after SS-PLANNER3D-REMOVE-GPU-ENGINE: Claude is the
only model engine. Saving 3D Planner > Settings still repairs every QUEUED model job of
that tenant that carries another stamp (the dropped ``gpu`` or NULL), so the Claude
worker claims it. Running jobs, render / convert jobs and other tenants' jobs are never
touched by a save; a running legacy job whose lease expires comes back as Claude."""

from __future__ import annotations

from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    TENANT_B,
    age_job,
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


def _save(client, headers, connection_id=None):
    res = client.put(
        "/planner3d/settings",
        headers=headers,
        json={"modelEngine": "claude", "anthropicConnectionId": connection_id, **CAPS},
    )
    assert res.status_code == 200, res.text
    return res


def _set(session_factory, job_id, **values):
    from modules.planner3d.models import P3Job

    db = session_factory()
    try:
        job = db.get(P3Job, job_id)
        for k, v in values.items():
            setattr(job, k, v)
        db.commit()
    finally:
        db.close()


def test_saving_moves_a_queued_gpu_job_to_the_claude_tick(client, staff, p3, fakes):
    from app.models import DEFAULT_TENANT_ID

    job_id = submit_model(client, staff).json()["id"]
    _set(p3, job_id, engine="gpu")  # queued before the GPU engine was dropped
    assert _run_next(p3) is None  # the Claude tick does not see it yet

    _save(client, staff, _connection(p3, DEFAULT_TENANT_ID))

    assert _job(p3, job_id).engine == "claude"
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    assert _run_next(p3) == job_id
    assert _job(p3, job_id).status == "succeeded"


def test_a_moved_job_without_a_connection_fails_with_the_existing_message(client, staff, p3, fakes):
    job_id = submit_model(client, staff).json()["id"]
    _set(p3, job_id, engine="gpu")
    _save(client, staff)  # no Anthropic connection chosen
    assert _run_next(p3) == job_id
    job = _job(p3, job_id)
    assert job.status == "failed" and job.error_code == "no_api_key"


def test_a_null_engine_job_is_moved(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    _set(p3, job_id, engine=None)  # rows from before the engine column
    _save(client, staff)
    assert _job(p3, job_id).engine == "claude"


def test_a_running_legacy_job_is_left_alone_then_requeues_as_claude(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    assert claim(client, ["model"]).json()["jobId"] == job_id
    _set(p3, job_id, engine="gpu")  # was running on the old GPU worker
    _save(client, staff)
    assert _job(p3, job_id).status == "running" and _job(p3, job_id).engine == "gpu"

    age_job(p3, job_id, heartbeat_minutes_ago=11)  # that worker is gone
    claim(client, ["render"])  # any claim tick sweeps stale leases
    job = _job(p3, job_id)
    assert job.status == "queued" and job.engine == "claude"


def test_render_jobs_are_never_touched(client, staff, p3):
    render_id = submit_render(client, staff).json()["id"]
    _save(client, staff)
    assert _job(p3, render_id).engine == "gpu"  # the pull worker's label
    assert _job(p3, render_id).status == "queued"


def test_another_tenants_queued_job_is_untouched(client, staff, staff_b, p3):
    b_job = submit_model(client, staff_b).json()["id"]
    _set(p3, b_job, engine="gpu")
    _save(client, staff)
    assert _job(p3, b_job).engine == "gpu"
    assert _job(p3, b_job).status == "queued"


def test_one_off_repair_0005_moves_stuck_jobs_for_every_tenant_and_is_idempotent(client, staff, staff_b, p3):
    from modules.planner3d.services import settings_service

    mine = submit_model(client, staff).json()["id"]
    b_job = submit_model(client, staff_b).json()["id"]
    _set(p3, mine, engine="gpu")
    _set(p3, b_job, engine=None)
    db = p3()
    try:
        assert settings_service.restamp_all_queued(db) == 2
        db.commit()
        assert settings_service.restamp_all_queued(db) == 0
        db.commit()
    finally:
        db.close()
    assert _job(p3, mine).engine == "claude"
    assert _job(p3, b_job).engine == "claude"


def _migration(name):
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / f"modules/planner3d/alembic/versions/{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_data_migrations_are_chained_on_the_head():
    m5 = _migration("0005_planner3d_engine_restamp")
    m6 = _migration("0006_planner3d_retire_gpu_engine")
    assert m5.down_revision == "0004_planner3d_claude_engine"
    assert m6.down_revision == m5.revision
    assert len(m5.revision) <= 32 and len(m6.revision) <= 32


def test_settings_save_returns_claude(client, staff, p3):
    assert _save(client, staff).json()["modelEngine"] == "claude"
