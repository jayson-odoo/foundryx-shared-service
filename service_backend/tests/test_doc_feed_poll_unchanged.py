"""SS-ACCOUNT-NO s10 - the document poll sends only what changed.

Live finding (5 Dec): every poll pushed EVERY delivery order / goods receive
note whose LastModified fell on yesterday or today (`pollLookbackDays` 1),
also when nothing had changed since the last push: 11 batches of 200 in a
row. The nightly re-check already keeps a document back when the ledger's
content digest matches (`_recheck_push.needs_push`); the poll now uses that
SAME filter, no second rule.

Conditions (crew brief):
* a changed document is always sent (header, line, cancel, re-open, a line
  deleted);
* a document whose last push did not land (retryable verdict, a sink error)
  is sent again;
* a document the CRM never confirmed (no ledger row, or a ledger row with no
  digest yet) is sent;
* the hash covers what the sink sends;
* run counts (read / sent / not changed / CRM verdicts) are true;
* backfill is unchanged (it never filters).

s13: the poll also sends every document it read that has an open issue of
any kind (the CRM answers some temporary faults as final); the nightly
re-check keeps contract section 3 (a `failed` document waits for a change).
No digest holds back what the CRM did not really store: a vanished ledger
row, or an answer warning `history_live_kept` / `customer_unresolved` (sent
again at most once per 20 hours until the CRM stores it).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List

import httpx
import pytest

from modules.autocount.doc_feed import runner as runner_mod
from modules.autocount.doc_feed.records import RawVendorRecord, content_digest
from modules.autocount.doc_feed.runner import run_backfill, run_poll, run_sweep
from modules.autocount.models import AcDocFeed, AcDocFeedBackfill, AcDocFeedLedger

from .s14_doc_feed_helpers import wired_company

NOW = datetime(2026, 9, 29, 10, 0, 0, tzinfo=timezone.utc)  # MYT today = 2026-09-29
TODAY = date(2026, 9, 29)
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture(autouse=True)
def _open_contract_gate(monkeypatch):
    from modules.autocount import sinks_sorento

    monkeypatch.setattr(
        sinks_sorento.SorentoSink, "fetch_contract_detail",
        lambda self: sinks_sorento.SorentoContractInfo(
            version=2.7, entities=["delivery_orders", "goods_receive_notes"]
        ),
    )


# ── helpers ──────────────────────────────────────────────────────────────────


def _feed(db, co, ac_conn, *, feed: str = "delivery_orders") -> AcDocFeed:
    row = AcDocFeed(
        tenant_id=co.tenant_id, company_id=co.id, feed=feed,
        connection_id=ac_conn.id, book="db1", mode="push", cursor_day=TODAY,
    )
    db.add(row)
    db.commit()
    return row


def _doc(key: int, day: date = TODAY, *, qty: float = 1.0, lines: int = 1,
         cancelled: str = "F", modified: str = "09:00:00.000", remark: str = "") -> Dict[str, Any]:
    iso = day.isoformat()
    return {
        "DocKey": key, "DocNo": f"DO-{key}", "DocDate": f"{iso}T00:00:00",
        "LastModified": f"{iso}T{modified}", "Cancelled": cancelled, "Remark1": remark,
        "Details": [
            {"DocKey": key, "DtlKey": key * 10 + n, "ItemCode": "A", "Qty": qty}
            for n in range(lines)
        ],
    }


class Vendor:
    """Answers both delivery-order doors from a by-LastModified-day dict."""

    def __init__(self, by_last_modified: Dict[date, List[Dict[str, Any]]] = None):
        self.by_last_modified = by_last_modified or {}

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            raw = request.url.params.get("lastModified") or request.url.params.get("DocDate")
            day = date(int(raw[:4]), int(raw[4:6]), int(raw[6:]))
            return httpx.Response(200, json=self.by_last_modified.get(day, []))

        return httpx.Client(transport=httpx.MockTransport(handler))


class Crm:
    """Answers ``outcome`` for every ingested record (or ``status`` for the
    whole POST); records every DocKey it saw and every POST it got."""

    def __init__(self, outcome: str = "updated", status: int = 200, prefix: str = "DO",
                 warnings: List[str] = None, errors: Dict[str, Any] = None):
        self.outcome = outcome
        self.warnings = list(warnings or [])
        self.errors = errors
        self.prefix = prefix
        self.status = status
        self.ingested: List[int] = []
        self.bodies: List[Dict[str, Any]] = []
        self.posts = 0

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/v1/external/contract":
                return httpx.Response(200, json={"version": "2.7", "entities": ["delivery_orders"]})
            self.posts += 1
            if self.status != 200:
                return httpx.Response(self.status, json={"detail": "boom"})
            payload = json.loads(request.content.decode("utf-8"))
            recs = payload.get("records") or []
            self.bodies.extend(recs)
            self.ingested.extend(int(r["DocKey"]) for r in recs)
            return httpx.Response(200, json={
                "dry_run": False, "summary": {self.outcome: len(recs)},
                "records": [
                    {"source_ref": f"db1:{self.prefix}:{r.get('DocKey')}", "outcome": self.outcome,
                     "warnings": list(self.warnings), "entity_id": "x",
                     **({"errors": self.errors} if self.errors else {})}
                    for r in recs
                ],
            })

        return httpx.MockTransport(handler)


def _poll(db, feed, docs, crm: Crm, *, at: datetime = NOW, dry_run: bool = False):
    vendor = Vendor({TODAY: list(docs)})
    return run_poll(db, feed, dry_run=dry_run, now=at,
                    vendor_transport=vendor.client(), sink_transport=crm.transport())


def _later(minutes: int) -> datetime:
    return NOW + timedelta(minutes=minutes)


# ── the live finding ─────────────────────────────────────────────────────────


def test_a_second_poll_with_nothing_changed_sends_nothing(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    docs = [_doc(k) for k in range(1, 6)]
    first = Crm("created")
    _poll(db, feed, docs, first)
    assert sorted(first.ingested) == [1, 2, 3, 4, 5]

    second = Crm("unchanged")
    run = _poll(db, feed, docs, second, at=_later(15))
    assert second.ingested == []
    assert second.posts == 0
    assert run.outcome == "SUCCESS"


def test_many_unchanged_documents_make_no_ingest_post_at_all(session_factory):
    """The live shape: hundreds of documents in yesterday..today, none
    changed - the poll must not post a single batch."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    docs = [_doc(k) for k in range(1, 451)]
    _poll(db, feed, docs, Crm("created"))
    again = Crm("unchanged")
    run = _poll(db, feed, docs, again, at=_later(15))
    assert again.posts == 0
    assert run.summary_json["read"] == 450
    assert run.summary_json["sent"] == 0
    assert run.summary_json["notChanged"] == 450


