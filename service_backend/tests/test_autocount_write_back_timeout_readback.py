"""AUTOCOUNT-PO-TIMEOUT-READBACK: after a write times out, the document is read back and the outcome decided.

Behaviour card: documentation/plans/sprint-5/ss-autocount-timeout-readback.md. The vendor is the in-memory
``FakeAutoCountVendor`` (no network): ``apply_then_timeout_next`` = AutoCount saved, the answer never came;
``timeout_next`` = it never got the write.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List

import pytest

from modules.autocount.models import AcApiCallLog
from modules.autocount.write_back import timeout_readback as tr
from tests.test_autocount_write_back_primitives import Harness, _header, _line
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

EDIT_PO = "EditPurchaseOrderbydockey"


@pytest.fixture
def db(session_factory):
    session = session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def h(db, session_factory, monkeypatch):
    return Harness(db, session_factory, monkeypatch)


def _po(h):
    doc = h.seed_doc("PO", 7001, [_line("A", 10, 5.0), _line("B", 4, 6.0, "BR1")], doc_no="PO-TEST-1")
    return [r["DtlKey"] for r in doc["Details"]]


def _puts(h) -> List[Any]:
    return [c for c in h.vendor.calls if c.method == "PUT"]


def _checks(h, action_id: str) -> List[str]:
    h.db.expire_all()
    rows = (h.db.query(AcApiCallLog).filter(AcApiCallLog.action_id == action_id)
            .order_by(AcApiCallLog.created_at).all())
    return [r.error_code for r in rows if r.outcome == "timeout_check"]


def _outcomes(h, action_id: str) -> List[str]:
    h.db.expire_all()
    rows = (h.db.query(AcApiCallLog).filter(AcApiCallLog.action_id == action_id)
            .order_by(AcApiCallLog.created_at).all())
    return [f"{r.method} {r.outcome}" for r in rows]


def _qty(h, dtl_key) -> Any:
    return next(r["Qty"] for r in h.vendor.rows("PO", 7001) if r["DtlKey"] == dtl_key)


# ---- the three outcomes -------------------------------------------------------------------------------------

def test_saved_before_the_timeout_is_done_and_never_resent(h):
    keys = _po(h)
    h.vendor.apply_then_timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 1
    assert _qty(h, keys[0]) == 12
    assert h.action(res).outcome == "done"
    assert _checks(h, res.action_id) == [tr.SAVED_AFTER_TIMEOUT]
    assert "PUT timeout" in _outcomes(h, res.action_id)


def test_not_saved_idempotent_edit_is_retried_once_then_done(h):
    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "done", (res.outcome, res.error_code)
    puts = _puts(h)
    assert len(puts) == 2 and puts[0].body == puts[1].body  # the same body, once more
    assert _qty(h, keys[0]) == 12
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT]


def test_retry_count_setting_zero_never_resends(h, monkeypatch):
    # owner ruling 18 Dec: the retry count is a setting, not fixed in code
    monkeypatch.setattr(tr.settings, "autocount_write_timeout_retries", 0)
    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    assert len(_puts(h)) == 1
    assert _checks(h, res.action_id) == [tr.NOT_SAVED_NO_RETRY]


def test_retry_count_setting_two_resends_twice_then_done(h, monkeypatch):
    monkeypatch.setattr(tr.settings, "autocount_write_timeout_retries", 2)
    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 3 and _qty(h, keys[0]) == 12
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.RETRY_AFTER_TIMEOUT]


def test_partly_saved_is_mismatch_check_in_autocount_never_retried(h):
    keys = _po(h)

    def first_row_only(body):
        body["Details"] = body["Details"][:1]
        return body

    h.vendor.apply_then_timeout_next("PUT", EDIT_PO, transform=first_row_only)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}, {"DtlKey": keys[1], "Qty": 9}])
    assert res.outcome == "mismatch", (res.outcome, res.error_code)
    assert res.message.startswith(tr.CHECK_IN_AUTOCOUNT) and "PO-TEST-1" in res.message
    assert res.doc_no == "PO-TEST-1"
    assert len(_puts(h)) == 1
    assert _qty(h, keys[0]) == 12 and _qty(h, keys[1]) == 4
    assert _checks(h, res.action_id) == [tr.PARTLY_SAVED]


def test_retry_times_out_too_and_still_unsaved_is_pending_check_in_autocount(h):
    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    assert res.error_code == "WRITE_TIMEOUT"
    assert res.message.startswith(tr.CHECK_IN_AUTOCOUNT) and "PO-TEST-1" in res.message
    assert len(_puts(h)) == 2  # default setting: one retry
    assert _qty(h, keys[0]) == 10
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.TIMEOUT_AGAIN]


def test_retry_times_out_but_saved_is_done(h):
    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    h.vendor.apply_then_timeout_next("PUT", EDIT_PO)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 2
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.SAVED_AFTER_TIMEOUT]


# ---- adds and creates are resent once too (owner ruling 18 Dec) ---------------------------------------------------

def test_add_line_unsaved_is_retried_once_then_done(h):
    _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.service().add_line(**h.args("PO", doc_key=7001, line=_line("C", 1, 3.0)))
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 2
    assert len(h.vendor.rows("PO", 7001)) == 3
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT]


def test_add_line_saved_before_the_timeout_is_done(h):
    _po(h)
    h.vendor.apply_then_timeout_next("PUT", EDIT_PO)
    res = h.service().add_line(**h.args("PO", doc_key=7001, line=_line("C", 1, 3.0)))
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 1 and len(h.vendor.rows("PO", 7001)) == 3
    assert res.new_dtl_key is not None


def test_create_with_its_number_saved_before_the_timeout_is_done(h):
    h.vendor.apply_then_timeout_next("POST", "NewPurchaseOrder")
    res = h.create("PO", header=_header("PO", DocNo="PO-NEW-1"), lines=[_line()])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len([c for c in h.vendor.calls if c.method == "POST"]) == 1
    assert _checks(h, res.action_id) == [tr.SAVED_AFTER_TIMEOUT]


def test_create_unsaved_is_retried_once_then_done(h):
    h.vendor.timeout_next("POST", "NewPurchaseOrder")
    res = h.create("PO", header=_header("PO", DocNo="PO-NEW-2"), lines=[_line()])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len([c for c in h.vendor.calls if c.method == "POST"]) == 2
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT]


def test_create_resend_follows_the_setting_and_stops_at_the_count(h, monkeypatch):
    # owner ruling 18 Dec: the count is a setting; a create is read by its number, so a still-absent one is resent
    monkeypatch.setattr(tr.settings, "autocount_write_timeout_retries", 2)
    for _ in range(3):
        h.vendor.timeout_next("POST", "NewPurchaseOrder")
    res = h.create("PO", header=_header("PO", DocNo="PO-NEW-3"), lines=[_line()])
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    assert len([c for c in h.vendor.calls if c.method == "POST"]) == 3
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.RETRY_AFTER_TIMEOUT, tr.TIMEOUT_AGAIN]


def test_create_resend_that_autocount_refuses_answers_the_refusal(h):
    h.vendor.timeout_next("POST", "NewPurchaseOrder")
    h.vendor.fail_next("POST", "NewPurchaseOrder", 500, "kaput")
    res = h.create("PO", header=_header("PO", DocNo="PO-NEW-4"), lines=[_line()])
    assert res.outcome == "vendor_error", (res.outcome, res.error_code)
    assert len([c for c in h.vendor.calls if c.method == "POST"]) == 2


# ---- unchanged behaviour ------------------------------------------------------------------------------------

def test_unreadable_after_the_timeout_stays_pending(h):
    import httpx

    keys = _po(h)
    h.vendor.timeout_next("PUT", EDIT_PO)
    real = h.vendor._handle

    def reads_fail_after_the_put(request):
        if request.method == "GET" and _puts(h):
            return httpx.Response(500, text="read failed")
        return real(request)

    h.vendor.transport = httpx.MockTransport(reads_fail_after_the_put)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    assert len(_puts(h)) == 1
    assert _checks(h, res.action_id) == [tr.CHECK_UNREADABLE]


def test_connect_error_is_not_read_back(h, monkeypatch):
    import httpx

    keys = _po(h)
    real = h.vendor._handle

    def refuse_put(request):
        if request.method == "PUT":
            raise httpx.ConnectError("injected")
        return real(request)

    h.vendor.transport = httpx.MockTransport(refuse_put)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "pending_verification" and res.error_code == "WRITE_CONNECT"
    assert _checks(h, res.action_id) == []


# ---- plan 55 flows (service.WriteBackService): relocate and the split's restore PUT -------------------------

@pytest.fixture
def oh(db, session_factory, monkeypatch):
    from tests.test_autocount_write_back_operations import OpHarness

    return OpHarness(db, session_factory, monkeypatch)


@pytest.fixture
def world(oh):
    from tests.test_autocount_write_back_operations import World

    return World(oh)


def _row(vendor, dtl_key):
    return next(r for r in vendor.rows("PO", 7001) if r["DtlKey"] == dtl_key)


def _relocate(oh, world):
    from modules.autocount.write_back.service import WriteBackService

    _row(oh.vendor, world.p_linked)["Location"] = "BR1"  # SO row sits at HQ: the relocate moves it back
    svc = WriteBackService(oh.db, **oh.factories())
    return svc.relocate(tenant_id=oh.company.tenant_id, company_id=oh.company.id, po_doc_key=7001,
                        po_dtl_key=world.p_linked, key_id="k1")


def test_relocate_saved_before_the_timeout_is_done_one_put(oh, world):
    oh.vendor.apply_then_timeout_next("PUT", EDIT_PO)
    res = _relocate(oh, world)
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(oh)) == 1 and _row(oh.vendor, world.p_linked)["Location"] == "HQ"
    assert _checks(oh, res.action_id) == [tr.SAVED_AFTER_TIMEOUT]


def test_relocate_unsaved_is_retried_once_then_done(oh, world):
    oh.vendor.timeout_next("PUT", EDIT_PO)
    res = _relocate(oh, world)
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(oh)) == 2 and _row(oh.vendor, world.p_linked)["Location"] == "HQ"
    assert _checks(oh, res.action_id) == [tr.RETRY_AFTER_TIMEOUT]


def test_relocate_retry_times_out_too_is_pending_check_in_autocount(oh, world):
    oh.vendor.timeout_next("PUT", EDIT_PO)
    oh.vendor.timeout_next("PUT", EDIT_PO)
    res = _relocate(oh, world)
    assert res.outcome == "pending_verification", (res.outcome, res.error_code)
    assert res.message.startswith(tr.CHECK_IN_AUTOCOUNT)
    assert len(_puts(oh)) == 2 and _row(oh.vendor, world.p_linked)["Location"] == "BR1"
    assert _checks(oh, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.TIMEOUT_AGAIN]


def test_split_restore_put_unsaved_is_retried_once_then_done(oh, world):
    oh.vendor.timeout_next("PUT", EDIT_PO, after=1)  # the split lands; its restore PUT times out
    res = oh.run("split_link", dict(po_doc_key=7001, po_dtl_key=world.p_free, so_doc_key=7002,
                                    so_dtl_key=world.so_a, qty=2))
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(oh)) == 3  # the split, the restore, its one retry


def test_split_restore_put_saved_before_the_timeout_is_done(oh, world):
    oh.vendor.apply_then_timeout_next("PUT", EDIT_PO, after=1)
    res = oh.run("split_link", dict(po_doc_key=7001, po_dtl_key=world.p_free, so_doc_key=7002,
                                    so_dtl_key=world.so_a, qty=2))
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(oh)) == 2


# ---- the action deadline still holds --------------------------------------------------------------------------

class _NoteClient:
    def __init__(self):
        self.notes: List[str] = []

    def note_timeout_check(self, method, path, code):
        self.notes.append(code)


def test_db3_runner_wrappers_forward_the_timeout_check_so_no_decision_row_is_dropped():
    # the db3 runner's test taps wrap the real client; a timeout check through them must reach it
    from modules.autocount.write_back.runner import _FaultClient, _Tap, _TapClient

    inner = _NoteClient()
    wrapped = _FaultClient(_TapClient(inner, _Tap()), SimpleNamespace(fault=None))
    tr.note(wrapped, "PUT", "/x", tr.SAVED_AFTER_TIMEOUT)
    assert inner.notes == [tr.SAVED_AFTER_TIMEOUT]


def test_no_retry_once_the_action_deadline_has_passed():
    from modules.autocount.write_back.client import WriteTransportError

    sent: List[int] = []

    def send():
        sent.append(1)
        raise WriteTransportError("WRITE_TIMEOUT")

    clock = iter([True, False])  # time for the read, none left for the retry
    client = _NoteClient()
    settled = tr.send_settled(
        client, "PUT", "/EditPurchaseOrderbydockey",
        send=send, read=lambda: {"DocKey": 1}, unchanged=lambda after: True, in_time=lambda: next(clock),
    )
    assert settled.pending == "WRITE_TIMEOUT" and len(sent) == 1
    assert client.notes == [tr.NO_TIME_LEFT]


def test_no_read_once_the_action_deadline_has_passed():
    from modules.autocount.write_back.client import WriteTransportError

    reads: List[int] = []

    def send():
        raise WriteTransportError("WRITE_TIMEOUT")

    def read():
        reads.append(1)
        return {}

    client = _NoteClient()
    settled = tr.send_settled(client, "PUT", "/x", send=send, read=read,
                              unchanged=lambda after: True, in_time=lambda: False)
    assert settled.pending == "WRITE_TIMEOUT" and reads == [] and client.notes == [tr.NO_TIME_LEFT]


# ---- review round 1: a late first save, the split's decisions ------------------------------------------------

def _late_first_save(vendor):
    """The first PUT times out WITHOUT being applied yet; AutoCount saves it while the retry is in flight, and
    the retry is then refused (500) - the case where the unchanged read could not see the save coming."""
    import httpx

    real = vendor._handle
    held: List[Any] = []

    def handle(request):
        if request.method == "PUT" and not held:
            held.append(request.content)
            raise httpx.ReadTimeout("held")
        if request.method == "PUT" and len(held) == 1:
            held.append(b"")
            first = httpx.Request("PUT", request.url, content=held[0], headers=request.headers)
            real(first)  # the first save lands now
            return httpx.Response(500, text="row not found")
        return real(request)

    vendor.transport = httpx.MockTransport(handle)


def test_primitive_retry_refused_after_a_late_first_save_is_read_and_done(h):
    keys = _po(h)
    _late_first_save(h.vendor)
    res = h.edit("PO", 7001, {}, [{"DtlKey": keys[0], "Qty": 12}])
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert _qty(h, keys[0]) == 12
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.SAVED_AFTER_TIMEOUT]


def test_relocate_retry_refused_after_a_late_first_save_is_read_and_done(oh, world):
    _late_first_save(oh.vendor)
    res = _relocate(oh, world)
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert _checks(oh, res.action_id) == [tr.RETRY_AFTER_TIMEOUT, tr.SAVED_AFTER_TIMEOUT]


def _split(oh, world):
    return oh.run("split_link", dict(po_doc_key=7001, po_dtl_key=world.p_free, so_doc_key=7002,
                                     so_dtl_key=world.so_a, qty=2))


def _op_checks(oh) -> List[str]:
    oh.db.expire_all()
    rows = oh.db.query(AcApiCallLog).order_by(AcApiCallLog.created_at).all()
    return [r.error_code for r in rows if r.outcome == "timeout_check"]


def test_split_restore_saved_after_a_timeout_writes_its_decision(oh, world):
    oh.vendor.apply_then_timeout_next("PUT", EDIT_PO, after=1)
    res = _split(oh, world)
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert _op_checks(oh) == [tr.SAVED_AFTER_TIMEOUT]


def test_split_restore_timing_out_twice_says_check_in_autocount(oh, world):
    oh.vendor.timeout_next("PUT", EDIT_PO, after=1)
    oh.vendor.timeout_next("PUT", EDIT_PO, after=1)
    res = _split(oh, world)
    assert res.outcome != "done" or res.error_code is not None, (res.outcome, res.error_code)
    assert tr.CHECK_IN_AUTOCOUNT in res.message, res.message
    assert _op_checks(oh) == [tr.RETRY_AFTER_TIMEOUT, tr.TIMEOUT_AGAIN]


def test_split_first_put_saved_after_a_timeout_is_judged_on_its_own(oh, world):
    oh.vendor.apply_then_timeout_next("PUT", EDIT_PO)  # PUT 1 (adds a row) lands, its answer is lost
    oh.vendor.fail_next("PUT", EDIT_PO, 500, "kaput")  # the restore PUT then fails: the split is not clean
    res = _split(oh, world)
    assert len(_puts(oh)) == 2  # PUT 1 saved, so not resent
    assert _op_checks(oh)[0] == tr.SAVED_AFTER_TIMEOUT  # PUT 1 itself saved in full
    assert tr.PARTLY_SAVED not in _op_checks(oh)


def test_split_first_put_unsaved_is_resent_and_adds_exactly_one_linked_row(oh, world):
    """The Link PO case: PUT 1 adds a DtlKey 0 row, times out before AutoCount saved it, and is resent."""
    oh.vendor.timeout_next("PUT", EDIT_PO)  # PUT 1 never applies
    res = _split(oh, world)
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(oh)) == 3  # PUT 1 twice, then the restore PUT
    linked = [r for r in oh.vendor.rows("PO", 7001)
              if r["FromSODtlKey"] == world.so_a and r["DtlKey"] != world.p_linked]
    assert len(linked) == 1
    assert _op_checks(oh) == [tr.RETRY_AFTER_TIMEOUT]


def test_delete_line_unsaved_is_retried_once_then_done(h):
    keys = _po(h)
    h.flag("PO", "delete_line", True)
    h.vendor.timeout_next("PUT", EDIT_PO)
    res = h.service().delete_line(**h.args("PO", doc_key=7001, dtl_key=keys[1]))
    assert res.outcome == "done", (res.outcome, res.error_code)
    assert len(_puts(h)) == 2 and len(h.vendor.rows("PO", 7001)) == 1
    assert _checks(h, res.action_id) == [tr.RETRY_AFTER_TIMEOUT]


def test_split_restore_saved_after_a_timeout_with_shipping_po_changed_is_check_in_autocount(oh, world):
    def flip_shipping_po(body):
        body["ShippingPO"] = "T"
        return body

    oh.vendor.apply_then_timeout_next("PUT", EDIT_PO, after=1, transform=flip_shipping_po)
    res = _split(oh, world)
    assert res.error_code == "SHIPPING_PO_CHANGED", (res.outcome, res.error_code)
    assert tr.CHECK_IN_AUTOCOUNT in res.message
    assert _op_checks(oh) == [tr.PARTLY_SAVED]
