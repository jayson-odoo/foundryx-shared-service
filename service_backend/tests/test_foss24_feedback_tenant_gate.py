"""FOSS-24 (b) - one tenant-state gate for the public Feedback routes.

Exploit: the Feedback embed (``/embed/*``, CRM iframe) and the intake gateway
(``/ideation/intake/*``, workspace API key) kept serving a tenant whose
sign-in is blocked (suspended) or whose Feedback module is deactivated; the
portal and share routes already refused. Every public Feedback entry point now
goes through ``modules.ideation.tenant_gate``. Fake ids and secrets only.
"""
from app.models import DEFAULT_TENANT_ID
from tests.test_ideation_embed import (  # noqa: F401
    _assertion,
    _seed_connection,
    _session,
    ideation_client,
)
from tests.test_ideation_intake_contract import _key_auth, _mint_key

REFUSED = {"code": "service_not_enabled", "message": "This service is not enabled for this tenant."}


def _set_tenant(factory, status_key):
    from app.models.status import TENANT_STATUS_IDS
    from app.models.tenant import Tenant

    db = factory()
    try:
        db.query(Tenant).filter(Tenant.id == DEFAULT_TENANT_ID).update(
            {Tenant.status_id: TENANT_STATUS_IDS[status_key]}, synchronize_session=False
        )
        db.commit()
    finally:
        db.close()


