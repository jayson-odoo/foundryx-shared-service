"""SS-GL-JOURNALS-FEED prod fix 2 - the GL line query uses no TRY_ functions.

`TRY_CONVERT` raised SQL Server error 195 ("not a recognized built-in function
name") on an AutoCount database below compatibility level 110. Both month bounds
are now `CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS
date) END`: a NULL key (Test line query, Source-tab Save) never reaches the CAST,
and a YYYY-MM key gives the original part-A bounds. Alembic 0060 rewrites only
stored text still equal to the 0059 TRY_CONVERT text. All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from pathlib import Path

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import ENTITY_GL_JOURNAL_LINES
from modules.autocount.models import AcEntityConfig
from modules.autocount.presets import DOCUMENT_PRESETS

from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, _new, db  # noqa: F401

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]

_CASE = "CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key, '-01') AS date) END"
# The proven part-A / 0058 bound (real runs bind a YYYY-MM key into it).
_ORIGINAL_BOUND = "CAST(CONCAT(:doc_key, '-01') AS date)"

# The 0059-era stored text, FROZEN (origin/main b4f8f5d4 `_GL_LINE_QUERY`).
_FROZEN_0059_LINE_QUERY = "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, h.DocNo AS JournalNo, g.TransDate AS TransDate, g.AccNo AS AccNo, COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND g.TransDate >= TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23) AND g.TransDate < DATEADD(month, 1, TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)) ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey"


def _frozen(company) -> str:
    return _FROZEN_0059_LINE_QUERY.replace("{database}", company.database_name)


def _stored(db, config_id) -> dict:
    db.expire_all()
    return db.get(AcEntityConfig, config_id).source_config


def _cfg(db, company, line_query=None) -> str:
    new = _new(company)
    return _config(db, company, query=new["query"], fingerprint=new["fingerprintQuery"],
                   line_query=line_query if line_query is not None else _frozen(company))


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_gl_journal_case_key_line_query

    touched = backfill_gl_journal_case_key_line_query(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


# 1. guard: no TRY_ / SQL Server 2012+ functions in the GL line query

@pytest.mark.parametrize("name", ["TRY_CONVERT", "TRY_CAST", "TRY_PARSE", "FORMAT(", "IIF("])
def test_the_gl_line_query_uses_no_newer_functions(name):
    assert name not in PRESET.line_query.upper()


def test_the_gl_line_query_has_no_try_function_at_all():
    assert not re.search(r"\bTRY_", PRESET.line_query, re.I)


# SS-KNOCKOFFS-NULL-KEY - the same rule over EVERY preset query (the AR
# knock-off line query shipped TRY_CAST after this guard was GL-only). The
# bare-bound-param string-function guard lives in
# test_autocount_ar_knockoffs_null_key.py.
_EVERY_QUERY = [
    (entity, field, getattr(preset, field))
    for entity, preset in DOCUMENT_PRESETS.items()
    for field in ("header_query", "line_query", "fingerprint_query")
    if getattr(preset, field, None)
]


@pytest.mark.parametrize("entity,field,text", _EVERY_QUERY, ids=[f"{e}.{f}" for e, f, _ in _EVERY_QUERY])
def test_no_preset_query_uses_a_try_function(entity, field, text):
    assert not re.search(r"\bTRY_", text, re.I)


def test_both_month_bounds_use_the_case_guard():
    assert PRESET.line_query.count(_CASE) == 2
    assert f"g.TransDate >= {_CASE} " in PRESET.line_query
    assert f"g.TransDate < DATEADD(month, 1, {_CASE}) " in PRESET.line_query


def test_the_line_query_is_otherwise_the_0059_text():
    # SS-GL-FEED-520 (0061) since widened the live preset to the A/R notes; the
    # 0060 text it froze is still exactly the 0059 text with the CASE bounds.
    from modules.autocount.backfill import _PRE_AR_NOTES_GL_LINE_QUERY

    expected = _FROZEN_0059_LINE_QUERY.replace("TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)", _CASE)
    assert _PRE_AR_NOTES_GL_LINE_QUERY == expected


def test_the_line_query_still_passes_the_select_guard():
    from modules.autocount.sql_source.guard import assert_select_only

    assert_select_only(PRESET.line_query.replace("{database}", "FAKE_DB"))


# 2. behaviour of the bound expression

def _bound(doc_key):
    """Evaluate the CASE guard with the CAST swapped for the plain string the
    CAST receives (SQLite has no `date` type; SQL Server casts an ISO
    'YYYY-MM-DD' string to the same date)."""
    expr = _CASE.replace(":doc_key", "?").replace("CAST(CONCAT(?, '-01') AS date)", "(? || '-01')")
    con = sqlite3.connect(":memory:")
    return con.execute(f"SELECT {expr}", (doc_key, doc_key)).fetchone()[0]


def test_a_null_key_gives_a_null_bound_so_no_rows_and_no_cast():
    assert _bound(None) is None
    # the CAST sits only in the ELSE branch, after the NULL test
    assert _CASE.index("IS NULL THEN NULL") < _CASE.index("CAST(")


def test_a_yyyy_mm_key_gives_the_original_dates():
    assert _bound("2026-11") == "2026-11-01"
    assert _bound("2025-01") == "2025-01-01"
    assert f"ELSE {_ORIGINAL_BOUND} END" in _CASE


# 3. backfill (0059 text -> CASE text only)

def test_a_frozen_0059_line_query_is_rewritten(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_STOCK")
    config_id = _cfg(db, company)
    before = _stored(db, config_id)
    assert _run(db) == 1
    after = _stored(db, config_id)
    assert after["lineQuery"] == PRESET.line_query.replace("{database}", company.database_name)
    assert after["query"] == before["query"]
    assert after["fingerprintQuery"] == before["fingerprintQuery"]
    assert after["connectionId"] == "conn-x"


def test_a_hand_edited_line_query_is_untouched_with_one_warning(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_HAND")
    hand = _frozen(company).replace(
        "TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)",
        "CASE WHEN :doc_key IS NULL THEN NULL ELSE CAST(CONCAT(:doc_key,'-01') AS date) END",
    )
    config_id = _cfg(db, company, line_query=hand)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == hand
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "TRY_CONVERT(date" not in warnings[0].getMessage().split("Use", 1)[-1]


def test_a_task_already_on_the_case_text_is_left_alone_quietly(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_NEW")
    new = PRESET.line_query.replace("{database}", company.database_name)
    config_id = _cfg(db, company, line_query=new)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == new
    assert not [r for r in caplog.records if config_id in r.getMessage()]


def test_a_second_run_changes_nothing(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_IDEM")
    _cfg(db, company)
    assert _run(db) == 1
    assert _run(db) == 0


def test_other_entities_are_never_touched(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_OTHER")
    config_id = _config(db, company, entity_type="invoice", line_query=_frozen(company))
    assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_SCOPE")
    config_id = _cfg(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "TRY_CONVERT" in _stored(db, config_id)["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "TRY_CONVERT" not in _stored(db, config_id)["lineQuery"]


def test_the_pass_does_not_commit(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLC_NOCOMMIT")
    config_id = _cfg(db, company)
    from modules.autocount.backfill import backfill_gl_journal_case_key_line_query

    backfill_gl_journal_case_key_line_query(db, schema=None)
    db.rollback()
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


def test_the_backfill_frozen_text_matches_this_file():
    from modules.autocount.backfill import _TRY_CONVERT_GL_LINE_QUERY

    assert _TRY_CONVERT_GL_LINE_QUERY == _FROZEN_0059_LINE_QUERY


# 4. migration, manifest, update_tenant

def test_module_migration_0060_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0060_*.py"))
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == path.stem and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0059_autocount_gl_null_key"', text, re.M)
    assert "backfill_gl_journal_case_key_line_query" in text


def test_the_manifest_is_at_least_0_32_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 32, 0)


@pytest.mark.parametrize("from_version,rewritten", [("0.31.0", True), ("0.32.0", False)])
def test_update_tenant_runs_the_pass_below_0_32_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_GLC_UPD_{from_version.replace('.', '')}")
    config_id = _cfg(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    text = db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert ("TRY_CONVERT" not in text) is rewritten
