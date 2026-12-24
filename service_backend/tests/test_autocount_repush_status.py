"""SS-REPUSH-ALL - a re-push is finished only when nothing waits any more.

The UAC is `documentation/plans/autocount/repush-all-status-acceptance-
criteria.md`. Every test drives the REAL sync handler (through the real
scheduler sweep where the cadence matters) against a made-up AutoCount (an
in-memory table) and a fake CRM behind ``httpx``. All values are made up.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

import modules.autocount.services.company_service as company_module
from app.config import settings
from app.jobs.service import JobService
from app.models import DEFAULT_TENANT_ID, Tenant
from app.models.background_job import JOB_FAILED, JOB_NEEDS_REVIEW, BackgroundJob
from modules.autocount import repush_progress, sinks_sorento
from modules.autocount.canonical.documents import (
    ENTITY_AR_DOCUMENTS,
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
)
from modules.autocount.canonical.masters import ENTITY_CUSTOMER, ENTITY_PRODUCT
from modules.autocount.models import (
    STAGED,
    STAGED_FAILED,
    AcCompany,
    AcEntityConfig,
    AcStagedRecord,
    AcSyncRun,
    AcWatermark,
)
from modules.autocount.repositories import EntityConfigRepository
from modules.autocount.repositories.autocount_repository import StagedRecordRepository
from modules.autocount.routers.companies import _task_response
from modules.autocount.scheduler import sweep_etl_tasks
from modules.autocount.services.company_service import CompanyService
from modules.autocount.services.etl_service import EtlService
from modules.autocount.sinks import LoggingSink
from modules.autocount.sql_source.runtime import RUNTIME
from modules.autocount.sync import AUTOCOUNT_SYNC

from tests.test_autocount_ar_documents_queries import make_rig  # noqa: F401
from tests.test_autocount_ar_documents_queries import rig as ar_rig  # noqa: F401
from tests.test_autocount_bulk_load import (  # noqa: F401
    DB_NAME,
    _config_row,
    _insert_rows,
    _make_rig,
    _rows,
    _run,
    consumer,
)
from tests.test_autocount_so_contract_version_read import crm  # noqa: F401
from tests.test_autocount_so_contract_version_read import rig  # noqa: F401
from tests.test_s13_http_stage_changed_only import rig as http_rig  # noqa: F401

REQUEST = 200
# (a) and (d) at a tenth of the real size; ``REPUSH_TEST_SCALE=10`` runs them
# with the real 12,000 orders and the real 5,000 a run.
SCALE = int(os.environ.get("REPUSH_TEST_SCALE", "1"))
PORTION = 500 * SCALE


class WorkerKilled(BaseException):
    """The process died: nothing in the handler may catch it."""


class FakeCrm:
    """Answers per order: ``verdicts[ref]`` or "created". ``on_request`` runs
    before the answer goes out, so it can see (or kill) a request in the air."""

    def __init__(self) -> None:
        self.verdicts: Dict[str, str] = {}
        self.requests: List[List[Dict[str, Any]]] = []
        self.on_request: Optional[Callable[[int], None]] = None
        self.down = False
        self.in_air = 0
        self.most_in_air = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/contract"):
            return httpx.Response(200, json={
                "version": "2.24", "entities": ["sales_orders", "purchase_orders"],
            })
        if self.down:
            return httpx.Response(503, text="down")
        self.in_air += 1
        self.most_in_air = max(self.most_in_air, self.in_air)
        try:
            records = json.loads(request.content)["records"]
            self.requests.append(records)
            if self.on_request is not None:
                self.on_request(len(self.requests))
            return httpx.Response(200, json={
                "summary": {"total": len(records)},
                "records": [
                    {
                        "source_ref": r["source_ref"], "entity_id": "x",
                        "outcome": self.verdicts.get(r["so_number"], "created"),
                        "error": "made-up answer",
                    }
                    for r in records
                ],
            })
        finally:
            self.in_air -= 1

    @property
    def sent(self) -> List[str]:
        return [r["so_number"] for records in self.requests for r in records]


class World:
    """One active sales order task, its made-up book and the fake CRM."""

    def __init__(self, db, company, config, crm: FakeCrm, client) -> None:
        self.db, self.company, self.config = db, company, config
        self.crm, self.client = crm, client
        self.book: Any = None
        self.statements = 0

    # ── the book ─────────────────────────────────────────────────────────────

    def attach(self, engine: sa.engine.Engine) -> None:
        self.book = engine

        def count(*_args) -> None:
            self.statements += 1

        sa.event.listen(engine, "before_cursor_execute", count)

    def with_real_dates(self) -> None:
        """A book whose change column is a date, not text: the order in which
        waiting records go is read off it."""
        engine = sa.create_engine(
            "sqlite://", poolclass=StaticPool,
            connect_args={"check_same_thread": False, "detect_types": sqlite3.PARSE_DECLTYPES},
        )
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE so (doc_key TEXT PRIMARY KEY, doc_no TEXT, status TEXT, "
                "doc_date TEXT, last_modified TIMESTAMP, created_user TEXT, "
                "modified_user TEXT, branch TEXT)"
            )
            conn.exec_driver_sql(
                "CREATE TABLE so_line (dtl_key TEXT, doc_key TEXT, item TEXT, qty TEXT, note TEXT)"
            )
        RUNTIME.put_engine(self.config.source_config["connectionId"], engine)
        self.attach(engine)

    def order(self, number: int, *, status: Optional[str] = "open", minute: Optional[int] = None):
        stamp = datetime(2026, 9, 1) + timedelta(minutes=number if minute is None else minute)
        return (
            f"D{number:06d}", f"SO-{number:06d}", status, "2026-09-02",
            stamp.strftime("%Y-%m-%d %H:%M:%S"), f"USER{number % 7}", "ADMIN", "BR-01",
        )

    def add(self, *rows) -> None:
        with self.book.begin() as conn:
            conn.exec_driver_sql("INSERT INTO so VALUES (?,?,?,?,?,?,?,?)", list(rows))
            conn.exec_driver_sql(
                "INSERT INTO so_line VALUES (?,?,'P1','2',NULL)",
                [(f"L-{row[0]}", row[0]) for row in rows],
            )

    # ── what a person and the scheduler do ───────────────────────────────────

    def reload(self) -> None:
        self.db.expire_all()

    def press(self) -> None:
        EtlService(self.db).repush_task(DEFAULT_TENANT_ID, self.company.id, ENTITY_SALES_ORDER)

    def run(self, mode: str = "incremental") -> AcSyncRun:
        job = JobService(self.db).create_and_enqueue(
            type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
            payload={
                "companyId": self.company.id, "entityType": ENTITY_SALES_ORDER, "mode": mode,
            },
        )
        self.reload()
        return self.db.query(AcSyncRun).filter(AcSyncRun.job_id == job.id).one()

    def tick(self) -> Optional[AcSyncRun]:
        """The scheduler, at the next moment anything is due."""
        self.reload()
        due = [
            at for at in (self.config.next_incremental_at, self.config.next_reconcile_at) if at
        ]
        before = self.db.query(AcSyncRun).count()
        now = max(min(due), datetime.now(timezone.utc)) if due else datetime.now(timezone.utc)
        sweep_etl_tasks(self.db, now=now)
        self.reload()
        if self.db.query(AcSyncRun).count() == before:
            return None
        return self.db.query(AcSyncRun).order_by(AcSyncRun.finished_at.desc()).first()

    def status(self) -> Dict[str, Any]:
        """What the task page is told, through the real route."""
        login = self.client.post(
            "/auth/login", json={"email": "demo@example.com", "password": "demo1234"}
        )
        self.reload()
        answer = self.client.get(
            f"/autocount/companies/{self.company.id}/entities/{ENTITY_SALES_ORDER}/etl-task",
            headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        )
        assert answer.status_code == 200, answer.text
        return answer.json()

    def state(self):
        body = self.status()
        return (body["repush"] or {}).get("state"), body["waitingToSend"]

    def cursor(self) -> Dict[str, Any]:
        self.reload()
        return self.db.query(AcWatermark).filter(
            AcWatermark.company_id == self.company.id,
            AcWatermark.entity_type == ENTITY_SALES_ORDER,
        ).one().cursor_json


@pytest.fixture
def world(rig, client, monkeypatch) -> World:  # noqa: F811
    db, company, config = rig
    fake = FakeCrm()
    build = company_module.sorento_sink_from_connection
    monkeypatch.setattr(
        company_module, "sorento_sink_from_connection",
        lambda c, k, **kw: _with_transport(build, fake, c, k, kw),
    )
    made = World(db, company, config, fake, client)
    made.attach(RUNTIME._injected[config.source_config["connectionId"]])
    with made.book.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so")
        conn.exec_driver_sql("DELETE FROM so_line")
    # The daily full read half a day away, so no test meets it by accident.
    # The line check of a document task is not what this file is about.
    monkeypatch.setattr("modules.autocount.scheduler._refill_empty_line_check", lambda *_: None)
    away = datetime.now(timezone.utc) + timedelta(hours=12)
    config.source_config = {**config.source_config, "reconcileAt": away.strftime("%H:%M")}
    config.next_incremental_at = datetime.now(timezone.utc) + timedelta(minutes=15)
    config.next_reconcile_at = away
    db.commit()
    return made


def _with_transport(build, fake, config, credentials, kwargs):
    sink = build(config, credentials, **kwargs)
    sink._transport = httpx.MockTransport(fake.handle)
    return sink


def _portion_of(monkeypatch, size: int) -> int:
    """Make one run's portion ``size``; returns what it was."""
    defaults = StagedRecordRepository.list_pending_for_entity.__kwdefaults__
    before = defaults["limit"]
    monkeypatch.setitem(defaults, "limit", size)
    return before


