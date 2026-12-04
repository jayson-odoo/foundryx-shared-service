"""SS-JOBS-SEARCH-PROGRESS - the Jobs list search runs on the server and
matches what the screen shows (type label + status), and a job's progress
never reads more done than its total.
"""
from __future__ import annotations

import uuid

from app.models import DEFAULT_TENANT_ID
from app.models.background_job import JOB_RUNNING, BackgroundJob
from modules.autocount.sync import run_autocount_sync
from tests.connector_support import seed_user_with_perms
from tests.test_autocount_pipeline import (  # noqa: F401 - pytest fixtures
    _company,
    _grn,
    _queue,
    _run_sync,
    db,
    transports,
)

PERMS = [
    "autocount.sync.read",
    "meetings.settings.manage",
    "integrations.migrate_storage",
]


def _headers(client, session_factory):
    from app.module_loader import boot_module_hooks

    boot_module_hooks()
    email = f"jobs-search-{uuid.uuid4().hex[:8]}@example.com"
    seed_user_with_perms(session_factory, email, PERMS)
    res = client.post("/auth/login", json={"email": email, "password": "Passw0rd!x"})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _seed(session_factory, job_type, status="done"):
    s = session_factory()
    try:
        job = BackgroundJob(tenant_id=DEFAULT_TENANT_ID, type=job_type, status=status)
        s.add(job)
        s.commit()
        return job.id
    finally:
        s.close()


def _list(client, headers, **params):
    res = client.get("/jobs", params=params, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()


def test_search_matches_the_type_label_on_the_server(client, session_factory):
    headers = _headers(client, session_factory)
    ac = _seed(session_factory, "autocount_sync")
    cal = _seed(session_factory, "meetings.calendar_sync")

    body = _list(client, headers, search="calendar sync")
    ids = {j["id"] for j in body["items"]}
    assert cal in ids and ac not in ids
    assert body["total"] == len(body["items"])

    body = _list(client, headers, search="AutoCount")
    ids = {j["id"] for j in body["items"]}
    assert ac in ids and cal not in ids


def test_search_with_no_match_is_an_honest_empty_page(client, session_factory):
    headers = _headers(client, session_factory)
    _seed(session_factory, "autocount_sync")
    _seed(session_factory, "meetings.calendar_sync")

    body = _list(client, headers, search="3D Planner")
    assert body == {"items": [], "total": 0}


def test_search_matches_the_status_label(client, session_factory):
    headers = _headers(client, session_factory)
    done = _seed(session_factory, "autocount_sync", status="done")
    review = _seed(session_factory, "autocount_sync", status="needs_review")

    ids = {j["id"] for j in _list(client, headers, search="needs review")["items"]}
    assert review in ids and done not in ids


def test_search_paging_holds(client, session_factory):
    headers = _headers(client, session_factory)
    for _ in range(3):
        _seed(session_factory, "meetings.calendar_sync")
    for _ in range(4):
        _seed(session_factory, "autocount_sync")

    first = _list(client, headers, search="calendar", page=0, page_size=2)
    second = _list(client, headers, search="calendar", page=1, page_size=2)
    assert first["total"] == 3 and second["total"] == 3
    assert len(first["items"]) == 2 and len(second["items"]) == 1
    assert all(j["type"] == "meetings.calendar_sync" for j in first["items"] + second["items"])


def test_the_wire_carries_the_registered_type_label(client, session_factory):
    headers = _headers(client, session_factory)
    _seed(session_factory, "meetings.calendar_sync")
    item = _list(client, headers, search="calendar")["items"][0]
    assert item["typeLabel"] == "Meetings calendar sync"


def test_a_redelivered_sync_pass_never_counts_more_done_than_total(db, transports):
    """The 3/2 cause: the same job row handled twice (a redelivered task
    re-enters ``run_job`` while RUNNING). The handler restarts from the first
    document, so its counters must restart too - done can never pass total."""
    company = _company(db, transports, reads=[[_grn("1"), _grn("2")]])
    job = _run_sync(db, company)
    assert (job.progress_done, job.progress_total) == (2, 2)

    # The second delivery of the same job.
    job.status = JOB_RUNNING
    job.finished_at = None
    db.commit()
    _queue(db, transports, company, [_grn("1"), _grn("2")])
    run_autocount_sync(db, job)
    db.refresh(job)

    assert job.progress_total == 2
    assert job.progress_done + job.progress_failed <= job.progress_total
    assert job.progress_done == 2
