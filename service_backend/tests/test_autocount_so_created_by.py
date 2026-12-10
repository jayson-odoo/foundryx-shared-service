"""ASK-CS-AC-SS - the SO feed sends who CREATED the order (phase 2 of Ask CS,
partner of the CRM lane ASK-CS-AC-CRM).

``created_by`` = AutoCount ``SO.CreatedUserID`` (the ``created_user_id``
mapping target the header query already selects since 0057), trimmed, case
kept, blank -> null. Unlike ``modified_by`` it does not move when someone
else saves the SO. ``modified_by`` is unchanged by this lane.

Contract-gated: sent only on a v2 connection to a CRM that ADVERTISES
contract >= 2.22 (``CREATED_BY_MIN_CONTRACT``), so an older CRM never sees
the key. On a 2.22 CRM the key is always present (``None`` when unknown).
Every path that pushes an SO (live sync, backfill, Repush) builds the wire
body through ``SorentoSink`` -> ``CanonicalSalesOrder.sink_payload``, so a
Repush re-sends it. All values are fake.
"""
from __future__ import annotations

import json
from typing import List

import httpx
import pytest

from modules.autocount.canonical.documents import (
    CREATED_BY_MIN_CONTRACT,
    ENTITY_SALES_ORDER,
    CanonicalSalesOrder,
    advertises_created_by,
)
from modules.autocount.sinks_sorento import (
    CREATED_BY_CONTRACT_VERSION,
    ContractVersion,
    SorentoSink,
)

from tests.test_autocount_so_modified_by import _ABSENT, _so

NEW = ContractVersion(2, 22)
OLD = ContractVersion(2, 21)


def _wire(record: CanonicalSalesOrder, advertised=NEW, contract_version: int = 2) -> dict:
    return record.sink_payload(contract_version=contract_version, advertised_contract=advertised)


# 1 - the creator goes out next to an unchanged modified_by.
def test_created_by_is_the_creating_user_and_modified_by_is_unchanged():
    payload = _wire(_so("ADMIN", "CS1"))
    assert payload["created_by"] == "CS1"
    assert payload["modified_by"] == "ADMIN"


# 2 - blank creator -> null; modified_by keeps its own rule.
@pytest.mark.parametrize("created", [None, "", "   ", _ABSENT])
def test_a_blank_creator_is_null(created):
    payload = _wire(_so("ADMIN", created))
    assert "created_by" in payload and payload["created_by"] is None
    assert payload["modified_by"] == "ADMIN"


def test_no_user_at_all_sends_null_created_by_and_no_modified_by():
    payload = _wire(_so(None, None))
    assert payload["created_by"] is None
    assert "modified_by" not in payload


# 3 - trimmed, case kept.
def test_the_creator_is_trimmed_and_keeps_its_case():
    assert _wire(_so(None, "  cs1 "))["created_by"] == "cs1"
    assert _wire(_so(None, " Cs1\t"))["created_by"] == "Cs1"


def test_the_property_matches_the_wire():
    assert _so("ADMIN", " CS1 ").created_by == "CS1"
    assert _so("ADMIN", "  ").created_by is None


# 5 - an older CRM (or a v1 connection) never sees the key.
@pytest.mark.parametrize("advertised", [None, ContractVersion(1, 9), ContractVersion(2, 20), OLD])
def test_an_older_crm_gets_todays_payload(advertised):
    payload = _wire(_so("ADMIN", "CS1"), advertised=advertised)
    assert "created_by" not in payload
    assert payload["modified_by"] == "ADMIN"


def test_a_v1_connection_never_gets_it():
    assert "created_by" not in _wire(_so("ADMIN", "CS1"), contract_version=1)


def test_the_new_key_is_the_only_difference_on_a_new_crm():
    old = _wire(_so("ADMIN", "CS1"), advertised=OLD)
    new = _wire(_so("ADMIN", "CS1"), advertised=NEW)
    assert {k: v for k, v in new.items() if k != "created_by"} == old


def test_the_gate_is_2_22():
    assert CREATED_BY_MIN_CONTRACT == (2, 22)
    assert CREATED_BY_CONTRACT_VERSION == ContractVersion(2, 22)
    assert advertises_created_by(NEW) and not advertises_created_by(OLD)
    assert not advertises_created_by(None)


def test_the_source_keys_never_go_on_the_wire():
    payload = _wire(_so("ADMIN", "CS1"))
    assert "created_user_id" not in payload and "last_modified_user_id" not in payload


def test_created_by_survives_the_staged_json_round_trip():
    record = _so("ADMIN", "CS1")
    again = CanonicalSalesOrder.model_validate(json.loads(record.model_dump_json()))
    assert _wire(again)["created_by"] == "CS1"


# 4 + 6 - through the real sink (the one path live sync, backfill and Repush
# all push through), each book carries its own creator.
def _sink(company_code: str, requests: List[httpx.Request], advertised=NEW) -> SorentoSink:
    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = json.loads(request.content)
        return httpx.Response(200, json={
            "results": [{"source_ref": r["source_ref"], "status": "created"} for r in body["records"]],
        })

    sink = SorentoSink(base_url="http://x", api_key="k", entity_type=ENTITY_SALES_ORDER,
                       company_code=company_code, contract_version=2,
                       transport=httpx.MockTransport(handle))
    sink.advertised_contract_version = advertised
    return sink


def test_each_book_sends_its_own_creator_through_the_sink():
    sent = {}
    for book, creator in (("BOOK_A", "CS1"), ("BOOK_B", "CS2")):
        requests: List[httpx.Request] = []
        [result] = _sink(book, requests).write_batch([_so("ADMIN", creator)], request_id="t")
        assert result.delivered is True
        body = json.loads(requests[0].content)
        [record] = body["records"]
        sent[body.get("companyCode")] = (record["created_by"], record["modified_by"])
    assert sent == {"BOOK_A": ("CS1", "ADMIN"), "BOOK_B": ("CS2", "ADMIN")}


def test_the_sink_leaves_an_older_crm_alone():
    requests: List[httpx.Request] = []
    _sink("BOOK_A", requests, advertised=OLD).write_batch([_so("ADMIN", "CS1")], request_id="t")
    [record] = json.loads(requests[0].content)["records"]
    assert "created_by" not in record and record["modified_by"] == "ADMIN"
