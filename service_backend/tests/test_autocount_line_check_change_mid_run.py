"""PO-FURTHER-DESC review - the line check's text changes while a run is going.

A run loads the task's check query when it starts and reads the stored checks
later. If the query changes in between (module Alembic 0068, or a Save on the
task) the run must not leave baselines that make the next run send unchanged
documents again. Judged only by what reaches the CRM. All values are fake.
"""
from __future__ import annotations

import dataclasses
import json
from typing import List

import httpx
import pytest
import sqlalchemy as sa

from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID
from app.models.connection import Connection
from app.secrets import encrypt_secret
from modules.autocount import backfill
from modules.autocount.canonical.documents import ENTITY_PURCHASE_ORDER, ENTITY_SALES_ORDER
from modules.autocount.models import (
    ETL_STATUS_ACTIVE,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    AcFieldMapping,
    AcSyncRun,
    AcWatermark,
)
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.services.company_service import CompanyService
from modules.autocount.services.etl_service import EtlService
from modules.autocount.sql_source.runtime import RUNTIME
from modules.autocount.sync import AUTOCOUNT_SYNC
from tests.test_autocount_line_fingerprint_sweep import (  # noqa: F401
    FINISHED,
    RIG_FINGERPRINT_QUERY,
    _fast_pass_every_run,
    _Rig,
)
from tests.test_autocount_reconcile_push import Consumer, consumer  # noqa: F401

OLD_CHECK = RIG_FINGERPRINT_QUERY
# One more column, as the line notes add: every document hashes differently.
NEW_CHECK = OLD_CHECK.replace(
    " FROM so_line AS d", ", SUM(LENGTH(d.item_code)) AS NoteBytes FROM so_line AS d"
)
ENTITIES = [ENTITY_SALES_ORDER, ENTITY_PURCHASE_ORDER]
ALL_DOCS = ["D001", "D002", "D003"]
PASSES = ["fast", "full"]


def _crm(path: str, body) -> httpx.Response:
    """The fake CRM: a document push reads its contract version first."""
    if path.endswith("/contract"):
        return httpx.Response(
            200, json={"version": "2.24", "entities": ["sales_orders", "purchase_orders"]}
        )
    return Consumer.ok(path, body)


class _PushRig(_Rig):
    """The sweep rig as an ACTIVE task pushing to the fake CRM. The PO task
    reads the same two source tables; only its entity and number field differ."""

    def __init__(self, session_factory, consumer: Consumer, entity: str):
        super().__init__(session_factory, fingerprint_query=OLD_CHECK)
        self.consumer = consumer
        consumer.responder = _crm
        self.entity = entity
        db = self.db
        # Dated inside the fast window, so both passes cover every document.
        with self.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE so_header SET doc_date = date('now', '-5 days')")
            # A numeric change column, so that a Save of the task passes.
            conn.exec_driver_sql("ALTER TABLE so_header ADD COLUMN rev INTEGER NOT NULL DEFAULT 1")
        self.config.source_config = {
            **self.config.source_config,
            "query": "SELECT doc_key, doc_no, status, doc_date, rev FROM so_header",
            "watermarkColumn": "rev",
        }
        self.config.result_columns = ["doc_key", "doc_no", "status", "doc_date", "rev"]
        self.config.entity_type = entity
        for row in db.query(AcFieldMapping).filter(AcFieldMapping.company_id == self.company.id):
            row.entity_type = entity
            if entity == ENTITY_PURCHASE_ORDER and row.canonical_field == "so_number":
                row.canonical_field = "po_number"
            if entity == ENTITY_PURCHASE_ORDER and row.canonical_field == "qty_delivered":
                row.canonical_field = "qty_received"
        sorento = Connection(
            tenant_id=DEFAULT_TENANT_ID, provider="sorento", type="consumer", name="CRM",
            config_json={"baseUrl": "https://sorento.example.com"},
            credentials_json=encrypt_secret({"apiKey": "k"}), is_active=True,
        )
        db.add(sorento)
        db.commit()
        CompanyService(db).set_sink_target(
            DEFAULT_TENANT_ID, self.company.id, sink_impl="sorento",
            sink_connection_id=sorento.id, sorento_company_code="SRT",
        )
        self.config.etl_status = ETL_STATUS_ACTIVE
        db.commit()

    def watermark(self) -> AcWatermark:
        self.db.expire_all()
        return (
            self.db.query(AcWatermark)
            .filter(AcWatermark.company_id == self.company.id, AcWatermark.entity_type == self.entity)
            .one()
        )

    def run(self, mode: str):
        self.reset_counts()
        job = JobService(self.db).create_and_enqueue(
            type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
            payload={"companyId": self.company.id, "entityType": self.entity, "mode": mode},
        )
        self.db.refresh(job)
        assert job.status in FINISHED, (job.status, job.error, job.logs_json)
        run = self.db.query(AcSyncRun).filter(AcSyncRun.job_id == job.id).one()
        assert not run.error, run.error
        return job, run

    def sent(self) -> List[str]:
        """The documents POSTed to the CRM since the last call."""
        refs = [
            record["source_ref"].split(":")[-1]
            for request in self.consumer.requests
            for record in request["json"].get("records") or ()
        ]
        self.consumer.requests.clear()
        return sorted(refs)

    def seed(self):
        """Initial load, then the first full check stores the baselines."""
        self.run(RUN_MODE_MANUAL)
        assert self.sent() == ALL_DOCS
        self.run(RUN_MODE_INCREMENTAL)
        assert self.sent() == []

    def check(self, kind: str) -> List[str]:
        """One incremental run taking the ``fast`` or the ``full`` line check;
        what it sent."""
        if kind == "full":
            self.age_sweep(minutes=16)
        self.run(RUN_MODE_INCREMENTAL)
        assert len(self.sweep_statements(kind)) == 1, self.statements["fingerprint"]
        return self.sent()

    def during_next_check(self, change):
        """Run ``change`` once, while the next run is reading AutoCount with
        the check query it already loaded."""
        done = []

        def hook(conn, cursor, statement, parameters, context, executemany):
            if "GROUP BY d.doc_key" in statement and not done:
                done.append(statement)
                change()

        sa.event.listen(self.engine, "before_cursor_execute", hook)
        return done


