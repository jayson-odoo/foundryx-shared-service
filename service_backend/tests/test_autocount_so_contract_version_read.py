"""SS-SO-CREATED-BY - a document push READS the CRM's contract version.

``created_by`` (>= 2.24), ``branch_code`` (>= 2.20) and the raw line notes
(>= 2.16) are sent only to a CRM known to accept them, but the sales order push
never asked: ``sink_for_company`` read the version only for the entities whose
whole DOOR is gated. So the version stayed unknown and the fields were left out
on sync, Re-push and manual approval alike.

Everything here runs the real pipeline: a real source query, the real
``CompanyService.sink_for_company`` and a mock CRM behind ``httpx``. No test
sets a version on the sink by hand - doing so is how the gap was missed. All
values are fake.
"""
from __future__ import annotations

import ast
import inspect
import json
import textwrap
import typing
from typing import Any, Dict, List, Optional

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import modules.autocount.services.company_service as company_module
from app.config import settings
from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID
from app.models.background_job import JOB_NEEDS_REVIEW, BackgroundJob
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount import sinks_sorento
from modules.autocount.canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    CanonicalSalesOrder,
    CanonicalSalesOrderLine,
)
from modules.autocount.canonical.masters import ENTITY_CUSTOMER
from modules.autocount.mapping import SCOPE_HEADER, SCOPE_LINE
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    SOURCE_IMPL_SQL_DB,
    STAGED,
    STAGED_PUSHED,
    AcCompany,
    AcEntityConfig,
    AcStagedRecord,
    AcSyncRun,
)
from modules.autocount.services.company_service import AutocountServiceError, CompanyService
from modules.autocount.services.etl_service import EtlService
from modules.autocount.services.sync_service import CANONICAL_MODELS, SyncService
from modules.autocount.sql_source.runtime import RUNTIME
from modules.autocount.sync import AUTOCOUNT_SYNC

from tests.test_autocount_bulk_load_round4 import _seed_row

NOTE = r"{\rtf1\ansi fake note}"
INGEST = "/api/v1/external/ingest/sales_orders"
CONTRACT = "/api/v1/external/contract"