# ── (a) every order arrives once, and "done" only at zero ────────────────────


def test_a_every_order_arrives_once_and_done_comes_only_at_zero(world, monkeypatch):
    orders = 1_200 * SCALE
    _portion_of(monkeypatch, PORTION)
    world.add(*(world.order(n) for n in range(orders)))
    world.press()
    assert world.state() == ("reading", 0)

    first = world.tick()
    assert first.rows_scanned == orders
    assert world.state() == ("sending", 700 * SCALE), "the read is over, the sending is not"

    later = [world.tick()]
    assert world.state() == ("sending", 200 * SCALE)
    later.append(world.tick())
    assert [run.rows_scanned for run in later] == [0, 0], "the queue empties without reading"

    body = world.status()
    assert (body["repush"]["state"], body["waitingToSend"]) == ("done", 0)
    assert body["repush"]["finishedAt"] is not None and body["repush"]["refused"] == 0

    sent = [order for records in world.crm.requests for order in records]
    assert Counter(o["so_number"] for o in sent) == {f"SO-{n:06d}": 1 for n in range(orders)}
    assert all(o["created_by"] == f"USER{int(o['so_number'][3:]) % 7}" for o in sent)


def test_a_the_done_time_is_written_once_and_a_later_change_keeps_it(world):
    world.add(*(world.order(n) for n in range(3)))
    world.press()
    world.tick()
    finished = world.status()["repush"]["finishedAt"]
    assert finished

    world.crm.verdicts["SO-000009"] = "retryable"
    world.add(world.order(9))
    world.run()
    body = world.status()
    assert body["waitingToSend"] == 1
    assert body["repush"]["state"] == "done" and body["repush"]["finishedAt"] == finished

    world.press()
    assert world.status()["repush"]["state"] == "reading", "a new press starts over"


def test_a_no_repush_was_ever_pressed(world):
    world.add(world.order(1))
    world.crm.verdicts["SO-000001"] = "retryable"
    world.run("manual")
    body = world.status()
    assert body["repush"] is None and body["waitingToSend"] == 1


# ── (b) the number is the rows the next pushes take ──────────────────────────


def test_b_the_number_equals_what_the_next_pushes_take(world, monkeypatch):
    db = world.db
    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(7)))
    world.run("manual")

    review = BackgroundJob(
        tenant_id=DEFAULT_TENANT_ID, type=AUTOCOUNT_SYNC, status=JOB_NEEDS_REVIEW, payload_json={},
    )
    other_tenant = Tenant(
        id="t-other", name="Other", slug="other-repush",
        status_id=db.get(Tenant, DEFAULT_TENANT_ID).status_id,
    )
    other = AcCompany(
        tenant_id=DEFAULT_TENANT_ID, connection_id=world.company.connection_id,
        database_name="BOOK_B", company_name="Book B", name="Book B", is_active=True,
    )
    db.add_all([review, other_tenant, other])
    db.commit()
    plain_job = db.query(AcStagedRecord.job_id).first()[0]

    def stray(ref, *, tenant=DEFAULT_TENANT_ID, company=world.company.id,
              entity=ENTITY_SALES_ORDER, job=plain_job):
        db.add(AcStagedRecord(
            tenant_id=tenant, company_id=company, entity_type=entity, job_id=job,
            source_ref=ref, raw_json={}, canonical_json={}, status=STAGED,
        ))

    stray("other-company", company=other.id)
    stray("other-entity", entity=ENTITY_PURCHASE_ORDER)
    stray("other-tenant", tenant=other_tenant.id)
    stray("in-review", job=review.id)
    db.commit()

    everything = StagedRecordRepository(db).list_pending_for_entity(
        DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER,
        job_type=AUTOCOUNT_SYNC, limit=1_000,
    )
    assert world.status()["waitingToSend"] == len(everything) == 5


# ── (c) a worker that dies ───────────────────────────────────────────────────


def test_c_a_killed_worker_repeats_only_the_request_in_the_air(world):
    world.add(*(world.order(n) for n in range(1_000)))
    world.press()

    def die_on_the_third(count: int) -> None:
        if count == 3:
            raise WorkerKilled

    world.crm.on_request = die_on_the_third
    with pytest.raises(WorkerKilled):
        world.tick()
    world.db.rollback()
    world.crm.on_request = None
    assert world.state() == ("sending", 600), "two answers were stored, the third was not"

    # The sweep fails the dead job; the next run goes on.
    world.db.query(BackgroundJob).update({"status": JOB_FAILED})
    world.db.commit()
    world.run()

    in_the_air = {order["so_number"] for order in world.crm.requests[2]}
    times = Counter(world.crm.sent)
    assert len(times) == 1_000, "every order arrived"
    assert {number for number, count in times.items() if count > 1} == in_the_air
    assert len(in_the_air) == REQUEST
    assert world.state() == ("done", 0)


# ── (d) no more load than before ─────────────────────────────────────────────


def test_d_a_repush_loads_the_crm_and_autocount_no_more_than_before(world, monkeypatch):
    assert _portion_of(monkeypatch, PORTION) == 5_000, "a run still takes 5,000 at most"
    monkeypatch.setattr(settings, "autocount_page_size", 400 * SCALE)
    orders = 560 * SCALE
    world.add(*(world.order(n) for n in range(orders)))
    world.press()

    runs = []
    while not runs or world.state()[1]:
        asked, statements = len(world.crm.requests), world.statements
        started, armed = datetime.now(timezone.utc), world.config.next_incremental_at
        run = world.tick()
        requests = world.crm.requests[asked:]
        assert sum(len(records) for records in requests) <= PORTION
        assert max(len(records) for records in requests) <= REQUEST
        # Never pulled closer: a full read leaves the next run where it stood.
        assert world.config.next_incremental_at >= (
            armed if run.mode == "reconcile" else started + timedelta(minutes=15)
        )
        assert run.truncated is False
        runs.append((run.mode, len(requests), world.statements - statements))
    assert world.crm.most_in_air == 1
    # AutoCount statements as on main: two header pages and one line read per
    # order, then one empty page.
    first, second = 5 * SCALE // 2 + (SCALE == 1), 3 * SCALE // 10 + (SCALE == 1)
    assert runs == [("reconcile", first, orders + 2), ("incremental", second, 1)]


# ── (e) pressed while a full read is open ────────────────────────────────────


