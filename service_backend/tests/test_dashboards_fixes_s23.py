"""Dashboards fixes (s23, red-first): image-only turns, the name lookup round, reply wording.

New contract (additive): catalogue field ``"resolvable": true`` + ``catalogue.names`` (resolved name lookups)
+ the model answer ``need_names``. See SS-dashboards-contract.md 3.1 and 4. Fake data only.
"""
from __future__ import annotations

import copy
import json

from app.ai.stub import StubResponse, stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import (
    OWNER, add_op, assert_flat_error, catalogue, catalogue_entity, empty_draft, f1_tiles, ops_out, png_b64, turn,
)

CANNOT = "I could not make that chart. Try asking in other words."
CUST = "billing_document"


def ok(res):
    assert res.status_code == 200, res.text
    return res.json()


def png():
    return {"name": "a.png", "media_type": "image/png", "data_base64": png_b64(16)}


def res_cat(names=None, relation=False):
    cat = catalogue()
    ent = catalogue_entity(cat, CUST)
    if relation:
        ent["relations"][0]["fields"][0]["resolvable"] = True
    else:
        next(f for f in ent["fields"] if f["field"] == "customer_name")["resolvable"] = True
    if names is not None:
        cat["names"] = names
    return cat


def name_entry(text="Acme Tradng", exact=None, matches=(), field="customer_name"):
    return {"entity": CUST, "field": field, "text": text, "exact": exact, "matches": list(matches)}


def tile(value, op="eq", field="customer_name"):
    return {"title": "Sales for customer", "show": "number",
            "source": {"kind": "query", "spec": {
                "entity": CUST, "filters": [{"field": field, "op": op, "value": value}],
                "aggregates": [{"fn": "sum", "field": "sales_amount"}]}}}


def names_out(*items, tokens_in=50, tokens_out=5):
    return StubResponse(structured={"need_names": list(items), "reply": None, "operations": []},
                        tokens_in=tokens_in, tokens_out=tokens_out)


def ask_op(options):
    return {"op": "ask", "text": "Which customer?", "options": list(options)}


def assert_cannot(body):
    assert body["reply"] == CANNOT, body
    assert body["draft"] == empty_draft() and body["changed_tile_ids"] == [] and body["question"] is None, body


# -- 1. image-only message ---------------------------------------------------------------------------

def test_image_only_message_reaches_the_model_without_an_empty_text_block(client, dash, llm):
    with stub_fixtures(ops_out("Added.", add_op(f1_tiles()[0]))):
        body = ok(turn(client, dash.sorento, OWNER, "", images=[png()]))
    assert llm.n == 1 and body["changed_tile_ids"] == ["t1"]
    content = llm.calls[0]["messages"][0]["content"]
    assert isinstance(content, list)
    assert any(b.get("type") == "image" for b in content)
    assert not any(b.get("type") == "text" and not str(b.get("text", "")).strip() for b in content), content


def test_empty_message_without_image_is_422(client, dash, llm):
    res = turn(client, dash.sorento, OWNER, "")
    assert res.status_code == 422, res.text
    assert llm.n == 0


def test_whitespace_message_without_image_is_422(client, dash, llm):
    with stub_fixtures(ops_out("ok")):
        res = turn(client, dash.sorento, OWNER, "   \n ")
    assert res.status_code == 422, res.text
    assert llm.n == 0


# -- 2. name lookup round ----------------------------------------------------------------------------

def test_need_names_round_returns_only_the_lookup(client, dash, llm):
    want = [{"entity": CUST, "field": "customer_name", "text": "Acme Tradng"}]
    with stub_fixtures(names_out(*want)):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Tradng", catalogue_=res_cat()))
    assert body["need_names"] == want
    assert body["draft"] == empty_draft() and body["changed_tile_ids"] == []
    assert body["reply"] is None and body["question"] is None
    assert "operations" not in body
    assert {"tokens_in", "tokens_out", "model"} <= set(body["usage"])


