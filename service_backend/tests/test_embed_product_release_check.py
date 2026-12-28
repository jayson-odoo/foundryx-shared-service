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
    assert capsys.readouterr().out.splitlines()[0] == "EMBED_PRODUCT_OTHER_TENANT active=1 all=1"


def test_cli_prints_unknown_and_nothing_else_when_it_cannot_read(monkeypatch, capsys):
    from modules.ideation import release_check

    def boom():
        raise RuntimeError("could not connect to server at db-host user=secret-user")

    monkeypatch.setattr(release_check, "_open_session", boom)
    assert release_check.main() == 0
    out = capsys.readouterr()
    assert out.out.splitlines()[0] == "EMBED_PRODUCT_OTHER_TENANT unknown"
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


# ── Second line, for #450 (FOSS-24): tenants the Feedback backfill will add ──
# Rule copied from #450 (3850b5ce2) tenant_has_data + _backfill_tenant_modules,
# without its uninstall table (main has none yet): not the platform tenant, no
# tenant_modules row of any status for ideation, and an embed connection, an
# idea, or a live workspace API key (not revoked, same-tenant workspace not
# trashed). with_grill_agent = of those, the ones with their own ideation-grill
# agent. Count only: the backfill itself is never called.


def _tenant(db, slug: str, *, platform: bool = False) -> str:
    from app.models.tenant import Tenant

    status_id = db.get(Tenant, DEFAULT_TENANT_ID).status_id
    t = Tenant(id=f"t-{slug}", name=slug, slug=slug, status_id=status_id, is_platform=platform)
    db.add(t)
    db.commit()
    return t.id


def _idea(db, tenant_id: str) -> None:
    from modules.ideation.models import Idea

    db.add(Idea(tenant_id=tenant_id, product_id="p-fake", status_id="s-fake", problem="fake"))
    db.commit()


def _workspace(db, tenant_id: str, *, trashed: bool = False) -> str:
    from modules.omnichannel.models import Workspace

    ws = Workspace(id=str(uuid.uuid4()), tenant_id=tenant_id, name="ws", is_trashed=trashed)
    db.add(ws)
    db.commit()
    return ws.id


def _key(db, tenant_id: str, workspace_id: str, *, revoked: bool = False) -> None:
    from datetime import datetime, timezone

    from modules.omnichannel.models import WorkspaceApiKey

    db.add(
        WorkspaceApiKey(
            tenant_id=tenant_id,
            workspace_id=workspace_id,
            name="k",
            key_prefix=uuid.uuid4().hex[:8],
            key_hash="0" * 64,
            revoked_at=datetime.now(timezone.utc) if revoked else None,
        )
    )
    db.commit()


def _grill(db, tenant_id: str) -> None:
    from app.models.ai import AiAgent

    db.add(AiAgent(tenant_id=tenant_id, key="ideation-grill", name="Grill", is_system=True))
    db.commit()


def _feedback(db):
    from modules.ideation.release_check import feedback_will_be_added

    return feedback_will_be_added(db)


def _module_row(db, tenant_id: str, status: str) -> None:
    from app.models.module import Module, TenantModule

    module = db.query(Module).filter(Module.name == "ideation").one()
    db.add(TenantModule(tenant_id=tenant_id, module_id=module.id, status=status, installed_version="0"))
    db.commit()


def test_feedback_installed_default_tenant_is_not_counted(idb):
    _connection(idb, None)  # default tenant has data but already has its ideation row
    _idea(idb, DEFAULT_TENANT_ID)
    assert _feedback(idb) == (0, 0)


def test_feedback_counts_embed_idea_and_live_key(idb):
    a, b, c = _tenant(idb, "aa"), _tenant(idb, "bb"), _tenant(idb, "cc")
    _connection(idb, None, tenant_id=a)
    _idea(idb, b)
    _key(idb, c, _workspace(idb, c))
    assert _feedback(idb) == (3, 0)


def test_feedback_tenant_with_no_data_is_not_counted(idb):
    _tenant(idb, "empty")
    assert _feedback(idb) == (0, 0)


def test_feedback_dead_keys_do_not_count(idb):
    revoked, trashed, cross, other = (_tenant(idb, s) for s in ("rv", "tr", "cx", "ot"))
    _key(idb, revoked, _workspace(idb, revoked), revoked=True)
    _key(idb, trashed, _workspace(idb, trashed, trashed=True))
    _key(idb, cross, _workspace(idb, other))  # key on another tenant's workspace
    assert _feedback(idb) == (0, 0)


def test_feedback_platform_tenant_is_not_counted(idb):
    p = _tenant(idb, "plat", platform=True)
    _idea(idb, p)
    assert _feedback(idb) == (0, 0)


@pytest.mark.parametrize("status", ["ACTIVE", "INACTIVE"])
def test_feedback_tenant_with_a_module_row_of_any_status_is_not_counted(idb, status):
    t = _tenant(idb, "row")
    _idea(idb, t)
    _module_row(idb, t, status)
    assert _feedback(idb) == (0, 0)


def test_feedback_with_grill_agent_counts_only_their_own_agent(idb):
    own, other_only = _tenant(idb, "own"), _tenant(idb, "oth")
    _idea(idb, own)
    _idea(idb, other_only)
    _grill(idb, own)
    _grill(idb, "t-not-counted")
    assert _feedback(idb) == (2, 1)


