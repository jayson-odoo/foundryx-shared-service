"""The task-lifecycle HTTP surface + auto-push (plan 22 S2).

The six routes the phase-1 frontend contract pins
(``service_frontend/services/autocount-service.ts``):

    POST .../etl-task/{preview,activate,pause,resume,run}
    GET  .../etl-task/runs

plus the two EXISTING routes S2 widened (the ``sourceImpl`` switch and the
sink-target's ``sorentoCompanyCode``).

Every route gets happy path + 403 + cross-tenant 404 + its 409/422; the
activation matrix and the auto-push carry-over get their own sections. The
source database is an in-process SQLite bound through ``RUNTIME.put_engine``
and the consumer is an ``httpx.MockTransport`` - no socket anywhere.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app.models import DEFAULT_TENANT_ID, Role, User, UserStatus
from app.models.background_job import JOB_DONE, BackgroundJob
from app.models.connection import Connection
from app.models.tenant import Tenant
from app.repositories.permission_repository import PermissionRepository
from app.secrets import encrypt_secret
from app.security import hash_password
from modules.autocount.canonical.masters import ENTITY_CUSTOMER, ENTITY_SUPPLIER
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    ETL_STATUS_DRAFT,
    ETL_STATUS_PAUSED,
    SOURCE_IMPL_AUTOCOUNT_READ,
    STAGED,
    STAGED_PUSHED,
    AcCompany,
    AcDocFingerprint,
    AcEntityConfig,
    AcFieldMapping,
    AcRowHash,
    AcStagedRecord,
    AcSyncRun,
    AcWatermark,
)
from app.jobs.service import JobService
from modules.autocount.services.company_service import CompanyService
from modules.autocount.sync import AUTOCOUNT_SYNC
from modules.autocount.sql_source.runtime import RUNTIME
from app.models.integration_activity import IntegrationActivity

PASSWORD = "S3cret!Pa55"
DB_NAME = "AED_2024"
OTHER_TENANT = "tenant-other-etl-task"
CODE = "SRT"

QUERY = "SELECT acc_no, company_name, email, last_modified FROM debtor"
RESULT_COLUMNS = ["acc_no", "company_name", "email", "last_modified"]

ROWS = [
    ("300-A001", "Acme", "a@x.com", "2026-08-01 09:00:00"),
    ("300-A002", "Bolt", "b@x.com", "2026-08-02 09:00:00"),
]


# ── fixtures ─────────────────────────────────────────────────────────────────


def _auth(client, email="demo@example.com", password="demo1234") -> Dict[str, str]:
    response = client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _limited_user(db, keys: List[str], email: str) -> None:
    perms = PermissionRepository(db)
    role = Role(tenant_id=DEFAULT_TENANT_ID, name=f"Limited {email}", description="")
    role.permissions = [p for p in perms.list_all() if p.key in keys]
    db.add(role)
    db.flush()
    user = User(
        tenant_id=DEFAULT_TENANT_ID,
        email=email,
        password=hash_password("limited1234"),
        name="Limited",
        status=UserStatus.ACTIVE.value,
        email_verified_at=sa.func.now(),
    )
    user.roles = [role]
    db.add(user)
    db.commit()


def _other_tenant(db) -> None:
    if db.get(Tenant, OTHER_TENANT) is None:
        default_tenant = db.get(Tenant, DEFAULT_TENANT_ID)
        db.add(
            Tenant(
                id=OTHER_TENANT,
                slug="other-co-etl-task",
                name="Other Co",
                status_id=default_tenant.status_id,
            )
        )
        db.commit()


def _source_engine() -> sa.engine.Engine:
    engine = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE debtor (acc_no TEXT PRIMARY KEY, company_name TEXT, "
            "email TEXT, last_modified TEXT)"
        )
        for row in ROWS:
            conn.exec_driver_sql("INSERT INTO debtor VALUES (?, ?, ?, ?)", row)
    return engine


def _connection(db, provider: str, config, credentials, *, tenant_id=DEFAULT_TENANT_ID):
    conn = Connection(
        tenant_id=tenant_id,
        provider=provider,
        type="erp" if provider != "sorento" else "consumer",
        name=f"{provider} conn",
        config_json=config,
        credentials_json=encrypt_secret(credentials),
        is_active=True,
    )
    db.add(conn)
    db.commit()
    db.refresh(conn)
    db.expunge(conn)  # usable after the session closes
    return conn


def _company(db, *, tenant_id=DEFAULT_TENANT_ID, database_name=DB_NAME) -> AcCompany:
    api = _connection(
        db,
        "autocount",
        {"baseUrl": "https://ac.example.com", "userId": "ADMIN"},
        {"appId": "app-1", "password": "secret"},
        tenant_id=tenant_id,
    )
    company = AcCompany(
        tenant_id=tenant_id,
        connection_id=api.id,
        database_name=database_name,
        company_name="AED Sdn Bhd",
        name="AED",
        is_active=True,
    )
    db.add(company)
    db.flush()
    CompanyService(db).seed_company_defaults(tenant_id, company.id)
    db.commit()
    db.refresh(company)
    db.expunge(company)  # usable after the session closes
    return company


def _watermark_row(db, company, tenant_id=DEFAULT_TENANT_ID) -> AcWatermark:
    return (
        db.query(AcWatermark)
        .filter(
            AcWatermark.tenant_id == tenant_id,
            AcWatermark.company_id == company.id,
            AcWatermark.entity_type == ENTITY_CUSTOMER,
        )
        .one()
    )


def _config_row(db, company, tenant_id=DEFAULT_TENANT_ID) -> AcEntityConfig:
    return (
        db.query(AcEntityConfig)
        .filter(
            AcEntityConfig.tenant_id == tenant_id,
            AcEntityConfig.company_id == company.id,
            AcEntityConfig.entity_type == ENTITY_CUSTOMER,
        )
        .one()
    )


def _save_task(db, company, sql_conn, *, tenant_id=DEFAULT_TENANT_ID, **overrides):
    config = _config_row(db, company, tenant_id)
    config.source_impl = "sql_db"
    config.source_config = {
        "connectionId": sql_conn.id,
        "query": QUERY,
        "keyColumns": ["acc_no"],
        "watermarkColumn": "last_modified",
        "comparedColumns": [],
        "incrementalMinutes": 15,
        "reconcileMode": "dailyAt",
        "reconcileAt": "02:00",
        **overrides,
    }
    config.result_columns = list(RESULT_COLUMNS)
    db.commit()
    return config


FLAT_PATHS = {"code": "acc_no", "name": "company_name", "email": "email"}


def _map_customer(db, company, tenant_id=DEFAULT_TENANT_ID) -> None:
    """Re-point the SEEDED mapping rows at FLAT source paths (AC-22-09).

    ``seed_company_defaults`` already created a row per canonical field with
    the API path's nested paths (``Data.0.AccNo``); switching an entity to the
    DB source is a re-POINTING of those rows, not a second set - which is
    exactly what the unique key on (tenant, company, entity, scope, field)
    enforces.
    """
    rows = (
        db.query(AcFieldMapping)
        .filter(
            AcFieldMapping.tenant_id == tenant_id,
            AcFieldMapping.company_id == company.id,
            AcFieldMapping.entity_type == ENTITY_CUSTOMER,
        )
        .all()
    )
    for row in rows:
        path = FLAT_PATHS.get(row.canonical_field)
        if path is not None:
            row.source_path = path
        else:
            # Anything the DB query does not return (provenance/watermark rows
            # pointing at the vendor envelope) is disabled rather than left
            # reading a path that will always be absent.
            row.is_enabled = False
    db.commit()


class Consumer:
    """A scripted Sorento. ``script`` maps a path suffix to a responder."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.responder = self.created

    @staticmethod
    def created(body: Dict[str, Any]) -> httpx.Response:
        records = body.get("records") or []
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": len(records),
                    "updated": 0, "failed": 0, "retryable": 0,
                },
                "records": [
                    {"source_ref": r["source_ref"], "outcome": "created", "entity_id": "x"}
                    for r in records
                ],
            },
        )

    @property
    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            import json

            body = json.loads(request.content or b"{}")
            self.requests.append(
                {"path": request.url.path, "params": dict(request.url.params), "json": body}
            )
            return self.responder(body)

        return httpx.MockTransport(handle)


