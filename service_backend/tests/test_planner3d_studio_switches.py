"""The two designer studio switches in 3D Planner settings (lane DESIGNER-3D-FINISH S2): "Designer for sales
staff" and "Public designer page". Both are data (``p3_settings``), both OFF by default, and neither follows the
public bathroom planner's own switch."""
from __future__ import annotations

import pytest

from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD, DEFAULT_TENANT_ID
from tests.planner3d_helpers import login, p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import (  # noqa: F401
    BASE, CODE, _company, _gateway_key, _h, _studio_switches, _ticket, _token, world,
)

from modules.planner3d.models import P3Settings, P3StudioTicket
from modules.planner3d.studio_adapter import auth as studio_auth
from modules.planner3d.studio_adapter import session_secret

START = f"{BASE}/v1/sorento/public/start"


def _planner_switch(sf, on):
    db = sf()
    try:
        db.get(P3Settings, DEFAULT_TENANT_ID).public_planner_enabled = on
        db.commit()
    finally:
        db.close()


# ── staff ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("row", [False, True])
def test_no_ticket_while_the_staff_switch_is_off(client, p3, row):
    """OFF is the default: with no settings row and with a row nobody touched."""
    _company(p3)
    if row:
        _studio_switches(p3, public=True)
    res = _ticket(client, _gateway_key(p3))
    assert res.status_code == 409, res.text
    assert res.json()["error"]["code"] == "designer_off"
    db = p3()
    try:
        assert db.query(P3StudioTicket).count() == 0
    finally:
        db.close()


def test_a_salesperson_signs_in_while_the_staff_switch_is_on(client, world):
    token = _token(client, world)
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).json()["user"]["studio_access"] is True


def test_turning_the_staff_switch_off_ends_open_sessions(client, world):
    token = _token(client, world)
    _studio_switches(world, staff=False)
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 403
    _studio_switches(world, staff=True)
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(token)).status_code == 200


def test_a_ticket_issued_before_the_switch_went_off_no_longer_signs_in(client, world):
    ticket = _ticket(client, _gateway_key(world)).json()["ticket"]
    _studio_switches(world, staff=False)
    assert client.post(f"{BASE}/v1/sorento/launch", json={"ticket": ticket}).status_code == 401


# ── public ──────────────────────────────────────────────────────────────────

def test_the_public_planner_switch_alone_never_opens_the_studio_to_guests(client, world):
    _planner_switch(world, True)
    assert client.post(START, json={"company": CODE}).status_code == 404


def test_the_public_designer_switch_works_on_its_own(client, world):
    _studio_switches(world, staff=False, public=True)
    res = client.post(START, json={"company": CODE})
    assert res.status_code == 200, res.text
    assert client.get(f"{BASE}/v1/auth/me", headers=_h(res.json()["access_token"])).status_code == 200
    # and it does not open today's public planner page
    assert client.get(f"/public/planner3d/{CODE}/config").status_code == 404


# ── the settings form ───────────────────────────────────────────────────────

def test_settings_round_trip_and_absent_keeps_the_saved_value(client, p3):
    h = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    now = client.get("/planner3d/settings", headers=h).json()
    assert (now["studioStaffEnabled"], now["studioPublicEnabled"]) == (False, False)
    body = {k: now[k] for k in ("modelEngine", "anthropicConnectionId", "jobCapUsd", "monthlyCapUsd")}
    on = client.put("/planner3d/settings", json={**body, "studioStaffEnabled": True}, headers=h)
    assert on.status_code == 200, on.text
    assert (on.json()["studioStaffEnabled"], on.json()["studioPublicEnabled"]) == (True, False)
    kept = client.put("/planner3d/settings", json={**body, "studioPublicEnabled": True}, headers=h).json()
    assert (kept["studioStaffEnabled"], kept["studioPublicEnabled"]) == (True, True)
    kept = client.put("/planner3d/settings", json=body, headers=h).json()
    assert (kept["studioStaffEnabled"], kept["studioPublicEnabled"]) == (True, True)
    assert kept["publicPlannerEnabled"] is False


# ── the studio container's cookie secret ────────────────────────────────────

def test_the_daily_starts_of_the_public_page_are_a_setting(client, p3):
    h = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    now = client.get("/planner3d/settings", headers=h).json()
    assert now["studioDailyStarts"] == 200
    body = {k: now[k] for k in ("modelEngine", "anthropicConnectionId", "jobCapUsd", "monthlyCapUsd")}
    assert client.put("/planner3d/settings", json={**body, "studioDailyStarts": 40}, headers=h).json()["studioDailyStarts"] == 40
    assert client.put("/planner3d/settings", json=body, headers=h).json()["studioDailyStarts"] == 40
    for bad in (-1, 10001):
        assert client.put("/planner3d/settings", json={**body, "studioDailyStarts": bad}, headers=h).status_code == 422


def test_the_hourly_starts_per_connection_are_a_setting(client, p3):
    h = login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    now = client.get("/planner3d/settings", headers=h).json()
    assert now["studioHourlyStarts"] == 30
    body = {k: now[k] for k in ("modelEngine", "anthropicConnectionId", "jobCapUsd", "monthlyCapUsd")}
    assert client.put("/planner3d/settings", json={**body, "studioHourlyStarts": 12}, headers=h).json()["studioHourlyStarts"] == 12
    assert client.put("/planner3d/settings", json=body, headers=h).json()["studioHourlyStarts"] == 12
    for bad in (0, 1001):
        assert client.put("/planner3d/settings", json={**body, "studioHourlyStarts": bad}, headers=h).status_code == 422


def test_the_session_secret_is_derived_with_its_own_label(monkeypatch, capsys):
    first = session_secret.derive()
    assert len(first) == 64 and first == session_secret.derive()
    assert first != studio_auth._key().hex()
    monkeypatch.setattr(studio_auth.settings, "jwt_secret", "another-master-secret-of-enough-length")
    assert session_secret.derive() != first
    session_secret.main()
    assert capsys.readouterr().out.strip() == session_secret.derive()