def test_feedback_without_the_ideation_tables_counts_live_keys(session_factory):
    db = session_factory()
    try:
        t = _tenant(db, "keyonly")
        _key(db, t, _workspace(db, t))
        assert _feedback(db) == (1, 0)
    finally:
        db.close()


def test_cli_prints_both_lines_and_unknown_per_line(idb, monkeypatch, capsys):
    from modules.ideation import release_check

    t = _tenant(idb, "cli")
    _idea(idb, t)
    monkeypatch.setattr(release_check, "_open_session", lambda: idb)
    assert release_check.main() == 0
    assert capsys.readouterr().out == (
        "EMBED_PRODUCT_OTHER_TENANT active=0 all=0\nFEEDBACK_WILL_BE_ADDED tenants=1 with_grill_agent=0\n"
    )

    def boom(_db):
        raise RuntimeError("relation secret_table does not exist")

    monkeypatch.setattr(release_check, "embed_product_other_tenant", boom)
    assert release_check.main() == 0
    out = capsys.readouterr()
    assert out.out == "EMBED_PRODUCT_OTHER_TENANT unknown\nFEEDBACK_WILL_BE_ADDED tenants=1 with_grill_agent=0\n"
    assert "secret_table" not in out.out + out.err


def test_cli_prints_both_unknown_when_it_cannot_connect(monkeypatch, capsys):
    from modules.ideation import release_check

    def boom():
        raise RuntimeError("no db")

    monkeypatch.setattr(release_check, "_open_session", boom)
    assert release_check.main() == 0
    assert capsys.readouterr().out == "EMBED_PRODUCT_OTHER_TENANT unknown\nFEEDBACK_WILL_BE_ADDED unknown\n"


def test_deploy_prints_unknown_for_both_lines_when_the_command_fails():
    text = SCRIPT.read_text()
    check = text.index(CMD)
    line = text[text.rindex("\n", 0, check) + 1 : text.index("\n", check)]
    assert "FEEDBACK_WILL_BE_ADDED unknown" in line


# ── s8: the time limit must end the query in the container, not only the
# docker client; and the public text stays neutral. ──

NEUTRAL = "count of embed connections and Feedback tenants to check before the next releases"
DEPLOY_MD = SCRIPT.parents[1] / "DEPLOY.md"


class _FakeBind:
    class dialect:
        name = "postgresql"


class _RecordingSession:
    def __init__(self):
        self.sql = []

    def get_bind(self):
        return _FakeBind()

    def execute(self, clause):
        self.sql.append(str(clause))

    def rollback(self):
        self.sql.append("ROLLBACK")


def test_each_read_sets_local_statement_and_lock_timeouts_on_postgres():
    from modules.ideation import release_check

    db = _RecordingSession()
    assert release_check._read(db, lambda _db: (1, 2)) == (1, 2)
    head = db.sql[: db.sql.index("ROLLBACK")]
    assert "SET TRANSACTION READ ONLY" in head
    stmt = [s for s in head if s.startswith("SET LOCAL statement_timeout")]
    lock = [s for s in head if s.startswith("SET LOCAL lock_timeout")]
    assert stmt and lock
    ms = lambda s: int(s.split("=")[1].strip().strip("'").rstrip("ms"))  # noqa: E731
    # both counts together stay well under the deploy's 15 s limit
    assert 2 * (release_check.COUNT_BUDGET_SECONDS * 1000 + ms(stmt[0])) <= 12_000
    assert ms(lock[0]) <= ms(stmt[0])


def test_a_count_that_runs_out_of_time_prints_unknown(idb, monkeypatch, capsys):
    from modules.ideation import release_check

    for slug in ("late1", "late2"):
        _idea(idb, _tenant(idb, slug))
    clock = iter(range(0, 10_000, 100))
    monkeypatch.setattr(release_check.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(release_check, "_open_session", lambda: idb)
    assert release_check.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == ["EMBED_PRODUCT_OTHER_TENANT unknown", "FEEDBACK_WILL_BE_ADDED unknown"]


def test_deploy_kills_the_count_after_15_seconds():
    text = SCRIPT.read_text()
    check = text.index(CMD)
    line = text[text.rindex("\n", 0, check) + 1 : text.index("\n", check)]
    assert "timeout -k 5 15 docker exec" in line


def _deploy_block() -> str:
    text = SCRIPT.read_text()
    check = text.index(CMD)
    return text[text.rindex("# 3c.", 0, check) : text.index("\n", check)]


def _deploy_md_paragraph() -> str:
    text = DEPLOY_MD.read_text()
    start = text.index("EMBED_PRODUCT_OTHER_TENANT")
    return text[text.rindex("\n\n", 0, start) : text.index("\n6. ", start)]


@pytest.mark.parametrize("where", ["docstring", "script", "deploy_md"])
def test_public_wording_is_neutral(where):
    from modules.ideation import release_check

    text = {
        "docstring": lambda: release_check.__doc__,
        "script": _deploy_block,
        "deploy_md": _deploy_md_paragraph,
    }[where]()
    flat = " ".join(text.split())
    assert NEUTRAL in flat
    for banned in ("FOSS-", "stop working", "PR 45", "#45"):
        assert banned not in flat


def test_deploy_md_says_the_feedback_number_counts_only_before_that_release():
    flat = " ".join(_deploy_md_paragraph().split())
    assert "before" in flat and "shows 0" in flat
