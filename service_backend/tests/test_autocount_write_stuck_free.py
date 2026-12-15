"""Lane SS-WRITE-STUCK-FREE (incident INC-LINK-SLOW-1215): a dead write run never holds a PO row.

Prod case: the run of a link died after its first PO GET (no error, so ``_guarded`` never ran). Its
``ac_write_operation`` row stayed ``in_progress`` with no snapshot and held the PO (the one-in-progress
unique index) for the whole busy window (600 s); a new press then parked it ``pending_verification`` for
ever, and ``row_needs_attention`` refused unlink / relink of that PO row.

One rule, in the shared repository, for every claim path:
- a row operation (every op whose first write is gated by the conditional snapshot store) with no snapshot,
  no step and no write action is NEVER-APPLIED;
- a never-applied ``pending_verification`` row, or ``in_progress`` row older than ``DEAD_CLAIM_SECONDS``
  (240 s), is dead: settled ``recovered`` / ``OPERATION_NOT_APPLIED`` (the claim path, and the beat sweep);
- ``row_needs_attention`` and the busy checks ignore never-applied rows;
- busy answers (``OPERATION_IN_PROGRESS`` / ``DOC_BUSY``) carry ``retryAfterSeconds``;
- ``_ss_ties`` reads only the batch / detail parts of past results, once per batch.
Fake vendor only; no AutoCount book is touched.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.models import DEFAULT_TENANT_ID
from modules.autocount.models import AcWriteAction, AcWriteOperation
from tests.test_autocount_write_back_operations import (  # noqa: F401
    KEY_ID,
    OpHarness,
    World,
    db,
    h,
    w,
)
from tests.test_autocount_write_back_stranded_ops import _kill_before_snapshot
from tests.write_back_host_pin import pin_test_write_host  # noqa: F401


def _dead_s() -> int:
    from modules.autocount.write_back.repository import DEAD_CLAIM_SECONDS

    return DEAD_CLAIM_SECONDS


def _age(h, row, seconds):
    old = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    row.created_at = old
    row.updated_at = old
    h.db.commit()


def _op_row(h, *, op="link_row", status="in_progress", snapshot=None, steps=None, age=0, dtl_key=None,
            key=None, doc_key=7001, doc_type="PO", result=None) -> AcWriteOperation:
    when = datetime.now(timezone.utc) - timedelta(seconds=age)
    row = AcWriteOperation(
        tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, key_id=KEY_ID,
        idempotency_key=key or f"seed-{time.monotonic_ns()}", request_hash="x", op=op, doc_type=doc_type,
        doc_key=doc_key, dtl_key=dtl_key, status=status, snapshot_json=snapshot, steps_json=steps,
        result_json=result, created_at=when, updated_at=when,
    )
    h.db.add(row)
    h.db.commit()
    return row


def _fresh(h, row_id) -> AcWriteOperation:
    h.db.expire_all()
    return h.db.get(AcWriteOperation, row_id)


# ---- 1. claim path: a never-applied row older than 240 s is dead --------------------------------------------------

def test_dead_claim_new_press_frees_the_po_after_the_dead_limit_not_600s(h, w, monkeypatch):
    """The prod case: a NEW press (new key) on the PO 2-10 min after a dead run is not DOC_BUSY, and the dead
    row is settled recovered / OPERATION_NOT_APPLIED, never parked pending_verification."""
    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    _age(h, stranded, _dead_s() + 10)  # well inside the old 600 s busy window
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-new")
    assert (res.outcome, res.error_code) == ("done", None)
    old = _fresh(h, stranded.id)
    assert (old.status, old.error_code) == ("recovered", "OPERATION_NOT_APPLIED")


def test_young_never_applied_row_still_holds_the_po(h, w, monkeypatch):
    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    _age(h, stranded, 20)
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-new")
    assert (res.outcome, res.error_code) == ("refused", "DOC_BUSY")
    assert h.vendor.writes() == []
    assert _fresh(h, stranded.id).status == "in_progress"


def test_same_key_resend_after_the_dead_limit_runs_fresh(h, w, monkeypatch):
    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    _age(h, stranded, _dead_s() + 10)
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-dead")
    assert (res.outcome, res.error_code) == ("done", None)
    assert res.operation_id != stranded.id
    assert _fresh(h, stranded.id).status == "recovered"


def test_a_row_with_a_snapshot_is_never_dead_claimed(h, w):
    """A run past its snapshot may have written: only the 600 s window frees it (unchanged)."""
    held = _op_row(h, op="unlink_row", snapshot={"mode": "replace"}, age=_dead_s() + 60, dtl_key=w.p_linked)
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-new")
    assert (res.outcome, res.error_code) == ("refused", "DOC_BUSY")
    assert _fresh(h, held.id).status == "in_progress"


def test_a_primitive_operation_is_never_dead_claimed(h, w):
    """Single-document primitives / creates / project registrations are not snapshot-gated before their
    write: no snapshot proves nothing there, so the dead-run rule never touches them."""
    from modules.autocount.write_back.operations import settle_never_applied_ops

    rows = [_op_row(h, op=op, age=_dead_s() + 60, doc_key=8000 + i)
            for i, op in enumerate(("edit_doc:PO", "add_line:PO", "delete_line:PO", "cancel_doc:PO",
                                    "create_doc:SO", "create_doc:PROJ", "edit_doc:PROJ"))]
    assert settle_never_applied_ops(h.db, system=True) == 0
    assert all(_fresh(h, r.id).status == "in_progress" for r in rows)


def test_a_run_that_lost_its_row_never_writes(h, w):
    """Kill-proof: a run still alive past 240 s (a slow GET) whose row a new press settled stops at its
    conditional snapshot store (repository.store_snapshot) and sends NOTHING to AutoCount."""
    from modules.autocount.write_back.operations import OperationService, settle_never_applied_ops

    real = OperationService._guards

    def slow_guards(self, company, defn, spec, doc):
        row = self._row
        _age(h, row, _dead_s() + 5)  # the run sat past the dead-claim age in its reads
        assert settle_never_applied_ops(h.db, system=True) == 1  # another press / the beat sweep claims it as dead
        return real(self, company, defn, spec, doc)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OperationService, "_guards", slow_guards)
        res = h.run("unlink_row", w.params["unlink_row"], key="idem-slow")
    assert h.vendor.writes() == []
    assert (res.outcome, res.error_code) == ("recovered", "OPERATION_NOT_APPLIED")


# ---- 2. beat sweep ------------------------------------------------------------------------------------------------

def test_beat_sweep_settles_never_applied_ops_only_and_is_idempotent(h, w, caplog):
    from modules.autocount.write_back.operations import settle_never_applied_ops

    dead = _op_row(h, age=_dead_s() + 30, dtl_key=w.p_free)
    parked = _op_row(h, op="link_batch", status="pending_verification", age=5, doc_key=7101)
    parked_err = _op_row(h, op="unlink_row", status="pending_verification", steps=[], age=900, doc_key=7102)
    young = _op_row(h, age=10, doc_key=7103)
    snap = _op_row(h, op="link_doc_batch", status="pending_verification", snapshot={"mode": "doc_batch"},
                   age=900, doc_key=7104)
    stepped = _op_row(h, op="relink_row", status="pending_verification", steps=[{"step": "replace"}],
                      age=900, doc_key=7105)
    acted = _op_row(h, op="split_link", status="pending_verification", age=900, doc_key=7106)
    h.db.add(AcWriteAction(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, action="edit_doc",
                           doc_type="PO", doc_key=7106, outcome="pending_verification", operation_id=acted.id))
    h.db.commit()
    with caplog.at_level(logging.INFO, logger="foundryx.autocount"):
        assert settle_never_applied_ops(h.db, system=True) == 3
    assert any("settled 3" in r.getMessage() for r in caplog.records)
    for row in (dead, parked, parked_err):
        got = _fresh(h, row.id)
        assert (got.status, got.error_code) == ("recovered", "OPERATION_NOT_APPLIED")
        assert (got.result_json or {}).get("errorCode") == "OPERATION_NOT_APPLIED"
    for row, status in ((young, "in_progress"), (snap, "pending_verification"), (stepped, "pending_verification"),
                        (acted, "pending_verification")):
        assert _fresh(h, row.id).status == status
    assert settle_never_applied_ops(h.db, system=True) == 0  # idempotent


def test_beat_schedule_runs_the_settle_sweep():
    from app.workflow_engine import worker

    entry = worker.celery_app.conf.beat_schedule["autocount-settle-never-applied"]
    assert entry["task"] == "autocount.settle_never_applied"
    assert entry["schedule"] <= 60
    assert "autocount.settle_never_applied" in worker.celery_app.tasks


def test_beat_task_calls_the_sweep(monkeypatch):
    from app.workflow_engine import worker
    from modules.autocount.write_back import operations

    seen = []
    monkeypatch.setattr(operations, "settle_never_applied_ops",
                        lambda db, system=False: seen.append(system) or 4)
    assert worker.autocount_settle_never_applied_task() == {"settled": 4}
    assert seen == [True]


def test_settled_parked_op_same_key_resend_runs_fresh(h, w, monkeypatch):
    """After the sweep, the CRM's same-key look-up gets a recovered answer and a fresh run (key released)."""
    from modules.autocount.write_back.operations import settle_never_applied_ops

    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    stranded.status = "pending_verification"
    h.db.commit()
    assert settle_never_applied_ops(h.db, system=True) == 1
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-dead")
    assert (res.outcome, res.error_code) == ("done", None)


