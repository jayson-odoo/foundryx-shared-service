"""AI dashboard builder S2a (SS) red tests: pivot, pie and stacked bar (pair plan sorento #3151, section 4).

The three new chart shapes join the ones SS shape-checks (``SHOWS_NOW``), with the same plain reasons the CRM
gives. The builder's tool schema offers them (its ``show`` enum follows SHOWS_NOW when the request has no
``draws``) and the prompt teaches one example each, incl. the owner's exact ask. Understanding stays in the
model: nothing here checks keywords in code, only what reaches the model and what the validator accepts.
"""
from __future__ import annotations

import pytest

from app.ai.stub import stub_fixtures
from tests.dashboards_helpers import dash, llm  # noqa: F401 - pytest fixtures
from tests.dashboards_helpers import (
    OWNER,
    add_op,
    assert_flat_error,
    assert_invalid_draft_reply,
    assert_plain,
    catalogue,
    catalogue_entity,
    empty_draft,
    ops_out,
    save,
    turn,
)

NEW = ("pivot", "pie", "stacked_bar")
PIVOT_REASON = "This table needs one grouping down, one date grouping across and one total."  # plain words: the screen calls a pivot a table (plan s7)
PIE_REASON = "A pie needs one grouping and one total."
STACKED_REASON = "A stacked bar needs two groupings and one total."
OWNER_ASK = "I want to see a table of salesman sales then the columns are months"

MONTH = {"field": "doc_date", "bucket": "month"}
SUM = {"fn": "sum", "field": "sales_amount"}


def vs(spec):
    from modules.dashboards.spec import validate_spec

    return validate_spec(spec)


def vc(spec, cat):
    from modules.dashboards.spec import validate_against_catalogue

    return validate_against_catalogue(spec, cat)


def tile(show, group_by, aggregates, n=1, **extra):
    q = {"entity": "billing_document", "group_by": group_by, "aggregates": aggregates, **extra}
    if group_by is None:
        del q["group_by"]
    if aggregates is None:
        del q["aggregates"]
    return {"id": f"t{n}", "title": f"Chart {n}", "show": show, "source": {"kind": "query", "spec": q}}


def spec_with(*tiles):
    return {"version": 1, "title": "Sales overview", "period": "this_year", "tiles": list(tiles)}


def reasons(problems):
    return [p["reason"] for p in problems]


def s2_catalogue():
    cat = catalogue(draws=["number", "line", "bar", "table", *NEW])
    catalogue_entity(cat, "billing_document")["show"] = ["number", "line", "bar", "table", *NEW]
    return cat


# -- 1. vocabulary -----------------------------------------------------------------------------------

def test_shows_now_adds_the_three_and_keeps_slice_one():
    from modules.dashboards.spec import SHOWS_ALL, SHOWS_NOW

    assert set(SHOWS_NOW) == {"number", "line", "bar", "table", *NEW, "ranking"}
    assert set(SHOWS_NOW) <= set(SHOWS_ALL)


# -- 2. pivot: 2 groups (exactly one by date step), 1 total -------------------------------------------

@pytest.mark.parametrize("group_by", [["customer_name", MONTH], [MONTH, "customer_name"],
                                      [{"field": "customer_name"}, {"field": "doc_date", "bucket": "quarter"}]])
def test_pivot_accepts_one_grouping_down_and_one_date_grouping_across(group_by):
    assert vs(spec_with(tile("pivot", group_by, [SUM]))) == []


@pytest.mark.parametrize("group_by, aggregates", [
    (["customer_name"], [SUM]),                                            # one grouping
    ([MONTH], [SUM]),                                                      # only the date grouping
    (["customer_name", "customer.name", MONTH], [SUM]),                    # three groupings
    (["customer_name", "customer.name"], [SUM]),                           # no date grouping
    ([MONTH, {"field": "doc_date", "bucket": "year"}], [SUM]),             # both by date step
    (["customer_name", MONTH], [SUM, {"fn": "count"}]),                    # two totals
    (["customer_name", MONTH], None),                                      # no total
    (None, [SUM]),                                                         # no grouping
])
def test_pivot_refuses_other_shapes_with_the_plain_reason(group_by, aggregates):
    problems = vs(spec_with(tile("pivot", group_by, aggregates)))
    assert_plain(problems)
    assert PIVOT_REASON in reasons(problems)
    assert {"path": "tiles[0].source.spec", "reason": PIVOT_REASON} in problems


# -- 3. pie: 1 grouping without a date step, 1 total ---------------------------------------------------