def test_e_pressed_between_two_runs_of_an_open_read_sends_every_order_again(world, monkeypatch):
    monkeypatch.setattr(settings, "autocount_page_size", 2)
    monkeypatch.setattr(settings, "autocount_run_time_budget_seconds", 0)
    world.add(*(world.order(n) for n in range(7)))
    world.press()
    first = world.tick()
    assert first.truncated is True and len(world.crm.sent) == 2
    assert world.state() == ("reading", 0)

    before = len(world.crm.sent)
    world.press()
    for _ in range(6):
        if world.state()[0] == "done":
            break
        world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[before:]) == {f"SO-{n:06d}": 1 for n in range(7)}


def test_e_a_second_press_updates_the_waiting_orders_and_never_doubles_them(world, monkeypatch):
    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(6)))
    world.press()
    world.tick()
    assert world.state() == ("sending", 4)
    before = len(world.crm.sent)
    world.press()
    assert world.state() == ("reading", 4)
    world.tick()
    assert world.state() == ("sending", 4), "6 read again, 4 of them updated in place, 2 sent"
    world.tick()
    world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[before:]) == {f"SO-{n:06d}": 1 for n in range(6)}


# ── (f) paused, resumed, off hours ───────────────────────────────────────────


def test_f_nothing_is_sent_while_paused_and_it_goes_on_after(world, monkeypatch):
    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(5)))
    world.press()
    world.tick()
    service = EtlService(world.db)
    service.pause_task(DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER)
    assert world.tick() is None and len(world.crm.sent) == 2
    body = world.status()
    assert body["etlStatus"] == "paused" and body["waitingToSend"] == 3
    assert body["repush"]["state"] == "sending" and body["sendResumesAt"] is None

    service.resume_task(DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER)
    world.tick()
    world.tick()
    assert world.state() == ("done", 0) and len(world.crm.sent) == 5


def test_f_a_repush_pressed_while_paused_reads_right_after_resume(world):
    world.add(world.order(1))
    world.run("manual")
    service = EtlService(world.db)
    service.pause_task(DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER)
    world.press()
    assert world.tick() is None
    service.resume_task(DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER)
    world.reload()
    assert world.config.next_reconcile_at <= datetime.now(timezone.utc)
    assert world.tick().mode == "reconcile"
    assert world.state() == ("done", 0)


def test_f_off_hours_say_when_sending_goes_on(world, monkeypatch):
    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(5)))
    now = datetime.now(timezone.utc)
    end = (now + timedelta(hours=2)).replace(second=0, microsecond=0)
    world.config.source_config = {
        **world.config.source_config, "quietHoursEnabled": True, "quietHoursTimezone": "UTC",
        "quietHoursStart": (now - timedelta(hours=1)).strftime("%H:%M"),
        "quietHoursEnd": end.strftime("%H:%M"),
    }
    world.db.commit()
    world.press()
    world.tick()  # the full read is never held back
    sent = len(world.crm.sent)
    sweep_etl_tasks(world.db, now=datetime.now(timezone.utc))
    assert len(world.crm.sent) == sent == 2
    body = world.status()
    assert body["waitingToSend"] == 3
    assert datetime.fromisoformat(body["sendResumesAt"]) == end


def test_f_a_normal_wait_between_two_runs_is_not_off_hours(world, monkeypatch):
    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(5)))
    world.press()
    world.tick()
    assert world.status()["waitingToSend"] == 3
    assert world.status()["sendResumesAt"] is None


def test_f_a_run_that_sent_none_gives_its_error(world):
    world.add(world.order(1))
    world.crm.down = True
    world.press()
    world.tick()
    body = world.status()
    assert body["repush"]["state"] == "sending" and body["waitingToSend"] == 1
    assert body["sendError"] == body["lastRunError"] and body["sendError"]
    world.crm.down = False
    world.tick()
    assert world.state() == ("done", 0) and world.status()["sendError"] is None


# ── (g) refused is not waiting, "retry" is ───────────────────────────────────


def test_g_refused_orders_are_counted_beside_all_sent(world):
    world.add(*(world.order(n) for n in range(20)))
    world.add(world.order(20, status=None))  # cannot be mapped
    world.crm.verdicts.update({f"SO-{n:06d}": "failed" for n in range(11)})
    world.press()
    world.tick()
    body = world.status()
    assert body["repush"]["state"] == "done" and body["waitingToSend"] == 0
    assert body["repush"]["refused"] == 12
    sent = len(world.crm.sent)
    world.tick()
    assert len(world.crm.sent) == sent, "a refused order is never sent again by itself"


def test_g_a_refusal_before_the_press_is_not_counted_when_it_goes_through_now(world):
    world.add(*(world.order(n) for n in range(3)))
    world.crm.verdicts["SO-000001"] = "failed"
    world.run("manual")
    old = world.db.query(AcStagedRecord).filter(AcStagedRecord.status == STAGED_FAILED).one()
    old.created_at = old.last_offered_at = datetime.now(timezone.utc) - timedelta(days=1)
    world.db.commit()
    world.crm.verdicts.clear()
    world.press()
    world.tick()
    assert world.status()["repush"]["refused"] == 0


def test_g_orders_the_crm_wants_later_stay_in_the_number(world):
    world.add(*(world.order(n) for n in range(20)))
    world.crm.verdicts.update({f"SO-{n:06d}": "retryable" for n in range(5)})
    world.press()
    world.tick()
    assert world.state() == ("sending", 5)
    world.tick()
    assert world.state() == ("sending", 5)
    world.crm.verdicts.clear()
    world.tick()
    assert world.state() == ("done", 0)


# ── (h) a new order goes first ───────────────────────────────────────────────


def test_h_a_new_order_goes_before_the_ones_that_wait(world, monkeypatch):
    _portion_of(monkeypatch, 2)
    world.with_real_dates()
    world.add(*(world.order(n) for n in range(8)))
    world.press()
    world.tick()
    world.add(world.order(99))
    before = len(world.crm.sent)
    world.tick()
    assert world.crm.sent[before] == "SO-000099"
    assert world.state() == ("sending", 5)


# ── (i) the task without a change column, and the open API task ──────────────


def _task_status(db, company_id: str, entity_type: str) -> Dict[str, Any]:
    db.expire_all()
    view = EtlService(db).get_task(DEFAULT_TENANT_ID, company_id, entity_type)
    return _task_response(view).model_dump(mode="json")


def test_i_a_task_without_a_change_column_shows_the_same_states(
    session_factory, consumer  # noqa: F811
):
    company_id, _connection, engine = _make_rig(session_factory)
    _insert_rows(engine, _rows(5))
    db = session_factory()
    config = _config_row(db, company_id)
    config.source_config = {**config.source_config, "watermarkColumn": None}
    db.commit()

    def state():
        body = _task_status(db, company_id, ENTITY_CUSTOMER)
        return body["repush"]["state"], body["waitingToSend"], body["repush"]["finishedAt"]

    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    assert state() == ("reading", 0, None)
    later = {f"{DB_NAME}:300-B{n:04d}": ["retryable"] for n in range(3)}
    consumer.script.update(later)
    # Every run of such a task reads all of it, so an incremental one completes
    # the read too.
    _run(db, company_id, "incremental")
    assert state() == ("sending", 3, None)
    consumer.script.clear()
    _run(db, company_id, "incremental")
    assert state()[:2] == ("done", 0) and state()[2]
    db.close()


