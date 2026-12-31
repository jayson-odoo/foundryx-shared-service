"""R594: the consignment feed sends who created the document (AutoCount
``Consignment.CreatedUserID``), and existing tasks send every consignment once more.
All rows are fake."""
from __future__ import annotations

import logging

import pytest
import sqlalchemy as sa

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
from modules.autocount.models import AcEntityConfig
from modules.autocount.presets import (
    CANCEL_PO_PRESET,
    CANCEL_SO_PRESET,
    CONSIGNMENT_PRESET,
    CONSIGNMENT_RETURN_PRESET,
    CREATED_BY_OPTIONAL_COLUMN,
)
from modules.autocount.sinks_sorento import ContractVersion
from modules.autocount.sql_source.guard import assert_select_only
from modules.autocount.sql_source.hashing import compared_columns_for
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
    assert f"{CREATED_BY_OPTIONAL_COLUMN} AS CreatedUserID, " in CONSIGNMENT_PRESET.header_query
    for preset in (CANCEL_SO_PRESET, CANCEL_PO_PRESET, CONSIGNMENT_RETURN_PRESET):
        assert "CreatedUserID" not in preset.header_query


@pytest.mark.parametrize("columns,row,expected", [
    ("DocKey INT, CreatedUserID TEXT", "(1, 'CS1')", "CS1"),
    ("DocKey INT, CreatedUserID TEXT", "(1, NULL)", None),
    ("DocKey INT", "(1)", None),
])
def test_a_book_without_the_column_still_reads_with_an_empty_creator(columns, row, expected):
    """The real expression, run. The debtor has a `CreatedUserID` too: it must never fill in."""
    expression = CREATED_BY_OPTIONAL_COLUMN.replace("{database}.dbo.", "")
    with sa.create_engine("sqlite://").connect() as conn:
        conn.execute(sa.text(f"CREATE TABLE Consignment ({columns})"))
        conn.execute(sa.text("CREATE TABLE Debtor (DocKey INT, CreatedUserID TEXT)"))
        conn.execute(sa.text(f"INSERT INTO Consignment VALUES {row}"))
        conn.execute(sa.text("INSERT INTO Debtor VALUES (1, 'NOT-THE-CREATOR')"))
        rows = conn.execute(sa.text(
            f"SELECT h.DocKey, {expression} AS CreatedUserID "
            "FROM Consignment AS h LEFT JOIN Debtor AS c ON c.DocKey = h.DocKey"
        )).all()
    assert [tuple(r) for r in rows] == [(1, expected)]


def test_the_whole_query_passes_the_read_only_guard():
    assert_select_only(CONSIGNMENT_PRESET.header_query.replace("{database}", "AED_CB_122"))


def test_no_text_names_the_column_on_the_header_directly():
    """`h.CreatedUserID` fails the whole read of a book that does not have the column."""
    assert "h.CreatedUserID" not in CONSIGNMENT_PRESET.header_query
    assert "h.CreatedUserID" not in _CREATED_BY_CONSIGNMENT_HEADER_QUERY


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


def _task(db, name, query=_PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY, compared=()):  # noqa: F811
    company = _company(db, name)
    config = _config(
        db, company, query=query.replace("{database}", name),
        line_query=CONSIGNMENT_PRESET.line_query.replace("{database}", name),
        fingerprint_query=CONSIGNMENT_PRESET.fingerprint_query.replace("{database}", name),
    )
    config.source_config = {**config.source_config, "comparedColumns": list(compared)}
    db.commit()
    return company.id, config.id


def _compared(db, config_id):  # noqa: F811
    """The columns a run hashes. A new one changes the hash of every document, so each goes once."""
    db.expire_all()
    config = db.get(AcEntityConfig, config_id)
    return compared_columns_for(
        configured=config.source_config["comparedColumns"], result_columns=config.result_columns,
        key_columns=config.source_config["keyColumns"],
    )


@pytest.mark.parametrize("picked", [(), ("DocNo",)])
def test_an_existing_task_reads_the_creator_and_sends_every_consignment_once(db, picked):  # noqa: F811
    """Also when an operator picked the compared columns: the pick gains the new one."""
    _company_id, config_id = _task(db, "AED_CB", compared=picked)
    before = _compared(db, config_id)
    assert backfill_consignment_created_by(db, schema=None) == 1
    db.commit()
    assert _compared(db, config_id) == sorted([*before, "CreatedUserID"])
    config = db.get(AcEntityConfig, config_id)
    assert config.source_config["query"] == CONSIGNMENT_PRESET.header_query.replace("{database}", "AED_CB")
    assert config.result_columns.count("CreatedUserID") == 1
    assert backfill_consignment_created_by(db, schema=None) == 0


def test_a_customised_task_is_left_alone_and_named(db, caplog):  # noqa: F811
    query = _PRE_CREATED_BY_CONSIGNMENT_HEADER_QUERY + " WHERE h.DocNo LIKE 'CG-%'"
    _company_id, config_id = _task(db, "AED_CB_OWN", query)
    with caplog.at_level(logging.WARNING):
        assert backfill_consignment_created_by(db, schema=None) == 0
    assert config_id in caplog.text and "CreatedUserID" in caplog.text
    assert "CreatedUserID" not in _compared(db, config_id)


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


@pytest.mark.parametrize("from_version,moved", [("0.38.0", True), ("0.39.0", False)])
def test_an_update_moves_the_task_once(db, from_version, moved):  # noqa: F811
    from modules.autocount.bootstrap import update_tenant

    _company_id, config_id = _task(db, f"AED_CB_{moved}")
    update_tenant(db, DEFAULT_TENANT_ID, from_version)
    db.commit()
    assert ("CreatedUserID" in _compared(db, config_id)) is moved
