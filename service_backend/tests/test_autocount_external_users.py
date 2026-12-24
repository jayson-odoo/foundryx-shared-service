"""AUTOCOUNT-USERS-SS - the AutoCount ``Users`` table as a master (``external_user``).

UAC: ``documentation/plans/autocount/autocount-users-acceptance-criteria.md``.

Every row here is made up. The secret columns of the fake book exist only so
the tests can prove they are never read.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app.models import DEFAULT_TENANT_ID
from app.models.background_job import JOB_DONE, BackgroundJob
from modules.autocount.canonical.masters import (
    ENTITY_USER,
    MASTER_ENTITIES,
    NO_DELETION_ENTITY_TYPES,
    CanonicalUser,
)
from modules.autocount.mapping import (
    ENTITY_PROFILES,
    SCOPE_HEADER,
    MappingEngine,
    MappingRow,
    flat_profile,
)
from modules.autocount.mapping_catalog import accepted_field_names, required_field_names
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    ETL_STATUS_DRAFT,
    STAGED,
    STAGED_PUSHED,
    AcEntityConfig,
    AcFieldMapping,
    AcStagedRecord,
)
from modules.autocount.presets import (
    SQL_MASTER_PRESETS,
    is_plain_users_query,
    list_mapping_presets,
)
from modules.autocount.services.company_service import CompanyService
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES
from modules.autocount.services.sync_service import CANONICAL_MODELS
from modules.autocount.sinks_sorento import (
    CONTRACT_GATED_ENTITIES,
    EXTERNAL_USERS_CONTRACT_VERSION,
    PUSH_REFUSES_LOGGING_FALLBACK,
    ContractVersion,
    SorentoContractInfo,
    SorentoSink,
    sorento_supports_entity,
)
from modules.autocount.sql_source.guard import assert_select_only
from modules.autocount.sql_source.runtime import RUNTIME

from tests.test_autocount_etl_task_routes import (
    Consumer,
    _auth,
    _clean_runtime,  # noqa: F401 - autouse
    _company,
    _connection,
)

PRESET = SQL_MASTER_PRESETS[ENTITY_USER]
COLUMNS = ["UserID", "UserName", "Department", "EmailAddress", "IsActive", "Guid"]
SECRETS = ["Passwd", "Signature", "StorePassword"]
GUID = "00000000-0000-4000-8000-000000000001"

# (book, CRM company code, number of users) - one per connected company.
BOOKS = [("BOOK_ONE", "ONE", 158), ("BOOK_TWO", "TWO", 55)]


def _row(**overrides) -> Dict[str, Any]:
    return {
        "UserID": " Ann01 ", "UserName": "Ann Example", "Department": "Sales",
        "EmailAddress": "ann@example.com", "IsActive": "T", "Guid": GUID, **overrides,
    }


def _map(row: Dict[str, Any], database_name: str = "BOOK_ONE"):
    rows = [
        MappingRow(
            spec.source_path, spec.canonical_field, spec.transform, SCOPE_HEADER,
            is_required=spec.canonical_field in required_field_names(ENTITY_USER),
        )
        for spec in PRESET.rows
    ]
    return MappingEngine(
        rows, entity_type=ENTITY_USER,
        profile=flat_profile(ENTITY_USER, list(PRESET.key_columns)),
        database_name=database_name,
    ).map_document(row)


# ── registration ─────────────────────────────────────────────────────────────


def test_registered_in_every_catalogue():
    assert ENTITY_USER == "external_user"
    for catalogue in (MASTER_ENTITIES, ETL_ENTITY_TYPES, ENTITY_PROFILES, CANONICAL_MODELS):
        assert ENTITY_USER in catalogue
    assert CANONICAL_MODELS[ENTITY_USER] is CanonicalUser
    assert accepted_field_names(ENTITY_USER) == {
        "login", "display_name", "department", "email", "is_active", "external_guid",
    }
    assert required_field_names(ENTITY_USER) == {"login", "is_active"}


# ── AU-01: the canonical shape ───────────────────────────────────────────────


def test_a_user_maps_to_the_exact_wire_record():
    record = _map(_row()).record
    assert record.sink_payload() == {
        "source_ref": "BOOK_ONE:Ann01",
        "system": "autocount",
        "login": "Ann01",  # trimmed, case kept
        "display_name": "Ann Example",
        "department": "Sales",
        "email": "ann@example.com",
        "is_active": True,
        "external_guid": GUID,
    }


@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_optional_values_are_none_and_never_lose_the_user(blank):
    mapped = _map(_row(UserName=blank, Department=blank, EmailAddress=blank, Guid=blank))
    assert not mapped.errors
    record = mapped.record
    assert (record.email, record.display_name, record.department, record.external_guid) == (None,) * 4
    assert set(record.sink_payload()) == {"source_ref", "system", "login", "is_active"}


@pytest.mark.parametrize("flag,expected", [("T", True), ("F", False)])
def test_the_active_flag_is_a_flag_not_a_filter(flag, expected):
    assert _map(_row(IsActive=flag)).record.sink_payload()["is_active"] is expected


# ── AU-06 / AU-07: identity ──────────────────────────────────────────────────


def test_a_renamed_user_keeps_its_login_and_reference():
    before, after = _map(_row()).record, _map(_row(UserName="Ann Renamed")).record
    assert (after.login, after.source_ref) == (before.login, before.source_ref)
    assert after.display_name != before.display_name


def test_the_same_user_id_in_two_companies_is_two_records():
    one, two = _map(_row(), "BOOK_ONE").record, _map(_row(), "BOOK_TWO").record
    assert one.login == two.login
    assert {one.source_ref, two.source_ref} == {"BOOK_ONE:Ann01", "BOOK_TWO:Ann01"}


# ── AU-02: the preset ────────────────────────────────────────────────────────


@pytest.mark.parametrize("book", [b[0] for b in BOOKS])
def test_the_preset_reads_six_columns_of_the_companys_own_users_table(book):
    [preset] = list_mapping_presets(ENTITY_USER, book)
    query = preset["headerQuery"]
    assert_select_only(query)
    selected = re.fullmatch(rf"SELECT (.+) FROM {book}\.dbo\.Users AS u", query).group(1)
    assert [part.strip() for part in selected.split(",")] == [f"u.{c}" for c in COLUMNS]
    assert preset["keyColumns"] == ["UserID"]
    assert preset["lineQuery"] is None and preset["watermarkColumn"] is None


def test_the_preset_never_selects_a_secret_column():
    text = PRESET.query.lower()
    assert "*" not in text
    for secret in SECRETS:
        assert secret.lower() not in text
    assert {row.source_path for row in PRESET.rows} == set(COLUMNS)


# ── AU-08: the gate ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("version,entities,open_", [
    ("2.24", ["external_user"], False),
    ("2.25", ["brands"], False),
    ("2.25", ["external_user"], True),
    ("2.31", ["external_user"], True),
])
def test_the_door_needs_the_version_and_the_advertised_name(version, entities, open_):
    assert sorento_supports_entity(
        ENTITY_USER, contract_version=ContractVersion.parse(version), contract_entities=entities,
    ) is open_


def test_the_gate_is_wired_everywhere():
    assert CONTRACT_GATED_ENTITIES[ENTITY_USER] == (EXTERNAL_USERS_CONTRACT_VERSION, "external_user")
    assert sorento_supports_entity(ENTITY_USER) is False
    assert ENTITY_USER in PUSH_REFUSES_LOGGING_FALLBACK
    assert ENTITY_USER in NO_DELETION_ENTITY_TYPES
    assert (
        CompanyService._CONTRACT_GATE_REQUIRED_VERSIONS[ENTITY_USER]
        == EXTERNAL_USERS_CONTRACT_VERSION
    )


# ── end to end, over two fake books ──────────────────────────────────────────


def _users_engine(count: int) -> sa.engine.Engine:
    engine = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE Users (UserID TEXT PRIMARY KEY, UserName TEXT, Department TEXT, "
            "EmailAddress TEXT, IsActive TEXT, Guid TEXT, Passwd TEXT, Signature TEXT, "
            "StorePassword TEXT)"
        )
        for i in range(count):
            conn.exec_driver_sql(
                "INSERT INTO Users VALUES (?, ?, ?, ?, ?, ?, 'NEVER-READ', 'NEVER-READ', 'NEVER-READ')",
                # Every third user is inactive; every e-mail is empty, like the live books.
                (f"User{i:03d}", f"Person {i}", None, "", "F" if i % 3 == 0 else "T", f"guid-{i}"),
            )
    return engine


@pytest.fixture
def crm(monkeypatch) -> Consumer:
    import modules.autocount.services.company_service as company_module
    from modules.autocount.sinks_sorento import sorento_sink_from_connection as real

    recorder = Consumer()
    monkeypatch.setattr(
        company_module, "sorento_sink_from_connection",
        lambda config, credentials, **kwargs: real(
            config, credentials, **{**kwargs, "transport": recorder.transport}
        ),
    )
    _advertise(monkeypatch, "2.25", ["external_user"])
    return recorder


def _advertise(monkeypatch, version: str, entities: List[str]) -> None:
    info = SorentoContractInfo(version=ContractVersion.parse(version), entities=entities)
    monkeypatch.setattr(SorentoSink, "fetch_contract_detail", lambda self: info)


@pytest.fixture
def books(session_factory):
    """Both companies, each with its own SQL connection and its own book."""
    db = session_factory()
    crm_conn = _connection(db, "sorento", {"baseUrl": "https://crm.example.com"}, {"apiKey": "k"})
    rigs = {}
    for book, code, count in BOOKS:
        sql_conn = _connection(
            db, "sql_database",
            {"dbType": "postgresql", "host": "db.example.com", "port": "5432",
             "database": book, "username": "readonly"},
            {"password": "not-a-real-one"},
        )
        engine = _users_engine(count)
        RUNTIME.put_engine(sql_conn.id, engine)
        company = _company(db, database_name=book)
        CompanyService(db).set_sink_target(
            DEFAULT_TENANT_ID, company.id, sink_impl="sorento",
            sink_connection_id=crm_conn.id, sorento_company_code=code,
        )
        rigs[book] = (company.id, sql_conn.id, engine)
    db.close()
    return rigs


def _url(company_id: str, suffix: str = "") -> str:
    return f"/autocount/companies/{company_id}/entities/{ENTITY_USER}/etl-task{suffix}"


def _save(client, books, book: str, query: str = "", **overrides):
    company_id, connection_id, _engine = books[book]
    [preset] = list_mapping_presets(ENTITY_USER, book)
    # The fake book is SQLite, which has no three-part table names.
    query = query or preset["headerQuery"].replace(f"{book}.dbo.Users", "Users")
    return client.put(_url(company_id), headers=_auth(client), json={"sourceConfig": {
        "connectionId": connection_id, "query": query, "keyColumns": preset["keyColumns"],
        "watermarkColumn": None, "comparedColumns": [], "incrementalMinutes": 60,
        "reconcileMode": "dailyAt", "reconcileAt": "02:00", **overrides,
    }})


def _config(db, company_id: str) -> AcEntityConfig:
    return db.query(AcEntityConfig).filter_by(company_id=company_id, entity_type=ENTITY_USER).one()


def _activate_and_run(client, session_factory, company_id: str) -> Dict[str, Any]:
    db = session_factory()
    _config(db, company_id).etl_status = ETL_STATUS_ACTIVE
    db.commit()
    response = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert response.status_code == 200, response.text
    job = db.get(BackgroundJob, response.json()["jobId"])
    result, status = dict(job.result_json or {}), job.status
    db.close()
    return {**result, "jobStatus": status}


def _staged(db, company_id: str) -> List[AcStagedRecord]:
    return db.query(AcStagedRecord).filter_by(company_id=company_id, entity_type=ENTITY_USER).all()


def _sent(crm: Consumer) -> List[Dict[str, Any]]:
    return [r for request in crm.requests for r in request["json"].get("records", [])]


def test_the_first_save_seeds_the_mapping_and_stays_a_draft(client, session_factory, books):
    company_id = books["BOOK_ONE"][0]
    response = _save(client, books, "BOOK_ONE")
    assert response.status_code == 200, response.text
    db = session_factory()
    assert _config(db, company_id).etl_status == ETL_STATUS_DRAFT
    rows = db.query(AcFieldMapping).filter_by(company_id=company_id, entity_type=ENTITY_USER).all()
    assert {(r.source_path, r.canonical_field) for r in rows} == {
        ("UserID", "login"), ("UserName", "display_name"), ("Department", "department"),
        ("EmailAddress", "email"), ("IsActive", "is_active"), ("Guid", "external_guid"),
    }
    assert all(r.is_enabled for r in rows)
    # A second save never re-seeds over the operator's own rows.
    next(r for r in rows if r.canonical_field == "department").is_enabled = False
    db.commit()
    assert _save(client, books, "BOOK_ONE").status_code == 200
    db.expire_all()
    rows = db.query(AcFieldMapping).filter_by(company_id=company_id, entity_type=ENTITY_USER).all()
    assert len(rows) == 6 and sum(not r.is_enabled for r in rows) == 1
    db.close()


@pytest.mark.parametrize("query", [
    "SELECT * FROM Users",
    "SELECT UserID, IsActive, Signature FROM Users",
    # An alias must not smuggle a secret in under an allowed name.
    "SELECT UserID, Passwd AS UserName, IsActive FROM Users",
    "SELECT UserID, Passwd UserName, IsActive FROM Users",
    "SELECT UserID, UPPER(StorePassword) AS Department, IsActive FROM Users",
    "SELECT u.UserID, u.IsActive FROM (SELECT UserID, Passwd AS IsActive FROM Users) AS u",
    "SELECT UserID, IsActive FROM Users UNION SELECT Passwd, IsActive FROM Users",
    # Every user arrives, and only from the company's own book.
    "SELECT UserID, IsActive FROM Users WHERE IsActive = 'T'",
    "SELECT UserID, IsActive FROM BOOK_TWO.dbo.Users",
])
def test_any_query_but_a_plain_read_of_the_known_columns_never_runs(
    client, session_factory, books, monkeypatch, query,
):
    import modules.autocount.services.etl_service as etl_module

    ran: List[str] = []
    monkeypatch.setattr(etl_module, "run_preview", lambda _e, statement, **_k: ran.append(statement))
    response = _save(client, books, "BOOK_ONE", query=query)
    assert response.status_code == 422, response.text
    assert "Use the preset query" in response.text
    assert ran == []
    db = session_factory()
    assert db.query(AcEntityConfig).filter_by(entity_type=ENTITY_USER).count() == 0
    db.close()


@pytest.mark.parametrize("book", [b[0] for b in BOOKS])
def test_the_preset_query_itself_is_accepted(book):
    [preset] = list_mapping_presets(ENTITY_USER, book)
    assert is_plain_users_query(preset["headerQuery"], book)
    assert is_plain_users_query(preset["headerQuery"].lower().replace(" from", "\n  from"), book)
    assert not is_plain_users_query(preset["headerQuery"], "ANOTHER_BOOK")


def test_a_bracketed_book_name_is_accepted():
    assert is_plain_users_query("SELECT UserID, IsActive FROM [BOOK-1].dbo.Users", "BOOK-1")
    assert not is_plain_users_query("SELECT UserID, IsActive FROM [BOOK-2].dbo.Users", "BOOK-1")


@pytest.mark.parametrize("key", [["UserName"], ["UserID", "UserName"]])
def test_the_key_is_always_the_user_id(client, books, key):
    """Any other key would give a renamed user a new reference."""
    response = _save(client, books, "BOOK_ONE", keyColumns=key)
    assert response.status_code == 422
    assert "Use UserID as the only key" in response.text


@pytest.mark.parametrize("change", [
    {"query": "SELECT UserID, Passwd AS UserName, IsActive FROM Users"},
    {"keyColumns": ["UserName"]},
    {"watermarkColumn": "UserName"},
])
def test_a_task_changed_behind_the_editor_never_runs(client, session_factory, books, crm, change):
    company_id = books["BOOK_ONE"][0]
    assert _save(client, books, "BOOK_ONE").status_code == 200
    db = session_factory()
    config = _config(db, company_id)
    config.source_config = {**config.source_config, **change}
    db.commit()
    db.close()
    _activate_and_run(client, session_factory, company_id)
    db = session_factory()
    assert _staged(db, company_id) == []
    db.close()
    assert _sent(crm) == []


def test_a_watermark_is_refused_so_every_run_reads_the_whole_list(client, books):
    """A watermarked task takes the paged path, which stages deletes."""
    response = _save(client, books, "BOOK_ONE", watermarkColumn="Department")
    assert response.status_code == 422
    assert "whole user list" in response.text


def test_the_review_tab_warns_until_the_name_is_advertised(client, books, crm, monkeypatch):
    company_id = books["BOOK_ONE"][0]
    assert _save(client, books, "BOOK_ONE").json()["contractGate"] is None
    for version, entities in (("2.24", ["external_user"]), ("2.25", ["brands"])):
        _advertise(monkeypatch, version, entities)
        gate = client.get(_url(company_id), headers=_auth(client)).json()["contractGate"]
        assert gate["entity"] == ENTITY_USER and gate["requiredVersion"] == 2.25


@pytest.mark.parametrize("book,code,count", BOOKS)
def test_every_user_of_the_book_arrives(client, session_factory, books, crm, book, code, count):
    company_id = books[book][0]
    assert _save(client, books, book).status_code == 200
    result = _activate_and_run(client, session_factory, company_id)
    assert result["jobStatus"] == JOB_DONE and result["pushed"] == count

    sent = _sent(crm)
    assert len(sent) == count == len({r["login"] for r in sent})
    assert sum(not r["is_active"] for r in sent) == len(range(0, count, 3))
    assert {r["source_ref"].split(":")[0] for r in sent} == {book}
    assert {request["path"] for request in crm.requests} == {"/api/v1/external/ingest/external_user"}
    assert {request["json"]["companyCode"] for request in crm.requests} == {code}

    db = session_factory()
    staged = _staged(db, company_id)
    assert len(staged) == count and {s.status for s in staged} == {STAGED_PUSHED}
    everything = json.dumps([[s.raw_json, s.canonical_json] for s in staged] + sent)
    assert "NEVER-READ" not in everything
    db.close()


@pytest.mark.parametrize("version,entities", [("2.24", ["external_user"]), ("2.25", ["brands"])])
def test_gate_off_sends_nothing_and_keeps_the_rows(
    client, session_factory, books, crm, monkeypatch, version, entities,
):
    _advertise(monkeypatch, version, entities)
    company_id = books["BOOK_TWO"][0]
    assert _save(client, books, "BOOK_TWO").status_code == 200
    result = _activate_and_run(client, session_factory, company_id)
    assert result.get("errorCode") == "CONTRACT_GATE", result
    assert crm.requests == []
    db = session_factory()
    staged = _staged(db, company_id)
    assert len(staged) == 55 and {s.status for s in staged} == {STAGED}
    db.close()


def test_a_later_run_sends_only_the_change_and_never_a_delete(client, session_factory, books, crm):
    company_id, _conn, engine = books["BOOK_TWO"]
    assert _save(client, books, "BOOK_TWO").status_code == 200
    _activate_and_run(client, session_factory, company_id)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM Users WHERE UserID = 'User001'")
        conn.exec_driver_sql("UPDATE Users SET UserName = 'Renamed' WHERE UserID = 'User002'")
    crm.requests.clear()
    result = _activate_and_run(client, session_factory, company_id)
    assert result["vanished"] == 1
    # The other 53 did not change, so they are not sent again.
    assert [(r["login"], r["display_name"]) for r in _sent(crm)] == [("User002", "Renamed")]
    assert not [r for r in crm.requests if r["path"].endswith("/deletions")]
    db = session_factory()
    assert {s.op for s in _staged(db, company_id)} == {"upsert"}
    db.close()
