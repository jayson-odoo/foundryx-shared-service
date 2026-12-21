"""FOSS-30: stored ids from the client are resolved WITH the caller's tenant.

Exploit tests, one per reference: each names a second tenant's real id and
expects the write to be refused (same status and wording as the neighbouring
routes), and the read-time check to ignore a value stored before the fix.

- ideation embed connection ``product_id`` (create, patch; read at mint and at
  every embed request);
- meetings ``llmConnectionId`` (PUT /meetings/settings; read back on GET);
- omnichannel ``workspaceId`` (GET/PUT /omnichannel/settings);
- ``workspace_members`` rows naming another tenant's user (pre-a3078f11 data):
  membership reads and key-workflow pinning ignore them.
"""
import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.main import app
from app.models import DEFAULT_TENANT_ID
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

OTHER_TENANT_ID = "tenant-foss30-other"
EMBED_PRODUCT_DETAIL = "product_id does not resolve to a product for this workspace."


def _token(client, email=ACTIVE_EMAIL, password=ACTIVE_PASSWORD) -> str:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(client) -> dict:
    return {"Authorization": f"Bearer {_token(client)}"}


def _client_for(factory):
    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    c = TestClient(app)
    c._factory = factory
    return c


@pytest.fixture
def ideation_client(ideation_session_factory):
    with _client_for(ideation_session_factory) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture
def meetings_client(meetings_session_factory):
    with _client_for(meetings_session_factory) as c:
        yield c
    app.dependency_overrides.clear()


def _other_product(factory, tenant_id=OTHER_TENANT_ID) -> str:
    from app.models.catalog import Product

    db = factory()
    try:
        product = Product(tenant_id=tenant_id, name="Their product", kind="software")
        db.add(product)
        db.commit()
        return product.id
    finally:
        db.close()


# ── ideation embed connection product_id ─────────────────────────────────────
def test_embed_create_refuses_another_tenants_product(ideation_client):
    foreign = _other_product(ideation_client._factory)
    res = ideation_client.post(
        "/ideation/embed-connections",
        headers=_auth(ideation_client),
        json={
            "connection_id": "foss30-create",
            "signing_secret": "fake-stable-secret-001",
            "product_id": foreign,
        },
    )
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == EMBED_PRODUCT_DETAIL


def test_embed_patch_refuses_another_tenants_product(ideation_client):
    h = _auth(ideation_client)
    made = ideation_client.post(
        "/ideation/embed-connections",
        headers=h,
        json={"connection_id": "foss30-patch", "signing_secret": "fake-stable-secret-002"},
    )
    assert made.status_code == 201, made.text
    foreign = _other_product(ideation_client._factory)
    res = ideation_client.patch(
        "/ideation/embed-connections/foss30-patch", headers=h, json={"product_id": foreign}
    )
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == EMBED_PRODUCT_DETAIL
    listed = ideation_client.get("/ideation/embed-connections", headers=h).json()
    assert next(r for r in listed if r["connection_id"] == "foss30-patch")["product_id"] is None


def test_embed_own_product_still_accepted(ideation_client):
    """Legit caller: the tenant's own product is accepted on create and patch."""
    h = _auth(ideation_client)
    own = _other_product(ideation_client._factory, tenant_id=DEFAULT_TENANT_ID)
    made = ideation_client.post(
        "/ideation/embed-connections",
        headers=h,
        json={"connection_id": "foss30-own", "signing_secret": "fake-stable-secret-003", "product_id": own},
    )
    assert made.status_code == 201, made.text
    assert made.json()["product_id"] == own
    cleared = ideation_client.patch(
        "/ideation/embed-connections/foss30-own", headers=h, json={"product_id": None}
    )
    assert cleared.status_code == 200 and cleared.json()["product_id"] is None


def _stored_foreign_scope(factory, connection_id: str) -> str:
    """A connection whose product_id was stored before the write check."""
    from modules.ideation.models import EmbedConnection
    from modules.ideation.services.embed import upsert_connection

    db = factory()
    try:
        upsert_connection(
            db,
            connection_id=connection_id,
            tenant_id=DEFAULT_TENANT_ID,
            signing_secret="fake-stable-secret-004",
            allowed_origins=["https://host.example.com"],
        )
        foreign = _other_product(factory)
        row = db.query(EmbedConnection).filter(EmbedConnection.connection_id == connection_id).one()
        row.product_id = foreign
        db.commit()
        return foreign
    finally:
        db.close()


def test_embed_mint_refuses_a_stored_foreign_product(ideation_client):
    from tests.test_ideation_embed import _assertion

    _stored_foreign_scope(ideation_client._factory, "foss30-mint")
    res = ideation_client.post(
        "/embed/session",
        json={
            "connection_id": "foss30-mint",
            "assertion": _assertion(secret="fake-stable-secret-004", connection_id="foss30-mint"),
        },
    )
    assert res.status_code == 401, res.text
    assert res.json()["error"]["code"] == "invalid_connection"


