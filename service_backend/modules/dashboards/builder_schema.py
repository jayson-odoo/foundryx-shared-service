"""The builder's tool ``output_schema``, built per request (contract sections 2 and 5).

The model answers by filling this schema, so it must say exactly what an operation and a chart look like:
one inline branch per operation (``op`` const, required keys, no extra keys) and the contract's query shape
for a chart's source, with ``show`` limited to what the product draws (``catalogue.draws``). Inline only:
no ``$ref``, no ``$defs`` and no ``strict`` (a live API can reject them). This is guidance for the model;
``spec.py`` stays the gate that decides what is accepted.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .spec import AGGREGATES, BUCKETS, FILTER_OPS, PERIODS, SHOWS_NOW

DEFAULT_DRAWS = list(SHOWS_NOW)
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
            {"field": {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,127}$"},
             "dir": {"type": "string", "enum": ["asc", "desc"]}}, ["field"])},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200},
    }, ["entity"])


def _tile(draws: List[str], with_id: bool) -> Dict[str, Any]:
    props: Dict[str, Any] = {
        "title": {"type": "string", "minLength": 1, "maxLength": 80},
        "show": {"type": "string", "enum": list(draws)},
        "source": _obj({"kind": {"type": "string", "enum": ["query"]}, "spec": _query()}, ["kind", "spec"]),
    }
    required = ["title", "show", "source"]
    if with_id:
        props = {"id": {"type": "string", "pattern": r"^t[0-9]{1,3}$"}, **props}
        required = ["id", *required]
    return _obj(props, required)


def _op(name: str, properties: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return _obj({"op": {"const": name}, **properties}, ["op", *required])


def build_output_schema(catalogue: Dict[str, Any]) -> Dict[str, Any]:
    draws = catalogue.get("draws")
    if not (isinstance(draws, list) and draws and all(isinstance(d, str) for d in draws)):
        draws = DEFAULT_DRAWS
    tile_id = {"type": "string", "pattern": r"^t[0-9]{1,3}$"}
    period = {"anyOf": [{"type": "string", "enum": list(PERIODS)},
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
    return {
        "type": "object",
        "properties": {
            "reply": {"type": "string", "description": "One or two short sentences for the user. If you assumed a reading, say the assumption in one line."},
            "operations": {"type": "array", "items": {"oneOf": ops}},
            "need_entities": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["operations"],
    }