def test_i_an_open_api_task_shows_the_same_states(http_rig, monkeypatch):  # noqa: F811
    from tests.test_s13_http_stage_changed_only import _bare_array, _item
    from tests.test_s13_http_stage_changed_only import _run as run_http

    _portion_of(monkeypatch, 2)
    db, company = http_rig
    config = EntityConfigRepository(db).get(DEFAULT_TENANT_ID, company.id, ENTITY_PRODUCT)
    config.etl_status = "active"
    db.commit()
    book = _bare_array([_item(f"P{n}") for n in range(5)])

    def state():
        body = _task_status(db, company.id, ENTITY_PRODUCT)
        return body["repush"]["state"], body["waitingToSend"]

    EtlService(db).repush_task(DEFAULT_TENANT_ID, company.id, ENTITY_PRODUCT)
    assert state() == ("reading", 0)
    run_http(db, company.id, book)
    assert state() == ("sending", 3)
    run_http(db, company.id, book)
    run_http(db, company.id, book)
    assert state() == ("done", 0)

    # A new push target sends everything again: the same states, not an old
    # "all sent" about the target before it.
    company.sink_impl = "sorento"
    db.commit()
    CompanyService(db).set_sink_target(
        DEFAULT_TENANT_ID, company.id, sink_impl="logging",
        sink_connection_id=None,
    )
    assert state() == ("reading", 0)


# ── the record survives everything that rewrites the cursor ──────────────────


def _reading_token(world) -> Optional[str]:
    return repush_progress.token(world.cursor())


def test_the_record_survives_a_save_a_key_reshape_and_a_history_refetch(world):
    world.add(world.order(1))
    world.run("manual")
    world.press()
    token = _reading_token(world)
    assert token

    # A key reshape rewrites the cursor from nothing at run time.
    world.config.source_config = {**world.config.source_config, "keyColumns": ["doc_no"]}
    world.db.commit()
    world.run("incremental")
    assert _reading_token(world) == token
    assert world.state()[0] == "reading", "an incremental run is not the full read"

    CompanyService(world.db).refetch_entity(
        DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER
    )
    assert _reading_token(world) == token


def test_a_read_that_began_before_the_press_never_completes_it():
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    first = repush_progress.start(None, now=now)
    second = repush_progress.start(first, now=now + timedelta(minutes=1))
    untouched = repush_progress.mark_read(second, repush_progress.token(first), now=now)
    assert repush_progress.is_reading(untouched)
    assert repush_progress.is_reading(repush_progress.mark_read(second, None, now=now))


def test_a_write_never_changes_the_stored_dict_in_place():
    now = datetime(2026, 9, 1, tzinfo=timezone.utc)
    stored = {"pass": {"complete": False}, "sqlWatermark": "x"}
    started = repush_progress.start(stored, now=now)
    assert stored == {"pass": {"complete": False}, "sqlWatermark": "x"}
    assert started["pass"] is None and started["sqlWatermark"] == "x"
    read = repush_progress.mark_read(started, repush_progress.token(started), now=now)
    assert started["repush"]["readAt"] is None and read["repush"]["readAt"]


# ── (k) only who may read the task ───────────────────────────────────────────


def test_k_the_number_is_only_for_who_may_read_the_task(world, client):
    path = f"/autocount/companies/{world.company.id}/entities/{ENTITY_SALES_ORDER}/etl-task"
    assert client.get(path).status_code == 401
    from tests.test_autocount_etl_task_routes import _auth, _limited_user

    _limited_user(world.db, ["autocount.sync.read"], "noread@example.com")
    answer = client.get(path, headers=_auth(client, "noread@example.com", "limited1234"))
    assert answer.status_code == 403
    assert "waitingToSend" not in answer.text


# ── review round: a stop at the wrong moment, and the guards behind "done" ───


class ApiTask:
    """The open API product task, active, with a made-up book of items."""

    def __init__(self, db, company, count: int) -> None:
        from tests.test_s13_http_stage_changed_only import _bare_array, _item

        self.db, self.company = db, company
        config = EntityConfigRepository(db).get(DEFAULT_TENANT_ID, company.id, ENTITY_PRODUCT)
        config.etl_status = "active"
        db.commit()
        self.rows = [_item(f"P{n}") for n in range(count)]
        self.answer: Callable[[httpx.Request], httpx.Response] = _bare_array(self.rows)

    def press(self) -> None:
        EtlService(self.db).repush_task(DEFAULT_TENANT_ID, self.company.id, ENTITY_PRODUCT)

    def run(self, answer=None) -> None:
        from tests.test_s13_http_stage_changed_only import _run as run_http

        run_http(self.db, self.company.id, answer or self.answer)

    def reconfigure(self, **changes) -> None:
        self.db.expire_all()
        config = EntityConfigRepository(self.db).get(
            DEFAULT_TENANT_ID, self.company.id, ENTITY_PRODUCT
        )
        config.source_config = {**config.source_config, **changes}
        self.db.commit()

    def state(self):
        body = _task_status(self.db, self.company.id, ENTITY_PRODUCT)
        return (body["repush"] or {}).get("state"), body["waitingToSend"]

    def pushed(self) -> Counter:
        self.db.expire_all()
        return Counter(
            ref.rsplit(":", 1)[-1] for (ref,) in self.db.query(AcStagedRecord.source_ref).filter(
                AcStagedRecord.company_id == self.company.id, AcStagedRecord.status == "PUSHED",
            )
        )


def _kill_the_third_mapping(monkeypatch) -> None:
    from modules.autocount.mapping import MappingEngine

    mapped, original = [], MappingEngine.map_document

    def die_on_the_third(self, raw):
        mapped.append(raw)
        if len(mapped) == 3:
            raise WorkerKilled
        return original(self, raw)

    monkeypatch.setattr(MappingEngine, "map_document", die_on_the_third)


def test_c_an_api_task_killed_while_it_stores_sends_every_record_again(
    http_rig, monkeypatch  # noqa: F811
):
    task = ApiTask(*http_rig, 6)
    task.run()
    assert task.pushed() == {f"P{n}": 1 for n in range(6)}

    task.press()
    with monkeypatch.context() as patched:
        _kill_the_third_mapping(patched)
        with pytest.raises(WorkerKilled):
            task.run()
    task.db.rollback()
    task.db.query(BackgroundJob).filter(BackgroundJob.status != "done").update(
        {"status": JOB_FAILED}
    )
    task.db.commit()
    assert task.state() == ("reading", 2)

    task.run()
    assert task.pushed() == {f"P{n}": 2 for n in range(6)}, "none may be left out"
    assert task.state() == ("done", 0)


def test_an_api_read_that_began_before_a_target_switch_never_completes_it(http_rig):  # noqa: F811
    task = ApiTask(*http_rig, 4)
    task.company.sink_impl = "sorento"
    task.db.commit()

    def switched_meanwhile(request: httpx.Request) -> httpx.Response:
        CompanyService(task.db).set_sink_target(
            DEFAULT_TENANT_ID, task.company.id, sink_impl="logging", sink_connection_id=None,
        )
        return task.answer(request)

    task.run(switched_meanwhile)
    assert task.state()[0] == "reading", "this read began before the switch"
    before = task.pushed()
    task.run()
    assert task.state() == ("done", 0)
    assert task.pushed() - before == {f"P{n}": 1 for n in range(4)}


def test_a_read_that_cannot_prove_it_is_complete_is_not_done(http_rig):  # noqa: F811
    task = ApiTask(*http_rig, 3)

    def one_short(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", request.url.params.get("Page", "1")))
        return httpx.Response(200, json={
            "TotalCount": 4, "Page": page, "PageSize": 50, "TotalPages": 1,
            "Data": task.rows if page == 1 else [],
        })

    task.press()
    task.run(one_short)
    assert task.pushed() == {f"P{n}": 1 for n in range(3)}
    assert task.state() == ("reading", 0), "a record is missing from this read"
    task.run()
    assert task.state() == ("done", 0)


def test_the_record_survives_an_api_task_with_a_change_column(http_rig, monkeypatch):  # noqa: F811
    _portion_of(monkeypatch, 2)
    task = ApiTask(*http_rig, 3)
    task.reconfigure(watermarkField="LastModified")
    task.press()
    task.run()
    assert task.state()[0] == "reading", "a run from the change column on is not the full read"
    cursor = task.db.query(AcWatermark).filter(
        AcWatermark.company_id == task.company.id, AcWatermark.entity_type == ENTITY_PRODUCT,
    ).one().cursor_json
    assert len(cursor) > 1, "the run wrote its own position too"


@pytest.mark.parametrize("page_size", [2, 50])
def test_e_a_run_declared_dead_never_undoes_a_later_press(world, monkeypatch, page_size):
    """The sweep declares a silent run dead, the owner presses again, and then
    the run comes back from its read."""
    from modules.autocount.sql_source.source import SqlDbSource

    monkeypatch.setattr(settings, "autocount_page_size", page_size)
    world.add(*(world.order(n) for n in range(7)))
    world.press()
    read, pressed = SqlDbSource.fetch_page, []

    def slow_read(self, cursor):
        page = read(self, cursor)
        if not pressed and (page_size == 50 or cursor.pages_done == 1):
            pressed.append(True)
            world.db.query(BackgroundJob).update({"status": JOB_FAILED})
            world.db.commit()
            world.press()
        return page

    monkeypatch.setattr(SqlDbSource, "fetch_page", slow_read)
    world.tick()
    assert pressed and world.state()[0] == "reading"
    assert not world.cursor().get("pass"), "the closed read stays closed"
    before = len(world.crm.sent)
    world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[before:]) == {f"SO-{n:06d}": 1 for n in range(7)}


