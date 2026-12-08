"""PO-LINK-REMARK-SS (RED): ``po_move_row`` / ``POST /api/v1/autocount/po-links/move``.

Spec: documentation/plans/sprint-5/ss-po-link-remark-move.md (AC-1..AC-6). The remark-only Link PO moves
``qty`` of an UNLINKED PO row to ``location`` and the copy carries every field of the base row plus the S/O
note in Further Description; nothing is linked to the SO row. World: PO 7201 row P1 (qty 10, distinctive
values), SO 7202 row S1 (same item, a DIFFERENT delivery date), an SPO 7203 on a second PO row.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from modules.autocount.write_back import payloads
from tests.test_autocount_write_back_gateway_qtso import Gw
from tests.test_autocount_write_back_operations import OpHarness, _line
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

OP = "po_move_row"
LOC = "BRW-BB"
SRC_DATE = "2026-12-05T00:00:00"
SO_DATE = "2027-01-15T00:00:00"
PUT_PO = ("PUT", "editpurchaseorderbydockey")


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def h(db, session_factory, monkeypatch):
    out = OpHarness(db, session_factory, monkeypatch)
    out.delete_on()
    return out


class W:
    def __init__(self, h, *, qty=10, p_over=None, so_item="ITEM-A", so_date=SO_DATE):
        self.h = h
        self.so = h.seed_doc("SO", 7202, [_line(so_item, 20, 5.0, "HQ", DeliveryDate=so_date)])
        self.s1 = self.so["Details"][0]["DtlKey"]
        src = dict(Description="Widget long name", Desc2="second line", ProjNo="PRJ-9", UOM="BOX", UserUOM="BOX",
                   TaxCode="SR", DeliveryDate=SRC_DATE, YourPONo="YP-1", Discount="5%",
                   FurtherDescription="plain remark")
        src.update(p_over or {})
        self.po = h.seed_doc("PO", 7201, [_line("ITEM-A", qty, 7.25, "BR1", **src),
                                          _line("ITEM-A", 4, 5.0, "BR1", UOM="BOX")])
        self.p1, self.p2 = [r["DtlKey"] for r in self.po["Details"]]
        self.spo = h.seed_doc("SPO", 7203, [_line("ITEM-A", 4, 5.0, "BR1", FromDocType="PO", FromDocNo="PO-7201",
                                                  FromDocDtlKey=self.p2)])

    def params(self, qty=4, **over):
        out = dict(doc_key=7201, dtl_key=self.p1, so_doc_key=7202, so_dtl_key=self.s1, qty=Decimal(qty),
                   location=LOC)
        out.update(over)
        return out

    def note(self):
        return payloads.so_link_values(self.so, self.so["Details"][0])["note"]

    def source_fd(self):
        return "plain remark"

    def expected_fd(self):
        """PO-LINK-REMARK-FD-NOTE-ONLY (owner 9 Dec): the copy carries the S/O note ALONE, the note the exact link
        writes for the same SO line; never the source row's FD (part move and whole-row replace alike)."""
        return payloads.append_note(None, self.note())

    def rows(self):
        return self.h.vendor.rows("PO", 7201)

    def row(self, key):
        return next((r for r in self.rows() if r["DtlKey"] == key), None)


def new_rows(h):
    return [r for c in h.vendor.writes() for r in (c.body or {}).get("Details") or [] if r.get("DtlKey") == 0]


def assert_copy(row, w, qty):
    assert row["Description"] == "Widget long name" and row["Desc2"] == "second line"
    assert row["ProjNo"] == "PRJ-9" and row["UOM"] == "BOX" and row["UserUOM"] == "BOX"
    assert float(row["UnitPrice"]) == 7.25 and row["TaxCode"] == "SR" and row["YourPONo"] == "YP-1"
    assert str(row["DeliveryDate"]).startswith("2027-01-15"), row["DeliveryDate"]  # the SO line's day, like the direct link
    assert not row.get("FromDocType") and not row.get("FromDocNo") and not row.get("FromDocDtlKey")
    assert row["Location"] == LOC and float(row["Qty"]) == qty
    assert row["FurtherDescription"] == w.expected_fd()  # a bare row (no note) fails here


# ---- AC-1 part move on an open row ------------------------------------------------------------------------

