"""SS-PLANNER3D-JOBS-LIST red tests: the admin Jobs list + read-only detail.

Behaviour card: documentation/plans/planner3d-jobs-list-card.md. Tenant view
``/planner3d/job-list`` (module-gated, ``planner3d.jobs.read``) and operator view
``/platform/planner3d/jobs`` (platform tenant + ``tenants.read``). Jobs are driven
through the real gateway / staff submit + worker pull API.
"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import pytest
from PIL import Image

from app.seed import PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD
from tests.planner3d_helpers import (  # noqa: F401 - pytest fixtures
    NONE_EMAIL,
    VIEW_EMAIL,
    _img,
    age_job,
    claim,
    finish,
    glb_bytes,
    login,
    p3,
    put_output,
    staff,
    staff_b,
    submit_model,
    worker_token,
)
from tests.test_planner3d_gateway import BASE, bearer, create, issue_key, upload

LIST = "/planner3d/job-list"
PLATFORM = "/platform/planner3d/jobs"
SECRET_FIELDS = ("storage_key", "storageKey", "key_hash", "keyHash", "request_hash", "requestHash",
                 "idempotency_ref", "idempotencyRef", "fx3_live_")


def _report(usd: float) -> bytes:
    return json.dumps({"engine": "claude-procedural", "usd": usd}).encode()


def gateway_job(client, key, *, idem, product="ZZT-1", n=3, status="succeeded"):
    upl = upload(client, key).json()["id"]
    body = {"productCode": product, "uploadIds": [upl], "dimensionsMm": {"length": 700.0, "width": 380.0, "height": 780.0}}
    res = create(client, key, [upl], idem=idem, body=body)
    assert res.status_code == 202, res.text
    job_id = res.json()["id"]
    got = claim(client, ["model"])
    assert got.status_code == 200 and got.json()["jobId"] == job_id, got.text
    if status == "succeeded":
        for i in range(1, n + 1):
            assert put_output(client, job_id, f"candidate-{i}.glb", glb_bytes(f"c{i}"), role="candidate").status_code == 201
            assert put_output(client, job_id, f"candidate-{i}.json", _report(0.25 * i), role="report").status_code == 201
        res = finish(client, job_id)
    else:
        res = finish(client, job_id, status="failed", error={"code": "claude_failed", "message": "no usable version"})
    assert res.status_code == 200, res.text
    return job_id


def _set_engine(session_factory, job_id, engine):
    from modules.planner3d.models import P3Job

    db = session_factory()
    try:
        db.get(P3Job, job_id).engine = engine
        db.commit()
    finally:
        db.close()


@pytest.fixture
def key(client, staff):
    return issue_key(client, staff, "CRM live")


@pytest.fixture
def operator(client, p3):
    return login(client, PLATFORM_ADMIN_EMAIL, PLATFORM_ADMIN_PASSWORD, slug="platform")


def _no_secrets(payload) -> None:
    text = json.dumps(payload)
    for word in SECRET_FIELDS:
        assert word not in text, word


# ── list: shape, newest first ──────────────────────────────────────────────

def test_list_shows_the_gateway_job_with_every_column(client, staff, key, p3):
    job_id = gateway_job(client, key, idem="j1")
    _set_engine(p3, job_id, "claude-procedural")
    res = client.get(LIST, headers=staff)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["total"] == 1
    row = body["data"][0]
    assert row["id"] == job_id
    assert row["kind"] == "model" and row["status"] == "succeeded"
    assert row["engine"] == "claude-procedural"
    assert row["productCode"] == "ZZT-1"
    assert row["submittedBy"] == "CRM live"
    assert row["submittedVia"] == "key"
    assert row["attempts"] == 0  # requeues after a lost worker; a clean run is 0
    assert row["candidates"] == 3
    assert row["costUsd"] == pytest.approx(0.25 + 0.5 + 0.75)
    assert row["durationSeconds"] is not None and row["durationSeconds"] >= 0
    assert row["error"] is None
    assert row["createdAt"].endswith("Z")
    assert "tenantName" not in row or row["tenantName"] is None
    _no_secrets(body)


def test_staff_job_shows_user_name_and_queued_has_no_duration(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    row = client.get(LIST, headers=staff).json()["data"][0]
    assert row["id"] == job_id
    assert row["submittedVia"] == "user" and row["submittedBy"]
    assert row["status"] == "queued"
    assert row["durationSeconds"] is None and row["costUsd"] is None
    assert row["candidates"] == 0


def test_failed_job_carries_the_error(client, staff, key):
    gateway_job(client, key, idem="f1", status="failed")
    row = client.get(LIST, headers=staff).json()["data"][0]
    assert row["status"] == "failed"
    assert row["error"] == {"code": "claude_failed", "message": "no usable version"}


def test_newest_first_and_paging(client, staff, p3):
    ids = [submit_model(client, staff).json()["id"] for _ in range(3)]
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    for i, job_id in enumerate(ids):
        age_job(p3, job_id, created_at=base + timedelta(days=i))
    first = client.get(LIST, params={"page": 0, "page_size": 2}, headers=staff).json()
    second = client.get(LIST, params={"page": 1, "page_size": 2}, headers=staff).json()
    assert first["total"] == 3
    assert [r["id"] for r in first["data"]] == [ids[2], ids[1]]
    assert [r["id"] for r in second["data"]] == [ids[0]]


# ── sort / filter / search on the server ───────────────────────────────────

def test_every_column_sorts_on_the_server(client, staff, key, p3):
    gateway_job(client, key, idem="s1", product="AAA-1", n=1)
    gateway_job(client, key, idem="s2", product="BBB-2", n=3)
    submit_model(client, staff)
    for col in ("created", "kind", "status", "engine", "product", "submittedBy", "duration",
                "attempts", "cost", "candidates", "error"):
        for direction in ("asc", "desc"):
            res = client.get(LIST, params={"sort_by": col, "sort_dir": direction}, headers=staff)
            assert res.status_code == 200, (col, res.text)
            assert res.json()["total"] == 3
    asc = client.get(LIST, params={"sort_by": "candidates", "sort_dir": "asc"}, headers=staff).json()["data"]
    assert [r["candidates"] for r in asc] == [0, 1, 3]
    desc = client.get(LIST, params={"sort_by": "product", "sort_dir": "desc"}, headers=staff).json()["data"]
    assert desc[0]["productCode"] == "BBB-2"


def test_unknown_sort_column_is_422(client, staff, p3):
    assert client.get(LIST, params={"sort_by": "storage_key"}, headers=staff).status_code == 422


def _group(*rules):
    return json.dumps({"kind": "group", "combinator": "and", "rules": list(rules)})


def _in(field, values):
    return {"kind": "condition", "field": field, "operator": "in", "value": values}


def test_multi_select_filters_combine(client, staff, key, p3):
    ok = gateway_job(client, key, idem="m1")
    bad = gateway_job(client, key, idem="m2", status="failed")
    queued = submit_model(client, staff).json()["id"]
    _set_engine(p3, ok, "claude-procedural")
    _set_engine(p3, bad, "triposr")

    either = client.get(LIST, params={"filter": _group(_in("status", ["succeeded", "failed"]))}, headers=staff).json()
    assert {r["id"] for r in either["data"]} == {ok, bad}
    both = client.get(
        LIST,
        params={"filter": _group(_in("status", ["succeeded", "failed"]), _in("engine", ["triposr"]))},
        headers=staff,
    ).json()
    assert [r["id"] for r in both["data"]] == [bad]
    kind = client.get(LIST, params={"filter": _group(_in("kind", ["render"]))}, headers=staff).json()
    assert kind["total"] == 0
    assert queued not in {r["id"] for r in either["data"]}


def test_created_date_filter(client, staff, p3):
    old, new = (submit_model(client, staff).json()["id"] for _ in range(2))
    age_job(p3, old, created_at=datetime(2026, 1, 5, tzinfo=timezone.utc))
    cond = {"kind": "condition", "field": "created", "operator": "after", "value": "2026-06-01T00:00:00+00:00"}
    got = client.get(LIST, params={"filter": _group(cond)}, headers=staff).json()
    assert [r["id"] for r in got["data"]] == [new]


def test_unknown_filter_field_is_422(client, staff, p3):
    res = client.get(LIST, params={"filter": _group(_in("storage_key", ["x"]))}, headers=staff)
    assert res.status_code == 422


def test_search_by_product_code_or_job_id(client, staff, key):
    a = gateway_job(client, key, idem="q1", product="SOFA-77")
    b = gateway_job(client, key, idem="q2", product="TABLE-9")
    assert [r["id"] for r in client.get(LIST, params={"search": "sofa"}, headers=staff).json()["data"]] == [a]
    assert [r["id"] for r in client.get(LIST, params={"search": b[:8]}, headers=staff).json()["data"]] == [b]


def test_at_index_follows_the_filtered_order(client, staff, p3):
    ids = [submit_model(client, staff).json()["id"] for _ in range(3)]
    base = datetime(2026, 11, 1, tzinfo=timezone.utc)
    for i, job_id in enumerate(ids):
        age_job(p3, job_id, created_at=base + timedelta(days=i))
    got = client.get(f"{LIST}/at", params={"index": 1}, headers=staff).json()
    assert got["total"] == 3 and got["job"]["id"] == ids[1]
    asc = client.get(f"{LIST}/at", params={"index": 0, "sort_by": "created", "sort_dir": "asc"}, headers=staff).json()
    assert asc["job"]["id"] == ids[0]
    assert client.get(f"{LIST}/at", params={"index": 9}, headers=staff).json()["job"] is None


# ── detail ─────────────────────────────────────────────────────────────────

def test_detail_has_timeline_inputs_candidates_and_caller(client, staff, key, p3):
    job_id = gateway_job(client, key, idem="d1")
    res = client.get(f"{LIST}/{job_id}", headers=staff)
    assert res.status_code == 200, res.text
    job = res.json()
    assert job["createdAt"] and job["startedAt"] and job["finishedAt"]
    assert job["submittedBy"] == "CRM live"
    assert job["dimensionsMm"] == {"length": 700.0, "width": 380.0, "height": 780.0}
    assert job["costUsd"] == pytest.approx(1.5)
    assert job["computeSeconds"] == pytest.approx(12.5)
    assert [f["name"] for f in job["inputs"]] and all(f["mime"].startswith("image/") for f in job["inputs"])
    assert job["candidates"] == 3
    assert [c["name"] for c in job["outputs"]] == ["candidate-1.glb", "candidate-2.glb", "candidate-3.glb"]
    assert all(c["size"] > 0 and c["approved"] is False and c["role"] == "candidate" for c in job["outputs"])
    assert job["outputs"][0]["costUsd"] == pytest.approx(0.25)
    _no_secrets(job)


def test_candidate_link_is_fresh_signed_and_opens_without_auth(client, staff, key):
    job_id = gateway_job(client, key, idem="l1")
    res = client.get(f"{LIST}/{job_id}/files/candidate-2.glb/link", headers=staff)
    assert res.status_code == 200, res.text
    link = res.json()
    assert link["expiresAt"].endswith("Z")
    url = urlparse(link["url"])
    got = client.get(f"{url.path}?{url.query}")
    assert got.status_code == 200 and got.content == glb_bytes("c2")
    # inputs are never handed out as bearer-less links
    inp = client.get(f"{LIST}/{job_id}", headers=staff).json()["inputs"][0]["name"]
    assert client.get(f"{LIST}/{job_id}/files/{inp}/link", headers=staff).status_code == 404


def test_input_thumbnail_is_small(client, staff, p3):
    big = _img("PNG", size=(1200, 900))
    job_id = submit_model(client, staff, photos=[("big.png", big, "image/png")]).json()["id"]
    name = client.get(f"{LIST}/{job_id}", headers=staff).json()["inputs"][0]["name"]
    thumb = client.get(f"{LIST}/{job_id}/files/{name}", params={"variant": "thumb"}, headers=staff)
    assert thumb.status_code == 200, thumb.text
    assert thumb.headers["content-security-policy"] == "sandbox"
    img = Image.open(io.BytesIO(thumb.content))
    assert max(img.size) <= 320
    full = client.get(f"{LIST}/{job_id}/files/{name}", headers=staff)
    assert full.status_code == 200 and Image.open(io.BytesIO(full.content)).size == (1200, 900)


# ── tenant isolation + permissions ─────────────────────────────────────────

def test_tenant_b_sees_nothing_of_tenant_a(client, staff, staff_b, key):
    job_id = gateway_job(client, key, idem="iso")
    assert client.get(LIST, headers=staff_b).json() == {"data": [], "total": 0, "page": 0}
    assert client.get(f"{LIST}/{job_id}", headers=staff_b).status_code == 404
    assert client.get(f"{LIST}/{job_id}/files/candidate-1.glb/link", headers=staff_b).status_code == 404
    inp = client.get(f"{LIST}/{job_id}", headers=staff).json()["inputs"][0]["name"]
    assert client.get(f"{LIST}/{job_id}/files/{inp}", headers=staff_b).status_code == 404
    assert client.get(f"{LIST}/at", params={"index": 0}, headers=staff_b).json()["job"] is None


def test_read_permission_gates_the_tenant_view(client, staff, p3):
    job_id = submit_model(client, staff).json()["id"]
    viewer = login(client, VIEW_EMAIL)
    nobody = login(client, NONE_EMAIL)
    assert client.get(LIST, headers=viewer).status_code == 200
    assert client.get(f"{LIST}/{job_id}", headers=viewer).status_code == 200
    assert client.get(LIST, headers=nobody).status_code == 403
    assert client.get(f"{LIST}/{job_id}", headers=nobody).status_code == 403
    assert client.get(LIST).status_code == 401


# ── platform operator view ─────────────────────────────────────────────────

def test_operator_sees_every_tenant_with_tenant_column(client, staff, staff_b, operator, p3):
    a = submit_model(client, staff).json()["id"]
    b = submit_model(client, staff_b).json()["id"]
    res = client.get(PLATFORM, headers=operator)
    assert res.status_code == 200, res.text
    rows = {r["id"]: r for r in res.json()["data"]}
    assert set(rows) == {a, b}
    assert rows[b]["tenantName"] == "Planner B"
    assert rows[a]["tenantName"]
    only_b = client.get(
        PLATFORM, params={"filter": _group(_in("tenant", [rows[b]["tenantId"]]))}, headers=operator
    ).json()
    assert [r["id"] for r in only_b["data"]] == [b]
    sort = client.get(PLATFORM, params={"sort_by": "tenant", "sort_dir": "asc"}, headers=operator)
    assert sort.status_code == 200
    detail = client.get(f"{PLATFORM}/{b}", headers=operator)
    assert detail.status_code == 200 and detail.json()["tenantName"] == "Planner B"
    assert client.get(f"{PLATFORM}/at", params={"index": 0}, headers=operator).json()["total"] == 2


def test_operator_can_open_candidates_and_inputs(client, staff, key, operator):
    job_id = gateway_job(client, key, idem="op1")
    link = client.get(f"{PLATFORM}/{job_id}/files/candidate-1.glb/link", headers=operator)
    assert link.status_code == 200
    inp = client.get(f"{PLATFORM}/{job_id}", headers=operator).json()["inputs"][0]["name"]
    assert client.get(f"{PLATFORM}/{job_id}/files/{inp}", params={"variant": "thumb"}, headers=operator).status_code == 200


def test_tenant_admin_cannot_use_the_operator_view(client, staff, p3):
    submit_model(client, staff)
    assert client.get(PLATFORM, headers=staff).status_code == 403
    assert client.get(PLATFORM).status_code == 401


def test_gateway_api_is_unchanged(client, key):
    """The gateway read the CRM calls still answers its own shape."""
    job_id = gateway_job(client, key, idem="g1")
    res = client.get(f"{BASE}/jobs/{job_id}", headers=bearer(key))
    assert res.status_code == 200 and res.json()["status"] == "succeeded"


# ── cost backfill (migration 0003 calls this function) ─────────────────────

def test_backfill_fills_old_jobs_from_their_reports_and_leaves_no_usd_null(client, staff, key, p3):
    from modules.planner3d.models import P3Job
    from modules.planner3d.services.job_service import backfill_costs

    priced = gateway_job(client, key, idem="b1")
    unpriced = gateway_job(client, key, idem="b2", n=2)
    queued = submit_model(client, staff).json()["id"]
    db = p3()
    try:
        for job_id in (priced, unpriced):
            db.get(P3Job, job_id).cost_usd = None
        db.commit()
        # b2's reports carry no usd (another engine): overwrite them in storage
        from app.services.storage import storage_for_tenant
        from modules.planner3d.repositories import job_repository as repo

        job = db.get(P3Job, unpriced)
        for row in repo.out_files(db, job.tenant_id, job.id):
            if row.name.endswith(".json"):
                row.storage_key = storage_for_tenant(db, job.tenant_id).save(
                    f"planner3d/{job.tenant_id}/{job.id}/x-{row.name}", b'{"engine": "triposr"}', "application/json"
                )
        db.commit()
        assert backfill_costs(db) == 1
        db.commit()
        assert backfill_costs(db) == 0  # idempotent
        db.expire_all()
        assert db.get(P3Job, priced).cost_usd == pytest.approx(1.5)
        assert db.get(P3Job, unpriced).cost_usd is None
        assert db.get(P3Job, queued).cost_usd is None
    finally:
        db.close()


def test_cost_duration_and_submitter_sort_order_with_unknowns_last(client, staff, key, p3):
    cheap = gateway_job(client, key, idem="o1", n=1)   # cost 0.25
    dear = gateway_job(client, key, idem="o2", n=3)    # cost 1.5
    queued = submit_model(client, staff).json()["id"]  # no cost, no duration
    from modules.planner3d.models import P3Job

    db = p3()
    try:
        db.get(P3Job, cheap).finished_at = db.get(P3Job, cheap).started_at + timedelta(seconds=900)
        db.get(P3Job, dear).finished_at = db.get(P3Job, dear).started_at + timedelta(seconds=60)
        db.commit()
    finally:
        db.close()

    def ids(col, direction):
        res = client.get(LIST, params={"sort_by": col, "sort_dir": direction}, headers=staff).json()["data"]
        return [r["id"] for r in res]

    assert ids("cost", "asc") == [cheap, dear, queued]
    assert ids("cost", "desc") == [dear, cheap, queued]
    assert ids("duration", "asc") == [dear, cheap, queued]
    assert ids("duration", "desc") == [cheap, dear, queued]
    by = client.get(LIST, params={"sort_by": "submittedBy", "sort_dir": "asc"}, headers=staff).json()["data"]
    assert [r["submittedBy"] for r in by][:2] == ["CRM live", "CRM live"]


def test_search_treats_wildcards_literally(client, staff, key):
    gateway_job(client, key, idem="w1", product="ABC-1")
    assert client.get(LIST, params={"search": "%"}, headers=staff).json()["total"] == 0
    assert client.get(LIST, params={"search": "_"}, headers=staff).json()["total"] == 0


def test_thumbnail_refuses_a_huge_canvas_without_decoding(client, staff, p3, monkeypatch):
    from modules.planner3d.services import job_admin_service

    job_id = submit_model(client, staff).json()["id"]
    name = client.get(f"{LIST}/{job_id}", headers=staff).json()["inputs"][0]["name"]
    monkeypatch.setattr(job_admin_service, "THUMB_MAX_PIXELS", 4)  # the 4x4 fixture is 16 px
    assert client.get(f"{LIST}/{job_id}/files/{name}", params={"variant": "thumb"}, headers=staff).status_code == 404


def test_finish_keeps_a_cost_the_engine_already_set(client, staff, key, p3):
    """A job whose full spend was recorded before finish keeps it (SS-PLANNER3D-CLAUDE-WORKER)."""
    from modules.planner3d.models import P3Job

    upl = upload(client, key).json()["id"]
    body = {"productCode": "KEEP-1", "uploadIds": [upl], "dimensionsMm": {"length": 1.0, "width": 1.0, "height": 1.0}}
    job_id = create(client, key, [upl], idem="keep", body=body).json()["id"]
    assert claim(client, ["model"]).json()["jobId"] == job_id
    for i in (1, 2):
        put_output(client, job_id, f"candidate-{i}.glb", glb_bytes(f"k{i}"), role="candidate")
        put_output(client, job_id, f"candidate-{i}.json", _report(0.25), role="report")
    db = p3()
    try:
        db.get(P3Job, job_id).cost_usd = 3.21
        db.commit()
    finally:
        db.close()
    assert finish(client, job_id).status_code == 200
    row = client.get(f"{LIST}/{job_id}", headers=staff).json()
    assert row["costUsd"] == pytest.approx(3.21)
