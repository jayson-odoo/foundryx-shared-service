"""PO-FURTHER-DESC - line notes safe to switch on, and a note-only edit re-sends.

AC keys: documentation/plans/autocount/po-further-desc.md. All values are fake.
"""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount import sinks_sorento
from modules.autocount.bootstrap import update_tenant
from modules.autocount.canonical.documents import (
    ENTITY_PURCHASE_ORDER,
    ENTITY_SALES_ORDER,
    ENTITY_SHIPPING_ORDER,
    CanonicalPurchaseOrder,
)
from modules.autocount.models import AcDocFingerprint, AcEntityConfig
from modules.autocount.presets import PO_PRESET, SO_PRESET, SPO_PRESET
from modules.autocount.sinks_sorento import SorentoSink
from modules.autocount.sql_source.guard import assert_select_only
from tests.test_autocount_further_desc_send import AT_GATE, FIELD, _company, _po_line, _task, db  # noqa: F401

KB = 1024


def _po(ref, notes):
    return CanonicalPurchaseOrder(
        source_ref=ref, po_number=ref, status="open",
        lines=[_po_line(further_description_rtf=n).model_copy(update={"source_ref": f"{ref}:{i}"}) for i, n in enumerate(notes)],
    )


def _sink(seen):
    def handle(request):
        seen.append(request)
        refs = [r["source_ref"] for r in json.loads(request.content)["records"]]
        return httpx.Response(200, json={
            "summary": {"total": len(refs)},
            "records": [{"source_ref": r, "outcome": "created"} for r in refs],
            "results": [{"source_ref": r, "status": "created"} for r in refs],
        })

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_PURCHASE_ORDER, company_code="ABC",
                       contract_version=2, transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = AT_GATE
    return sink


def _sent_lines(request):
    [record] = json.loads(request.content)["records"]
    return record["lines"]


# ── AC-1: one document never outgrows one request ────────────────────────────


def test_the_document_cap_is_20_mib():
    assert sinks_sorento.FURTHER_DESC_DOC_MAX_BYTES == 20 * 1024 * 1024


def test_over_the_document_cap_only_the_largest_notes_are_left_out(monkeypatch, caplog):
    monkeypatch.setattr(sinks_sorento, "FURTHER_DESC_DOC_MAX_BYTES", 100 * KB)
    seen = []
    with caplog.at_level(logging.WARNING):
        _sink(seen).write_batch([_po("PO-1", ["a" * 40 * KB, "b" * 90 * KB, "c" * 30 * KB, None])], request_id="t")
    [request] = seen
    lines = _sent_lines(request)
    assert [len(line[FIELD]) if line.get(FIELD) else None for line in lines] == [40 * KB, None, 30 * KB, None]
    assert FIELD not in lines[1], "left out, never null: the CRM keeps its copy"
    assert FIELD in lines[3], "a cleared note is still an explicit null"
    assert all(line["qty_ordered"] is not None for line in lines)
    [warning] = [r.getMessage() for r in caplog.records if "PO-1" in r.getMessage()]
    assert "bbbb" not in warning


def test_the_cap_counts_the_bytes_as_sent(monkeypatch):
    """A backslash is two bytes in JSON, and RTF is full of them."""
    monkeypatch.setattr(sinks_sorento, "FURTHER_DESC_DOC_MAX_BYTES", 100 * KB)
    seen = []
    _sink(seen).write_batch([_po("PO-1", ["\\" * 60 * KB])], request_id="t")
    assert FIELD not in _sent_lines(seen[0])[0]


def test_under_the_cap_every_note_is_sent():
    seen = []
    _sink(seen).write_batch([_po("PO-1", ["a" * 40 * KB, "b" * 90 * KB])], request_id="t")
    assert [len(line[FIELD]) for line in _sent_lines(seen[0])] == [40 * KB, 90 * KB]


# ── AC-2: the dry run is split like the push ────────────────────────────────


def test_a_dry_run_is_split_by_note_size(monkeypatch):
    monkeypatch.setattr(sinks_sorento, "FURTHER_DESC_RTF_CHUNK_BYTES", 100 * KB)
    docs = [_po(f"PO-{i}", ["a" * 60 * KB]) for i in range(3)]
    pushed, dry = [], []
    _sink(pushed).write_batch(docs, request_id="t")
    result = _sink(dry).dry_run(docs)
    assert len(pushed) == len(dry) == 3
    assert [p.source_ref for p in result.predictions] == ["PO-0", "PO-1", "PO-2"]


# ── AC-3: the line check reads the notes ─────────────────────────────────────

NOTE_BYTES = "SUM(CAST(DATALENGTH(d.FurtherDescription) AS bigint)) AS NoteBytes"
NOTE_SUM = (
    "CHECKSUM_AGG(CASE WHEN DATALENGTH(d.FurtherDescription) <= 8000 THEN "
    "BINARY_CHECKSUM(d.DtlKey, CAST(d.FurtherDescription AS varbinary(8000))) END) AS NoteSum"
)


