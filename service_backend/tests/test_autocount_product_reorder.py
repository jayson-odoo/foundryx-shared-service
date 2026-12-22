"""AutoCount item reorder level / reorder quantity on the product feed
(crew lane SS-ACCOUNT-NO job 2, partner of sorento-crm #3183).

RED before the implementation.

CRM contract (POST ingest/products, ``records[]``), fixed in sorento-crm #3183:
* ``reorder_level`` and ``reorder_qty``: a number, ``>= 0`` and ``<= 2147483647``,
  optional;
* key left out (or ``null``) changes nothing on the CRM; ``0`` is a value and
  IS sent; a decimal is sent as it is (the CRM rounds); a negative fails only
  that record.

So a blank AutoCount cell = key left out, never ``0``.

Out of scope here (waits on crew for the real source column names): the
preset rows on ``PRODUCT_HTTP_PRESET`` and the backfill for existing tasks.
These tests therefore build their own mapping rows with a neutral source
column name, exactly as an operator would add them on the Mapping tab.
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, List, Optional

import pytest

from modules.autocount.canonical.masters import ENTITY_PRODUCT, CanonicalProduct
from modules.autocount.mapping import MappingEngine, MappingRow, flat_profile
from modules.autocount.mapping_catalog import accepted_field_names, accepted_fields
from modules.autocount.sync import compute_diff

FIELDS = ("reorder_level", "reorder_qty")
SOURCE = {"reorder_level": "SrcReorderLevel", "reorder_qty": "SrcReorderQty"}
INT_MAX = 2147483647


def _engine(*, transform: str = "decimal", map_reorder: bool = True) -> MappingEngine:
    rows: List[MappingRow] = [
        MappingRow(source_path="ItemCode", canonical_field="code", transform="string",
                   is_required=True),
        MappingRow(source_path="Description", canonical_field="name", transform="string"),
        MappingRow(source_path="IsActive", canonical_field="is_active", transform="t_f_bool"),
    ]
    if map_reorder:
        rows += [
            MappingRow(source_path=SOURCE[f], canonical_field=f, transform=transform)
            for f in FIELDS
        ]
    return MappingEngine(
        rows, entity_type=ENTITY_PRODUCT,
        profile=flat_profile(ENTITY_PRODUCT, ["ItemCode"]),
        database_name="BOOK",
    )


def _raw(level: Any = 5, qty: Any = 20, **extra: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {"ItemCode": "ITEM1", "Description": "BASIN", "IsActive": "T",
                           SOURCE["reorder_level"]: level, SOURCE["reorder_qty"]: qty}
    row.update(extra)
    return row


def _payload(raw: Dict[str, Any], **engine_kw: Any) -> Dict[str, Any]:
    mapped = _engine(**engine_kw).map_document(raw)
    assert mapped.ok, [e.message() for e in mapped.errors]
    return mapped.record.sink_payload()


# ═════════════════════════ catalog / save guard ═════════════════════════════


@pytest.mark.parametrize("field", FIELDS)
def test_field_is_a_sink_field(field):
    assert field in CanonicalProduct.SINK_FIELDS


@pytest.mark.parametrize("field", FIELDS)
def test_mapping_catalog_offers_the_field_for_product(field):
    """mapping_catalog SORENTO_FIELDS -> the "Sorento field" list AND the save
    guard's ``accepted_field_names`` (company_service.save_mapping)."""
    assert field in accepted_field_names(ENTITY_PRODUCT)


@pytest.mark.parametrize("field", FIELDS)
def test_field_is_optional_in_the_catalog(field):
    defs = {d.field: d for d in accepted_fields(ENTITY_PRODUCT)}
    assert defs[field].required is False


def test_reorder_fields_sit_after_cost_price_before_is_active():
    fields = CanonicalProduct.SINK_FIELDS
    assert fields.index("reorder_level") == fields.index("cost_price") + 1
    assert fields.index("reorder_qty") == fields.index("reorder_level") + 1
    assert fields[-1] == "is_active"


# ═════════════════════════ values on the wire ═══════════════════════════════


@pytest.mark.parametrize("transform", ["decimal", "string"])
def test_whole_numbers_are_sent_as_json_numbers(transform):
    payload = _payload(_raw(level=5, qty="20"), transform=transform)
    assert payload["reorder_level"] == 5 and type(payload["reorder_level"]) is int
    assert payload["reorder_qty"] == 20 and type(payload["reorder_qty"]) is int


@pytest.mark.parametrize("transform", ["decimal", "string"])
def test_zero_is_a_value_and_is_sent(transform):
    payload = _payload(_raw(level=0, qty="0.00"), transform=transform)
    assert payload["reorder_level"] == 0
    assert payload["reorder_qty"] == 0


