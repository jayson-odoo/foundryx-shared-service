"""The sign-in that pulls the designer studio's private image (plan planner3d-studio s5, AC-7).

A robot GitHub account with a ``read:packages`` token, kept as an ordinary integration connection. The image serves the
whole host, so only two workspaces are offered it: the platform tenant and the home workspace, the one that signs in at
the platform's own address (``FRONTEND_URL``). Its admins replace the token and never read it back.
``scripts/blue_green_deploy.sh`` runs this module in the new backend container and hands the answer to
``docker login`` on a pipe; it is printed to that pipe only. The token goes to ghcr.io and nowhere else.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.base import FieldProblem, TestResult
from app.models.tenant import DEFAULT_TENANT_SLUG, PLATFORM_TENANT_ID, RESERVED_TENANT_SLUGS, Tenant, is_valid_tenant_slug
from app.repositories.connection_repository import ConnectionRepository
from app.secrets import decrypt_secret

PROVIDER = "studio_image_registry"
REGISTRY = "https://ghcr.io"
IMAGE = "jayson-odoo/sorento-designer"  # docker-compose.yml services.studio.image, without host and tag
USERNAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")  # GitHub's own rule, so never a ":" or a space

# Test seam: None = the real network; tests set an ``httpx.MockTransport``.
TRANSPORT: Optional[httpx.BaseTransport] = None


def home_slug(url: str) -> Optional[str]:
    """The workspace that signs in at ``url``: ``deriveTenantSlug`` of the sign-in page (service_frontend/lib/tenant.ts)."""
    host = urlsplit(url).hostname
    if not host:
        return None
    labels = host.split(".")
    if len(labels) < 3 and not (len(labels) == 2 and labels[1] == "localhost"):
        return DEFAULT_TENANT_SLUG
    infra = labels[0] in RESERVED_TENANT_SLUGS - {"platform", DEFAULT_TENANT_SLUG}
    if infra or all(x.isdigit() for x in labels) or not is_valid_tenant_slug(labels[0]):
        return DEFAULT_TENANT_SLUG
    return labels[0]


def home_tenant_id(db: Session) -> Optional[str]:
    slug = home_slug(settings.frontend_url)
    return db.query(Tenant.id).filter(Tenant.slug == slug).scalar() if slug else None


class StudioImageRegistryProvider:
    provider = PROVIDER
    type = "image_registry"
    title = "Designer image"
    description = "The GitHub account that downloads the 3D designer's private image at each deploy."
    icon = "package"
    test_label = "Test connection"
    test_target = None
    platform_only = True

    def also_offered_to(self, db: Session, tenant_id: str) -> bool:
        return tenant_id == home_tenant_id(db)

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
    """``user:token`` of the home workspace's connection, else the operator's; None when neither can be read."""
    for tenant_id in (home_tenant_id(db), PLATFORM_TENANT_ID):
        found = _sign_in_of(db, tenant_id) if tenant_id else None
        if found:
            return found
    return None


def _sign_in_of(db: Session, tenant_id: str) -> Optional[str]:
    row = ConnectionRepository(db).get_by_provider(tenant_id, PROVIDER)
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