def test_ac_1_part_of_an_open_row_cuts_then_adds_the_whole_copy(h):
    w = W(h)
    res = h.run(OP, w.params(4))
    assert res.outcome == "done", (res.outcome, res.error_code, res.message)
    cut = next(r for c in h.vendor.writes() for r in c.body["Details"] if r.get("DtlKey") == w.p1)
    assert float(cut["Qty"]) == 6 and cut.get("FullTransferOption") != "D"
    (sent,) = new_rows(h)
    assert_copy(sent, w, 4)
    assert float(w.row(w.p1)["Qty"]) == 6
    stored = next(r for r in w.rows() if r["DtlKey"] not in (w.p1, w.p2))
    assert_copy(stored, w, 4)
    assert res.replaced_lines == []
    assert (res.detail or {}).get("DtlKey") == stored["DtlKey"]


def test_ac_1_moved_row_carries_the_so_note_kill_proof(h):
    w = W(h)
    assert h.run(OP, w.params(4)).outcome == "done"
    stored = next(r for r in w.rows() if r["DtlKey"] not in (w.p1, w.p2))
    assert w.note() in stored["FurtherDescription"] and "plain remark" not in stored["FurtherDescription"]
    assert w.row(w.p1)["FurtherDescription"] == "plain remark"  # the cut row keeps its own FD


PICT = r"{\rtf1\ansi{\pict\pngblip 89504e470d0a1a0a}\par product photo text}"


def test_part_move_copy_fd_is_byte_identical_to_the_exact_link_note_for_the_same_so_line(h):
    """PO-LINK-REMARK-FD-NOTE-ONLY (owner 9 Dec): the remark copy's FD is what the exact link writes on its new row
    for the same SO line: the S/O note alone, none of the source row's pictures / text."""
    w = W(h, p_over=dict(FurtherDescription=PICT, UOM="UNIT", UserUOM="UNIT"))
    assert h.run(OP, w.params(4), key="fd-move").outcome == "done"
    (moved,) = new_rows(h)
    writes = len(h.vendor.writes())
    res = h.run("link_row", dict(doc_key=7201, dtl_key=w.p1, so_doc_key=7202, so_dtl_key=w.s1, qty=Decimal(2)),
                key="fd-exact")
    assert res.outcome == "done", (res.outcome, res.error_code, res.message)
    exact = next(r for c in h.vendor.writes()[writes:] for r in (c.body or {}).get("Details") or []
                 if r.get("DtlKey") == 0)
    assert exact.get("FromDocDtlKey") == w.s1
    assert moved["FurtherDescription"] == exact["FurtherDescription"] == payloads.append_note(None, w.note())
    assert "pict" not in moved["FurtherDescription"] and "product photo" not in moved["FurtherDescription"]
    assert "S/O:" in moved["FurtherDescription"]


# ---- AC-2 partly received row -----------------------------------------------------------------------------

def test_ac_2_partly_received_row_cuts_to_qty_minus_take(h):
    w = W(h)
    res = h.run(OP, w.params(5), receipt_reader=lambda kind, doc, row: Decimal(3))
    assert res.outcome == "done", (res.outcome, res.error_code, res.message)
    assert float(w.row(w.p1)["Qty"]) == 5
    (sent,) = new_rows(h)
    assert_copy(sent, w, 5)


# ---- AC-3 whole row ---------------------------------------------------------------------------------------

def test_ac_3_whole_row_is_one_replace_put_with_the_note(h):
    w = W(h)
    res = h.run(OP, w.params(10))
    assert res.outcome == "done", (res.outcome, res.error_code, res.message)
    first = h.vendor.writes()[0]
    assert (first.method, first.leaf) == PUT_PO
    rows = first.body["Details"]
    assert [r["DtlKey"] for r in rows if r.get("FullTransferOption") == "D"] == [w.p1]
    (copy,) = [r for r in rows if r["DtlKey"] == 0]
    assert_copy(copy, w, 10)
    assert [c for c in h.vendor.writes() if any(r.get("FullTransferOption") == "D" for r in c.body["Details"])] == [first]
    assert w.row(w.p1) is None
    (old, new), = res.replaced_lines
    assert old == w.p1 and w.row(new)["Location"] == LOC
    assert (res.detail or {}).get("DtlKey") == new
    assert "plain remark" not in w.row(new)["FurtherDescription"]  # whole row: the note alone too (owner 9 Dec)