def test_the_cursor_and_last_poll_still_advance_when_nothing_is_sent(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    docs = [_doc(1)]
    _poll(db, feed, docs, Crm("created"))
    later = _later(15)
    _poll(db, feed, docs, Crm(), at=later)
    db.refresh(feed)
    assert feed.cursor_day == TODAY
    assert feed.last_poll_ok_at.replace(tzinfo=timezone.utc) == later


# ── a changed document is always sent ────────────────────────────────────────


@pytest.mark.parametrize("edit", [
    pytest.param(lambda: _doc(7, remark="new remark"), id="header"),
    pytest.param(lambda: _doc(7, qty=3), id="line_qty"),
    pytest.param(lambda: _doc(7, lines=2), id="line_added"),
    pytest.param(lambda: _doc(7, cancelled="T"), id="cancel"),
])
def test_a_changed_document_is_sent(session_factory, edit):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(7, lines=1), _doc(8)], Crm("created"))
    crm = Crm("updated")
    run = _poll(db, feed, [edit(), _doc(8)], crm, at=_later(15))
    assert crm.ingested == [7]
    assert run.summary_json["sent"] == 1
    assert run.summary_json["notChanged"] == 1
    assert run.summary_json["updated"] == 1


def test_a_deleted_line_is_sent(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(9, lines=3)], Crm("created"))
    crm = Crm("updated")
    _poll(db, feed, [_doc(9, lines=2)], crm, at=_later(15))
    assert crm.ingested == [9]


