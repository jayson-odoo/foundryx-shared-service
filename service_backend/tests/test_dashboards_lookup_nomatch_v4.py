"""Contract v4 (red-first): a no-match name lookup comes back as DATA, and the last lookup round is final.

Owner ask (3 Dec): "I want to see a table of salesman sales then the columns are months". Live, the model asked
``need_names`` for ``billing_document.agent`` with text "Agent" (the field's own label, not a value), got nothing
usable back and the turn died at the lookup-round cap. v4 (SS-dashboards-contract.md 3.1 + 4):

1. ``catalogue.names[]`` entries may carry ``field_label`` / ``value_count`` / ``values`` (additive), so a no-match
   ``{exact: null, matches: []}`` tells the model the text is the field's label and shows real values.
2. ``catalogue.lookups_left`` (2, 1, 0): at 0 SS answers with a draft, a question or a reply, never ``need_*``.

The model decides; SS only passes the data and holds the gate. Fake data only.
"""
from __future__ import annotations

import json

from app.ai.stub import StubResponse, stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import OWNER, add_op, catalogue, catalogue_entity, empty_draft, ops_out, turn

ENT = "billing_document"
OWNER_ASK = "I want to see a table of salesman sales then the columns are months"
CANNOT = "I could not make that chart. Try asking in other words."


def agent_cat(names=None, lookups_left=None):
    cat = catalogue(draws=["number", "line", "bar", "table", "pivot", "pie", "stacked_bar"])
    ent = catalogue_entity(cat, ENT)
    ent["show"] = ["number", "line", "bar", "table", "pivot", "pie", "stacked_bar"]
    ent["fields"].append({"field": "agent", "label": "Agent", "type": "text", "resolvable": True})
    if names is not None:
        cat["names"] = names
    if lookups_left is not None:
        cat["lookups_left"] = lookups_left
    return cat


def no_match(text="Agent"):
    """What the CRM answers for a lookup with no match (v4): the field's label, its count, real values."""
    return {"entity": ENT, "field": "agent", "text": text, "exact": None, "matches": [],
            "field_label": "Agent", "value_count": 7, "values": ["Agent A", "Agent B", "Agent C", "Agent D", "Agent E"]}


def pivot_tile():
    return {"title": "Sales by salesman by month", "show": "pivot",
            "source": {"kind": "query", "spec": {
                "entity": ENT, "group_by": ["agent", {"field": "doc_date", "bucket": "month"}],
                "aggregates": [{"fn": "sum", "field": "sales_amount"}]}}}


def names_out(*items):
    return StubResponse(structured={"need_names": list(items), "reply": None, "operations": []},
                        tokens_in=50, tokens_out=5)


def lookup_item(text="Agent"):
    return {"entity": ENT, "field": "agent", "text": text}


def ok(res):
    assert res.status_code == 200, res.text
    return res.json()


# -- 1. the owner's ask: the no-match answer reaches the model and a pivot comes back ----------------