# ---- 3. row_needs_attention ignores never-applied ops --------------------------------------------------------------

def test_row_needs_attention_ignores_a_never_applied_parked_link(h, w):
    po = h.vendor.find("PO", 7001)
    row = next(r for r in po["Details"] if r["DtlKey"] == w.p_linked)
    parked = _op_row(h, op="link_row", status="pending_verification", dtl_key=w.p_linked, age=900)
    prims = h.ops().prims
    assert prims.row_needs_attention(h.company, 7001, row) is False
    parked.snapshot_json = {"mode": "replace", "row": row}  # a parked link that got as far as its snapshot
    h.db.commit()
    assert prims.row_needs_attention(h.company, 7001, row) is True


def test_unlink_after_a_never_applied_parked_link_is_not_refused(h, w):
    _op_row(h, op="relink_row", status="pending_verification", dtl_key=w.p_linked, age=30)
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-new")
    assert (res.outcome, res.error_code) == ("done", None)


# ---- 4. busy answers carry retryAfterSeconds ----------------------------------------------------------------------

def test_in_progress_answer_carries_retry_after(h, w, monkeypatch):
    from modules.autocount.routers.write_v1 import operation_answer

    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    _age(h, stranded, 20)
    res = h.run("unlink_row", w.params["unlink_row"], key="idem-dead")
    assert (res.outcome, res.error_code) == ("refused", "OPERATION_IN_PROGRESS")
    # the dead-claim frees it in ~100 s; the hint is capped so a live run's answer is polled soon
    assert 1 <= res.retry_after_seconds <= 30
    assert operation_answer(res, 7001)["retryAfterSeconds"] == res.retry_after_seconds


