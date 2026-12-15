"""SS-LINK-TRUST-AC (RED first): "already linked" = what AutoCount shows.

Owner ruling 15 Dec ("Trust"), 10 Dec ("our source of truth should be the AutoCount"). A PO row whose
``FromSODtlKey`` is the asked SO row with the asked Qty means that link is already made, whoever made it (SS or a
person in AutoCount). The decision reads only the fresh PO GET, never SS's past link operation results, so it no
longer grows with the PO's history.

World (``tests.test_autocount_write_back_operations.World``): PO 7001 rows p_free / p_spo / p_other (qty 4, free)
and p_linked (qty 4, linked BY HAND in AutoCount to SO 7002 row so_a: no SS operation made it). SO 7005 has three
free rows (``Rig``).
"""

from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, List

import pytest
from sqlalchemy import event

from app.main import app  # noqa: F401
from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcWriteOperation
from modules.autocount.write_back import operations as ops_mod, payloads
from modules.autocount.write_back.repository import OperationRepository
from tests.test_autocount_write_back_link_batch import Rig, puts
from tests.test_autocount_write_stuck_free import KEY_ID
from tests.test_autocount_write_back_operations import OpHarness, db, h  # noqa: F401
from tests.test_autocount_write_back_primitives import _line
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401


@pytest.fixture
def rig(h):
    return Rig(h)


def _batch(h, w, so_doc, so_dtl, qty, key, dtl=None):
    return h.run("link_batch", dict(doc_key=7001, dtl_key=dtl or w.p_free, links=[
        dict(so_doc_key=so_doc, so_dtl_key=so_dtl, qty=qty)]), key=key)


def _doc(h, links, key):
    return h.run("link_doc_batch", dict(doc_key=7001, links=[
        dict(po_dtl_key=p, so_doc_key=d, so_dtl_key=k, qty=q) for p, d, k, q in links]), key=key)


def _split(h, w, so_dtl, qty, key):
    return h.run("split_link", dict(po_doc_key=7001, po_dtl_key=w.p_free, so_doc_key=7002, so_dtl_key=so_dtl,
                                    qty=Decimal(qty), location="BR1"), key=key)


def _on(h, so_dtl) -> List[dict]:
    return [r for r in h.vendor.rows("PO", 7001) if r.get("FromSODtlKey") == so_dtl]


def _no_history(monkeypatch):
    """The link path must never read past link operation results (the history read)."""
    def boom(*_a, **_kw):
        raise AssertionError("the link path read past link operation results")
    monkeypatch.setattr(OperationRepository, "link_ties_on_doc", boom, raising=False)


# ============================== 1. a link made by hand in AutoCount counts ==========================

def test_link_batch_skips_a_link_a_person_made_in_autocount(h, rig):
    w = rig.w
    before = len(puts(h))
    res = _batch(h, w, 7002, w.so_a, 4, "hand-1")
    assert res.outcome == "refused" and res.batch["skipped"][0]["code"] == "ROW_ALREADY_LINKED"
    assert len(puts(h)) == before and len(_on(h, w.so_a)) == 1


def test_doc_batch_skips_a_link_a_person_made_in_autocount(h, rig):
    w = rig.w
    res = _doc(h, [(w.p_free, 7002, w.so_a, 4), (w.p_other, 7005, rig.s5[0], 1)], "hand-2")
    assert [(x["result"], x["code"]) for x in res.batch["lines"]] == [
        ("skipped", "ALREADY_LINKED"), ("linked", None)]
    assert len(_on(h, w.so_a)) == 1


def test_split_link_refuses_a_link_a_person_made_in_autocount(h, rig):
    w = rig.w
    before = len(puts(h))
    res = _split(h, w, w.so_a, 4, "hand-3")
    assert (res.outcome, res.error_code) == ("refused", "ROW_ALREADY_LINKED")
    assert len(puts(h)) == before


# ============================== 2. a different quantity is a new link ==============================

def test_a_different_quantity_of_the_same_so_line_still_links(h, rig):
    w = rig.w
    res = _batch(h, w, 7002, w.so_a, 2, "qty-1")
    assert res.outcome == "done", (res.outcome, res.error_code, res.batch)
    assert sorted(Decimal(str(r["Qty"])) for r in _on(h, w.so_a)) == [Decimal(2), Decimal(4)]


# ============================== 3. resend of the same press, never read history ====================

def test_resend_of_the_same_press_is_skipped_without_reading_history(h, rig, monkeypatch):
    w = rig.w
    _no_history(monkeypatch)
    assert _batch(h, w, 7005, rig.s5[0], 1, "re-1").outcome == "done"
    again = _batch(h, w, 7005, rig.s5[0], 1, "re-2")
    assert again.outcome == "refused" and again.batch["skipped"][0]["code"] == "ROW_ALREADY_LINKED"
    assert len(_on(h, rig.s5[0])) == 1


def test_split_resend_is_refused_without_reading_history(h, rig, monkeypatch):
    w = rig.w
    _no_history(monkeypatch)
    assert _split(h, w, w.so_b, 2, "sre-1").outcome == "done"
    again = _split(h, w, w.so_b, 2, "sre-2")
    assert (again.outcome, again.error_code) == ("refused", "ROW_ALREADY_LINKED")
    assert len(_on(h, w.so_b)) == 1