def test_owner_ask_no_match_names_on_final_call_gives_a_pivot(client, dash, llm):
    cat = agent_cat([no_match()], lookups_left=0)
    with stub_fixtures(ops_out("Showing invoiced sales by salesman by month.", add_op(pivot_tile()))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    assert body["changed_tile_ids"] == ["t1"] and body["question"] is None
    t = body["draft"]["tiles"][0]
    assert t["show"] == "pivot"
    assert t["source"]["spec"]["group_by"] == ["agent", {"field": "doc_date", "bucket": "month"}]
    assert "need_names" not in body and "need_entities" not in body


def test_no_match_data_and_lookups_left_are_passed_to_the_model(client, dash, llm):
    cat = agent_cat([no_match()], lookups_left=1)
    with stub_fixtures(ops_out("Added.", add_op(pivot_tile()))):
        ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    data = json.loads(llm.calls[0]["system"].split("\nDATA\n", 1)[1])
    sent = data["catalogue"]["names"][0]
    assert sent["exact"] is None and sent["matches"] == []
    assert sent["field_label"] == "Agent" and sent["value_count"] == 7 and sent["values"][0] == "Agent A"
    assert data["catalogue"]["lookups_left"] == 1
    assert "lookups_left" in llm.calls[0]["system"].split("\nDATA\n", 1)[0]


def test_no_match_values_are_not_names_a_filter_may_use(client, dash, llm):
    """``values`` are examples for the model, not a resolved lookup: a filter still needs exact / matches."""
    cat = agent_cat([no_match()], lookups_left=1)
    t = pivot_tile()
    t["source"]["spec"]["filters"] = [{"field": "agent", "op": "eq", "value": "Agent A"}]
    bad = ops_out("Added.", add_op(t))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    assert body["reply"] == CANNOT and body["draft"] == empty_draft()


# -- 2. lookups_left 0: never need_* ------------------------------------------------------------------

def test_final_call_schema_offers_no_lookup():
    from modules.dashboards.builder_schema import build_output_schema

    props = build_output_schema(agent_cat(lookups_left=0))["properties"]
    assert "need_names" not in props and "need_entities" not in props
    props = build_output_schema(agent_cat(lookups_left=1))["properties"]
    assert "need_names" in props and "need_entities" in props
    props = build_output_schema(agent_cat())["properties"]  # v3 caller, no lookups_left: unchanged
    assert "need_names" in props and "need_entities" in props


def test_need_names_on_the_final_call_is_retried_then_a_reply_never_need(client, dash, llm):
    cat = agent_cat([no_match()], lookups_left=0)
    with stub_fixtures(names_out(lookup_item("Salesman")), names_out(lookup_item("Salesman"))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    assert llm.n == 2
    assert "problems" in json.dumps(llm.calls[1]["messages"], default=str)
    assert "need_names" not in body and "need_entities" not in body
    assert body["reply"] == CANNOT and body["draft"] == empty_draft()


def test_need_entities_on_the_final_call_retries_into_a_draft(client, dash, llm):
    cat = agent_cat(lookups_left=0)
    cat["index"].append({"entity": "sales_order", "label": "Sales orders", "module": "sales"})
    need = StubResponse(structured={"need_entities": ["sales_order"], "reply": None, "operations": []})
    with stub_fixtures(need, ops_out("Added.", add_op(pivot_tile()))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    assert llm.n == 2 and body["changed_tile_ids"] == ["t1"]
    assert "need_entities" not in body


def test_lookup_round_still_works_while_lookups_are_left(client, dash, llm):
    with stub_fixtures(names_out(lookup_item("Agent A"))):
        body = ok(turn(client, dash.sorento, OWNER, "sales of Agent A", catalogue_=agent_cat(lookups_left=2)))
    assert body["need_names"] == [lookup_item("Agent A")]


# -- 3. a lookup already answered is not asked again --------------------------------------------------

def test_repeat_of_an_answered_lookup_is_retried_not_echoed(client, dash, llm):
    cat = agent_cat([no_match()], lookups_left=1)
    with stub_fixtures(names_out(lookup_item("Agent")), ops_out("Added.", add_op(pivot_tile()))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    assert llm.n == 2 and "need_names" not in body
    assert body["changed_tile_ids"] == ["t1"]


# -- 4. the new keys are validated, not free-form -----------------------------------------------------

def test_bad_v4_keys_are_422(client, dash, llm):
    bads = [
        agent_cat(lookups_left=-1), agent_cat(lookups_left="0"), agent_cat(lookups_left=True), agent_cat(lookups_left=11),
        agent_cat([{**no_match(), "value_count": -1}]),
        agent_cat([{**no_match(), "value_count": "7"}]),
        agent_cat([{**no_match(), "values": ["a"] * 6}]),
        agent_cat([{**no_match(), "values": ["x" * 121]}]),
        agent_cat([{**no_match(), "field_label": ""}]),
        agent_cat([{**no_match(), "field_label": "<b>Agent</b>"}]),
        agent_cat([{**no_match(), "extra": 1}]),
    ]
    for cat in bads:
        res = turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat)
        assert res.status_code == 422, (cat.get("lookups_left"), cat.get("names"), res.text)
    assert llm.n == 0


# -- 5. review fixes ----------------------------------------------------------------------------------

def test_real_values_with_code_like_characters_do_not_fail_the_turn(client, dash, llm):
    """``values`` are real names shown as data; "Tan -- North" or "ABC; KL" must not 422 the turn."""
    entry = {**no_match(), "values": ["ABC Sdn Bhd; KL", "Tan -- North", "Agent C"]}
    with stub_fixtures(ops_out("Added.", add_op(pivot_tile()))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=agent_cat([entry], lookups_left=0)))
    assert body["changed_tile_ids"] == ["t1"]
    bad_label = {**no_match(), "field_label": "Agent; drop"}
    res = turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=agent_cat([bad_label], lookups_left=0))
    assert res.status_code == 422, res.text


def test_final_call_with_operations_and_a_lookup_applies_the_operations(client, dash, llm):
    both = StubResponse(structured={"need_names": [lookup_item("Salesman")], "reply": "Added.",
                                    "operations": [add_op(pivot_tile())]})
    with stub_fixtures(both):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=agent_cat([no_match()], lookups_left=0)))
    assert llm.n == 1 and body["changed_tile_ids"] == ["t1"]
    assert "need_names" not in body


def test_final_call_with_both_lookups_reports_both_problems(client, dash, llm):
    cat = agent_cat([no_match()], lookups_left=0)
    cat["index"].append({"entity": "sales_order", "label": "Sales orders", "module": "sales"})
    both = StubResponse(structured={"need_entities": ["sales_order"], "need_names": [lookup_item("Salesman")],
                                    "reply": None, "operations": []})
    with stub_fixtures(both, ops_out("Added.", add_op(pivot_tile()))):
        body = ok(turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=cat))
    retry = json.dumps(llm.calls[1]["messages"], default=str)
    assert "need_entities" in retry and "need_names" in retry
    assert body["changed_tile_ids"] == ["t1"]


def test_without_lookups_left_a_lookup_round_is_answered_as_before(client, dash, llm):
    with stub_fixtures(names_out(lookup_item("Agent A"))):
        body = ok(turn(client, dash.sorento, OWNER, "sales of Agent A", catalogue_=agent_cat()))
    assert body["need_names"] == [lookup_item("Agent A")]
