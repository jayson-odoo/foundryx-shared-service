"""The sign-in that pulls the designer studio's private image (plan planner3d-studio s5, AC-7).

A robot GitHub account with a ``read:packages`` token, kept as an ordinary integration connection of the PLATFORM
tenant: the image serves the whole host, so no other workspace sees or makes this connection (``platform_only``).
``scripts/blue_green_deploy.sh`` runs this module in the new backend container and hands the answer to
``docker login`` on a pipe; it is printed to that pipe only. The token goes to ghcr.io and nowhere else.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.orm import Session

from app.integrations.base import FieldProblem, TestResult
from app.models.tenant import PLATFORM_TENANT_ID
from app.repositories.connection_repository import ConnectionRepository
from app.secrets import decrypt_secret

PROVIDER = "studio_image_registry"
REGISTRY = "https://ghcr.io"
IMAGE = "jayson-odoo/sorento-designer"  # docker-compose.yml services.studio.image, without host and tag
USERNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")  # GitHub's own rule, so never a ":" or a space

# Test seam: None = the real network; tests set an ``httpx.MockTransport``.
TRANSPORT: Optional[httpx.BaseTransport] = None


class StudioImageRegistryProvider:
    provider = PROVIDER
    type = "image_registry"
    title = "Designer image"
    description = "The GitHub account that downloads the 3D designer's private image at each deploy."
    icon = "package"
    test_label = "Test connection"
    test_target = None
    platform_only = True

    def fields(self) -> List[Dict[str, Any]]:
        return [
            {"key": "username", "label": "GitHub user name", "type": "text", "required": True},
            {"key": "token", "label": "Token (read:packages)", "type": "password", "required": True, "secret": True},
        ]

    def validate_config(self, config: Dict[str, Any]) -> Optional[str]:
        if not USERNAME.fullmatch(str(config.get("username") or "")):
            return FieldProblem("username", "Enter the GitHub user name: letters, numbers and dashes only.")
        return None

    def test(self, config: Dict[str, Any], credentials: Dict[str, Any], target: Optional[str] = None) -> TestResult:
        username, token = str(config.get("username") or ""), str((credentials or {}).get("token") or "").strip()
        if not token:
            return TestResult(ok=False, message="Enter the token.")
        try:
            with httpx.Client(base_url=REGISTRY, timeout=15, transport=TRANSPORT) as client:
                sign_in = client.get(
                    "/token", params={"service": "ghcr.io", "scope": f"repository:{IMAGE}:pull"}, auth=(username, token)
                )
                if sign_in.status_code in (401, 403):
                    return TestResult(ok=False, message="GitHub refused this user name and token.")
                sign_in.raise_for_status()
                bearer = {"Authorization": f"Bearer {sign_in.json()['token']}"}
                read = client.get(f"/v2/{IMAGE}/tags/list", headers=bearer)
                if read.status_code in (401, 403, 404):
                    return TestResult(ok=False, message=f"This account cannot read {IMAGE}. Give it read access to the package.")
                read.raise_for_status()
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return TestResult(ok=False, message="GitHub did not answer. Try again in a minute.")
        return TestResult(ok=True, message=f"Connected. This account can download {IMAGE}.")


def sign_in(db: Session) -> Optional[str]:
    """``user:token`` of the operator's connection, or None when there is none that can be read."""
    row = ConnectionRepository(db).get_by_provider(PLATFORM_TENANT_ID, PROVIDER)
    if row is None:
        return None
    try:
        token = str((decrypt_secret(row.credentials_json) or {}).get("token") or "").strip()
    except Exception:  # noqa: BLE001 - a changed master key, or a damaged row: the same as no sign-in
        return None
    username = str((row.config_json or {}).get("username") or "")
    return f"{username}:{token}" if token and USERNAME.fullmatch(username) else None


def main() -> None:
    from app.database import SessionLocal

    with SessionLocal() as db:
        found = sign_in(db)
    if found:
        print(found)


if __name__ == "__main__":
    main()
