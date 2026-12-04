"""CRM events connection provider - the tenant's CRM install, on core integrations.

Reuses the core ``connections`` table + the standard ``/settings/integrations``
Resource shell (no bespoke UI): config ``baseUrl``; write-only, Fernet-encrypted
secrets ``signingSecret`` (the CRM install's one signing secret - verifies S1
signals and S2 reads), ``readKey`` (X-API-Key for R1) and ``winsKey`` (X-API-Key
for R2 - a separate grant on the CRM side).

``test()`` is a harmless authenticated READ (R1 for an event code that cannot
exist): a 404 ``event_not_found`` proves the key works, 401/403 is a rejected
key. It never calls R2 - a Test button may never write.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from app.integrations.base import TestResult

CRM_EVENTS_PROVIDER = "crm_events"
CRM_EVENTS_TYPE = "events_crm"
_PROBE_COMPANY = "__PROBE__"
_PROBE_CODE = "__probe__"

R1_PATH = "/api/v1/external/connector/v1/events/{company}/{code}"
R2_PATH = "/api/v1/external/connector/v1/events/{company}/{code}/wins"


class CrmEventsProvider:
    provider = CRM_EVENTS_PROVIDER
    type = CRM_EVENTS_TYPE
    title = "CRM events"
    description = "Read events from the CRM and send EcoHub winners back to it."
    icon = "calendar"
    test_label = "Test connection"
    test_target = None

    def fields(self) -> List[Dict[str, Any]]:
        return [
            {"key": "baseUrl", "label": "CRM base URL", "type": "text", "required": True,
             "placeholder": "https://crm.example.com"},
            {"key": "signingSecret", "label": "Signing secret", "type": "password",
             "required": True, "secret": True},
            {"key": "readKey", "label": "Event read key", "type": "password",
             "required": True, "secret": True},
            {"key": "winsKey", "label": "Winners key", "type": "password",
             "required": True, "secret": True},
        ]

    def test(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        target: Optional[str] = None,
        *,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> TestResult:
        base_url = str(config.get("baseUrl", "")).strip().rstrip("/")
        if not base_url.lower().startswith("https://"):
            return TestResult(ok=False, message="The CRM base URL must start with https://.")
        read_key = str(credentials.get("readKey", "")).strip()
        if not read_key:
            return TestResult(ok=False, message="Enter the event read key.")
        url = base_url + R1_PATH.format(company=_PROBE_COMPANY, code=_PROBE_CODE)
        try:
            with httpx.Client(timeout=10.0, transport=transport) as client:
                response = client.get(url, headers={"X-API-Key": read_key})
        except httpx.HTTPError:
            return TestResult(ok=False, message=f"Could not reach the CRM at {base_url}.")
        if response.status_code == 403 and _code_of(response) == "planner_company_unresolved":
            # Authenticated; the probe company simply does not exist in the CRM.
            return TestResult(ok=True, message=f"Connected to the CRM at {base_url}.")
        if response.status_code in (401, 403):
            return TestResult(ok=False, message="The CRM rejected the event read key.")
        if response.status_code >= 500:
            return TestResult(
                ok=False,
                message=f"Reached {base_url} but the CRM returned an error ({response.status_code}).",
            )
        return TestResult(ok=True, message=f"Connected to the CRM at {base_url}.")


def _code_of(response: httpx.Response) -> Optional[str]:
    try:
        body = response.json()
    except ValueError:
        return None
    return body.get("code") if isinstance(body, dict) else None
