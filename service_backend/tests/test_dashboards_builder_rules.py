"""Builder rules red tests (crew s13/s14): R1 assume and state, R2 add, don't change.

Understanding stays in the model: nothing here checks keywords in code. We check what reaches the model
(system text, tool schema) and the scripted behaviour through the stub.
"""
from __future__ import annotations

import copy

import pytest

from app.ai.stub import stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import OWNER, add_op, f1_spec, f1_tiles, ops_out, turn, without_id

ASSUME_REPLY = "Showing invoiced sales by month - tell me if you meant orders."
SALES_BY_MONTH = {"title": "Sales by month", "show": "bar",
                  "source": {"kind": "query", "spec": {
                      "entity": "billing_document", "group_by": [{"field": "doc_date", "bucket": "month"}],
                      "aggregates": [{"fn": "sum", "field": "sales_amount"}]}}}


def rules():
    from modules.dashboards.services import builder_prompt as bp

    return bp.RULE_ASSUME_AND_STATE, bp.RULE_ADD_DONT_CHANGE


def system_of(llm, call):
    return str(llm.calls[call].get("system", ""))


def ok(res):
    assert res.status_code == 200, res.text
    return res.json()


# -- 1. both rules reach the model on every call ----------------------------------------------------

def test_rule_constants_exist_and_say_what_they_must():
    r1, r2 = rules()
    assert isinstance(r1, str) and r1.strip() and isinstance(r2, str) and r2.strip()
    assert "assum" in r1.lower() and "reply" in r1.lower()
    assert "existing" in r2.lower()
    for r in (r1, r2):
        assert "\u2014" not in r and "\u2013" not in r


def test_first_call_system_text_contains_both_rules(client, dash, llm):
    r1, r2 = rules()
    with stub_fixtures(ops_out("ok")):
        ok(turn(client, dash.sorento, OWNER, "sales"))
    assert r1 in system_of(llm, 0) and r2 in system_of(llm, 0)


def test_retry_call_system_text_contains_both_rules(client, dash, llm):
    r1, r2 = rules()
    bad = {"draw": "line", "title": "x"}
    with stub_fixtures(ops_out("a", add_op(bad)), ops_out("b", add_op(bad))):
        turn(client, dash.sorento, OWNER, "sales")
    assert llm.n == 2
    for call in (0, 1):
        assert r1 in system_of(llm, call) and r2 in system_of(llm, call), call


# -- 2. the reply field asks for the one-line assumption -------------------------------------------

def test_output_schema_reply_description_asks_for_the_assumption(client, dash, llm):
    with stub_fixtures(ops_out("ok")):
        ok(turn(client, dash.sorento, OWNER, "sales"))
    reply = llm.calls[0]["output_schema"]["properties"]["reply"]
    assert "assum" in str(reply.get("description", "")).lower(), reply


# -- 3. scripted happy path: an ask adds, existing charts untouched --------------------------------

def test_new_ask_adds_a_chart_and_leaves_the_existing_two_byte_identical(client, dash):
    draft = f1_spec("Sales overview")
    before = copy.deepcopy(draft["tiles"])
    with stub_fixtures(ops_out(ASSUME_REPLY, add_op(SALES_BY_MONTH, "t9"))):
        body = ok(turn(client, dash.sorento, OWNER, "sales by month", draft=draft))
    assert len(body["draft"]["tiles"]) == 3
    assert body["draft"]["tiles"][:2] == before
    assert body["draft"]["tiles"][2]["id"] == "t3"
    assert body["changed_tile_ids"] == ["t3"]
    assert body["reply"] == ASSUME_REPLY and body["question"] is None


# -- 4. regression pin: an explicit change still works (F2) ----------------------------------------

def test_explicit_change_still_changes_the_named_chart(client, dash):
    draft = f1_spec("Sales overview")
    t = without_id(f1_tiles()[0])
    t["source"]["spec"]["group_by"] = [{"field": "doc_date", "bucket": "quarter"}]
    with stub_fixtures(ops_out("Changed the first chart to quarters.",
                               {"op": "change_tile", "tile_id": "t1", "tile": t})):
        body = ok(turn(client, dash.sorento, OWNER, "make the first one by quarter", draft=draft))
    assert body["changed_tile_ids"] == ["t1"]
    assert body["draft"]["tiles"][0]["source"]["spec"]["group_by"] == [{"field": "doc_date", "bucket": "quarter"}]
    assert body["draft"]["tiles"][1] == f1_tiles()[1]
