"""Key routes for every run of every owned workflow and for run retention.

Intent: under the workspace key,
GET /workflows/runs lists every run of every workflow the key's workspace owns,
newest first, with workflow_id / status / from / to filters and cursor paging
(limit up to 100); GET/PUT /workflows/settings expose run_retention_days
(1 to 3650, default 30) which the nightly `prune_runs` enforces. The value is
stored per workspace: one workspace's value never deletes another's runs, even
inside one tenant.
"""
from datetime import datetime, timedelta, timezone

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import WorkflowRun, WorkflowRunNode, WorkflowSettings
from app.workflow_engine.scheduler import prune_runs
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_key_workflow_runs import _owned_workflow
from tests.test_omnichannel_key_workflows import BASE, NOT_FOUND, _key, _new_workspace

NOW = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


def _seed_run(session_factory, wf_id, *, age_days=0.0, minutes=0, status="success", tenant=DEFAULT_TENANT_ID):
    db = session_factory()
    try:
        run = WorkflowRun(
            tenant_id=tenant,
            workflow_id=wf_id,
            status=status,
            triggered_by="manual",
            definition_snapshot_json={},
            trigger_payload_json={},
            created_at=NOW - timedelta(days=age_days) + timedelta(minutes=minutes),
        )
        db.add(run)
        db.flush()
        db.add(WorkflowRunNode(run_id=run.id, node_id="n1", node_type="trigger", order_index=0))
        db.commit()
        return run.id
    finally:
        db.close()


def _rig_for_prune(client, session_factory):
    # The module boot hook is what wires the nightly prune to workspace values.
    from modules.omnichannel.services.key_workflows import register_key_workflow_run_guard

    register_key_workflow_run_guard()
    return _rig(client, session_factory)


def _rig(client, session_factory):
    ws = _default_workspace_id(session_factory)
    ws2 = _new_workspace(session_factory)
    _kid, hdr = _key(client, ws)
    _kid2, hdr2 = _key(client, ws2)
    return ws, ws2, hdr, hdr2


def _ids(resp):
    assert resp.status_code == 200, resp.text
    return [d["id"] for d in resp.json()["data"]]


# -- GET /workflows/runs ----------------------------------------------------------
def test_all_runs_lists_owned_workflows_newest_first_and_pages(client, session_factory):
    ws, ws2, hdr, _ = _rig(client, session_factory)
    wf_a = _owned_workflow(session_factory, ws, name="a")
    wf_b = _owned_workflow(session_factory, ws, name="b")
    foreign = _owned_workflow(session_factory, ws2, name="foreign")
    unowned = "wf-staff-only"
    a1 = _seed_run(session_factory, wf_a, minutes=1)
    b2 = _seed_run(session_factory, wf_b, minutes=2)
    a3 = _seed_run(session_factory, wf_a, minutes=3)
    _seed_run(session_factory, foreign, minutes=4)
    _seed_run(session_factory, unowned, minutes=5)

    assert _ids(client.get(f"{BASE}/workflows/runs", headers=hdr)) == [a3, b2, a1]

    seen, cursor = [], None
    while True:
        url = f"{BASE}/workflows/runs?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = client.get(url, headers=hdr)
        seen += _ids(page)
        cursor = page.json()["nextCursor"]
        if not cursor:
            break
    assert seen == [a3, b2, a1]


def test_all_runs_filters_by_workflow_status_and_window(client, session_factory):
    ws, ws2, hdr, _ = _rig(client, session_factory)
    wf_a = _owned_workflow(session_factory, ws, name="a")
    wf_b = _owned_workflow(session_factory, ws, name="b")
    old_ok = _seed_run(session_factory, wf_a, age_days=10)
    new_failed = _seed_run(session_factory, wf_a, age_days=1, status="failed")
    new_b = _seed_run(session_factory, wf_b, age_days=2)

    assert _ids(client.get(f"{BASE}/workflows/runs?workflow_id={wf_b}", headers=hdr)) == [new_b]
    assert _ids(client.get(f"{BASE}/workflows/runs?status=failed", headers=hdr)) == [new_failed]
    frm = (NOW - timedelta(days=3)).isoformat().replace("+00:00", "Z")
    assert _ids(client.get(f"{BASE}/workflows/runs?from={frm}", headers=hdr)) == [new_failed, new_b]
    # `to` is exclusive: a run created exactly at `to` is left out.
    to = (NOW - timedelta(days=2)).isoformat().replace("+00:00", "Z")
    assert _ids(client.get(f"{BASE}/workflows/runs?to={to}", headers=hdr)) == [old_ok]
    both = client.get(f"{BASE}/workflows/runs?workflow_id={wf_a}&status=success&from={frm}", headers=hdr)
    assert _ids(both) == []