# ---- AC-4 refusals, nothing sent ---------------------------------------------------------------------------

def _refused(h, w, code, params=None, **kw):
    res = h.run(OP, params or w.params(), **kw)
    assert res.outcome == "refused" and res.error_code == code, (res.outcome, res.error_code, res.message)
    assert h.vendor.writes() == []


def test_ac_4_take_above_open_is_qty_above_open(h):
    w = W(h)
    _refused(h, w, "QTY_ABOVE_OPEN", w.params(8), receipt_reader=lambda kind, doc, row: Decimal(3))


def test_ac_4_row_already_linked_to_an_so_row(h):
    w = W(h)
    w.row(w.p1).update(FromDocType="SO", FromDocNo="SO-7202", FromDocDtlKey=w.s1, FromSODtlKey=w.s1)
    _refused(h, w, "ROW_ALREADY_LINKED")


def test_ac_4_row_on_an_spo(h):
    w = W(h)
    _refused(h, w, "ROW_ON_SPO", w.params(dtl_key=w.p2, qty=2))


def test_ac_4_whole_row_with_foc_is_foc_on_row(h):
    w = W(h, p_over=dict(FOCQty=1))
    _refused(h, w, "FOC_ON_ROW", w.params(10))


def test_ac_4_row_already_at_the_location_whole_is_no_change(h):
    w = W(h, p_over=dict(Location=LOC))
    _refused(h, w, "NO_CHANGE", w.params(10))


def test_ac_4_other_item_on_the_so_row_is_item_mismatch(h):
    w = W(h, so_item="ITEM-Z")
    _refused(h, w, "ITEM_MISMATCH")


def test_ac_4_qty_zero_is_qty_invalid(h):
    w = W(h)
    _refused(h, w, "QTY_INVALID", w.params(0))


# ---- AC-5 the route ---------------------------------------------------------------------------------------

MOVE = "/api/v1/autocount/po-links/move"


@pytest.fixture
def gw(h, db):
    return Gw(h, db)


def body(w, qty=4, **over):
    out = {"companyCode": "SRT", "poDocKey": 7201, "poDtlKey": w.p1, "soDocKey": 7202, "soDtlKey": w.s1,
           "qty": qty, "location": LOC}
    out.update(over)
    return out


def test_ac_5_route_moves_and_answers_detail(client, gw):
    w = W(gw.h)
    r = client.post(MOVE, json=body(w), headers=gw.hdr())
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["outcome"] == "done" and got["operationId"] and got["docKey"] == 7201
    assert got["replacedLines"] == [] and got["detail"]["Location"] == LOC and float(got["detail"]["Qty"]) == 4


def test_ac_5_route_whole_row_answers_replaced_lines(client, gw):
    w = W(gw.h)
    r = client.post(MOVE, json=body(w, qty=10), headers=gw.hdr())
    assert r.status_code == 200, r.text
    (pair,) = r.json()["replacedLines"]
    assert pair["oldDtlKey"] == w.p1 and pair["newDtlKey"] and pair["newDtlKey"] != w.p1
    assert r.json()["detail"]["DtlKey"] == pair["newDtlKey"]


def test_ac_5_route_needs_the_idempotency_key(client, gw):
    w = W(gw.h)
    r = client.post(MOVE, json=body(w), headers=gw.hdr(idem=""))
    assert r.status_code == 422 and r.json().get("code") == "IDEMPOTENCY_KEY_REQUIRED", r.text
    assert gw.h.vendor.writes() == []


def test_ac_5_route_same_key_same_answer_no_second_put(client, gw):
    w = W(gw.h)
    first = client.post(MOVE, json=body(w), headers=gw.hdr("k-same"))
    puts = len(gw.h.vendor.writes())
    again = client.post(MOVE, json=body(w), headers=gw.hdr("k-same"))
    assert first.status_code == 200 and again.status_code == 200, (first.text, again.text)
    assert again.json()["operationId"] == first.json()["operationId"]
    assert len(gw.h.vendor.writes()) == puts and puts >= 1


