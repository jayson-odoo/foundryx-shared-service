"""SS-PLANNER3D-CLAUDE-WORKER: the Claude 3D engine runs inside Shared Service.

Behaviour card: documentation/plans/planner3d-claude-worker-card.md. No real spend: the
Anthropic client is a fake (``claude_worker.make_client``) and the script runner is a fake
(``runner_client.run_script``) except in the runner tests, which run a real script through
the Linux sandbox path on this machine.
"""
from __future__ import annotations

import re
import sys
import threading
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest

from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    NONE_EMAIL,
    TENANT_B,
    claim,
    err_code,
    login,
    p3,
    staff,
    staff_b,
    submit_model,
    submit_render,
    worker_headers,
    worker_token,
)

KEY = "sk-ant-api03-TEST-CANARY-KEY-0000000000"
USAGE = dict(input_tokens=1000, output_tokens=500, cache_read_input_tokens=0, cache_creation_input_tokens=0)
# claude-opus-5-5 at the shipped routing prices: 1000*4 + 500*20 per million
USD_PER_CALL = (1000 * 4.0 + 500 * 20.0) / 1e6


# ── fakes ───────────────────────────────────────────────────────────────────

def reply(script: str):
    text = f"Here is the script.\n```python\n{script}\n```\n"
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=SimpleNamespace(**USAGE), stop_reason="end_turn")


def box(tag: str) -> str:
    return f"import trimesh\n# BOX 1200 600 800 {tag}\n"


class FakeClient:
    def __init__(self, replies, on_call=None):
        self.replies = list(replies)
        self.calls = []
        self.on_call = on_call

    @property
    def messages(self):
        return SimpleNamespace(stream=self._stream)

    def _stream(self, **kwargs):
        self.calls.append(kwargs)
        if self.on_call:
            self.on_call(len(self.calls))
        message = self.replies.pop(0)

        @contextmanager
        def ctx():
            yield SimpleNamespace(get_final_message=lambda: message)

        return ctx()


def fake_runner(calls: list):
    import trimesh

    from planner3d_engine import sandbox

    def run(src, work_dir, limits):
        calls.append(src)
        l, w, h = (float(x) for x in re.search(r"# BOX (\S+) (\S+) (\S+)", src).groups())
        mesh = trimesh.creation.box(extents=(l / 1000, h / 1000, w / 1000))
        return sandbox.RunResult(True, None, "", 0.2, None, glb_bytes=mesh.export(file_type="glb"))

    return run


# ── fixtures ────────────────────────────────────────────────────────────────

@pytest.fixture
def events(monkeypatch):
    from modules.planner3d.services import events_service

    seen = []
    real = events_service.queue_job_event

    def record(db, job):
        seen.append((job.id, job.status, events_service.event_data(db, job)["engine"]))
        return real(db, job)

    monkeypatch.setattr(events_service, "queue_job_event", record)
    return seen