def test_cancel_then_re_open_is_sent_both_times(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(10)], Crm("created"))
    cancel = Crm("updated")
    _poll(db, feed, [_doc(10, cancelled="T")], cancel, at=_later(15))
    reopen = Crm("updated")
    _poll(db, feed, [_doc(10, cancelled="F")], reopen, at=_later(30))
    assert cancel.ingested == [10]
    assert reopen.ingested == [10]


def test_an_edit_after_an_unchanged_poll_is_sent(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(11)], Crm("created"))
    _poll(db, feed, [_doc(11)], Crm(), at=_later(15))
    crm = Crm("updated")
    _poll(db, feed, [_doc(11, qty=5)], crm, at=_later(30))
    assert crm.ingested == [11]


# ── a document whose last push did not land is sent again ────────────────────


def test_a_retryable_verdict_is_sent_again_on_the_next_poll(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(12)], Crm("retryable"))
    crm = Crm("created")
    run = _poll(db, feed, [_doc(12)], crm, at=_later(15))
    assert crm.ingested == [12]
    assert run.summary_json["sent"] == 1
    assert run.summary_json["created"] == 1


def test_a_retryable_document_no_longer_read_is_still_re_sent_from_its_stored_copy(session_factory):
    """D9 unchanged: a retryable row the fresh read did not supersede."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(13)], Crm("retryable"))
    crm = Crm("created")
    run = _poll(db, feed, [], crm, at=_later(15))
    assert crm.ingested == [13]
    assert run.summary_json["resent"] == 1


def test_a_retryable_row_with_an_older_copy_is_closed_by_the_fresh_read(session_factory):
    """Review should-fix 1: the ledger already holds the read content but an
    open retryable row holds a different copy. The fresh read is sent (as
    before this lane), its delivery closes the row, and the stored copy is
    never sent later."""
    from modules.autocount.models import AcDocFeedIssue

    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    current = _doc(22)
    _poll(db, feed, [current], Crm("created"))
    db.add(AcDocFeedIssue(
        tenant_id=feed.tenant_id, company_id=feed.company_id, feed=feed.feed, book="db1",
        doc_key=22, kind="retryable", doc_no="DO-22", doc_date=TODAY,
        record_json=_doc(22, qty=99), attempts=1,
    ))
    db.commit()
    crm = Crm("unchanged")
    run = _poll(db, feed, [current], crm, at=_later(15))
    assert crm.ingested == [22]
    assert crm.bodies[0]["Details"][0]["Qty"] == 1.0
    assert run.summary_json["resent"] == 0
    db.expire_all()
    assert db.query(AcDocFeedIssue).filter(AcDocFeedIssue.doc_key == 22).first() is None


def test_a_dry_run_counts_the_retryable_fresh_copy_as_sent(session_factory):
    """Review should-fix 2: a dry run previews what a live tick sends."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(23)], Crm("retryable"))
    crm = Crm("created")
    run = _poll(db, feed, [_doc(23)], crm, at=_later(15), dry_run=True)
    assert crm.ingested == [23]
    assert (run.summary_json["sent"], run.summary_json["notChanged"]) == (1, 0)


