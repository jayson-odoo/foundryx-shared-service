"""SS-GL-JOURNALS-FEED - the per-record line cap of the `gl_journal_lines` feed.

Contract rule: one record (a company-month) may carry at most 5000 lines.
More than 5000 refuses THAT record only (a named mapping error, never pushed,
never split); other months still go through. Exactly 5000 is fine.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, List

import pytest

from modules.autocount.canonical.documents import (
    ENTITY_GL_JOURNAL_LINES,
    GL_JOURNAL_MAX_LINES,
    GL_JOURNAL_MAX_RAW_LINES,
    CanonicalGlJournalLines,
)
from modules.autocount.mapping import (
    SCOPE_HEADER,
    SCOPE_LINE,
    MappingEngine,
    MappingRow,
    flat_profile,
)
from modules.autocount.presets import DOCUMENT_PRESETS
from modules.autocount.sql_source.errors import SqlDocumentCapExceeded
from modules.autocount.sql_source.source import SqlDbSource

from tests.test_autocount_gl_journal_lines import GL, _gl_row
from tests.test_autocount_billing_feed import BOOK, DB, _engine

PRESET = DOCUMENT_PRESETS[GL]


def _lines(n: int, *, day: int = 2, month: int = 11) -> List[dict]:
    return [
        {"LineRef": f"{i}:1", "JournalNo": "JV-1", "TransDate": datetime(2026, month, day),
         "AccNo": "500-0000", "Description": None, "Amount": Decimal("1"), "SourceType": "JE"}
        for i in range(n)
    ]


def _engine_for(db_name: str) -> MappingEngine:
    rows: List[MappingRow] = []
    for scope, fields in ((SCOPE_HEADER, PRESET.header), (SCOPE_LINE, PRESET.line)):
        for spec in fields:
            rows.append(MappingRow(
                spec.source_path, spec.canonical_field, spec.transform, scope,
                is_required=spec.required, is_enabled=spec.enabled, formula=spec.formula,
            ))
    return MappingEngine(
        rows, entity_type=GL, profile=flat_profile(GL, list(PRESET.key_columns)),
        database_name=db_name, link_book=BOOK,
    )


def test_the_cap_constant_is_5000():
    assert GL_JOURNAL_MAX_LINES == 5000
    assert CanonicalGlJournalLines.model_fields  # model still importable


# 1. boundary

def test_exactly_5000_lines_maps_ok():
    mapped = _engine(GL).map_document(_gl_row(_lines=_lines(5000)))
    assert mapped.ok, [e.message() for e in mapped.errors]
    assert len(mapped.record.sink_payload()["lines"]) == 5000


def test_5001_lines_is_refused_with_a_named_error():
    mapped = _engine(GL).map_document(_gl_row(_lines=_lines(5001)))
    assert not mapped.ok
    messages = [e.message() for e in mapped.errors]
    assert any("5000" in m and "lines" in m for m in messages), messages


# 2. per-record refusal

def test_only_the_oversized_month_is_refused():
    engine = _engine(GL)
    big = engine.map_document(_gl_row(_lines=_lines(5001)))
    normal = engine.map_document(
        _gl_row(Period="2026-10", DocDate=datetime(2026, 10, 1), _lines=_lines(3, month=10))
    )
    assert not big.ok
    assert normal.ok, [e.message() for e in normal.errors]
    assert normal.record.source_ref == f"{DB}:JE:2026-10"


# 3. bounded source read

class _Row:
    def __init__(self, i: int):
        self._mapping = {"LineRef": f"{i}:1", "Amount": Decimal("1")}


class _Result:
    def __init__(self, n: int):
        self._rows = [_Row(i) for i in range(n)]

    def fetchall(self):
        return list(self._rows)

    def fetchmany(self, size: int):
        return self._rows[:size]

    def close(self):
        _Result.closed += 1


_Result.closed = 0


class _Conn:
    def __init__(self, n: int):
        self._n = n

    def execute(self, *_a: Any, **_k: Any):
        return _Result(self._n)


def _source(entity_type: str) -> SqlDbSource:
    source = SqlDbSource.__new__(SqlDbSource)
    source._line_query_exec = "SELECT 1"
    source._secrets = []
    source.entity_type = entity_type
    return source


def test_a_gl_month_over_the_cap_is_read_bounded_not_raised():
    before = _Result.closed
    rows = _source(GL)._read_lines(_Conn(GL_JOURNAL_MAX_RAW_LINES + 500), "2026-11")
    assert len(rows) == GL_JOURNAL_MAX_RAW_LINES + 1
    # The unread rows are discarded so the next line query on the same
    # connection is not refused as busy.
    assert _Result.closed == before + 1


def test_another_document_entity_still_raises_the_generic_cap():
    with pytest.raises(SqlDocumentCapExceeded):
        _source("invoice")._read_lines(_Conn(6000), "IV-1")


# 4. sign of the amount

def test_the_line_query_is_credit_plus():
    assert "COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount" in PRESET.line_query


def test_signs_are_kept_as_given():
    lines = _lines(2)
    lines[0]["Amount"] = Decimal("-510.25")  # a 510 return debit
    lines[1]["Amount"] = Decimal("100.00")   # a credit
    mapped = _engine(GL).map_document(_gl_row(_lines=lines))
    assert mapped.ok, [e.message() for e in mapped.errors]
    amounts = [ln["amount"] for ln in mapped.record.sink_payload()["lines"]]
    assert amounts == [-510.25, 100]


# 5. source_ref stability

def test_refs_do_not_depend_on_row_or_line_order():
    lines = _lines(5)
    first = _engine(GL).map_document(_gl_row(_lines=lines))
    again = _engine(GL).map_document(_gl_row(_lines=lines))
    rev = _engine(GL).map_document(_gl_row(_lines=list(reversed(lines))))
    for m in (first, again, rev):
        assert m.ok, [e.message() for e in m.errors]
    assert first.record.source_ref == again.record.source_ref == rev.record.source_ref
    refs = lambda m: {ln["source_ref"] for ln in m.record.sink_payload()["lines"]}  # noqa: E731
    assert refs(first) == refs(again) == refs(rev)
    assert len(refs(first)) == 5


# 6. both books

def test_two_books_keep_their_own_db_prefix():
    lines = _lines(2)
    a = _engine_for("AAA_DB").map_document(_gl_row(_lines=lines))
    b = _engine_for("BBB_DB").map_document(_gl_row(_lines=lines))
    assert a.ok and b.ok
    assert a.record.source_ref == "AAA_DB:JE:2026-11"
    assert b.record.source_ref == "BBB_DB:JE:2026-11"
    assert all(ln["source_ref"].startswith("AAA_DB:JE:") for ln in a.record.sink_payload()["lines"])
    assert all(ln["source_ref"].startswith("BBB_DB:JE:") for ln in b.record.sink_payload()["lines"])


# 7. period edges

@pytest.mark.parametrize("day", [1, 30])
def test_first_and_last_day_of_the_period_are_accepted(day):
    mapped = _engine(GL).map_document(_gl_row(_lines=_lines(1, day=day)))
    assert mapped.ok, [e.message() for e in mapped.errors]