def test_embed_token_stops_when_its_product_leaves_the_tenant(ideation_client):
    """Read-time check on every embed request: a token minted for a product
    scope stops once the connection's product no longer resolves for it."""
    from modules.ideation.models import EmbedConnection
    from tests.test_ideation_embed import _assertion

    db = ideation_client._factory()
    try:
        from modules.ideation.services.embed import upsert_connection

        own = _other_product(ideation_client._factory, tenant_id=DEFAULT_TENANT_ID)
        upsert_connection(
            db,
            connection_id="foss30-live",
            tenant_id=DEFAULT_TENANT_ID,
            signing_secret="fake-stable-secret-005",
            allowed_origins=["https://host.example.com"],
            product_id=own,
        )
    finally:
        db.close()
    minted = ideation_client.post(
        "/embed/session",
        json={
            "connection_id": "foss30-live",
            "assertion": _assertion(secret="fake-stable-secret-005", connection_id="foss30-live"),
        },
    )
    assert minted.status_code == 200, minted.text
    bearer = {"Authorization": f"Bearer {minted.json()['token']}"}
    assert ideation_client.get("/embed/ideas", headers=bearer).status_code == 200

    foreign = _other_product(ideation_client._factory)
    db = ideation_client._factory()
    try:
        row = db.query(EmbedConnection).filter(EmbedConnection.connection_id == "foss30-live").one()
        row.product_id = foreign
        db.commit()
    finally:
        db.close()
    res = ideation_client.get("/embed/ideas", headers=bearer)
    assert res.status_code == 401, res.text


# ── meetings llmConnectionId ─────────────────────────────────────────────────
def _connection(factory, tenant_id, *, type_="llm", provider="openai") -> str:
    from app.models.connection import Connection

    db = factory()
    try:
        row = Connection(tenant_id=tenant_id, provider=provider, type=type_, name="LLM", credentials_json="")
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _other_tenant(factory):
    from tests.meetings_helpers import make_tenant

    db = factory()
    try:
        make_tenant(db, OTHER_TENANT_ID, "Foss30 Other")
        db.commit()
    finally:
        db.close()


def test_meetings_settings_refuse_another_tenants_llm_connection(meetings_client):
    _other_tenant(meetings_client._factory)
    foreign = _connection(meetings_client._factory, OTHER_TENANT_ID)
    h = _auth(meetings_client)
    res = meetings_client.put("/meetings/settings", headers=h, json={"llmConnectionId": foreign})
    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Connection not found."
    assert meetings_client.get("/meetings/settings", headers=h).json()["llmConnectionId"] is None


def test_meetings_settings_refuse_a_non_ai_connection(meetings_client):
    smtp = _connection(meetings_client._factory, DEFAULT_TENANT_ID, type_="email", provider="smtp")
    res = meetings_client.put(
        "/meetings/settings", headers=_auth(meetings_client), json={"llmConnectionId": smtp}
    )
    assert res.status_code == 422, res.text
    assert res.json()["detail"] == "That connection is not an AI provider."


def test_meetings_settings_accept_own_llm_connection_and_clear(meetings_client):
    """Legit caller: the tenant's own LLM connection saves and reads back."""
    own = _connection(meetings_client._factory, DEFAULT_TENANT_ID)
    h = _auth(meetings_client)
    res = meetings_client.put("/meetings/settings", headers=h, json={"llmConnectionId": own})
    assert res.status_code == 200, res.text
    assert res.json()["llmConnectionId"] == own
    cleared = meetings_client.put("/meetings/settings", headers=h, json={"llmConnectionId": None})
    assert cleared.status_code == 200 and cleared.json()["llmConnectionId"] is None


def test_meetings_settings_hide_a_stored_foreign_llm_connection(meetings_client):
    """Read-time check: a value stored before the write check reads as unset."""
    from modules.meetings.services.settings import MeetingsSettingsService

    _other_tenant(meetings_client._factory)
    foreign = _connection(meetings_client._factory, OTHER_TENANT_ID)
    db = meetings_client._factory()
    try:
        row = MeetingsSettingsService(db).ensure(DEFAULT_TENANT_ID)
        row.llm_connection_id = foreign
        db.commit()
    finally:
        db.close()
    got = meetings_client.get("/meetings/settings", headers=_auth(meetings_client))
    assert got.status_code == 200
    assert got.json()["llmConnectionId"] is None


# ── omnichannel settings workspaceId ─────────────────────────────────────────
def _foreign_workspace(factory) -> str:
    from modules.omnichannel.models import Workspace

    db = factory()
    try:
        ws = Workspace(tenant_id=OTHER_TENANT_ID, name="Their workspace")
        db.add(ws)
        db.commit()
        return ws.id
    finally:
        db.close()


