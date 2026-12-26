"""The Document types and Shared links files hold what the screen holds: the
rows asked for, the columns asked for, its words, and dd/mm/yyyy dates."""
import csv
import io
from datetime import datetime, timezone

import pytest

from app.models.document import AttachmentType, FileShare
from app.models.tenant import Tenant
from app.models.user import User
from tests.conftest import ACTIVE_EMAIL
from tests.test_foss26_file_outputs import _admin

TYPES, SHARES = "/documents/types/export", "/documents/shares/export"


@pytest.fixture
def h(client):
    return _admin(client)


def _file(client, h, url, **params):
    res = client.get(url, params=params, headers=h)
    assert res.status_code == 200, res.text
    return list(csv.reader(io.StringIO(res.text)))


def _type(client, h, name, **body):
    res = client.post("/documents/types", json={"name": name, "allowedExts": [], "maxMb": None, **body}, headers=h)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _share(client, h, name, access="restricted"):
    folder = client.post("/documents/folders", json={"name": name, "parentId": None}, headers=h).json()
    made = client.post("/documents/shares/ensure", json={"targetKind": "folder", "targetId": folder["id"]}, headers=h)
    assert made.status_code == 200, made.text
    share = made.json()["id"]
    if access != "restricted":
        assert client.patch(f"/documents/shares/{share}", json={"generalAccess": access}, headers=h).status_code == 200
    return share


def test_types_file_holds_the_ticked_rows_and_columns(client, h):
    _type(client, h, "Zz one")
    two = _type(client, h, "Zz two", allowedExts=["pdf", "docx"], maxMb=5)
    three = _type(client, h, "Zz three")
    assert _file(client, h, TYPES, columns="maxMb,name", ids=f"{two},{three}", sort_by="name", sort_dir="desc") == [
        ["Max size", "Name"], ["5 MB", "Zz two"], ["Tenant default", "Zz three"],
    ]
    assert _file(client, h, TYPES, columns="allowedExts,fileCount", ids=two) == [["Allowed types", "Files"], ["pdf, docx", "0"]]


def test_types_file_follows_the_search(client, h):
    _type(client, h, "Zz contract")
    _type(client, h, "Zz other", description="old contract")
    _type(client, h, "Zz photo")
    assert _file(client, h, TYPES, columns="name", search="contract") == [["Name"], ["Zz contract"], ["Zz other"]]


def test_shares_file_holds_the_ticked_rows_and_columns_in_the_words_of_the_screen(client, h):
    one, _two = _share(client, h, "Zz one", "workspace"), _share(client, h, "Zz two")
    assert _file(client, h, SHARES, columns="target,access,capability,expiry", ids=one) == [
        ["Target", "General access", "Access", "Expiry"], ["Zz one", "Workspace", "View", "Never"],
    ]


def test_shares_file_follows_the_search_and_the_view(client, h):
    _share(client, h, "Zz one", "workspace")
    gone = _share(client, h, "Zz two")
    assert _file(client, h, SHARES, columns="target", search="workspace") == [["Target"], ["Zz one"]]
    client.post("/documents/shares/revoke", json={"ids": [gone]}, headers=h)
    assert _file(client, h, SHARES, columns="target", segment="revoked") == [["Target"], ["Zz two"]]


def test_shares_file_writes_dates_as_days_in_the_readers_zone(client, h, session_factory):
    db = session_factory()
    share = db.get(FileShare, _share(client, h, "Zz one"))
    share.created_at = datetime(2026, 1, 31, 16, 5, tzinfo=timezone.utc)
    # Ends when 31 March ends in Kuala Lumpur: the last day it works is the 31st.
    share.expires_at = datetime(2026, 3, 31, 16, 0, tzinfo=timezone.utc)
    db.commit()
    asked = {"columns": "createdAt,expiry", "ids": share.id}
    assert _file(client, h, SHARES, **asked, timezone="Asia/Kuala_Lumpur")[1][0] == "01/02/2026"
    assert _file(client, h, SHARES, **asked, timezone="Asia/Kuala_Lumpur")[1][1].startswith("31/03/2026")
    # No zone, or one that does not exist: the person's own setting, then UTC.
    assert _file(client, h, SHARES, **asked, timezone="No/Where")[1][0] == "31/01/2026"
    db.query(User).filter(User.email == ACTIVE_EMAIL).update({"timezone": "Asia/Kuala_Lumpur"})
    share.expires_at = datetime(2020, 3, 31, 16, 0, tzinfo=timezone.utc)
    db.commit()
    assert _file(client, h, SHARES, **asked)[1] == ["01/02/2026", "31/03/2020 (expired)"]


def test_the_id_of_another_tenants_row_brings_nothing(client, h, session_factory):
    db = session_factory()
    other = db.query(Tenant).filter(Tenant.slug == "platform").one()
    theirs = AttachmentType(tenant_id=other.id, name="Zz theirs", allowed_exts_json=[])
    link = db.get(FileShare, _share(client, h, "Zz one"))
    link.tenant_id = other.id
    db.add(theirs)
    db.commit()
    assert _file(client, h, TYPES, columns="name", ids=theirs.id) == [["Name"]]
    assert _file(client, h, SHARES, columns="target", ids=link.id) == [["Target"]]


def test_ticked_rows_stay_in_the_file_when_the_search_has_moved_on(client, h):
    kept, link = _type(client, h, "Zz one"), _share(client, h, "Zz one")
    assert _file(client, h, TYPES, columns="name", ids=kept, search="nothing like it") == [["Name"], ["Zz one"]]
    assert _file(client, h, SHARES, columns="target", ids=link, search="nothing like it") == [["Target"], ["Zz one"]]


def test_a_file_without_a_column_choice_holds_every_column(client, h):
    assert _file(client, h, TYPES)[0] == ["Name", "Description", "Allowed types", "Max size", "Files"]
    assert _file(client, h, SHARES)[0] == ["Target", "General access", "Access", "Created by", "Expiry", "Created"]
