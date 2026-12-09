"""SS-KNOCKOFFS-NULL-KEY - the AR knock-off line query survives a NULL :doc_key.

"Test line query" (source-tab) and the Source-tab Save bind `:doc_key` NULL
(`etl_service` `params={"doc_key": None}`). The driver is pymssql, which inlines
params client-side, so SQL Server saw `SUBSTRING(NULL, 4, 20)` and raised
Msg 8116 ("Argument data type NULL is invalid for argument 1 of substring
function") - a bind-time type error that no CASE guard can hide. The key is now
`CAST(:doc_key AS nvarchar(40))` (a TYPED NULL: LEFT/SUBSTRING give NULL, the
WHERE is unknown, zero rows) and TRY_CAST is gone (house rule: no TRY_
functions, error 195 below compatibility level 110).

Section 1 is the guard over EVERY preset query (the same hole in any preset).
All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import ENTITY_AR_KNOCKOFFS
from modules.autocount.models import AcEntityConfig
from modules.autocount.presets import DOCUMENT_PRESETS

from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, db  # noqa: F401

KO = ENTITY_AR_KNOCKOFFS
PRESET = DOCUMENT_PRESETS[KO]
_KEY = "CAST(:doc_key AS nvarchar(40))"
_TAIL = f"SUBSTRING({_KEY}, 4, 20)"
_NUMBER = f"CAST(CASE WHEN {_TAIL} NOT LIKE '%[^0-9]%' THEN {_TAIL} END AS bigint)"

# The #397-era stored line text, FROZEN (origin/main dd61a4ac `_KO_LINE_QUERY`).
_FROZEN_TRY_CAST_KO_LINE_QUERY = "SELECT o.KoRef AS KoRef, o.Kind AS Kind, o.PayingDocNo AS PayingDocNo, o.PayingDate AS PayingDate, SUM(o.Amount) AS Amount FROM (SELECT ko.KnockOffDocType AS KoType, ko.KnockOffDocKey AS KoDocKey, 'payment' AS Kind, CONCAT('PAY:', p.DocKey) AS KoRef, p.DocNo AS PayingDocNo, p.DocDate AS PayingDate, COALESCE(ko.Amount, 0) + COALESCE(ko.DiscountAmt, 0) AS Amount, COALESCE(p.LastModified, CAST('2000-01-01' AS datetime)) AS PayingModified FROM {database}.dbo.ARPaymentKnockOff AS ko JOIN {database}.dbo.ARPayment AS p ON p.DocKey = ko.DocKey WHERE ko.KnockOffDocType IN ('RI', 'RD') AND COALESCE(p.Cancelled, 'F') <> 'T' AND COALESCE(p.DocStatus, '') <> 'D' UNION ALL SELECT ko.KnockOffDocType, ko.KnockOffDocKey, 'credit_note', CONCAT('CN:', r.DocKey), r.DocNo, r.DocDate, COALESCE(ko.Amount, 0), COALESCE(r.LastModified, CAST('2000-01-01' AS datetime)) FROM {database}.dbo.ARCNKnockOff AS ko JOIN {database}.dbo.ARCN AS r ON r.DocKey = ko.DocKey WHERE ko.KnockOffDocType IN ('RI', 'RD') AND COALESCE(r.Cancelled, 'F') <> 'T' AND COALESCE(r.DocStatus, '') <> 'D') AS o JOIN (SELECT 'RI' AS KoType, i.DocKey AS ArDocKey FROM {database}.dbo.IV AS b JOIN {database}.dbo.ARInvoice AS i ON i.DocNo = b.DocNo AND i.DebtorCode = b.DebtorCode WHERE LEFT(:doc_key, 3) = 'IV:' AND b.DocKey = TRY_CAST(SUBSTRING(:doc_key, 4, 20) AS bigint) UNION ALL SELECT 'RD', n.DocKey FROM {database}.dbo.DN AS b JOIN {database}.dbo.ARDN AS n ON n.DocNo = b.DocNo AND n.DebtorCode = b.DebtorCode WHERE LEFT(:doc_key, 3) = 'DN:' AND b.DocKey = TRY_CAST(SUBSTRING(:doc_key, 4, 20) AS bigint)) AS t ON o.KoType = t.KoType AND o.KoDocKey = t.ArDocKey GROUP BY o.KoRef, o.Kind, o.PayingDocNo, o.PayingDate HAVING SUM(o.Amount) > 0 ORDER BY o.PayingDate, o.KoRef"

# T-SQL functions that raise Msg 8116 (or similar) on an UNTYPED NULL argument.
_STRING_FUNCTIONS = (
    "LEFT", "RIGHT", "SUBSTRING", "LEN", "DATALENGTH", "CHARINDEX", "PATINDEX",
    "REPLACE", "STUFF", "LTRIM", "RTRIM", "TRIM", "UPPER", "LOWER", "REVERSE",
    "REPLICATE", "SPACE", "STR", "ASCII", "UNICODE", "SOUNDEX", "QUOTENAME",
)


# 1. guard over EVERY preset query

def _preset_queries() -> Iterator[Tuple[str, str, str]]:
    for entity, preset in DOCUMENT_PRESETS.items():
        for field in ("header_query", "line_query", "fingerprint_query"):
            text = getattr(preset, field, None)
            if text:
                yield entity, field, text


_ALL = list(_preset_queries())


def _call_args(text: str, open_paren: int) -> List[str]:
    """The top-level comma-separated arguments of the call whose `(` is at
    ``open_paren`` (string literals and nested parens respected)."""
    depth, quoted, start, args = 0, False, open_paren + 1, []
    for i in range(open_paren, len(text)):
        ch = text[i]
        if quoted:
            if ch == "'":
                quoted = False
            continue
        if ch == "'":
            quoted = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                args.append(text[start:i].strip())
                return args
        elif ch == "," and depth == 1:
            args.append(text[start:i].strip())
            start = i + 1
    raise AssertionError(f"unbalanced call at {open_paren}")


def _bare_param_calls(text: str) -> List[str]:
    pattern = re.compile(r"\b(" + "|".join(_STRING_FUNCTIONS) + r")\s*\(", re.I)
    hits = []
    for match in pattern.finditer(text):
        for arg in _call_args(text, match.end() - 1):
            if re.fullmatch(r":\w+", arg):
                hits.append(f"{match.group(1)}(... {arg} ...)")
    return hits


def test_the_guard_covers_every_preset_and_sees_the_old_hole():
    assert {entity for entity, _, _ in _ALL} == set(DOCUMENT_PRESETS)
    # The guard itself would have caught the #397 text.
    assert _bare_param_calls(_FROZEN_TRY_CAST_KO_LINE_QUERY) == [
        "LEFT(... :doc_key ...)", "SUBSTRING(... :doc_key ...)",
        "LEFT(... :doc_key ...)", "SUBSTRING(... :doc_key ...)",
    ]
    assert _bare_param_calls("SELECT CHARINDEX('x', :from_date)") == ["CHARINDEX(... :from_date ...)"]
    assert _bare_param_calls(f"SELECT LEFT({_KEY}, 3)") == []


@pytest.mark.parametrize("entity,field,text", _ALL, ids=[f"{e}.{f}" for e, f, _ in _ALL])
def test_no_string_function_takes_a_bare_bound_param(entity, field, text):
    assert _bare_param_calls(text) == []


@pytest.mark.parametrize("entity,field,text", _ALL, ids=[f"{e}.{f}" for e, f, _ in _ALL])
def test_no_preset_uses_a_try_function(entity, field, text):
    assert not re.search(r"\bTRY_\w*\s*\(", text, re.I)


@pytest.mark.parametrize("entity,field,text", _ALL, ids=[f"{e}.{f}" for e, f, _ in _ALL])
def test_a_null_inlined_bind_never_reaches_a_string_function(entity, field, text):
    """pymssql inlines a None param as the literal NULL: simulate exactly that
    and assert no string function then receives an untyped NULL argument."""
    inlined = re.sub(r"(?<![\w:]):\w+", "NULL", text)
    pattern = re.compile(r"\b(" + "|".join(_STRING_FUNCTIONS) + r")\s*\(", re.I)
    for match in pattern.finditer(inlined):
        assert "NULL" not in _call_args(inlined, match.end() - 1), (entity, field, match.group(0))


# 2. the knock-off line query itself

def test_the_line_target_casts_the_key_for_left_and_substring():
    line = PRESET.line_query
    for code in ("IV", "DN"):
        assert f"LEFT({_KEY}, 3) = '{code}:'" in line
    assert line.count(f"b.DocKey = {_NUMBER}") == 2
    # The CAST only ever sees a digit-only tail or NULL (no TRY_CAST needed).
    assert _NUMBER.index("CASE WHEN") < _NUMBER.index(" AS bigint")
    assert "LEFT(:doc_key" not in line and "SUBSTRING(:doc_key" not in line


def test_the_line_query_is_otherwise_the_frozen_text():
    expected = (
        _FROZEN_TRY_CAST_KO_LINE_QUERY
        .replace("TRY_CAST(SUBSTRING(:doc_key, 4, 20) AS bigint)", _NUMBER)
        .replace("LEFT(:doc_key, 3)", f"LEFT({_KEY}, 3)")
    )
    assert PRESET.line_query == expected


def test_the_line_query_still_binds_doc_key_and_passes_the_guard():
    from modules.autocount.sql_source.guard import assert_select_only
    from modules.autocount.sql_source.guard import query_binds_param

    assert query_binds_param(PRESET.line_query, "doc_key")
    assert_select_only(PRESET.line_query.replace("{database}", "FAKE_DB"))


def _target_rows(doc_key):
    """Run `_KO_LINE_TARGET` on SQLite with fake IV / DN rows. The T-SQL
    functions map 1:1 (LEFT(x, 3) = substr(x, 1, 3); SUBSTRING = substr;
    nvarchar = text; bigint = integer; T-SQL `NOT LIKE '%[^0-9]%'` = SQLite
    `NOT GLOB '*[^0-9]*'`); SQLite, like SQL Server with a TYPED NULL, returns
    NULL from both - so this proves the rows, not the 8116."""
    from modules.autocount.presets import _KO_LINE_TARGET

    sql = (
        _KO_LINE_TARGET.replace("{database}.dbo.", "")
        .replace(f"LEFT({_KEY}, 3)", "substr(CAST(:doc_key AS text), 1, 3)")
        .replace(f"SUBSTRING({_KEY}, 4, 20)", "substr(CAST(:doc_key AS text), 4, 20)")
        .replace("NOT LIKE '%[^0-9]%'", "NOT GLOB '*[^0-9]*'")
        .replace("AS bigint)", "AS integer)")
    )
    con = sqlite3.connect(":memory:")
    con.executescript(
        "CREATE TABLE IV (DocKey integer, DocNo text, DebtorCode text);"
        "CREATE TABLE DN (DocKey integer, DocNo text, DebtorCode text);"
        "CREATE TABLE ARInvoice (DocKey integer, DocNo text, DebtorCode text);"
        "CREATE TABLE ARDN (DocKey integer, DocNo text, DebtorCode text);"
        "INSERT INTO IV VALUES (123, 'I-1', 'C1'), (124, 'I-2', 'C1');"
        "INSERT INTO ARInvoice VALUES (9001, 'I-1', 'C1'), (9002, 'I-2', 'C1');"
        "INSERT INTO DN VALUES (123, 'D-1', 'C1');"
        "INSERT INTO ARDN VALUES (7001, 'D-1', 'C1');"
    )
    return con.execute(sql, {"doc_key": doc_key}).fetchall()


def test_a_null_key_gives_no_rows():
    assert _target_rows(None) == []


@pytest.mark.parametrize("typed", ["IV:abc", "DN:12x", "ABC123", "IV:", ""])
def test_a_hand_typed_non_numeric_key_gives_no_rows(typed):
    # Test line query accepts an operator-typed sample key; the CASE keeps a
    # non-digit tail away from the CAST (SQLite would cast 'abc' to 0 anyway,
    # so also pin that the tail reaching the CAST is NULL).
    assert _target_rows(typed) == []
    if typed[:3] not in ("IV:", "DN:"):
        return  # the LEFT() prefix test already drops it
    con = sqlite3.connect(":memory:")
    tail = con.execute(
        "SELECT CASE WHEN substr(?, 4, 20) NOT GLOB '*[^0-9]*' AND substr(?, 4, 20) <> '' "
        "THEN substr(?, 4, 20) END", (typed, typed, typed),
    ).fetchone()[0]
    assert tail is None or tail == ""


def test_a_real_key_finds_its_one_document_exactly_as_before():
    assert _target_rows("IV:123") == [("RI", 9001)]
    assert _target_rows("DN:123") == [("RD", 7001)]
    assert _target_rows("IV:124") == [("RI", 9002)]


# 3. backfill (frozen #397 text -> CAST text only)

def _frozen(company) -> str:
    return _FROZEN_TRY_CAST_KO_LINE_QUERY.replace("{database}", company.database_name)


def _new(company) -> str:
    return PRESET.line_query.replace("{database}", company.database_name)


def _stored(db, config_id) -> dict:  # noqa: F811
    db.expire_all()
    return db.get(AcEntityConfig, config_id).source_config


def _cfg(db, company, line_query=None) -> str:  # noqa: F811
    return _config(
        db, company, entity_type=KO,
        query=PRESET.header_query.replace("{database}", company.database_name),
        fingerprint=PRESET.fingerprint_query.replace("{database}", company.database_name),
        line_query=line_query if line_query is not None else _frozen(company),
    )


def _run(db, **kwargs) -> int:  # noqa: F811
    from modules.autocount.backfill import backfill_ar_knockoffs_null_key_line_query

    touched = backfill_ar_knockoffs_null_key_line_query(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


def test_the_backfill_frozen_text_matches_this_file():
    from modules.autocount.backfill import _TRY_CAST_KO_LINE_QUERY

    assert _TRY_CAST_KO_LINE_QUERY == _FROZEN_TRY_CAST_KO_LINE_QUERY


def test_a_frozen_line_query_is_rewritten(db):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_STOCK")
    config_id = _cfg(db, company)
    before = _stored(db, config_id)
    assert _run(db) == 1
    after = _stored(db, config_id)
    assert after["lineQuery"] == _new(company)
    assert after["query"] == before["query"]
    assert after["fingerprintQuery"] == before["fingerprintQuery"]
    assert after["connectionId"] == "conn-x"


def test_a_hand_edited_line_query_is_untouched_with_one_warning(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_HAND")
    # The owner's admin-UI workaround: CAST inside LEFT and SUBSTRING, TRY_CAST kept.
    hand = _frozen(company).replace("LEFT(:doc_key", "LEFT(CAST(:doc_key AS nvarchar(40))").replace(
        "SUBSTRING(:doc_key", "SUBSTRING(CAST(:doc_key AS nvarchar(40))"
    )
    config_id = _cfg(db, company, line_query=hand)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == hand
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_a_task_already_on_the_new_text_is_left_alone_quietly(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_NEW")
    config_id = _cfg(db, company, line_query=_new(company))
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == _new(company)
    assert not [r for r in caplog.records if config_id in r.getMessage()]


def test_a_second_run_changes_nothing(db):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_IDEM")
    _cfg(db, company)
    assert _run(db) == 1
    assert _run(db) == 0


def test_other_entities_are_never_touched(db):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_OTHER")
    config_id = _config(db, company, entity_type="invoice", line_query=_frozen(company))
    assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_SCOPE")
    config_id = _cfg(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "TRY_CAST" in _stored(db, config_id)["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "TRY_CAST" not in _stored(db, config_id)["lineQuery"]


def test_the_pass_does_not_commit(db):  # noqa: F811
    company = _company(db, "FAKE_DB_KON_NOCOMMIT")
    config_id = _cfg(db, company)
    from modules.autocount.backfill import backfill_ar_knockoffs_null_key_line_query

    backfill_ar_knockoffs_null_key_line_query(db, schema=None)
    db.rollback()
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


# 4. migration, manifest, update_tenant

def test_module_migration_0064_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0064_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == path.stem and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0063_autocount_gl_ar_notes"', text, re.M)
    assert "backfill_ar_knockoffs_null_key_line_query" in text


def test_the_manifest_is_at_least_0_36_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 36, 0)


@pytest.mark.parametrize("from_version,rewritten", [("0.35.0", True), ("0.36.0", False)])
def test_update_tenant_runs_the_pass_below_0_36_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_KON_UPD_{from_version.replace('.', '')}")
    config_id = _cfg(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    text = db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert ("TRY_CAST" not in text) is rewritten
