"""F1165: the Designer History is paged, searched, sorted and filtered on the server (SP2), its Excel
file holds what the screen shows (L15), and a connection name can link to its connection (L24)."""
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from openpyxl import load_workbook

from app.models.connection import Connection
from modules.planner3d.models import P3SettingsEvent
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD, DEFAULT_TENANT_ID
from tests.planner3d_helpers import TENANT_B, login, p3, worker_token  # noqa: F401
from tests.test_planner3d_studio_adapter import world  # noqa: F401
from tests.test_planner3d_studio_pictures import BODY, _gemini

HISTORY = "/planner3d/settings/history"
START = datetime(2026, 12, 1, 6, 5, tzinfo=timezone.utc)


@pytest.fixture
def admin(client, world):  # noqa: F811
    return login(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)


def _fill(sf, n, **values):
    db = sf()
    try:
        for i in range(n):
            row = {"tenant_id": DEFAULT_TENANT_ID, "action": "AI room pictures", "who": f"Person {i:03d}",
                   "old_value": "Off", "new_value": "On", "created_at": START + timedelta(minutes=i), **values}
            db.add(P3SettingsEvent(**row))
        db.commit()
    finally:
        db.close()


def _get(client, admin, **params):
    res = client.get(HISTORY, headers=admin, params=params)
    assert res.status_code == 200, res.text
    return res.json()


def test_every_row_can_be_reached_page_by_page(client, admin, world):  # noqa: F811
    _fill(world, 230)
    first = _get(client, admin)
    assert first["total"] == 230 and len(first["data"]) == 25
    assert first["data"][0]["who"] == "Person 229"
    seen = [r["who"] for page in range(3) for r in _get(client, admin, page=page, page_size=100)["data"]]
    assert len(seen) == len(set(seen)) == 230


def test_a_page_has_a_hard_cap(client, admin):
    assert client.get(HISTORY, headers=admin, params={"page_size": 101}).status_code == 422
    assert client.get(HISTORY, headers=admin, params={"page": -1}).status_code == 422


def test_search_sort_and_filter_run_over_the_whole_history(client, admin, world):  # noqa: F811
    _fill(world, 30)
    _fill(world, 1, action="Gemini connection", who="Zed 100%", old_value=None, new_value="Made up B")
    assert [r["who"] for r in _get(client, admin, search="made UP")["data"]] == ["Zed 100%"]
    assert _get(client, admin, search="%")["total"] == 1  # a typed % is a character
    assert _get(client, admin, sort_by="who", sort_dir="asc", page_size=1)["data"][0]["who"] == "Person 000"
    assert _get(client, admin, sort_by="who", sort_dir="desc", page_size=1)["data"][0]["who"] == "Zed 100%"
    only = {"kind": "group", "combinator": "and", "rules": [
        {"kind": "condition", "field": "action", "operator": "in", "value": ["Gemini connection"]}]}
    assert _get(client, admin, filter=json.dumps(only))["total"] == 1
    for bad in ({"sort_by": "tenant_id"}, {"filter": "{"}, {"filter": json.dumps(
            {**only, "rules": [{**only["rules"][0], "field": "tenant_id"}]})}):
        assert client.get(HISTORY, headers=admin, params=bad).status_code == 422


def test_a_connection_name_carries_its_link_only_while_the_connection_is_there(client, admin, world):  # noqa: F811
    conn = _gemini(world)
    client.put("/planner3d/settings", json={**BODY, "geminiConnectionId": conn}, headers=admin)
    row = _get(client, admin)["data"][0]
    assert (row["to"], row["toConnectionId"], row["fromConnectionId"]) == ("Gemini A", conn, None)
    db = world()
    try:
        db.query(Connection).filter(Connection.id == conn).update({"tenant_id": TENANT_B})
        db.commit()
    finally:
        db.close()
    row = _get(client, admin)["data"][0]
    assert (row["to"], row["toConnectionId"]) == ("Gemini A", None)


def _sheet(res):
    assert res.status_code == 200, res.text
    assert res.headers["content-type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    sheet = load_workbook(io.BytesIO(res.content)).active
    return sheet, [[c.value for c in row] for row in sheet.iter_rows()]


def test_the_excel_file_holds_the_rows_and_columns_of_the_screen(client, admin, world):  # noqa: F811
    _fill(world, 120)
    _fill(world, 1, tenant_id=TENANT_B, who="Person 1 of another company")
    body = {"columns": ["at", "who", "onBehalfOf", "to"], "search": "Person 1", "sortBy": "who", "sortDir": "asc",
            "timezone": "Asia/Kuala_Lumpur"}
    sheet, rows = _sheet(client.post(f"{HISTORY}/export", headers=admin, json=body))
    assert rows[0] == ["When", "Who", "On behalf of", "To"]
    assert [r[1] for r in rows[1:]] == [f"Person {i}" for i in range(100, 120)]
    assert rows[1] == ["01/12/2026, 3:45 pm", "Person 100", "-", "On"]
    assert sheet["A1"].font.bold and sheet.freeze_panes == "A2"


def test_the_excel_file_can_hold_only_the_ticked_rows_and_no_formula(client, admin, world):  # noqa: F811
    _fill(world, 3)
    _fill(world, 1, who="=1+1")
    picked = [r["id"] for r in _get(client, admin)["data"] if r["who"] in ("=1+1", "Person 001")]
    sheet, rows = _sheet(client.post(f"{HISTORY}/export", headers=admin, json={"columns": ["who"], "ids": picked}))
    assert sorted(r[0] for r in rows[1:]) == ["=1+1", "Person 001"]
    assert all(c.data_type == "s" for row in sheet.iter_rows() for c in row)


def test_the_excel_file_needs_the_settings_permission_and_known_columns(client, admin, world):  # noqa: F811
    from tests.test_impersonation import _make_user

    _make_user(world, "reader@example.com", "pw12345678", perm_keys=["planner3d.jobs.read"])
    reader = login(client, "reader@example.com", "pw12345678")
    body = {"columns": ["who"]}
    assert client.post(f"{HISTORY}/export", headers=reader, json=body).status_code == 403
    assert client.post(f"{HISTORY}/export", json=body).status_code == 401
    for bad in ({"columns": ["tenant_id"]}, {"columns": []}, {**body, "timezone": "Moon/Base"}):
        assert client.post(f"{HISTORY}/export", headers=admin, json=bad).status_code == 422
