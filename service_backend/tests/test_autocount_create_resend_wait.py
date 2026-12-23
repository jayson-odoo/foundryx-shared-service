"""SS-CREATE-WAIT-BEFORE-RESEND: a create AutoCount may still be saving is never posted a second time.

A create times out, nothing is visible yet, the same key is sent again: the answer is
``pending_verification`` and nothing is posted until the first save had time to finish
(``LOOKUP_SETTLE_SECONDS``, the wait edits already keep). Every door that posts a create is covered:
quotation, sales order, purchase order, till order and project registration.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

from app.main import app  # noqa: F401
from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcWriteOperation
from modules.autocount.routers.write_v1 import get_till_order_service
from modules.autocount.write_back import operations as ops_mod
from modules.autocount.write_back.primitives import PrimitiveResult
from modules.autocount.write_back.till_orders import TillOrderService
from tests.autocount_create_age import age_creates
from tests.test_autocount_project_registration import PREFIX as REG_URL
from tests.test_autocount_project_registration import PROJ, Rig, switch_on  # noqa: F401
from tests.test_autocount_project_registration import create_body as reg_body
from tests.test_autocount_till_orders import EW
from tests.test_autocount_till_orders import URL as TILL_URL
from tests.test_autocount_till_orders import body as till_body
from tests.test_autocount_write_back_gateway_qtso import PREFIX, Gw, create_body
from tests.test_autocount_write_back_operations import OpHarness, db, h  # noqa: F401
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401

WAIT = "AutoCount is still being checked. Press again in a few minutes."
SETTLE = ops_mod.LOOKUP_SETTLE_SECONDS
SECRET = "MADE-UP-CUSTOMER-77"


@pytest.fixture
def gw(h, db):
    h.vendor.stamp_created = True
    h.delete_on()
    return Gw(h, db)


@pytest.fixture
def reg(h, db, switch_on):  # noqa: F811
    yield Rig(h, db)
    app.dependency_overrides.clear()


class Door:
    """One way in for a create: how to press it, and what AutoCount got."""

    def __init__(self, client, h, gw, kind, slug, noun):
        self.client, self.h, self.gw, self.kind, self.slug, self.noun = client, h, gw, kind, slug, noun

    def press(self, **over):
        if self.slug == "till-orders":
            return self.client.post(TILL_URL, json=till_body(), headers=self.gw.hdr(idem=""))
        return self.client.post(f"{PREFIX}/documents/{self.slug}", json=create_body(self.kind, **over),
                                headers=self.gw.hdr("wait-1"))

    def posts(self):
        return [c for c in self.h.vendor.writes() if c.method == "POST"]

    def docs(self):
        return self.h.vendor.docs[self.kind]

    def land_late(self):
        """The first save, which AutoCount was still busy with, commits now."""
        self.h.vendor._create(self.kind, self.posts()[0].body)


DOORS = {
    "quotation": ("QT", "quotations", "NewQuotation"),
    "sales_order": ("SO", "sales-orders", "NewSalesOrder"),
    "purchase_order": ("PO", "purchase-orders", "NewPurchaseOrder"),
    "till_order": ("SO", "till-orders", "NewSalesOrder"),
}


@pytest.fixture(params=list(DOORS))
def door(request, client, h, gw):
    return Door(client, h, gw, *DOORS[request.param])


# ---- (a) at once: wait, never a second post ------------------------------------------------------

def test_a_resend_at_once_waits_and_the_late_document_is_then_found(door):
    door.h.vendor.timeout_next("POST", door.noun)
    assert door.press().json()["outcome"] == "pending_verification"
    assert len(door.posts()) == 1 and door.docs() == []

    for _ in range(3):  # pressed again and again while AutoCount is still saving
        r = door.press()
        assert r.status_code == 202 and r.json()["outcome"] == "pending_verification", r.text
        assert r.json()["message"] == WAIT
        assert len(door.posts()) == 1

    door.land_late()
    r = door.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert r.json()["docNo"] == door.docs()[0]["DocNo"]
    assert len(door.posts()) == 1 and len(door.docs()) == 1


# ---- (b) after the wait: released, exactly one fresh post ----------------------------------------

def test_after_the_wait_with_still_nothing_exactly_one_fresh_post_is_made(door, db):
    door.h.vendor.timeout_next("POST", door.noun)
    door.press()
    assert door.press().json()["message"] == WAIT
    age_creates(db)
    r = door.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert len(door.posts()) == 2 and len(door.docs()) == 1
    door.press()
    assert len(door.posts()) == 2  # locked now


@pytest.mark.parametrize("age,posts", [(SETTLE - 30, 1), (SETTLE + 1, 2)], ids=["just_before", "just_after"])
def test_the_wait_ends_at_the_same_age_as_for_an_edit(client, h, gw, db, age, posts):
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.timeout_next("POST", d.noun)
    d.press()
    age_creates(db, age)
    d.press()
    assert len(d.posts()) == posts


def test_waiting_does_not_start_the_clock_again(client, h, gw, db):
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.timeout_next("POST", d.noun)
    d.press()
    start = db.query(AcWriteOperation).one().snapshot_json["start"]
    d.press()
    db.expire_all()
    [op] = db.query(AcWriteOperation).all()
    assert op.snapshot_json["start"] == start and op.idempotency_key == "wait-1"


# ---- which outcomes wait -------------------------------------------------------------------------

def test_a_bare_failure_page_may_still_land_so_it_waits(client, h, gw):
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.fail_next("POST", d.noun, 502, "bad gateway")
    d.press()
    r = d.press()
    assert r.status_code == 202 and r.json()["message"] == WAIT, r.text
    assert len(d.posts()) == 1


def test_autocounts_own_sql_timeout_text_may_still_land_so_it_waits(client, h, gw):
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.refuse_json_next("POST", d.noun, "Timeout expired.")
    d.press()
    assert d.press().json()["message"] == WAIT
    assert len(d.posts()) == 1


def test_a_refusal_with_a_reason_is_over_so_a_corrected_press_does_not_wait(client, h, gw):
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.refuse_json_next("POST", d.noun, "Sales agent is not valid.")
    d.press()
    r = d.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert len(d.posts()) == 2 and len(d.docs()) == 1


def test_a_till_cancel_inside_the_wait_does_not_say_there_is_no_order(client, h, gw):
    """The save may still land: "not found" now would leave a sales order nobody cancels."""
    d = Door(client, h, gw, *DOORS["till_order"])
    h.vendor.timeout_next("POST", d.noun)
    d.press()

    def cancel():
        return client.post(f"{TILL_URL}/{EW}/cancel", json={"companyCode": "SRT", "reason": "x"}, headers=gw.hdr(idem=""))

    assert cancel().json()["result"] == "unknown"
    d.land_late()
    assert cancel().json()["result"] == "cancelled"
    assert len(d.posts()) == 1 and d.docs()[0]["Cancelled"] == "T"


# ---- (d) two resends together --------------------------------------------------------------------

def _racing(h, session_factory, seen):
    """A second request with the same key, on its own database session, started inside the first one's look-up."""
    other = session_factory()
    try:
        ops = ops_mod.OperationService(other, **h.factories())
        seen.append(ops.run_primitive(
            tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, key_id="key-1", idempotency_key="race",
            name="create_doc", kind="SO", doc_key=None, params={"header": {}, "lines": []},
            call=lambda: _count(h)))
    finally:
        other.close()