class MockCrm:
    """A CRM advertising ``version``. ``contract_faults`` are HTTP statuses the
    contract endpoint answers first, one per call; ``contract_down`` answers
    503 for good."""

    def __init__(self) -> None:
        self.version: Any = "2.24"
        self.contract_faults: List[int] = []
        self.contract_down = False
        self.contract_calls = 0
        self.ingests: List[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == CONTRACT:
            self.contract_calls += 1
            if self.contract_down:
                return httpx.Response(503, text="down")
            if self.contract_faults:
                return httpx.Response(self.contract_faults.pop(0), text="fault")
            return httpx.Response(200, json={
                "version": self.version, "entities": ["sales_orders", "purchase_orders"],
            })
        self.ingests.append(request)
        records = json.loads(request.content)["records"]
        return httpx.Response(200, json={
            "summary": {"total": len(records), "created": len(records)},
            "records": [{"source_ref": r["source_ref"], "outcome": "created", "entity_id": "x"}
                        for r in records],
        })

    @property
    def sent(self) -> List[Dict[str, Any]]:
        return [r for q in self.ingests for r in json.loads(q.content)["records"]]


@pytest.fixture
def crm(monkeypatch) -> MockCrm:
    rec = MockCrm()
    real = company_module.sorento_sink_from_connection

    def build(config, credentials, **kwargs):
        return real(config, credentials, **{**kwargs, "transport": httpx.MockTransport(rec.handle)})

    monkeypatch.setattr(company_module, "sorento_sink_from_connection", build)
    monkeypatch.setattr(sinks_sorento.time, "sleep", lambda _seconds: None)
    return rec


def _add(db, row):
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


@pytest.fixture
def rig(session_factory, crm):
    """One SQL sales order task on a Sorento company; the order was created by
    CS1 and last saved by ADMIN. Starts ACTIVE (auto-push)."""
    db = session_factory()
    engine = sa.create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE so (doc_key TEXT PRIMARY KEY, doc_no TEXT, status TEXT, doc_date TEXT, "
            "last_modified TEXT, created_user TEXT, modified_user TEXT, branch TEXT)"
        )
        conn.exec_driver_sql(
            "CREATE TABLE so_line (dtl_key TEXT, doc_key TEXT, item TEXT, qty TEXT, note TEXT)"
        )
        conn.exec_driver_sql(
            "INSERT INTO so VALUES ('D1', 'SO-001', 'open', '2026-09-02', "
            "'2026-09-02 09:00:00', 'CS1', 'ADMIN', 'BR-01')"
        )
        conn.exec_driver_sql("INSERT INTO so_line VALUES ('L1', 'D1', 'P1', '2', ?)", (NOTE,))

    def connection(provider, config, credentials):
        return _add(db, Connection(
            tenant_id=DEFAULT_TENANT_ID, provider=provider, name=provider,
            type="consumer" if provider == "sorento" else "erp", config_json=config,
            credentials_json=encrypt_secret(credentials), is_active=True,
        ))

    api = connection("autocount", {"baseUrl": "https://ac.example.com", "userId": "ADMIN"},
                     {"appId": "app-1", "password": "secret"})
    source = connection("sql_database", {"dbType": "postgresql", "host": "db.example.com",
                                         "port": "5432", "database": "AED_CB", "username": "ro"},
                        {"password": "fake"})
    sorento = connection("sorento", {"baseUrl": "https://sorento.example.com"}, {"apiKey": "k"})
    RUNTIME.put_engine(source.id, engine)
    company = _add(db, AcCompany(
        tenant_id=DEFAULT_TENANT_ID, connection_id=api.id, database_name="AED_CB",
        company_name="CB Co", name="CB", is_active=True,
    ))
    CompanyService(db).set_sink_target(
        DEFAULT_TENANT_ID, company.id, sink_impl="sorento",
        sink_connection_id=sorento.id, sorento_company_code="CBC",
    )
    config = AcEntityConfig(
        tenant_id=DEFAULT_TENANT_ID, company_id=company.id,
        entity_type=ENTITY_SALES_ORDER, source_impl=SOURCE_IMPL_SQL_DB,
    )
    columns = ["doc_key", "doc_no", "status", "doc_date", "last_modified",
               "created_user", "modified_user", "branch"]
    config.source_config = {
        "connectionId": source.id, "query": f"SELECT {', '.join(columns)} FROM so",
        "lineQuery": "SELECT dtl_key, item, qty, note FROM so_line WHERE doc_key = :doc_key",
        "keyColumns": ["doc_key"], "watermarkColumn": "last_modified", "comparedColumns": [],
        "fromDate": "2026-01-01", "docDateColumn": "doc_date", "lineKeyColumn": "dtl_key",
        "lineProductColumn": "item", "lineWarehouseColumn": None,
        "incrementalMinutes": 15, "reconcileMode": "dailyAt", "reconcileAt": "02:00",
    }
    config.result_columns = columns
    config.etl_status = ETL_STATUS_ACTIVE
    _add(db, config)
    for scope, path, target, transform, required in (
        (SCOPE_HEADER, "doc_no", "so_number", "string", True),
        (SCOPE_HEADER, "status", "status", "string", True),
        (SCOPE_HEADER, "created_user", "created_user_id", "string", False),
        (SCOPE_HEADER, "modified_user", "last_modified_user_id", "string", False),
        (SCOPE_HEADER, "branch", "branch_code", "string", False),
        (SCOPE_LINE, "dtl_key", "source_ref", "string", True),
        (SCOPE_LINE, "item", "product_ref", "ref_product", True),
        (SCOPE_LINE, "qty", "qty_ordered", "decimal", True),
        (SCOPE_LINE, "note", "further_description_rtf", "raw_text", False),
    ):
        _seed_row(db, company, scope=scope, source_path=path, canonical_field=target,
                  transform=transform, required=required)
    db.commit()
    yield db, company, config
    db.close()
    RUNTIME.dispose_all()


def _run(db, company, mode: str = "manual") -> BackgroundJob:
    job = JobService(db).create_and_enqueue(
        type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
        payload={"companyId": company.id, "entityType": ENTITY_SALES_ORDER, "mode": mode},
    )
    db.expire_all()
    return db.get(BackgroundJob, job.id)


def _row(db) -> AcStagedRecord:
    db.expire_all()
    return db.query(AcStagedRecord).order_by(AcStagedRecord.created_at.desc()).first()


# ── the three bulk paths ─────────────────────────────────────────────────────


def _by_sync(db, company, config) -> None:
    _run(db, company)


def _by_repush(db, company, config) -> None:
    """The order was pushed before; Re-push sends it again unchanged."""
    _run(db, company)
    db.refresh(config)
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company.id, ENTITY_SALES_ORDER)
    _run(db, company, "reconcile")