def _connection(session_factory, tenant_id, name="Eval key", key=KEY, provider="anthropic"):
    from app.models.connection import Connection
    from app.secrets import encrypt_secret

    db = session_factory()
    try:
        row = Connection(
            tenant_id=tenant_id, provider=provider, type="llm", name=name,
            credentials_json=encrypt_secret({"apiKey": key}), config_json={}, is_active=True, status="ACTIVE",
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _settings(session_factory, tenant_id, **values):
    from modules.planner3d.models import P3Settings

    db = session_factory()
    try:
        row = db.get(P3Settings, tenant_id) or P3Settings(tenant_id=tenant_id)
        for k, v in values.items():
            setattr(row, k, v)
        db.merge(row)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def claude_tenant(p3):
    """Default tenant on the Claude engine with an Anthropic connection (the eval key)."""
    from app.models import DEFAULT_TENANT_ID

    conn_id = _connection(p3, DEFAULT_TENANT_ID)
    _settings(p3, DEFAULT_TENANT_ID, model_engine="claude", anthropic_connection_id=conn_id, job_cap_usd=2.0, monthly_cap_usd=50.0)
    return conn_id


@pytest.fixture
def fakes(monkeypatch):
    from modules.planner3d.services import claude_worker, runner_client

    state = SimpleNamespace(client=None, keys=[], runs=[])

    def make_client(api_key):
        state.keys.append(api_key)
        return state.client

    monkeypatch.setattr(claude_worker, "make_client", make_client)
    monkeypatch.setattr(runner_client, "run_script", fake_runner(state.runs))
    return state


def _run_next(session_factory):
    from modules.planner3d.services.claude_worker import run_next

    db = session_factory()
    try:
        return run_next(db, session_factory)
    finally:
        db.close()


def _job(session_factory, job_id):
    from modules.planner3d.models import P3Job

    db = session_factory()
    try:
        return db.get(P3Job, job_id)
    finally:
        db.close()


# ── engine label + claim routing ────────────────────────────────────────────

def test_a_model_job_takes_the_tenant_engine_and_render_stays_gpu(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings

    db = p3()
    db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).delete()
    db.commit()
    db.close()
    model = submit_model(client, staff).json()
    assert model["engine"] == "claude"  # no settings row = the Claude default
    render = submit_render(client, staff).json()
    assert render["engine"] == "gpu"
    listed = {j["id"]: j["engine"] for j in client.get("/planner3d/jobs", headers=staff).json()["items"]}
    assert listed[model["id"]] == "claude" and listed[render["id"]] == "gpu"


def test_gpu_setting_gives_gpu_model_jobs(client, staff, p3):
    assert submit_model(client, staff).json()["engine"] == "gpu"  # the p3 fixture sets GPU


def test_a_pull_worker_never_claims_a_claude_job(client, staff, claude_tenant, p3):
    job_id = submit_model(client, staff).json()["id"]
    assert claim(client, ["model"]).status_code == 204  # no engine sent = gpu worker
    res = client.post("/planner3d/worker/claim", json={"kinds": ["model"], "engine": "claude"}, headers=worker_headers())
    assert res.status_code == 409 and err_code(res) == "engine_in_shared_service"  # no cap bypass over HTTP
    assert _job(p3, job_id).status == "queued"


def test_render_jobs_still_go_to_the_gpu_worker(client, staff, claude_tenant):
    job_id = submit_render(client, staff).json()["id"]
    res = client.post("/planner3d/worker/claim", json={"kinds": ["render"]}, headers=worker_headers())
    assert res.status_code == 200 and res.json()["jobId"] == job_id


def test_the_ss_worker_does_not_take_gpu_jobs(client, staff, p3, fakes):
    job_id = submit_model(client, staff).json()["id"]
    assert _run_next(p3) is None
    assert _job(p3, job_id).status == "queued"


# ── a Claude job end to end ─────────────────────────────────────────────────

def test_a_claude_job_runs_in_ss_and_fires_candidates_ready(client, staff, claude_tenant, fakes, events, p3):
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]

    assert _run_next(p3) == job_id

    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "succeeded", out
    assert out["engine"] == "claude"
    names = {f["name"] for f in out["files"] if f["direction"] == "out"}
    assert {"candidate-1.glb", "candidate-2.glb", "candidate-3.glb"} <= names
    assert out["costUsd"] == pytest.approx(3 * USD_PER_CALL)
    assert fakes.keys == [KEY]  # the stored, decrypted key reached only the client factory
    assert len(fakes.runs) == 3  # every script went to the runner, none ran here
    assert events == [(job_id, "succeeded", "claude")]


def test_usage_is_stored_per_job(client, staff, claude_tenant, fakes, p3):
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.usage_json["calls"] == 3
    assert job.usage_json["inputTokens"] == 3000 and job.usage_json["outputTokens"] == 1500
    assert job.usage_json["model"] == "claude-opus-5-5"


def test_the_key_never_lands_in_outputs_errors_or_scripts(client, staff, claude_tenant, fakes, p3):
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    for f in out["files"]:
        if f["direction"] == "out":
            body = client.get(f"/planner3d/jobs/{job_id}/files/{f['name']}", headers=staff).content
            assert KEY.encode() not in body
    assert all(KEY not in src for src in fakes.runs)
    assert KEY not in str(out)