def test_a_sink_error_leaves_the_document_to_be_sent_again(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    broken = Crm(status=500)
    failed_run = _poll(db, feed, [_doc(14)], broken)
    assert failed_run.outcome == "FAILED"
    crm = Crm("created")
    _poll(db, feed, [_doc(14)], crm, at=_later(15))
    assert crm.ingested == [14]


def test_a_permanently_failed_document_read_again_is_sent_again(session_factory):
    """s13 FIX A (reverses the s10 test): the CRM answers some temporary
    faults as final, so the poll sends every document it read that has an
    open issue of ANY kind, also when it did not change."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(15)], Crm("failed"))
    same = Crm("failed")
    run = _poll(db, feed, [_doc(15)], same, at=_later(15))
    assert same.ingested == [15]
    assert (run.summary_json["sent"], run.summary_json["notChanged"]) == (1, 0)
    landed = Crm("created")
    _poll(db, feed, [_doc(15)], landed, at=_later(30))
    assert landed.ingested == [15]
    held = Crm("unchanged")
    _poll(db, feed, [_doc(15)], held, at=_later(45))
    assert held.ingested == []


@pytest.mark.parametrize("errors", [
    {"needs_review": "a person must look at this"},
    {"doc_no": "DO-16 is held by another document"},
    {"database": "deadlock detected"},
])
def test_any_failed_issue_kind_is_sent_again_by_the_poll(session_factory, errors):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(16)], Crm("failed", errors=errors))
    again = Crm("created")
    _poll(db, feed, [_doc(16)], again, at=_later(15))
    assert again.ingested == [16]


def test_the_nightly_recheck_still_holds_an_unchanged_failed_document(session_factory):
    """s13 FIX A: the re-check rule stays as it is (contract section 3)."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(17)], Crm("failed"))
    sweep_crm = Crm("failed")
    run_sweep(db, feed, dry_run=False, now=_later(30),
              vendor_transport=Vendor({TODAY: [_doc(17)]}).client(),
              sink_transport=sweep_crm.transport())
    assert sweep_crm.ingested == []


def test_a_dry_run_counts_a_failed_document_it_would_send_again(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(18)], Crm("failed"))
    crm = Crm("created")
    run = _poll(db, feed, [_doc(18)], crm, at=_later(15), dry_run=True)
    assert run.summary_json["sent"] == 1


# ── s13 FIX B: no digest holds back what the CRM did not really store ────────


def _ledger(db, feed, key) -> AcDocFeedLedger:
    db.expire_all()
    return db.query(AcDocFeedLedger).filter_by(company_id=feed.company_id, doc_key=key).one()


def test_a_vanished_document_that_comes_back_unchanged_is_sent(session_factory):
    """The sweep cancelled it in the CRM (`vanished_at` set); the same content
    read again must be sent, or the CRM keeps it cancelled for good."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(40)], Crm("created"))
    row = _ledger(db, feed, 40)
    row.vanished_at = _later(5)
    db.commit()
    crm = Crm("updated")
    _poll(db, feed, [_doc(40)], crm, at=_later(15))
    assert crm.ingested == [40]
    assert _ledger(db, feed, 40).vanished_at is None
    held = Crm("unchanged")
    _poll(db, feed, [_doc(40)], held, at=_later(30))
    assert held.ingested == []


@pytest.mark.parametrize("warning", ["history_live_kept", "customer_unresolved"])
def test_a_not_stored_answer_saves_no_digest(session_factory, warning):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(41)], Crm("updated", warnings=[warning]))
    assert _ledger(db, feed, 41).content_digest != content_digest(_doc(41))


@pytest.mark.parametrize("warning", ["history_live_kept", "customer_unresolved"])
def test_a_not_stored_document_is_sent_again_once_a_day(session_factory, warning):
    """Bounded: the same content goes again at most once per 20 hours (poll
    or re-check), until the CRM answers without the warning."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(42)], Crm("updated", warnings=[warning]))
    soon = Crm("updated", warnings=[warning])
    _poll(db, feed, [_doc(42)], soon, at=_later(15))
    assert soon.ingested == []
    next_day = Crm("updated", warnings=[warning])
    _poll(db, feed, [_doc(42)], next_day, at=_later(21 * 60))
    assert next_day.ingested == [42]
    clean = Crm("updated")
    sweep_at = _later(42 * 60)
    run_sweep(db, feed, dry_run=False, now=sweep_at,
              vendor_transport=Vendor({TODAY: [_doc(42)]}).client(),
              sink_transport=clean.transport())
    assert clean.ingested == [42]
    assert _ledger(db, feed, 42).content_digest == content_digest(_doc(42))
    after = Crm("unchanged")
    run_sweep(db, feed, dry_run=False, now=_later(66 * 60),
              vendor_transport=Vendor({TODAY: [_doc(42)]}).client(),
              sink_transport=after.transport())
    assert after.ingested == []