def _by_approval(db, company, config) -> None:
    config.etl_status = "draft"
    db.commit()
    job = _run(db, company)
    assert job.status == JOB_NEEDS_REVIEW
    SyncService(db).approve(DEFAULT_TENANT_ID, job.id)


@pytest.mark.parametrize("path,times", [(_by_sync, 1), (_by_repush, 2), (_by_approval, 1)])
def test_every_bulk_path_sends_the_creator_and_the_branch(rig, crm, path, times):
    db, company, config = rig
    path(db, company, config)
    assert len(crm.sent) == times
    for order in crm.sent:
        assert order["created_by"] == "CS1"
        assert order["modified_by"] == "ADMIN"
        assert order["branch_code"] == "BR-01"
    assert _row(db).status == STAGED_PUSHED


def test_the_raw_line_notes_follow_the_saved_connection_setting(rig, crm):
    """The switch is a field of the Sorento connection, read from the database for every push: no deploy."""
    db, company, _config = rig
    order = CanonicalSalesOrder(source_ref="X:1", so_number="SO-9", status="open", lines=[
        CanonicalSalesOrderLine(source_ref="X:1:1", further_description_rtf=NOTE)])
    conn = db.get(Connection, company.sink_connection_id)
    stored = {k: v for k, v in conn.config_json.items() if k != "sendLineNotes"}

    def line(**saved):
        conn.config_json = {**stored, **saved}
        db.commit()
        db.expire_all()
        sink = CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, ENTITY_SALES_ORDER)
        sink.write_batch([order], request_id="t")
        return crm.sent[-1]["lines"][0]

    assert "further_description_rtf" not in line()  # absent, never null
    assert line(sendLineNotes="on")["further_description_rtf"] == NOTE
    assert "further_description_rtf" not in line(sendLineNotes="off")
    assert "further_description_rtf" not in line(sendLineNotes="yes please")


def test_an_older_crm_still_gets_todays_payload(rig, crm):
    crm.version = "2.15"
    db, company, config = rig
    _by_sync(db, company, config)
    [order] = crm.sent
    assert "created_by" not in order and "branch_code" not in order
    assert "further_description_rtf" not in order["lines"][0]
    assert _row(db).status == STAGED_PUSHED


# ── an unreadable version never delivers without the field ───────────────────


def test_a_sync_that_cannot_read_the_version_fails_visibly_and_recovers(rig, crm):
    crm.contract_down = True
    db, company, config = rig
    job = _run(db, company)
    assert crm.ingests == []
    assert _row(db).status == STAGED
    run = db.query(AcSyncRun).filter(AcSyncRun.job_id == job.id).one()
    db.refresh(config)
    assert "contract version" in run.error and "contract version" in config.last_run_error
    assert not run.pushed_count

    crm.contract_down = False
    _run(db, company, "incremental")
    assert [o["created_by"] for o in crm.sent] == ["CS1"]
    db.refresh(config)
    assert config.last_run_error is None


@pytest.mark.parametrize("version", [None, True])
def test_an_answer_that_names_no_version_is_not_a_version(rig, crm, version):
    """A 200 without a version used to count as contract 1.0: sent blind, marked pushed."""
    crm.version = version
    db, company, config = rig
    _by_sync(db, company, config)
    db.refresh(config)
    assert crm.ingests == [] and _row(db).status == STAGED
    assert "contract version" in config.last_run_error


def test_a_run_with_nothing_waiting_stays_clean_while_the_crm_is_down(rig, crm):
    db, company, config = rig
    _by_sync(db, company, config)
    crm.contract_down = True
    job = _run(db, company, "incremental")
    run = db.query(AcSyncRun).filter(AcSyncRun.job_id == job.id).one()
    db.refresh(config)
    assert run.error is None and config.last_run_error is None


def test_an_unreadable_version_is_the_consumers_fault_not_bad_input():
    from fastapi import HTTPException

    from modules.autocount.routers.sync import _raise

    with pytest.raises(HTTPException) as caught:
        _raise(company_module.ContractVersionUnreadable("x"))
    assert caught.value.status_code == 502  # edge_status sends it as 503