def _source_down(world, down: bool) -> None:
    with world.book.begin() as conn:
        conn.exec_driver_sql(
            "ALTER TABLE so RENAME TO so_away" if down else "ALTER TABLE so_away RENAME TO so"
        )


def test_a_first_read_that_fails_gives_its_error_and_is_tried_again(world):
    world.add(*(world.order(n) for n in range(3)))
    world.press()
    assert world.status()["sendError"] is None
    _source_down(world, True)
    assert world.tick().outcome == "FAILED"
    body = world.status()
    assert body["repush"]["state"] == "reading"
    assert body["sendError"] and body["sendError"] == body["lastRunError"]
    _source_down(world, False)

    # At the task's own pace: a normal run in between, so a full read that
    # keeps failing never holds back new changes.
    modes = [world.tick().mode, world.tick().mode]
    assert modes == ["incremental", "reconcile"]
    assert world.state() == ("done", 0) and len(set(world.crm.sent)) == 3
    assert world.status()["sendError"] is None
    assert world.tick().mode == "incremental", "nothing is read in full after that"


def test_an_error_from_before_the_press_is_not_the_answer_to_it(world):
    world.add(world.order(1))
    _source_down(world, True)
    assert world.run("manual").outcome == "FAILED"
    _source_down(world, False)
    world.press()
    body = world.status()
    assert body["lastRunError"] and body["sendError"] is None


def test_run_now_during_an_open_read_goes_on_with_it(world, monkeypatch):
    monkeypatch.setattr(settings, "autocount_page_size", 2)
    monkeypatch.setattr(settings, "autocount_run_time_budget_seconds", 0)
    world.add(*(world.order(n) for n in range(4)))
    world.press()
    assert world.tick().truncated is True
    monkeypatch.setattr(settings, "autocount_run_time_budget_seconds", 600)
    assert world.run("manual").mode == "reconcile"
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent) == _numbers(4)


def test_a_draft_task_shows_no_repush(world):
    world.add(world.order(1))
    world.press()
    world.config.etl_status = "draft"
    world.db.commit()
    assert world.status()["repush"] is None


# ── nothing may hide an order that still has to go ───────────────────────────


def _pause(db, company_id: str, entity_type: str) -> None:
    EtlService(db).pause_task(DEFAULT_TENANT_ID, company_id, entity_type)


def _numbers(count: int) -> Counter:
    return Counter({f"SO-{n:06d}": 1 for n in range(count)})


def test_a_read_the_delete_guard_throws_away_is_sent_after_the_next_one(world):
    """The guard drops what the run stored; those orders must not count as seen."""
    orders = [world.order(n) for n in range(120)]
    world.add(*orders)
    world.press()
    world.tick()
    assert world.state() == ("done", 0)
    world.press()
    before = len(world.crm.sent)
    with world.book.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so WHERE doc_key >= 'D000060'")
    assert world.tick().outcome == "FAILED"
    assert world.state() == ("reading", 0)
    with world.book.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so")
        conn.exec_driver_sql("DELETE FROM so_line")
    world.add(*orders)
    for _ in range(2):
        world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[before:]) == _numbers(120)


def test_a_filter_error_on_a_later_page_loses_no_order(world, monkeypatch):
    from modules.autocount.sql_source.errors import SqlFilterFormulaError
    from modules.autocount.sql_source.source import SqlDbSource

    monkeypatch.setattr(settings, "autocount_page_size", 3)
    world.add(*(world.order(n) for n in range(6)))
    world.press()
    world.tick()
    world.press()
    before, read, failed = len(world.crm.sent), SqlDbSource.fetch_page, []

    def fail_once(self, cursor):
        if cursor.pages_done == 1 and not failed:
            failed.append(True)
            raise SqlFilterFormulaError("made-up filter error")
        return read(self, cursor)

    monkeypatch.setattr(SqlDbSource, "fetch_page", fail_once)
    assert world.tick().outcome == "FAILED"
    assert world.state() == ("reading", 3)
    world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[before:]) == _numbers(6)


def test_a_full_read_that_keeps_failing_is_tried_twice_an_hour_at_most(world):
    world.add(*(world.order(n) for n in range(3)))
    world.press()
    _source_down(world, True)

    def tick_now() -> str:
        # Eight ticks within minutes, not at the task's 15 minutes each.
        world.config.next_incremental_at = datetime.now(timezone.utc)
        world.db.commit()
        return world.tick().mode

    modes = [tick_now() for _ in range(8)]
    assert modes.count("reconcile") == 2, modes
    world.db.query(AcSyncRun).update(
        {"finished_at": datetime.now(timezone.utc) - timedelta(minutes=61)}
    )
    world.db.commit()
    _source_down(world, False)
    assert "reconcile" in [tick_now(), tick_now()]
    assert world.state() == ("done", 0)


def test_f_paused_while_a_run_reads_keeps_its_orders_waiting(world, monkeypatch):
    from modules.autocount.sql_source.source import SqlDbSource

    world.add(*(world.order(n) for n in range(5)))
    world.press()
    read = SqlDbSource.fetch_page

    def pause_then_read(self, cursor):
        _pause(world.db, world.company.id, ENTITY_SALES_ORDER)
        return read(self, cursor)

    with monkeypatch.context() as patch:
        patch.setattr(SqlDbSource, "fetch_page", pause_then_read)
        world.tick()
    assert world.crm.sent == [] and world.state() == ("sending", 5)
    assert world.db.query(BackgroundJob).filter(
        BackgroundJob.type == AUTOCOUNT_SYNC
    ).one().status == "done", "an active task has no approval step to wait at"
    EtlService(world.db).resume_task(DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER)
    world.tick()
    assert world.state() == ("done", 0) and Counter(world.crm.sent) == _numbers(5)


def test_f_an_api_task_paused_while_it_reads_keeps_its_records_waiting(http_rig):  # noqa: F811
    task = ApiTask(*http_rig, 4)
    task.press()
    paused: List[bool] = []

    def pause_then_answer(request: httpx.Request) -> httpx.Response:
        if not paused:
            paused.append(True)
            _pause(task.db, task.company.id, ENTITY_PRODUCT)
        return task.answer(request)

    task.run(pause_then_answer)
    assert not task.pushed() and task.state() == ("sending", 4)
    EtlService(task.db).resume_task(DEFAULT_TENANT_ID, task.company.id, ENTITY_PRODUCT)
    task.run()
    assert task.state() == ("done", 0) and len(task.pushed()) == 4


def _press_after_staging(world, monkeypatch, *, call: int = 1) -> List[int]:
    """The ``call``-th time a run has stored its orders and not yet written
    down that it saw them: the run is declared dead, another one sends what it
    stored, and the owner presses. Holds how many had gone by then."""
    import modules.autocount.sync as sync_module

    stage, calls, gone = sync_module._stage_documents, [], []

    def staged_then_pressed(*args, **kwargs):
        result = stage(*args, **kwargs)
        calls.append(True)
        if len(calls) == call:
            world.db.query(BackgroundJob).update({"status": JOB_FAILED})
            world.db.commit()
            world.run()
            world.press()
            gone.append(len(world.crm.sent))
        return result

    monkeypatch.setattr(sync_module, "_stage_documents", staged_then_pressed)
    return gone


