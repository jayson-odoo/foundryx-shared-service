"""#542: quick replies under a workspace key.

A host system lists, creates, changes and deletes the quick replies of its own
workspace. The rows are the ones the screens and the embed read use.
"""
import json
import os
import threading
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import DEFAULT_TENANT_ID
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_key_workflows import _key, _new_workspace
from tests.test_omnichannel_partner_keys import partner_headers
from tests.test_omnichannel_quick_replies import _auth

URL = "/api/v1/omnichannel/quick-replies"
ITEM_KEYS = {"id", "shortcut", "body", "createdByRef", "createdAt", "updatedAt"}
LIMITS = {"body": 4096, "shortcut": 100}


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    other_ws = _new_workspace(session_factory, "Other replies")
    key_id, hdr = _key(client, ws, "production")
    _, other = _key(client, other_ws, "other")
    return {"ws": ws, "hdr": hdr, "key_id": key_id, "other_ws": other_ws, "other": other}


def _create(client, hdr, **body):
    res = client.post(URL, json=body, headers=hdr)
    assert res.status_code == 201, res.text
    return res.json()


def _error(res, status, code):
    assert res.status_code == status, res.text
    assert res.json()["error"]["code"] == code
    return res.json()["error"]


def _bodies(client, hdr, **params):
    res = client.get(URL, params=params, headers=hdr)
    assert res.status_code == 200, res.text
    return [i["body"] for i in res.json()["items"]]


# ── each route ───────────────────────────────────────────────────────────────
def test_create_answers_the_item_and_keeps_the_host_reference_apart(client, session_factory, world):
    from modules.omnichannel.models import QuickReply

    item = _create(client, world["hdr"], shortcut=" /hi ", body=" Hello there ", createdByRef="staff:42")
    assert set(item) == ITEM_KEYS
    assert (item["shortcut"], item["body"], item["createdByRef"]) == ("/hi", "Hello there", "staff:42")
    assert item["createdAt"].endswith("Z") and item["updatedAt"].endswith("Z")

    db = session_factory()
    row = db.get(QuickReply, item["id"])
    assert (row.tenant_id, row.workspace_id) == (DEFAULT_TENANT_ID, world["ws"])
    assert (row.created_by, row.created_by_ref) == (None, "staff:42")
    db.close()


def test_shortcut_and_reference_are_optional(client, world):
    item = _create(client, world["hdr"], body="No shortcut")
    assert (item["shortcut"], item["createdByRef"]) == (None, None)
    _create(client, world["hdr"], body="Also none")  # two without a shortcut never collide


def test_get_answers_one_item(client, world):
    item = _create(client, world["hdr"], shortcut="/hi", body="Hello")
    res = client.get(f"{URL}/{item['id']}", headers=world["hdr"])
    assert res.status_code == 200 and res.json() == item


def test_patch_changes_only_the_sent_fields(client, world):
    item = _create(client, world["hdr"], shortcut="/hi", body="Hello", createdByRef="staff:1")
    url = f"{URL}/{item['id']}"
    one = client.patch(url, json={"body": "Changed"}, headers=world["hdr"])
    assert one.status_code == 200, one.text
    assert (one.json()["shortcut"], one.json()["body"]) == ("/hi", "Changed")
    two = client.patch(url, json={"shortcut": "/bye"}, headers=world["hdr"]).json()
    assert (two["shortcut"], two["body"]) == ("/bye", "Changed")
    three = client.patch(url, json={"shortcut": None}, headers=world["hdr"]).json()
    assert (three["shortcut"], three["body"]) == (None, "Changed")
    # The reference is set at creation only.
    client.patch(url, json={"body": "Again", "createdByRef": "staff:2"}, headers=world["hdr"])
    assert client.get(url, headers=world["hdr"]).json()["createdByRef"] == "staff:1"


def test_delete_answers_204_and_then_404(client, world):
    item = _create(client, world["hdr"], body="Hello")
    url = f"{URL}/{item['id']}"
    res = client.delete(url, headers=world["hdr"])
    assert res.status_code == 204 and res.content == b""
    _error(client.delete(url, headers=world["hdr"]), 404, "not_found")
    _error(client.get(url, headers=world["hdr"]), 404, "not_found")


