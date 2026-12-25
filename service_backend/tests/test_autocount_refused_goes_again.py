"""SHARED-SERVICE-3 F1033: a record the CRM refused goes again when a person asks.

A task with a change column reads only what changed in AutoCount, so a refused
record stayed out for good once its cause was fixed in the CRM. Every test drives
the real handler against a made-up table and a scripted CRM.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.background_job import BackgroundJob
from modules.autocount import repush_progress
from modules.autocount.canonical.masters import ENTITY_CUSTOMER
from modules.autocount.models import (
    ETL_STATUS_PAUSED,
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    STAGED_FAILED,
    STAGED_PUSHED,
    AcStagedRecord,
    AcWatermark,
)
from modules.autocount.repositories.autocount_repository import StagedRecordRepository, WatermarkRepository
from modules.autocount.services.etl_service import EtlService
from modules.autocount.sync import _stage_deletes
from tests.test_autocount_bulk_load import (  # noqa: F401
    DB_NAME,
    _config_row,
    _insert_rows,
    _make_rig,
    _rows,
    _run,
    _staged_for_ref,
    consumer,
)
from tests.test_autocount_full_read_and_no_change_column import (
    _press_run_now,
    _press_sync_now,
    _sent,
    _waiting,
)

REFUSED = f"{DB_NAME}:300-B0001"


@pytest.fixture
def task(session_factory, consumer):  # noqa: F811
    """Three customers sent; the CRM refused one of them."""
    company_id, _connection, engine = _make_rig(session_factory)
    db = session_factory()
    _insert_rows(engine, _rows(3))
    consumer.script[REFUSED] = ["failed"]
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert _sent(consumer)[REFUSED] == 1
    consumer.requests.clear()
    yield db, company_id, engine
    db.close()


def _change(engine, name: str, stamp: str) -> None:
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE debtor SET company_name = ?, last_modified = ? WHERE acc_no = '300-B0001'", (name, stamp)
        )


@pytest.mark.parametrize("press", [_press_run_now, _press_sync_now])
def test_a_press_sends_the_refused_record_again(task, consumer, press):  # noqa: F811
    db, company_id, _engine = task
    consumer.script.clear()
    press(db, company_id)
    assert _sent(consumer) == {REFUSED: 1}, "only the refused one, once"
    assert _waiting(db, company_id) == 0

    consumer.requests.clear()
    press(db, company_id)
    assert not _sent(consumer), "accepted now, so it is done"


def test_still_refused_stays_refused_and_can_be_asked_again(task, consumer):  # noqa: F811
    db, company_id, _engine = task
    for _ in range(2):
        _press_run_now(db, company_id)
    assert _sent(consumer) == {REFUSED: 2}
    assert [r.status for r in _staged_for_ref(db, company_id, REFUSED)] == [STAGED_FAILED]


@pytest.mark.parametrize("mode", [RUN_MODE_INCREMENTAL, RUN_MODE_RECONCILE])
def test_an_automatic_run_does_not_repeat_the_refusal(task, consumer, mode):  # noqa: F811
    db, company_id, _engine = task
    consumer.script.clear()
    _run(db, company_id, mode)
    assert not _sent(consumer)


def test_the_newest_version_goes_never_an_older_one(task, consumer):  # noqa: F811
    db, company_id, engine = task
    consumer.script[REFUSED] = ["created"]
    _change(engine, "Second", "2026-09-01 08:00:00")
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    consumer.requests.clear()
    _press_run_now(db, company_id)
    assert not _sent(consumer), "the newer version is in the CRM already"


def test_a_change_in_autocount_and_the_press_send_one_record(task, consumer):  # noqa: F811
    db, company_id, engine = task
    consumer.script.clear()
    _change(engine, "Second", "2026-09-01 08:00:00")
    _press_run_now(db, company_id)
    sent = [r for q in consumer.requests for r in q["json"].get("records") or [] if r["source_ref"] == REFUSED]
    assert [r["name"] for r in sent] == ["Second"]


def test_a_record_that_never_mapped_is_not_sent(session_factory, consumer):  # noqa: F811
    company_id, _connection, engine = _make_rig(session_factory, email_required=True)
    db = session_factory()
    code, name, _email, stamp = _rows(1)[0]
    _insert_rows(engine, [(code, name, None, stamp)])
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    _press_run_now(db, company_id)
    assert not _sent(consumer)
    assert _waiting(db, company_id) == 0
    db.close()


def test_a_paused_task_keeps_the_refusal(task, consumer):  # noqa: F811
    db, company_id, _engine = task
    _config_row(db, company_id).etl_status = ETL_STATUS_PAUSED
    db.commit()
    _run(db, company_id, RUN_MODE_MANUAL)
    assert not _sent(consumer)
    assert [r.status for r in _staged_for_ref(db, company_id, REFUSED)] == [STAGED_FAILED]


# ── refused deletes ─────────────────────────────────────────────────────────


@pytest.fixture
def refused_delete(task, consumer, monkeypatch):  # noqa: F811
    """The record was accepted, vanished in AutoCount, and the CRM refused the delete."""
    import httpx

    db, company_id, engine = task
    consumer.script.clear()
    _press_run_now(db, company_id)
    row = _rows(3)[1]
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0001'")
    accept = consumer._deletions

    def refuse(body):
        refs = body.get("source_refs") or []
        return httpx.Response(200, json={"records": [{"source_ref": r, "outcome": "failed"} for r in refs]})

    monkeypatch.setattr(consumer, "_deletions", refuse)
    _run(db, company_id, RUN_MODE_RECONCILE)
    monkeypatch.setattr(consumer, "_deletions", accept)
    consumer.requests.clear()
    return db, company_id, engine, row


def _deleted(consumer) -> list:  # noqa: F811
    return [
        ref for q in consumer.requests if q["path"].endswith("/deletions")
        for ref in q["json"].get("source_refs") or []
    ]


def test_a_refused_delete_goes_with_the_next_full_read_after_a_press(refused_delete, consumer):  # noqa: F811
    db, company_id, _engine, _row = refused_delete
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _deleted(consumer) == [], "nobody asked yet"
    _press_run_now(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _deleted(consumer) == [REFUSED]


def test_a_refused_delete_never_goes_when_the_record_is_back(refused_delete, consumer):  # noqa: F811
    db, company_id, engine, row = refused_delete
    _insert_rows(engine, [row])
    _press_run_now(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _deleted(consumer) == []
    assert STAGED_PUSHED in {r.status for r in _staged_for_ref(db, company_id, REFUSED)}


# ── found by the review ─────────────────────────────────────────────────────


def test_a_record_deleted_in_autocount_never_comes_back(task, consumer):  # noqa: F811
    """Released by the press, not taken yet, then gone: its delete closes the waiting copy."""
    db, company_id, engine = task
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0001'")
    consumer.script[REFUSED] = ["retryable"]
    _press_run_now(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _deleted(consumer) == [REFUSED]
    consumer.script.clear()
    consumer.requests.clear()
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    assert not _sent(consumer)
    assert _waiting(db, company_id) == 0


def test_a_newer_version_kept_on_an_older_row_still_goes(session_factory, consumer):  # noqa: F811
    """V1 waits, V2 does not map, V3 is written onto V1's row and refused: V3 is the newest."""
    company_id, _connection, engine = _make_rig(session_factory, email_required=True)
    db = session_factory()
    _insert_rows(engine, _rows(3))
    consumer.script[REFUSED] = ["retryable"]
    _run(db, company_id, RUN_MODE_INCREMENTAL)

    def change(email, name, stamp):
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "UPDATE debtor SET email = ?, company_name = ?, last_modified = ? WHERE acc_no = '300-B0001'",
                (email, name, stamp),
            )
        # an hour lies between two runs
        for model in (BackgroundJob, AcStagedRecord):
            for row in db.query(model).all():
                row.created_at -= timedelta(hours=1)
        db.commit()
        _run(db, company_id, RUN_MODE_INCREMENTAL)

    change(None, "V2", "2026-09-01 08:00:00")
    consumer.script[REFUSED] = ["failed"]
    change("a@example.com", "V3", "2026-09-02 08:00:00")
    consumer.script.clear()
    consumer.requests.clear()
    _press_run_now(db, company_id)
    sent = [r for q in consumer.requests for r in q["json"].get("records") or []]
    assert [(r["source_ref"], r["name"]) for r in sent] == [(REFUSED, "V3")]
    db.close()