def test_e_a_dead_run_never_marks_its_stored_orders_as_seen_after_a_press(world, monkeypatch):
    world.add(*(world.order(n) for n in range(5)))
    world.press()
    gone = _press_after_staging(world, monkeypatch)
    world.tick()
    for _ in range(2):
        world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[gone[0]:]) == _numbers(5)


def test_e_the_line_check_of_a_dead_run_marks_nothing_as_seen_after_a_press(world, monkeypatch):
    world.add(*(world.order(n) for n in range(3)))
    monkeypatch.setattr(settings, "autocount_fingerprint_sweep_minutes", 0)
    world.config.source_config = {
        **world.config.source_config,
        "fingerprintQuery": "SELECT doc_key AS DocKey, SUM(qty) AS q FROM so_line "
                                "WHERE :from_date IS NOT NULL GROUP BY doc_key",
    }
    world.db.commit()
    world.run()
    world.run()
    with world.book.begin() as conn:
        conn.exec_driver_sql("UPDATE so_line SET qty = '9' WHERE doc_key = 'D000001'")
    # The page stores first, then the line check.
    gone = _press_after_staging(world, monkeypatch, call=2)
    world.run()
    assert gone, "the line check stored the changed order"
    world.tick()
    assert world.state() == ("done", 0)
    assert Counter(world.crm.sent[gone[0]:]) == _numbers(3)


@pytest.mark.parametrize("moment", ["the read completes", "the last one is sent"])
def test_a_target_switched_just_then_is_never_overwritten(http_rig, monkeypatch, moment):  # noqa: F811
    """Another request changes the target between a run's look at the record
    and its write."""
    from sqlalchemy.orm import Session

    from modules.autocount import repush_progress

    task = ApiTask(*http_rig, 4)
    company_id, bind = task.company.id, task.db.get_bind()
    task.company.sink_impl = "sorento"
    task.db.commit()
    task.press()
    switched: List[bool] = []

    def switch() -> None:
        if not switched:
            switched.append(True)
            with Session(bind=bind, autoflush=False) as other:
                CompanyService(other).set_sink_target(
                    DEFAULT_TENANT_ID, company_id, sink_impl="logging"
                )

    refresh = Session.refresh

    def switched_before_the_lock(self, instance, *args, **kwargs):
        # The lock makes the other request go first or wait: it goes first.
        if kwargs.get("with_for_update") and isinstance(instance, AcWatermark):
            locks.append(True)
            if len(locks) == (1 if moment == "the read completes" else 2):
                switch()
        return refresh(self, instance, *args, **kwargs)

    locks: List[bool] = []
    monkeypatch.setattr(Session, "refresh", switched_before_the_lock)
    monkeypatch.setattr(
        CompanyService, "sink_for_company", lambda self, *a, **k: LoggingSink()
    )
    task.run()
    assert switched and task.state()[0] == "reading"
    task.run()
    assert task.state() == ("done", 0)
    assert repush_progress.token(
        task.db.query(AcWatermark).filter(
            AcWatermark.company_id == company_id, AcWatermark.entity_type == ENTITY_PRODUCT,
        ).one().cursor_json
    )


def test_done_never_shows_before_its_time_is_written(world, monkeypatch):
    """The worker died after the last answer, before it wrote the time."""
    import modules.autocount.sync as sync_module

    world.add(*(world.order(n) for n in range(3)))
    world.press()

    def die(*_args, **_kwargs):
        raise WorkerKilled

    with monkeypatch.context() as patch:
        patch.setattr(sync_module, "_finish_repush", die)
        with pytest.raises(WorkerKilled):
            world.tick()
    world.db.rollback()
    world.db.query(BackgroundJob).update({"status": JOB_FAILED})
    world.db.commit()
    assert world.state() == ("sending", 0)
    world.run()
    body = world.status()["repush"]
    assert body["state"] == "done" and body["finishedAt"]


def test_all_sent_goes_when_an_sql_task_gets_a_new_target(world):
    world.add(world.order(1))
    world.press()
    world.tick()
    assert world.state() == ("done", 0)
    CompanyService(world.db).set_sink_target(
        DEFAULT_TENANT_ID, world.company.id, sink_impl="logging"
    )
    assert world.status()["repush"] is None


@pytest.mark.parametrize("path", ["paged", "api"])
def test_a_run_writes_its_position_only_while_it_holds_the_row(
    world, http_rig, monkeypatch, path,  # noqa: F811
):
    """SQLite ignores row locks, so this checks the rule itself: from the
    locked read of the row to the commit, and no write of the cursor outside."""
    from sqlalchemy.orm import Session

    held: List[Any] = []
    writes: List[bool] = []
    refresh, commit = Session.refresh, Session.commit

    def locked(self, instance, *args, **kwargs):
        refresh(self, instance, *args, **kwargs)
        if kwargs.get("with_for_update") and isinstance(instance, AcWatermark):
            held[:] = [self]

    def released(self):
        commit(self)
        if held == [self]:  # the heartbeat commits a session of its own
            held.clear()

    def written(_target, value, _old, _initiator):
        writes.append(bool(held))
        return value

    if path == "paged":
        monkeypatch.setattr(settings, "autocount_page_size", 2)
        world.add(*(world.order(n) for n in range(4)))
        world.press()
        run, state = world.tick, world.state
    else:
        task = ApiTask(*http_rig, 4)
        task.press()
        run, state = task.run, task.state
    monkeypatch.setattr(Session, "refresh", locked)
    monkeypatch.setattr(Session, "commit", released)
    sa.event.listen(AcWatermark.cursor_json, "set", written, retval=True)
    try:
        run()
    finally:
        sa.event.remove(AcWatermark.cursor_json, "set", written)
    assert state() == ("done", 0)
    assert writes and all(writes), writes


# ── a run declared dead while it is SENDING, and a draft in between ──────────


def _dead_then_pressed(world) -> None:
    """In another session, as in production: the running job is declared dead,
    every order changes, the owner presses, and a new run reads and sends."""
    from sqlalchemy.orm import Session

    company_id = world.company.id
    with Session(bind=world.db.get_bind(), autoflush=False) as other:
        other.query(BackgroundJob).update({"status": JOB_FAILED})
        other.commit()
        with world.book.begin() as conn:
            conn.exec_driver_sql("UPDATE so SET created_user = 'NEW'")
        EtlService(other).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_SALES_ORDER)
        JobService(other).create_and_enqueue(
            type=AUTOCOUNT_SYNC, tenant_id=DEFAULT_TENANT_ID,
            payload={
                "companyId": company_id, "entityType": ENTITY_SALES_ORDER, "mode": "reconcile",
            },
        )


@pytest.mark.parametrize("frozen", ["with a request in the air", "before its first request"])
def test_e_a_dead_run_that_still_sends_never_marks_an_order_of_a_later_press(
    world, monkeypatch, frozen,
):
    from modules.autocount.services.sync_service import SyncService

    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(6)))
    if frozen == "with a request in the air":
        def pressed(_count: int) -> None:
            world.crm.on_request = None
            _dead_then_pressed(world)

        world.crm.on_request = pressed
    else:
        send, once = SyncService._auto_push_upserts, []

        def frozen_send(self, pending, **kwargs):
            if not once:
                once.append(True)
                _dead_then_pressed(world)
            return send(self, pending, **kwargs)

        monkeypatch.setattr(SyncService, "_auto_push_upserts", frozen_send)
    world.run()
    for _ in range(4):
        if world.state()[0] == "done":
            break
        world.run()
    assert world.state() == ("done", 0)
    last = {r["so_number"]: r["created_by"] for sent in world.crm.requests for r in sent}
    assert last == {f"SO-{n:06d}": "NEW" for n in range(6)}
    after = world.crm.requests[1:] if frozen.startswith("with") else world.crm.requests
    assert Counter(r["so_number"] for sent in after for r in sent) == _numbers(6)


