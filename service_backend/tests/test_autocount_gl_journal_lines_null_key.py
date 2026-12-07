"""SS-GL-JOURNALS-FEED urgent prod bug - the GL line query must survive a NULL :doc_key.

"Test line query" and saving the Source tab bind `:doc_key` NULL. On SQL Server
`CAST(CONCAT(NULL, '-01') AS date)` raises error 241; `TRY_CONVERT(date, ..., 23)`
gives NULL bounds -> zero rows. RED tests, written before the fix. All values are fake.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.canonical.documents import ENTITY_GL_JOURNAL_LINES
from modules.autocount.models import AcEntityConfig
from modules.autocount.presets import DOCUMENT_PRESETS

from tests.test_autocount_gl_journal_lines_prefixes import _company, _config, _new, db  # noqa: F401

GL = ENTITY_GL_JOURNAL_LINES
PRESET = DOCUMENT_PRESETS[GL]

# The 0058-era stored text, FROZEN (origin/main 32c6ba32 `_GL_LINE_QUERY`).
_FROZEN_0058_LINE_QUERY = "SELECT CONCAT(g.SourceKey, ':', g.GLDtlKey) AS LineRef, h.DocNo AS JournalNo, g.TransDate AS TransDate, g.AccNo AS AccNo, COALESCE(NULLIF(LTRIM(RTRIM(g.Description)), ''), h.Description) AS Description, COALESCE(g.HomeCR, 0) - COALESCE(g.HomeDR, 0) AS Amount FROM {database}.dbo.GLDTL AS g LEFT JOIN {database}.dbo.JE AS h ON h.DocKey = g.SourceKey WHERE g.SourceType = 'JE' AND g.TransDate >= CAST(CONCAT(:doc_key, '-01') AS date) AND g.TransDate < DATEADD(month, 1, CAST(CONCAT(:doc_key, '-01') AS date)) ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey"

_SAFE = "TRY_CONVERT(date, CONCAT(:doc_key, '-01'), 23)"


def _frozen(company) -> str:
    return _FROZEN_0058_LINE_QUERY.replace("{database}", company.database_name)


def _stored(db, config_id) -> dict:
    db.expire_all()
    return db.get(AcEntityConfig, config_id).source_config


def _cfg(db, company, line_query=None) -> str:
    new = _new(company)
    return _config(db, company, query=new["query"], fingerprint=new["fingerprintQuery"],
                   line_query=line_query if line_query is not None else _frozen(company))


def _run(db, **kwargs) -> int:
    from modules.autocount.backfill import backfill_gl_journal_null_safe_line_query

    touched = backfill_gl_journal_null_safe_line_query(db, schema=None, **kwargs)
    db.commit()
    db.expire_all()
    return touched


# 1. preset text

def test_the_frozen_text_is_the_old_preset_shape():
    assert "CAST(CONCAT(:doc_key" in _FROZEN_0058_LINE_QUERY
    assert _FROZEN_0058_LINE_QUERY != PRESET.line_query


def test_the_line_query_has_no_cast_concat():
    assert "CAST(CONCAT(" not in PRESET.line_query


def test_both_date_bounds_use_try_convert_style_23():
    assert PRESET.line_query.count(_SAFE) == 2


def test_the_line_query_still_binds_doc_key_and_passes_the_guard():
    from modules.autocount.sql_source.guard import assert_select_only

    assert ":doc_key" in PRESET.line_query
    assert_select_only(PRESET.line_query.replace("{database}", "FAKE_DB"))


# 2. shape (SQLite has no TRY_CONVERT)

def test_no_cast_argument_contains_doc_key():
    query = PRESET.line_query
    for match in re.finditer(r"CAST\(", query):
        depth, i = 1, match.end()
        while depth and i < len(query):
            depth += {"(": 1, ")": -1}.get(query[i], 0)
            i += 1
        assert ":doc_key" not in query[match.end():i], query[match.start():i]
    assert ":doc_key" in query


def test_the_month_window_is_otherwise_unchanged():
    assert "g.TransDate >= " in PRESET.line_query
    assert f"g.TransDate < DATEADD(month, 1, {_SAFE})" in PRESET.line_query
    assert "ORDER BY g.TransDate, g.SourceKey, g.GLDtlKey" in PRESET.line_query


# 3. backfill

def test_a_frozen_0058_line_query_is_rewritten(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_STOCK")
    config_id = _cfg(db, company)
    before = _stored(db, config_id)
    assert _run(db) == 1
    after = _stored(db, config_id)
    assert after["lineQuery"] == _new(company)["lineQuery"]
    assert after["query"] == before["query"]
    assert after["fingerprintQuery"] == before["fingerprintQuery"]
    assert after["connectionId"] == "conn-x"


def test_a_customised_line_query_is_untouched_with_one_warning(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_CUSTOM")
    custom = _frozen(company).replace("'JE'", "'JE' AND g.Foo = 1")
    config_id = _cfg(db, company, line_query=custom)
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == custom
    warnings = [r for r in caplog.records if config_id in r.getMessage() and r.levelno == logging.WARNING]
    assert len(warnings) == 1


def test_a_task_already_on_the_new_text_is_left_alone_quietly(db, caplog):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_NEW")
    config_id = _cfg(db, company, line_query=_new(company)["lineQuery"])
    with caplog.at_level(logging.WARNING, logger="foundryx.autocount"):
        assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == _new(company)["lineQuery"]
    assert not [r for r in caplog.records if config_id in r.getMessage()]


def test_a_second_run_changes_nothing(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_IDEM")
    _cfg(db, company)
    assert _run(db) == 1
    assert _run(db) == 0


def test_other_entities_are_never_touched(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_OTHER")
    config_id = _config(db, company, entity_type="invoice", line_query=_frozen(company))
    assert _run(db) == 0
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


def test_the_pass_scopes_to_one_tenant(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_SCOPE")
    config_id = _cfg(db, company)
    assert _run(db, tenant_id="some-other-tenant") == 0
    assert "CAST(CONCAT(" in _stored(db, config_id)["lineQuery"]
    assert _run(db, tenant_id=DEFAULT_TENANT_ID) >= 1
    assert "CAST(CONCAT(" not in _stored(db, config_id)["lineQuery"]


def test_the_pass_does_not_commit(db):  # noqa: F811
    company = _company(db, "FAKE_DB_GLN_NOCOMMIT")
    config_id = _cfg(db, company)
    from modules.autocount.backfill import backfill_gl_journal_null_safe_line_query

    backfill_gl_journal_null_safe_line_query(db, schema=None)
    db.rollback()
    assert _stored(db, config_id)["lineQuery"] == _frozen(company)


# 4. migration, manifest, update_tenant

def test_module_migration_0059_runs_the_pass():
    versions = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "alembic" / "versions"
    [path] = list(versions.glob("0059_*.py"))
    assert path.name == "0059_autocount_gl_null_key.py"
    text = path.read_text()
    revision = re.search(r'^revision: str = "([^"]+)"', text, re.M).group(1)
    assert revision == "0059_autocount_gl_null_key" and len(revision) <= 32
    assert re.search(r'^down_revision[^=]*= "0058_autocount_gl_prefixes"', text, re.M)
    assert "backfill_gl_journal_null_safe_line_query" in text


def test_the_manifest_is_at_least_0_31_0():
    manifest = Path(__file__).resolve().parents[1] / "modules" / "autocount" / "manifest.json"
    version = json.loads(manifest.read_text())["version"]
    assert tuple(int(p) for p in version.split(".")) >= (0, 31, 0)


@pytest.mark.parametrize("from_version,rewritten", [("0.30.0", True), ("0.31.0", False)])
def test_update_tenant_runs_the_pass_below_0_31_only(db, from_version, rewritten):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company = _company(db, f"FAKE_DB_GLN_UPD_{from_version.replace('.', '')}")
    config_id = _cfg(db, company)
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    db.expire_all()
    text = db.get(AcEntityConfig, config_id).source_config["lineQuery"]
    assert ("CAST(CONCAT(" not in text) is rewritten
