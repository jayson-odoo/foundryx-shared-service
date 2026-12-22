"""SS-KNOCKOFFS-NULL-KEY item 2a - an ar_outstanding POST is capped by open documents.

The first prod ar_outstanding push hit HTTP 504: one record is one DEBTOR and
carries every open document, so 200 debtors per POST (`autocount_sink_batch_size`)
can be thousands of documents. The size-based chunker (`chunk_by_rtf_bytes`)
now also closes a chunk once its records' `documents[]` (lines) reach
`AR_OUTSTANDING_CHUNK_DOCUMENTS`; a single heavier debtor goes alone. Every
other entity chunks exactly as before. All values are fake.
"""
from __future__ import annotations

from types import SimpleNamespace

from modules.autocount.canonical.documents import ENTITY_AR_OUTSTANDING
from modules.autocount.sinks_sorento import (
    AR_OUTSTANDING_CHUNK_DOCUMENTS,
    chunk_by_rtf_bytes,
    chunk_for_entity,
)


def _debtor(n_docs: int):
    return SimpleNamespace(lines=[SimpleNamespace(further_description_rtf=None) for _ in range(n_docs)])


def test_the_cap_is_about_1500_documents():
    assert 1000 <= AR_OUTSTANDING_CHUNK_DOCUMENTS <= 1500


def test_debtors_chunk_by_open_documents_not_only_by_count():
    debtors = [_debtor(400) for _ in range(10)]  # 4,000 documents, 10 debtors
    chunks = chunk_for_entity(ENTITY_AR_OUTSTANDING, debtors, 200)
    assert [d for c in chunks for d in c] == debtors  # order kept, nothing lost
    for chunk in chunks:
        assert sum(len(d.lines) for d in chunk) <= AR_OUTSTANDING_CHUNK_DOCUMENTS
    assert len(chunks) > 1


def test_a_single_debtor_over_the_cap_goes_alone():
    big = _debtor(AR_OUTSTANDING_CHUNK_DOCUMENTS + 5)
    small = _debtor(3)
    assert chunk_for_entity(ENTITY_AR_OUTSTANDING, [small, big, small], 200) == [[small], [big], [small]]


def test_the_record_count_cap_still_applies():
    debtors = [_debtor(1) for _ in range(5)]
    assert chunk_for_entity(ENTITY_AR_OUTSTANDING, debtors, 2) == [debtors[0:2], debtors[2:4], debtors[4:5]]


def test_other_entities_chunk_exactly_as_before():
    docs = [_debtor(400) for _ in range(10)]
    assert chunk_for_entity("invoice", docs, 200) == chunk_by_rtf_bytes(docs, 200) == [docs]


# ── the real sink: write_batch AND the dry run (activation gate) both cap ────

import json  # noqa: E402

import httpx  # noqa: E402

from modules.autocount.canonical.documents import (  # noqa: E402
    CanonicalArOutstanding,
    CanonicalArOutstandingDocument,
)
from modules.autocount.sinks_sorento import SorentoSink  # noqa: E402

from tests.test_autocount_billing_feed import _ok  # noqa: E402


def _record(i: int, n_docs: int) -> CanonicalArOutstanding:
    return CanonicalArOutstanding(
        source_ref=f"AC:FAKE:DEBTOR:{i}", customer_ref=f"AC:FAKE:DEBTOR:{i}", customer_code=f"300-{i:04d}",
        total_outstanding=n_docs,
        lines=[
            CanonicalArOutstandingDocument(source_ref=f"AC:FAKE:IV:{i}-{n}", outstanding=1)
            for n in range(n_docs)
        ],
    )


def _sink(posts):
    def handle(request):
        posts.append(json.loads(request.content))
        return _ok(request)

    return SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_AR_OUTSTANDING,
                       company_code="ABC", transport=httpx.MockTransport(handle), batch_size=200)


def _docs_per_post(posts):
    return [sum(len(r["documents"]) for r in body["records"]) for body in posts]


def test_write_batch_caps_each_post_by_open_documents():
    posts = []
    records = [_record(i, 300) for i in range(20)]  # 6,000 documents, 20 debtors
    results = _sink(posts).write_batch(records, request_id="t")
    assert len(results) == 20 and all(r.delivered for r in results)
    assert len(posts) > 1
    assert all(n <= AR_OUTSTANDING_CHUNK_DOCUMENTS for n in _docs_per_post(posts))
    assert [r["source_ref"] for b in posts for r in b["records"]] == [r.source_ref for r in records]


def test_the_dry_run_uses_the_same_chunks():
    posts = []
    records = [_record(i, 300) for i in range(20)]
    result = _sink(posts).dry_run(records)
    assert len(posts) > 1
    assert all(n <= AR_OUTSTANDING_CHUNK_DOCUMENTS for n in _docs_per_post(posts))
    assert len(result.predictions) == 20