def test_pie_accepts_one_grouping_and_one_total():
    assert vs(spec_with(tile("pie", ["customer_name"], [SUM]))) == []
    assert vs(spec_with(tile("pie", [{"field": "customer_name"}], [{"fn": "count"}]))) == []


@pytest.mark.parametrize("group_by, aggregates", [
    ([MONTH], [SUM]),                                   # a date step is not a share
    (["customer_name", "customer.name"], [SUM]),        # two groupings
    (None, [SUM]),                                      # no grouping
    (["customer_name"], [SUM, {"fn": "count"}]),        # two totals
    (["customer_name"], None),                          # no total
])
def test_pie_refuses_other_shapes_with_the_plain_reason(group_by, aggregates):
    problems = vs(spec_with(tile("pie", group_by, aggregates)))
    assert_plain(problems)
    assert {"path": "tiles[0].source.spec", "reason": PIE_REASON} in problems


# -- 4. stacked bar: 2 groupings, 1 total ------------------------------------------------------------------

@pytest.mark.parametrize("group_by", [[MONTH, "customer_name"], ["customer_name", "customer.name"]])
def test_stacked_bar_accepts_two_groupings_and_one_total(group_by):
    assert vs(spec_with(tile("stacked_bar", group_by, [SUM]))) == []


@pytest.mark.parametrize("group_by, aggregates", [
    ([MONTH], [SUM]),
    ([MONTH, "customer_name", "customer.name"], [SUM]),
    (None, [SUM]),
    ([MONTH, "customer_name"], [SUM, {"fn": "count"}]),
    ([MONTH, "customer_name"], None),
])
def test_stacked_bar_refuses_other_shapes_with_the_plain_reason(group_by, aggregates):
    problems = vs(spec_with(tile("stacked_bar", group_by, aggregates)))
    assert_plain(problems)
    assert {"path": "tiles[0].source.spec", "reason": STACKED_REASON} in problems


def test_reasons_never_show_the_internal_show_word():
    problems = vs(spec_with(tile("stacked_bar", [MONTH], [SUM]), tile("pivot", [MONTH], [SUM], n=2)))
    for r in reasons(problems):
        assert "stacked_bar" not in r and "_" not in r


# -- 5. ranking stays a bar (no new show word) and other shows are untouched ------------------------------

def test_ranking_is_a_bar_sorted_by_its_total_with_a_limit():
    rank = tile("bar", ["customer_name"], [SUM], sort=[{"field": "sum_sales_amount", "dir": "desc"}], limit=5)
    assert vs(spec_with(rank)) == []


def test_slice_one_reasons_unchanged():
    problems = vs(spec_with(tile("bar", None, [SUM])))
    assert {"path": "tiles[0].source.spec", "reason": "A bar chart needs one group and at least one calculation."} in problems


# -- 6. catalogue check + save -----------------------------------------------------------------------------

def test_valid_pivot_passes_the_catalogue_check_when_the_entity_offers_it():
    spec = spec_with(tile("pivot", ["customer_name", MONTH], [SUM]))
    assert vc(spec, s2_catalogue()) == []


def test_save_accepts_a_pivot_and_refuses_a_misshaped_one(client, dash):
    good = spec_with(tile("pivot", ["customer_name", MONTH], [SUM]))
    res = save(client, dash.sorento, OWNER, "Sales by person", good)
    assert res.status_code == 200, res.text
    assert res.json()["spec"]["tiles"][0]["show"] == "pivot"
    bad = spec_with(tile("pivot", ["customer_name"], [SUM]))
    body = assert_flat_error(save(client, dash.sorento, OWNER, "Bad", bad), 422, "spec_invalid")
    assert PIVOT_REASON in str(body)


# -- 7. builder: the tool schema and the prompt --------------------------------------------------------------

def test_default_draws_follow_shows_now():
    from modules.dashboards.builder_schema import DEFAULT_DRAWS, build_output_schema
    from modules.dashboards.spec import SHOWS_NOW

    # a product that does not say what it draws is taken as one from before contract v5
    assert DEFAULT_DRAWS == [s for s in SHOWS_NOW if s != "ranking"]
    schema = build_output_schema({})
    add = next(b for b in schema["properties"]["operations"]["items"]["oneOf"]
               if b["properties"]["op"]["const"] == "add_tile")
    assert set(NEW) <= set(add["properties"]["tile"]["properties"]["show"]["enum"])