@pytest.fixture
def consumer(monkeypatch) -> Consumer:
    """Route every ``SorentoSink`` the resolver builds through one recorder."""
    import modules.autocount.services.company_service as company_module
    from modules.autocount.sinks_sorento import sorento_sink_from_connection as real

    rec = Consumer()

    def fake(config, credentials, *, entity_type, company_code=None, transport=None):
        return real(
            config,
            credentials,
            entity_type=entity_type,
            company_code=company_code,
            transport=rec.transport,
        )

    monkeypatch.setattr(company_module, "sorento_sink_from_connection", fake)
    return rec


@pytest.fixture(autouse=True)
def _clean_runtime():
    yield
    RUNTIME.dispose_all()


@pytest.fixture
def rig(session_factory):
    """A company with a saved DB task, mapped, pointed at Sorento."""
    db = session_factory()
    sql_conn = _connection(
        db,
        "sql_database",
        {
            "dbType": "postgresql",
            "host": "db.example.com",
            "port": "5432",
            "database": DB_NAME,
            "username": "readonly",
        },
        {"password": PASSWORD},
    )
    RUNTIME.put_engine(sql_conn.id, _source_engine())
    company = _company(db)
    sorento = _connection(
        db, "sorento", {"baseUrl": "https://sorento.example.com"}, {"apiKey": "k"}
    )
    CompanyService(db).set_sink_target(
        DEFAULT_TENANT_ID,
        company.id,
        sink_impl="sorento",
        sink_connection_id=sorento.id,
        sorento_company_code=CODE,
    )
    _save_task(db, company, sql_conn)
    _map_customer(db, company)
    db.commit()
    # Read the ids BEFORE the session closes - a detached instance cannot
    # refresh an attribute, and every test below only needs the ids.
    company_id, sql_connection_id = company.id, sql_conn.id
    db.close()
    yield company_id, sql_connection_id
    RUNTIME.dispose_all()


def _url(company_id: str, suffix: str = "") -> str:
    return f"/autocount/companies/{company_id}/entities/customer/etl-task{suffix}"


def _preview(client, company_id: str, headers: Dict[str, str] = None):
    """sprint-5/11 (AC-11-21/22) - ``POST .../etl-task/preview`` is now a
    202 job start; this starts it and (for a 202) immediately polls the
    job - under this suite's eager execution the job is ALREADY terminal by
    the time the POST returns, so ONE poll is enough. Returns the POLL
    response for a 202 (``{status, result: {task, preview}, error,
    taskError}``), or the POST response UNCHANGED for anything the
    pre-flight gate itself still rejects synchronously (409/404 - a task
    that cannot run at all, never a job row)."""
    headers = headers or _auth(client)
    response = client.post(_url(company_id, "/preview"), headers=headers)
    if response.status_code != 202:
        return response
    job_id = response.json()["jobId"]
    return client.get(f"/autocount/previews/{job_id}", headers=headers)


# ── PATCH .../entities/{entityType} - the sourceImpl switch (AC-22-08) ───────


def test_source_impl_switches_and_keeps_the_saved_query(client, session_factory, rig):
    company_id, _sql_id = rig
    url = f"/autocount/companies/{company_id}/entities/customer"
    body = client.patch(
        url, json={"sourceImpl": "autocount_read"}, headers=_auth(client)
    )
    assert body.status_code == 200, body.text
    assert body.json()["sourceImpl"] == "autocount_read"
    # The task survives - switching back must never discard a built query.
    task = client.get(_url(company_id), headers=_auth(client)).json()
    assert task["sourceConfig"]["query"] == QUERY


def test_switching_an_ACTIVE_task_to_the_api_path_pauses_it(client, session_factory, rig):
    """An active task means "scheduled runs push without approval". Leaving it
    active under a source that no longer runs it is a task that looks live and
    does nothing."""
    company_id, _sql_id = rig
    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    config.etl_status = ETL_STATUS_ACTIVE
    db.commit()
    db.close()

    client.patch(
        f"/autocount/companies/{company_id}/entities/customer",
        json={"sourceImpl": "autocount_read"},
        headers=_auth(client),
    )
    assert client.get(_url(company_id), headers=_auth(client)).json()["etlStatus"] == (
        ETL_STATUS_PAUSED
    )


def test_an_unknown_source_impl_is_a_422(client, rig):
    company_id, _sql_id = rig
    response = client.patch(
        f"/autocount/companies/{company_id}/entities/customer",
        json={"sourceImpl": "carrier_pigeon"},
        headers=_auth(client),
    )
    assert response.status_code == 422


# ── PATCH .../sink-target - the company anchor (Appendix A6) ─────────────────


def test_the_sorento_sink_requires_a_company_code_per_field(client, session_factory):
    db = session_factory()
    company = _company(db)
    sorento = _connection(
        db, "sorento", {"baseUrl": "https://sorento.example.com"}, {"apiKey": "k"}
    )
    db.close()
    response = client.patch(
        f"/autocount/companies/{company.id}/sink-target",
        json={"sinkImpl": "sorento", "sinkConnectionId": sorento.id},
        headers=_auth(client),
    )
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["fieldErrors"] == {
        "sorentoCompanyCode": (
            "Enter the Sorento company code this company delivers into."
        )
    }


def test_the_company_code_is_trimmed_stored_and_echoed(client, session_factory):
    db = session_factory()
    company = _company(db)
    sorento = _connection(
        db, "sorento", {"baseUrl": "https://sorento.example.com"}, {"apiKey": "k"}
    )
    db.close()
    response = client.patch(
        f"/autocount/companies/{company.id}/sink-target",
        json={
            "sinkImpl": "sorento",
            "sinkConnectionId": sorento.id,
            "sorentoCompanyCode": "  SRT  ",
        },
        headers=_auth(client),
    )
    assert response.status_code == 200, response.text
    assert response.json()["sorentoCompanyCode"] == "SRT"


def test_switching_to_logging_keeps_the_company_code(client, session_factory, rig):
    """Sprint-5/10 S6 (live-replay Finding 0) - REVERSED on purpose. The code
    used to be cleared with the sink target ("a code left behind would
    silently anchor a later switch back to Sorento at a company nobody
    re-chose"), but it is also the book's PUBLIC PULL identity: the pull
    delivery-mode gate and the public gateway's company resolution both key
    off it, so clearing it made a `logging`-sink company permanently unable
    to use pull at all. Only the push target (`sinkConnectionId`) is cleared
    now; switching BACK to Sorento still requires a code explicitly.
    `tests/test_s10_s6_logging_sink_pull.py` owns the end-to-end pin."""
    company_id, _sql_id = rig
    response = client.patch(
        f"/autocount/companies/{company_id}/sink-target",
        json={"sinkImpl": "logging"},
        headers=_auth(client),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sorentoCompanyCode"] == CODE
    assert body["sinkConnectionId"] is None


# ── POST .../etl-task/preview (AC-22-18) ────────────────────────────────────


def test_preview_dry_runs_the_initial_load_and_stamps_the_gate(client, rig, consumer):
    company_id, _sql_id = rig
    response = _preview(client, company_id)
    assert response.status_code == 200, response.text
    poll = response.json()
    assert poll["status"] == "done", poll
    body = poll["result"]
    assert body["preview"]["previewable"] is True
    assert body["preview"]["summary"]["created"] == 2
    assert [p["sourceRef"] for p in body["preview"]["predictions"]] == [
        f"{DB_NAME}:300-A001", f"{DB_NAME}:300-A002"
    ]
    assert body["task"]["lastPreviewAt"] is not None
    # It really was a DRY RUN - Sorento was asked, and asked to roll back.
    assert consumer.requests[0]["params"] == {"dry_run": "true"}
    assert consumer.requests[0]["json"]["companyCode"] == CODE


def test_preview_writes_nothing_local(client, session_factory, rig, consumer):
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    db = session_factory()
    assert db.query(AcStagedRecord).count() == 0
    assert db.query(AcSyncRun).count() == 0
    db.close()


def test_preview_stamps_the_failed_count_on_the_wire(client, rig, consumer):
    """S5 review SHOULD-FIX 4b: the preview stamps genuinely-``failed``
    separately from ``retryable`` - a completed dry run is not by itself
    proof the task is safe to activate."""
    company_id, _sql_id = rig

    def failing(body: Dict[str, Any]) -> httpx.Response:
        records = body.get("records") or []
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": 0, "updated": 0,
                    "failed": len(records), "retryable": 0,
                },
                "records": [
                    {"source_ref": r["source_ref"], "outcome": "failed",
                     "errors": {"email": "invalid"}}
                    for r in records
                ],
            },
        )

    consumer.responder = failing
    poll = _preview(client, company_id).json()
    assert poll["status"] == "done", poll
    assert poll["result"]["task"]["lastPreviewFailedCount"] == 2  # both ROWS failed


