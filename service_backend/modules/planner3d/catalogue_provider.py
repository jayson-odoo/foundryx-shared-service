"""Catalogue connection provider ``planner_catalogue`` (PLANNER-3D-PUBLIC-S1, contract 7.2).

Points the public planner at the tenant's CRM product catalogue (C1). Configured on the
standard integrations screen like every other connection: the CRM address, the company
code the Test reads with, and the API key (write-only secret, Fernet in
``credentials_json``, sent as ``X-API-Key``, never echoed or logged).

``test()`` reads the catalogue exactly as the public page does and says how many
products have an approved 3D model: that number is the honest answer to "how many
products can a customer place", read from the API, never guessed.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.integrations.base import TestResult

from .services import catalogue_service


class PlannerCatalogueProvider:
    provider = catalogue_service.PROVIDER_KEY
    type = catalogue_service.CONNECTION_TYPE
    title = "Product catalogue"
    description = "The product catalogue the bathroom planner shows: products with an approved 3D model."
    icon = "package"
    test_label = "Test connection"
    test_target = None

    def fields(self) -> List[Dict[str, Any]]:
        return [
            {"key": "baseUrl", "label": "CRM address", "type": "text", "required": True,
             "placeholder": "https://crm.example.com"},
            {"key": "companyCode", "label": "Company code", "type": "text", "required": True},
            {"key": "apiKey", "label": "API key", "type": "password", "required": True, "secret": True},
        ]

    def test(self, config: Dict[str, Any], credentials: Dict[str, Any], target: Optional[str] = None) -> TestResult:
        base_url = str(config.get("baseUrl") or "").strip()
        company = str(config.get("companyCode") or "").strip()
        api_key = str((credentials or {}).get("apiKey") or "").strip()
        if not base_url.lower().startswith("https://"):
            return TestResult(ok=False, message="The CRM address must start with https://.")
        if not company:
            return TestResult(ok=False, message="Enter the company code.")
        if not api_key:
            return TestResult(ok=False, message="Enter the API key.")
        try:
            rows = catalogue_service.placeable_rows(catalogue_service.crm_source(base_url, api_key), company)
        except catalogue_service.CatalogueUnavailable:
            return TestResult(ok=False, message=f"Could not read the catalogue at {base_url}.")
        count = len(rows)
        noun = "product has" if count == 1 else "products have"
        return TestResult(ok=True, message=f"Connected. {count} {noun} an approved 3D model.")
