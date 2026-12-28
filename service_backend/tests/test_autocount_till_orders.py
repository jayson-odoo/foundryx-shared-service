"""SS-AUTOCOUNT-SO-WRITE: till-order Sales Orders, idempotent on the consumer order number.

Behaviour card: ``documentation/plans/sprint-5/ss-autocount-so-write.md``. Driven for real through the
gateway routes (``/api/v1/autocount/till-orders``) over the in-memory fake AutoCount, the same rig as the
plan 57 / plan 62 gateway tests. Order numbers below are made up.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, List

import pytest

from app.main import app  # noqa: F401
from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcApiCallLog, AcTillOrder, AcWriteOperation
from modules.autocount.write_back import till_orders
from modules.autocount.write_back.primitives import PrimitiveService
from tests.test_autocount_write_back_gateway import _hdr, _key
from tests.test_autocount_write_back_service import DB1
from tests.autocount_create_age import age_creates
from tests.test_autocount_write_back_gateway_qtso import PREFIX, Gw, code, no_secret
from tests.test_autocount_write_back_operations import OpHarness, db, h  # noqa: F401
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

URL = f"{PREFIX}/till-orders"
EW = "EW-TEST-0001"


@pytest.fixture
def gw(h, db):
    h.vendor.stamp_created = True
    return Gw(h, db)


def posts(h) -> List[Any]:
    return [c for c in h.vendor.writes() if c.method == "POST"]


def cancels(h) -> List[Any]:
    return [c for c in h.vendor.writes() if c.method == "DELETE"]


def body(ref=EW, **over) -> dict:
    out = {
        "companyCode": "SRT", "orderRef": ref,
        "header": {"debtorCode": "CASH-1", "docDate": "2026-11-04", "displayTerm": "C.O.D.",
                   "currencyCode": "MYR", "currencyRate": 1, "description": "till order"},
        "lines": [{"itemCode": "ITEM-1", "uom": "UNIT", "qty": 2, "unitPrice": 10.5, "location": "HQ"}],
    }
    out.update(over)
    return out


def create(client, gw, b=None, **hdr):
    return client.post(URL, json=b or body(), headers=gw.hdr(idem="", **hdr))


def cancel(client, gw, ref=EW, reason="customer changed mind"):
    return client.post(f"{URL}/{ref}/cancel", json={"companyCode": "SRT", "reason": reason},
                       headers=gw.hdr(idem=""))


def ledger(db, ref=EW) -> AcTillOrder:
    db.expire_all()
    return db.query(AcTillOrder).filter(AcTillOrder.order_ref == ref).one()


# ============================== create ==========================================================

def test_create_makes_one_so_with_the_order_number_in_ref(client, h, gw, db):
    r = create(client, gw)
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["result"] == "created" and a["outcome"] == "done" and a["docNo"] and a["docKey"]
    assert a["orderRef"] == EW and a["payloadChanged"] is False
    [post] = posts(h)
    assert post.leaf == "newsalesorder" and post.body["Ref"] == EW
    row = ledger(db)
    assert (row.status, row.doc_key, row.doc_no) == ("synced", a["docKey"], a["docNo"])
    assert row.create_operation_id
    no_secret(r)


def test_double_create_returns_the_existing_so_and_never_posts_again(client, h, gw):
    first = create(client, gw).json()
    second = create(client, gw)
    assert second.status_code == 200
    assert second.json()["result"] == "existing"
    assert (second.json()["docKey"], second.json()["docNo"]) == (first["docKey"], first["docNo"])
    assert len(posts(h)) == 1 and len(h.vendor.docs["SO"]) == 1


def test_a_second_create_with_a_changed_payload_returns_the_existing_so_flagged(client, h, gw):
    first = create(client, gw).json()
    changed = body()
    changed["lines"][0]["unitPrice"] = 12.0  # price changed after create
    r = create(client, gw, changed)
    assert r.status_code == 200
    assert r.json()["result"] == "existing" and r.json()["payloadChanged"] is True
    assert r.json()["docNo"] == first["docNo"]
    assert len(posts(h)) == 1  # AutoCount data is never changed automatically


def test_the_same_order_number_under_another_api_key_is_still_one_so(client, h, gw, db):
    create(client, gw)
    _row, other_plain = _key(db, [h.company.id], scopes=["write_back"])
    r = client.post(URL, json=body(), headers=_hdr(other_plain))
    assert r.status_code == 200 and r.json()["result"] == "existing", r.text
    assert len(posts(h)) == 1


def test_two_order_numbers_make_two_sos(client, h, gw):
    a = create(client, gw).json()
    b = create(client, gw, body("EW-TEST-0002")).json()
    assert a["result"] == b["result"] == "created" and a["docKey"] != b["docKey"]
    assert len(posts(h)) == 2


PRE_SAVE = '{"Message": "Debtor not found", "ExceptionType": "AutoCount.DebtorRecordNotFoundException"}'


def test_ss_refusal_is_released_and_a_corrected_retry_creates_once(client, h, gw, db):
    bad = body()
    del bad["header"]["currencyCode"]
    r1 = create(client, gw, bad)
    assert r1.status_code == 422 and r1.json()["result"] == "failed", r1.text
    assert ledger(db).status == "failed" and h.vendor.no_http()
    r2 = create(client, gw)
    assert r2.status_code == 200 and r2.json()["result"] == "created", r2.text
    assert len(posts(h)) == 1 and len(h.vendor.docs["SO"]) == 1


def test_a_pre_save_vendor_refusal_is_failed_and_a_retry_creates_once(client, h, gw, db):
    h.vendor.fail_next("POST", "NewSalesOrder", status=500, text=PRE_SAVE)
    r1 = create(client, gw)
    assert r1.json()["result"] == "failed", r1.text
    assert ledger(db).status == "failed" and h.vendor.docs["SO"] == []
    r2 = create(client, gw)
    assert r2.status_code == 200 and r2.json()["result"] == "created", r2.text
    assert len(posts(h)) == 2 and len(h.vendor.docs["SO"]) == 1


def test_a_vendor_refusal_that_may_have_landed_stays_unknown(client, h, gw, db):
    h.vendor.fail_next("POST", "NewSalesOrder", status=400, text="Debtor not found")
    r1 = create(client, gw)
    assert r1.status_code == 202 and r1.json()["result"] == "unknown", r1.text
    assert ledger(db).status == "unknown"


def test_lost_answer_is_looked_up_by_ref_and_never_posted_twice(client, h, gw, db):
    h.vendor.apply_then_500_next("POST", "NewSalesOrder")
    r1 = create(client, gw)
    assert r1.status_code == 202 and r1.json()["result"] == "unknown", r1.text
    assert ledger(db).status == "unknown" and len(h.vendor.docs["SO"]) == 1
    r2 = create(client, gw)
    assert r2.status_code == 200 and r2.json()["result"] == "recovered", r2.text
    assert r2.json()["docNo"] == h.vendor.docs["SO"][0]["DocNo"]
    assert len(posts(h)) == 1 and ledger(db).status == "synced"
    r3 = create(client, gw)
    assert r3.json()["result"] == "existing" and len(posts(h)) == 1


def test_lost_answer_retry_with_a_changed_payload_still_resends_the_first_body(client, h, gw):
    h.vendor.apply_then_500_next("POST", "NewSalesOrder")
    create(client, gw)
    changed = body()
    changed["lines"][0]["qty"] = 3
    r = create(client, gw, changed)
    assert r.json()["result"] == "recovered" and r.json()["payloadChanged"] is True, r.text
    assert len(posts(h)) == 1 and len(h.vendor.docs["SO"]) == 1


def test_a_look_alike_so_without_our_ref_is_not_ours(client, h, gw):
    h.vendor.apply_then_500_next("POST", "NewSalesOrder")
    create(client, gw)
    h.vendor.docs["SO"][0]["Ref"] = "SOMEONE-ELSE"  # same party + lines, typed by a person
    age_creates(h.db)
    r = create(client, gw)
    assert r.json()["result"] == "recovered", r.text  # the fresh create under the same key
    assert len(posts(h)) == 2 and len(h.vendor.docs["SO"]) == 2


@pytest.mark.parametrize("mode", ["fail", "timeout"])
def test_nothing_created_posts_once_more(client, h, gw, mode):
    getattr(h.vendor, f"{mode}_next")("POST", "NewSalesOrder")
    create(client, gw)
    assert h.vendor.docs["SO"] == []
    age_creates(h.db)  # AutoCount had time to finish the first save
    r = create(client, gw)
    assert r.status_code == 200 and r.json()["docNo"], r.text
    assert len(posts(h)) == 2 and len(h.vendor.docs["SO"]) == 1


def _till(h, db) -> till_orders.TillOrderService:
    return till_orders.TillOrderService(db, h.ops(), h.service())


def _create_direct(h, db):
    b = body()
    header = {"DebtorCode": "CASH-1", "DocDate": "2026-11-04T00:00:00", "DisplayTerm": "C.O.D.",
              "CurrencyCode": "MYR", "CurrencyRate": 1, "Description": "till order"}
    lines = [{"ItemCode": "ITEM-1", "UOM": "UNIT", "Qty": 2, "UnitPrice": 10.5, "Location": "HQ"}]
    return _till(h, db).create(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, order_ref=EW,
                               params={"header": b["header"], "lines": b["lines"]}, header=header, lines=lines)


def test_kill_mid_call_then_retry_finds_the_landed_so_and_makes_no_second(h, gw, db, monkeypatch):
    """The process dies after AutoCount saved the SO but before anything was recorded."""
    real = PrimitiveService.create_doc

    def killed(self, **kw):
        real(self, **kw)
        raise SystemExit("killed")

    monkeypatch.setattr(PrimitiveService, "create_doc", killed)
    with pytest.raises(SystemExit):
        _create_direct(h, db)
    monkeypatch.setattr(PrimitiveService, "create_doc", real)
    db.rollback()
    assert len(h.vendor.docs["SO"]) == 1
    op = db.query(AcWriteOperation).filter(AcWriteOperation.idempotency_key == till_orders.create_key(EW)).one()
    # a SIGKILL runs no finally: the operation stays exactly as committed before the vendor call
    db.query(AcWriteOperation).filter(AcWriteOperation.id == op.id).update(
        {"status": "in_progress", "result_json": None})
    db.commit()
    early = _create_direct(h, db)  # still inside the busy window: never a second write
    assert early["result"] == "in_progress", early
    assert len(posts(h)) == 1
    old = datetime.now(timezone.utc) - timedelta(seconds=till_orders.BUSY_WINDOW_SECONDS + 60)
    db.query(AcWriteOperation).filter(AcWriteOperation.id == op.id).update({"updated_at": old})
    db.commit()
    done = _create_direct(h, db)
    assert done["result"] == "recovered" and done["docNo"] == h.vendor.docs["SO"][0]["DocNo"], done
    assert len(posts(h)) == 1 and len(h.vendor.docs["SO"]) == 1
    assert _create_direct(h, db)["result"] == "existing" and len(posts(h)) == 1


# ============================== cancel ==========================================================

def test_cancel_cancels_then_a_second_cancel_is_a_no_op(client, h, gw, db):
    create(client, gw)
    r = cancel(client, gw)
    assert r.status_code == 200 and r.json()["result"] == "cancelled", r.text
    [call] = cancels(h)
    assert call.leaf == "cancelsalesorderbydocno"
    row = ledger(db)
    assert row.status == "cancelled" and row.cancel_reason == "customer changed mind" and row.cancelled_at
    again = cancel(client, gw)
    assert again.status_code == 200 and again.json()["result"] == "already_cancelled"
    assert len(cancels(h)) == 1


def test_cancel_of_an_unknown_order_is_not_found_with_no_call(client, h, gw):
    r = cancel(client, gw, "EW-TEST-9999")
    assert r.status_code == 200 and r.json()["result"] == "not_found", r.text
    assert r.json()["message"]
    assert h.vendor.no_http()


def test_cancel_of_a_failed_create_is_not_found(client, h, gw):
    h.vendor.fail_next("POST", "NewSalesOrder", status=500, text=PRE_SAVE)
    create(client, gw)
    r = cancel(client, gw)
    assert r.json()["result"] == "not_found" and cancels(h) == []
    assert len(posts(h)) == 1


@pytest.mark.parametrize("mode", ["fail", "timeout"])
def test_cancel_after_an_unknown_create_that_never_landed_never_creates_an_so(client, h, gw, db, mode):
    """Reviewer blocker: the cancel only LOOKS the earlier attempt up; it never POSTs."""
    getattr(h.vendor, f"{mode}_next")("POST", "NewSalesOrder")
    create(client, gw)
    assert ledger(db).status == "unknown" and h.vendor.docs["SO"] == []
    age_creates(h.db)
    r = cancel(client, gw)
    assert r.status_code == 200 and r.json()["result"] == "not_found", r.text
    assert len(posts(h)) == 1 and cancels(h) == [] and h.vendor.docs["SO"] == []
    again = create(client, gw)  # the till order is still creatable later, exactly once
    assert again.json()["result"] == "created", again.text
    assert len(h.vendor.docs["SO"]) == 1


def test_cancel_of_a_delivered_or_invoiced_so_is_not_cancellable(client, h, gw, db):
    a = create(client, gw).json()
    h.vendor.transferred_docs[("SO", a["docKey"])] = (
        "The document was transfered to other document, so it is not allow to cancel.")
    r = cancel(client, gw)
    assert r.status_code == 409 and r.json()["result"] == "not_cancellable", r.text
    assert "delivered or invoiced" in r.json()["message"]
    assert ledger(db).status == "synced"


def test_cancel_of_an_so_already_voided_in_autocount_is_already_cancelled(client, h, gw, db):
    create(client, gw)
    h.vendor.docs["SO"][0]["Cancelled"] = "T"
    r = cancel(client, gw)
    assert r.status_code == 200 and r.json()["result"] == "already_cancelled", r.text
    assert ledger(db).status == "cancelled"


def test_cancel_after_a_lost_answer_settles_the_create_first(client, h, gw, db):
    h.vendor.apply_then_500_next("POST", "NewSalesOrder")
    create(client, gw)
    r = cancel(client, gw)
    assert r.json()["result"] == "cancelled", r.text
    assert len(posts(h)) == 1 and len(cancels(h)) == 1


def test_create_after_cancel_returns_the_cancelled_so_and_never_posts(client, h, gw):
    create(client, gw)
    cancel(client, gw)
    r = create(client, gw)
    assert r.json()["result"] == "existing" and r.json()["status"] == "cancelled"
    assert len(posts(h)) == 1


# ============================== read + guards ===================================================

def test_read_answers_the_ledger_without_calling_autocount(client, h, gw):
    a = create(client, gw).json()
    before = len(h.vendor.calls)
    r = client.get(f"{URL}/{EW}?companyCode=SRT", headers=gw.hdr(idem=""))
    assert r.status_code == 200 and r.json()["docNo"] == a["docNo"] and r.json()["status"] == "synced"
    assert len(h.vendor.calls) == before
    missing = client.get(f"{URL}/EW-TEST-7777?companyCode=SRT", headers=gw.hdr(idem=""))
    assert missing.json()["result"] == "not_found"


@pytest.mark.parametrize("ref", ["", "EW 1", "E" * 31])
def test_a_bad_order_number_is_422_and_nothing_is_sent(client, h, gw, ref):
    r = create(client, gw, body(ref))
    assert r.status_code == 422 and code(r) == "TILL_REF_INVALID", r.text
    assert h.vendor.no_http()


def test_a_header_ref_other_than_the_order_number_is_422(client, h, gw):
    b = body()
    b["header"]["ref"] = "OTHER"
    r = create(client, gw, b)
    assert r.status_code == 422 and code(r) == "TILL_REF_CONFLICT", r.text
    assert h.vendor.no_http()


def test_empty_lines_are_422(client, h, gw):
    r = create(client, gw, body(lines=[]))
    assert r.status_code == 422 and h.vendor.no_http()


def test_pull_only_key_is_403_and_nothing_is_sent(client, h, gw, db):
    _row, plain = _key(db, [h.company.id])  # default scope: pull
    for r in (client.post(URL, json=body(), headers=_hdr(plain)),
              client.post(f"{URL}/{EW}/cancel", json={"companyCode": "SRT"}, headers=_hdr(plain))):
        assert r.status_code == 403 and code(r) == "SCOPE_REQUIRED", r.text
    assert h.vendor.no_http()


def test_a_live_book_is_write_disabled_and_nothing_is_sent(client, h, gw, db):
    h.company.write_connection_id = h._connection(DB1, DEFAULT_TENANT_ID).id  # a live book, not db3
    db.commit()
    r = create(client, gw)
    assert r.status_code == 403 and r.json()["result"] == "failed", r.text
    assert h.vendor.no_http()


def test_every_autocount_call_is_logged_with_no_secret(client, h, gw, db):
    h.vendor.apply_then_500_next("POST", "NewSalesOrder")
    create(client, gw)
    create(client, gw)
    cancel(client, gw)
    db.expire_all()
    logged = db.query(AcApiCallLog).all()
    assert len(logged) == len(h.vendor.calls)
    for row in logged:
        text = repr({c.name: getattr(row, c.name) for c in row.__table__.columns})
        for bit in ("app-secret-1", "pw-secret-9"):
            assert bit not in text


def test_the_generic_create_route_ignores_a_callers_match_ref_flag(client, h, gw, db):
    b = body()
    b.pop("orderRef")
    b["matchRef"] = True
    b["header"]["ref"] = "R-1"
    r = client.post(f"{PREFIX}/documents/sales-orders", json=b, headers=gw.hdr("gen-1"))
    assert r.status_code == 200, r.text
    op = db.query(AcWriteOperation).filter(AcWriteOperation.idempotency_key == "gen-1").one()
    assert "ref" not in (op.snapshot_json or {})


def test_a_racing_settle_never_downgrades_a_synced_order(h, gw, db, monkeypatch):
    """Another call synced the order while this one ran and lost (IDEMPOTENCY_CONFLICT)."""
    svc = _till(h, db)

    def raced(**kw):
        row = db.query(AcTillOrder).filter(AcTillOrder.order_ref == EW).one()
        row.status, row.doc_key, row.doc_no = "synced", 777, "SO-RACED"
        db.commit()
        return {"outcome": "refused", "errorCode": "IDEMPOTENCY_CONFLICT", "message": "", "warnings": []}

    monkeypatch.setattr(svc.ops, "run_primitive", raced)
    b = body()
    answer = svc.create(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, order_ref=EW,
                        params={"header": b["header"], "lines": b["lines"]},
                        header={"DebtorCode": "CASH-1"}, lines=[{"ItemCode": "ITEM-1"}])
    assert answer["result"] == "existing" and answer["docNo"] == "SO-RACED", answer
    assert ledger(db).status == "synced"