def test_preview_on_a_logging_sink_company_is_not_previewable(client, rig, consumer):
    company_id, _sql_id = rig
    client.patch(
        f"/autocount/companies/{company_id}/sink-target",
        json={"sinkImpl": "logging"},
        headers=_auth(client),
    )
    poll = _preview(client, company_id).json()
    assert poll["status"] == "done", poll
    body = poll["result"]
    assert body["preview"]["previewable"] is False
    # NOT stamped: a DB task auto-pushes, so activating one with nowhere to
    # push would run forever and deliver nothing.
    assert body["task"]["lastPreviewAt"] is None


def test_preview_409s_without_a_query_or_key_columns(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    config.source_config = {**config.source_config, "keyColumns": []}
    db.commit()
    db.close()
    assert client.post(
        _url(company_id, "/preview"), headers=_auth(client)
    ).status_code == 409


def test_an_anchor_422_is_a_TASK_level_error_carrying_its_code(client, rig, consumer):
    """Appendix A6: Sorento answers before it looks at a record, so this is
    never attributed to one."""
    consumer.responder = lambda _body: httpx.Response(
        422,
        json={
            "message": "Company 'SRT' was not found.",
            "detail": None,
            "code": "UNKNOWN_COMPANY",
        },
    )
    company_id, _sql_id = rig
    poll = _preview(client, company_id)
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed", body
    assert body["taskError"]["code"] == "UNKNOWN_COMPANY", body
    assert body["taskError"]["message"] == "Company 'SRT' was not found.", body
    assert body["error"] == "Company 'SRT' was not found.", body


def test_an_unreachable_consumer_is_a_502(client, rig, consumer):
    """sprint-5/11 (AC-11-21/22) - the preview is a job now, so what used
    to be an immediate 502 is a FAILED job with an operator-safe message -
    there is no synchronous HTTP status to carry the distinction on once
    the walk moved off-request."""
    consumer.responder = lambda _body: httpx.Response(500, json={"detail": "boom"})
    company_id, _sql_id = rig
    poll = _preview(client, company_id)
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed", body
    assert body["error"], body


def test_a_source_connect_failure_at_preview_fails_the_job_cleanly(client, session_factory, rig):
    """S2 review SHOULD-FIX 4: ``EtlService.preview_task`` only caught
    ``AutocountServiceError``, so ``SqlConnectError``/``SqlQueryError``/
    ``SqlTaskNotConfigured`` (raised while extracting from the SOURCE, not
    the consumer) escaped as an unhandled crash. sprint-5/11 - the preview
    is a job now: a connect failure fails the job with an operator-safe
    message (never a stack trace, never a credential), rather than the old
    synchronous 502 (there is no HTTP status to carry that distinction on
    once the walk moved off-request)."""
    company_id, sql_id = rig
    db = session_factory()
    conn = db.get(Connection, sql_id)
    # A host that cannot be reached: FOSS-22 refuses 127.0.0.1 before any
    # socket opens, so the failure is the host guard's operator sentence.
    # Either way the job must fail cleanly with no credential in the error.
    conn.config_json = {**conn.config_json, "host": "127.0.0.1", "port": "1"}
    db.commit()
    db.close()
    RUNTIME.evict(sql_id)  # drop the injected SQLite engine - force a REAL one

    poll = _preview(client, company_id)
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed", body
    assert PASSWORD not in poll.text
    assert "://" not in (body["error"] or "")


def test_a_query_the_source_rejects_at_preview_fails_the_job_cleanly(client, session_factory, rig):
    """The SAVED query is re-run at preview time - a table dropped AFTER save
    must surface as the source's own clean failure, not an unhandled crash
    (mirrors the ``/sql/preview`` route's ``SqlQueryError`` mapping; the
    preview is a job now, so this lands as a FAILED job, not a synchronous
    400)."""
    company_id, _sql_id = rig
    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    # A row edited straight into the JSON column - the save-time guard proved
    # what WAS saved, this proves what happens when the source has since
    # moved on (AC-22-03's "re-runs on the STORED query" rule).
    config.source_config = {
        **config.source_config,
        "query": "SELECT acc_no FROM table_that_no_longer_exists",
    }
    db.commit()
    db.close()

    poll = _preview(client, company_id)
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed", body
    assert body["error"], body


def test_a_cleared_connection_at_preview_fails_the_job_cleanly(client, session_factory, rig):
    """``SqlTaskNotConfigured`` (a stored ``connectionId`` no longer set) is
    a configuration problem, same class as the static guard - never an
    unhandled crash. ``_require_runnable`` only checks query/keyColumns, so
    a cleared connection reaches ``SqlDbSource`` itself; the preview is a
    job now, so this lands as a FAILED job, not a synchronous 422."""
    company_id, _sql_id = rig
    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    config.source_config = {**config.source_config, "connectionId": ""}
    db.commit()
    db.close()

    poll = _preview(client, company_id)
    assert poll.status_code == 200, poll.text
    body = poll.json()
    assert body["status"] == "failed", body
    assert body["error"], body


def test_sales_order_is_no_longer_the_not_yet_extractable_entity(client, session_factory, rig):
    """Plan 22 S5 (AC-22-24) closes the gap this test used to exercise:
    ``sales_order``/``purchase_order`` now have real ``mapping.ENTITY_PROFILES``
    entries, so ``_extract_and_map`` no longer 409s on them - it reaches the
    REAL document extraction path (and fails there for an unrelated reason -
    this fixture's saved task has no watermark/line-query config, which S5
    requires - never the generic "not yet extractable" guard)."""
    from modules.autocount.services.etl_service import EtlService, EtlStateError

    company_id, sql_id = rig
    db = session_factory()
    company = db.get(AcCompany, company_id)
    config = AcEntityConfig(
        tenant_id=DEFAULT_TENANT_ID,
        company_id=company_id,
        entity_type="sales_order",
        source_impl="sql_db",
        source_config={
            "connectionId": sql_id,
            "query": QUERY,
            "keyColumns": ["acc_no"],
            "watermarkColumn": None,
            "comparedColumns": [],
            "incrementalMinutes": 15,
            "reconcileMode": "dailyAt",
            "reconcileAt": "02:00",
        },
        result_columns=list(RESULT_COLUMNS),
    )
    db.add(config)
    db.commit()

    with pytest.raises(Exception) as excinfo:
        EtlService(db)._extract_and_map(DEFAULT_TENANT_ID, company, config, "sales_order")
    # NOT the "not yet extractable" 409 (mapping.UnknownEntityProfile /
    # EtlStateError with that exact message) - a document profile now exists.
    from modules.autocount.services.etl_service import EtlStateError as _EtlStateError

    if isinstance(excinfo.value, _EtlStateError):
        assert "not yet extractable" not in str(excinfo.value).lower()


def test_the_generic_unknown_profile_guard_still_exists_for_a_real_gap():
    """The guard ``_extract_and_map`` translates (``mapping.UnknownEntityProfile``
    -> a clean ``EtlStateError``, never an uncaught crash) is generic code -
    proven directly against a bogus entity key that genuinely has no profile,
    now that every real ``ETL_ENTITY_TYPES`` member does."""
    from modules.autocount.mapping import UnknownEntityProfile, flat_profile

    with pytest.raises(UnknownEntityProfile):
        flat_profile("not_a_real_entity", ["k"])


def test_preview_requires_sync_run_and_404s_cross_tenant(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    _other_tenant(db)
    theirs = _company(db, tenant_id=OTHER_TENANT, database_name="THEIRS")
    _limited_user(db, ["autocount.companies.read"], "nopreview@example.com")
    db.close()

    limited = _auth(client, "nopreview@example.com", "limited1234")
    assert client.post(_url(company_id, "/preview"), headers=limited).status_code == 403
    assert client.post(
        _url(theirs.id, "/preview"), headers=_auth(client)
    ).status_code == 404


# ── POST .../etl-task/activate (AC-22-18) ───────────────────────────────────


def _activate(client, company_id):
    return client.post(_url(company_id, "/activate"), headers=_auth(client))


def test_activate_is_refused_until_a_preview_succeeded(client, rig):
    company_id, _sql_id = rig
    response = _activate(client, company_id)
    assert response.status_code == 409, response.text
    assert "preview" in response.json()["detail"].lower()


def test_activate_is_refused_without_a_sorento_company_code(
    client, session_factory, rig, consumer
):
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    db = session_factory()
    company = db.get(AcCompany, company_id)
    company.sorento_company_code = None
    db.commit()
    db.close()
    response = _activate(client, company_id)
    assert response.status_code == 409
    assert "company code" in response.json()["detail"].lower()


def test_activate_is_refused_when_the_preview_reported_failed_rows(
    client, rig, consumer
):
    """S5 review SHOULD-FIX 4b: a preview that COMPLETES is not the same as
    one that PASSED - a genuinely-failed row must block activation."""
    company_id, _sql_id = rig

    def failing(body: Dict[str, Any]) -> httpx.Response:
        records = body.get("records") or []
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": 0, "updated": 0,
                    "failed": len(records), "retryable": 0,
                },
                "records": [
                    {"source_ref": r["source_ref"], "outcome": "failed",
                     "errors": {"email": "invalid"}}
                    for r in records
                ],
            },
        )

    consumer.responder = failing
    preview = _preview(client, company_id)
    assert preview.status_code == 200, preview.text
    assert preview.json()["status"] == "done", preview.text
    response = _activate(client, company_id)
    assert response.status_code == 409, response.text
    assert "failed" in response.json()["detail"].lower()


