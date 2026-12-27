"""ecohub-nextjs #1473 - the Condition operators: exists, does not exist, text
does not contain, "some time ago" on dates, and negative operators that are
True for an empty value in a tree the editor marked ``emptyAware``. An unmarked
tree (every tree published before) keeps the result it had.
"""
from datetime import timedelta

import pytest

from app.clock import now
from app.rule_engine.evaluator import evaluate

from tests.test_rule_engine import cond, group


def marked(*rules, combinator="and"):
    return {**group(combinator, *rules), "emptyAware": True}


EMPTY = [None, "", "   ", []]


@pytest.mark.parametrize("value", EMPTY)
def test_exists_and_does_not_exist_on_empty(value):
    facts = {"a": value}
    assert not evaluate(marked(cond("a", "exists")), facts)
    assert evaluate(marked(cond("a", "not_exists")), facts)


@pytest.mark.parametrize("value", ["x", 0, False, ["t"], 12.5])
def test_exists_and_does_not_exist_on_a_value(value):
    facts = {"a": value}
    assert evaluate(marked(cond("a", "exists")), facts)
    assert not evaluate(marked(cond("a", "not_exists")), facts)


def test_missing_fact_does_not_exist():
    assert evaluate(marked(cond("a", "not_exists")), {})


def test_does_not_contain_text():
    tree = marked(cond("a", "does_not_contain", "Pen"))
    assert not evaluate(tree, {"a": "penang"})
    assert evaluate(tree, {"a": "Johor"})
    assert evaluate(tree, {"a": None})


@pytest.mark.parametrize(
    "operator,value",
    [("neq", "Penang"), ("not_in", ["Penang"]), ("not_contains", ["Penang"]), ("does_not_contain", "Penang")],
)
@pytest.mark.parametrize("empty", EMPTY)
def test_negative_operators_are_true_for_an_empty_value(operator, value, empty):
    assert evaluate(marked(cond("a", operator, value)), {"a": empty})


@pytest.mark.parametrize(
    "operator,value",
    [("eq", "Penang"), ("contains", "Pen"), ("in", ["Penang"]), ("contains_any", ["x"]), ("gt", 1), ("is_false", None)],
)
def test_positive_operators_stay_false_for_an_empty_value(operator, value):
    assert not evaluate(marked(cond("a", operator, value)), {"a": None})


@pytest.mark.parametrize("operator,value", [("neq", "Penang"), ("not_in", ["Penang"]), ("not_contains", ["x"])])
def test_an_unmarked_tree_keeps_the_old_result_for_an_empty_value(operator, value):
    """Published automations (and every other consumer of the engine) keep their
    present result: a missing value answers False for every old operator."""
    assert not evaluate(group("and", cond("a", operator, value)), {"a": None})


def test_the_marker_on_the_root_reaches_nested_groups():
    tree = marked(group("or", cond("a", "neq", "x")))
    assert evaluate(tree, {})


def test_a_number_answer_compares_as_a_number():
    tree = marked(cond("a", "gt", 10))
    assert evaluate(tree, {"a": "12"})
    assert not evaluate(tree, {"a": "9"})


@pytest.mark.parametrize("unit,step", [("minutes", "minutes"), ("hours", "hours"), ("days", "days")])
def test_more_than_and_less_than_some_time_ago(unit, step):
    ago = (now() - timedelta(**{step: 3})).isoformat()
    older = marked(cond("a", "older_than", {"amount": 2, "unit": unit}))
    newer = marked(cond("a", "newer_than", {"amount": 2, "unit": unit}))
    assert evaluate(older, {"a": ago})
    assert not evaluate(newer, {"a": ago})
    recent = (now() - timedelta(**{step: 1})).isoformat()
    assert not evaluate(older, {"a": recent})
    assert evaluate(newer, {"a": recent})


def test_a_future_time_is_not_some_time_ago():
    later = (now() + timedelta(hours=1)).isoformat()
    assert not evaluate(marked(cond("a", "newer_than", {"amount": 2, "unit": "hours"})), {"a": later})
    assert not evaluate(marked(cond("a", "older_than", {"amount": 2, "unit": "hours"})), {"a": later})


@pytest.mark.parametrize(
    "operand",
    [None, "2", {"amount": "x", "unit": "hours"}, {"amount": 2, "unit": "weeks"}, {"amount": -1, "unit": "days"}, {"amount": 10**12, "unit": "days"}],
)
def test_a_broken_duration_fails_closed(operand):
    ago = (now() - timedelta(days=3)).isoformat()
    assert not evaluate(marked(cond("a", "older_than", operand)), {"a": ago})
    assert not evaluate(marked(cond("a", "older_than", operand)), {"a": None})


@pytest.mark.parametrize(
    "operator, operand, expected",
    [
        ("eq", "b", True),
        ("eq", "z", False),
        ("neq", "b", False),
        ("neq", "z", True),
        ("in", ["z", "a"], True),
        ("not_in", ["z", "a"], False),
    ],
)
def test_a_value_holding_several_choices_compares_by_membership(operator, operand, expected):
    tree = marked(cond("x", operator, operand))
    assert evaluate(tree, {"x": ["a", "b"]}) is expected
