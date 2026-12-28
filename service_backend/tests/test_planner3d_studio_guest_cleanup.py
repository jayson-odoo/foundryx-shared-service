"""DESIGNER-3D-FINISH S6 (crew s15): the daily clean-up of the public designer page. A guest design with no details sent and
no lead goes 30 days after its last change, versions included; nothing else is ever touched."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import PLATFORM_EMAIL, PLATFORM_PASSWORD
from tests.planner3d_helpers import TENANT_B, login, p3, staff, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import BASE, _h, crm, tok, world  # noqa: F401
from tests.test_planner3d_studio_guest import _row, _start, guest, pub  # noqa: F401
from modules.planner3d.models import P3StudioDesign, P3StudioDesignVersion
from modules.planner3d.studio_adapter import guest_cleanup

NOW = datetime(2026, 12, 22, 3, 0, tzinfo=timezone.utc)
OLD = NOW - timedelta(days=30, minutes=1)


def _set(sf, did, **values):
    db = sf()
    try:
        db.query(P3StudioDesign).filter(P3StudioDesign.id == did).update(values)
        db.commit()
    finally:
        db.close()


def _versions(sf, did):
    db = sf()
    try:
        return db.query(P3StudioDesignVersion).filter(P3StudioDesignVersion.design_id == did).count()
    finally:
        db.close()


def _run(sf, fn, **kw):
    db = sf()
    try:
        return fn(db, **kw)
    finally:
        db.close()


@pytest.fixture
def old(client, pub, guest):
    """A visitor's design with one version, last changed 30 days and a minute ago."""
    did = guest["designId"]
    assert client.post(f"{BASE}/v1/studio/designs/{did}/versions", json={}, headers=_h(guest["access_token"])).status_code == 201
    _set(pub, did, updated_at=OLD)
    return did


def test_an_abandoned_design_goes_with_its_versions(pub, old):
    assert _versions(pub, old) == 1
    assert _run(pub, guest_cleanup.remove, now=NOW) == 1
    assert _row(pub, old) is None and _versions(pub, old) == 0


@pytest.mark.parametrize("values", [
    {"updated_at": NOW - timedelta(days=29, hours=23)}, {"person_encrypted": "sent"}, {"lead_ref": "L-1"}, {"guest": False},
])
def test_any_other_design_is_never_touched(pub, old, values):
    _set(pub, old, **values)
    assert _run(pub, guest_cleanup.count, now=NOW) == 0
    assert _run(pub, guest_cleanup.remove, now=NOW) == 0
    assert _row(pub, old) is not None and _versions(pub, old) == 1


def test_only_the_abandoned_ones_of_many_go_in_every_workspace(client, pub, old):
    keep = _start(client).json()["designId"]
    _set(pub, keep, updated_at=NOW)
    company = _row(pub, old).company_id
    db = pub()
    try:
        db.add(P3StudioDesign(id="sdn_b", tenant_id=TENANT_B, company_id=company, name="B", guest=True, draft_json={"levels": []},
                              created_by_ref="guest:b", updated_at=OLD))
        db.commit()
    finally:
        db.close()
    assert _run(pub, guest_cleanup.count, now=NOW) == 2
    assert _run(pub, guest_cleanup.remove, now=NOW) == 2
    assert _row(pub, keep) is not None


def test_a_design_that_got_its_details_after_it_was_listed_is_kept(pub, old, monkeypatch):
    ids = _run(pub, guest_cleanup.due_ids, now=NOW)
    _set(pub, old, person_encrypted="sent")
    monkeypatch.setattr(guest_cleanup, "due_ids", lambda db, *, now: ids)
    assert _run(pub, guest_cleanup.remove, now=NOW) == 0
    assert _row(pub, old) is not None and _versions(pub, old) == 1


def test_the_dry_run_prints_the_count_and_removes_nothing(pub, old, capsys, monkeypatch):
    from scripts import planner3d_guest_designs_dry_run as script

    _set(pub, old, updated_at=datetime.now(timezone.utc) - timedelta(days=31))
    monkeypatch.setattr(script, "SessionLocal", pub)
    script.main()
    assert capsys.readouterr().out == "1\n"
    assert _row(pub, old) is not None


RUN_NOW = "/platform/planner3d/scheduled-tasks/guest-designs/run"


@pytest.fixture()
def operator(client):
    """The clean-up works every tenant's designs, so only the platform operator starts it."""
    return login(client, PLATFORM_EMAIL, PLATFORM_PASSWORD, slug="platform")


def test_run_now_removes_them_and_shows_the_run(client, pub, old, staff, operator):
    assert client.post(RUN_NOW, headers=staff).status_code == 403
    assert client.post("/planner3d/scheduled-tasks/guest-designs/run", headers=staff).status_code in (404, 405)
    assert _row(pub, old) is not None
    res = client.post(RUN_NOW, headers=operator)
    assert res.status_code == 200, res.text
    task = {t["key"]: t for t in res.json()["data"]}["guest-designs"]
    assert task["name"] == "Clean-up of old public designs" and task["schedule"] == "Every day at 03:00"
    assert task["lastRunAt"] and task["lastError"] is None
    assert _row(pub, old) is None


def test_a_failed_run_shows_a_plain_last_error(client, pub, old, staff, operator, monkeypatch):
    def boom(db, **kw):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(guest_cleanup, "remove", boom)
    assert client.post(RUN_NOW, headers=operator).status_code == 200
    task = {t["key"]: t for t in client.get("/planner3d/scheduled-tasks", headers=staff).json()["data"]}["guest-designs"]
    assert task["lastRunAt"] and task["lastError"] == "The task stopped with an error. It runs again on its next turn."


def test_it_runs_once_a_day():
    from app.workflow_engine.worker import celery_app

    entry = celery_app.conf.beat_schedule["planner3d-guest-designs"]
    assert entry["task"] == "planner3d.guest_designs"
    assert (entry["schedule"].hour, entry["schedule"].minute) == ({19}, {0})  # 03:00 in Malaysia; beat runs in UTC
    assert celery_app.conf.timezone in (None, "UTC")
