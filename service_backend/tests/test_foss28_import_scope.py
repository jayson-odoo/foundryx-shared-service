"""FOSS-28 (REG5-R20 pen test), import part.

- Product import in update_only / upsert mode needs ``products.update``
  (``products.create`` alone only creates).
- An import job (its rows, errors, error file, preview, mapping, commit) is
  reachable only by its owner; ``imports.read_all`` widens READS to every job
  of the tenant, never commits.
"""
from sqlalchemy.sql import func

from app.models import DEFAULT_TENANT_ID, Role, User, UserStatus
from app.repositories.permission_repository import PermissionRepository
from app.security import hash_password
from tests.conftest import ACTIVE_EMAIL, ACTIVE_PASSWORD

PW = "Passw0rd!"
CSV = b"Name,SKU\nWidget,W-1\n"


def _make_user(session_factory, email, keys):
    db = session_factory()
    role = Role(tenant_id=DEFAULT_TENANT_ID, name=f"role-{email}")
    role.permissions = PermissionRepository(db).get_by_keys(keys)
    db.add(role)
    db.flush()
    user = User(
        tenant_id=DEFAULT_TENANT_ID, email=email, password=hash_password(PW), name="X",
        status=UserStatus.ACTIVE.value, email_verified_at=func.now(),
    )
    user.roles = [role]
    db.add(user)
    db.commit()
    uid = user.id
    db.close()
    return uid


def _hdr(client, email, password=PW):
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _upload(client, h, mode="create_only", entity="product", content=CSV):
    return client.post(
        "/imports",
        data={"entityType": entity, "mode": mode},
        files={"file": ("p.csv", content, "text/csv")},
        headers=h,
    )


# ---- update / upsert needs products.update ----


def test_product_creator_cannot_start_an_update_import(client, session_factory):
    _make_user(session_factory, "pc1@example.com", ["products.read", "products.create"])
    h = _hdr(client, "pc1@example.com")
    for mode in ("update_only", "upsert"):
        res = _upload(client, h, mode=mode)
        assert res.status_code == 403, (mode, res.text)
        assert "products.update" in res.json()["detail"]
    assert _upload(client, h).status_code == 201


def test_product_editor_can_start_an_update_import(client, session_factory):
    _make_user(session_factory, "pc2@example.com", ["products.read", "products.create", "products.update"])
    h = _hdr(client, "pc2@example.com")
    assert _upload(client, h, mode="upsert").status_code == 201
    assert _upload(client, h, mode="update_only").status_code == 201


def test_admin_keeps_product_update_import(client):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    assert _upload(client, h, mode="upsert").status_code == 201


# ---- job owner scope ----


def _admin_job(client):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    res = _upload(client, h)
    assert res.status_code == 201, res.text
    return res.json()["jobId"]


def test_another_importer_cannot_read_or_drive_my_job(client, session_factory):
    job = _admin_job(client)
    _make_user(session_factory, "pc3@example.com", ["products.read", "products.create"])
    h = _hdr(client, "pc3@example.com")
    assert client.get(f"/imports/{job}", headers=h).status_code == 404
    assert client.get(f"/imports/{job}/preview", headers=h).status_code == 404
    assert client.get(f"/imports/{job}/errors-file", headers=h).status_code == 404
    assert client.put(
        f"/imports/{job}/mapping", json={"mapping": {"Name": "name", "SKU": "sku"}}, headers=h
    ).status_code == 404
    assert client.post(f"/imports/{job}/commit", headers=h).status_code == 404


def test_read_all_holder_reads_but_does_not_commit_another_users_job(client, session_factory):
    job = _admin_job(client)
    _make_user(session_factory, "pc4@example.com", ["products.read", "products.create", "imports.read_all"])
    h = _hdr(client, "pc4@example.com")
    assert client.get(f"/imports/{job}", headers=h).status_code == 200
    assert client.get(f"/imports/{job}/preview", headers=h).status_code == 200
    assert client.post(f"/imports/{job}/commit", headers=h).status_code == 404


def test_owner_still_drives_own_job(client):
    h = _hdr(client, ACTIVE_EMAIL, ACTIVE_PASSWORD)
    job = _upload(client, h).json()["jobId"]
    assert client.get(f"/imports/{job}", headers=h).status_code == 200
    res = client.put(f"/imports/{job}/mapping", json={"mapping": {"Name": "name", "SKU": "sku"}}, headers=h)
    assert res.status_code == 200, res.text
    assert client.post(f"/imports/{job}/commit", headers=h).status_code == 200