def test_e_a_dead_run_never_marks_a_delete_after_a_press(world, monkeypatch):
    from modules.autocount.services.sync_service import SyncService

    calls: List[str] = []

    class Sink:
        def delete_batch(self, refs, on_chunk):
            calls.append("sent")
            on_chunk(refs, [{"source_ref": r, "outcome": "deleted"} for r in refs], None)

    row = AcStagedRecord(
        tenant_id=DEFAULT_TENANT_ID, company_id=world.company.id,
        entity_type=ENTITY_SALES_ORDER, job_id="gone", source_ref="x", op="delete", status=STAGED,
    )
    world.db.add(row)
    world.db.commit()

    def push(*answers: bool) -> str:
        left = list(answers)
        SyncService(world.db)._auto_push_deletes(
            [row], sink=Sink(), tenant_id=DEFAULT_TENANT_ID, company_id=world.company.id,
            entity_type=ENTITY_SALES_ORDER, job_id="gone", summary={},
            still_ours=lambda: left.pop(0),
        )
        world.db.expire_all()
        return row.status

    assert push(False) == STAGED and calls == []
    assert push(True, False) == STAGED and calls == ["sent"]
    assert push(True, True) == "PUSHED"


def _activate(db, company_id: str, entity_type: str) -> None:
    config = EntityConfigRepository(db).get(DEFAULT_TENANT_ID, company_id, entity_type)
    config.last_preview_at = datetime.now(timezone.utc)
    config.last_preview_failed_count = 0
    db.commit()
    EtlService(db).activate_task(DEFAULT_TENANT_ID, company_id, entity_type)


def test_a_draft_that_reads_a_queued_repush_never_makes_it_done(world):
    """Pressed, then a save makes the task a draft before the worker begins:
    what that run stores waits behind an approval."""
    world.add(*(world.order(n) for n in range(4)))
    world.press()
    world.config.etl_status = "draft"
    world.db.commit()
    world.run("reconcile")
    assert world.crm.sent == []
    _activate(world.db, world.company.id, ENTITY_SALES_ORDER)
    assert world.state()[0] == "reading"
    assert world.tick().mode == "reconcile"
    assert world.state() == ("done", 0) and Counter(world.crm.sent) == _numbers(4)


def test_a_finished_repush_is_not_started_over_by_an_activation(world):
    world.add(*(world.order(n) for n in range(3)))
    world.press()
    world.tick()
    world.config.etl_status = "draft"
    world.db.commit()
    _activate(world.db, world.company.id, ENTITY_SALES_ORDER)
    world.tick()
    assert world.state() == ("done", 0) and Counter(world.crm.sent) == _numbers(3)


# ── the row lock is short, and older content never replaces newer ────────────


@pytest.mark.parametrize("op", ["upsert", "delete"])
def test_an_answer_that_marks_nothing_leaves_the_row_unlocked(world, monkeypatch, op):
    """"Later" for a whole request: the next one must not go out with the row
    locked, or a new target and a press would wait for the CRM. (SQLite ignores
    the lock, so the rule itself is checked: a commit after every answer.)"""
    from modules.autocount.services import sync_service

    held: List[bool] = []
    commit = world.db.commit

    def released() -> None:
        commit()
        held.clear()

    def still_ours() -> bool:
        held[:] = [True]
        return True

    class Sink:
        def write_batch(self, records, request_id, on_chunk):
            assert not held
            on_chunk(records, [
                sync_service.WriteResult(ok=False, sink="test", outcome="retryable", message="later")
                for _ in records
            ], None)
            assert not held

        def delete_batch(self, refs, on_chunk):
            assert not held
            on_chunk(refs, [], None)
            assert not held

    world.add(world.order(1))
    world.config.etl_status = "paused"
    world.db.commit()
    world.run()
    row = world.db.query(AcStagedRecord).one()
    row.op = op
    world.db.commit()
    monkeypatch.setattr(world.db, "commit", released)
    push = sync_service.SyncService(world.db)
    summary: Dict[str, Any] = {}
    common = {"sink": Sink(), "job_id": "gone", "summary": summary, "still_ours": still_ours}
    if op == "upsert":
        push._auto_push_upserts([row], **common)
    else:
        push._auto_push_deletes(
            [row], tenant_id=DEFAULT_TENANT_ID, company_id=world.company.id,
            entity_type=ENTITY_SALES_ORDER, **common,
        )
    assert summary["requests"] == 1 and not summary.get("requestsFailed"), summary
    assert row.status == STAGED


def test_e_a_dead_run_that_wakes_after_its_read_never_stores_older_content(world, monkeypatch):
    from modules.autocount.sql_source.source import SqlDbSource

    _portion_of(monkeypatch, 2)
    world.add(*(world.order(n) for n in range(6)))
    read, once = SqlDbSource.fetch_page, []

    def slow_read(self, cursor):
        page = read(self, cursor)
        if not once:
            once.append(True)
            _dead_then_pressed(world)
        return page

    monkeypatch.setattr(SqlDbSource, "fetch_page", slow_read)
    world.run()
    for _ in range(4):
        if world.state()[0] == "done":
            break
        world.run()
    assert world.state() == ("done", 0)
    sent = {r["so_number"]: r["created_by"] for records in world.crm.requests for r in records}
    assert sent == {f"SO-{n:06d}": "NEW" for n in range(6)}


def test_e_a_dead_api_run_that_wakes_after_its_read_stores_nothing(http_rig):  # noqa: F811
    task = ApiTask(*http_rig, 4)
    task.press()
    woke: List[bool] = []

    def slow_answer(request: httpx.Request) -> httpx.Response:
        if not woke:
            woke.append(True)
            task.db.query(BackgroundJob).update({"status": JOB_FAILED})
            task.db.commit()
            task.press()
        return task.answer(request)

    task.run(slow_answer)
    assert woke and task.state() == ("reading", 0)
    assert task.db.query(AcStagedRecord).filter(
        AcStagedRecord.company_id == task.company.id
    ).count() == 0


def test_a_switch_to_pull_ends_the_repush(http_rig):  # noqa: F811
    task = ApiTask(*http_rig, 2)
    task.company.sorento_company_code = "X"
    task.db.commit()
    task.press()
    EtlService(task.db).set_delivery_mode(
        DEFAULT_TENANT_ID, task.company.id, ENTITY_PRODUCT, "pull"
    )
    cursor = task.db.query(AcWatermark).filter(
        AcWatermark.company_id == task.company.id, AcWatermark.entity_type == ENTITY_PRODUCT,
    ).one().cursor_json
    assert repush_progress.token(cursor) is None


@pytest.mark.parametrize("pressed", [False, True])
def test_a_switch_to_pull_during_an_api_run_leaves_no_hash_behind(
    http_rig, monkeypatch, pressed,  # noqa: F811
):
    """The switch clears the hashes; a run that is still storing must not put
    them back, or a later push period would skip what matches them."""
    import modules.autocount.sync as sync_module
    from modules.autocount.models import AcRowHash

    task = ApiTask(*http_rig, 4)
    task.company.sorento_company_code = "X"
    task.db.commit()
    if pressed:
        task.press()
    stage = sync_module._stage_documents

    def staged_then_switched(*args, **kwargs):
        result = stage(*args, **kwargs)
        EtlService(task.db).set_delivery_mode(
            DEFAULT_TENANT_ID, task.company.id, ENTITY_PRODUCT, "pull"
        )
        return result

    monkeypatch.setattr(sync_module, "_stage_documents", staged_then_switched)
    task.run()
    assert not task.pushed()
    assert task.db.query(AcRowHash).filter(AcRowHash.company_id == task.company.id).count() == 0


def test_a_save_right_after_the_press_does_not_leave_the_repush_until_tomorrow(world):
    world.with_real_dates()
    world.add(*(world.order(n) for n in range(3)))
    world.press()
    EtlService(world.db).update_task(
        DEFAULT_TENANT_ID, world.company.id, ENTITY_SALES_ORDER,
        {**world.config.source_config, "incrementalMinutes": 5},
    )
    assert world.config.etl_status == "active"
    assert world.tick().mode == "reconcile"
    assert world.state() == ("done", 0) and Counter(world.crm.sent) == _numbers(3)