def test_activate_allows_retryable_only_rows(client, rig, consumer):
    """A dependency-order carry-over (AC-22-23) is ``retryable``, not
    ``failed`` - it resolves itself on a later run and must stay
    activatable."""
    company_id, _sql_id = rig

    def retryable(body: Dict[str, Any]) -> httpx.Response:
        records = body.get("records") or []
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": 0, "updated": 0,
                    "failed": 0, "retryable": len(records),
                },
                "records": [
                    {"source_ref": r["source_ref"], "outcome": "retryable"}
                    for r in records
                ],
            },
        )

    consumer.responder = retryable
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    response = _activate(client, company_id)
    assert response.status_code == 200, response.text


def test_activate_after_a_preview_arms_the_task(client, session_factory, rig, consumer):
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    body = _activate(client, company_id).json()
    assert body["etlStatus"] == ETL_STATUS_ACTIVE
    assert body["activatedAt"] is not None

    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    # Activation IS the switch to the DB path, and it arms the sweep's due keys.
    assert config.source_impl == "sql_db"
    assert config.next_incremental_at is not None
    assert config.next_reconcile_at is not None
    db.close()


def test_activate_arms_the_schedule_ON_THE_WIRE(client, rig, consumer):
    """Plan 22 S3 - `EtlTaskResponse` carries the read-only schedule fields
    (the S3 frontend swap deleted its mock overlay for exactly these two)."""
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    body = _activate(client, company_id).json()
    assert body["nextIncrementalAt"] is not None
    assert body["nextReconcileAt"] is not None


def test_a_draft_tasks_wire_schedule_is_null(client, rig):
    company_id, _sql_id = rig
    body = client.get(_url(company_id), headers=_auth(client)).json()
    assert body["nextIncrementalAt"] is None
    assert body["nextReconcileAt"] is None


def test_a_PUT_on_an_ACTIVE_task_recomputes_the_schedule(
    client, session_factory, rig, consumer
):
    """A save on an already-active task re-arms the times against the JUST
    edited interval - not the stale ones computed under the old config."""
    company_id, sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    _activate(client, company_id)
    db = session_factory()
    before = _config_row(db, db.get(AcCompany, company_id)).next_reconcile_at
    db.close()

    # The fixture's watermark column previews as a string (SQLite TEXT), so
    # this save keeps it unset (same as the sibling gate test) and instead
    # switches the RECONCILE cadence from "dailyAt 02:00" to an hourly
    # interval - a change the recomputed `nextReconcileAt` must reflect.
    saved = client.put(
        _url(company_id),
        json={
            "sourceConfig": {
                "connectionId": sql_id,
                "query": QUERY,
                "keyColumns": ["acc_no"],
                "watermarkColumn": None,
                "comparedColumns": [],
                "incrementalMinutes": 15,
                "reconcileMode": "interval",
                "reconcileHours": 3,
            }
        },
        headers=_auth(client),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["etlStatus"] == ETL_STATUS_ACTIVE
    after = saved.json()["nextReconcileAt"]
    assert after is not None
    assert after != before.isoformat().replace("+00:00", "Z").replace(".000000Z", "Z")


def test_saving_the_config_again_RE_CLOSES_the_gate(client, rig, consumer, session_factory):
    """A preview proves what a SPECIFIC query would deliver - an edit must
    re-open the gate or an operator activates something nobody previewed."""
    company_id, sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    saved = client.put(
        _url(company_id),
        json={
            "sourceConfig": {
                "connectionId": sql_id,
                "query": QUERY,
                "keyColumns": ["acc_no"],
                # No watermark on THIS save: the fixture source is SQLite, whose
                # TEXT ``last_modified`` previews as ``string`` and is rightly
                # refused as a watermark. The gate/columns behaviour under test
                # is independent of the cadence.
                "watermarkColumn": None,
                "comparedColumns": [],
                "incrementalMinutes": 15,
                "reconcileMode": "dailyAt",
                "reconcileAt": "02:00",
            }
        },
        headers=_auth(client),
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["lastPreviewAt"] is None
    # …and the columns the save proved are stored for the Mapping tab.
    assert saved.json()["resultColumns"] == RESULT_COLUMNS
    assert _activate(client, company_id).status_code == 409


def test_activate_twice_is_a_409(client, rig, consumer):
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    assert _activate(client, company_id).status_code == 200
    assert _activate(client, company_id).status_code == 409


def test_activate_requires_manage_and_404s_cross_tenant(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    _other_tenant(db)
    theirs = _company(db, tenant_id=OTHER_TENANT, database_name="THEIRS2")
    _limited_user(
        db, ["autocount.companies.read", "autocount.sync.run"], "noactivate@example.com"
    )
    db.close()
    limited = _auth(client, "noactivate@example.com", "limited1234")
    assert client.post(_url(company_id, "/activate"), headers=limited).status_code == 403
    assert _activate(client, theirs.id).status_code == 404


# ── pause / resume (AC-22-19) ───────────────────────────────────────────────


def test_pause_then_resume_needs_no_second_preview(client, rig, consumer):
    company_id, _sql_id = rig
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    _activate(client, company_id)

    paused = client.post(_url(company_id, "/pause"), headers=_auth(client))
    assert paused.status_code == 200
    assert paused.json()["etlStatus"] == ETL_STATUS_PAUSED

    resumed = client.post(_url(company_id, "/resume"), headers=_auth(client))
    assert resumed.status_code == 200
    assert resumed.json()["etlStatus"] == ETL_STATUS_ACTIVE
    assert resumed.json()["lastPreviewAt"] is not None


def test_pausing_a_draft_and_resuming_an_active_task_are_409s(client, rig, consumer):
    company_id, _sql_id = rig
    assert client.post(_url(company_id, "/pause"), headers=_auth(client)).status_code == 409
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    _activate(client, company_id)
    assert client.post(_url(company_id, "/resume"), headers=_auth(client)).status_code == 409


def test_pause_requires_manage(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    _limited_user(db, ["autocount.companies.read"], "nopause@example.com")
    db.close()
    limited = _auth(client, "nopause@example.com", "limited1234")
    assert client.post(_url(company_id, "/pause"), headers=limited).status_code == 403


# ── POST .../etl-task/run + auto-push (AC-22-17/20) ─────────────────────────


def _activated(client, company_id):
    client.post(_url(company_id, "/preview"), headers=_auth(client))
    assert _activate(client, company_id).status_code == 200


def test_run_is_refused_on_a_draft_task(client, rig):
    company_id, _sql_id = rig
    response = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert response.status_code == 409
    assert "activate" in response.json()["detail"].lower()


def test_a_manual_run_fetches_maps_stages_and_PUSHES_in_one_job(
    client, session_factory, rig, consumer
):
    """AC-22-20: an activated task has no review gate - the activate-once
    ceremony was the approval."""
    company_id, _sql_id = rig
    _activated(client, company_id)
    consumer.requests.clear()

    response = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["jobId"]
    assert body["runId"]  # eager dev/test runs the handler inline

    db = session_factory()
    job = db.get(BackgroundJob, body["jobId"])
    # DONE, never needs_review - there is no gate on an active task.
    assert job.status == JOB_DONE
    assert job.result_json["pushed"] == 2
    assert job.result_json["mode"] == "manual"
    staged = db.query(AcStagedRecord).all()
    assert {row.status for row in staged} == {STAGED_PUSHED}
    db.close()

    pushed = [r for r in consumer.requests if r["params"] == {}]
    assert len(pushed) == 1
    assert pushed[0]["json"]["companyCode"] == CODE


def test_the_run_row_carries_the_cost_columns(client, rig, consumer):
    company_id, _sql_id = rig
    _activated(client, company_id)
    client.post(_url(company_id, "/run"), headers=_auth(client))

    runs = client.get(_url(company_id, "/runs"), headers=_auth(client)).json()
    assert runs["total"] == 1
    run = runs["data"][0]
    assert run["mode"] == "manual"
    assert run["rowsScanned"] == 2
    assert run["addedCount"] == 2
    assert run["updatedCount"] == 0
    assert run["deletedCount"] == 0
    assert run["pushedCount"] == 2
    assert isinstance(run["durationMs"], int)
    assert run["skipReason"] is None
    assert run["jobId"]


def test_a_second_run_after_a_source_edit_reports_exactly_one_update(
    client, session_factory, rig, consumer
):
    """The incremental leg end to end: watermark → 1 changed row → 1 update."""
    company_id, sql_id = rig
    _activated(client, company_id)
    client.post(_url(company_id, "/run"), headers=_auth(client))

    engine = RUNTIME.engine_for(sql_id, {}, {})
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE debtor SET company_name = 'Acme Holdings', "
            "last_modified = '2026-08-20 09:00:00' WHERE acc_no = '300-A001'"
        )

    second = client.post(_url(company_id, "/run"), headers=_auth(client)).json()

    runs = client.get(_url(company_id, "/runs"), headers=_auth(client)).json()["data"]
    assert len(runs) == 2
    # Addressed by ID, not by position: two runs a fraction of a second apart
    # share a ``started_at`` second on SQLite, so "newest first" has nothing
    # left to order by. The surface holds the id too (``POST /run`` returns it).
    latest = next(r for r in runs if r["id"] == second["runId"])
    assert latest["rowsScanned"] == 1
    assert latest["updatedCount"] == 1
    assert latest["addedCount"] == 0
    assert latest["pushedCount"] == 1


def test_a_retryable_verdict_stays_staged_and_re_pushes_on_the_next_run(
    client, session_factory, rig, consumer
):
    """AC-22-20 - the reason auto-push looks at the ENTITY's undelivered rows
    and not just this job's: the retry lands under a DIFFERENT job."""
    company_id, _sql_id = rig
    _activated(client, company_id)

    def retryable(body):
        records = body.get("records") or []
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": 0, "updated": 0,
                    "failed": 0, "retryable": len(records),
                },
                "records": [
                    {"source_ref": r["source_ref"], "outcome": "retryable"}
                    for r in records
                ],
            },
        )

    consumer.responder = retryable
    client.post(_url(company_id, "/run"), headers=_auth(client))

    db = session_factory()
    assert {row.status for row in db.query(AcStagedRecord).all()} == {STAGED}
    config = _config_row(db, db.get(AcCompany, company_id))
    # Repeated delivery failures surface on the TASK, never silently.
    assert config.last_run_error
    db.close()

    consumer.responder = Consumer.created
    client.post(_url(company_id, "/run"), headers=_auth(client))
    db = session_factory()
    # The carried-over rows delivered on the SECOND run's job.
    assert {row.status for row in db.query(AcStagedRecord).all()} == {STAGED_PUSHED}
    assert _config_row(db, db.get(AcCompany, company_id)).last_run_error is None
    db.close()