@pytest.mark.parametrize("vanished", [False, True])
def test_a_stale_ignored_not_stored_answer_saves_the_marker_and_stamps_the_push(
    session_factory, vanished,
):
    """s13 review: `stale_ignored` + a not-stored warning saves the marker
    (never the digest), stamps `pushed_at` so the 20 h limit counts from this
    push, and clears `vanished_at` (the CRM holds the document)."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(45)], Crm("created"))
    row = _ledger(db, feed, 45)
    row.content_digest = None
    row.pushed_at = NOW - timedelta(days=3)
    if vanished:
        row.vanished_at = NOW - timedelta(days=2)
    db.commit()
    _poll(db, feed, [_doc(45)], Crm("unchanged", warnings=["stale_ignored", "customer_unresolved"]),
          at=_later(5))
    row = _ledger(db, feed, 45)
    assert row.content_digest != content_digest(_doc(45))
    assert row.vanished_at is None
    soon = Crm("unchanged")
    _poll(db, feed, [_doc(45)], soon, at=_later(15))
    assert soon.ingested == []


def test_a_not_stored_document_that_changes_is_sent_at_once(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(43)], Crm("updated", warnings=["customer_unresolved"]))
    edited = Crm("updated")
    _poll(db, feed, [_doc(43, qty=7)], edited, at=_later(15))
    assert edited.ingested == [43]


def test_other_warnings_still_save_the_digest(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(44)], Crm("updated", warnings=["customer_created"]))
    assert _ledger(db, feed, 44).content_digest == content_digest(_doc(44))
    held = Crm("unchanged")
    _poll(db, feed, [_doc(44)], held, at=_later(15))
    assert held.ingested == []


# ── never confirmed by the CRM ───────────────────────────────────────────────


def test_a_document_with_no_ledger_row_is_sent(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    crm = Crm("created")
    _poll(db, feed, [_doc(16)], crm)
    assert crm.ingested == [16]


def test_a_ledger_row_with_no_digest_yet_is_sent_once_and_then_held(session_factory):
    """A document delivered before DOC-FEED-WINDOW (digest NULL) is sent once,
    its digest is stored, and the next poll keeps it back."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    doc = _doc(17)
    db.add(AcDocFeedLedger(
        tenant_id=feed.tenant_id, company_id=feed.company_id, feed=feed.feed, book="db1",
        doc_key=17, doc_no="DO-17", doc_date=TODAY, last_outcome="created",
        pushed_at=NOW - timedelta(days=1), content_digest=None,
    ))
    db.commit()
    first = Crm("unchanged")
    _poll(db, feed, [doc], first)
    assert first.ingested == [17]
    second = Crm("unchanged")
    _poll(db, feed, [doc], second, at=_later(15))
    assert second.ingested == []


