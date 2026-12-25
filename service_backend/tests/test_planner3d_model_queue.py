"""MODEL-QUEUE-SS: the gateway says how long to wait and when a job really started.

UAC: documentation/plans/planner3d-queue/model-queue-acceptance-criteria.md (AC ids in the names).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    OTHER_WORKER,
    age_job,
    claim,
    finish,
    p3,
    staff,
    staff_b,
    submit_render,
    worker_token,
)
from tests.test_planner3d_gateway import BASE, bearer, create, key, key_b, run_worker, upload  # noqa: F401

OLD_FIELDS = {
    "id", "kind", "status", "engine", "createdAt", "startedAt", "finishedAt", "progress", "input",
    "result", "error", "sourceJobId", "approvedCandidate", "usage",
}


@pytest.fixture
def cap(monkeypatch):
    from app.config import settings

    return lambda n: monkeypatch.setattr(settings, "planner3d_max_queued_jobs", n)


def _job(client, key, job_id):
    res = client.get(f"{BASE}/jobs/{job_id}", headers=bearer(key))
    assert res.status_code == 200, res.text
    return res.json()


def _submit(client, key, n, upl=None):
    """``n`` accepted jobs, oldest first."""
    upl = upl or upload(client, key).json()["id"]
    out = []
    for i in range(n):
        res = create(client, key, [upl], idem=f"job-{i}")
        assert res.status_code == 202, res.text
        out.append(res.json()["id"])
    return out


def _past_model_job(p3, tenant_id, seconds, status="succeeded"):
    from modules.planner3d.models import P3Job

    db = p3()
    try:
        end = datetime.now(timezone.utc) - timedelta(hours=1)
        db.add(P3Job(tenant_id=tenant_id, kind="model", engine="claude", status=status,
                     started_at=end - timedelta(seconds=seconds), finished_at=end))
        db.commit()
    finally:
        db.close()


# ── 429 queue_full ──────────────────────────────────────────────────────────

def test_ac01_ac02_queue_full_says_how_long_and_which_place(client, key, cap):
    cap(2)
    upl = upload(client, key).json()["id"]
    _submit(client, key, 2, upl)
    res = create(client, key, [upl], idem="over")
    assert res.status_code == 429
    assert res.json() == {"error": {
        "code": "queue_full",
        "message": "Too many jobs are already waiting. Try again later.",
        "details": {"queued": 2, "queuePosition": 3},
    }}
    assert res.headers["Retry-After"] == "1800"  # no finished job yet: 2 x the 15 minute default


@pytest.mark.parametrize("seconds, expected", [(200, "400"), (5, "30"), (3000, "1800")])
def test_ac03_retry_after_follows_recent_job_time_within_bounds(client, key, p3, cap, seconds, expected):
    from app.models import DEFAULT_TENANT_ID
    from tests.planner3d_helpers import TENANT_B

    cap(2)
    _past_model_job(p3, DEFAULT_TENANT_ID, seconds)
    _past_model_job(p3, DEFAULT_TENANT_ID, 1, status="failed")  # a quick failure is not a typical job
    _past_model_job(p3, TENANT_B, 900)  # another tenant's jobs say nothing about this one
    upl = upload(client, key).json()["id"]
    _submit(client, key, 2, upl)
    assert create(client, key, [upl], idem="over").headers["Retry-After"] == expected


def test_ac02_the_count_is_this_tenants_and_the_place_is_the_real_one(client, key, key_b, cap):
    cap(1)
    _submit(client, key_b, 1)
    upl = upload(client, key).json()["id"]
    _submit(client, key, 1, upl)
    details = create(client, key, [upl], idem="over").json()["error"]["details"]
    assert details == {"queued": 1, "queuePosition": 3}


def test_ac08_a_refused_submit_is_accepted_later_with_the_same_key(client, key, cap):
    cap(1)
    upl = upload(client, key).json()["id"]
    first = _submit(client, key, 1, upl)[0]
    assert create(client, key, [upl], idem="waits").status_code == 429
    assert claim(client, ["model"]).json()["jobId"] == first
    res = create(client, key, [upl], idem="waits")
    assert res.status_code == 202 and res.json()["queuePosition"] == 1


# ── GET /jobs/{id} ──────────────────────────────────────────────────────────

def test_ac04_place_counts_down_as_the_worker_takes_jobs(client, key):
    jobs = _submit(client, key, 3)
    assert [_job(client, key, j)["queuePosition"] for j in jobs] == [1, 2, 3]
    assert claim(client, ["model"]).json()["jobId"] == jobs[0]
    assert [_job(client, key, j)["queuePosition"] for j in jobs] == [None, 1, 2]


def test_ac04_place_follows_the_claim_order(client, key, key_b, staff, p3):
    """Every tenant's model jobs share one line; render jobs run on another worker."""
    same = datetime.now(timezone.utc) - timedelta(minutes=5)
    submit_render(client, staff)
    ids = _submit(client, key, 2)
    other = _submit(client, key_b, 1)[0]
    for job_id in (*ids, other):
        age_job(p3, job_id, created_at=same)  # same instant: the id decides, as in the claim
    owner = {ids[0]: key, ids[1]: key, other: key_b}
    place = {j: _job(client, k, j)["queuePosition"] for j, k in owner.items()}
    taken = [claim(client, ["model"], name=f"w{i}").json()["jobId"] for i in range(3)]
    assert sorted(place, key=place.get) == taken and sorted(place.values()) == [1, 2, 3]