def test_an_anchor_422_on_a_RUN_lands_on_the_task_not_the_records(
    client, session_factory, rig, consumer
):
    """BLOCKER 1 (S2 review): a failing sink must not roll back the fetch's
    own uncommitted watermark/cursor advance - only the push failed, the
    fetch+stage genuinely succeeded, so the next run must NOT full-reload."""
    company_id, _sql_id = rig
    _activated(client, company_id)
    consumer.responder = lambda _body: httpx.Response(
        422,
        json={"message": "no binding", "detail": None, "code": "COMPANY_BINDING_INVALID"},
    )
    client.post(_url(company_id, "/run"), headers=_auth(client))

    db = session_factory()
    company = db.get(AcCompany, company_id)
    config = _config_row(db, company)
    assert config.last_run_error_code == "COMPANY_BINDING_INVALID"
    assert config.last_run_error == "no binding"
    assert config.last_run_at is not None
    # Nothing was attributed to a record; every row is still staged.
    assert {row.status for row in db.query(AcStagedRecord).all()} == {STAGED}
    # The fetch's own resume point (this SQL-DB source tracks its own cursor,
    # not a timestamp column) must survive the sink failure - only the PUSH
    # failed, the fetch+stage genuinely succeeded.
    watermark = _watermark_row(db, company)
    assert watermark.cursor_json is not None
    assert watermark.cursor_json["sqlWatermark"] == "2026-08-02 09:00:00"
    assert watermark.consecutive_failures == 0
    db.close()

    # A second run must be idempotent: it re-reads nothing new because the
    # cursor truly advanced past both existing rows on the first run - a
    # lost cursor would re-scan both rows from scratch (a full re-extract).
    consumer.responder = Consumer.created
    second = client.post(_url(company_id, "/run"), headers=_auth(client)).json()
    # Addressed by ID, not by position (two runs a fraction of a second apart
    # share a ``started_at`` second on SQLite - see the sibling incremental
    # test's note).
    runs = client.get(_url(company_id, "/runs"), headers=_auth(client)).json()["data"]
    latest = next(r for r in runs if r["id"] == second["runId"])
    assert latest["rowsScanned"] == 0