# ── two workspaces, and the key ──────────────────────────────────────────────
def test_another_workspace_finds_nothing_on_any_route(client, world):
    item = _create(client, world["hdr"], shortcut="/hi", body="Hello")
    url = f"{URL}/{item['id']}"
    assert _bodies(client, world["other"]) == []
    _error(client.get(url, headers=world["other"]), 404, "not_found")
    _error(client.patch(url, json={"body": "x"}, headers=world["other"]), 404, "not_found")
    _error(client.delete(url, headers=world["other"]), 404, "not_found")
    assert client.get(url, headers=world["hdr"]).json() == item
    _create(client, world["other"], shortcut="/HI", body="Its own")  # unique per workspace


def test_a_workspace_named_by_the_caller_is_not_used(client, world):
    item = client.post(
        URL, params={"workspaceId": world["other_ws"]},
        json={"body": "Mine", "workspaceId": world["other_ws"]}, headers=world["hdr"],
    )
    assert item.status_code == 201, item.text
    assert _bodies(client, world["hdr"]) == ["Mine"]
    assert _bodies(client, world["other"]) == []


def _every_route(client, hdr, item_id="x"):
    return [
        client.get(URL, headers=hdr),
        client.get(f"{URL}/{item_id}", headers=hdr),
        client.post(URL, json={"body": "x"}, headers=hdr),
        client.patch(f"{URL}/{item_id}", json={"body": "x"}, headers=hdr),
        client.delete(f"{URL}/{item_id}", headers=hdr),
    ]


def test_every_route_refuses_a_key_that_is_not_a_live_workspace_key(client, world):
    item = _create(client, world["hdr"], body="Hello")
    bad = [{}, {"Authorization": "Bearer fxw_live_nope"}, partner_headers(client), _auth(client)]
    for hdr in bad:
        for res in _every_route(client, hdr, item["id"]):
            _error(res, 401, "invalid_api_key")
    revoked = client.post(
        f"/omnichannel/workspaces/{world['ws']}/api-keys/{world['key_id']}/revoke", headers=_auth(client)
    )
    assert revoked.status_code == 200, revoked.text
    for res in _every_route(client, world["hdr"], item["id"]):
        _error(res, 401, "invalid_api_key")


def test_every_route_refuses_a_key_whose_service_is_off(client, session_factory, world):
    from modules.omnichannel.models import Workspace

    db = session_factory()
    db.get(Workspace, world["ws"]).is_trashed = True
    db.commit()
    db.close()
    for res in _every_route(client, world["hdr"]):
        _error(res, 403, "service_not_enabled")


# ── limits ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("field, limit", LIMITS.items())
def test_text_limits(client, world, field, limit):
    ok = {"body": "text", field: "x" * limit}
    item = _create(client, world["hdr"], **ok)
    url = f"{URL}/{item['id']}"
    for bad in ("", "   ", "x" * (limit + 1), "a\x00b", "\ud83d"):
        # Written by hand: the client cannot encode half of a surrogate pair.
        new, change = json.dumps({"body": "text", field: bad}), json.dumps({field: bad})
        _error(client.post(URL, content=new, headers=world["hdr"]), 422, "invalid_request")
        _error(client.patch(url, content=change, headers=world["hdr"]), 422, "invalid_request")
    assert client.get(url, headers=world["hdr"]).json() == item


def test_a_missing_or_null_body_is_refused(client, world):
    _error(client.post(URL, json={"shortcut": "/x"}, headers=world["hdr"]), 422, "invalid_request")
    item = _create(client, world["hdr"], body="text")
    _error(client.patch(f"{URL}/{item['id']}", json={"body": None}, headers=world["hdr"]), 422, "invalid_request")


def test_reference_limit(client, world):
    assert _create(client, world["hdr"], body="t", createdByRef="r" * 100)["createdByRef"] == "r" * 100
    for bad in ("", "r" * 101, "a\x00b"):
        _error(client.post(URL, json={"body": "t", "createdByRef": bad}, headers=world["hdr"]), 422, "invalid_request")