def test_all_runs_refusals_use_the_key_error_envelope(client, session_factory):
    ws, ws2, hdr, hdr2 = _rig(client, session_factory)
    mine = _owned_workflow(session_factory, ws)

    # A workflow of another workspace is the same 404 as any other miss.
    miss = client.get(f"{BASE}/workflows/runs?workflow_id={mine}", headers=hdr2)
    assert miss.status_code == 404 and miss.json() == NOT_FOUND

    assert client.get(f"{BASE}/workflows/runs?limit=101", headers=hdr).status_code == 422
    assert client.get(f"{BASE}/workflows/runs?limit=0", headers=hdr).status_code == 422
    bad_status = client.get(f"{BASE}/workflows/runs?status=exploded", headers=hdr)
    assert bad_status.status_code == 422 and bad_status.json()["error"]["code"] == "invalid_request"
    bad_cursor = client.get(f"{BASE}/workflows/runs?cursor=nonsense", headers=hdr)
    assert bad_cursor.status_code == 422 and bad_cursor.json()["error"]["code"] == "invalid_request"
    backwards = client.get(
        f"{BASE}/workflows/runs?from=2026-06-02T00:00:00Z&to=2026-06-01T00:00:00Z", headers=hdr
    )
    assert backwards.status_code == 422 and backwards.json()["error"]["code"] == "invalid_request"

    nokey = client.get(f"{BASE}/workflows/runs")
    assert nokey.status_code == 401 and nokey.json()["error"]["code"] == "invalid_api_key"


# -- GET / PUT /workflows/settings ------------------------------------------------
def test_settings_default_put_and_workspace_isolation(client, session_factory):
    ws, ws2, hdr, hdr2 = _rig(client, session_factory)

    first = client.get(f"{BASE}/workflows/settings", headers=hdr)
    assert first.status_code == 200 and first.json() == {"runRetentionDays": 30, "isDefault": True}

    put = client.put(f"{BASE}/workflows/settings", json={"runRetentionDays": 14}, headers=hdr)
    assert put.status_code == 200 and put.json() == {"runRetentionDays": 14, "isDefault": False}
    assert client.get(f"{BASE}/workflows/settings", headers=hdr).json() == {
        "runRetentionDays": 14,
        "isDefault": False,
    }
    # The other workspace of the same tenant keeps its own (default) value.
    assert client.get(f"{BASE}/workflows/settings", headers=hdr2).json() == {
        "runRetentionDays": 30,
        "isDefault": True,
    }
    for days in (1, 3650):
        ok = client.put(f"{BASE}/workflows/settings", json={"runRetentionDays": days}, headers=hdr)
        assert ok.status_code == 200 and ok.json()["runRetentionDays"] == days


def test_settings_reject_values_outside_one_to_3650(client, session_factory):
    _ws, _ws2, hdr, _ = _rig(client, session_factory)
    for body in (
        {"runRetentionDays": 0},
        {"runRetentionDays": 3651},
        {"runRetentionDays": "7"},
        {"runRetentionDays": 7.5},
        {"runRetentionDays": True},
        {"runRetentionDays": None},
        {},
    ):
        resp = client.put(f"{BASE}/workflows/settings", json=body, headers=hdr)
        assert resp.status_code == 422, (body, resp.text)
    assert client.get(f"{BASE}/workflows/settings", headers=hdr).json()["isDefault"] is True


def test_settings_without_own_value_report_the_tenant_window_the_prune_applies(client, session_factory):
    _ws, _ws2, hdr, _ = _rig(client, session_factory)
    db = session_factory()
    try:
        db.add(WorkflowSettings(tenant_id=DEFAULT_TENANT_ID, run_retention_days=9))
        db.commit()
    finally:
        db.close()
    assert client.get(f"{BASE}/workflows/settings", headers=hdr).json() == {
        "runRetentionDays": 9,
        "isDefault": False,
    }


# -- the nightly prune ------------------------------------------------------------
def test_prune_uses_each_workspaces_value_and_never_crosses_workspaces(client, session_factory):
    ws, ws2, hdr, _ = _rig_for_prune(client, session_factory)
    mine = _owned_workflow(session_factory, ws, name="mine")
    theirs = _owned_workflow(session_factory, ws2, name="theirs")
    staff = "wf-staff-only"
    assert client.put(f"{BASE}/workflows/settings", json={"runRetentionDays": 7}, headers=hdr).status_code == 200

    mine_old = _seed_run(session_factory, mine, age_days=10)
    mine_new = _seed_run(session_factory, mine, age_days=3)
    theirs_old = _seed_run(session_factory, theirs, age_days=10)
    staff_old = _seed_run(session_factory, staff, age_days=10)
    theirs_ancient = _seed_run(session_factory, theirs, age_days=45)

    db = session_factory()
    try:
        deleted = prune_runs(db, now=NOW)
        left = {r.id for r in db.query(WorkflowRun).all()}
        nodes_of_old = db.query(WorkflowRunNode).filter(WorkflowRunNode.run_id == mine_old).count()
    finally:
        db.close()

    # Workspace 1 (7 days) loses its 10-day-old run. Workspace 2 and the
    # staff-only workflow keep the 30-day window: only the 45-day-old run goes.
    assert deleted == 2
    assert left == {mine_new, theirs_old, staff_old}
    assert mine_old not in left and theirs_ancient not in left
    assert nodes_of_old == 0


def test_prune_workspace_value_can_keep_runs_longer_than_the_tenant_window(client, session_factory):
    ws, ws2, hdr, _ = _rig_for_prune(client, session_factory)
    mine = _owned_workflow(session_factory, ws, name="mine")
    theirs = _owned_workflow(session_factory, ws2, name="theirs")
    assert client.put(f"{BASE}/workflows/settings", json={"runRetentionDays": 90}, headers=hdr).status_code == 200
    mine_old = _seed_run(session_factory, mine, age_days=60)
    theirs_old = _seed_run(session_factory, theirs, age_days=60)

    db = session_factory()
    try:
        prune_runs(db, now=NOW)
        left = {r.id for r in db.query(WorkflowRun).all()}
    finally:
        db.close()
    assert left == {mine_old}