def test_run_requires_sync_run_and_404s_cross_tenant(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    _other_tenant(db)
    theirs = _company(db, tenant_id=OTHER_TENANT, database_name="THEIRS3")
    _limited_user(db, ["autocount.companies.read"], "norun@example.com")
    db.close()
    limited = _auth(client, "norun@example.com", "limited1234")
    assert client.post(_url(company_id, "/run"), headers=limited).status_code == 403
    assert client.post(
        _url(theirs.id, "/run"), headers=_auth(client)
    ).status_code == 404


# ── GET .../etl-task/runs (AC-22-17) ────────────────────────────────────────


def test_runs_are_newest_first_paginated_and_capped(client, rig, consumer):
    company_id, _sql_id = rig
    _activated(client, company_id)
    client.post(_url(company_id, "/run"), headers=_auth(client))
    client.post(_url(company_id, "/run"), headers=_auth(client))

    body = client.get(
        _url(company_id, "/runs?page=0&page_size=1"), headers=_auth(client)
    ).json()
    assert body["total"] == 2
    assert len(body["data"]) == 1
    # An all-rows fetch is refused rather than silently served.
    assert client.get(
        _url(company_id, "/runs?page_size=500"), headers=_auth(client)
    ).status_code == 422


# ── plan sprint-5/03 - continuation on the wire (AC-03-21) ──────────────────
#
# RED test written BEFORE the coder. ASSUMPTION this test makes about the
# not-yet-built wire shape: ``EtlTaskResponse`` gains an ``initialLoad`` key
# (``None`` while no pass is open) shaped
# ``{"complete": bool, "pagesDone": int, "lastMark": str|None, "kind": str}``,
# derived from ``AcWatermark.cursor_json["pass"]`` (plan section 2.6) - there
# is no HTTP affordance yet to force a real truncated run (paging does not
# exist), so the precondition is seeded directly on the watermark row, same
# technique as ``tests/test_autocount_bulk_load.py``'s guard test.


def test_task_view_and_run_item_expose_continuation(client, session_factory, rig, consumer):
    company_id, _sql_id = rig
    _activated(client, company_id)
    response = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert response.status_code == 200, response.text
    run_id = response.json()["runId"]

    db = session_factory()
    run = db.get(AcSyncRun, run_id)
    run.truncated = True
    run.error = "Budget reached after page 1; continues on the next tick."
    watermark = _watermark_row(db, _company_row(db, company_id))
    watermark.cursor_json = {
        **(watermark.cursor_json or {}),
        "pass": {
            "kind": "incremental", "startedAt": "2026-09-05T00:00:00+00:00",
            "pagesDone": 1, "complete": False,
        },
    }
    db.commit()
    db.close()

    runs_body = client.get(_url(company_id, "/runs"), headers=_auth(client)).json()
    run_item = next(r for r in runs_body["data"] if r["id"] == run_id)
    assert run_item["truncated"] is True
    assert "page" in run_item["error"].lower()

    task_body = client.get(_url(company_id), headers=_auth(client)).json()
    assert task_body["initialLoad"] == {
        "complete": False, "pagesDone": 1, "lastMark": None, "kind": "incremental",
    }, task_body.get("initialLoad")


def _company_row(db, company_id: str) -> AcCompany:
    return db.get(AcCompany, company_id)


def test_runs_requires_sync_read_and_404s_cross_tenant(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    _other_tenant(db)
    theirs = _company(db, tenant_id=OTHER_TENANT, database_name="THEIRS4")
    _limited_user(db, ["autocount.companies.read"], "noruns@example.com")
    db.close()
    limited = _auth(client, "noruns@example.com", "limited1234")
    assert client.get(_url(company_id, "/runs"), headers=limited).status_code == 403
    assert client.get(_url(theirs.id, "/runs"), headers=_auth(client)).status_code == 404


def test_an_unknown_entity_is_a_404_not_a_500(client, rig):
    company_id, _sql_id = rig
    response = client.get(
        f"/autocount/companies/{company_id}/entities/unicorn/etl-task/runs",
        headers=_auth(client),
    )
    assert response.status_code == 404


# ── the review gate survives a source switch (found in LIVE verify) ─────────


def _parked_review_batch(db, company_id: str, entity_type: str = ENTITY_CUSTOMER) -> str:
    """An OLD API-path batch left in ``needs_review`` with a staged row - the
    exact residue an entity carries when it is switched to a DB task."""
    from app.models.background_job import JOB_NEEDS_REVIEW

    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID,
        type="autocount_sync",
        status=JOB_NEEDS_REVIEW,
        payload_json={"companyId": company_id, "entityType": entity_type},
    )
    db.add(job)
    db.flush()
    db.add(
        AcStagedRecord(
            tenant_id=DEFAULT_TENANT_ID,
            company_id=company_id,
            entity_type=entity_type,
            job_id=job.id,
            source_ref=f"{DB_NAME}:LEGACY-1",
            canonical_json={"source_ref": f"{DB_NAME}:LEGACY-1", "code": "LEGACY-1"},
            status=STAGED,
        )
    )
    db.commit()
    return job.id


def test_a_parked_review_batch_does_NOT_block_running_the_db_task(
    client, session_factory, rig, consumer
):
    """``needs_review`` is non-terminal but NOT executing - it is parked on a
    human, possibly forever. Treating it as "a run is in flight" let four old
    API-path batches refuse every run of the DB task that replaced them (found
    against live data)."""
    company_id, _sql_id = rig
    db = session_factory()
    _parked_review_batch(db, company_id)
    db.close()

    _activated(client, company_id)
    assert client.post(_url(company_id, "/run"), headers=_auth(client)).status_code == 200


def test_auto_push_NEVER_delivers_a_record_still_awaiting_review(
    client, session_factory, rig, consumer
):
    """The review gate must survive a source switch. Auto-push looks at the
    ENTITY's undelivered rows (so a retryable re-pushes next run), and without
    this guard that sweep would deliver an old API-path batch a human still
    owns - the gate bypassed by switching source."""
    company_id, _sql_id = rig
    db = session_factory()
    _parked_review_batch(db, company_id)
    db.close()

    _activated(client, company_id)
    client.post(_url(company_id, "/run"), headers=_auth(client))

    db = session_factory()
    legacy = (
        db.query(AcStagedRecord)
        .filter(AcStagedRecord.source_ref == f"{DB_NAME}:LEGACY-1")
        .one()
    )
    assert legacy.status == STAGED  # untouched, still the human's to decide
    # …while the DB task's own rows DID deliver on the same run.
    delivered = (
        db.query(AcStagedRecord)
        .filter(
            AcStagedRecord.entity_type == ENTITY_CUSTOMER,
            AcStagedRecord.status == STAGED_PUSHED,
        )
        .count()
    )
    assert delivered == 2
    db.close()
    refs = [
        r["source_ref"]
        for call in consumer.requests
        if call["params"] == {}
        for r in call["json"].get("records", [])
    ]
    assert f"{DB_NAME}:LEGACY-1" not in refs


def test_a_RUNNING_job_still_blocks_a_manual_run(client, session_factory, rig, consumer):
    """The guard that matters is unchanged: two workers on one (company,
    entity) would double-push the same staged rows."""
    from app.models.background_job import JOB_RUNNING

    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    db.add(
        BackgroundJob(
            tenant_id=DEFAULT_TENANT_ID,
            type="autocount_sync",
            status=JOB_RUNNING,
            payload_json={"companyId": company_id, "entityType": ENTITY_CUSTOMER},
        )
    )
    db.commit()
    db.close()

    response = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert response.status_code == 409
    assert "still going" in str(response.json()).lower()


def test_a_failed_verdict_is_QUARANTINED_while_retryable_carries_over(
    client, session_factory, rig, consumer
):
    """The two failure verdicts need OPPOSITE handling on an unattended push.

    Found live: Sorento rejected a customer whose code was already linked to
    another source. Re-offering a ``failed`` record on every run re-fails it
    forever and pins the task's health signal permanently red - so it is
    quarantined (D13's "FAILED is never pushable"), while a ``retryable``
    record still carries over to the next run.
    """
    company_id, _sql_id = rig
    _activated(client, company_id)

    def mixed(body):
        records = body.get("records") or []
        out = []
        for index, record in enumerate(records):
            out.append(
                {
                    "source_ref": record["source_ref"],
                    "outcome": "failed" if index == 0 else "retryable",
                    "errors": {"code": "already linked to another source"},
                }
            )
        return httpx.Response(
            200,
            json={
                "summary": {
                    "total": len(records), "created": 0, "updated": 0,
                    "failed": 1, "retryable": max(len(records) - 1, 0),
                },
                "records": out,
            },
        )

    consumer.responder = mixed
    client.post(_url(company_id, "/run"), headers=_auth(client))

    db = session_factory()
    rows = {
        row.source_ref: row.status
        for row in db.query(AcStagedRecord)
        .filter(AcStagedRecord.entity_type == ENTITY_CUSTOMER)
        .all()
    }
    db.close()
    assert sorted(rows.values()) == ["FAILED", "STAGED"]

    # S2 review SHOULD-FIX 10: a quarantined push failure must be VISIBLE on
    # the run row, not just buried in the job result JSON - it folds into
    # failedCount (0 documents failed to MAP, 1 record failed to PUSH).
    runs = client.get(_url(company_id, "/runs"), headers=_auth(client)).json()["data"]
    assert runs[0]["failedCount"] == 1

    # The quarantined one is NOT re-offered; the retryable one is.
    # An AUTOMATIC run: a person's press asks again (test_autocount_refused_goes_again).
    consumer.responder = Consumer.created
    consumer.requests.clear()
    db = session_factory()
    JobService(db).create_and_enqueue(
        type=AUTOCOUNT_SYNC,
        tenant_id=DEFAULT_TENANT_ID,
        payload={"companyId": company_id, "entityType": ENTITY_CUSTOMER, "mode": "incremental"},
    )
    db.close()
    offered = [
        r["source_ref"]
        for call in consumer.requests
        if call["params"] == {}
        for r in call["json"].get("records", [])
    ]
    assert offered, "the retryable one goes with the automatic run"
    db = session_factory()
    quarantined = (
        db.query(AcStagedRecord)
        .filter(AcStagedRecord.status == "FAILED")
        .one()
    )
    db.close()
    assert quarantined.source_ref not in offered


# ═══════════ "Re-push all" (sprint-5/07, AC-07-13..18) ══════════════════════
#
# POST .../etl-task/repush - RED tests written BEFORE the route/service exist.
# Reuses the `rig` fixture (a saved, mapped, sink-pointed customer DB task) -
# Group C is entity-agnostic, so the existing master fixture is exactly the
# "any sql_db task" shape the UAC describes.


def _repush_url(company_id: str) -> str:
    return _url(company_id, "/repush")


def _row_hash(db, *, tenant_id=DEFAULT_TENANT_ID, company_id: str, entity_type: str, ref: str):
    db.add(AcRowHash(
        tenant_id=tenant_id, company_id=company_id, entity_type=entity_type,
        source_ref=ref, row_hash="h",
    ))


def _row_hash_count(db, *, tenant_id=DEFAULT_TENANT_ID, company_id: str, entity_type: str) -> int:
    return (
        db.query(AcRowHash)
        .filter(
            AcRowHash.tenant_id == tenant_id,
            AcRowHash.company_id == company_id,
            AcRowHash.entity_type == entity_type,
        )
        .count()
    )


# ── AC-07-13: permission + tenant scoping ───────────────────────────────────


def test_repush_requires_manage_and_404s_cross_tenant_and_401_unauthenticated(
    client, session_factory, rig,
):
    company_id, _sql_id = rig
    db = session_factory()
    _other_tenant(db)
    theirs = _company(db, tenant_id=OTHER_TENANT, database_name="THEIRS_REPUSH")
    _limited_user(
        db, ["autocount.companies.read", "autocount.sync.run"], "norepush@example.com",
    )
    db.close()

    unauthenticated = client.post(_repush_url(company_id))
    assert unauthenticated.status_code == 401, unauthenticated.text

    limited = _auth(client, "norepush@example.com", "limited1234")
    assert client.post(_repush_url(company_id), headers=limited).status_code == 403

    assert (
        client.post(_repush_url(theirs.id), headers=_auth(client)).status_code == 404
    )


# ── AC-07-14: clears ONLY this (tenant, company, entity)'s tracked rows ─────


def test_repush_happy_path_clears_only_this_companys_entity_hashes(
    client, session_factory, rig, consumer,
):
    company_id, _sql_id = rig
    _activated(client, company_id)
    # One real run first, so `ac_watermark` actually has a row for this
    # (company, entity) to prove untouched (it is created lazily on first
    # extract, never at activation).
    ran = client.post(_url(company_id, "/run"), headers=_auth(client))
    assert ran.status_code == 200, ran.text

    db = session_factory()
    other_company = _company(db, database_name="AED_NEIGHBOUR")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="mine-1")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="mine-2")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="mine-3")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_SUPPLIER, ref="sibling-entity-1")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_SUPPLIER, ref="sibling-entity-2")
    _row_hash(db, company_id=other_company.id, entity_type=ENTITY_CUSTOMER, ref="sibling-co-1")
    db.add(AcDocFingerprint(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=ENTITY_CUSTOMER,
        source_ref="mine-1", fingerprint="fp",
    ))
    db.commit()
    expected_cleared = _row_hash_count(
        db, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    )
    watermark_before = _watermark_row(db, db.get(AcCompany, company_id))
    watermark_id, watermark_seen = watermark_before.id, watermark_before.last_success_at
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["clearedCount"] == expected_cleared, body
    assert "status" in body

    db2 = session_factory()
    # plan 13 review round 2 S1 fix - Re-push now INVALIDATES this
    # (company, entity)'s `ac_row_hash` rows (`RowHashRepository.
    # invalidate_all`), never DELETES them: the row COUNT is unchanged,
    # only the stored hash value is stamped unrecognisable.
    assert _row_hash_count(
        db2, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    ) == expected_cleared, "every tracked row for this (company, entity) stays known, just invalidated"
    remaining = (
        db2.query(AcRowHash)
        .filter(
            AcRowHash.tenant_id == DEFAULT_TENANT_ID,
            AcRowHash.company_id == company_id,
            AcRowHash.entity_type == ENTITY_CUSTOMER,
        )
        .all()
    )
    assert all(row.row_hash.startswith("repush:") for row in remaining)
    assert _row_hash_count(
        db2, company_id=company_id, entity_type=ENTITY_SUPPLIER,
    ) == 2, "a sibling entity's rows must be untouched"
    assert _row_hash_count(
        db2, company_id=other_company.id, entity_type=ENTITY_CUSTOMER,
    ) == 1, "a sibling company's rows must be untouched"
    assert (
        db2.query(AcDocFingerprint)
        .filter(AcDocFingerprint.company_id == company_id)
        .count()
        == 1
    ), "ac_doc_fingerprint must NOT be touched by a re-push"
    watermark_after = _watermark_row(db2, db2.get(AcCompany, company_id))
    assert watermark_after.id == watermark_id
    assert watermark_after.last_success_at == watermark_seen, (
        "ac_watermark must NOT be touched by a re-push"
    )
    db2.close()