@pytest.fixture
def make_rig(session_factory, consumer, monkeypatch):  # noqa: F811
    # What 0068 moves from and to, as queries the SQLite source can run.
    for entity in ENTITIES:
        monkeypatch.setitem(backfill._PRE_NOTES_FINGERPRINT_QUERIES, entity, OLD_CHECK)
        monkeypatch.setitem(
            DOCUMENT_PRESETS, entity,
            dataclasses.replace(DOCUMENT_PRESETS[entity], fingerprint_query=NEW_CHECK),
        )
    rigs = []

    def make(entity):
        rigs.append(_PushRig(session_factory, consumer, entity))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.db.close()
    RUNTIME.dispose_all()


def _migrate(rig: _PushRig, session_factory):
    """Module Alembic 0068's data step, on its own session."""

    def change():
        with session_factory() as db:
            assert backfill.backfill_line_notes_fingerprint(db, schema=None) == 1
            db.commit()

    return change


def _save_by_hand(rig: _PushRig, session_factory):
    """The operator saves the task with a check query of their own."""

    def change():
        with session_factory() as db:
            config = db.get(type(rig.config), rig.config.id)
            raw = {**config.source_config, "fingerprintQuery": NEW_CHECK}
            EtlService(db).update_task(
                DEFAULT_TENANT_ID, rig.company.id, rig.entity, json.loads(json.dumps(raw))
            )
            db.commit()

    return change


CHANGES = [pytest.param(_migrate, id="migration"), pytest.param(_save_by_hand, id="hand-edit")]


def _assert_only_real_changes_are_sent(rig: _PushRig, kind: str):
    assert rig.check(kind) == [], "unchanged documents were sent again"
    rig.deliver("D001-1", "4")
    assert rig.check(kind) == ["D001"]
    assert rig.check(kind) == []


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", PASSES)
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_run_crossing_a_query_change_resends_nothing(
    make_rig, session_factory, entity, kind, change
):
    rig = make_rig(entity)
    rig.seed()

    crossed = rig.during_next_check(change(rig, session_factory))
    assert rig.check(kind) == []
    assert crossed and "NoteBytes" not in crossed[0], "the crossing run must use the old text"

    _assert_only_real_changes_are_sent(rig, kind)
    assert any("NoteBytes" in s for s, _ in rig.statements["fingerprint"])


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("kind", PASSES)
@pytest.mark.parametrize("entity", ENTITIES)
def test_a_query_change_between_runs_resends_nothing(
    make_rig, session_factory, entity, kind, change
):
    """Guard: no run is going while the text changes."""
    rig = make_rig(entity)
    rig.seed()

    change(rig, session_factory)()

    _assert_only_real_changes_are_sent(rig, kind)
    assert any("NoteBytes" in s for s, _ in rig.statements["fingerprint"])