@pytest.mark.parametrize("bad", [{"qty": 0}, {"qty": None}, {"location": ""}, {"location": None}])
def test_ac_5_route_bad_body_is_422(client, gw, bad):
    w = W(gw.h)
    r = client.post(MOVE, json=body(w, **bad), headers=gw.hdr())
    assert r.status_code == 422, r.text
    assert gw.h.vendor.writes() == []


def test_ac_5_route_refusal_is_409_and_nothing_sent(client, gw):
    w = W(gw.h, p_over=dict(Location=LOC))
    r = client.post(MOVE, json=body(w, qty=10), headers=gw.hdr())
    assert r.status_code == 409 and r.json()["errorCode"] == "NO_CHANGE", r.text
    assert gw.h.vendor.writes() == []


# ---- review round 2: resume, recover, discount, route auth --------------------------------------------------

UNKNOWN = lambda *a: None  # noqa: E731 - receipt unknown (the way ``_receipt`` answers ("delete", None))


def resume(h, res, **kw):
    return h.ops(**kw).resume(tenant_id=h.company.tenant_id, company_id=h.company.id, operation_id=res.operation_id)


def strays(w):
    return [r for r in w.rows() if r["DtlKey"] not in (w.p1, w.p2)]


def _settle(h, w, res, **kw):
    """The run ends pending (then Resume decides) or already recovered; never an internal error."""
    if res.outcome == "pending_verification":
        res = resume(h, res, **kw)
    assert res.error_code != "INTERNAL_ERROR", (res.outcome, res.error_code, res.message)
    assert res.outcome in ("recovered", "done"), (res.outcome, res.error_code, res.message)
    if res.outcome == "recovered":
        assert float(w.row(w.p1)["Qty"]) == 10 and strays(w) == []
    else:
        (stray,) = strays(w)
        assert float(w.row(w.p1)["Qty"]) == 6 and float(stray["Qty"]) == 4
        assert stray["FurtherDescription"] == w.expected_fd()
    return res


def test_r2_unknown_receipt_add_500_then_resume_is_recovered_or_done_not_internal_error(h):
    w = W(h)
    h.vendor.apply_then_500_next("PUT", PUT_PO[1], after=1)  # cut lands, the add answers 500
    res = h.run(OP, w.params(4), key="r2-1", receipt_reader=UNKNOWN)
    _settle(h, w, res, receipt_reader=UNKNOWN)


def test_r2_add_refused_after_the_cut_is_recovered_row_back_no_stray(h):
    w = W(h)
    h.vendor.refuse_json_next("PUT", PUT_PO[1], "refused", after=1)
    res = h.run(OP, w.params(4), key="r2-2")
    assert res.outcome == "recovered", (res.outcome, res.error_code, res.message)
    assert float(w.row(w.p1)["Qty"]) == 10 and strays(w) == []


def test_r2_add_landed_but_answered_500_ends_done_with_the_note_once_or_recovered(h):
    w = W(h)
    h.vendor.apply_then_500_next("PUT", PUT_PO[1], after=1)
    res = h.run(OP, w.params(4), key="r2-3")
    out = _settle(h, w, res)
    if out.outcome == "done":
        (stray,) = strays(w)
        assert stray["FurtherDescription"].count(w.note()) == 1


def test_r2_whole_row_replace_landed_but_answered_500_resume_is_done(h):
    w = W(h)
    h.vendor.apply_then_500_next("PUT", PUT_PO[1])
    res = h.run(OP, w.params(10), key="r2-4")
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    out = resume(h, res)
    assert out.outcome == "done", (out.outcome, out.error_code, out.message)
    (new,) = strays(w)
    assert w.row(w.p1) is None and new["FurtherDescription"].count(w.note()) == 1
    (pair,) = out.replaced_lines
    assert tuple(pair) == (w.p1, new["DtlKey"])


@pytest.mark.parametrize("discount,kept", [("10", ""), ("5%+2%", "5%+2%"), ("5%", "5%")])
def test_r2_part_move_discount_follows_link_discount(h, discount, kept):
    w = W(h, p_over=dict(Discount=discount))
    assert h.run(OP, w.params(4), key=f"r2-5-{discount}").outcome == "done"
    (sent,) = new_rows(h)
    assert (sent.get("Discount") or "") == kept == payloads.link_discount(discount)