# ============================== 4. two links of one SO line in one press ===========================

def test_two_identical_links_in_one_press_both_land_then_a_resend_skips_both(h, rig, monkeypatch):
    w = rig.w
    _no_history(monkeypatch)
    links = [(w.p_free, 7005, rig.s5[0], 1), (w.p_other, 7005, rig.s5[0], 1)]
    first = _doc(h, links, "two-1")
    assert [x["result"] for x in first.batch["lines"]] == ["linked", "linked"]
    again = _doc(h, links, "two-2")
    assert [(x["result"], x["code"]) for x in again.batch["lines"]] == [
        ("skipped", "ALREADY_LINKED"), ("skipped", "ALREADY_LINKED")]
    assert len(_on(h, rig.s5[0])) == 2


def test_one_standing_row_answers_for_one_asked_line_only(h, rig):
    w = rig.w
    assert _batch(h, w, 7005, rig.s5[0], 1, "one-1").outcome == "done"
    res = _doc(h, [(w.p_free, 7005, rig.s5[0], 1), (w.p_other, 7005, rig.s5[0], 1)], "one-2")
    assert [(x["result"], x["code"]) for x in res.batch["lines"]] == [
        ("skipped", "ALREADY_LINKED"), ("linked", None)]


# ============================== 5. unlinked in AutoCount = free again ==============================

def test_a_link_removed_in_autocount_no_longer_counts(h, rig):
    w = rig.w
    for r in h.vendor.rows("PO", 7001):
        if r["DtlKey"] == w.p_linked:
            r["FromSODtlKey"] = 0  # a person unlinked it in AutoCount
    res = _batch(h, w, 7002, w.so_a, 4, "gone-1")
    assert res.outcome == "done", (res.outcome, res.error_code, res.batch)


# ============================== 6. one shared rule, no history read ================================

def test_the_history_reader_is_gone_from_the_link_path():
    assert not hasattr(OperationRepository, "link_ties_on_doc")
    assert not hasattr(ops_mod.OperationService, "_ss_ties")
    assert not hasattr(ops_mod.OperationService, "_tie_stands")
    assert not hasattr(ops_mod.OperationService, "_doc_links_on_po")


def test_standing_links_counts_rows_by_so_row_and_qty():
    doc = {"Details": [{"DtlKey": 1, "FromSODtlKey": 9, "Qty": 2.0}, {"DtlKey": 2, "FromSODtlKey": 9, "Qty": 2},
                       {"DtlKey": 3, "FromSODtlKey": 9, "Qty": 3}, {"DtlKey": 4, "FromSODtlKey": 0, "Qty": 2},
                       {"DtlKey": 5, "Qty": 2}, "junk"]}
    got = payloads.standing_links(doc)
    assert got == {(9, Decimal(2)): 2, (9, Decimal(3)): 1}
    assert payloads.take_standing_link(got, 9, 2) and payloads.take_standing_link(got, 9, "2.0")
    assert not payloads.take_standing_link(got, 9, 2) and not payloads.take_standing_link(got, 8, 3)


# ============================== 7. cost no longer grows with PO history ============================

def _seed_history(h, w, n):
    for i in range(n):
        h.db.add(AcWriteOperation(
            tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, op="link_doc_batch", doc_type="PO", doc_key=7001,
            dtl_key=w.p_free, status="done", idempotency_key=f"hist-{i}", key_id=KEY_ID, request_hash="x",
            result_json={"outcome": "done", "batch": {"lines": [
                {"result": "linked", "poDtlKey": w.p_free, "soDtlKey": 1000 + j, "newPoDtlKey": 500000 + i * 300 + j}
                for j in range(300)]}}))
    h.db.commit()


def test_a_po_with_300_rows_and_100_past_ops_reads_no_history(h, monkeypatch):
    h.delete_on()
    so = h.seed_doc("SO", 7105, [_line("ITEM-A", 10, 5.0, "HQ") for _ in range(3)])
    so_keys = [r["DtlKey"] for r in so["Details"]]
    po = h.seed_doc("PO", 7001, [_line("ITEM-A", 4, 5.0, "BR1") for _ in range(300)])
    rows = [r["DtlKey"] for r in po["Details"]]

    class _W:
        p_free = rows[0]

    _seed_history(h, _W, 100)
    statements: List[Any] = []

    def before(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    engine = h.db.get_bind()
    event.listen(engine, "before_cursor_execute", before)
    try:
        started = time.perf_counter()
        res = h.run("link_doc_batch", dict(doc_key=7001, links=[
            dict(po_dtl_key=rows[i], so_doc_key=7105, so_dtl_key=so_keys[i], qty=1) for i in range(3)]), key="big")
        took = time.perf_counter() - started
    finally:
        event.remove(engine, "before_cursor_execute", before)
    assert res.outcome == "done", (res.outcome, res.error_code)
    history = [s for s in statements if "ac_write_operation" in s
               and ("JSON_EXTRACT" in s.split("FROM")[0].upper() or "->" in s.split("FROM")[0])]
    print(f"link_doc_batch on a 300-row PO with 100 past ops: {took * 1000:.1f} ms, {len(statements)} statements")
    assert history == []