def _count(h):
    h.race_posts += 1
    return PrimitiveResult(None, "done", None, "", doc_key=900 + h.race_posts, doc_no=f"SO-{h.race_posts}")


@pytest.mark.parametrize("aged", [False, True], ids=["inside_the_wait", "after_the_wait"])
def test_two_resends_at_the_same_moment_post_at_most_once(h, db, session_factory, monkeypatch, aged):
    h.race_posts = 0
    seen = []

    def press(call):
        return h.ops().run_primitive(
            tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, key_id="key-1", idempotency_key="race",
            name="create_doc", kind="SO", doc_key=None, params={"header": {}, "lines": []}, call=call)

    assert press(lambda: PrimitiveResult(None, "pending_verification", "WRITE_TIMEOUT"))["outcome"] == "pending_verification"
    if aged:
        age_creates(db)
    state = {"nested": False}

    def look(self, *a, **k):
        if not state["nested"]:
            state["nested"] = True
            _racing(h, session_factory, seen)
        return None

    monkeypatch.setattr(ops_mod.OperationService, "find_created_doc", look)
    mine = press(lambda: _count(h))
    assert h.race_posts == (1 if aged else 0)
    want = "done" if aged else "pending_verification"
    assert [mine["outcome"], seen[0]["outcome"]] == [want, want]
    if aged:
        assert mine["docNo"] == seen[0]["docNo"] == "SO-1"