def test_an_approval_that_cannot_read_the_version_returns_the_batch_to_review(rig, crm):
    db, company, config = rig
    config.etl_status = "draft"
    db.commit()
    job = _run(db, company)
    crm.contract_down = True
    with pytest.raises(AutocountServiceError, match="contract version"):
        SyncService(db).approve(DEFAULT_TENANT_ID, job.id)
    db.expire_all()
    assert db.get(BackgroundJob, job.id).status == JOB_NEEDS_REVIEW
    assert _row(db).status == STAGED and crm.ingests == []

    crm.contract_down = False
    SyncService(db).approve(DEFAULT_TENANT_ID, job.id)
    assert [o["created_by"] for o in crm.sent] == ["CS1"]


def test_one_passing_fault_on_the_version_read_is_retried(rig, crm):
    """The CRM's proxy answers a bare 502 on about 1 call in 25."""
    crm.contract_faults = [502]
    db, company, config = rig
    _by_sync(db, company, config)
    assert crm.contract_calls == 2
    assert [o["created_by"] for o in crm.sent] == ["CS1"]


# ── the write-back push (one document) ───────────────────────────────────────


def test_a_write_back_push_never_replaces_a_known_version_or_sends_blind(rig, crm):
    from modules.autocount.write_back.staging import DocStager

    db, company, _config = rig
    order = CanonicalSalesOrder(
        source_ref="X:1", so_number="SO-9", status="open", created_user_id="CS1",
        lines=[CanonicalSalesOrderLine(source_ref="X:1:1", further_description_rtf=NOTE)])
    sink = CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, ENTITY_SALES_ORDER)
    crm.contract_down = True  # a second read would lose the version just read
    assert DocStager._deliver(sink, order, "t") is True
    assert crm.sent[0]["created_by"] == "CS1"
    assert crm.sent[0]["lines"][0]["further_description_rtf"] == NOTE  # as before this lane


# ── the guard ────────────────────────────────────────────────────────────────


def _reads_the_advertised_contract(cls: type) -> bool:
    """True when some ``sink_payload`` of ``cls`` DECIDES on the advertised
    contract, i.e. uses it for anything but handing it on by keyword."""
    for owner in cls.__mro__:
        method = owner.__dict__.get("sink_payload")
        if method is None:
            continue
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        handed_on = {
            id(k.value) for node in ast.walk(tree) if isinstance(node, ast.Call)
            for k in node.keywords if k.arg == "advertised_contract"
        }
        if any(isinstance(node, ast.Name) and node.id == "advertised_contract"
               and id(node) not in handed_on for node in ast.walk(tree)):
            return True
    return False


def _with_nested(cls: type, seen: Optional[set] = None) -> set:
    """``cls`` and every record class nested in its fields (document lines)."""
    seen = set() if seen is None else seen
    if cls in seen:
        return seen
    seen.add(cls)

    def visit(annotation: Any) -> None:
        if inspect.isclass(annotation) and hasattr(annotation, "sink_payload"):
            _with_nested(annotation, seen)
        for arg in typing.get_args(annotation):
            visit(arg)

    for info in cls.model_fields.values():
        visit(info.annotation)
    return seen


def test_every_entity_with_a_version_gated_field_reads_the_version():
    """A new contract-gated field on an entity nobody reads the version for is
    silently never sent. Fix: add the entity to ``CONTRACT_FIELD_ENTITIES``."""
    field_gated = {
        entity for entity in sinks_sorento._ENTITY_PATH if entity in CANONICAL_MODELS
        and any(_reads_the_advertised_contract(c) for c in _with_nested(CANONICAL_MODELS[entity]))
    }
    # The scan sees what it must see.
    assert {ENTITY_SALES_ORDER, ENTITY_PURCHASE_ORDER, ENTITY_SHIPPING_ORDER, ENTITY_CUSTOMER} <= field_gated
    reads = set(sinks_sorento.CONTRACT_GATED_ENTITIES) | set(sinks_sorento.CONTRACT_FIELD_ENTITIES)
    # The customer sink reads it itself, only when a batch carries payment terms.
    reads.add(ENTITY_CUSTOMER)
    assert field_gated - reads == set()


@pytest.mark.parametrize("entity", sorted(sinks_sorento.CONTRACT_FIELD_ENTITIES))
def test_sink_for_company_carries_the_version_for_each_listed_entity(rig, crm, entity):
    db, company, _config = rig
    sink = CompanyService(db).sink_for_company(DEFAULT_TENANT_ID, company, entity)
    assert str(sink.advertised_contract_version) == "2.24"
    assert crm.contract_calls == 1