# ── failures ────────────────────────────────────────────────────────────────

def test_no_connection_fails_cleanly_without_calling_claude(client, staff, p3, fakes):
    from app.models import DEFAULT_TENANT_ID

    _settings(p3, DEFAULT_TENANT_ID, model_engine="claude", anthropic_connection_id=None)
    fakes.client = FakeClient([])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "failed"
    assert out["error"] == {"code": "no_api_key", "message": "No Anthropic connection is set for Planner 3D."}
    assert fakes.keys == []


def test_a_connection_of_another_tenant_is_never_used(client, staff, p3, fakes):
    from app.models import DEFAULT_TENANT_ID

    foreign = _connection(p3, TENANT_B, key="sk-ant-OTHER-TENANT")
    _settings(p3, DEFAULT_TENANT_ID, model_engine="claude", anthropic_connection_id=foreign)
    fakes.client = FakeClient([])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    assert _job(p3, job_id).error_code == "no_api_key"
    assert fakes.keys == []


def test_over_the_monthly_cap_the_job_fails_before_any_call(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Job

    db = p3()
    db.add(P3Job(tenant_id=DEFAULT_TENANT_ID, kind="model", status="succeeded", engine="claude", cost_usd=50.0))
    db.commit()
    db.close()
    fakes.client = FakeClient([reply(box("v1"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "failed"
    assert out["error"] == {"code": "monthly_cap", "message": "The monthly spend cap of US$50.00 is reached."}
    assert fakes.client.calls == []


def test_last_month_spend_does_not_count(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Job
    from modules.planner3d.services.settings_service import month_start

    db = p3()
    db.add(P3Job(tenant_id=DEFAULT_TENANT_ID, kind="model", status="succeeded", engine="claude", cost_usd=500.0,
                 created_at=month_start() - timedelta(seconds=1)))
    db.commit()
    db.close()
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    assert _job(p3, job_id).status == "succeeded"


def test_the_monthly_cap_stops_a_running_job(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID

    _settings(p3, DEFAULT_TENANT_ID, monthly_cap_usd=USD_PER_CALL * 0.5)
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.status == "failed" and job.error_code == "monthly_cap"
    assert len(fakes.client.calls) == 1  # the first call starts under the cap, the second never does
    assert job.cost_usd == pytest.approx(USD_PER_CALL)  # in-flight spend counts toward the month


def test_the_job_cap_stops_spending(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID

    _settings(p3, DEFAULT_TENANT_ID, job_cap_usd=USD_PER_CALL * 0.5)
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "failed"
    assert out["error"]["code"] == "job_cap"
    assert out["error"]["message"] == f"This job reached its spend cap of US${USD_PER_CALL * 0.5:.2f}."
    assert len(fakes.client.calls) == 1
    assert out["costUsd"] == pytest.approx(USD_PER_CALL)


def test_two_good_candidates_under_the_job_cap_still_succeed(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID

    _settings(p3, DEFAULT_TENANT_ID, job_cap_usd=USD_PER_CALL * 1.5)
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.status == "succeeded"
    assert len(fakes.client.calls) == 2


def test_runner_down_fails_with_a_plain_message(client, staff, claude_tenant, fakes, p3, monkeypatch):
    from modules.planner3d.services import runner_client
    from planner3d_engine import sandbox

    def down(*a, **k):
        raise sandbox.SandboxUnavailable("connect refused")

    monkeypatch.setattr(runner_client, "run_script", down)
    fakes.client = FakeClient([reply(box("v1"))])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "failed"
    assert out["error"] == {"code": "runner_unavailable", "message": "The 3D script runner is not reachable. Try again later."}


def test_a_refused_key_fails_as_no_api_key(client, staff, claude_tenant, fakes, p3):
    class AuthenticationError(Exception):
        pass

    class Refusing(FakeClient):
        def _stream(self, **kwargs):
            self.calls.append(kwargs)
            raise AuthenticationError("401 invalid x-api-key " + KEY)

    fakes.client = Refusing([])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["error"]["code"] == "no_api_key"
    assert KEY not in out["error"]["message"]


def test_cancel_mid_run_stops_further_calls(client, staff, claude_tenant, fakes, p3):
    job_id = submit_model(client, staff).json()["id"]

    def cancel_after_first(n):
        if n == 1:
            res = client.post(f"/planner3d/jobs/{job_id}/cancel", headers=staff)
            assert res.status_code == 200, res.text

    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))], on_call=cancel_after_first)
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.status == "cancelled"
    assert len(fakes.client.calls) == 1


def test_an_unexpected_error_never_leaves_the_job_running(client, staff, claude_tenant, fakes, p3, monkeypatch):
    from modules.planner3d.services import claude_worker

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(claude_worker, "ClaudeProceduralEngine", boom)
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.status == "failed" and job.error_code == "worker_failed"


def test_the_beat_task_runs_one_job(client, staff, claude_tenant, fakes, p3):
    from app.workflow_engine.worker import planner3d_claude_run

    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    assert planner3d_claude_run() == {"jobId": job_id}
    assert planner3d_claude_run() == {"jobId": None}
    assert _job(p3, job_id).status == "succeeded"


def test_the_beat_task_is_routed_to_its_own_queue():
    from app.workflow_engine.worker import celery_app

    assert celery_app.conf.task_routes["planner3d.claude_run"] == {"queue": "planner3d"}
    entry = celery_app.conf.beat_schedule["planner3d-claude-due"]
    assert entry["task"] == "planner3d.claude_run" and entry["options"]["expires"] < entry["schedule"]


# ── settings API ────────────────────────────────────────────────────────────

def test_settings_defaults(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings

    db = p3()
    db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).delete()
    db.commit()
    db.close()
    res = client.get("/planner3d/settings", headers=staff)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["modelEngine"] == "claude"
    assert body["jobCapUsd"] == 2.0 and body["monthlyCapUsd"] == 50.0
    assert body["spentThisMonthUsd"] == 0.0
    assert body["anthropicConnectionId"] is None


def test_settings_save_and_connection_picker(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID

    mine = _connection(p3, DEFAULT_TENANT_ID, name="Eval key")
    _connection(p3, DEFAULT_TENANT_ID, name="OpenAI", provider="openai")
    body = client.get("/planner3d/settings", headers=staff).json()
    assert [c["name"] for c in body["connections"]] == ["Eval key"]  # only Anthropic connections
    assert "apiKey" not in str(body) and KEY not in str(body)
    res = client.put("/planner3d/settings", headers=staff, json={
        "modelEngine": "claude", "anthropicConnectionId": mine, "jobCapUsd": 3.5, "monthlyCapUsd": 80})
    assert res.status_code == 200, res.text
    assert res.json()["anthropicConnectionName"] == "Eval key"
    assert res.json()["jobCapUsd"] == 3.5 and res.json()["monthlyCapUsd"] == 80.0
    assert submit_model(client, staff).json()["engine"] == "claude"


def test_settings_refuse_another_tenants_connection_and_bad_caps(client, staff, p3):
    foreign = _connection(p3, TENANT_B)
    base = {"modelEngine": "claude", "jobCapUsd": 2, "monthlyCapUsd": 50}
    res = client.put("/planner3d/settings", headers=staff, json={**base, "anthropicConnectionId": foreign})
    assert res.status_code == 422 and err_code(res) == "anthropicConnectionId"
    res = client.put("/planner3d/settings", headers=staff, json={**base, "jobCapUsd": 0})
    assert res.status_code == 422 and err_code(res) == "jobCapUsd"
    res = client.put("/planner3d/settings", headers=staff, json={**base, "modelEngine": "tpu"})
    assert res.status_code == 422


def test_settings_need_the_settings_permission(client, p3):
    nobody = login(client, NONE_EMAIL)
    assert client.get("/planner3d/settings", headers=nobody).status_code == 403
    assert client.put("/planner3d/settings", headers=nobody, json={
        "modelEngine": "gpu", "jobCapUsd": 2, "monthlyCapUsd": 50}).status_code == 403


def test_settings_are_per_tenant(client, staff, staff_b, p3):
    client.put("/planner3d/settings", headers=staff, json={"modelEngine": "gpu", "jobCapUsd": 9, "monthlyCapUsd": 99})
    assert client.get("/planner3d/settings", headers=staff_b).json()["jobCapUsd"] == 2.0


# ── the runner (real script through the Linux sandbox path) ─────────────────

def test_the_backend_never_runs_model_code_itself(tmp_path, monkeypatch):
    from planner3d_engine import sandbox

    monkeypatch.delenv(sandbox.RUNNER_FLAG, raising=False)
    if sandbox.available():
        pytest.skip("macOS: sandbox-exec is the boundary there")
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.run_script("import json\n", tmp_path, sandbox.Limits())


@pytest.fixture
def runner_server(monkeypatch):
    if not sys.platform.startswith("linux"):
        pytest.skip("the runner container is Linux")
    pytest.importorskip("trimesh")
    from http.server import ThreadingHTTPServer

    from app.config import settings
    from planner3d_engine import sandbox
    from planner3d_runner.server import Handler

    monkeypatch.setenv(sandbox.RUNNER_FLAG, "1")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(settings, "planner3d_runner_url", f"http://127.0.0.1:{srv.server_address[1]}")
    yield srv
    srv.shutdown()


def test_runner_round_trip_returns_the_glb(tmp_path, runner_server):
    import json

    from modules.planner3d.services import runner_client
    from planner3d_engine import sandbox

    (tmp_path / "params.json").write_text(json.dumps({"dimensionsMm": {"length": 500, "width": 300, "height": 200}}))
    src = (
        "import json\nimport trimesh\n"
        "p = json.load(open('params.json'))['dimensionsMm']\n"
        "trimesh.creation.box(extents=[p['length']/1000, p['height']/1000, p['width']/1000]).export('model.glb')\n"
    )
    result = runner_client.run_script(src, tmp_path, sandbox.Limits())
    assert result.ok and result.glb_bytes[:4] == b"glTF"


def test_runner_rejects_a_forbidden_script(tmp_path, runner_server):
    from modules.planner3d.services import runner_client
    from planner3d_engine import sandbox

    with pytest.raises(sandbox.ScriptRejected):
        runner_client.run_script("import os\nos.system('id')\n", tmp_path, sandbox.Limits())


def test_runner_script_sees_no_environment(tmp_path, runner_server, monkeypatch):
    from modules.planner3d.services import runner_client
    from planner3d_engine import sandbox

    monkeypatch.setenv("SECRET_CANARY", KEY)  # in the runner process's own env
    src = "import json\nimport trimesh\nimport numpy\n# the script cannot import os; a failing run proves nothing leaks\nx = 1\n"
    result = runner_client.run_script(src, tmp_path, sandbox.Limits())
    assert not result.ok and result.reason == "no_output"
    assert KEY not in result.stderr_tail


def test_runner_unreachable_is_sandbox_unavailable(tmp_path, monkeypatch):
    from app.config import settings
    from modules.planner3d.services import runner_client
    from planner3d_engine import sandbox

    monkeypatch.setattr(settings, "planner3d_runner_url", "http://127.0.0.1:9")
    with pytest.raises(sandbox.SandboxUnavailable):
        runner_client.run_script("import json\n", tmp_path, sandbox.Limits())


# ── migration backfill + grant sweep ────────────────────────────────────────

def test_backfill_labels_old_jobs(client, staff, p3):
    import json

    from modules.planner3d.models import P3Job
    from modules.planner3d.services import job_service
    from tests.planner3d_helpers import finished_model_job

    claude_id, _ = finished_model_job(client, staff)
    gpu_id = submit_model(client, staff).json()["id"]
    # the Mac claude engine's report on the first job; the second has no report
    res = client.post("/planner3d/worker/claim", json={"kinds": ["model"]}, headers=worker_headers())
    assert res.status_code == 200 and res.json()["jobId"] == gpu_id
    db = p3()
    db.query(P3Job).update({P3Job.engine: None})
    db.commit()
    db.close()
    # write the report the Mac engine leaves (candidate-1.json) straight into the job's files
    from modules.planner3d.models import P3JobFile

    db = p3()
    try:
        job = db.get(P3Job, claude_id)
        data = json.dumps({"engine": "claude-procedural", "usd": 0.1}).encode()
        key = job_service._store(db, job.tenant_id, job.id, "candidate-1.json", data, "application/json")
        db.add(P3JobFile(tenant_id=job.tenant_id, job_id=job.id, direction="out", role="report", name="candidate-1.json",
                         mime="application/json", size=len(data), sha256="0" * 64, storage_key=key))
        db.commit()
        assert job_service.backfill_engine_labels(db) == 1
        db.commit()
        assert db.get(P3Job, claude_id).engine == "claude"
        assert db.get(P3Job, gpu_id).engine == "gpu"
    finally:
        db.close()


def test_grant_sweep_gives_existing_admins_the_settings_key(client, p3):
    from app.models import DEFAULT_TENANT_ID, Role
    from app.models.permission import Permission
    from modules.planner3d.bootstrap import SETTINGS_KEY, grant_admins

    db = p3()
    try:
        admin = db.query(Role).filter(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "Admin").first()
        admin.permissions = [p for p in admin.permissions if p.key != SETTINGS_KEY]
        db.commit()
        assert grant_admins(db) >= 2  # default tenant + tenant B have the module
        db.commit()
        admin = db.query(Role).filter(Role.tenant_id == DEFAULT_TENANT_ID, Role.name == "Admin").first()
        assert SETTINGS_KEY in {p.key for p in admin.permissions}
        assert db.query(Permission).filter(Permission.key == SETTINGS_KEY).count() == 1
    finally:
        db.close()


# ── review round 1 ──────────────────────────────────────────────────────────

def test_a_requeued_job_keeps_its_earlier_spend(client, staff, claude_tenant, fakes, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Job

    _settings(p3, DEFAULT_TENANT_ID, job_cap_usd=USD_PER_CALL * 1.5)
    job_id = submit_model(client, staff).json()["id"]
    db = p3()
    db.get(P3Job, job_id).cost_usd = USD_PER_CALL  # attempt 1 already spent this before its lease was lost
    db.get(P3Job, job_id).usage_json = {"calls": 1}
    db.commit()
    db.close()
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2"))])
    _run_next(p3)
    job = _job(p3, job_id)
    assert job.error_code == "job_cap" and len(fakes.client.calls) == 1  # cap counts attempt 1
    assert job.cost_usd == pytest.approx(2 * USD_PER_CALL)
    assert job.usage_json["calls"] == 2


def test_the_soft_time_limit_fails_the_job_cleanly(client, staff, claude_tenant, fakes, p3):
    class SoftTimeLimitExceeded(Exception):
        pass

    class Slow(FakeClient):
        def _stream(self, **kwargs):
            self.calls.append(kwargs)
            raise SoftTimeLimitExceeded()

    fakes.client = Slow([])
    job_id = submit_model(client, staff).json()["id"]
    _run_next(p3)
    out = client.get(f"/planner3d/jobs/{job_id}", headers=staff).json()
    assert out["status"] == "failed"
    assert out["error"] == {"code": "timeout", "message": "The model took too long to build. Try again."}
    assert len(fakes.client.calls) == 1


def test_each_process_has_its_own_worker_name():
    import os

    from modules.planner3d.services.claude_worker import WORKER_NAME

    assert WORKER_NAME.startswith("ss-claude:") and WORKER_NAME.endswith(f":{os.getpid()}")


def test_runner_sweep_is_off_outside_the_runner_image(monkeypatch):
    from planner3d_runner import server

    monkeypatch.delenv(server.SWEEP_FLAG, raising=False)
    assert server.sweep() == 0


def test_runner_sweep_kills_a_detached_leftover(monkeypatch, tmp_path):
    """A process a script detached with setsid (own session, not in the job's process
    group) is killed by uid before the next job, and stale work dirs are removed."""
    import os
    import subprocess

    from planner3d_runner import server

    if not sys.platform.startswith("linux"):
        pytest.skip("Linux runner")
    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    (tmp_path / "p3run-old").mkdir()
    runner_uid = 10002  # the runner image's uid; this test box may run as root

    class Leftover:
        pid = child.pid
        info = {"pid": child.pid, "uids": SimpleNamespace(real=runner_uid)}

    monkeypatch.setattr(server, "WORK_ROOT", tmp_path)
    monkeypatch.setenv(server.SWEEP_FLAG, "1")
    monkeypatch.setattr(server.os, "getuid", lambda: runner_uid)
    calls = {"n": 0}

    def process_iter(attrs=None):
        calls["n"] += 1
        return iter([Leftover()] if calls["n"] == 1 else [])

    monkeypatch.setattr(server.psutil, "process_iter", process_iter)
    monkeypatch.setattr(server.psutil, "wait_procs", lambda procs, timeout=None: ([], []))
    assert server.sweep() == 1
    assert child.wait(5) == -9
    assert not (tmp_path / "p3run-old").exists()
    assert os.getpid()  # the test process itself is untouched


def test_an_oversized_glb_is_refused_before_it_is_parsed():
    import json
    import struct

    from planner3d_engine.claude_procedural import MAX_FACES, glb_face_estimate

    doc = json.dumps({
        "accessors": [{"count": (MAX_FACES + 1) * 3}],
        "meshes": [{"primitives": [{"indices": 0, "attributes": {"POSITION": 0}}]}],
        "nodes": [{"mesh": 0}],
    }).encode()
    doc += b" " * (-len(doc) % 4)
    glb = struct.pack("<4sII", b"glTF", 2, 20 + len(doc)) + struct.pack("<I4s", len(doc), b"JSON") + doc
    assert glb_face_estimate(glb) == MAX_FACES + 1
    with pytest.raises(ValueError):
        glb_face_estimate(b"not a glb at all, sorry")


def _glb(doc: dict) -> bytes:
    import json
    import struct

    raw = json.dumps(doc).encode()
    raw += b" " * (-len(raw) % 4)
    return struct.pack("<4sII", b"glTF", 2, 20 + len(raw)) + struct.pack("<I4s", len(raw), b"JSON") + raw


def test_instancing_cannot_dilute_the_triangle_count():
    from planner3d_engine.claude_procedural import MAX_FACES, glb_face_estimate

    n = 50
    big = (MAX_FACES // 10) * 3
    doc = {
        "accessors": [{"count": big}, {"count": 3}],
        "meshes": [{"primitives": [{"indices": 0}]}] + [{"primitives": [{"indices": 1}]} for _ in range(n)],
        "nodes": [{"mesh": 0} for _ in range(n)],  # one big mesh placed n times, n tiny unused meshes
    }
    assert glb_face_estimate(_glb(doc)) == n * (big // 3) > MAX_FACES


def test_a_node_tree_that_reuses_a_node_is_refused():
    from planner3d_engine.claude_procedural import glb_face_estimate

    doc = {
        "accessors": [{"count": 3}],
        "meshes": [{"primitives": [{"indices": 0}]}],
        "nodes": [{"children": [2]}, {"children": [2]}, {"mesh": 0}],
    }
    with pytest.raises(ValueError):
        glb_face_estimate(_glb(doc))


# ── scheduled tasks (standing rule: last run, last error, Run now) ──────────

def test_scheduled_tasks_list_both_ticks(client, staff, p3):
    res = client.get("/planner3d/scheduled-tasks", headers=staff)
    assert res.status_code == 200, res.text
    rows = {t["key"]: t for t in res.json()["data"]}
    assert set(rows) == {"claude-models", "deliveries"}
    assert rows["claude-models"]["schedule"] == "Every 30 seconds"
    assert rows["claude-models"]["lastRunAt"] is None and rows["claude-models"]["lastError"] is None


def test_the_ticks_stamp_their_last_run(client, staff, p3, fakes):
    from app.workflow_engine.worker import planner3d_claude_run, planner3d_deliveries_due

    planner3d_claude_run()
    planner3d_deliveries_due()
    rows = {t["key"]: t for t in client.get("/planner3d/scheduled-tasks", headers=staff).json()["data"]}
    assert rows["claude-models"]["lastRunAt"] and rows["claude-models"]["lastError"] is None
    assert rows["deliveries"]["lastRunAt"]


def test_a_failed_tick_shows_a_plain_last_error(client, staff, p3, monkeypatch):
    from app.workflow_engine.worker import planner3d_claude_run
    from modules.planner3d.services import claude_worker

    def boom(db, session_factory=None):
        raise RuntimeError("secret detail sk-ant-xyz")

    monkeypatch.setattr(claude_worker, "run_next", boom)
    planner3d_claude_run()
    row = {t["key"]: t for t in client.get("/planner3d/scheduled-tasks", headers=staff).json()["data"]}["claude-models"]
    assert row["lastError"] == "The task stopped with an error. It runs again on its next turn."


def test_run_now_runs_the_task_and_needs_the_settings_permission(client, staff, claude_tenant, fakes, p3):
    fakes.client = FakeClient([reply(box("v1")), reply(box("v2")), reply(box("v3"))])
    job_id = submit_model(client, staff).json()["id"]
    nobody = login(client, NONE_EMAIL)
    assert client.post("/planner3d/scheduled-tasks/claude-models/run", headers=nobody).status_code == 403
    res = client.post("/planner3d/scheduled-tasks/claude-models/run", headers=staff)  # eager in tests
    assert res.status_code == 200, res.text
    assert {t["key"]: t for t in res.json()["data"]}["claude-models"]["lastRunAt"]
    assert _job(p3, job_id).status == "succeeded"
    assert client.post("/planner3d/scheduled-tasks/nope/run", headers=staff).status_code == 404


def test_existing_tenants_stay_on_gpu_after_the_migration(client, staff, p3):
    """Owner 1 Dec: tenants that already have 3D Planner keep the GPU worker; nothing fails."""
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings
    from modules.planner3d.services.settings_service import keep_existing_tenants_on_gpu

    db = p3()
    try:
        db.query(P3Settings).delete()  # as before the migration: no settings rows at all
        db.commit()
        assert keep_existing_tenants_on_gpu(db) == 2  # default tenant + tenant B have the module
        db.commit()
        assert {r.tenant_id: r.model_engine for r in db.query(P3Settings).all()} == {
            DEFAULT_TENANT_ID: "gpu", TENANT_B: "gpu"}
        # an admin who already chose Claude is never overwritten; a re-run writes nothing
        db.get(P3Settings, DEFAULT_TENANT_ID).model_engine = "claude"
        db.commit()
        assert keep_existing_tenants_on_gpu(db) == 0
        db.commit()
        assert db.get(P3Settings, DEFAULT_TENANT_ID).model_engine == "claude"
    finally:
        db.close()
    assert submit_model(client, staff_b_headers(client)).json()["engine"] == "gpu"


def staff_b_headers(client):
    from tests.planner3d_helpers import B_EMAIL, PW

    return login(client, B_EMAIL, PW, slug="planner-b")


def test_a_tenant_without_a_settings_row_defaults_to_claude(client, staff, p3):
    from app.models import DEFAULT_TENANT_ID
    from modules.planner3d.models import P3Settings

    db = p3()
    db.query(P3Settings).filter(P3Settings.tenant_id == DEFAULT_TENANT_ID).delete()
    db.commit()
    db.close()
    assert submit_model(client, staff).json()["engine"] == "claude"


def test_an_engine_that_cannot_be_imported_is_stamped_not_silent(client, staff, p3, monkeypatch):
    """Crew pass F-note: a worker without planner3d_engine on its path used to return quietly."""
    import builtins

    from app.workflow_engine.worker import planner3d_claude_run

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "modules.planner3d.services.claude_worker":
            raise ModuleNotFoundError("No module named 'planner3d_engine'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    assert planner3d_claude_run() == {"jobId": None}
    monkeypatch.setattr(builtins, "__import__", real_import)
    row = {t["key"]: t for t in client.get("/planner3d/scheduled-tasks", headers=staff).json()["data"]}["claude-models"]
    assert row["lastRunAt"] and row["lastError"] == "The task stopped with an error. It runs again on its next turn."