def test_a_present_long_row_is_read_and_its_other_field_changed(client, session_factory, world):
    from modules.omnichannel.models import QuickReply

    db = session_factory()
    for qid, shortcut, body in (("long", "/a", "b" * 6000), ("wide", "s" * 300, "text")):
        db.add(QuickReply(
            id=qid, tenant_id=DEFAULT_TENANT_ID, workspace_id=world["ws"], shortcut=shortcut, body=body))
    db.commit()
    db.close()
    assert _bodies(client, world["hdr"]) == ["b" * 6000, "text"]
    res = client.patch(f"{URL}/long", json={"shortcut": "/long"}, headers=world["hdr"])
    assert res.status_code == 200 and res.json()["body"] == "b" * 6000
    res = client.patch(f"{URL}/wide", json={"body": "changed"}, headers=world["hdr"])
    assert res.status_code == 200 and res.json()["shortcut"] == "s" * 300


# ── search and pages ─────────────────────────────────────────────────────────
def test_search_reads_shortcut_and_text_and_takes_wildcards_as_text(client, world):
    _create(client, world["hdr"], shortcut="/sale", body="50% off")
    _create(client, world["hdr"], shortcut="/order_no", body="Your order")
    _create(client, world["hdr"], shortcut="/back", body="A back\\slash")
    assert _bodies(client, world["hdr"], search="%") == ["50% off"]
    assert _bodies(client, world["hdr"], search="_") == ["Your order"]
    assert _bodies(client, world["hdr"], search="\\") == ["A back\\slash"]
    assert _bodies(client, world["hdr"], search="SALE") == ["50% off"]
    assert _bodies(client, world["hdr"], search="your ORDER") == ["Your order"]
    assert _bodies(client, world["hdr"], search="nothing") == []
    assert _bodies(client, world["hdr"], search="\x00") == []
    assert len(_bodies(client, world["hdr"], search="  ")) == 3


def test_pages(client, world):
    for i in range(5):
        _create(client, world["hdr"], shortcut=f"/{i}", body=f"b{i}")
    _create(client, world["hdr"], body="no shortcut comes last")
    first = client.get(URL, params={"pageSize": 4}, headers=world["hdr"]).json()
    assert set(first) == {"items", "total", "page", "pageSize"}
    assert (first["total"], first["page"], first["pageSize"]) == (6, 0, 4)
    assert client.get(URL, headers=world["hdr"]).json()["pageSize"] == 50
    assert [i["body"] for i in first["items"]] == ["b0", "b1", "b2", "b3"]
    assert _bodies(client, world["hdr"], page=1, pageSize=4) == ["b4", "no shortcut comes last"]
    assert _bodies(client, world["hdr"], page=2, pageSize=4) == []
    assert client.get(URL, params={"pageSize": 100}, headers=world["hdr"]).status_code == 200
    assert _bodies(client, world["hdr"], page=1_000_000, pageSize=100) == []
    for bad in ({"pageSize": 101}, {"pageSize": 0}, {"page": -1}, {"page": 1_000_001}, {"page": 10**18}):
        _error(client.get(URL, params=bad, headers=world["hdr"]), 422, "invalid_request")


# ── one shortcut, one quick reply ────────────────────────────────────────────
def test_a_shortcut_in_use_is_409_and_letter_case_is_ignored(client, world):
    first = _create(client, world["hdr"], shortcut="/Hi", body="First")
    second = _create(client, world["hdr"], shortcut="/other", body="Second")
    for taken in ("/Hi", "/hi", " /HI "):
        _error(client.post(URL, json={"shortcut": taken, "body": "x"}, headers=world["hdr"]), 409, "shortcut_in_use")
        res = client.patch(f"{URL}/{second['id']}", json={"shortcut": taken, "body": "x"}, headers=world["hdr"])
        _error(res, 409, "shortcut_in_use")
    assert client.get(f"{URL}/{second['id']}", headers=world["hdr"]).json() == second
    own = client.patch(f"{URL}/{first['id']}", json={"shortcut": "/HI"}, headers=world["hdr"])
    assert own.status_code == 200 and own.json()["shortcut"] == "/HI"


