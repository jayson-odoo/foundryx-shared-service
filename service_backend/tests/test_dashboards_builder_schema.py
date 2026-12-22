"""Builder tool output_schema + invalid-draft reply red tests (crew s12).

The live pass got 502 on every turn because the tool schema left `operations.items` open. These tests
pin: a fully specified, inline, non-strict schema (constrained by the request's catalogue.draws and a
subset of contract section 2), and a plain 200 reply (not 503 ai_failed) when the model's draft fails twice.
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest

from app.ai.stub import StubResponse, stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import (
    OWNER,
    add_op,
    assert_flat_error,
    catalogue,
    empty_draft,
    f1_tiles,
    new_idem,
    ops_out,
    turn,
    usage_rows,
)

CONTRACT = Path(__file__).resolve().parents[2] / "documentation" / "plans" / "ai-builder" / "SS-dashboards-contract.md"
OPS = ["add_tile", "change_tile", "remove_tile", "move_tile", "set_title", "set_period", "set_layout", "ask"]

BAD_A = {"draw": "line", "x": "doc_date", "y": "sales_amount", "title": "Sales"}
BAD_B = {"title": "Sales", "show": "line",
         "source": {"kind": "query", "spec": {"entity": "billing_document",
                                              "aggregates": [{"fn": "sum", "field": "sales_amount"}]}}}


def ok(res):
    assert res.status_code == 200, res.text
    return res.json()


def captured_schema(client, dash, llm, draws=None):
    cat = catalogue() if draws is None else catalogue(draws=draws)
    with stub_fixtures(ops_out("ok")):
        ok(turn(client, dash.sorento, OWNER, "x", catalogue_=cat))
    schema = llm.calls[0].get("output_schema")
    assert isinstance(schema, dict), "builder must pass an output_schema to AiClient.complete"
    return schema


def ops_items(schema):
    return schema["properties"]["operations"]["items"]


def branches(schema):
    items = ops_items(schema)
    got = items.get("oneOf") or items.get("anyOf")
    assert got, f"operations.items must be a oneOf/anyOf of ops, got {items}"
    return got


def op_name(branch):
    node = branch["properties"]["op"]
    return node.get("const") or (node.get("enum") or [None])[0]


def branch_for(schema, name):
    for b in branches(schema):
        if op_name(b) == name:
            return b
    pytest.fail(f"no schema branch for op {name}")


def walk(node):
    if isinstance(node, dict):
        yield node
        for v in node.values():
            yield from walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from walk(v)


# -- 1. ops fully specified ------------------------------------------------------------------------

def test_operations_items_is_a_oneof_with_one_branch_per_op(client, dash, llm):
    schema = captured_schema(client, dash, llm)
    assert sorted(op_name(b) for b in branches(schema)) == sorted(OPS)


@pytest.mark.parametrize("name", OPS)
def test_every_op_branch_has_const_op_required_keys_and_no_extras(client, dash, llm, name):
    b = branch_for(captured_schema(client, dash, llm), name)
    assert b.get("additionalProperties") is False, b
    assert "op" in b.get("required", [])
    assert set(b["required"]) <= set(b["properties"]) and len(b["required"]) >= 1
    required_extra = {"add_tile": {"tile"}, "change_tile": {"tile_id", "tile"}, "remove_tile": {"tile_id"},
                      "move_tile": {"tile_id", "to"}, "set_title": {"title"}, "set_period": {"period"},
                      "set_layout": {"tile_id"}, "ask": {"text", "options"}}[name]
    assert required_extra <= set(b["required"]), (name, b["required"])


def test_need_entities_and_reply_are_in_the_schema(client, dash, llm):
    props = captured_schema(client, dash, llm)["properties"]
    assert "need_entities" in props and "reply" in props and "operations" in props
    assert props["need_entities"].get("type") == "array"


# -- 2. tile schema --------------------------------------------------------------------------------

def tile_schema(schema, op="add_tile"):
    return branch_for(schema, op)["properties"]["tile"]


def test_tile_requires_id_title_show_source_and_refuses_extras(client, dash, llm):
    t = tile_schema(captured_schema(client, dash, llm))
    assert {"id", "title", "show", "source"} <= set(t["required"])
    assert t.get("additionalProperties") is False


@pytest.mark.parametrize("draws", [["number", "line", "bar", "table"], ["table"]])
def test_show_enum_equals_the_requests_draws(client, dash, llm, draws):
    schema = captured_schema(client, dash, llm, draws=draws)
    assert tile_schema(schema)["properties"]["show"]["enum"] == draws
    assert tile_schema(schema, "change_tile")["properties"]["show"]["enum"] == draws


def test_source_kind_is_query_only_and_query_has_the_contract_fields(client, dash, llm):
    src = tile_schema(captured_schema(client, dash, llm))["properties"]["source"]
    assert src["properties"]["kind"]["enum"] == ["query"]
    assert src.get("additionalProperties") is False
    q = src["properties"]["spec"]
    assert set(q["properties"]) == {"entity", "filters", "group_by", "aggregates", "fields", "sort", "limit"}
    assert q.get("additionalProperties") is False and "entity" in q["required"]


def _query_nodes(schema):
    q = tile_schema(schema)["properties"]["source"]["properties"]["spec"]
    p = q["properties"]
    group = p["group_by"]["items"]
    group_objs = [g for g in (group.get("anyOf") or group.get("oneOf") or [group]) if g.get("type") == "object"]
    return q, p["filters"]["items"], group_objs, p["aggregates"]["items"], p["sort"]["items"]


def test_every_nested_object_refuses_extra_keys(client, dash, llm):
    q, flt, groups, agg, srt = _query_nodes(captured_schema(client, dash, llm))
    for node in [q, flt, agg, srt, *groups]:
        assert node.get("additionalProperties") is False, node
    assert groups, "group_by items must allow the {field, bucket} object"


def _contract_schema():
    text = CONTRACT.read_text()
    block = re.search(r"```json\n(.*?)\n```", text, re.S).group(1)
    return json.loads(block)


def _resolve(node, root):
    while isinstance(node, dict) and "$ref" in node:
        ref = node["$ref"].split("/")[-1]
        node = root["$defs"][ref]
    return node


def _subset(b, c, root, path="$"):
    """Every property and enum value of b exists in c (c may be a oneOf)."""
    c = _resolve(c, root)
    alts = c.get("oneOf") or c.get("anyOf")
    if alts and not (b.get("oneOf") or b.get("anyOf")):
        errs = []
        for a in alts:
            e = _subset(b, a, root, path)
            if not e:
                return []
            errs += e
        return errs[:1]
    b_alts = b.get("oneOf") or b.get("anyOf")
    if b_alts:
        return [e for x in b_alts for e in _subset(x, c, root, path)]
    errs = []
    if "enum" in b:
        allowed = c.get("enum")
        if allowed is None or not set(b["enum"]) <= set(allowed):
            errs.append(f"{path}: enum {b['enum']} not within {allowed}")
    if "properties" in b:
        cp = c.get("properties", {})
        for k, v in b["properties"].items():
            if k not in cp:
                errs.append(f"{path}.{k}: not in contract")
            else:
                errs += _subset(v, cp[k], root, f"{path}.{k}")
    if "items" in b and isinstance(b["items"], dict):
        errs += _subset(b["items"], c.get("items", {}), root, path + "[]")
    return errs


def test_query_shapes_are_a_subset_of_the_contract_schema(client, dash, llm):
    root = _contract_schema()
    q = tile_schema(captured_schema(client, dash, llm))["properties"]["source"]["properties"]["spec"]
    errs = _subset(q, root["$defs"]["query"], root)
    assert errs == [], errs
    # sanity: the subset check bites (an invented key / enum value is caught)
    fake = copy.deepcopy(q)
    fake["properties"]["bogus"] = {"type": "string"}
    fake["properties"]["aggregates"]["items"]["properties"]["fn"]["enum"] = ["count", "median"]
    assert len(_subset(fake, root["$defs"]["query"], root)) >= 2


# -- 3. inline only, not strict --------------------------------------------------------------------

def test_schema_has_no_ref_and_no_strict(client, dash, llm):
    schema = captured_schema(client, dash, llm)
    assert not any("$ref" in n or "$defs" in n or "definitions" in n for n in walk(schema))
    assert not any("strict" in n for n in walk(schema))
    assert "strict" not in llm.calls[0]


# -- 4. invalid drafts: plain 200 reply, not 503 ---------------------------------------------------

JARGON_WORDS = ("spec", "tile", "entity", "catalogue", "schema", "422", "validation")


def _fail_twice(client, dash, **kw):
    with stub_fixtures(ops_out("a", add_op(BAD_A)), ops_out("b", add_op(BAD_B))):
        return turn(client, dash.sorento, OWNER, "sales by month", **kw)


def test_two_invalid_drafts_give_200_with_an_unchanged_draft_and_a_plain_reply(client, dash):
    body = ok(_fail_twice(client, dash))
    assert body["draft"] == empty_draft() and body["changed_tile_ids"] == [] and body["operations"] == []
    assert body["question"] is None
    reply = body["reply"]
    assert isinstance(reply, str) and reply.strip()
    low = reply.lower()
    for w in JARGON_WORDS:
        assert w not in low, (w, reply)


def test_the_failure_reply_is_the_same_every_time(client, dash):
    first = ok(_fail_twice(client, dash))["reply"]
    second = ok(_fail_twice(client, dash))["reply"]
    with stub_fixtures(ops_out("a", add_op(BAD_B)), ops_out("b", add_op(BAD_A))):
        third = ok(turn(client, dash.sorento, OWNER, "other words"))["reply"]
    assert first == second == third


def test_the_failed_turn_logs_exactly_one_usage_row_with_two_calls(client, dash):
    tid = new_idem()
    ok(_fail_twice(client, dash, turn_id=tid))
    rows = usage_rows(dash.sf)
    assert len(rows) == 1 and rows[0].llm_calls == 2 and rows[0].turn_id == tid


def test_first_bad_then_valid_tile_retry_works(client, dash):
    good = f1_tiles()[0]
    with stub_fixtures(ops_out("a", add_op(BAD_A)), ops_out("b", add_op(good, "t1"))):
        body = ok(turn(client, dash.sorento, OWNER, "sales by month"))
    assert body["draft"]["tiles"] == [good] and body["changed_tile_ids"] == ["t1"]


# -- 5. the retry names the problems ---------------------------------------------------------------

def test_the_retry_call_carries_plain_problems_and_differs_from_the_first(client, dash, llm):
    ok(_fail_twice(client, dash))
    assert llm.n == 2
    first, second = llm.prompt_text(0), llm.prompt_text(1)
    assert first != second
    extra = second.replace(first, "")
    assert len(extra.strip()) > 20, "the retry must add the problems"
    low = second.lower()
    for bad in ("extra_forbidden", "pydantic", "traceback", "value_error"):
        assert bad not in low


# -- 6. transport failure stays a 503 --------------------------------------------------------------

def test_a_transport_failure_is_still_503_ai_failed(client, dash):
    boom = StubResponse(error="boom")
    with stub_fixtures(boom, boom):
        assert_flat_error(turn(client, dash.sorento, OWNER, "x"), 503, "ai_failed")
