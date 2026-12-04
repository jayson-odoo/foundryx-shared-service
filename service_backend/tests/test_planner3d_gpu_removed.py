"""SS-PLANNER3D-REMOVE-GPU-ENGINE (owner 2 Dec: TripoSR is dropped). Model jobs run only
on the Claude engine inside Shared Service. The Mac pull worker keeps render / convert
jobs. The one-off data step moves every GPU setting and every queued GPU model job to
Claude; finished / running history rows keep their engine label."""

from __future__ import annotations

from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    p3,
    pull_claim as claim,
    staff,
    staff_b,
    submit_model,
    submit_render,
    worker_token,
)

CAPS = {"jobCapUsd": 2, "monthlyCapUsd": 50}


def _job(session_factory, job_id):
    from modules.planner3d.models import P3Job

    db = session_factory()
    try:
        return db.get(P3Job, job_id)
    finally:
        db.close()


def _legacy_gpu(session_factory, tenant_id, job_ids=(), status=None):
    """A tenant left on the GPU setting and jobs stamped gpu before this change."""
    from modules.planner3d.models import P3Job, P3Settings

    db = session_factory()
    try:
        db.merge(P3Settings(tenant_id=tenant_id, model_engine="gpu"))
        for job_id in job_ids:
            job = db.get(P3Job, job_id)
            job.engine = "gpu"
            if status:
                job.status = status
        db.commit()
    finally:
        db.close()


def test_settings_refuse_gpu(client, staff, p3):
    res = client.put("/planner3d/settings", headers=staff, json={"modelEngine": "gpu", **CAPS})
    assert res.status_code == 422


def test_settings_accept_claude(client, staff, p3):
    res = client.put("/planner3d/settings", headers=staff, json={"modelEngine": "claude", **CAPS})
    assert res.status_code == 200 and res.json()["modelEngine"] == "claude"


def test_a_new_model_job_is_always_claude(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID

    _legacy_gpu(p3, DEFAULT_TENANT_ID)  # a settings row the data step has not reached yet
    job_id = submit_model(client, staff).json()["id"]
    assert _job(p3, job_id).engine == "claude"


def test_the_pull_worker_never_gets_a_model_job(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID

    job_id = submit_model(client, staff).json()["id"]
    _legacy_gpu(p3, DEFAULT_TENANT_ID, [job_id])  # even one still stamped gpu
    assert claim(client, ["model"]).status_code == 204
    assert _job(p3, job_id).status == "queued"


def test_the_pull_worker_still_gets_render_jobs(client, staff, p3):
    render_id = submit_render(client, staff).json()["id"]
    res = claim(client, ["model", "render", "convert"])
    assert res.status_code == 200 and res.json()["jobId"] == render_id


def test_an_old_worker_sending_engine_gpu_still_gets_render_jobs(client, staff, p3):
    render_id = submit_render(client, staff).json()["id"]
    res = claim(client, ["model", "render"], engine="gpu")
    assert res.status_code == 200 and res.json()["jobId"] == render_id


def test_the_claude_worker_claims_a_job_the_data_step_moved(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import ENGINE_CLAUDE, KIND_MODEL
    from modules.planner3d.services import job_service, settings_service

    job_id = submit_model(client, staff).json()["id"]
    _legacy_gpu(p3, DEFAULT_TENANT_ID, [job_id])
    db = p3()
    try:
        assert job_service.claim(db, "ss-claude", [KIND_MODEL], ENGINE_CLAUDE) is None  # stranded before
        settings_service.retire_gpu_engine(db)
        db.commit()
        got = job_service.claim(db, "ss-claude", [KIND_MODEL], ENGINE_CLAUDE)
        assert got is not None and got.jobId == job_id
    finally:
        db.close()


def test_data_step_moves_settings_and_queued_jobs_keeps_history_and_is_idempotent(client, staff, staff_b, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings
    from modules.planner3d.services import settings_service
    from tests.planner3d_helpers import TENANT_B

    queued = submit_model(client, staff).json()["id"]
    done = submit_model(client, staff).json()["id"]
    b_queued = submit_model(client, staff_b).json()["id"]
    render_id = submit_render(client, staff).json()["id"]
    _legacy_gpu(p3, DEFAULT_TENANT_ID, [queued])
    _legacy_gpu(p3, DEFAULT_TENANT_ID, [done], status="succeeded")
    _legacy_gpu(p3, TENANT_B, [b_queued])

    db = p3()
    try:
        assert settings_service.retire_gpu_engine(db) == (2, 2)
        db.commit()
        assert settings_service.retire_gpu_engine(db) == (0, 0)
        db.commit()
        for tenant in (DEFAULT_TENANT_ID, TENANT_B):
            assert db.get(P3Settings, tenant).model_engine == "claude"
    finally:
        db.close()

    assert _job(p3, queued).engine == "claude"
    assert _job(p3, b_queued).engine == "claude"
    assert _job(p3, done).engine == "gpu"  # history row keeps its label
    assert _job(p3, render_id).kind == "render" and _job(p3, render_id).status == "queued"
    # GET settings shows Claude for a tenant that was on the GPU worker
    assert client.get("/planner3d/settings", headers=staff).json()["modelEngine"] == "claude"


def test_gateway_job_has_no_gpu_seconds(client, staff, p3):
    from modules.planner3d.services import gateway_service

    job_id = submit_model(client, staff).json()["id"]
    db = p3()
    try:
        from modules.planner3d.models import P3Job

        out = gateway_service.present(db, db.get(P3Job, job_id))
    finally:
        db.close()
    assert "gpuSeconds" not in out["usage"]


def test_every_pull_route_refuses_a_model_job(client, staff, p3):
    """A pull-token holder naming itself like the in-SS worker still cannot feed a model job."""
    from modules.planner3d.models import ENGINE_CLAUDE, KIND_MODEL
    from modules.planner3d.services import job_service
    from tests.planner3d_helpers import glb_bytes, worker_headers

    job_id = submit_model(client, staff).json()["id"]
    db = p3()
    try:
        assert job_service.claim(db, "ss-claude:x", [KIND_MODEL], ENGINE_CLAUDE).jobId == job_id
    finally:
        db.close()
    h = worker_headers("ss-claude:x")
    base = f"/planner3d/worker/jobs/{job_id}"
    assert client.get(f"{base}/inputs/photo-1.png", headers=h).status_code == 404
    assert client.post(f"{base}/heartbeat", json={"progress": 5}, headers=h).status_code == 404
    assert client.put(f"{base}/outputs/candidate-1.glb", content=glb_bytes("x"), headers=h).status_code == 404
    assert client.post(f"{base}/finish", json={"status": "failed"}, headers=h).status_code == 404
    assert _job(p3, job_id).status == "running"
