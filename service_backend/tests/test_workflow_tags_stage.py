"""ecohub-nextjs #1487 - several tags in one step, Remove stage, field choices."""
import pytest

from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_SUCCESS
from app.services.workflow_service import WorkflowService
from app.workflow_engine.schemas import WorkflowValidationError, validate_definition
from modules.omnichannel.services.workflow_actions import (
    ActionError,
    omnichannel_update_lifecycle,
    omnichannel_update_tags,
)
from tests.test_omnichannel_conversations import _seed_thread
from tests.test_omnichannel_workflow_parity_actions import _add_tag, _default_workspace
from tests.test_omnichannel_workflow_parity_triggers import _publish, _runs_for


def _contact(db, contact_id):
    from modules.omnichannel.models import Contact

    return db.query(Contact).filter(Contact.id == contact_id).one()


def _tags(db, contact_id):
    from modules.omnichannel.services.contact_tag_service import ContactTagService

    return set(ContactTagService(db).ids_for_contact(contact_id, DEFAULT_TENANT_ID))


def test_one_step_adds_two_tags_removes_one_and_starts_automations_once(session_factory):
    cid = _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        ws = _default_workspace(db)
        old, vip, hot, unused = (_add_tag(db, ws.id, name) for name in ("Old", "VIP", "Hot", "Unused"))
        db.commit()
        omnichannel_update_tags(db, DEFAULT_TENANT_ID, {"contactId": cid, "addTagIds": [old]}, {})

        any_added = _publish(db, "omnichannel.contact_tag_added", {"workspaceId": ws.id})
        vip_added = _publish(db, "omnichannel.contact_tag_added", {"workspaceId": ws.id, "tagId": vip})
        removed = _publish(db, "omnichannel.contact_tag_removed", {"workspaceId": ws.id})
        config = {"contactId": cid, "addTagIds": [vip, hot], "removeTagIds": [old, unused]}

        out = omnichannel_update_tags(db, DEFAULT_TENANT_ID, config, {})
        assert out == {"tags": sorted([vip, hot]), "changed": True}
        assert _tags(db, cid) == {vip, hot}
        assert [len(_runs_for(db, wf.id)) for wf in (any_added, vip_added, removed)] == [1, 1, 1]

        # The same step again changes nothing and starts nothing.
        assert omnichannel_update_tags(db, DEFAULT_TENANT_ID, config, {})["changed"] is False
        assert [len(_runs_for(db, wf.id)) for wf in (any_added, vip_added, removed)] == [1, 1, 1]
    finally:
        db.close()


@pytest.mark.parametrize(
    "config",
    [{}, {"addTagIds": [], "removeTagIds": []}, {"addTagIds": ["nope"]}],
)
def test_update_tags_refuses_nothing_to_do_and_unknown_tags(session_factory, config):
    cid = _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        with pytest.raises(ActionError):
            omnichannel_update_tags(db, DEFAULT_TENANT_ID, {"contactId": cid, **config}, {})
        assert _tags(db, cid) == set()
    finally:
        db.close()


def _doc(config, node_type="omnichannel.update_tags"):
    return {
        "schemaVersion": 2,
        "nodes": [
            {"id": "trg", "kind": "trigger", "type": "manual", "config": {}},
            {"id": "a", "kind": "action", "type": node_type, "config": config},
        ],
        "edges": [{"id": "e", "source": "trg", "target": "a"}],
    }


def test_publish_needs_a_tag_and_refuses_the_same_tag_twice():
    base = {"contactId": "c", "workspaceId": "w"}
    validate_definition(_doc({**base, "removeTagIds": ["t1"]}))
    for extra in ({}, {"addTagIds": ["t1"], "removeTagIds": ["t1"]}):
        with pytest.raises(WorkflowValidationError):
            validate_definition(_doc({**base, **extra}))


def test_existing_add_tag_steps_still_publish():
    validate_definition(
        _doc({"contactId": "c", "workspaceId": "w", "tagId": "t"}, "omnichannel.add_tag")
    )


# ── Remove stage ────────────────────────────────────────────────────────────


def test_remove_stage_leaves_no_stage_and_starts_the_lifecycle_trigger(session_factory):
    from modules.omnichannel.models import ConversationEvent
    from modules.omnichannel.services import lifecycle_service

    cid = _seed_thread(session_factory, messages=[])
    db = session_factory()
    try:
        ws = _default_workspace(db)
        contact = _contact(db, cid)
        stage = lifecycle_service.initial_status_id(db, DEFAULT_TENANT_ID, ws.id)
        contact.lifecycle_status_id = stage
        db.commit()
        any_change = _publish(db, "omnichannel.lifecycle_changed", {"workspaceId": ws.id})
        to_stage = _publish(
            db, "omnichannel.lifecycle_changed", {"workspaceId": ws.id, "toStageId": stage}
        )

        config = {"contactId": cid, "toStageId": "__no_stage__"}
        out = omnichannel_update_lifecycle(db, DEFAULT_TENANT_ID, config, {})
        assert out == {"fromStageId": stage, "toStageId": None, "stageLabel": None}
        assert _contact(db, cid).lifecycle_status_id is None
        runs = _runs_for(db, any_change.id)
        assert [r.status for r in runs] == [RUN_SUCCESS], [r.error for r in runs]
        assert _runs_for(db, to_stage.id) == []
        event = db.query(ConversationEvent).filter(ConversationEvent.contact_id == cid,
                                                   ConversationEvent.event_type == "lifecycle_changed").one()
        assert (event.from_value, event.to_value) == (stage, None)

        # Already without a stage: nothing changes, nothing starts.
        assert omnichannel_update_lifecycle(db, DEFAULT_TENANT_ID, config, {})["fromStageId"] is None
        assert len(_runs_for(db, any_change.id)) == 1
    finally:
        db.close()


# ── field choices ───────────────────────────────────────────────────────────


def test_the_builder_catalog_lists_a_list_fields_choices(session_factory):
    from modules.omnichannel.models import ContactField

    db = session_factory()
    try:
        ws = _default_workspace(db)
        db.add(ContactField(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws.id, key="city",
                            label="City", type="list", options_json=["Penang", "Ipoh"]))
        db.add(ContactField(tenant_id=DEFAULT_TENANT_ID, workspace_id=ws.id, key="vip",
                            label="VIP", type="checkbox"))
        db.commit()
        entry = next(
            w for w in WorkflowService(db)._omnichannel_workspace_options(DEFAULT_TENANT_ID, workspace_id=ws.id)
            if w["id"] == ws.id
        )
        fields = {f["key"]: f for f in entry["contactFields"]}
        assert fields["city"]["options"] == ["Penang", "Ipoh"]
        assert "options" not in fields["vip"]
    finally:
        db.close()