def test_one_leading_slash_does_not_make_another_shortcut(client, world):
    first = _create(client, world["hdr"], shortcut="/hi", body="First")
    for taken in ("hi", "HI", "/Hi"):
        _error(client.post(URL, json={"shortcut": taken, "body": "x"}, headers=world["hdr"]), 409, "shortcut_in_use")
        res = client.post(
            f"/omnichannel/workspaces/{world['ws']}/quick-replies",
            headers=_auth(client), json={"shortcut": taken, "body": "x"},
        )
        assert res.status_code == 409 and res.json()["detail"] == "That shortcut is already in use."
    _create(client, world["hdr"], shortcut="bye", body="Second")
    _error(client.post(URL, json={"shortcut": "/bye", "body": "x"}, headers=world["hdr"]), 409, "shortcut_in_use")
    # Only one slash is left out, and the shortcut is stored as typed.
    assert _create(client, world["hdr"], shortcut="//hi", body="Third")["shortcut"] == "//hi"
    own = client.patch(f"{URL}/{first['id']}", json={"shortcut": "hi"}, headers=world["hdr"])
    assert own.status_code == 200 and own.json()["shortcut"] == "hi"


def test_the_import_finds_the_shortcut_with_or_without_its_slash(session_factory):
    from modules.omnichannel.models import QuickReply
    from modules.omnichannel.services.migration_writer import MigrationWriter

    ws = _default_workspace_id(session_factory)
    db = session_factory()
    db.add(QuickReply(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, shortcut="/hi", body="Present"))
    db.commit()
    writer = MigrationWriter(
        db, tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, thread_open_status_id=None,
        initial_lifecycle_status_id=None, lifecycle_map={}, source_field_defs={},
    )
    assert writer.write_quick_reply("Hi", "Imported") == "update"
    assert [(q.shortcut, q.body) for q in db.query(QuickReply).filter_by(workspace_id=ws)] == [("/hi", "Present")]
    db.close()


def test_the_screen_and_the_key_share_the_rule(client, world):
    _create(client, world["hdr"], shortcut="/Hi", body="From the key")
    res = client.post(
        f"/omnichannel/workspaces/{world['ws']}/quick-replies",
        headers=_auth(client), json={"shortcut": "/hi", "body": "From the screen"},
    )
    assert res.status_code == 409


def test_the_losing_request_of_a_race_is_a_conflict(session_factory, monkeypatch):
    """The check passed, then the database refused the second row."""
    from modules.omnichannel.schemas import QuickReplyCreate, QuickReplyUpdate
    from modules.omnichannel.services.message_service import MessageService, ShortcutConflict

    ws = _default_workspace_id(session_factory)
    db = session_factory()
    service = MessageService(db)
    row = service.create_quick_reply(ws, DEFAULT_TENANT_ID, QuickReplyCreate(shortcut="/a", body="a"))

    def refuse():
        raise IntegrityError("write", {}, Exception("duplicate key value"))

    monkeypatch.setattr(db, "commit", refuse)
    with pytest.raises(ShortcutConflict):
        service.create_quick_reply(ws, DEFAULT_TENANT_ID, QuickReplyCreate(shortcut="/b", body="b"))
    with pytest.raises(ShortcutConflict):
        service.update_quick_reply(row.id, ws, DEFAULT_TENANT_ID, QuickReplyUpdate(shortcut="/b"))
    db.close()


