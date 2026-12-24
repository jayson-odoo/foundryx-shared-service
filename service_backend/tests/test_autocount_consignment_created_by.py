"""R594: the consignment feed sends who created the document (AutoCount
``Consignment.CreatedUserID``), and existing tasks send every consignment once more.
All rows are fake."""
from __future__ import annotations

import logging

import pytest

from app.models import DEFAULT_TENANT_ID
from modules.autocount.backfill import (
    _CREATED_BY_CONSIGNMENT_HEADER_QUERY,
    _PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY,
    backfill_consignment_created_by,
    backfill_consignment_transferred_qty,
)
from modules.autocount.canonical.documents import (
    CONSIGNMENT_CREATED_BY_MIN_CONTRACT,
    ENTITY_CANCEL_SALES_ORDER,
    ENTITY_CONSIGNMENT,
    CanonicalCancelSalesOrder,
    CanonicalConsignment,
    linked_document_ref,
)
from modules.autocount.models import AcEntityConfig, AcRowHash
from modules.autocount.presets import (
    CANCEL_PO_PRESET,
    CANCEL_SO_PRESET,
    CONSIGNMENT_PRESET,
    CONSIGNMENT_RETURN_PRESET,
)
from modules.autocount.sinks_sorento import ContractVersion
from tests.test_autocount_consignment_transferred_qty import (  # noqa: F401
    BOOK,
    _company,
    _config,
    _old,
    _raw,
    db,
)

NEW = ContractVersion(*CONSIGNMENT_CREATED_BY_MIN_CONTRACT)
OLD = ContractVersion(NEW.major, NEW.minor - 1)


def _record(login="CS1", model=CanonicalConsignment, entity=ENTITY_CONSIGNMENT):
    raw = {**_raw(), "CreatedUserID": login}
    return model(source_ref=linked_document_ref(entity, BOOK, 7001), doc_no="CG-1", source_record=raw)


def test_only_the_consignment_header_reads_the_creator():
    assert "h.CreatedUserID AS CreatedUserID" in CONSIGNMENT_PRESET.header_query
    for preset in (CANCEL_SO_PRESET, CANCEL_PO_PRESET, CONSIGNMENT_RETURN_PRESET):
        assert "CreatedUserID" not in preset.header_query


@pytest.mark.parametrize("login", ["CS1", None])
def test_a_crm_that_takes_it_gets_the_creator(login):
    assert _record(login).sink_payload(advertised_contract=NEW)["CreatedUserID"] == login


@pytest.mark.parametrize("advertised", [None, ContractVersion(2, 9), OLD])
def test_an_older_crm_gets_the_same_record_as_before(advertised):
    before = CanonicalConsignment(
        source_ref=linked_document_ref(ENTITY_CONSIGNMENT, BOOK, 7001), doc_no="CG-1", source_record=_raw()
    )
    assert _record().sink_payload(advertised_contract=advertised) == before.sink_payload(
        advertised_contract=advertised
    )


def test_no_other_linked_document_sends_it():
    record = _record(model=CanonicalCancelSalesOrder, entity=ENTITY_CANCEL_SALES_ORDER)
    assert "CreatedUserID" not in record.sink_payload(advertised_contract=NEW)


def test_the_frozen_text_is_todays_preset():
    assert _CREATED_BY_CONSIGNMENT_HEADER_QUERY == CONSIGNMENT_PRESET.header_query
    assert "CreatedUserID" not in _PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY


def _task(db, name, query=_PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY):  # noqa: F811
    company = _company(db, name)
    config = _config(
        db, company, query=query.replace("{database}", name),
        line_query=CONSIGNMENT_PRESET.line_query.replace("{database}", name),
        fingerprint_query=CONSIGNMENT_PRESET.fingerprint_query.replace("{database}", name),
    )
    # an operator's own pick of compared columns does not hold the new column back
    config.source_config = {**config.source_config, "comparedColumns": ["DocNo"]}
    for ref in ("1", "2"):
        for entity in (ENTITY_CONSIGNMENT, ENTITY_CANCEL_SALES_ORDER):
            db.add(AcRowHash(
                tenant_id=DEFAULT_TENANT_ID, company_id=company.id, entity_type=entity,
                source_ref=ref, row_hash="sent",
            ))
    db.commit()
    return company.id, config.id


def _hashes(db, company_id, entity=ENTITY_CONSIGNMENT):  # noqa: F811
    db.expire_all()
    rows = db.query(AcRowHash).filter_by(company_id=company_id, entity_type=entity).all()
    return [r.row_hash for r in rows]


def test_an_existing_task_reads_the_creator_and_sends_every_consignment_once(db):  # noqa: F811
    company_id, config_id = _task(db, "AED_CB")
    assert backfill_consignment_created_by(db, schema=None) == 1
    db.commit()
    hashes = _hashes(db, company_id)
    assert len(hashes) == 2 and "sent" not in hashes  # known still, so a delete is still seen
    assert _hashes(db, company_id, ENTITY_CANCEL_SALES_ORDER) == ["sent", "sent"]
    config = db.get(AcEntityConfig, config_id)
    assert config.source_config["query"] == CONSIGNMENT_PRESET.header_query.replace("{database}", "AED_CB")
    assert config.result_columns.count("CreatedUserID") == 1

    for row in db.query(AcRowHash).filter_by(company_id=company_id).all():
        row.row_hash = "sent"
    db.commit()
    assert backfill_consignment_created_by(db, schema=None) == 0
    assert _hashes(db, company_id) == ["sent", "sent"]


def test_a_customised_task_is_left_alone_and_named(db, caplog):  # noqa: F811
    query = _PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY + " WHERE h.DocNo LIKE 'CG-%'"
    company_id, config_id = _task(db, "AED_CB_OWN", query)
    with caplog.at_level(logging.WARNING):
        assert backfill_consignment_created_by(db, schema=None) == 0
    assert config_id in caplog.text and "CreatedUserID" in caplog.text
    assert _hashes(db, company_id) == ["sent", "sent"]


def test_the_oldest_task_passes_through_both_steps(db, caplog):  # noqa: F811
    config_id = _config(db, _company(db, "AED_CB_122"), **_old("AED_CB_122")).id
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            backfill_consignment_transferred_qty(db, schema=None)
            backfill_consignment_created_by(db, schema=None)
    db.expire_all()
    config = db.get(AcEntityConfig, config_id)
    assert config.source_config["query"] == CONSIGNMENT_PRESET.header_query.replace("{database}", "AED_CB_122")
    assert {"TransferedSum", "CreatedUserID"} <= set(config.result_columns)
    assert config_id not in caplog.text


@pytest.mark.parametrize("from_version,moved", [("0.37.0", True), ("0.38.0", False)])
def test_an_update_moves_the_task_once(db, from_version, moved):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    company_id, _config_id = _task(db, f"AED_CB_{moved}")
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    assert ("sent" not in _hashes(db, company_id)) is moved