@pytest.mark.parametrize("answer", [200, 400])
def test_a_waiting_record_that_comes_back_is_sent(session_factory, consumer, monkeypatch, answer):  # noqa: F811
    """Gone for one full read, its delete not taken, back unchanged: it goes, without a press."""
    company_id, _connection, engine = _make_rig(session_factory)
    db = session_factory()
    _insert_rows(engine, _rows(3))
    consumer.script[REFUSED] = ["retryable"]
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0001'")
    with monkeypatch.context() as patched:
        patched.setattr(
            consumer,
            "_deletions",
            lambda body: httpx.Response(
                answer, json={"records": [{"source_ref": r, "outcome": "failed"} for r in body["source_refs"]]}
            ),
        )
        _run(db, company_id, RUN_MODE_RECONCILE)
    consumer.script.clear()
    consumer.requests.clear()
    _insert_rows(engine, [_rows(3)[1]])
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _sent(consumer) == {REFUSED: 1}
    db.close()


def test_an_old_version_never_follows_a_newer_one_of_a_longer_run(task, consumer):  # noqa: F811
    """The longer run was made first and staged its newer version last."""
    db, company_id, engine = task
    consumer.script.clear()
    _change(engine, "Second", "2026-09-01 08:00:00")
    _run(db, company_id, RUN_MODE_INCREMENTAL)
    old, new = sorted(_staged_for_ref(db, company_id, REFUSED), key=lambda r: r.status != STAGED_FAILED)
    assert (old.status, new.status) == (STAGED_FAILED, STAGED_PUSHED)
    db.get(BackgroundJob, new.job_id).created_at = old.created_at - timedelta(minutes=5)
    db.get(BackgroundJob, old.job_id).created_at = old.created_at - timedelta(minutes=1)
    new.created_at = old.created_at + timedelta(minutes=20)
    db.commit()
    consumer.requests.clear()
    _press_run_now(db, company_id)
    assert not _sent(consumer)


