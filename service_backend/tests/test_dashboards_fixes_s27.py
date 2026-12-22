"""Dashboards fixes (s27, red-first): a grouped or totalled query may only sort on a column it shows.

The CRM refuses "group by customer_name, sum sales_amount, sort on sales_amount" at run time; the correct
sort is the output column ``sum_sales_amount``. The validator must refuse the raw field and name the
columns it can sort on. Fake data only.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List

from app.ai.stub import stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import OWNER, add_op, catalogue, ops_out, turn

ENT = "billing_document"


def ok(res):
    assert res.status_code == 200, res.text
    return res.json()


def tile_with(spec_extra: Dict[str, Any], show: str = "table") -> Dict[str, Any]:
    return {"title": "Top customers", "show": show,
            "source": {"kind": "query", "spec": {"entity": ENT, **copy.deepcopy(spec_extra)}}}


def grouped(sort_field: str, group_by: Any = None) -> Dict[str, Any]:
    return tile_with({
        "group_by": group_by if group_by is not None else ["customer_name"],
        "aggregates": [{"fn": "sum", "field": "sales_amount"}],
        "sort": [{"field": sort_field, "dir": "desc"}], "limit": 10})


def problems_for(tile: Dict[str, Any]) -> List[Dict[str, Any]]:
    from modules.dashboards.spec import validate_against_catalogue

    spec = {"version": 1, "title": "T", "period": "this_year", "tiles": [{"id": "t1", **tile}]}
    return validate_against_catalogue(spec, catalogue())


SORT_PATH = "tiles[0].source.spec.sort[0].field"


# -- 1. raw field sort on a grouped or aggregated query is refused ------------------------------------

def test_grouped_sort_on_raw_field_is_refused_and_names_the_columns():
    probs = problems_for(grouped("sales_amount"))
    hit = [p for p in probs if p["path"].endswith(".sort[0].field")]
    assert hit, probs
    assert "sum_sales_amount" in hit[0]["reason"] and "customer_name" in hit[0]["reason"], hit[0]


# -- 2. output columns are accepted --------------------------------------------------------------------

def test_grouped_sort_on_aggregate_alias_is_accepted():
    assert problems_for(grouped("sum_sales_amount")) == []


def test_grouped_sort_on_group_field_is_accepted():
    assert problems_for(grouped("customer_name")) == []


def test_bucketed_group_sorted_on_bucket_alias_is_accepted():
    t = grouped("doc_date_month", group_by=[{"field": "doc_date", "bucket": "month"}])
    assert problems_for(t) == []


# -- 3. aggregate without group_by (a single number) ---------------------------------------------------

def test_aggregate_without_group_by_sorting_on_raw_field_is_refused():
    t = tile_with({"aggregates": [{"fn": "sum", "field": "sales_amount"}],
                   "sort": [{"field": "sales_amount", "dir": "desc"}]}, show="number")
    probs = problems_for(t)
    assert any(p["path"].endswith(".sort[0].field") for p in probs), probs


# -- 4. plain list query is unchanged ------------------------------------------------------------------

def test_list_query_sorting_on_catalogue_field_not_in_fields_is_still_accepted():
    t = tile_with({"fields": ["customer_name"], "sort": [{"field": "sales_amount", "dir": "desc"}], "limit": 10})
    assert problems_for(t) == []


# -- 5. builder turn: refused, retried with the problem, corrected ------------------------------------

def test_builder_retries_a_raw_field_sort_and_accepts_the_corrected_one(client, dash, llm):
    bad = ops_out("Added.", add_op(grouped("sales_amount")))
    good = ops_out("Added.", add_op(grouped("sum_sales_amount")))
    with stub_fixtures(bad, good):
        body = ok(turn(client, dash.sorento, OWNER, "top customers", catalogue_=catalogue()))
    assert llm.n == 2
    assert len(body["draft"]["tiles"]) == 1
    assert body["draft"]["tiles"][0]["source"]["spec"]["sort"][0]["field"] == "sum_sales_amount"
    retry = str(llm.calls[1]["messages"])
    assert "problems" in retry and "sort" in retry and "sum_sales_amount" in retry, retry


# -- 6. the output schema tells the model ---------------------------------------------------------------

def test_schema_sort_field_description_names_the_shown_column_example():
    from modules.dashboards.builder_schema import _query

    sort_field = _query()["properties"]["sort"]["items"]["properties"]["field"]
    assert sort_field.get("description"), sort_field
    assert "sum_sales_amount" in sort_field["description"]


# -- 7. repeated turns: whichever way the model starts, the saved sort is an output column -------------

def test_top_customers_turn_repeated_never_keeps_a_raw_field_sort(client, dash, llm):
    outputs = {"customer_name", "sum_sales_amount"}
    for run in range(5):
        wrong_first = run % 2 == 0
        good = ops_out("Added.", add_op(grouped("sum_sales_amount")))
        seq = [ops_out("Added.", add_op(grouped("sales_amount"))), good] if wrong_first else [good]
        before = llm.n
        with stub_fixtures(*seq):
            body = ok(turn(client, dash.sorento, OWNER, "Top 10 customers by sales", catalogue_=catalogue()))
        assert llm.n - before == len(seq), run
        tiles = body["draft"]["tiles"]
        assert len(tiles) == 1, (run, tiles)
        sorts = tiles[0]["source"]["spec"]["sort"]
        assert sorts and all(s["field"] in outputs for s in sorts), (run, sorts)
        assert all(s["field"] != "sales_amount" for s in sorts), (run, sorts)