# ── one row, both sides ──────────────────────────────────────────────────────
def test_one_row_changed_from_both_sides(client, world):
    screen, staff = f"/omnichannel/workspaces/{world['ws']}/quick-replies", _auth(client)
    item = _create(client, world["hdr"], shortcut="/hi", body="Hello", createdByRef="staff:1")
    url = f"{URL}/{item['id']}"
    # The screens' and the embed's read keeps its shape.
    assert client.get(screen, headers=staff).json() == [
        {"id": item["id"], "workspaceId": world["ws"], "shortcut": "/hi", "body": "Hello"}
    ]
    res = client.patch(f"{screen}/{item['id']}", json={"body": "From the screen"}, headers=staff)
    assert res.status_code == 200, res.text
    assert client.patch(url, json={"shortcut": "/hey"}, headers=world["hdr"]).status_code == 200
    seen = client.get(url, headers=world["hdr"]).json()
    assert (seen["shortcut"], seen["body"], seen["createdByRef"]) == ("/hey", "From the screen", "staff:1")
    assert client.get(screen, headers=staff).json()[0]["shortcut"] == "/hey"
    assert client.delete(f"{screen}/{item['id']}", headers=staff).status_code == 204
    _error(client.patch(url, json={"body": "x"}, headers=world["hdr"]), 404, "not_found")


# ── the migration and the race, on a real Postgres ───────────────────────────
PG_URL = os.environ.get("TEST_POSTGRES_URL")
BEFORE = "20261228_0600_omni_key_items"
needs_pg = pytest.mark.skipif(not PG_URL, reason="TEST_POSTGRES_URL unset (CI has no Postgres)")


@pytest.fixture
def pg(monkeypatch):
    """A database of its own, stopped before this change, with present rows."""
    from alembic import command
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import make_url

    from app.module_platform.migrations import run_module_migrations

    name = f"t542_{uuid.uuid4().hex[:10]}"
    admin = create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(make_url(PG_URL).set(database=name))
    try:
        upgrade = command.upgrade
        with monkeypatch.context() as m:
            m.setattr(command, "upgrade", lambda cfg, _rev: upgrade(cfg, BEFORE))
            run_module_migrations(engine, "omnichannel")
        with engine.begin() as c:
            for ws in ("w1", "w2"):
                c.execute(text(
                    "INSERT INTO app_omnichannel.workspaces (id, tenant_id, name, is_default, is_trashed)"
                    " VALUES (:w, 't', :w, false, false)"), {"w": ws})
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as c:
            c.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def _old_insert(engine, qid, ws, shortcut, minute=0):
    """An insert as the version before this change writes it."""
    from sqlalchemy import text

    with engine.begin() as c:
        c.execute(text(
            "INSERT INTO app_omnichannel.quick_replies (id, tenant_id, workspace_id, shortcut, body, created_at, updated_at)"
            " VALUES (:i, 't', :w, :s, 'text', timestamptz '2026-01-01 00:00Z' + make_interval(mins => :m),"
            " timestamptz '2026-01-01 00:00Z')"),
            {"i": qid, "w": ws, "s": shortcut, "m": minute})


def _rows(engine):
    from sqlalchemy import text

    with engine.connect() as c:
        return [tuple(r) for r in c.execute(text(
            "SELECT id, workspace_id, shortcut, body, created_at, updated_at"
            " FROM app_omnichannel.quick_replies ORDER BY id"))]


@needs_pg
def test_the_migration_keeps_every_present_row_and_then_refuses_new_duplicates(pg):
    from sqlalchemy import text
    from sqlalchemy.orm import sessionmaker

    from app.module_platform.migrations import run_module_migrations
    from modules.omnichannel.schemas import QuickReplyCreate, QuickReplyUpdate
    from modules.omnichannel.services.message_service import MessageService, ShortcutConflict

    _old_insert(pg, "a", "w1", "/Hi", 1)
    _old_insert(pg, "b", "w1", "/hi", 2)
    _old_insert(pg, "c", "w1", "HI", 3)
    _old_insert(pg, "d", "w2", "/hi")
    _old_insert(pg, "e", "w1", None)
    _old_insert(pg, "f", "w1", None)
    _old_insert(pg, "g", "w1", os.urandom(6000).hex())  # longer than an index entry may be
    before = _rows(pg)
    run_module_migrations(pg, "omnichannel")
    assert _rows(pg) == before

    # The version before this change still writes, and cannot add a duplicate.
    _old_insert(pg, "h", "w1", "/new")
    for taken in ("/NEW", "new"):
        with pytest.raises(IntegrityError):
            _old_insert(pg, "i", "w1", taken)
    with pg.connect() as c:
        assert [r[0] for r in c.execute(text(
            "SELECT id FROM app_omnichannel.quick_replies WHERE shortcut_duplicate ORDER BY id"))] == ["b", "c"]

    db = sessionmaker(bind=pg)()
    service = MessageService(db)
    # A present duplicate can be edited as before; its shortcut stays taken.
    edited = service.update_quick_reply("b", "w1", "t", QuickReplyUpdate(shortcut="/hi", body="edited"))
    assert (edited.shortcut, edited.body) == ("/hi", "edited")
    service.delete_quick_reply("a", "w1", "t")
    with pytest.raises(ShortcutConflict):
        service.create_quick_reply("w1", "t", QuickReplyCreate(shortcut="/hI", body="x"))
    # With a shortcut of its own it is held to the rule like any other row.
    service.update_quick_reply("b", "w1", "t", QuickReplyUpdate(shortcut="/free"))
    db.close()
    with pytest.raises(IntegrityError):
        _old_insert(pg, "j", "w1", "/FREE")