def test_r2_route_pull_only_key_is_403_scope_required(client, h, db):
    from tests.test_autocount_write_back_gateway import _hdr, _key

    gw = Gw(h, db)
    w = W(h)
    _row, plain = _key(db, [h.company.id])  # default scope: pull
    r = client.post(MOVE, json=body(w), headers={**_hdr(plain), "Idempotency-Key": "k"})
    assert r.status_code == 403 and r.json().get("code") == "SCOPE_REQUIRED", r.text
    assert gw and h.vendor.writes() == []


def test_r2_route_other_tenants_company_is_unreachable(client, h, db):
    from tests.test_autocount_write_back_gateway import OTHER_TENANT, _company, _other_tenant

    gw = Gw(h, db)
    w = W(h)
    _other_tenant(db)
    _company(db, OTHER_TENANT, code="THEIRS", database="AED_THEIRS")
    r = client.post(MOVE, json=body(w, companyCode="THEIRS"), headers=gw.hdr("k-other"))
    assert r.status_code in (403, 404), r.text
    assert h.vendor.writes() == []


# ---- review round 3: the fault hits the CUT PUT, then Resume ----------------------------------------------------

def _cut_500_then_resume(h, receipt_reader):
    w = W(h)
    h.vendor.apply_then_500_next("PUT", "EditPurchaseOrderbydockey")  # the first PUT = the cut
    res = h.run(OP, w.params(4), key="r3", receipt_reader=receipt_reader)
    assert res.outcome == "pending_verification", (res.outcome, res.error_code, res.message)
    assert float(w.row(w.p1)["Qty"]) == 6 and strays(w) == []
    out = resume(h, res, receipt_reader=receipt_reader)
    assert out.error_code != "INTERNAL_ERROR", (out.outcome, out.error_code, out.message)
    if out.outcome == "recovered":
        assert float(w.row(w.p1)["Qty"]) == 10 and strays(w) == []
    else:
        assert out.outcome == "done", (out.outcome, out.error_code, out.message)
        (stray,) = strays(w)
        assert float(w.row(w.p1)["Qty"]) == 6 and float(stray["Qty"]) == 4
        assert stray["FurtherDescription"].count(w.note()) == 1


def test_r3_cut_500_then_resume_with_unknown_receipt(h):
    _cut_500_then_resume(h, lambda k, d, r: None)


def test_r3_cut_500_then_resume_with_known_receipt_control(h):
    _cut_500_then_resume(h, lambda k, d, r: Decimal(0))


def test_so_line_without_a_date_gives_the_copy_no_source_date(h):
    w = W(h, so_date="")
    assert h.run(OP, w.params(4)).outcome == "done"
    (sent,) = new_rows(h)
    assert not str(sent.get("DeliveryDate") or "").startswith("2026-12-05"), sent.get("DeliveryDate")
    stored = next(r for r in w.rows() if r["DtlKey"] not in (w.p1, w.p2))
    assert not str(stored.get("DeliveryDate") or "").startswith("2026-12-05"), stored.get("DeliveryDate")


def test_a_recovered_whole_move_re_adds_the_original_row_with_its_own_delivery_date(h):
    from tests.test_autocount_write_back_operations import _resume, drop_new_row_once

    w = W(h)
    drop_new_row_once(h)  # the "D" lands, the copy does not
    h.vendor.apply_then_500_next("PUT", PUT_PO[1])  # and AutoCount answers 500
    res = h.run(OP, w.params(10), key="date-rec")
    assert res.outcome == "pending_verification", (res.outcome, res.error_code, res.message)
    out = _resume(h, res)
    assert out.outcome == "recovered", (out.outcome, out.error_code, out.message)
    (back,) = strays(w)  # the original row, re-added
    assert float(back["Qty"]) == 10 and back["Location"] == "BR1"
    assert str(back["DeliveryDate"]).startswith("2026-12-05"), back["DeliveryDate"]  # its own day, not the SO's
    assert not str(back["DeliveryDate"]).startswith("2027-01-15")


def test_a_normal_whole_move_copy_still_has_the_so_date(h):
    w = W(h)
    assert h.run(OP, w.params(10), key="date-ok").outcome == "done"
    (copy,) = new_rows(h)
    assert str(copy["DeliveryDate"]).startswith("2027-01-15"), copy["DeliveryDate"]