def test_gateway_busy_answers_always_carry_retry_after():
    from modules.autocount.routers.write_v1 import _respond

    for code in ("OPERATION_IN_PROGRESS", "DOC_BUSY"):
        status, body = _respond({"outcome": "refused", "errorCode": code, "message": "", "warnings": []})
        assert status == 409
        assert isinstance(body["retryAfterSeconds"], int) and body["retryAfterSeconds"] >= 1
    _s, body = _respond({"outcome": "refused", "errorCode": "DOC_STALE", "message": "", "warnings": []})
    assert "retryAfterSeconds" not in body


def test_project_registration_busy_answer_carries_retry_after():
    from modules.autocount.routers.project_registrations_v1 import _respond
    from modules.autocount.write_back.project_registration import RegResult

    status, body = _respond(RegResult("refused", "OPERATION_IN_PROGRESS", "busy"))
    assert status == 409 and body["retryAfterSeconds"] >= 1


def test_primitive_replay_in_progress_carries_retry_after(h, w):
    from modules.autocount.write_back.primitives import PrimitiveResult

    held = _op_row(h, op="edit_doc:PO", age=5, key="idem-prim", doc_key=7001)
    held.request_hash = "h"
    h.db.commit()
    svc = h.ops()
    import hashlib
    import json

    params = {"x": 1}
    held.request_hash = hashlib.sha256(json.dumps({"op": "edit_doc:PO", "docKey": 7001, "params": params},
                                                  sort_keys=True, default=str).encode()).hexdigest()
    h.db.commit()
    answer = svc.run_primitive(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, key_id=KEY_ID,
                               idempotency_key="idem-prim", name="edit_doc", kind="PO", doc_key=7001,
                               params=params, call=lambda: PrimitiveResult(None, "done"))
    assert answer["errorCode"] == "OPERATION_IN_PROGRESS"
    assert 1 <= answer["retryAfterSeconds"] <= 30