def test_request_draws_with_the_new_shows_reach_the_tool_schema(client, dash, llm):
    with stub_fixtures(ops_out("ok")):
        res = turn(client, dash.sorento, OWNER, "x", catalogue_=s2_catalogue())
    assert res.status_code == 200, res.text
    schema = llm.calls[0]["output_schema"]
    add = next(b for b in schema["properties"]["operations"]["items"]["oneOf"]
               if b["properties"]["op"]["const"] == "add_tile")
    assert add["properties"]["tile"]["properties"]["show"]["enum"] == ["number", "line", "bar", "table", *NEW]


def _prompt():
    from modules.dashboards.services import builder_prompt as bp

    return bp


def test_prompt_teaches_the_owner_ask_as_a_pivot():
    bp = _prompt()
    lines = [line for line in bp.EXAMPLES.splitlines() if OWNER_ASK in line]
    assert len(lines) == 1, "the owner's ask is one example on one line"
    owner = lines[0]
    assert '"show": "pivot"' in owner
    assert '"group_by": ["agent", {"field": "doc_date", "bucket": "month"}]' in owner
    assert '"aggregates": [{"fn": "sum", "field": "signed_amount"}]' in owner


@pytest.mark.parametrize("show", ["pivot", "pie", "stacked_bar", "bar"])
def test_prompt_has_one_example_per_shape(show):
    assert f'"show": "{show}"' in _prompt().EXAMPLES


def test_prompt_examples_are_offered_only_when_drawn_and_use_the_catalogue():
    ex = _prompt().EXAMPLES.lower()
    assert "catalogue.draws" in ex
    assert "catalogue" in ex and "field names" in ex


def test_the_examples_reach_the_model_on_every_call(client, dash, llm):
    bad = add_op({"title": "Sales by person", "show": "pivot", "source": {"kind": "query", "spec": {
        "entity": "billing_document", "group_by": ["customer_name"], "aggregates": [SUM]}}})
    with stub_fixtures(ops_out("x", bad), ops_out("x", bad)):
        res = turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=s2_catalogue())
    assert_invalid_draft_reply(res)
    assert len(llm.calls) == 2
    for call in llm.calls:
        assert OWNER_ASK in str(call.get("system", ""))
    assert PIVOT_REASON in str(llm.calls[1])


def test_builder_turn_adds_a_pivot_chart(client, dash):
    pivot = {"title": "Sales by customer by month", "show": "pivot", "source": {"kind": "query", "spec": {
        "entity": "billing_document", "group_by": ["customer_name", MONTH], "aggregates": [SUM]}}}
    with stub_fixtures(ops_out("Showing invoiced sales by customer, months across.", add_op(pivot))):
        res = turn(client, dash.sorento, OWNER, OWNER_ASK, catalogue_=s2_catalogue(), draft=empty_draft())
    assert res.status_code == 200, res.text
    body = res.json()
    assert [t["show"] for t in body["draft"]["tiles"]] == ["pivot"]
    assert body["draft"]["tiles"][0]["source"]["spec"]["group_by"] == ["customer_name", MONTH]
    assert body["changed_tile_ids"] == ["t1"]


# -- 8. display.horizontal (owner Q3: both horizontal and vertical bars, crew s2) ---------------------------

HORIZONTAL_REASON = "Only a bar chart can be drawn sideways."


def with_display(t, **display):
    t["display"] = display
    return t


@pytest.mark.parametrize("show, group_by", [("bar", ["customer_name"]), ("stacked_bar", [MONTH, "customer_name"])])
@pytest.mark.parametrize("value", [True, False])
def test_horizontal_is_accepted_on_bar_and_stacked_bar(show, group_by, value):
    assert vs(spec_with(with_display(tile(show, group_by, [SUM]), horizontal=value))) == []


@pytest.mark.parametrize("show, group_by", [("line", [MONTH]), ("pie", ["customer_name"]),
                                            ("pivot", ["customer_name", MONTH]), ("table", ["customer_name"])])
def test_horizontal_true_is_refused_on_other_charts(show, group_by):
    problems = vs(spec_with(with_display(tile(show, group_by, [SUM]), horizontal=True)))
    assert_plain(problems)
    assert {"path": "tiles[0].display.horizontal", "reason": HORIZONTAL_REASON} in problems


def test_horizontal_false_or_absent_is_fine_anywhere():
    assert vs(spec_with(with_display(tile("line", [MONTH], [SUM]), horizontal=False))) == []
    assert vs(spec_with(tile("line", [MONTH], [SUM]))) == []


