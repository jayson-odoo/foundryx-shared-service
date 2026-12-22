"""Release check before #451 (FOSS-30): the deploy prints how many embed
connections have a saved product that is not a product of their own tenant,
because those connections stop working once the product is resolved with the
connection's tenant. Same rule as the use-time check: no product is fine, a
deleted product of the same tenant is fine. One line, numbers only (the deploy
logs are public), and it never stops the deploy."""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.catalog import Product

OTHER_TENANT = "tenant-other"
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "blue_green_deploy.sh"
CMD = "python -m modules.ideation.release_check"


def _product(db, tenant_id: str, *, deleted: bool = False) -> str:
    p = Product(id=str(uuid.uuid4()), tenant_id=tenant_id, name="Widget", is_deleted=deleted)
    db.add(p)
    db.flush()
    return p.id


def _connection(db, product_id, *, active: bool = True, tenant_id: str = DEFAULT_TENANT_ID) -> None:
    from modules.ideation.models import EmbedConnection

    db.add(
        EmbedConnection(
            connection_id=f"conn-{uuid.uuid4().hex[:12]}",
            tenant_id=tenant_id,
            signing_secret_ciphertext="fake-ciphertext",
            allowed_origins=[],
            product_id=product_id,
            is_active=active,
        )
    )
    db.commit()


@pytest.fixture
def idb(ideation_session_factory):
    db = ideation_session_factory()
    try:
        yield db
    finally:
        db.close()


def _count(db):
    from modules.ideation.release_check import embed_product_other_tenant

    return embed_product_other_tenant(db)


def test_own_tenant_product_is_not_counted(idb):
    _connection(idb, _product(idb, DEFAULT_TENANT_ID))
    assert _count(idb) == (0, 0)


def test_other_tenant_product_is_counted(idb):
    _connection(idb, _product(idb, OTHER_TENANT))
    assert _count(idb) == (1, 1)


def test_product_id_that_resolves_nowhere_is_counted(idb):
    _connection(idb, "no-such-product")
    assert _count(idb) == (1, 1)


def test_no_product_is_fine(idb):
    _connection(idb, None)
    _connection(idb, "")
    assert _count(idb) == (0, 0)


def test_deleted_product_of_the_same_tenant_is_fine(idb):
    _connection(idb, _product(idb, DEFAULT_TENANT_ID, deleted=True))
    assert _count(idb) == (0, 0)


def test_inactive_connection_counts_in_all_only(idb):
    _connection(idb, _product(idb, OTHER_TENANT), active=False)
    _connection(idb, _product(idb, OTHER_TENANT))
    _connection(idb, _product(idb, DEFAULT_TENANT_ID))
    assert _count(idb) == (1, 2)


def test_module_not_installed_counts_zero(session_factory):
    db = session_factory()
    try:
        assert _count(db) == (0, 0)
    finally:
        db.close()


def test_cli_prints_one_line_of_numbers(idb, monkeypatch, capsys):
    from modules.ideation import release_check

    _connection(idb, _product(idb, OTHER_TENANT))
    monkeypatch.setattr(release_check, "_open_session", lambda: idb)
    assert release_check.main() == 0
    assert capsys.readouterr().out == "EMBED_PRODUCT_OTHER_TENANT active=1 all=1\n"


def test_cli_prints_unknown_and_nothing_else_when_it_cannot_read(monkeypatch, capsys):
    from modules.ideation import release_check

    def boom():
        raise RuntimeError("could not connect to server at db-host user=secret-user")

    monkeypatch.setattr(release_check, "_open_session", boom)
    assert release_check.main() == 0
    out = capsys.readouterr()
    assert out.out == "EMBED_PRODUCT_OTHER_TENANT unknown\n"
    assert "secret-user" not in out.out + out.err


def test_deploy_runs_it_in_the_new_container_before_the_swap_without_stopping():
    text = SCRIPT.read_text()
    assert CMD in text
    check = text.index(CMD)
    assert text.index("not healthy after") < check < text.index("# 4. Swap Caddy")
    line = text[text.rindex("\n", 0, check) + 1 : text.index("\n", check)]
    assert 'docker exec "$NEW_BACKEND_CID"' in line
    assert "2>/dev/null" in line
    assert 'echo "EMBED_PRODUCT_OTHER_TENANT unknown"' in line
    assert "abort_new_color" not in line
