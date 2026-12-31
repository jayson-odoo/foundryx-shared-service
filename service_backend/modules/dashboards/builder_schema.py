"""The builder's tool ``output_schema``, built per request (contract sections 2 and 5).

The model answers by filling this schema, so it must say exactly what an operation and a chart look like:
one inline branch per operation (``op`` const, required keys, no extra keys) and the contract's query shape
for a chart's source, with ``show`` limited to what the product draws (``catalogue.draws``). Inline only:
no ``$ref``, no ``$defs`` and no ``strict`` (a live API can reject them). This is guidance for the model;
``spec.py`` stays the gate that decides what is accepted.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .spec import AGGREGATES, BUCKETS, FILTER_OPS, LAYOUTS, PERIODS, PERIODS_ALL, PERIODS_TO_DATE, SHOWS_NOW, final_lookup_round

# A product that does not say what it draws is taken as one from before contract v5.
DEFAULT_DRAWS = [s for s in SHOWS_NOW if s != "ranking"]
_PATH = r"^[a-z][a-z0-9_]{0,63}(\.[a-z][a-z0-9_]{0,63}){0,2}$"


def _path() -> Dict[str, Any]:
    return {"type": "string", "pattern": _PATH}


def _obj(properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _query() -> Dict[str, Any]:
    scalar = {"type": ["string", "number"]}
    value = {"anyOf": [{"type": "string", "maxLength": 200}, {"type": "number"}, {"type": "boolean"}, {"type": "null"},
                       {"type": "array", "maxItems": 100, "items": scalar}]}
    group_field = _obj({"field": _path(), "bucket": {"type": "string", "enum": list(BUCKETS)}}, ["field"])
    return _obj({
        "entity": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,63}$"},
        "filters": {"type": "array", "maxItems": 20, "items": _obj(
            {"field": _path(), "op": {"type": "string", "enum": list(FILTER_OPS)}, "value": value}, ["field", "op"])},
        "group_by": {"type": "array", "maxItems": 4, "items": {"anyOf": [_path(), group_field]}},
        "aggregates": {"type": "array", "maxItems": 8, "items": _obj(
            {"fn": {"type": "string", "enum": list(AGGREGATES)}, "field": _path()}, ["fn"])},
        "fields": {"type": "array", "maxItems": 8, "items": _path()},
        "sort": {"type": "array", "maxItems": 4, "items": _obj(
            {"field": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,127}$",
                       "description": "In a chart that groups or adds up, sort by a column it shows: a group field, or an aggregate named fn_field such as sum_sales_amount or count."},
             "dir": {"type": "string", "enum": ["asc", "desc"]}}, ["field"])},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
    }, ["entity"])


def _tile(draws: List[str], with_id: bool) -> Dict[str, Any]:
    display: Dict[str, Any] = {"horizontal": {"type": "boolean"}}
    if "ranking" in draws:
        display["layout"] = {"type": "string", "enum": list(LAYOUTS)}
    props: Dict[str, Any] = {
        "title": {"type": "string", "minLength": 1, "maxLength": 80},
        "show": {"type": "string", "enum": list(draws)},
        "source": _obj({"kind": {"type": "string", "enum": ["query"]}, "spec": _query()}, ["kind", "spec"]),
        "display": _obj(display, []),
    }
    required = ["title", "show", "source"]
    if with_id:
        props = {"id": {"type": "string", "pattern": r"^t[0-9]{1,3}$"}, **props}
        required = ["id", *required]
    return _obj(props, required)


def _op(name: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return _obj({"op": {"const": name}, **properties}, ["op", *required])


def product_draws(catalogue: Dict[str, Any]) -> List[str]:
    draws = catalogue.get("draws")
    if isinstance(draws, list) and draws and all(isinstance(d, str) for d in draws):
        return draws
    return DEFAULT_DRAWS


def new_words_not_drawn(before: Dict[str, Any], after: Dict[str, Any], catalogue: Dict[str, Any]) -> List[Dict[str, str]]:
    """Contract v5 words this turn put in for a product that does not draw ``ranking`` yet: it would refuse them.
    The schema only guides the model, so this is the gate. What the draft held before the turn is left alone."""
    if "ranking" in product_draws(catalogue):
        return []
    out: List[Dict[str, str]] = []
    if after.get("period") in PERIODS_TO_DATE and after.get("period") != before.get("period"):
        out.append({"path": "period", "reason": "The period must be one of: " + ", ".join(PERIODS) + "."})
    old = {t.get("id"): t for t in before.get("tiles") or []}
    for i, tile in enumerate(after.get("tiles") or []):
        if tile == old.get(tile.get("id")):
            continue
        if tile.get("show") == "ranking" or (tile.get("display") or {}).get("layout") is not None:
            out.append({"path": f"tiles[{i}].show", "reason": "A ranking cannot be drawn here. Use a bar sorted by its total."})
    return out


def build_output_schema(catalogue: Dict[str, Any]) -> Dict[str, Any]:
    draws = product_draws(catalogue)
    tile_id = {"type": "string", "pattern": r"^t[0-9]{1,3}$"}
    # A product that does not draw `ranking` yet predates contract v5 and refuses its period names too.
    periods = PERIODS_ALL if "ranking" in draws else PERIODS
    period = {"anyOf": [{"type": "string", "enum": list(periods)},
                        _obj({"from": {"type": "string"}, "to": {"type": "string"}}, ["from", "to"])]}
    ops = [
        _op("add_tile", {"tile": _tile(draws, True)}, ["tile"]),
        _op("change_tile", {"tile_id": tile_id, "tile": _tile(draws, False)}, ["tile_id", "tile"]),
        _op("remove_tile", {"tile_id": tile_id}, ["tile_id"]),
        _op("move_tile", {"tile_id": tile_id, "to": {"type": "integer", "minimum": 0}}, ["tile_id", "to"]),
        _op("set_title", {"title": {"type": "string", "minLength": 1, "maxLength": 80}}, ["title"]),
        _op("set_period", {"period": period}, ["period"]),
        _op("set_layout", {
            "tile_id": tile_id,
            "size": _obj({"w": {"type": "integer", "minimum": 1, "maximum": 4},
                          "h": {"type": "integer", "minimum": 1, "maximum": 4}}, ["w", "h"]),
            "position": _obj({"x": {"type": "integer", "minimum": 0, "maximum": 3},
                              "y": {"type": "integer", "minimum": 0, "maximum": 99}}, ["x", "y"]),
        }, ["tile_id"]),
        _op("ask", {"text": {"type": "string", "minLength": 1},
                    "options": {"type": "array", "minItems": 2, "maxItems": 5,
                                "items": {"type": "string", "minLength": 1, "maxLength": 60}}}, ["text", "options"]),
    ]
    props: Dict[str, Any] = {
        "reply": {"type": "string", "description": (
            "One or two short sentences for the user. Talk about charts by their title and about data by its label "
            "as the user sees it, never by chart ids such as t1 or field keys such as sales_amount. If you assumed a "
            "reading, state it in one line that starts with the basis: the kind of document the figure is counted "
            "from, in the plain words of that data's label (figures counted from invoices or billing documents are "
            "invoiced sales, from orders are ordered, from deliveries are delivered), then the field's note, for "
            "example: Showing invoiced sales (net of tax, credit notes deducted) by month for this year.")},
        "operations": {"type": "array", "items": {"oneOf": ops}},
    }
    if final_lookup_round(catalogue):  # v4: the last call offers no lookup, so the model answers from what it has
        return {"type": "object", "properties": props, "required": ["operations"]}
    props["need_entities"] = {"type": "array", "items": {"type": "string"}}
    if any(isinstance(f, dict) and f.get("resolvable") is True for e in catalogue.get("entities") or [] if isinstance(e, dict)
           for f in [*(e.get("fields") or []), *(f for r in e.get("relations") or [] if isinstance(r, dict) for f in r.get("fields") or [])]):
        props["need_names"] = {"type": "array", "minItems": 1, "maxItems": 5, "items": _obj(
            {"entity": {"type": "string"}, "field": {"type": "string"}, "text": {"type": "string", "maxLength": 120}},
            ["entity", "field", "text"])}
    return {
        "type": "object",
        "properties": props,
        "required": ["operations"],
    }