def test_ac05_ac06_state_and_started_at_through_a_run(client, key):
    job_id = _submit(client, key, 1)[0]
    job = _job(client, key, job_id)
    assert (job["state"], job["status"], job["startedAt"]) == ("queued", "queued", None)
    before = datetime.now(timezone.utc)
    assert claim(client, ["model"]).status_code == 200
    job = _job(client, key, job_id)
    assert (job["state"], job["status"], job["queuePosition"]) == ("started", "running", None)
    started = datetime.fromisoformat(job["startedAt"].replace("Z", "+00:00"))
    assert before <= started <= datetime.now(timezone.utc)


def test_ac05_done_and_old_fields_unchanged(client, key):
    job_id = _submit(client, key, 1)[0]
    assert run_worker(client, job_id).status_code == 200
    job = _job(client, key, job_id)
    assert (job["state"], job["status"], job["queuePosition"]) == ("done", "succeeded", None)
    assert set(job) == OLD_FIELDS | {"state", "queuePosition"}


def test_ac05_cancelled_is_failed_with_its_reason(client, key, staff):
    job_id = _submit(client, key, 1)[0]
    assert client.post(f"/planner3d/jobs/{job_id}/cancel", headers=staff).status_code == 200
    job = _job(client, key, job_id)
    assert (job["state"], job["status"], job["error"]["code"]) == ("failed", "cancelled", "cancelled")


# ── lost workers and failed jobs ────────────────────────────────────────────

def test_ac06_ac07_a_dead_workers_job_waits_again(client, key, p3):
    lost, newer = _submit(client, key, 2)
    assert claim(client, ["model"]).json()["jobId"] == lost
    age_job(p3, lost, heartbeat_minutes_ago=11)
    # any worker's next poll notices it; this one takes render jobs, so the model job stays waiting
    assert claim(client, ["render"], name=OTHER_WORKER).status_code == 204
    job = _job(client, key, lost)
    assert (job["state"], job["startedAt"], job["queuePosition"]) == ("queued", None, 1)
    assert _job(client, key, newer)["queuePosition"] == 2
    assert claim(client, ["model"], name=OTHER_WORKER).json()["jobId"] == lost
    assert _job(client, key, lost)["startedAt"] is not None


def test_ac07_the_third_lost_worker_fails_the_job(client, key, p3):
    job_id = _submit(client, key, 1)[0]
    claim(client, ["model"])
    age_job(p3, job_id, heartbeat_minutes_ago=11, attempts=2)
    assert claim(client, ["model"], name=OTHER_WORKER).status_code == 204
    job = _job(client, key, job_id)
    assert (job["state"], job["error"]["code"]) == ("failed", "worker_lost")


def test_ac09_an_engine_failure_is_final_and_a_new_key_submits_again(client, key):
    upl = upload(client, key).json()["id"]
    job_id = _submit(client, key, 1, upl)[0]
    claim(client, ["model"])
    finish(client, job_id, status="failed", error={"code": "generation_failed", "message": "No usable model was produced."})
    job = _job(client, key, job_id)
    assert (job["state"], job["error"]["code"]) == ("failed", "generation_failed")
    assert claim(client, ["model"]).status_code == 204  # SS does not run it again
    same = create(client, key, [upl], idem="job-0")
    assert same.status_code == 200 and same.json()["id"] == job_id  # the old key names the old job
    again = create(client, key, [upl], idem="job-0-again")
    assert again.status_code == 202 and again.json()["id"] != job_id