@pytest.mark.parametrize("bad", ["yes", 1])
def test_horizontal_must_be_true_or_false(bad):
    assert_plain(vs(spec_with(with_display(tile("bar", ["customer_name"], [SUM]), horizontal=bad))))


def _tile_schema(schema, op):
    b = next(b for b in schema["properties"]["operations"]["items"]["oneOf"] if b["properties"]["op"]["const"] == op)
    return b["properties"]["tile"]


@pytest.mark.parametrize("op", ["add_tile", "change_tile"])
def test_tool_schema_offers_display_horizontal_only(op):
    from modules.dashboards.builder_schema import build_output_schema

    t = _tile_schema(build_output_schema(s2_catalogue()), op)
    display = t["properties"]["display"]
    assert display["type"] == "object" and display["additionalProperties"] is False
    assert display["properties"] == {"horizontal": {"type": "boolean"}}
    assert "display" not in t["required"]


def test_prompt_ranking_example_is_horizontal():
    lines = [line for line in _prompt().EXAMPLES.splitlines() if '"limit": 5' in line]
    assert len(lines) == 1 and '"display": {"horizontal": true}' in lines[0]


def test_builder_turn_keeps_a_horizontal_ranking(client, dash):
    rank = {"title": "Top 5 customers", "show": "bar", "display": {"horizontal": True},
            "source": {"kind": "query", "spec": {"entity": "billing_document", "group_by": ["customer_name"],
                       "aggregates": [SUM], "sort": [{"field": "sum_sales_amount", "dir": "desc"}], "limit": 5}}}
    with stub_fixtures(ops_out("Top 5 customers by invoiced sales.", add_op(rank))):
        res = turn(client, dash.sorento, OWNER, "top 5 customers", catalogue_=s2_catalogue(), draft=empty_draft())
    assert res.status_code == 200, res.text
    assert res.json()["draft"]["tiles"][0]["display"] == {"horizontal": True}


# -- 9. contract v5: ranking, display.layout, periods that end today -------------------------------------------

RANKING_REASON = "A ranking needs one grouping and one to four totals."
LAYOUT_REASON = "Only a ranking can use this layout."
TO_DATE = ["mtd", "qtd", "ytd", "last_1m", "last_3m", "last_6m", "last_12m"]


def _v5_catalogue(ranking):
    cat = s2_catalogue()
    cat["draws"] = [d for d in cat["draws"] if d != "ranking"] + (["ranking"] if ranking else [])
    return cat


def _named_periods(schema):
    op = next(b for b in schema["properties"]["operations"]["items"]["oneOf"]
              if b["properties"]["op"]["const"] == "set_period")
    return op["properties"]["period"]["anyOf"][0]["enum"]


@pytest.mark.parametrize("totals", [1, 4])
def test_ranking_takes_one_grouping_and_one_to_four_totals(totals):
    assert vs(spec_with(tile("ranking", ["customer_name"], [SUM] * totals))) == []


@pytest.mark.parametrize("group_by, totals", [([], 1), ([MONTH], 1), (["customer_name", MONTH], 1),
                                              (["customer_name"], 0), (["customer_name"], 5)])
def test_ranking_of_another_shape_is_refused_plainly(group_by, totals):
    problems = vs(spec_with(tile("ranking", group_by, [SUM] * totals)))
    assert_plain(problems)
    assert RANKING_REASON in reasons(problems)


@pytest.mark.parametrize("layout", ["race", "podium"])
def test_layout_is_accepted_on_a_ranking_only(layout):
    assert vs(spec_with(with_display(tile("ranking", ["customer_name"], [SUM]), layout=layout))) == []
    problems = vs(spec_with(with_display(tile("bar", ["customer_name"], [SUM]), layout=layout)))
    assert_plain(problems)
    assert {"path": "tiles[0].display.layout", "reason": LAYOUT_REASON} in problems


def test_an_unknown_layout_is_refused_plainly():
    assert_plain(vs(spec_with(with_display(tile("ranking", ["customer_name"], [SUM]), layout="spiral"))))


@pytest.mark.parametrize("op", ["add_tile", "change_tile"])
def test_v5_words_are_offered_only_to_a_product_that_draws_a_ranking(op):
    """SS ships first: a product still on v4 would refuse these words, so the builder must not offer them to it."""
    from modules.dashboards.builder_schema import build_output_schema

    old, new = build_output_schema(_v5_catalogue(False)), build_output_schema(_v5_catalogue(True))
    assert "layout" not in _tile_schema(old, op)["properties"]["display"]["properties"]
    assert _tile_schema(new, op)["properties"]["display"]["properties"]["layout"]["enum"] == ["race", "podium"]
    assert "ranking" not in _tile_schema(old, op)["properties"]["show"]["enum"]
    assert not set(TO_DATE) & set(_named_periods(old))
    assert set(TO_DATE) <= set(_named_periods(new))


