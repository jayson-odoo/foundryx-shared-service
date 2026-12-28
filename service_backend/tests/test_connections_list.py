"""Connections Resource-list contract (plan sprint-2/06 D6/B4):
GET /integrations/connections grows page/sort/filter/search + /at + /export,
matching every other Resource entity (users is the reference)."""
import csv
import io
import json
from datetime import datetime, timezone

import pytest

from app.models.connection import Connection
from app.models.user import User
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD


def _login(client, email=ACTIVE_EMAIL, password=ACTIVE_PASSWORD):
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _create(client, headers, provider="smtp", name="Mail", **kwargs):
    payloads = {
        "smtp": {
            "provider": "smtp",
            "name": name,
            "config": {"host": "smtp.acme.com", "port": "587", "security": "starttls",
                       "fromEmail": "a@acme.com"},
            "credentials": {},
        },
        "s3": {
            "provider": "s3",
            "name": name,
            "config": {"bucket": "assets", "region": "auto"},
            "credentials": {"accessKeyId": "ak", "secretAccessKey": "sk"},
        },
    }
    res = client.post("/integrations/connections", json=payloads[provider], headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def test_list_is_paginated_resource_shape(client):
    h = _login(client)
    _create(client, h, "smtp", "Mail")
    _create(client, h, "s3", "Bucket")
    res = client.get("/integrations/connections?page=0&page_size=1", headers=h)
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert body["page"] == 0
    assert len(body["data"]) == 1
    # Credentials never appear anywhere in the page.
    assert "sk" not in res.text


def test_list_search_matches_name_provider_and_error(client):
    h = _login(client)
    _create(client, h, "smtp", "Company mail")
    _create(client, h, "s3", "Bucket")
    res = client.get("/integrations/connections?search=company", headers=h)
    assert [c["name"] for c in res.json()["data"]] == ["Company mail"]
    res = client.get("/integrations/connections?search=s3", headers=h)
    assert [c["name"] for c in res.json()["data"]] == ["Bucket"]


def test_list_sort_and_filter(client):
    h = _login(client)
    _create(client, h, "smtp", "B Mail")
    _create(client, h, "s3", "A Bucket")
    res = client.get(
        "/integrations/connections?sort_by=name&sort_dir=asc", headers=h
    )
    assert [c["name"] for c in res.json()["data"]] == ["A Bucket", "B Mail"]

    flt = json.dumps(
        {"kind": "group", "combinator": "and",
         "rules": [{"kind": "condition", "field": "type", "operator": "eq", "value": "storage"}]}
    )
    res = client.get(f"/integrations/connections?filter={flt}", headers=h)
    assert [c["type"] for c in res.json()["data"]] == ["storage"]


def test_list_rejects_non_whitelisted_filter_field(client):
    h = _login(client)
    flt = json.dumps(
        {"kind": "group", "combinator": "and",
         "rules": [{"kind": "condition", "field": "credentials_json", "operator": "eq", "value": "x"}]}
    )
    assert client.get(f"/integrations/connections?filter={flt}", headers=h).status_code == 422


def test_get_one_connection(client):
    h = _login(client)
    created = _create(client, h, "s3", "Bucket")
    res = client.get(f"/integrations/connections/{created['id']}", headers=h)
    assert res.status_code == 200
    assert res.json()["name"] == "Bucket"
    assert client.get("/integrations/connections/ghost", headers=h).status_code == 404


def test_record_nav_at(client):
    h = _login(client)
    _create(client, h, "smtp", "B Mail")
    _create(client, h, "s3", "A Bucket")
    res = client.get(
        "/integrations/connections/at?index=1&sort_by=name&sort_dir=asc", headers=h
    )
    body = res.json()
    assert body["total"] == 2
    assert body["connection"]["name"] == "B Mail"
    miss = client.get("/integrations/connections/at?index=9", headers=h).json()
    assert miss["connection"] is None


def test_export_csv(client):
    h = _login(client)
    _create(client, h, "s3", "Bucket")
    res = client.get(
        "/integrations/connections/export?columns=name,provider,status", headers=h
    )
    assert res.status_code == 200
    lines = res.text.strip().splitlines()
    assert lines[0] == "Name,Provider,Status"
    assert "Bucket" in lines[1]
    assert "Amazon S3" in lines[1]
    assert "Unverified" in lines[1] and "UNVERIFIED" not in lines[1]
    # Secrets must never leak into an export.
    assert "sk" not in res.text


def _export_row(client, h, **params):
    res = client.get("/integrations/connections/export", params=params, headers=h)
    assert res.status_code == 200, res.text
    return list(csv.DictReader(io.StringIO(res.text)))[0]


def test_export_says_what_the_screen_says(client, session_factory):
    """F584: plain status words and dd/mm/yyyy, h:mm am/pm in the reader's time zone, as N1 has it."""
    db_session = session_factory()
    h = _login(client)
    row = db_session.get(Connection, _create(client, h, "s3", "Bucket")["id"])
    row.status, row.created_at = "ACTIVE", datetime(2026, 1, 31, 16, 5, tzinfo=timezone.utc)
    row.last_tested_at = datetime(2026, 1, 31, 4, 0, tzinfo=timezone.utc)
    db_session.commit()
    columns = "type,status,lastTestedAt,created"
    asked = _export_row(client, h, columns=columns, timezone="Asia/Kuala_Lumpur")
    assert asked == {
        "Type": "Storage", "Status": "Connected",
        "Last tested": "31/01/2026, 12:00 pm", "Created": "01/02/2026, 12:05 am",
    }
    # The person's own setting, then UTC, when the caller names no zone or one that does not exist.
    assert _export_row(client, h, columns="created")["Created"] == "31/01/2026, 4:05 pm"
    assert _export_row(client, h, columns="created", timezone="No/Where")["Created"] == "31/01/2026, 4:05 pm"
    db_session.query(User).filter(User.email == ACTIVE_EMAIL).update({"timezone": "Asia/Kuala_Lumpur"})
    db_session.commit()
    assert _export_row(client, h, columns="created")["Created"] == "01/02/2026, 12:05 am"


def test_export_of_an_untested_and_of_a_failed_connection(client, session_factory):
    db_session = session_factory()
    h = _login(client)
    row = db_session.get(Connection, _create(client, h, "smtp", "Mail")["id"])
    assert _export_row(client, h, columns="status,lastTestedAt") == {"Status": "Unverified", "Last tested": "Never"}
    row.status = "ERROR"
    db_session.commit()
    assert _export_row(client, h, columns="status") == {"Status": "Error"}


def test_export_respects_ids(client):
    h = _login(client)
    a = _create(client, h, "smtp", "Mail")
    _create(client, h, "s3", "Bucket")
    res = client.get(
        f"/integrations/connections/export?columns=name&ids={a['id']}", headers=h
    )
    lines = res.text.strip().splitlines()
    assert len(lines) == 2 and "Mail" in lines[1]


def test_list_requires_read_permission(client):
    assert client.get("/integrations/connections").status_code == 401


@pytest.mark.parametrize("key, words", [
    ("email", "Email"), ("storage", "Storage"), ("llm", "LLM"), ("erp", "ERP"), ("payment", "Payment"),
    ("scm", "Source control"), ("meeting_bot", "Meeting bot"), ("image_registry", "App image"),
    ("google_forms", "Google Forms"), ("autocount_servers", "AutoCount"),
    ("some_new_type", "Some new type"),
])
def test_a_connection_type_reads_as_plain_words(key, words):
    """The same words as the Type column (use-connections-list-config.tsx); a type nobody named yet has no raw key either."""
    from app.services.integration_service import type_label

    assert type_label(key) == words
