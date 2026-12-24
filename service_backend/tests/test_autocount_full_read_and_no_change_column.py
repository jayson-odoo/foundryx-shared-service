"""SHARED-SERVICE-2: a database task without a change column reaches zero (F633)
and "Run now" goes on with an open full read (F634).

Every test drives the real sync handler against a made-up table and a scripted
CRM, on the rig of ``test_autocount_bulk_load``. All values are made up.
"""
from __future__ import annotations

from collections import Counter

import pytest

from app.config import settings
from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.masters import ENTITY_CUSTOMER
from modules.autocount.models import (
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    STAGED,
    STAGED_OP_DELETE,
    STAGED_PUSHED,
    AcStagedRecord,
    AcSyncRun,
)
from modules.autocount.repositories.autocount_repository import StagedRecordRepository
from modules.autocount.services.etl_service import EtlService
from modules.autocount.services.sync_service import SyncService

from tests.test_autocount_bulk_load import (  # noqa: F401
    DB_NAME,
    _config_row,
    _insert_rows,
    _make_rig,
    _reconcile_paging_rig,
    _rows,
    _run,
    _run_row,
    _staged_for_ref,
    _sweep_tick,
    _watermark_row,
    consumer,
)


def _waiting(db, company_id: str) -> int:
    db.expire_all()
    return (
        db.query(AcStagedRecord)
        .filter(AcStagedRecord.company_id == company_id, AcStagedRecord.status == STAGED)
        .count()
    )


def _sent(consumer) -> Counter:  # noqa: F811
    return Counter(
        record["source_ref"]
        for request in consumer.requests
        if not request["path"].endswith("/deletions")
        for record in request["json"].get("records") or []
    )


# ── F633: no change column ───────────────────────────────────────────────────


@pytest.fixture
def plain_task(session_factory, consumer):  # noqa: F811
    """An active task without a change column."""
    company_id, _connection, engine = _make_rig(session_factory)
    db = session_factory()
    config = _config_row(db, company_id)
    config.source_config = {**config.source_config, "watermarkColumn": None}
    db.commit()
    yield db, company_id, engine
    db.close()


def _portion(monkeypatch, size: int) -> None:
    monkeypatch.setitem(
        StagedRecordRepository.list_pending_for_entity.__kwdefaults__, "limit", size
    )


def test_more_records_than_one_portion_reach_zero(plain_task, consumer, monkeypatch):  # noqa: F811
    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(12))
    _portion(monkeypatch, 5)

    left = []
    for _ in range(3):
        _run(db, company_id, RUN_MODE_INCREMENTAL)
        left.append(_waiting(db, company_id))

    assert left == [7, 2, 0]
    assert set(_sent(consumer).values()) == {1}, "every record goes once"
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert _waiting(db, company_id) == 0
    assert sum(_sent(consumer).values()) == 12, "nothing changed, nothing goes"


def test_only_the_changed_record_goes_again(plain_task, consumer):  # noqa: F811
    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(4))
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE debtor SET company_name = 'New' WHERE acc_no = '300-B0002'")
    consumer.requests.clear()

    _run(db, company_id, RUN_MODE_INCREMENTAL)

    assert _sent(consumer) == {f"{DB_NAME}:300-B0002": 1}


def test_a_refused_record_is_tried_again_on_every_run(plain_task, consumer):  # noqa: F811
    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(2))
    refused = f"{DB_NAME}:300-B0001"
    consumer.script[refused] = ["failed"]
    for _ in range(3):
        _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert _sent(consumer)[refused] == 3
    consumer.script.clear()
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert _sent(consumer)[refused] == 4


def test_a_repush_sends_every_record_once_more(plain_task, consumer):  # noqa: F811
    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(3))
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    consumer.requests.clear()
    for _ in range(2):
        _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert sorted(_sent(consumer).values()) == [1, 1, 1]


def test_a_worker_killed_while_it_stores_loses_no_record(
    plain_task, consumer, monkeypatch  # noqa: F811
):
    """After a re-push the content is the same as before, so only the row hash
    says "send it": it may be saved only once the records are stored."""
    from modules.autocount import sync

    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(4))
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    consumer.requests.clear()

    class Killed(BaseException):
        pass

    stored = []
    refresh = sync.refresh_links

    def die_on_the_third(*args, **kwargs):
        stored.append(1)
        if len(stored) == 3:
            raise Killed()
        return refresh(*args, **kwargs)

    monkeypatch.setattr(sync, "refresh_links", die_on_the_third)
    with pytest.raises(Killed):
        _run(db, company_id, RUN_MODE_INCREMENTAL)
    db.rollback()
    monkeypatch.setattr(sync, "refresh_links", refresh)

    _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert len(_sent(consumer)) == 4
    assert set(_sent(consumer).values()) == {1}
    assert _waiting(db, company_id) == 0


def test_a_vanished_record_is_still_a_delete(plain_task, consumer):  # noqa: F811
    db, company_id, engine = plain_task
    _insert_rows(engine, _rows(3))
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0002'")
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    rows = _staged_for_ref(db, company_id, f"{DB_NAME}:300-B0002")
    assert [(r.op, r.status) for r in rows if r.op == STAGED_OP_DELETE] == [
        (STAGED_OP_DELETE, STAGED_PUSHED)
    ]


# ── F634: an open full read ──────────────────────────────────────────────────


def _press_run_now(db, company_id: str) -> AcSyncRun:
    started = EtlService(db).run_task_now(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    return db.query(AcSyncRun).filter(AcSyncRun.id == started["run_id"]).one()


def _press_sync_now(db, company_id: str) -> AcSyncRun:
    job = SyncService(db).sync_now(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)
    return _run_row(db, company_id, job.id)


@pytest.mark.parametrize("press", [_press_run_now, _press_sync_now])
def test_a_press_goes_on_with_the_open_full_read(
    session_factory, monkeypatch, consumer, press  # noqa: F811
):
    company_id, deleted_ref = _reconcile_paging_rig(session_factory, monkeypatch, consumer)
    db = session_factory()
    assert _sweep_tick(db, company_id, reconcile=True).truncated is True
    before = _watermark_row(db, company_id).cursor_json["pass"]
    assert (before["kind"], before["pagesDone"]) == (RUN_MODE_RECONCILE, 1)

    monkeypatch.setattr(settings, "autocount_run_time_budget_seconds", 600)
    run = press(db, company_id)

    db.expire_all()
    after = _watermark_row(db, company_id).cursor_json["pass"]
    assert after["kind"] == RUN_MODE_RECONCILE and after["complete"] is True
    assert after["startedAt"] == before["startedAt"], "the same read, not a new one"
    assert after["pagesDone"] > 1
    assert run.mode == RUN_MODE_RECONCILE
    # A full read that ends finds what is gone at the source.
    assert [r.op for r in _staged_for_ref(db, company_id, deleted_ref)][-1] == STAGED_OP_DELETE
    db.close()


def test_run_now_without_an_open_full_read_stays_a_manual_run(
    session_factory, consumer  # noqa: F811
):
    company_id, _connection, engine = _make_rig(session_factory)
    _insert_rows(engine, _rows(3))
    db = session_factory()
    assert _press_run_now(db, company_id).mode == RUN_MODE_MANUAL
    _sweep_tick(db, company_id, reconcile=True)
    # That full read is complete, so it is not gone on with.
    assert _press_run_now(db, company_id).mode == RUN_MODE_MANUAL
    db.close()