@pytest.mark.parametrize("preset", [SO_PRESET, PO_PRESET])
def test_the_line_check_reads_the_notes(preset):
    query = preset.fingerprint_query
    assert NOTE_BYTES in query and NOTE_SUM in query
    assert query.index("NoteSum") < query.index(" FROM {database}")
    assert query.endswith("GROUP BY d.DocKey")
    assert_select_only(query)


def test_the_spo_line_check_is_unchanged():
    assert "FurtherDescription" not in SPO_PRESET.fingerprint_query


# ── AC-4: existing tasks move over ───────────────────────────────────────────


def _stored(db, database, entity, fingerprint):
    company = _company(db, database)
    config = _task(db, company, entity, "SELECT 1")
    config.source_config = {**config.source_config, "fingerprintQuery": fingerprint.replace("{database}", database)}
    db.add(AcDocFingerprint(
        tenant_id=company.tenant_id, company_id=company.id, entity_type=entity,
        source_ref="D1", fingerprint="old",
    ))
    db.commit()
    return company, config.id


def _state(db, company, config_id):
    db.expire_all()
    kept = db.query(AcDocFingerprint).filter(AcDocFingerprint.company_id == company.id).count()
    return db.get(AcEntityConfig, config_id).source_config["fingerprintQuery"], kept


def _frozen(entity):
    from modules.autocount.backfill import _PRE_NOTES_FINGERPRINT_QUERIES

    return _PRE_NOTES_FINGERPRINT_QUERIES[entity]


def _backfill(db, **kw):
    from modules.autocount.backfill import backfill_line_notes_fingerprint

    return backfill_line_notes_fingerprint(db, schema=None, **kw)


_BOTH = [(ENTITY_SALES_ORDER, SO_PRESET), (ENTITY_PURCHASE_ORDER, PO_PRESET)]


@pytest.mark.parametrize("entity, preset", _BOTH)
def test_a_preset_task_moves_over_and_its_stored_checks_reset(db, entity, preset):
    company, config_id = _stored(db, "AED_FP", entity, _frozen(entity))
    assert _backfill(db) == 1
    assert _state(db, company, config_id) == (preset.fingerprint_query.replace("{database}", "AED_FP"), 0)
    assert _backfill(db) == 0


def test_a_hand_edited_check_is_left_alone_with_one_warning(db, caplog):
    company, config_id = _stored(db, "AED_FP", ENTITY_PURCHASE_ORDER, "SELECT DocKey FROM mine")
    with caplog.at_level(logging.WARNING):
        assert _backfill(db) == 0
    assert _state(db, company, config_id) == ("SELECT DocKey FROM mine", 1)
    assert len([r for r in caplog.records if config_id in r.getMessage()]) == 1


def test_the_frozen_po_text_is_the_one_spo_still_uses():
    assert _frozen(ENTITY_PURCHASE_ORDER) == SPO_PRESET.fingerprint_query


def test_an_spo_task_is_never_touched(db):
    company, config_id = _stored(db, "AED_FP", ENTITY_SHIPPING_ORDER, SPO_PRESET.fingerprint_query)
    assert _backfill(db) == 0
    assert _state(db, company, config_id)[1] == 1


def test_another_tenant_is_skipped_when_scoped(db):
    _stored(db, "AED_FP", ENTITY_PURCHASE_ORDER, _frozen(ENTITY_PURCHASE_ORDER))
    assert _backfill(db, tenant_id="tenant-other") == 0


@pytest.mark.parametrize("from_version, moved", [("0.38.0", True), ("0.39.0", False)])
def test_a_module_update_moves_it_once(db, from_version, moved):
    company, config_id = _stored(db, "AED_FP", ENTITY_PURCHASE_ORDER, _frozen(ENTITY_PURCHASE_ORDER))
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    assert ("NoteSum" in _state(db, company, config_id)[0]) is moved


# ── AC-5: the switch is a saved setting of the Sorento connection ────────────


def test_the_sorento_connection_form_offers_the_switch_and_it_starts_off():
    from modules.autocount.sorento_provider import SorentoProvider

    [field] = [f for f in SorentoProvider().fields() if f["key"] == "sendLineNotes"]
    assert field["type"] == "select" and field["required"] is False
    assert [o["value"] for o in field["options"]] == ["off", "on"]
    assert field["effectiveValue"] == "off"


def test_no_server_setting_turns_the_line_notes_on():
    from pathlib import Path

    from app.config import Settings

    assert "autocount_sink_line_notes" not in Settings.model_fields
    root = Path(__file__).resolve().parents[2]
    for name in (".github/workflows/deploy.yml", "docker-compose.yml", "DEPLOY.md", "service_backend/.env.example"):
        assert "AUTOCOUNT_SINK_LINE_NOTES" not in (root / name).read_text(encoding="utf-8"), name