# ---- 5. _ss_ties stays light ---------------------------------------------------------------------------------------

def _seed_done_batches(h, w, n, doc_bytes):
    big = {"DocKey": 7001, "DocNo": "PO-7001", "Details": [{"DtlKey": i, "Description": "x" * 200}
                                                          for i in range(doc_bytes // 200)]}
    for i in range(n):
        _op_row(h, op="link_batch", status="done", doc_key=7001, dtl_key=w.p_free, snapshot={"mode": "batch",
                "row": big}, result={"outcome": "done", "document": big,
                                     "batch": {"links": [{"soDtlKey": w.so_a, "poDtlKey": 900000 + i}]}})


def _capture(h):
    statements = []

    def before(conn, cursor, statement, params, context, executemany):
        statements.append(statement)

    engine = h.db.get_bind()
    event.listen(engine, "before_cursor_execute", before)
    return statements, lambda: event.remove(engine, "before_cursor_execute", before)


def test_ss_ties_never_loads_stored_documents(h, w):
    _seed_done_batches(h, w, 40, 50_000)
    svc = h.ops()
    po = h.vendor.find("PO", 7001)
    statements, stop = _capture(h)
    try:
        started = time.perf_counter()
        ties = svc._ss_ties(h.company, 7001, None)
        took = time.perf_counter() - started
    finally:
        stop()
    assert len(ties) == 40
    op_reads = [s for s in statements if "ac_write_operation" in s]
    assert len(op_reads) == 1
    selected = op_reads[0].split("FROM")[0]
    assert "snapshot_json" not in selected
    # only parts of the stored answer (a JSON extract), never the whole column with its stored PO document
    assert "result_json" not in re.sub(r"JSON_EXTRACT\([^,]*result_json|result_json\s*->", "", selected)
    print(f"_ss_ties over 40 done batches with ~50 KB documents: {took * 1000:.1f} ms")
    assert svc._ss_ties(h.company, 7001, po) == []  # none of the seeded new rows stands on the PO


def test_link_batch_reads_the_ss_ties_once(h, w, monkeypatch):
    from modules.autocount.write_back.repository import OperationRepository

    calls = []
    real = OperationRepository.link_ties_on_doc

    def counted(self, *a, **kw):
        calls.append(1)
        return real(self, *a, **kw)

    monkeypatch.setattr(OperationRepository, "link_ties_on_doc", counted)
    res = h.run("link_batch", dict(doc_key=7001, dtl_key=w.p_free, links=[
        dict(so_doc_key=7002, so_dtl_key=w.so_a, qty=1), dict(so_doc_key=7002, so_dtl_key=w.so_b, qty=1)]))
    assert res.outcome in ("done", "refused")
    assert len(calls) <= 1


# ---- the rule's op list cannot drift --------------------------------------------------------------------------------

def test_snapshot_gated_ops_match_every_row_operation():
    from modules.autocount.write_back import operations
    from modules.autocount.write_back.repository import SNAPSHOT_GATED_OPS

    assert set(SNAPSHOT_GATED_OPS) == set(operations.OPS) | set(operations._COMPOSITE_OPS)


# ---- coverage: every op kind of the incident report's section 4 --------------------------------------------------

@pytest.mark.parametrize("op", ["link_row", "unlink_row", "relink_row", "po_move_row", "split_link", "link_batch",
                                "link_doc_batch", "spo_link_row", "spo_unlink_row", "spo_relink_row",
                                "spo_move_row"])
def test_every_row_op_kind_is_dead_claimed_on_its_document(h, w, op):
    """The claim path's rule (``settle_never_applied_ops`` scoped to the document a new press targets) frees a
    dead never-applied row of every row-op kind; a young one of the same kind still holds."""
    from modules.autocount.write_back.operations import settle_never_applied_ops

    kind = "SPO" if op.startswith("spo_") else "PO"
    dead = _op_row(h, op=op, doc_type=kind, doc_key=7001, age=_dead_s() + 5)
    young = _op_row(h, op=op, doc_type=kind, doc_key=7999, age=5)
    scope = dict(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, doc_type=kind)
    assert settle_never_applied_ops(h.db, doc_key=7001, **scope) == 1
    assert settle_never_applied_ops(h.db, doc_key=7999, **scope) == 0
    assert _fresh(h, dead.id).status == "recovered"
    assert _fresh(h, young.id).status == "in_progress"


def test_resume_of_a_dead_in_progress_row_is_recovered_not_in_progress(h, w, monkeypatch):
    stranded = _kill_before_snapshot(h, monkeypatch, params=w.params["unlink_row"], key="idem-dead")
    _age(h, stranded, _dead_s() + 5)
    out = h.ops().resume(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, operation_id=stranded.id)
    assert (out.outcome, out.error_code) == ("recovered", "OPERATION_NOT_APPLIED")
    assert h.vendor.writes() == []


def test_standalone_actions_busy_check_settles_a_dead_never_applied_op_first(h, w):
    """The plan 55 standalone flows (service.py ``_check_no_operation``): a dead never-applied operation is
    SETTLED first (so a live run behind it stops at its snapshot store), then no longer holds the PO.
    ``has_in_progress`` itself stays strict: an unsettled row still holds (review)."""
    from modules.autocount.write_back.repository import OperationRepository
    from modules.autocount.write_back.service import WriteBackService

    repo = OperationRepository(h.db)
    since = datetime.now(timezone.utc) - timedelta(seconds=600)
    dead = _op_row(h, op="link_batch", doc_key=7001, age=_dead_s() + 5)
    assert repo.has_in_progress(DEFAULT_TENANT_ID, h.company.id, "PO", 7001, since) is True  # strict

    class _Plan:
        kind, doc_key = ("PO",), 7001

    svc = WriteBackService(h.db, **h.factories())
    svc._settle_dead_operations(DEFAULT_TENANT_ID, h.company.id, _Plan())  # what ``_run`` does first
    svc._check_no_operation(None, DEFAULT_TENANT_ID, h.company.id, _Plan())  # no DOC_BUSY refusal raised
    assert _fresh(h, dead.id).status == "recovered"
    held = _op_row(h, op="link_row", doc_key=7002, age=5)
    _Plan.doc_key = 7002
    svc._settle_dead_operations(DEFAULT_TENANT_ID, h.company.id, _Plan())  # young: not settled
    with pytest.raises(Exception):
        svc._check_no_operation(svc.actions.add(AcWriteAction(
            tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, action="link", doc_type="PO", doc_key=7002,
            outcome="refused")), DEFAULT_TENANT_ID, h.company.id, _Plan())
    assert _fresh(h, held.id).status == "in_progress"


def test_a_request_path_can_never_settle_outside_its_tenant(h):
    from modules.autocount.write_back.operations import settle_never_applied_ops

    with pytest.raises(ValueError):
        settle_never_applied_ops(h.db)
    with pytest.raises(ValueError):
        settle_never_applied_ops(h.db, company_id=h.company.id, doc_type="PO", doc_key=7001)


def test_every_autocount_call_of_a_live_run_is_its_heartbeat(h, w):
    """Kill-proof the other way: a live run that keeps calling AutoCount never ages into the dead-run rule
    (review: reads before the snapshot did not move ``updated_at``)."""
    from modules.autocount.write_back import call_log as cl
    from modules.autocount.write_back.operations import settle_never_applied_ops

    live = _op_row(h, op="link_doc_batch", doc_key=7001, age=_dead_s() + 60)
    log = cl.CallLog(h.db.get_bind(), cl.CallContext(
        tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id, actor="system", operation_id=live.id))
    log.record(base_url="http://x", method="GET", path="/p", started=log.started(), outcome="ok", status=200)
    assert settle_never_applied_ops(h.db, tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id,
                                    doc_type="PO", doc_key=7001) == 0
    assert _fresh(h, live.id).status == "in_progress"
    done = _op_row(h, op="link_row", status="done", doc_key=7300, age=900)
    cl.CallLog(h.db.get_bind(), cl.CallContext(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id,
                                               actor="system", operation_id=done.id)).record(
        base_url="http://x", method="GET", path="/p", started=log.started(), outcome="ok", status=200)
    got = _fresh(h, done.id)
    assert got.status == "done" and got.updated_at < datetime.now(timezone.utc) - timedelta(seconds=800)


def test_a_settled_row_is_never_overwritten_by_its_late_run(h, w):
    """Review: a run settled while still reading that then stops with a refusal (before its snapshot) keeps the
    settled answer, never turns it back into refused / pending."""
    from modules.autocount.write_back.operations import OperationService, _Done, settle_never_applied_ops

    def slow_then_refused(self, company, defn, spec, doc):
        _age(h, self._row, _dead_s() + 5)
        assert settle_never_applied_ops(h.db, system=True) == 1
        raise _Done("refused", "ROW_NOT_FOUND")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(OperationService, "_guards", slow_then_refused)
        res = h.run("unlink_row", w.params["unlink_row"], key="idem-late")
    assert (res.outcome, res.error_code) == ("recovered", "OPERATION_NOT_APPLIED")
    assert h.vendor.writes() == []


def test_a_young_never_applied_parked_op_no_longer_makes_the_po_busy(h, w):
    """``has_recent_pending`` (the operation busy check) ignores a parked op that never wrote."""
    from modules.autocount.write_back.repository import OperationRepository

    since = datetime.now(timezone.utc) - timedelta(seconds=600)
    parked = _op_row(h, op="link_row", status="pending_verification", doc_key=7001, age=30)
    repo = OperationRepository(h.db)
    assert repo.has_recent_pending(DEFAULT_TENANT_ID, h.company.id, "PO", 7001, since) is False
    parked.snapshot_json = {"mode": "replace"}
    h.db.commit()
    assert repo.has_recent_pending(DEFAULT_TENANT_ID, h.company.id, "PO", 7001, since) is True


def test_api_start_sweep_count_is_unchanged_and_the_beat_settles_the_dead_row(h, w):
    """W11: the API-start sweep keeps its contract (flips only past the busy window, returns that count);
    the dead never-applied row is settled by the beat sweep."""
    from modules.autocount.write_back.operations import settle_never_applied_ops, sweep_stranded_operations

    dead = _op_row(h, op="unlink_row", doc_key=7001, age=_dead_s() + 5)
    assert sweep_stranded_operations(h.db) == 0
    assert _fresh(h, dead.id).status == "in_progress"
    assert settle_never_applied_ops(h.db, system=True) == 1
    assert _fresh(h, dead.id).status == "recovered"


def test_dead_limit_covers_the_longest_silent_stretch_of_a_live_run():
    """Review: a live run is silent at most one call long (the wait for the server turn behind a sync page in
    flight, up to its 90 s hold, plus its own 90 s timeout); the dead-run limit keeps a minute of margin over
    that, and stays well under the busy window."""
    import inspect

    from modules.autocount.write_back.client import AutoCountWriteClient
    from modules.autocount.write_back.frame import BUSY_WINDOW_SECONDS
    from modules.autocount.write_back.reader import AutoCountDocReader

    call = max(inspect.signature(c.__init__).parameters["timeout"].default
               for c in (AutoCountWriteClient, AutoCountDocReader))
    assert _dead_s() >= 2 * call + 60
    assert _dead_s() <= BUSY_WINDOW_SECONDS // 2


def test_a_call_start_is_a_heartbeat_too(h, w):
    """The heartbeat fires when the call starts (before the wait for the server turn), not only once logged."""
    from modules.autocount.write_back import call_log as cl

    row = _op_row(h, op="link_row", doc_key=7001, age=_dead_s() + 5)
    log = cl.CallLog(h.db.get_bind(), cl.CallContext(tenant_id=DEFAULT_TENANT_ID, company_id=h.company.id,
                                                     operation_id=row.id))
    log.started()
    assert _fresh(h, row.id).updated_at > datetime.now(timezone.utc) - timedelta(seconds=30)


def test_link_batch_peak_memory_does_not_grow_with_link_op_history(h, w):
    """INC-LINK-SLOW-1215 (v): the worker was OOM-killed (memory cgroup) while a link_batch on a ~332-row PO read
    every past done link op with its full stored PO document, once per link. A link_batch's peak memory must not
    grow with the PO's link-op history: 80 past done batches, each storing a 332-row PO document (snapshot, steps
    and answer, ~40 MB in all), add less than 3 MB to the peak."""
    import tracemalloc

    def peak_of(so_dtl_key, key):
        h.db.expire_all()
        tracemalloc.start()
        try:
            res = h.run("link_batch", dict(doc_key=7001, dtl_key=w.p_free, links=[
                dict(so_doc_key=7002, so_dtl_key=so_dtl_key, qty=1)]), key=key)
            return res, tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    first, base = peak_of(w.so_a, "mem-0")
    assert first.outcome == "done", (first.outcome, first.error_code)
    po = {"DocKey": 7001, "DocNo": "PO-7001", "Details": [
        {"DtlKey": 500000 + i, "ItemCode": f"ITEM-{i:04d}", "Description": "x" * 120, "Qty": 1.0,
         "FromDocNo": "SO-7002", "Location": "HQ"} for i in range(332)]}
    for i in range(80):
        _op_row(h, op="link_batch", status="done", doc_key=7001, dtl_key=w.p_free,
                snapshot={"mode": "batch", "row": po}, steps=[{"step": "put", "document": po}],
                result={"outcome": "done", "document": po,
                        "batch": {"links": [{"soDtlKey": w.so_a, "poDtlKey": 900000 + i}]}})
    second, loaded = peak_of(w.so_b, "mem-80")
    assert second.outcome == "done", (second.outcome, second.error_code)
    print(f"link_batch peak: {base / 1e6:.1f} MB with no history, {loaded / 1e6:.1f} MB with 80 past batches")
    assert loaded - base < 3_000_000