def test_two_copies_refreshed_by_one_run_do_not_block_each_other(task, consumer):  # noqa: F811
    """Two open rows of one record, both refused: the later made one goes, once."""
    db, company_id, _engine = task
    row = _staged_for_ref(db, company_id, REFUSED)[0]
    twin = {c.name: getattr(row, c.name) for c in AcStagedRecord.__table__.columns if c.name != "id"}
    row.created_at -= timedelta(hours=1)
    db.add(AcStagedRecord(**{**twin, "created_at": row.created_at - timedelta(hours=1)}))
    db.commit()
    consumer.script.clear()
    consumer.requests.clear()
    _press_run_now(db, company_id)
    assert _sent(consumer) == {REFUSED: 1}


# ── beside the "all sent" line of a re-push ─────────────────────────────────


def _repush(db, company_id) -> tuple:
    db.expire_all()
    row = db.query(AcWatermark).filter(
        AcWatermark.company_id == company_id, AcWatermark.entity_type == ENTITY_CUSTOMER
    ).one()
    state = repush_progress.state_of(row.cursor_json)
    return state["state"], state["refused"]


def _press_repush(db, company_id) -> None:
    EtlService(db).repush_task(DEFAULT_TENANT_ID, company_id, ENTITY_CUSTOMER)


def _two_minutes_later(db, company_id) -> None:
    """The test database keeps whole seconds, so what is stored moves back instead."""
    back = timedelta(minutes=2)
    db.expire_all()
    for row in db.query(AcStagedRecord).filter(AcStagedRecord.company_id == company_id):
        row.created_at -= back
        row.last_offered_at = row.last_offered_at and row.last_offered_at - back
        row.pushed_at = row.pushed_at and row.pushed_at - back
    mark = db.query(AcWatermark).filter(
        AcWatermark.company_id == company_id, AcWatermark.entity_type == ENTITY_CUSTOMER
    ).one()
    record = (mark.cursor_json or {}).get("repush")
    if record:
        moved = {
            key: (datetime.fromisoformat(record[key]) - back).isoformat()
            for key in ("startedAt", "readAt", "doneAt")
        }
        mark.cursor_json = {**mark.cursor_json, "repush": {**record, **moved}}
    db.commit()


