"""Suggest-layout inputs and point fields for the studio (SS-STUDIO-ADAPTER-S4 G2).

- The CRM catalogue maps to the suggest rules' product / category shapes exactly as the public
  planner maps them (C1 snake_case -> camelCase), so ``suggest.py`` sees the same data.
- A product's symbol: in SS every symbol offers every product (``symbols.py``), so the studio's
  symbol-default path cannot single one out and the studio falls back to its own name + code rule
  (fork ``sorento/simple/place.ts`` ``groupOf``). Mirrored here so a suggestion and a manual place agree.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

_SYMBOLS = {s["standard_key"]: s for s in json.loads(Path(__file__).with_name("standard_symbols.json").read_text())["items"]}

# Fork place.ts groupOf, in its order: the first group whose words appear in name + code wins, else "ft".
_GROUPS = (
    ("wc", ("toilet", "wc", "water closet")),
    ("wb", ("basin", "vanity", "sink", "tap", "faucet", "mirror")),
)
FALLBACK_SYMBOL = "ft"


def suggest_product(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "code": row.get("code"), "categoryCode": row.get("category_code"),
        "lengthMm": row.get("length_mm"), "widthMm": row.get("width_mm"), "heightMm": row.get("height_mm"),
        "frontSide": row.get("front_side"), "mountingHeightMm": row.get("mounting_height_mm"),
    }


def suggest_categories(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"code": c.get("code"), "name": c.get("name"), "displayOrder": c.get("display_order")} for c in rows]


def symbol_for(row: Dict[str, Any]) -> str:
    text = f"{row.get('name') or ''} {row.get('code') or ''}".lower()
    for key, words in _GROUPS:
        if any(word in text for word in words):
            return key
    return FALLBACK_SYMBOL


def ref_prefix(symbol_key: str) -> Optional[str]:
    symbol = _SYMBOLS.get(symbol_key)
    return symbol["ref_prefix"] if symbol else None