def _ranking(**extra):
    return {"title": "Customers", "show": "ranking", "source": {"kind": "query", "spec": {
        "entity": "billing_document", "group_by": ["customer_name"], "aggregates": [SUM]}}, **extra}


def _open_catalogue(ranking):
    """No entity says which charts it takes, so only ``draws`` can stop a word."""
    cat = _v5_catalogue(ranking)
    for e in cat["entities"]:
        e.pop("show", None)
    return cat


V5_OPS = {
    "period": {"op": "set_period", "period": "ytd"},
    "ranking": {"op": "add_tile", "tile": _ranking()},
    "podium": {"op": "add_tile", "tile": _ranking(display={"layout": "podium"})},
}


@pytest.mark.parametrize("draws", ["v4", None, [], "x"])
@pytest.mark.parametrize("word", list(V5_OPS))
def test_a_product_without_ranking_is_never_sent_a_v5_word(client, dash, llm, word, draws):
    """The tool schema only guides the model: a v5 word it answers with anyway is refused, retried once, not sent."""
    cat = _open_catalogue(False)
    if draws != "v4":
        cat["draws"] = draws
    with stub_fixtures(ops_out("ok", V5_OPS[word]), ops_out("ok", V5_OPS[word])):
        res = turn(client, dash.sorento, OWNER, "x", catalogue_=cat, draft=empty_draft())
    assert res.status_code == 200, res.text
    assert len(llm.calls) == 2
    assert res.json()["draft"] == empty_draft() and res.json()["changed_tile_ids"] == []


@pytest.mark.parametrize("word", list(V5_OPS))
def test_a_product_that_draws_a_ranking_gets_the_v5_words(client, dash, llm, word):
    with stub_fixtures(ops_out("ok", V5_OPS[word])):
        res = turn(client, dash.sorento, OWNER, "x", catalogue_=_open_catalogue(True), draft=empty_draft())
    assert res.status_code == 200, res.text
    assert len(llm.calls) == 1 and res.json()["draft"] != empty_draft()


def test_a_layout_added_to_a_chart_the_product_already_has_is_refused(client, dash, llm):
    """Only the look changes, so the chart is not among ``changed_tile_ids``."""
    draft = {**empty_draft(), "tiles": [{**_ranking(), "id": "t1"}]}
    op = {"op": "change_tile", "tile_id": "t1", "tile": _ranking(display={"layout": "podium"})}
    with stub_fixtures(ops_out("ok", op), ops_out("ok", op)):
        res = turn(client, dash.sorento, OWNER, "x", catalogue_=_open_catalogue(False), draft=draft)
    assert res.status_code == 200, res.text
    assert len(llm.calls) == 2 and res.json()["draft"] == draft


def test_v5_words_already_in_the_draft_do_not_block_another_change(client, dash, llm):
    draft = {**empty_draft(), "period": "ytd", "tiles": [{**_ranking(), "id": "t1"}]}
    with stub_fixtures(ops_out("ok", {"op": "set_title", "title": "Renamed"})):
        res = turn(client, dash.sorento, OWNER, "x", catalogue_=_open_catalogue(False), draft=draft)
    assert res.status_code == 200, res.text
    assert len(llm.calls) == 1 and res.json()["draft"]["title"] == "Renamed"


def test_prompt_teaches_the_ranking_and_keeps_the_sideways_bar_for_an_older_product():
    text = _prompt().EXAMPLES
    assert '{"show": "ranking"' in text
    assert "when catalogue.draws has no ranking" in text


def test_no_reason_says_pivot_or_an_internal_show_word():
    """Plan s7: no 'pivot', 'spec' or 'tile' on screen; reasons reach the user."""
    bad = [tile("pivot", [MONTH], [SUM], n=1), tile("pie", [MONTH], [SUM], n=2), tile("stacked_bar", [MONTH], [SUM], n=3),
           with_display(tile("line", [MONTH], [SUM], n=4), horizontal=True)]
    for r in reasons(vs(spec_with(*bad))):
        low = r.lower()
        assert not any(w in low for w in ("pivot", "spec", "tile", "stacked_bar", "horizontal")), r
