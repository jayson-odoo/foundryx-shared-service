"""SS-OPEN-BELOW-FLOOR - bills dated before a billing task's ``fromDate`` that
AutoCount's AR still lists open reach the CRM, so debtor aging totals the same
open balance as AutoCount (open invoices and debit notes dated before the
start date never reached it, so the AR push skipped them as unknown).

The three rules the fix had to settle:
* a reconcile reads an open bill below the floor, header-only (no lines, so
  sales history before the floor gains no partial set of documents);
* a bill that leaves that scope once paid is still in AutoCount, so it is
  never staged as a delete;
* the floor alone still decides every other read.

Driven through a real paged job on the line-fingerprint rig (SQLite source).
The rig's SO task stands in for a billing task: the open query comes from the
entity preset, here pointed at an ``so_open`` table listing the open keys.
"""
from __future__ import annotations

import dataclasses
import json

import pytest

from app.config import settings
from modules.autocount.canonical.documents import ENTITY_SALES_ORDER
from modules.autocount.models import (
    RUN_MODE_INCREMENTAL,
    RUN_MODE_MANUAL,
    RUN_MODE_RECONCILE,
    STAGED_FAILED,
    STAGED_OP_DELETE,
)
from modules.autocount.presets import DOCUMENT_PRESETS
from tests.test_autocount_line_fingerprint_sweep import _Rig

# The rig's floor is 2026-01-01; D900 and D901 are dated before it.
OLD_OPEN = "D900"
OLD_PAID = "D901"


@pytest.fixture
def rig(session_factory, monkeypatch):
    monkeypatch.setitem(
        DOCUMENT_PRESETS,
        ENTITY_SALES_ORDER,
        dataclasses.replace(
            DOCUMENT_PRESETS[ENTITY_SALES_ORDER], open_query="SELECT doc_key FROM so_open"
        ),
    )
    r = _Rig(session_factory)
    with r.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE so_open (doc_key TEXT PRIMARY KEY)")
        for doc_key in (OLD_OPEN, OLD_PAID):
            conn.exec_driver_sql(
                "INSERT INTO so_header VALUES (?, ?, 'open', '2025-06-01', '2025-06-01 09:00:00')",
                (doc_key, f"SO-{doc_key}"),
            )
            conn.exec_driver_sql(
                "INSERT INTO so_line VALUES (?, ?, 'ITEM-OLD', '4', '0')",
                (f"{doc_key}-1", doc_key),
            )
        conn.exec_driver_sql("INSERT INTO so_open VALUES (?)", (OLD_OPEN,))
    try:
        yield r
    finally:
        r.close()


def _line_reads(rig, doc_key: str) -> int:
    return sum(1 for _sql, params in rig.statements["line"] if doc_key in json.dumps(params, default=str))


def test_a_reconcile_sends_an_open_bill_below_the_floor_header_only(rig):
    job, _run = rig.run(RUN_MODE_MANUAL)
    staged = rig.staged(job.id)
    assert OLD_OPEN not in staged and OLD_PAID not in staged, "the initial load keeps the floor"

    job, _run = rig.run(RUN_MODE_RECONCILE)
    staged = rig.staged(job.id)
    assert set(staged) == {OLD_OPEN}, "only the open bill below the floor is new"
    assert staged[OLD_OPEN].op != STAGED_OP_DELETE
    assert staged[OLD_OPEN].raw_json["_lines"] == []
    assert _line_reads(rig, OLD_OPEN) == 0, "its line query never runs"


def test_a_header_only_bill_is_not_failed_as_a_broken_line_query(rig):
    # The LineCount guard fails a document whose header counts lines while
    # its line read returns none; below the floor that is the intent.
    rig.config.source_config = {
        **rig.config.source_config,
        "query": (
            "SELECT h.doc_key, h.doc_no, h.status, h.doc_date, h.last_modified, "
            "(SELECT COUNT(*) FROM so_line AS l WHERE l.doc_key = h.doc_key) AS LineCount "
            "FROM so_header AS h"
        ),
    }
    rig.db.commit()

    job, _run = rig.run(RUN_MODE_RECONCILE)
    staged = rig.staged(job.id)
    assert staged[OLD_OPEN].raw_json["LineCount"] == 1
    assert staged[OLD_OPEN].status != STAGED_FAILED, staged[OLD_OPEN].error
    assert staged[OLD_OPEN].raw_json["_lines"] == []


def test_an_incremental_run_keeps_the_floor_for_an_edited_open_bill(rig):
    rig.run(RUN_MODE_MANUAL)
    with rig.engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE so_header SET last_modified = '2030-01-01 09:00:00' WHERE doc_key = ?",
            (OLD_OPEN,),
        )
    job, _run = rig.run(RUN_MODE_INCREMENTAL)
    assert OLD_OPEN not in rig.staged(job.id)


def test_a_paid_bill_below_the_floor_is_not_staged_as_a_delete(rig):
    rig.run(RUN_MODE_MANUAL)
    rig.run(RUN_MODE_RECONCILE)
    assert OLD_OPEN in rig.hashes()

    with rig.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so_open")
        # A document genuinely gone from AutoCount, in the same pass.
        conn.exec_driver_sql("DELETE FROM so_line WHERE doc_key = 'D002'")
        conn.exec_driver_sql("DELETE FROM so_header WHERE doc_key = 'D002'")
    job, _run = rig.run(RUN_MODE_RECONCILE)

    staged = rig.staged(job.id)
    assert OLD_OPEN not in staged, "a paid bill AutoCount still has is not deleted"
    assert staged["D002"].op == STAGED_OP_DELETE, "a genuine delete still stages"

    job, _run = rig.run(RUN_MODE_RECONCILE)
    assert OLD_OPEN not in rig.staged(job.id), "nor on any later reconcile"

    # Once AutoCount itself drops the paid bill, it is a delete like any other.
    with rig.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so_line WHERE doc_key = ?", (OLD_OPEN,))
        conn.exec_driver_sql("DELETE FROM so_header WHERE doc_key = ?", (OLD_OPEN,))
    job, _run = rig.run(RUN_MODE_RECONCILE)
    assert rig.staged(job.id)[OLD_OPEN].op == STAGED_OP_DELETE


def test_the_off_switch_leaves_the_floor_alone(rig, monkeypatch):
    monkeypatch.setattr(settings, "autocount_open_bills_below_floor", False)
    rig.run(RUN_MODE_MANUAL)
    job, _run = rig.run(RUN_MODE_RECONCILE)
    assert OLD_OPEN not in rig.staged(job.id)


def test_the_unpaged_reconcile_reads_the_same_scope_and_keeps_a_paid_bill(rig):
    from modules.autocount.sources import Watermark
    from modules.autocount.sql_source.source import SqlDbSource
    from tests.test_autocount_documents import _ctx

    def reconcile():
        return SqlDbSource(
            _ctx(rig.db, rig.company, rig.config), entity_type=ENTITY_SALES_ORDER,
            mode=RUN_MODE_RECONCILE,
        ).fetch_changes(Watermark())

    result = reconcile()
    by_key = {record.raw["doc_key"]: record.raw for record in result.records}
    assert set(by_key) == {"D001", "D002", "D003", OLD_OPEN}
    assert by_key[OLD_OPEN]["_lines"] == []

    with rig.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM so_open")
        conn.exec_driver_sql("DELETE FROM so_header WHERE doc_key = 'D002'")
    assert reconcile().delete_refs == ["AED_FP_RIG:D002"]