def test_need_names_on_a_non_resolvable_field_is_never_echoed(client, dash, llm):
    bad = {"entity": CUST, "field": "doc_date", "text": "Acme Tradng"}
    with stub_fixtures(names_out(bad), names_out(bad)):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Tradng", catalogue_=res_cat()))
    assert "need_names" not in body or not body["need_names"]
    assert_cannot(body)


def test_need_names_on_an_unknown_entity_is_never_echoed(client, dash, llm):
    bad = {"entity": "payroll", "field": "customer_name", "text": "Acme Tradng"}
    with stub_fixtures(names_out(bad), names_out(bad)):
        body = ok(turn(client, dash.sorento, OWNER, "x", catalogue_=res_cat()))
    assert not body.get("need_names")
    assert_cannot(body)


def test_schema_offers_need_names_only_with_a_resolvable_field():
    from modules.dashboards.builder_schema import build_output_schema

    assert "need_names" in build_output_schema(res_cat())["properties"]
    assert "need_names" in build_output_schema(res_cat(relation=True))["properties"]


def test_guard_schema_without_resolvable_field_has_no_need_names():
    from modules.dashboards.builder_schema import build_output_schema

    assert "need_names" not in build_output_schema(catalogue())["properties"]


def test_unresolved_name_filter_is_refused_then_cannot(client, dash, llm):
    bad = ops_out("Added.", add_op(tile("Acme Tradng")))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Tradng", catalogue_=res_cat()))
    assert llm.n == 2
    assert "problems" in json.dumps(llm.calls[1]["messages"], default=str)
    assert_cannot(body)


def test_one_letter_off_name_is_refused(client, dash, llm):
    cat = res_cat([name_entry("Acme Tradng", None, ["Acme Trading", "Acme Traders"])])
    bad = ops_out("Added.", add_op(tile("Acme Tradng")))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Tradng", catalogue_=cat))
    assert_cannot(body)


def test_one_letter_off_name_ask_becomes_the_question(client, dash, llm):
    cat = res_cat([name_entry("Acme Tradng", None, ["Acme Trading", "Acme Traders"])])
    with stub_fixtures(ops_out("One question.", ask_op(["Acme Trading", "Acme Traders"]))):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Tradng", catalogue_=cat))
    assert body["question"] == {"text": "Which customer?", "options": ["Acme Trading", "Acme Traders"]}
    assert body["draft"] == empty_draft() and body["changed_tile_ids"] == []


def test_one_letter_off_name_accepts_a_listed_match(client, dash, llm):
    cat = res_cat([name_entry("Acme Tradng", None, ["Acme Trading", "Acme Traders"])])
    with stub_fixtures(ops_out("Added.", add_op(tile("Acme Trading")))):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Acme Trading", catalogue_=cat))
    assert body["changed_tile_ids"] == ["t1"] and body["question"] is None


def test_lowercase_name_exact_spelling_is_accepted(client, dash, llm):
    cat = res_cat([name_entry("acme trading", "Acme Trading", [])])
    with stub_fixtures(ops_out("Added.", add_op(tile("Acme Trading")))):
        body = ok(turn(client, dash.sorento, OWNER, "sales for acme trading", catalogue_=cat))
    assert body["changed_tile_ids"] == ["t1"]
    assert body["draft"]["tiles"][0]["source"]["spec"]["filters"][0]["value"] == "Acme Trading"


def test_lowercase_name_as_typed_is_refused(client, dash, llm):
    cat = res_cat([name_entry("acme trading", "Acme Trading", [])])
    bad = ops_out("Added.", add_op(tile("acme trading")))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, "sales for acme trading", catalogue_=cat))
    assert_cannot(body)


def test_in_filter_needs_every_string_resolved(client, dash, llm):
    cat = res_cat([name_entry("Acme Tradng", None, ["Acme Trading", "Acme Traders"])])
    bad = ops_out("Added.", add_op(tile(["Acme Trading", "Bolt Supplies"], op="in")))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, "x", catalogue_=cat))
    assert_cannot(body)