@pytest.mark.parametrize("transform", ["decimal", "string"])
@pytest.mark.parametrize("blank", [None, "", "   "])
def test_blank_cell_leaves_the_key_out_never_zero(transform, blank):
    payload = _payload(_raw(level=blank, qty=blank), transform=transform)
    for field in FIELDS:
        assert field not in payload


def test_missing_source_column_leaves_the_key_out():
    raw = {"ItemCode": "ITEM1", "Description": "BASIN", "IsActive": "T"}
    payload = _payload(raw)
    for field in FIELDS:
        assert field not in payload


@pytest.mark.parametrize("transform", ["decimal", "string"])
def test_decimal_is_sent_as_it_is(transform):
    """The CRM rounds; the ESB never does."""
    payload = _payload(_raw(level="2.5", qty=Decimal("12.75")), transform=transform)
    assert payload["reorder_level"] == 2.5
    assert payload["reorder_qty"] == 12.75
    assert isinstance(payload["reorder_level"], float)


def test_trailing_zero_decimal_is_a_whole_number():
    payload = _payload(_raw(level="10.00000000", qty=Decimal("3.0")))
    assert payload["reorder_level"] == 10 and type(payload["reorder_level"]) is int
    assert payload["reorder_qty"] == 3 and type(payload["reorder_qty"]) is int


def test_payload_survives_a_json_round_trip_as_numbers():
    text = json.dumps(_payload(_raw(level=7, qty="1.5")))
    back = json.loads(text)
    assert back["reorder_level"] == 7 and back["reorder_qty"] == 1.5


@pytest.mark.parametrize("transform", ["decimal", "string"])
@pytest.mark.parametrize("field", FIELDS)
def test_text_that_is_not_a_number_fails_that_item_only(transform, field):
    """Same as ``list_price`` / ``cost_price`` today: the item fails mapping
    with an error naming the problem, nothing half-formed is sent for it, and
    the next item maps normally."""
    engine = _engine(transform=transform)
    bad = engine.map_document(_raw(**{SOURCE[field]: "abc"}))
    assert not bad.ok
    assert any("abc" in e.message() for e in bad.errors)
    good = engine.map_document(_raw())
    assert good.ok


@pytest.mark.parametrize("field", FIELDS)
def test_negative_fails_that_item_only(field):
    engine = _engine()
    bad = engine.map_document(_raw(**{SOURCE[field]: -1}))
    assert not bad.ok
    assert engine.map_document(_raw()).ok


@pytest.mark.parametrize("field", FIELDS)
def test_cap_is_the_crm_int_max(field):
    engine = _engine()
    assert engine.map_document(_raw(**{SOURCE[field]: INT_MAX})).ok
    assert not engine.map_document(_raw(**{SOURCE[field]: INT_MAX + 1})).ok


# ═════════════════════════ no change for tasks that do not map them ═════════


def _today_payload(raw: Dict[str, Any]) -> Dict[str, Any]:
    """What a product task with no reorder rows sends."""
    return _payload(raw, map_reorder=False)


def test_task_without_reorder_rows_sends_todays_payload():
    raw = _raw(level=5, qty=20)
    payload = _today_payload(raw)
    assert payload == {"source_ref": "BOOK:ITEM1", "code": "ITEM1", "name": "BASIN",
                       "is_active": True}


def test_unmapped_task_canonical_has_no_diff_against_a_pre_change_canonical():
    """``sync._stage`` skips an unchanged item only when the source hash did
    not move AND ``compute_diff(last_pushed.canonical_json, canonical)`` is
    empty. A canonical stored before this change has no reorder keys at all;
    today's canonical for an unmapped task carries them as ``None``. That must
    NOT read as a change, or every item is re-sent on the next reconcile."""
    mapped = _engine(map_reorder=False).map_document(_raw())
    canonical = mapped.record.comparable()
    before = {k: v for k, v in canonical.items() if k not in FIELDS}
    assert compute_diff(before, canonical) == {}


def test_blank_cells_on_a_mapped_task_are_no_diff_either():
    mapped = _engine().map_document(_raw(level=None, qty=""))
    canonical = mapped.record.comparable()
    before = {k: v for k, v in canonical.items() if k not in FIELDS}
    assert compute_diff(before, canonical) == {}


def test_after_mapping_a_value_is_a_diff_so_the_item_is_sent_once():
    mapped = _engine().map_document(_raw(level=5, qty=0))
    canonical = mapped.record.comparable()
    before = {k: v for k, v in canonical.items() if k not in FIELDS}
    diff = compute_diff(before, canonical)
    assert set(diff) == set(FIELDS)
    assert diff["reorder_level"] == {"from": None, "to": 5}
    assert diff["reorder_qty"] == {"from": None, "to": 0}


def test_second_identical_run_is_no_diff():
    first = _engine().map_document(_raw(level=5, qty="1.5")).record.comparable()
    second = _engine().map_document(_raw(level=5, qty="1.5")).record.comparable()
    assert compute_diff(first, second) == {}