# ── a database task without a change column (it stores only what changed) ────


@pytest.fixture
def plain(session_factory, consumer, monkeypatch):  # noqa: F811
    """Six records, two per portion, all sent once."""
    company_id, _connection, engine = _make_rig(session_factory)
    _insert_rows(engine, _rows(6))
    db = session_factory()
    config = _config_row(db, company_id)
    config.source_config = {**config.source_config, "watermarkColumn": None}
    db.commit()
    _run(db, company_id, "incremental")
    consumer.requests.clear()
    _portion_of(monkeypatch, 2)

    def state():
        repush = _task_status(db, company_id, ENTITY_CUSTOMER)
        return repush["repush"] and repush["repush"]["state"], repush["waitingToSend"]

    yield db, company_id, state
    db.close()


def _plain_sent(consumer) -> Counter:  # noqa: F811
    return Counter(
        r["source_ref"] for q in consumer.requests for r in q["json"].get("records") or []
    )


def test_i_more_than_one_portion_without_a_change_column_comes_to_done(plain, consumer):  # noqa: F811
    db, company_id, state = plain
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    seen = []
    for _ in range(3):
        _run(db, company_id, "incremental")
        seen.append(state())
    assert seen == [("sending", 4), ("sending", 2), ("done", 0)]
    assert set(_plain_sent(consumer).values()) == {1} and len(_plain_sent(consumer)) == 6


def test_a_new_target_without_a_change_column_starts_the_line_over(plain, consumer):  # noqa: F811
    """Every record goes to the new target, so the page says so until it has."""
    db, company_id, state = plain
    CompanyService(db).set_sink_target(
        DEFAULT_TENANT_ID, company_id, sink_impl="sorento",
        sink_connection_id=CompanyService(db).get(DEFAULT_TENANT_ID, company_id).sink_connection_id,
        sorento_company_code="OTHER",
    )
    assert state() == ("reading", 0)
    for _ in range(3):
        _run(db, company_id, "incremental")
    assert state() == ("done", 0) and len(_plain_sent(consumer)) == 6


def test_g_a_record_refused_on_every_run_counts_once_and_ends_in_done(plain, consumer):  # noqa: F811
    db, company_id, state = plain
    refused = f"{DB_NAME}:300-B0000"
    consumer.script[refused] = ["failed"]
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    for _ in range(8):
        _run(db, company_id, "incremental")
        if state()[0] == "done":
            break
    assert state() == ("done", 0)
    assert _task_status(db, company_id, ENTITY_CUSTOMER)["repush"]["refused"] == 1
    assert len(_plain_sent(consumer)) == 6


def test_e_a_dead_run_without_a_change_column_never_hides_a_later_press(
    plain, consumer, monkeypatch  # noqa: F811
):
    from modules.autocount.sql_source.source import SqlDbSource

    db, company_id, state = plain
    fetch, once = SqlDbSource.fetch_changes, []

    def slow(self, *args, **kwargs):
        result = fetch(self, *args, **kwargs)
        if not once:
            once.append(True)
            db.query(BackgroundJob).filter(BackgroundJob.status == "running").update(
                {"status": JOB_FAILED}
            )
            db.commit()
            EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
        return result

    monkeypatch.setattr(SqlDbSource, "fetch_changes", slow)
    _run(db, company_id, "incremental")
    assert once and state()[0] == "reading" and not _plain_sent(consumer)
    for _ in range(3):
        _run(db, company_id, "incremental")
    assert state() == ("done", 0) and len(_plain_sent(consumer)) == 6


# ── receivable documents: an older one that closed is read again by its key ──


@pytest.mark.parametrize("pressed", ["while it reads them", "while it stores them"])
def test_e_a_dead_run_never_hides_a_closed_document_from_a_later_press(
    ar_rig, monkeypatch, pressed  # noqa: F811
):
    """Such a document is outside the normal read, so only its row hash can say
    that the re-push still has to send it."""
    from modules.autocount import sync
    from modules.autocount.sql_source.source import SqlDbSource

    june = "2024-06-20 00:00:00"
    ar_rig.book.invoice(20, sold=120, total=10, open_=10, day=june, modified=june)
    ar_rig.run()
    ar_rig.db.query(AcEntityConfig).update({"etl_status": "active"})
    ar_rig.db.commit()
    ar_rig.book.sql("UPDATE ARInvoice SET Outstanding = 0 WHERE DocKey = 20")
    db, company_id, once = ar_rig.db, ar_rig.company.id, []

    def then_press(step, wanted):
        def and_press(*args, **kwargs):
            result = step(*args, **kwargs)
            if wanted(args) and not once:
                once.append(True)
                db.query(BackgroundJob).filter(BackgroundJob.status == "running").update(
                    {"status": JOB_FAILED}
                )
                db.commit()
                EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_AR_DOCUMENTS)
            return result
        return and_press

    if pressed == "while it reads them":
        monkeypatch.setattr(
            SqlDbSource, "fetch_by_keys", then_press(SqlDbSource.fetch_by_keys, lambda a: True)
        )
    else:
        # The one document of the closed step; the page before it holds more.
        monkeypatch.setattr(
            sync, "_stage_documents", then_press(sync._stage_documents, lambda a: len(a[3]) == 1)
        )
    ar_rig.run("reconcile")
    assert once
    assert ("IV:120" in ar_rig.staged()) == (pressed == "while it stores them")
    assert "IV:120" in ar_rig.run("reconcile")


def test_the_count_of_cash_sales_does_not_hold_the_task_row(ar_rig, monkeypatch):  # noqa: F811
    """It asks AutoCount; a press waits for the row (SQLite ignores the lock)."""
    from sqlalchemy.orm import Session

    from modules.autocount.sql_source.source import SqlDbSource

    held: List[Any] = []
    asked: List[bool] = []
    refresh, commit, count = Session.refresh, Session.commit, SqlDbSource.left_out_count

    def locked(self, instance, *args, **kwargs):
        refresh(self, instance, *args, **kwargs)
        if kwargs.get("with_for_update") and isinstance(instance, AcWatermark):
            held[:] = [self]

    def released(self):
        commit(self)
        if held == [self]:
            held.clear()

    monkeypatch.setattr(Session, "refresh", locked)
    monkeypatch.setattr(Session, "commit", released)
    monkeypatch.setattr(
        SqlDbSource, "left_out_count", lambda self: (asked.append(bool(held)), count(self))[1]
    )
    ar_rig.run()
    ar_rig.db.query(AcEntityConfig).update({"etl_status": "active"})
    ar_rig.db.commit()
    ar_rig.run("reconcile")
    assert asked == [False, False]


def test_a_receivable_document_deleted_in_autocount_does_not_keep_the_repush_open(ar_rig):  # noqa: F811
    """The CRM takes no delete of one, so a stored delete would wait for good."""
    ar_rig.run()
    db, company_id = ar_rig.db, ar_rig.company.id
    db.query(AcEntityConfig).update({"etl_status": "active"})
    db.query(AcStagedRecord).update({"status": "PUSHED"})
    # One that a read before this rule stored.
    db.add(AcStagedRecord(
        tenant_id=DEFAULT_TENANT_ID, company_id=company_id, entity_type=ENTITY_AR_DOCUMENTS,
        job_id=ar_rig.job.id, source_ref=f"{ar_rig.book.name}:RF:8", status=STAGED, op="delete",
    ))
    db.commit()
    ar_rig.book.sql("DELETE FROM ARRefund WHERE DocKey = 8")
    ar_rig.run("reconcile")
    deletes = db.query(AcStagedRecord).filter(AcStagedRecord.op == "delete").all()
    assert [row.status for row in deletes] == ["DISCARDED"]
    assert _task_status(db, company_id, ENTITY_AR_DOCUMENTS)["waitingToSend"] == 0
