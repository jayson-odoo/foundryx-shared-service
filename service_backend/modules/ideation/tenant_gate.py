"""The ONE tenant-state gate for every public Feedback (ideation) entry point.

FOSS-24: the portal and share routes refused a suspended tenant or a
deactivated Feedback module, but the embed (``/embed/*``) and the intake
gateway (``/ideation/intake/*``) did not - each public route family carried
its own copy of the check, or none. Every public entry now asks this module:

- portal / share links / phone step: ``services.portal._tenant_ok``
- BR build write-back key: ``build_auth.get_build_key``
- embed token mint + resolve: ``services.embed.verify_and_mint`` /
  ``resolve_embed_token`` (``assert_ideation_serves``)
- intake + intake reads (workspace API key): ``require_ideation_api_workspace``

A tenant serves Feedback while it exists, its sign-in is allowed (not
suspended or archived, the core lifecycle chokepoint) and the Feedback module
is ACTIVE for it. Read fresh per request, like ``require_module``.
"""
from fastapi import Depends
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db, release_read_transactions
from app.models.tenant import Tenant
from app.repositories.module_repository import ModuleRepository
from modules.omnichannel.api_auth import ApiWorkspace, get_api_workspace

MODULE_NAME = "ideation"

NOT_ENABLED_CODE = "service_not_enabled"
NOT_ENABLED_MESSAGE = "This service is not enabled for this tenant."


class FeedbackNotServed(Exception):
    """The tenant is suspended/archived or has the Feedback module off."""

    status_code = 403
    code = NOT_ENABLED_CODE
    message = NOT_ENABLED_MESSAGE


def ideation_serves(db: Session, tenant_id: str, *, missing_row_serves: bool = False) -> bool:
    """Tenant exists, may sign in, and Feedback is active.

    ``missing_row_serves=True`` (public status links only) keeps serving a
    tenant that has no ideation module row at all, as those links did before
    FOSS-24; a row that is not active still refuses."""
    if not tenant_id:
        return False
    tenant = db.get(Tenant, tenant_id)
    if tenant is None or not tenant.signin_allowed:
        return False
    modules = ModuleRepository(db)
    if modules.is_active(tenant_id, MODULE_NAME):
        return True
    return missing_row_serves and modules.installed_version(tenant_id, MODULE_NAME) is None


def assert_ideation_serves(db: Session, tenant_id: str) -> None:
    if not ideation_serves(db, tenant_id):
        raise FeedbackNotServed()


def require_ideation_api_workspace(
    api_ws: ApiWorkspace = Depends(get_api_workspace),
    db: Session = Depends(get_db),
) -> ApiWorkspace:
    """``get_api_workspace`` (key, per-key limits, omnichannel binding) plus
    the Feedback gate. The intake routes depend on this, never on the bare
    omnichannel key dependency."""
    if not ideation_serves(db, api_ws.tenant_id):
        raise ApiError(403, NOT_ENABLED_CODE, NOT_ENABLED_MESSAGE)
    # get_api_workspace released its read transaction before yielding; the
    # gate's reads opened a new one, so release it again before slow work.
    release_read_transactions()
    return api_ws
