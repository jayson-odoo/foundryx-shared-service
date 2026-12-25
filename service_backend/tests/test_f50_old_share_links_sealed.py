"""F50: a link made before FOSS-27 is no longer readable in the database, and keeps working.

FOSS-27 stored a hash for old links but left their plaintext beside it, so a leaked backup still held working share,
board and status links. Housekeeping seals the plaintext and clears it. Every value here is a fake test value.
"""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.config import settings
from app.link_tokens import _RESHOWN, seal_legacy_link_tokens
from app.models import DEFAULT_TENANT_ID
from app.models.document import FileShare
from app.models.workflow import WorkflowRun, WorkflowRunNode
from app.services.share_service import hide_share_tokens_in_runs
from tests.test_foss27_token_hashing import (  # noqa: F401 - ideation_db is a fixture
    _assert_not_in_dump,
    _auth,
    _contact,
    _idea,
    _login,
    _make_folder,
    _sha,
    ideation_db,
)

OLD_SHARE = "old-share-token-0000000000000000000000000000"
OLD_BOARD = "old-board-token-0000000000000000000000000000"
OLD_STATUS = "old-status-token-00000000000000"


def _old_share(client, db):
    headers = _auth(_login(client))
    body = {"targetKind": "folder", "targetId": _make_folder(client, headers)}
    share = client.post("/documents/shares/ensure", headers=headers, json=body).json()
    client.patch(f"/documents/shares/{share['id']}", headers=headers, json={"generalAccess": "public", "capability": "view"})
    table = FileShare.__table__
    db.execute(table.update().where(table.c.id == share["id"]).values(token=OLD_SHARE, token_hash=_sha(OLD_SHARE), token_enc=None))
    db.commit()
    return headers, body, share["id"]


def test_an_old_document_link_leaves_the_database_and_still_opens(client, session_factory):
    db = session_factory()
    try:
        headers, body, _id = _old_share(client, db)
        assert seal_legacy_link_tokens(db) == 1
        db.expire_all()
        _assert_not_in_dump(db, FileShare, OLD_SHARE)
        assert seal_legacy_link_tokens(db) == 0
    finally:
        db.close()
    assert client.get(f"/public/documents/{OLD_SHARE}").json()["state"] == "open"
    assert client.post("/documents/shares/ensure", headers=headers, json=body).json()["token"] == OLD_SHARE


def test_old_feedback_links_leave_the_database_and_nothing_else_moves(ideation_db):  # noqa: F811
    from modules.ideation.models import Idea, IdeaContactLink
    from modules.ideation.services.feedback_links import get_or_create_link, resolve_link
    from modules.ideation.services.public_status import PublicIdeaStatusService

    db = ideation_db
    cid, idea = _contact(db), _idea(db)
    db.execute(IdeaContactLink.__table__.insert().values(
        id="old-link-1", tenant_id=DEFAULT_TENANT_ID, contact_id=cid, token=OLD_BOARD, token_hash=_sha(OLD_BOARD)))
    ideas = Idea.__table__
    db.execute(ideas.update().where(ideas.c.id == idea.id).values(
        idea_number="IDEA-9050", status_token=OLD_STATUS, status_token_hash=_sha(OLD_STATUS)))
    db.commit()

    moved = {"status_token", "status_token_enc"}
    others = [c for c in ideas.c if c.name not in moved]
    before = db.execute(select(*others).where(ideas.c.id == idea.id)).one()
    assert seal_legacy_link_tokens(db) == 2
    assert db.execute(select(*others).where(ideas.c.id == idea.id)).one() == before
    db.expire_all()

    _assert_not_in_dump(db, IdeaContactLink, OLD_BOARD)
    _assert_not_in_dump(db, Idea, OLD_STATUS)
    assert resolve_link(db, OLD_BOARD) is not None
    assert get_or_create_link(db, DEFAULT_TENANT_ID, cid).token == OLD_BOARD
    assert PublicIdeaStatusService(db)._load(OLD_STATUS) is not None
    assert db.query(Idea).filter(Idea.id == idea.id).first().status_token == OLD_STATUS


def test_without_a_key_the_old_link_is_kept_not_lost(client, session_factory, monkeypatch):
    db = session_factory()
    try:
        _old_share(client, db)
        monkeypatch.setattr(settings, "fernet_key", "")
        assert seal_legacy_link_tokens(db) == 0
        table = FileShare.__table__
        assert db.execute(select(table.c.token).where(table.c.token.isnot(None))).scalars().all() == [OLD_SHARE]
    finally:
        db.close()


def test_every_link_that_is_shown_again_is_covered():
    assert {(d.owner.__name__, d.legacy_attr) for d in _RESHOWN} >= {
        ("FileShare", "token_legacy"),
        ("Idea", "status_token_legacy"),
        ("IdeaContactLink", "token_legacy"),
        ("IdeaShareLink", "token_legacy"),
    }


@pytest.mark.parametrize("known", [True, False])
def test_a_workflow_run_names_the_share_not_its_link(client, session_factory, known):
    from app.models.workflow import Workflow

    db = session_factory()
    try:
        share_id = _old_share(client, db)[2]
        raw = OLD_SHARE if known else "gone-share-token-000000000000000000000000000"
        db.add(Workflow(id="f50-wf", tenant_id=DEFAULT_TENANT_ID, name="Files"))
        run = WorkflowRun(
            id="f50-run", tenant_id=DEFAULT_TENANT_ID, workflow_id="f50-wf", definition_snapshot_json={},
            trigger_payload_json={"actor": {"id": f"share:{raw}"}}, actor_id=f"share:{raw}")
        run.nodes = [WorkflowRunNode(node_id="n", node_type="x", input_json={"who": f"share:{raw}"})]
        db.add(run)
        new_style = WorkflowRun(
            id="f50-run-2", tenant_id=DEFAULT_TENANT_ID, workflow_id="f50-wf", definition_snapshot_json={},
            actor_id=f"share:{share_id}")
        db.add(new_style)
        db.commit()
        assert hide_share_tokens_in_runs(db) == 1
        db.expire_all()
        named = f"share:{share_id if known else 'removed'}"
        run = db.get(WorkflowRun, "f50-run")
        assert run.actor_id == named and run.trigger_payload_json == {"actor": {"id": named}}
        assert run.nodes[0].input_json == {"who": named}
        assert db.get(WorkflowRun, "f50-run-2").actor_id == f"share:{share_id}"
    finally:
        db.close()


def test_one_run_that_cannot_be_read_does_not_stop_the_other_cleanups(client, session_factory, monkeypatch):
    from app.models.workflow import Workflow
    from app.services import share_service

    db = session_factory()
    try:
        db.add(Workflow(id="f50-wf", tenant_id=DEFAULT_TENANT_ID, name="Files"))
        db.add(WorkflowRun(
            id="f50-run", tenant_id=DEFAULT_TENANT_ID, workflow_id="f50-wf", definition_snapshot_json={},
            trigger_payload_json={}, actor_id=f"share:{OLD_SHARE}"))
        db.commit()

        def broken(_text):
            raise ValueError("bad row")

        monkeypatch.setattr(share_service, "json", SimpleNamespace(loads=broken, dumps=json.dumps))
        assert hide_share_tokens_in_runs(db) == 0
        monkeypatch.undo()
        db.expire_all()
        assert db.get(WorkflowRun, "f50-run").actor_id == f"share:{OLD_SHARE}"  # rolled back, tried again next time
    finally:
        db.close()