# ---- project registration: its own resend code, the same wait ------------------------------------

def _reg_press(client, reg):
    return client.post(REG_URL, json=reg_body(), headers=reg.hdr())


def _reg_timed_out(client, reg):
    reg.vendor.next("POST", "NewProjectReg", "timeout")
    r = _reg_press(client, reg)
    assert r.status_code == 202 and r.json()["outcome"] == "pending_verification", r.text


def test_registration_resend_at_once_waits_and_the_late_record_is_then_found(client, reg, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    for _ in range(3):
        r = _reg_press(client, reg)
        assert r.status_code == 202 and r.json()["message"] == WAIT, r.text
        assert len(reg.vendor.writes()) == 1
    reg.vendor.store[PROJ] = reg.vendor._stored(reg.vendor.writes()[0]["body"], None)
    r = _reg_press(client, reg)
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert len(reg.vendor.writes()) == 1


def test_registration_wait_is_counted_from_the_first_send_however_often_it_is_pressed(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    age_creates(db, SETTLE - 30)
    assert _reg_press(client, reg).json()["message"] == WAIT
    db.expire_all()
    start = datetime.fromisoformat(db.query(AcWriteOperation).one().snapshot_json["start"])
    assert datetime.now(timezone.utc) - start >= timedelta(seconds=SETTLE - 31)
    age_creates(db)
    r = _reg_press(client, reg)
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert len(reg.vendor.writes()) == 2


def test_registration_sent_again_and_timed_out_again_waits_from_the_new_send(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    age_creates(db)
    _reg_timed_out(client, reg)  # the fresh send may land late too
    assert _reg_press(client, reg).json()["message"] == WAIT
    assert len(reg.vendor.writes()) == 2


def test_registration_send_time_is_stored_before_the_post_so_a_dead_run_still_waits(
        client, reg, db, session_factory, monkeypatch):
    from modules.autocount.write_back import timeout_readback

    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    age_creates(db)
    stored, real = [], timeout_readback.send_settled

    def spy(*args, **kwargs):  # what another process would read if this one died during the post
        other = session_factory()
        try:
            stored.append(datetime.fromisoformat(other.query(AcWriteOperation).one().snapshot_json["start"]))
        finally:
            other.close()
        return real(*args, **kwargs)

    monkeypatch.setattr(timeout_readback, "send_settled", spy)
    _reg_press(client, reg)
    assert len(stored) == 1 and ops_mod.create_may_still_land(stored[0])


def test_registration_wait_survives_a_press_refused_before_anything_was_sent(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    company, connection = reg.h.company, reg.h.company.write_connection_id
    company.write_connection_id = None
    db.commit()
    assert _reg_press(client, reg).json()["errorCode"] == "WRITE_DISABLED"
    company.write_connection_id = connection
    db.commit()
    assert _reg_press(client, reg).json()["message"] == WAIT
    assert len(reg.vendor.writes()) == 1
    age_creates(db)
    assert _reg_press(client, reg).json()["outcome"] == "done"
    assert len(reg.vendor.writes()) == 2


def test_registration_wait_survives_another_key_holding_the_same_number(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    mine = db.query(AcWriteOperation).one()
    other = AcWriteOperation(
        tenant_id=mine.tenant_id, company_id=mine.company_id, key_id="other-key", idempotency_key="other",
        request_hash="x", op=mine.op.replace("create_doc", "edit_doc"), doc_type=mine.doc_type,
        doc_key=mine.doc_key, status="in_progress", snapshot_json={})
    db.add(other)
    db.commit()
    assert _reg_press(client, reg).json()["errorCode"] == "DOC_BUSY"
    db.expire_all()
    other.status = "refused"
    db.commit()
    assert _reg_press(client, reg).json()["message"] == WAIT
    assert len(reg.vendor.writes()) == 1


def test_registration_press_that_sends_nothing_does_not_hold_the_number_longer(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    op = db.query(AcWriteOperation).one()
    held_since = op.updated_at = datetime.now(timezone.utc) - timedelta(seconds=300)
    op.snapshot_json = dict(op.snapshot_json, end=held_since.isoformat())
    db.commit()
    assert _reg_press(client, reg).json()["message"] == WAIT
    db.expire_all()
    assert db.query(AcWriteOperation).one().updated_at == held_since


# ---- a send that is not over although the last answer says so ------------------------------------

def test_a_refused_retry_does_not_end_the_wait_of_the_send_before_it(client, h, gw, db):
    """The first send timed out, its retry in the same call was refused: the first may still land."""
    d = Door(client, h, gw, *DOORS["purchase_order"])
    numbered = dict(create_body("PO")["header"], docNo="PO-WAIT-1")
    h.vendor.timeout_next("POST", d.noun)
    h.vendor.refuse_json_next("POST", d.noun, "Record is locked by another user.")
    first = d.press(header=numbered).json()
    assert len(d.posts()) == 2 and first["errorCode"] == "VENDOR_REFUSED"  # the reason is still told
    r = d.press(header=numbered)
    assert r.status_code == 202 and r.json()["message"] == WAIT, r.text
    assert r.json()["errorCode"] == "WRITE_TIMEOUT"
    assert len(d.posts()) == 2
    age_creates(db)
    assert d.press(header=numbered).json()["outcome"] == "done"
    assert len(d.posts()) == 3 and len(d.docs()) == 1


def test_till_order_refused_retry_stays_unknown_for_cancel_and_a_corrected_body(client, h, gw, monkeypatch):
    """A numbered till order: sent, timed out, sent again and refused before saving. The first may still land."""
    from modules.autocount.write_back import primitives as prims_mod

    monkeypatch.setattr(prims_mod, "vendor_class_of", lambda body: "ViolateCreditLimitNotAllowToSaveException")
    d = Door(client, h, gw, *DOORS["till_order"])
    order = till_body()
    order["header"]["docNo"] = "SO-WAIT-1"

    def press(b):
        return client.post(TILL_URL, json=b, headers=gw.hdr(idem="")).json()

    def cancel():
        return client.post(f"{TILL_URL}/{EW}/cancel", json={"companyCode": "SRT", "reason": "x"},
                           headers=gw.hdr(idem="")).json()

    h.vendor.timeout_next("POST", d.noun)
    h.vendor.refuse_json_next("POST", d.noun, "Credit limit exceeded.")
    assert press(order)["result"] == "unknown" and len(d.posts()) == 2
    assert cancel()["result"] == "unknown"
    corrected = till_body()
    corrected["header"]["docNo"] = "SO-WAIT-1"
    corrected["lines"][0]["qty"] = 1
    assert press(corrected)["result"] == "unknown"
    assert len(d.posts()) == 2
    d.land_late()
    assert press(corrected)["result"] == "recovered"
    assert cancel()["result"] == "cancelled"
    assert len(d.posts()) == 2 and len(d.docs()) == 1


def test_registration_refused_retry_does_not_end_the_wait_of_the_send_before_it(client, reg, db):
    reg.vendor.next("POST", "NewProjectReg", "timeout")
    reg.vendor.next("POST", "NewProjectReg", "refuse", text="Record is locked by another user.")
    first = _reg_press(client, reg)
    assert first.json()["outcome"] == "refused" and len(reg.vendor.writes()) == 2, first.text
    r = _reg_press(client, reg)
    assert r.status_code == 202 and r.json()["message"] == WAIT, r.text
    assert len(reg.vendor.writes()) == 2
    age_creates(db)
    assert _reg_press(client, reg).json()["outcome"] == "done"
    assert len(reg.vendor.writes()) == 3


def test_registration_autocounts_own_timeout_text_may_still_land_so_it_waits(client, reg):
    reg.vendor.next("POST", "NewProjectReg", "refuse", text="Timeout expired.", type="System.Data.SqlClient.SqlException")
    first = _reg_press(client, reg)
    assert first.status_code == 202 and first.json()["errorCode"] == "WRITE_TIMEOUT", first.text
    assert _reg_press(client, reg).json()["message"] == WAIT
    assert len(reg.vendor.writes()) == 1


def test_registration_refused_with_a_reason_does_not_wait(client, reg):
    reg.vendor.next("POST", "NewProjectReg", "refuse")
    assert _reg_press(client, reg).json()["outcome"] == "refused"
    assert _reg_press(client, reg).json()["outcome"] == "done"
    assert len(reg.vendor.writes()) == 2


def test_a_call_that_ran_long_still_waits_after_its_last_send(client, h, gw, db):
    """Queued and sent again, one call can last longer than the wait: its last send gets time to land too."""
    d = Door(client, h, gw, *DOORS["sales_order"])
    h.vendor.timeout_next("POST", d.noun)
    d.press()
    age_creates(db, SETTLE + 5, ended=5)
    assert d.press().json()["message"] == WAIT
    age_creates(db, SETTLE + 5, ended=61)
    assert d.press().json()["outcome"] == "done"
    assert len(d.posts()) == 2


def test_registration_call_that_ran_long_still_waits_after_its_last_send(client, reg, db, monkeypatch):
    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    age_creates(db, SETTLE + 5, ended=5)
    assert _reg_press(client, reg).json()["message"] == WAIT
    age_creates(db, SETTLE + 5, ended=61)
    assert _reg_press(client, reg).json()["outcome"] == "done"


def test_registration_press_that_read_an_older_state_does_not_send_again(
        client, reg, db, session_factory, monkeypatch):
    """The wait is over for two presses at once: the slower one finds the other's new send, not its own old view."""
    from modules.autocount.write_back.repository import OperationRepository

    monkeypatch.setattr("app.config.settings.autocount_write_timeout_retries", 0)
    _reg_timed_out(client, reg)
    age_creates(db)
    real, state = OperationRepository.claim_pending, {"nested": False}

    def claim(self, *args, **kwargs):
        if not state["nested"]:
            state["nested"] = True
            _reg_timed_out(client, reg)  # the other press runs from start to end here
        return real(self, *args, **kwargs)

    monkeypatch.setattr(OperationRepository, "claim_pending", claim)
    assert _reg_press(client, reg).json()["message"] == WAIT
    db.expire_all()
    op = db.query(AcWriteOperation).one()
    assert op.updated_at >= datetime.fromisoformat(op.snapshot_json["end"])
    assert len(reg.vendor.writes()) == 2


# ---- the worker died during the create -----------------------------------------------------------

def _dies(d, db, age):
    """The create was sent and its worker died before it stored an answer, ``age`` seconds ago."""
    # one session for the whole till request, as in production (the rig gives the ledger its own)
    app.dependency_overrides[get_till_order_service] = lambda: TillOrderService(db, d.h.ops(), d.h.service())
    d.h.vendor.timeout_next("POST", d.noun)
    d.press()
    db.expire_all()
    op = db.query(AcWriteOperation).one()
    at = datetime.now(timezone.utc) - timedelta(seconds=age)
    info = dict(op.snapshot_json, start=at.isoformat())
    for later in ("end", "vendorClass", ops_mod.EARLIER_SEND_OPEN):  # written only when the call ends
        info.pop(later)
    op.status, op.error_code, op.result_json, op.snapshot_json = "in_progress", None, None, info
    op.created_at = op.updated_at = at
    db.commit()


DEAD = ops_mod.BUSY_WINDOW_SECONDS + 5


def test_a_create_whose_worker_died_is_found_when_it_landed(door, db):
    _dies(door, db, DEAD)
    door.land_late()
    r = door.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert r.json()["docNo"] == door.docs()[0]["DocNo"]
    assert len(door.posts()) == 1 and len(door.docs()) == 1


def test_a_create_whose_worker_died_is_sent_once_when_nothing_is_there(door, db):
    _dies(door, db, DEAD)
    r = door.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    door.press()
    assert len(door.posts()) == 2 and len(door.docs()) == 1


@pytest.mark.parametrize("name", ["quotation", "sales_order", "purchase_order"])
def test_a_create_whose_worker_died_never_takes_a_document_made_hours_later(client, h, gw, db, name):
    """Same customer, same lines, but made long after that save could have landed: somebody else's."""
    d = Door(client, h, gw, *DOORS[name])
    _dies(d, db, 3 * 3600)
    d.land_late()  # stamped now, three hours after the dead create
    theirs = d.docs()[0]["DocNo"]
    r = d.press()
    assert r.status_code == 200 and r.json()["outcome"] == "done", r.text
    assert r.json()["docNo"] != theirs
    assert len(d.posts()) == 2 and len(d.docs()) == 2


def test_a_create_that_is_still_running_is_left_alone(door, db):
    _dies(door, db, ops_mod.BUSY_WINDOW_SECONDS - 30)
    r = door.press()
    assert r.json()["errorCode"] == "OPERATION_IN_PROGRESS", r.text
    assert len(door.posts()) == 1
    db.expire_all()
    assert db.query(AcWriteOperation).one().status == "in_progress"


def test_a_create_whose_worker_died_is_unknown_while_autocount_cannot_be_read(client, h, gw, db):
    """No answer was ever stored: "still running" would be wrong now."""
    d = Door(client, h, gw, *DOORS["quotation"])
    _dies(d, db, DEAD)
    h.vendor.fail_reads_next("quotationbyLastModified", 5)
    r = d.press()
    assert r.status_code == 202 and r.json()["outcome"] == "pending_verification", r.text
    assert len(d.posts()) == 1


# ---- (g) nothing private in the answer or the log ------------------------------------------------

def test_the_wait_names_no_customer_key_or_host(client, h, gw, caplog):
    d = Door(client, h, gw, *DOORS["sales_order"])
    over = create_body("SO")
    over["header"]["debtorCode"] = SECRET
    h.vendor.timeout_next("POST", d.noun)
    with caplog.at_level(logging.DEBUG, logger="foundryx.autocount"):
        d.press(header=over["header"])
        r = d.press(header=over["header"])
    assert r.json()["message"] == WAIT
    text = r.text + "\n".join(rec.getMessage() for rec in caplog.records if rec.name.startswith("foundryx"))
    assert "waits" in text, "the wait is not logged"
    for private in (SECRET, "wait-1", gw.plain, "example.test", h.company.name):
        assert private not in text, private