def _set_module(factory, status):
    from app.models.module import Module, TenantModule

    db = factory()
    try:
        module_id = db.query(Module.id).filter(Module.name == "ideation").scalar()
        db.query(TenantModule).filter(
            TenantModule.tenant_id == DEFAULT_TENANT_ID, TenantModule.module_id == module_id
        ).update({TenantModule.status: status}, synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _suspend(factory):
    _set_tenant(factory, "SUSPENDED")


def _module_off(factory):
    _set_module(factory, "INACTIVE")


def _embed_token(client):
    _seed_connection(client._factory)
    res = _session(client)
    assert res.status_code == 200, res.text
    return res.json()["token"]


def _embed_calls(client, token):
    bearer = {"Authorization": f"Bearer {token}"}
    return [
        _session(client),
        client.post("/embed/validate", json={"token": token}),
        client.get("/embed/ideas", headers=bearer),
        client.get("/embed/board", headers=bearer),
    ]


def _intake_calls(client, key):
    return [
        client.get("/ideation/intake/products", headers=_key_auth(key)),
        client.get("/ideation/intake/idea-types", headers=_key_auth(key)),
    ]


def test_active_tenant_embed_and_intake_still_serve(ideation_client):
    """Who loses access: nobody on an active tenant with Feedback on."""
    token = _embed_token(ideation_client)
    for res in _embed_calls(ideation_client, token):
        assert res.status_code == 200, res.text
    key = _mint_key(ideation_client._factory)
    for res in _intake_calls(ideation_client, key):
        assert res.status_code == 200, res.text


def test_suspended_tenant_embed_is_refused(ideation_client):
    token = _embed_token(ideation_client)
    _suspend(ideation_client._factory)
    for res in _embed_calls(ideation_client, token):
        assert res.status_code == 403, res.text
        assert res.json()["error"] == {**res.json()["error"], **REFUSED}


def test_module_off_embed_is_refused(ideation_client):
    token = _embed_token(ideation_client)
    _module_off(ideation_client._factory)
    for res in _embed_calls(ideation_client, token):
        assert res.status_code == 403, res.text
        assert res.json()["error"]["code"] == "service_not_enabled"


def test_suspended_tenant_intake_is_refused(ideation_client):
    key = _mint_key(ideation_client._factory)
    _suspend(ideation_client._factory)
    for res in _intake_calls(ideation_client, key):
        assert res.status_code == 403, res.text


def test_module_off_intake_is_refused(ideation_client):
    key = _mint_key(ideation_client._factory)
    _module_off(ideation_client._factory)
    for res in _intake_calls(ideation_client, key):
        assert res.status_code == 403, res.text
        assert res.json()["error"] == {**res.json()["error"], **REFUSED}
    create = ideation_client.post(
        "/ideation/intake/create-idea", headers=_key_auth(key),
        json={"product_id": "p", "message_text": "hello"},
    )
    assert create.status_code == 403, create.text


def test_one_shared_gate_backs_every_public_feedback_entry():
    """The gate is ONE function: the portal/share check, the status page, the
    build key, the embed token and the intake key all call it (no per-route
    copy)."""
    import inspect

    from modules.ideation import build_auth, tenant_gate
    from modules.ideation.routers import intake, intake_reads
    from modules.ideation.services import embed, portal, public_status

    assert "ideation_serves" in inspect.getsource(portal._tenant_ok)
    assert "ideation_serves" in inspect.getsource(build_auth.get_build_key)
    assert "ideation_serves" in inspect.getsource(public_status.PublicIdeaStatusService._load)
    assert "_assert_tenant_serves" in inspect.getsource(embed.resolve_embed_token)
    assert "_assert_tenant_serves" in inspect.getsource(embed.verify_and_mint)
    assert "assert_ideation_serves" in inspect.getsource(embed._assert_tenant_serves)
    for router in (intake, intake_reads):
        src = inspect.getsource(router)
        assert "get_api_workspace)" not in src
        assert "require_ideation_api_workspace" in src
    assert callable(tenant_gate.require_ideation_api_workspace)


# ── Backfill: a tenant already using Feedback with no module row ─────────────
# Before the gate, intake and embed never read the tenant's Feedback module
# row, so a tenant could use them with no row at all (an embed connection set
# up by script, say). Bootstrap gives such a tenant an ACTIVE row, so no call
# that works today is refused after deploy.


def _drop_module_row(factory):
    from app.models.module import Module, TenantModule

    db = factory()
    try:
        module_id = db.query(Module.id).filter(Module.name == "ideation").scalar()
        db.query(TenantModule).filter(
            TenantModule.tenant_id == DEFAULT_TENANT_ID, TenantModule.module_id == module_id
        ).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _module_rows(factory):
    from app.models.module import Module, TenantModule

    db = factory()
    try:
        module_id = db.query(Module.id).filter(Module.name == "ideation").scalar()
        return [
            row.status
            for row in db.query(TenantModule).filter(
                TenantModule.tenant_id == DEFAULT_TENANT_ID, TenantModule.module_id == module_id
            )
        ]
    finally:
        db.close()


def _bootstrap_backfill(factory):
    from app.module_loader import _backfill_tenant_modules

    db = factory()
    try:
        _backfill_tenant_modules(db)
        db.commit()
    finally:
        db.close()


def test_bootstrap_gives_a_tenant_using_feedback_without_a_row_an_active_row(ideation_client):
    _seed_connection(ideation_client._factory)
    _drop_module_row(ideation_client._factory)
    assert _session(ideation_client).status_code == 403

    _bootstrap_backfill(ideation_client._factory)
    _bootstrap_backfill(ideation_client._factory)  # idempotent: still one row

    assert _module_rows(ideation_client._factory) == ["ACTIVE"]
    res = _session(ideation_client)
    assert res.status_code == 200, res.text


def test_bootstrap_leaves_a_switched_off_feedback_off(ideation_client):
    _seed_connection(ideation_client._factory)
    _module_off(ideation_client._factory)
    _bootstrap_backfill(ideation_client._factory)
    assert _module_rows(ideation_client._factory) == ["INACTIVE"]


def test_bootstrap_installs_nothing_for_a_tenant_that_never_used_feedback(ideation_client):
    _drop_module_row(ideation_client._factory)
    _bootstrap_backfill(ideation_client._factory)
    assert _module_rows(ideation_client._factory) == []


def test_bootstrap_gives_a_tenant_with_a_live_intake_key_an_active_row(ideation_client):
    """crew review 514f4bae4: a workspace key that calls intake today, on a
    tenant with no Feedback row, no idea and no embed connection."""
    key = _mint_key(ideation_client._factory)
    _drop_module_row(ideation_client._factory)
    assert _intake_calls(ideation_client, key)[0].status_code == 403

    _bootstrap_backfill(ideation_client._factory)

    assert _module_rows(ideation_client._factory) == ["ACTIVE"]
    for res in _intake_calls(ideation_client, key):
        assert res.status_code == 200, res.text


def test_a_revoked_key_alone_does_not_install_feedback(ideation_client):
    from datetime import datetime, timezone

    from modules.omnichannel.models import WorkspaceApiKey

    _mint_key(ideation_client._factory)
    db = ideation_client._factory()
    try:
        db.query(WorkspaceApiKey).update({WorkspaceApiKey.revoked_at: datetime.now(timezone.utc)})
        db.commit()
    finally:
        db.close()
    _drop_module_row(ideation_client._factory)
    _bootstrap_backfill(ideation_client._factory)
    assert _module_rows(ideation_client._factory) == []


def _app_store(factory, action):
    from app.services.app_store_service import AppStoreService

    db = factory()
    try:
        service = AppStoreService(db)
        if action == "uninstall":
            service.uninstall(DEFAULT_TENANT_ID, "ideation", "ideation")
        else:
            service.install(DEFAULT_TENANT_ID, "ideation")
        db.commit()
    finally:
        db.close()


def test_an_uninstalled_feedback_is_not_brought_back_by_later_use(ideation_client):
    """The uninstall leaves a trace; later use (a live key, an embed
    connection) does not make bootstrap reinstall Feedback."""
    _app_store(ideation_client._factory, "uninstall")
    assert _module_rows(ideation_client._factory) == []
    _mint_key(ideation_client._factory)
    _seed_connection(ideation_client._factory)

    _bootstrap_backfill(ideation_client._factory)

    assert _module_rows(ideation_client._factory) == []


def test_reinstalling_feedback_clears_the_uninstall_trace(ideation_client):
    from modules.ideation.bootstrap import tenant_has_data

    _app_store(ideation_client._factory, "uninstall")
    _app_store(ideation_client._factory, "install")
    _seed_connection(ideation_client._factory)
    db = ideation_client._factory()
    try:
        assert tenant_has_data(db, DEFAULT_TENANT_ID) is True
    finally:
        db.close()