@needs_pg
def test_a_database_built_without_migrations_has_the_same_rule(pg):
    """The install hook marks duplicates once, and may run at every start."""
    from sqlalchemy import text

    from app.module_platform.migrations import run_module_migrations
    from modules.omnichannel.bootstrap import create_schema_and_tables

    def shape():
        with pg.connect() as c:
            index = c.execute(text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_quick_replies_workspace_shortcut'")).scalar()
            marked = [r[0] for r in c.execute(text(
                "SELECT id FROM app_omnichannel.quick_replies WHERE shortcut_duplicate ORDER BY id"))]
            columns = [tuple(r) for r in c.execute(text(
                "SELECT column_name, data_type, character_maximum_length, is_nullable, column_default"
                " FROM information_schema.columns WHERE table_schema = 'app_omnichannel'"
                " AND table_name = 'quick_replies' ORDER BY column_name"))]
        return index, marked, columns

    _old_insert(pg, "a", "w1", "/Hi", 1)
    _old_insert(pg, "b", "w1", "hi", 2)
    create_schema_and_tables(pg)
    built = shape()
    assert built[0] and built[1] == ["b"]
    create_schema_and_tables(pg)
    assert shape() == built
    run_module_migrations(pg, "omnichannel")
    assert shape() == built

    with pg.begin() as c:
        c.execute(text("DROP INDEX app_omnichannel.uq_quick_replies_workspace_shortcut"))
        c.execute(text(
            "ALTER TABLE app_omnichannel.quick_replies DROP COLUMN created_by_ref, DROP COLUMN shortcut_duplicate"))
        c.execute(text(f"UPDATE app_omnichannel.alembic_version_omnichannel SET version_num = '{BEFORE}'"))
    run_module_migrations(pg, "omnichannel")
    assert shape() == built


@needs_pg
def test_two_requests_at_the_same_moment_make_one_row(pg, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from app.module_platform.migrations import run_module_migrations
    from modules.omnichannel.schemas import QuickReplyCreate
    from modules.omnichannel.services.message_service import MessageService, ShortcutConflict

    run_module_migrations(pg, "omnichannel")
    factory = sessionmaker(bind=pg)
    both_checked = threading.Barrier(2, timeout=20)
    check = MessageService._shortcut_taken

    def checked(self, *args, **kwargs):
        taken = check(self, *args, **kwargs)
        both_checked.wait()
        return taken

    monkeypatch.setattr(MessageService, "_shortcut_taken", checked)
    outcomes = []

    def create(shortcut):
        db = factory()
        try:
            MessageService(db).create_quick_reply("w1", "t", QuickReplyCreate(shortcut=shortcut, body="x"))
            outcomes.append("created")
        except ShortcutConflict:
            outcomes.append("conflict")
        except Exception as exc:  # noqa: BLE001 - reported by the assert below
            outcomes.append(repr(exc))
        finally:
            db.close()

    threads = [threading.Thread(target=create, args=(s,)) for s in ("/Race", "race")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(outcomes) == ["conflict", "created"]
    assert len(_rows(pg)) == 1