# ── AC-07-15: active arms next_reconcile_at now; paused stays None ──────────


def test_repush_on_an_active_task_arms_the_next_reconcile_now(
    client, session_factory, rig, consumer,
):
    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    incremental_before = _config_row(db, db.get(AcCompany, company_id)).next_incremental_at
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == ETL_STATUS_ACTIVE
    assert body["nextReconcileAt"] is not None, body

    db2 = session_factory()
    config = _config_row(db2, db2.get(AcCompany, company_id))
    assert config.next_reconcile_at is not None
    assert config.next_incremental_at == incremental_before, (
        "the incremental schedule must not be touched by a re-push"
    )
    db2.close()


def test_repush_on_a_paused_task_leaves_next_reconcile_at_none(
    client, session_factory, rig, consumer,
):
    company_id, _sql_id = rig
    _activated(client, company_id)
    assert client.post(_url(company_id, "/pause"), headers=_auth(client)).status_code == 200

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == ETL_STATUS_PAUSED
    assert body["nextReconcileAt"] is None, body

    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    assert config.next_reconcile_at is None
    db.close()


# ── AC-07-16: guards -> 409, nothing deleted ─────────────────────────────────


def test_repush_is_refused_on_a_draft_task(client, session_factory, rig):
    company_id, _sql_id = rig  # rig's task is saved but never activated (draft)
    db = session_factory()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="untouched")
    db.commit()
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text
    assert "activate" in str(response.json()).lower()

    db2 = session_factory()
    assert _row_hash_count(db2, company_id=company_id, entity_type=ENTITY_CUSTOMER) == 1
    db2.close()


def test_repush_is_refused_when_source_impl_is_not_sql_db(client, session_factory, rig):
    company_id, _sql_id = rig
    db = session_factory()
    config = _config_row(db, db.get(AcCompany, company_id))
    config.source_impl = SOURCE_IMPL_AUTOCOUNT_READ
    config.etl_status = ETL_STATUS_ACTIVE
    db.commit()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="untouched")
    db.commit()
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text
    assert "database task" in str(response.json()).lower()

    db2 = session_factory()
    assert _row_hash_count(db2, company_id=company_id, entity_type=ENTITY_CUSTOMER) == 1
    db2.close()


def test_repush_is_refused_while_a_run_is_in_flight(client, session_factory, rig, consumer):
    """AC-07-16: the SAME shape `run_task_now` uses - `runningRunId` present
    when the in-flight job already has its `ac_sync_run` row (review round
    finding 4: no background-job-id fallback; `run.id if run is not None
    else None`, exactly like `run_task_now`)."""
    from app.models.background_job import JOB_RUNNING

    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="untouched")
    job = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type="autocount_sync", status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": ENTITY_CUSTOMER},
    )
    db.add(job)
    db.flush()
    db.add(AcSyncRun(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=ENTITY_CUSTOMER,
        job_id=job.id,
    ))
    db.commit()
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text
    body = response.json()
    assert "still going" in str(body).lower()
    assert "runningRunId" in str(body), body

    db2 = session_factory()
    assert _row_hash_count(db2, company_id=company_id, entity_type=ENTITY_CUSTOMER) == 1
    db2.close()


def test_repush_in_flight_with_no_run_row_yet_still_409s_without_a_runningRunId(
    client, session_factory, rig, consumer,
):
    """Very early in a job's lifecycle (or a worker that has not written its
    `ac_sync_run` row yet) - `run_task_now`'s own guard has the same gap, so
    `repush_task` matches it exactly rather than inventing its own fallback
    (review round finding 4): the conflict is still a 409 naming the reason,
    just without a `runningRunId` to link."""
    from app.models.background_job import JOB_RUNNING

    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="untouched")
    db.add(BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type="autocount_sync", status=JOB_RUNNING,
        payload_json={"companyId": company_id, "entityType": ENTITY_CUSTOMER},
    ))
    db.commit()
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text
    body = response.json()
    assert "still going" in str(body).lower()
    assert "runningRunId" not in str(body), body

    db2 = session_factory()
    assert _row_hash_count(db2, company_id=company_id, entity_type=ENTITY_CUSTOMER) == 1
    db2.close()


# ── AC-07-17: atomicity - clear + next_reconcile_at in ONE commit ───────────


