"""Price preview of a studio design: MEP points with a product code, priced from the CRM list price
(plan D9). Cabinet parts are not offered, so ``lines`` stays empty. Money = 2-decimal strings."""
from __future__ import annotations

from collections import OrderedDict
from typing import Any, Dict, List

from .products import money, price_number

CURRENCY = "MYR"


def _points(body: Any) -> List[Dict[str, Any]]:
    mep = body.get("mep") if isinstance(body, dict) else None
    points = mep.get("points") if isinstance(mep, dict) else None
    if isinstance(points, list):
        return [p for p in points if isinstance(p, dict)]
    draft = body.get("draft") if isinstance(body, dict) else None
    out: List[Dict[str, Any]] = []
    for level in (draft or {}).get("levels") or []:
        if isinstance(level, dict):
            out.extend(p for p in level.get("mepPoints") or [] if isinstance(p, dict))
    return out


def preview(rows: List[Dict[str, Any]], body: Any) -> Dict[str, Any]:
    by_code = {r["code"]: r for r in rows}
    lines: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
    missing: List[Dict[str, Any]] = []
    currency = CURRENCY
    for p in _points(body):
        code = p.get("productId")
        if not isinstance(code, str) or not code:
            continue
        ref = p.get("ref") if isinstance(p.get("ref"), str) else ""
        row = by_code.get(code)
        if row is None:
            missing.append({"point_id": p.get("id"), "ref": ref, "product_id": code, "reason": "This product is no longer in the catalogue."})
            continue
        currency = row.get("currency") or currency
        line = lines.setdefault(code, {"row": row, "refs": [], "discipline": p.get("discipline") if p.get("discipline") in ("E", "P") else "P"})
        line["refs"].append(ref)
    out_lines = []
    plumbing = electrical = 0.0
    for code, line in lines.items():
        row, qty = line["row"], len(line["refs"])
        unit = price_number(row)
        total = unit * qty
        if line["discipline"] == "E":
            electrical += total
        else:
            plumbing += total
        out_lines.append({
            "product_id": code, "sku": code, "name": row["name"], "description": row["name"], "discipline": line["discipline"],
            "quantity": str(qty), "uom_code": "pcs", "unit_price": money(unit), "total_price": money(total),
            "cost_price": None, "total_cost": None, "refs": line["refs"],
        })
    total = plumbing + electrical
    return {
        "currency": currency, "lines": [], "incompleteGroups": [], "unmapped": [], "total": money(total),
        "mep": {
            "version": 1, "priced": True, "lines": out_lines, "missing": missing, "issues": [],
            "plumbing_total": money(plumbing), "electrical_total": money(electrical),
            "total_price": money(total), "total_cost": None,
        },
    }