def _default_workspace(factory) -> str:
    from modules.omnichannel.models import Workspace

    db = factory()
    try:
        return (
            db.query(Workspace)
            .filter(Workspace.tenant_id == DEFAULT_TENANT_ID, Workspace.is_default.is_(True))
            .first()
            .id
        )
    finally:
        db.close()


def test_omnichannel_settings_refuse_another_tenants_workspace(client, session_factory):
    foreign = _foreign_workspace(session_factory)
    h = _auth(client)
    put = client.put(f"/omnichannel/settings?workspaceId={foreign}", headers=h, json={"imageMaxBytes": 10})
    assert put.status_code == 404, put.text
    assert put.json()["detail"] == "Workspace not found."
    get = client.get(f"/omnichannel/settings?workspaceId={foreign}", headers=h)
    assert get.status_code == 404, get.text

    from modules.omnichannel.models import OmnichannelSettings

    db = session_factory()
    try:
        assert db.query(OmnichannelSettings).filter(OmnichannelSettings.workspace_id == foreign).count() == 0
    finally:
        db.close()


def test_omnichannel_settings_own_workspace_and_default_still_work(client, session_factory):
    """Legit callers: own workspace and the tenant default row."""
    ws = _default_workspace(session_factory)
    h = _auth(client)
    put = client.put(f"/omnichannel/settings?workspaceId={ws}", headers=h, json={"imageMaxBytes": 1000})
    assert put.status_code == 200, put.text
    assert client.get("/omnichannel/settings", headers=h).status_code == 200


# ── workspace_members rows naming another tenant's user ──────────────────────
def _cross_tenant_member(factory):
    """A pre-a3078f11 row: a user of OTHER tenant listed as a member of the
    default tenant's workspace (row stamped with the workspace's tenant)."""
    from app.models.user import User
    from modules.omnichannel.models import WorkspaceMember

    ws = _default_workspace(factory)
    db = factory()
    try:
        foreign_user = User(
            tenant_id=OTHER_TENANT_ID, email="foss30.member@example.com", password="x", name="Foreign"
        )
        db.add(foreign_user)
        db.flush()
        db.add(WorkspaceMember(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws, user_id=foreign_user.id))
        db.commit()
        return ws, foreign_user.id
    finally:
        db.close()


def test_cross_tenant_member_row_is_not_membership(session_factory):
    from modules.omnichannel.repositories.workspace_repository import WorkspaceRepository

    db = session_factory()
    try:
        before = WorkspaceRepository(db).member_counts([_default_workspace(session_factory)])
    finally:
        db.close()
    ws, foreign_uid = _cross_tenant_member(session_factory)
    db = session_factory()
    try:
        repo = WorkspaceRepository(db)
        assert repo.member_exists(ws, foreign_uid) is False
        assert repo.member_ids_subset(ws, [foreign_uid]) == set()
        assert repo.member_counts([ws]).get(ws, 0) == before.get(ws, 0)
    finally:
        db.close()


def test_key_workflow_pinning_refuses_a_cross_tenant_member(session_factory):
    from app.workflow_engine.schemas import parse_definition
    from modules.omnichannel.services.key_workflows import pinning_issues

    ws, foreign_uid = _cross_tenant_member(session_factory)
    doc = parse_definition(
        {
            "schemaVersion": 1,
            "nodes": [
                {
                    "id": "trg",
                    "kind": "trigger",
                    "type": "omnichannel.conversation_assigned",
                    "config": {"assigneeUserId": foreign_uid},
                }
            ],
            "edges": [],
        }
    )
    db = session_factory()
    try:
        issues = pinning_issues(db, DEFAULT_TENANT_ID, ws, doc)
    finally:
        db.close()
    assert [i.field for i in issues] == ["assigneeUserId"]


# ── meetings calendar_email repeated across users (no unique index) ──────────
def test_a_calendar_address_two_users_claim_matches_nobody():
    from modules.meetings.models import UserOptIn
    from modules.meetings.services.optin import enabled_calendar_email_index

    rows = [
        UserOptIn(tenant_id=DEFAULT_TENANT_ID, user_id="u-a", enabled=True, calendar_email="Shared@Example.com"),
        UserOptIn(tenant_id=DEFAULT_TENANT_ID, user_id="u-b", enabled=True, calendar_email="shared@example.com "),
        UserOptIn(tenant_id=DEFAULT_TENANT_ID, user_id="u-c", enabled=True, calendar_email="own@example.com"),
        UserOptIn(tenant_id=DEFAULT_TENANT_ID, user_id="u-d", enabled=False, calendar_email="own@example.com"),
    ]
    assert enabled_calendar_email_index(rows) == {"own@example.com": "u-c"}