def test_repush_failure_at_commit_rolls_back_the_deletion(
    session_factory, rig, consumer, monkeypatch,
):
    """Simulated failure at the REAL atomicity seam: `repush_task`'s OWN
    `self.db.commit()` (review round finding 1/6a - `record_activity` itself
    can never be this test's failure point, since `ActivityLogService.record`
    swallows its own exception and never re-raises, AC-13-43; it also commits
    on success, so injecting a raise into the OLD monkeypatched
    `record_activity` name proved nothing about the real commit boundary).
    `clear_all` only FLUSHES (never commits - see its own docstring), so a
    raise AT the commit call must leave the session's rollback (mirroring
    `app.database.get_db`'s `except Exception: db.rollback()`) with the
    deletion undone."""
    from modules.autocount.services.etl_service import EtlService

    company_id, _sql_id = rig
    client_setup = session_factory()
    # Activate + seed a hash row directly at the service/session level (no
    # HTTP indirection here - this test drives EtlService itself so the
    # failure injection and the rollback are observed in ONE place).
    EtlService(client_setup).preview_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    EtlService(client_setup).activate_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    _row_hash(client_setup, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="r1")
    client_setup.commit()
    client_setup.close()

    db = session_factory()

    def boom(*args, **kwargs):
        raise RuntimeError("simulated failure at commit")

    monkeypatch.setattr(db, "commit", boom)

    service = EtlService(db)
    method = getattr(service, "repush_task", None)
    if method is None:
        pytest.fail("EtlService has no `repush_task` method yet")
    with pytest.raises(Exception):
        method(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    db.rollback()
    db.close()

    fresh = session_factory()
    assert _row_hash_count(
        fresh, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    ) == 1, "the clear_all deletion must have been rolled back with the failed commit"
    fresh.close()


def test_repush_a_run_enqueued_between_the_guard_and_the_commit_rolls_back(
    client, session_factory, rig, consumer, monkeypatch,
):
    """The race `first_unfinished`/`invalidate_all` leaves open (review
    round finding 3; plan 13 review round 2 S1 fix renamed the mutation
    from `clear_all` to `invalidate_all` - never a delete): a run can be
    enqueued AFTER the up-front in-flight guard passes but BEFORE
    `repush_task` commits. Exercised end to end with the REAL
    `_in_flight_guard` on both calls (never stubbed): `RowHashRepository.
    invalidate_all` is monkeypatched to perform the genuine invalidation
    AND THEN insert a real unfinished `BackgroundJob` for the same
    (tenant, company, entity) - the row a run enqueued mid-window would
    actually leave behind - so the SECOND real guard read (right before
    the commit) is what trips, on real data, not a stubbed exception."""
    import modules.autocount.repositories.autocount_repository as repo_module
    from app.models.background_job import JOB_RUNNING

    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="r1")
    db.commit()
    db.close()

    real_invalidate_all = repo_module.RowHashRepository.invalidate_all

    def racy_invalidate_all(self, tenant_id, company_id_, entity_type, *, stamp):
        invalidated = real_invalidate_all(
            self, tenant_id, company_id_, entity_type, stamp=stamp
        )
        # The run that "got enqueued in between" - same session
        # `invalidate_all` is already using, so the second guard read
        # (same request, same transaction) sees it with no extra round
        # trip.
        self.db.add(BackgroundJob(
            tenant_id=tenant_id, type="autocount_sync", status=JOB_RUNNING,
            payload_json={"companyId": company_id_, "entityType": entity_type},
        ))
        self.db.flush()
        return invalidated

    monkeypatch.setattr(
        repo_module.RowHashRepository, "invalidate_all", racy_invalidate_all
    )

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text

    db2 = session_factory()
    assert _row_hash_count(db2, company_id=company_id, entity_type=ENTITY_CUSTOMER) == 1, (
        "a run enqueued mid-request must roll the deletion back, nothing committed"
    )
    db2.close()

    fresh = session_factory()
    assert _row_hash_count(
        fresh, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    ) == 1, "a run enqueued mid-request must roll the deletion back, nothing committed"
    fresh.close()


def test_repush_an_activity_write_failure_never_undoes_the_committed_wipe(
    session_factory, rig, consumer, monkeypatch,
):
    """The reviewer's kill test: `record_activity` runs AFTER `repush_task`'s
    own commit now (review round finding 1), so a failure writing the
    activity row must never touch the already-committed INVALIDATION
    (plan 13 review round 2 S1 fix - `invalidate_all`, never a delete) -
    the response still reports the real `clearedCount` and the
    invalidation is real."""
    import app.activity_log.service as activity_service_module
    from modules.autocount.services.etl_service import EtlService

    company_id, _sql_id = rig
    setup = session_factory()
    EtlService(setup).preview_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    EtlService(setup).activate_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    _row_hash(setup, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="r1")
    _row_hash(setup, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="r2")
    setup.commit()
    setup.close()

    def boom(*args, **kwargs):
        raise RuntimeError("simulated activity write failure")

    monkeypatch.setattr(activity_service_module.IntegrationActivityRepository, "add", boom)

    db = session_factory()
    service = EtlService(db)
    view = service.repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    assert view.cleared_count == 2
    db.close()

    fresh = session_factory()
    assert _row_hash_count(
        fresh, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    ) == 2, "an activity-write failure must never undo the already-committed invalidation"
    invalidated = (
        fresh.query(AcRowHash)
        .filter(
            AcRowHash.tenant_id == DEFAULT_TENANT_ID,
            AcRowHash.company_id == company_id,
            AcRowHash.entity_type == ENTITY_CUSTOMER,
        )
        .all()
    )
    assert all(row.row_hash.startswith("repush:") for row in invalidated)
    fresh.close()


def test_repush_control_the_same_fixture_sees_a_committed_delete(session_factory, rig, consumer):
    """Companion to the mutation test above (rollback-tests-need-savepoint-
    fixture): the identical setup, WITHOUT the injected failure, must
    genuinely commit the invalidation (plan 13 review round 2 S1 fix) -
    otherwise the rollback test above would be proving nothing."""
    from modules.autocount.services.etl_service import EtlService

    company_id, _sql_id = rig
    setup = session_factory()
    EtlService(setup).preview_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    EtlService(setup).activate_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    _row_hash(setup, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="r1")
    setup.commit()
    setup.close()

    db = session_factory()
    service = EtlService(db)
    method = getattr(service, "repush_task", None)
    if method is None:
        pytest.fail("EtlService has no `repush_task` method yet")
    method(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    db.close()

    fresh = session_factory()
    assert _row_hash_count(
        fresh, company_id=company_id, entity_type=ENTITY_CUSTOMER,
    ) == 1, "the control run must actually commit the invalidation (row count unchanged)"
    (row,) = (
        fresh.query(AcRowHash)
        .filter(
            AcRowHash.tenant_id == DEFAULT_TENANT_ID,
            AcRowHash.company_id == company_id,
            AcRowHash.entity_type == ENTITY_CUSTOMER,
        )
        .all()
    )
    assert row.row_hash.startswith("repush:")
    fresh.close()


# ── AC-07-18: one activity row on success, none on a 409 ────────────────────


def _repush_activity_rows(db):
    return (
        db.query(IntegrationActivity)
        .filter(
            IntegrationActivity.tenant_id == DEFAULT_TENANT_ID,
            IntegrationActivity.source == "autocount",
            IntegrationActivity.operation.ilike("%repush%"),
        )
        .all()
    )


def test_repush_success_writes_one_activity_row_naming_the_cleared_count(
    client, session_factory, rig, consumer,
):
    company_id, _sql_id = rig
    _activated(client, company_id)
    db = session_factory()
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="a1")
    _row_hash(db, company_id=company_id, entity_type=ENTITY_CUSTOMER, ref="a2")
    db.commit()
    before = len(_repush_activity_rows(db))
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 200, response.text

    db2 = session_factory()
    rows = _repush_activity_rows(db2)
    assert len(rows) == before + 1, "exactly one activity row for the re-push"
    assert "2" in (rows[-1].error_message or "") or "2" in json.dumps(
        rows[-1].request_summary_json or {}
    ) + json.dumps(rows[-1].response_summary_json or {}), (
        "the activity row must name the clearedCount somewhere"
    )
    db2.close()


def test_repush_409_writes_no_activity_row(client, session_factory, rig):
    company_id, _sql_id = rig  # draft -> 409
    db = session_factory()
    before = len(_repush_activity_rows(db))
    db.close()

    response = client.post(_repush_url(company_id), headers=_auth(client))
    assert response.status_code == 409, response.text

    db2 = session_factory()
    assert len(_repush_activity_rows(db2)) == before, "a 409 must write no activity row"
    db2.close()
