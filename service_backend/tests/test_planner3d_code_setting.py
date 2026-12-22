"""PLANNER-CODE-SETTING: the tenant admin sets the public planner link code from
3D Planner > Settings (UAC: documentation/plans/planner3d-public/
planner-code-setting-acceptance-criteria.md, PCS-01..07)."""
from __future__ import annotations

from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD, DEFAULT_TENANT_ID
from tests.planner3d_helpers import B_EMAIL, PW, TENANT_B, TENANT_B_SLUG, err_code, login, p3, worker_token  # noqa: F401

from modules.planner3d.models import P3Company, P3Settings


def _admin(client):
    return login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)


def _admin_b(client):
    return login(client, B_EMAIL, PW, slug=TENANT_B_SLUG)


def _save(client, h, **extra):
    cur = client.get("/planner3d/settings", headers=h).json()
    body = {
        "modelEngine": cur["modelEngine"], "anthropicConnectionId": cur["anthropicConnectionId"],
        "jobCapUsd": cur["jobCapUsd"], "monthlyCapUsd": cur["monthlyCapUsd"],
    }
    body.update(extra)
    return client.put("/planner3d/settings", json=body, headers=h)


def _rows(sf, tenant_id):
    db = sf()
    try:
        return [(r.code, r.code_lookup, r.active) for r in db.query(P3Company).filter(P3Company.tenant_id == tenant_id).all()]
    finally:
        db.close()


def test_pcs01_save_creates_the_company_code(client, p3):
    h = _admin(client)
    assert client.get("/planner3d/settings", headers=h).json()["plannerCode"] is None
    res = _save(client, h, plannerCode="SRT")
    assert res.status_code == 200, res.text
    assert res.json()["plannerCode"] == "SRT"
    assert _rows(p3, DEFAULT_TENANT_ID) == [("SRT", "srt", True)]
    assert client.get("/planner3d/settings", headers=h).json()["plannerCode"] == "SRT"


def test_pcs02_code_taken_by_another_tenant_case_insensitive_is_409_and_writes_nothing(client, p3):
    assert _save(client, _admin_b(client), plannerCode="srt").status_code == 200
    h = _admin(client)
    res = _save(client, h, plannerCode="SRT", publicPlannerEnabled=True, jobCapUsd=7)
    assert res.status_code == 409
    assert err_code(res) == "code"
    assert "already registered" in res.text
    assert _rows(p3, DEFAULT_TENANT_ID) == []
    db = p3()
    try:
        row = db.get(P3Settings, DEFAULT_TENANT_ID)
        assert row is None or not row.public_planner_enabled
    finally:
        db.close()
    # tenant B keeps its own code untouched
    assert _rows(p3, TENANT_B) == [("srt", "srt", True)]


def test_pcs03_renames_the_same_row_and_allows_a_case_change(client, p3):
    h = _admin(client)
    assert _save(client, h, plannerCode="SRT").status_code == 200
    assert _save(client, h, plannerCode="SRT2").status_code == 200
    assert _rows(p3, DEFAULT_TENANT_ID) == [("SRT2", "srt2", True)]
    res = _save(client, h, plannerCode="srt2")
    assert res.status_code == 200, res.text
    assert _rows(p3, DEFAULT_TENANT_ID) == [("srt2", "srt2", True)]


def test_pcs04_invalid_codes_are_422(client, p3):
    h = _admin(client)
    for bad in ("S RT", "x" * 33, "SRT!"):
        res = _save(client, h, plannerCode=bad)
        assert res.status_code == 422, bad
        assert err_code(res) == "code"
    assert _rows(p3, DEFAULT_TENANT_ID) == []


def test_pcs05_a_save_never_touches_another_tenants_row(client, p3):
    assert _save(client, _admin_b(client), plannerCode="B-shop").status_code == 200
    h = _admin(client)
    assert _save(client, h, plannerCode="A-shop").status_code == 200
    assert _save(client, h, plannerCode="A-shop2").status_code == 200
    assert _rows(p3, TENANT_B) == [("B-shop", "b-shop", True)]
    assert client.get("/planner3d/settings", headers=_admin_b(client)).json()["plannerCode"] == "B-shop"


def test_pcs06_public_config_answers_200_after_save(client, p3):
    h = _admin(client)
    assert client.get("/public/planner3d/SRT/config").status_code == 404
    assert _save(client, h, plannerCode="SRT", publicPlannerEnabled=True).status_code == 200
    assert client.get("/public/planner3d/SRT/config").status_code == 200
    assert client.get("/public/planner3d/srt/config").status_code == 200


def test_pcs07_absent_keeps_and_blank_with_a_stored_code_is_422(client, p3):
    h = _admin(client)
    assert _save(client, h).status_code == 200
    assert _rows(p3, DEFAULT_TENANT_ID) == []
    assert _save(client, h, plannerCode="").status_code == 200  # blank, nothing stored = no change
    assert _save(client, h, plannerCode="SRT").status_code == 200
    assert _save(client, h).json()["plannerCode"] == "SRT"
    res = _save(client, h, plannerCode="  ")
    assert res.status_code == 422
    assert err_code(res) == "code"
    assert _rows(p3, DEFAULT_TENANT_ID) == [("SRT", "srt", True)]


def test_pcs02_race_past_the_precheck_is_409_not_500(client, p3, monkeypatch):
    """Two saves of one new code both pass the pre-check; the loser's unique-index hit is
    a 409 on the code field, never a 500 (review finding)."""
    from modules.planner3d.services import company_service

    assert _save(client, _admin_b(client), plannerCode="SRT").status_code == 200
    monkeypatch.setattr(company_service, "_checked_form", lambda db, code, exclude_id=None: company_service.lookup_form(code))
    res = _save(client, _admin(client), plannerCode="srt", publicPlannerEnabled=True)
    assert res.status_code == 409
    assert err_code(res) == "code"
    assert _rows(p3, DEFAULT_TENANT_ID) == []