def test_in_filter_with_every_string_resolved_is_accepted(client, dash, llm):
    cat = res_cat([name_entry("Acme Tradng", None, ["Acme Trading", "Acme Traders"])])
    with stub_fixtures(ops_out("Added.", add_op(tile(["Acme Trading", "Acme Traders"], op="in")))):
        body = ok(turn(client, dash.sorento, OWNER, "x", catalogue_=cat))
    assert body["changed_tile_ids"] == ["t1"]


def test_guard_no_resolvable_field_accepts_any_name_value(client, dash, llm):
    with stub_fixtures(ops_out("Added.", add_op(tile("Bolt Supplies")))):
        body = ok(turn(client, dash.sorento, OWNER, "sales for Bolt Supplies", catalogue_=catalogue()))
    assert body["changed_tile_ids"] == ["t1"]


def test_relation_field_is_gated_the_same_way(client, dash, llm):
    bad = ops_out("Added.", add_op(tile("Acme Tradng", field="customer.name")))
    with stub_fixtures(bad, bad):
        body = ok(turn(client, dash.sorento, OWNER, "x", catalogue_=res_cat(relation=True)))
    assert_cannot(body)


def _bad_names():
    ok_entry = name_entry("Acme Trading", "Acme Trading", [])
    long = "A" * 121
    return {
        "not_a_list": "Acme Trading",
        "too_many": [name_entry(f"Acme {i}") for i in range(11)],
        "long_text": [name_entry(long)],
        "too_many_matches": [name_entry("Acme", None, [f"Acme {i}" for i in range(6)])],
        "unknown_key": [{**ok_entry, "bogus": 1}],
    }


def test_malformed_catalogue_names_is_422_before_any_model_call(client, dash, llm):
    for label, names in _bad_names().items():
        cat = res_cat()
        cat["names"] = names
        with stub_fixtures(ops_out("ok")):
            res = turn(client, dash.sorento, OWNER, "x", catalogue_=cat)
        body = assert_flat_error(res, 422, "spec_invalid")
        assert body.get("problems"), label
        assert llm.n == 0, label


# -- 3. reply wording --------------------------------------------------------------------------------

def test_reply_description_tells_the_model_how_to_word_replies():
    from modules.dashboards.builder_schema import build_output_schema

    desc = build_output_schema(catalogue())["properties"]["reply"]["description"].lower()
    assert "title" in desc and "label" in desc
    assert "t1" in desc and "sales_amount" in desc
    assert "invoiced" in desc


def test_guard_unqualified_sales_by_month_adds_the_chart_with_no_question(client, dash, llm):
    """Guard (may already pass): the label carries the basis, so no clarifying question is needed."""
    cat = catalogue()
    next(f for f in catalogue_entity(cat, CUST)["fields"] if f["field"] == "sales_amount")["label"] = "Invoiced sales (RM)"
    t = f1_tiles()[0]
    with stub_fixtures(ops_out("Added Invoiced sales by month.", add_op(t))):
        body = ok(turn(client, dash.sorento, OWNER, "sales by month", catalogue_=cat))
    assert body["changed_tile_ids"] == ["t1"] and body["question"] is None


# -- s26: the stated assumption names the basis (owner 2 Dec: unqualified "sales" = invoiced) -------------

def test_reply_description_names_the_basis_from_the_kind_of_document():
    """The pair pass saw "Showing sales (net of tax, credit notes deducted) by month": the field label
    ("Sales (RM)") has no basis word, the basis lives in the entity label ("Billing documents (invoices,
    ...)"). The tool contract must send the model there: name the kind of document the figure is counted
    from, in the data's own label words, and lead the stated assumption with it."""
    from modules.dashboards.builder_schema import build_output_schema

    desc = build_output_schema(catalogue())["properties"]["reply"]["description"].lower()
    assert "kind of document" in desc
    assert "counted from" in desc
    assert "showing invoiced sales" in desc