def test_a_stale_ignored_verdict_is_held_on_the_next_poll(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    stale = Crm("unchanged")
    stale_transport = stale.transport()

    def with_warning(request: httpx.Request) -> httpx.Response:
        response = stale_transport.handle_request(request)
        if request.url.path == "/api/v1/external/contract":
            return response
        body = json.loads(response.read())
        for rec in body.get("records", []):
            rec["warnings"] = ["stale_ignored"]
        return httpx.Response(200, json=body)

    run_poll(db, feed, dry_run=False, now=NOW, vendor_transport=Vendor({TODAY: [_doc(18)]}).client(),
             sink_transport=httpx.MockTransport(with_warning))
    again = Crm()
    _poll(db, feed, [_doc(18)], again, at=_later(15))
    assert again.ingested == []


# ── the hash covers what the sink sends ──────────────────────────────────────


def test_the_sent_body_is_the_hashed_record(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    doc = _doc(19, lines=2)
    crm = Crm("created")
    _poll(db, feed, [doc], crm)
    [sent] = crm.bodies
    assert content_digest(sent) == content_digest(doc)
    db.expire_all()
    row = db.query(AcDocFeedLedger).filter(AcDocFeedLedger.doc_key == 19).one()
    assert row.content_digest == content_digest(sent)


def test_raw_vendor_record_wire_is_the_record_itself():
    doc = _doc(20)
    record = RawVendorRecord(source_ref="db1:DO:20", entity_type="delivery_orders", raw=doc)
    assert content_digest(record.sink_payload()) == content_digest(doc)


# ── one rule for poll and re-check ───────────────────────────────────────────


def test_poll_and_recheck_use_the_same_filter(session_factory, monkeypatch):
    """Kill test for "no second rule": the poll keeps a document back only
    through the shared filter the re-check uses. Forcing that filter to
    "send everything" makes the poll send an unchanged document again."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(21)], Crm("created"))

    real = runner_mod.needs_push_filter

    def always(*args, **kwargs):
        real(*args, **kwargs)
        return lambda record: True

    monkeypatch.setattr(runner_mod, "needs_push_filter", always)
    poll_crm = Crm("unchanged")
    _poll(db, feed, [_doc(21)], poll_crm, at=_later(15))
    assert poll_crm.ingested == [21]

    sweep_crm = Crm("unchanged")
    run_sweep(db, feed, dry_run=False, now=_later(30),
              vendor_transport=Vendor({TODAY: [_doc(21)]}).client(),
              sink_transport=sweep_crm.transport())
    assert sweep_crm.ingested == [21]


# ── counts ───────────────────────────────────────────────────────────────────


def test_run_counts_are_true(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(k) for k in (31, 32, 33, 34)], Crm("created"))
    crm = Crm("updated")
    run = _poll(db, feed, [_doc(31), _doc(32), _doc(33, qty=4), _doc(35)], crm, at=_later(15))
    s = run.summary_json
    assert sorted(crm.ingested) == [33, 35]
    assert (s["read"], s["sent"], s["notChanged"]) == (4, 2, 2)
    assert s["updated"] == 2
    assert s["failed"] == 0


def test_a_dry_run_poll_also_keeps_unchanged_documents_back(session_factory):
    """A dry run previews exactly what a live poll would send."""
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    _poll(db, feed, [_doc(36)], Crm("created"))
    crm = Crm("unchanged")
    run = _poll(db, feed, [_doc(36), _doc(37)], crm, at=_later(15), dry_run=True)
    assert crm.ingested == [37]
    assert run.summary_json["notChanged"] == 1


# ── backfill is unchanged ────────────────────────────────────────────────────


def test_backfill_still_sends_an_unchanged_document(session_factory):
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn)
    doc = _doc(41)
    _poll(db, feed, [doc], Crm("created"))
    bf = AcDocFeedBackfill(
        tenant_id=co.tenant_id, company_id=co.id, feed_id=feed.id, feed="delivery_orders",
        book="db1", dry_run=False, from_day=TODAY, to_day=TODAY, next_day=TODAY,
        status="running", days_total=1, days_done=0, started_by="actor-1", started_at=NOW,
    )
    db.add(bf)
    db.commit()
    crm = Crm("unchanged")
    run_backfill(db, bf, now=_later(15), vendor_transport=Vendor({TODAY: [doc]}).client(),
                 sink_transport=crm.transport())
    assert crm.ingested == [41]


# ── goods receive notes ride the same poll ───────────────────────────────────


def test_goods_receive_notes_are_held_the_same_way(session_factory, monkeypatch):
    from modules.autocount import sinks_sorento

    monkeypatch.setattr(
        sinks_sorento.SorentoSink, "fetch_contract_detail",
        lambda self: sinks_sorento.SorentoContractInfo(
            version=2.7, entities=["delivery_orders", "goods_receive_notes"]
        ),
    )
    db = session_factory()
    co, ac_conn, _ = wired_company(db)
    feed = _feed(db, co, ac_conn, feed="goods_receive_notes")
    grn = {k: v for k, v in _doc(51).items()}
    grn["DocNo"] = "GRN-51"
    first = Crm("created", prefix="GRN")
    _poll(db, feed, [grn], first)
    assert first.ingested == [51]
    again = Crm("unchanged", prefix="GRN")
    _poll(db, feed, [grn], again, at=_later(15))
    assert again.ingested == []