@pytest.fixture
def repush_with_refused_delete(task, consumer, monkeypatch):  # noqa: F811
    """A re-push is sending: the CRM refused one delete, one record still waits."""
    db, company_id, engine = task
    consumer.script.clear()
    _press_run_now(db, company_id)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0001'")
    accept = consumer._deletions
    monkeypatch.setattr(consumer, "_deletions", lambda body: httpx.Response(200, json={"records": [
        {"source_ref": r, "outcome": "failed"} for r in body.get("source_refs") or []
    ]}))
    consumer.script[f"{DB_NAME}:300-B0000"] = ["retryable"]
    _press_repush(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _repush(db, company_id) == ("sending", 0)
    assert _waiting(db, company_id) == 1
    monkeypatch.setattr(consumer, "_deletions", accept)
    consumer.script.clear()
    consumer.requests.clear()
    return db, company_id


def test_all_sent_still_counts_a_delete_the_press_closed(repush_with_refused_delete, consumer):  # noqa: F811
    db, company_id = repush_with_refused_delete
    _press_run_now(db, company_id)
    assert _deleted(consumer) == [], "goes with the next full read"
    assert _repush(db, company_id) == ("done", 1)

    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _deleted(consumer) == [REFUSED]
    assert _repush(db, company_id) == ("done", 0)


def test_the_refused_number_falls_when_the_press_sends_them(task, consumer):  # noqa: F811
    db, company_id, engine = task
    _two_minutes_later(db, company_id)
    consumer.script[REFUSED] = ["failed", "failed"]
    _press_repush(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert _repush(db, company_id) == ("done", 1)

    _press_run_now(db, company_id)
    assert _repush(db, company_id) == ("done", 1), "refused again"

    # A refusal after the re-push ended is not the re-push's.
    _two_minutes_later(db, company_id)
    consumer.script.clear()
    consumer.script[f"{DB_NAME}:300-B0002"] = ["failed"]
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE debtor SET company_name = 'New', last_modified = '2026-09-02 08:00:00' WHERE acc_no = '300-B0002'"
        )
    _press_run_now(db, company_id)
    assert _sent(consumer)[REFUSED] >= 1
    assert _repush(db, company_id) == ("done", 0)


def test_a_refused_delete_is_not_counted_once_the_record_is_back(task, consumer, monkeypatch):  # noqa: F811
    """Sent by the re-push, gone, its delete refused and closed, then back unchanged: nothing is left to send."""
    db, company_id, engine = task
    _two_minutes_later(db, company_id)
    consumer.script.clear()
    consumer.script[f"{DB_NAME}:300-B0000"] = ["retryable", "retryable"]
    _press_repush(db, company_id)
    _run(db, company_id, RUN_MODE_RECONCILE)
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM debtor WHERE acc_no = '300-B0001'")
    monkeypatch.setattr(consumer, "_deletions", lambda body: httpx.Response(200, json={"records": [
        {"source_ref": r, "outcome": "failed"} for r in body.get("source_refs") or []
    ]}))
    _run(db, company_id, RUN_MODE_RECONCILE)
    consumer.script.clear()
    _press_run_now(db, company_id)
    assert _repush(db, company_id) == ("done", 1)

    _insert_rows(engine, [_rows(3)[1]])
    consumer.requests.clear()
    _run(db, company_id, RUN_MODE_RECONCILE)
    assert not _deleted(consumer) and REFUSED not in _sent(consumer)
    assert _repush(db, company_id) == ("done", 0)


def test_deletes_lock_the_watermark_row_before_any_staged_row(session_factory, monkeypatch):
    """A push locks the watermark row and then marks the staged rows: the same order here."""
    order = []
    lock, stale = WatermarkRepository.lock, StagedRecordRepository.discard_stale_deletes
    monkeypatch.setattr(WatermarkRepository, "lock", lambda *a: order.append("lock") or lock(*a))
    monkeypatch.setattr(
        StagedRecordRepository, "discard_stale_deletes", lambda *a: order.append("staged") or stale(*a)
    )
    db = session_factory()
    _stage_deletes(
        db, BackgroundJob(id="job"), [], tenant_id=DEFAULT_TENANT_ID, company_id="co",
        entity_type=ENTITY_CUSTOMER, current_refs=[REFUSED],
    )
    assert order[:2] == ["lock", "staged"]
    db.close()
