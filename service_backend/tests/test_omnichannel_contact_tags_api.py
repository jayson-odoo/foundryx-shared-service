"""ecohub-nextjs #1474: tags and lifecycle stages under a workspace key.

The host app shows a chat's tags and stage and lets staff change them; a change
it makes starts the tag automations once.
"""
import pytest

from app.models.workflow import WorkflowRun
from modules.omnichannel.models import Contact
from tests.test_omnichannel_api_gateway import _default_workspace_id, _seed_channel
from tests.test_omnichannel_key_workflows import _create, _key, _new_workspace
from tests.test_omnichannel_webhooks import _process, _wa_payload

BASE = "/api/v1/omnichannel"
PHONE = "60111555222"


@pytest.fixture
def world(client, session_factory):
    ws = _default_workspace_id(session_factory)
    channel = _seed_channel(session_factory, ws, phone_number_id="pn-tags")
    _, hdr = _key(client, ws, "production")
    _process(session_factory, channel, _wa_payload(wamid="wamid.tags", from_=PHONE, text="hi"))
    db = session_factory()
    contact = db.query(Contact).filter(Contact.workspace_id == ws, Contact.phone.contains(PHONE)).one().id
    db.close()
    return {"ws": ws, "hdr": hdr, "contact": contact}


def _tags(client, world, **body):
    res = client.post(f"{BASE}/contacts/{world['contact']}/tags", json=body, headers=world["hdr"])
    assert res.status_code == 200, res.text
    return sorted(t["name"] for t in res.json()["tags"])


def test_a_tag_is_created_listed_and_created_only_once(client, world):
    first = client.post(f"{BASE}/contact-tags", json={"name": "VIP"}, headers=world["hdr"])
    assert first.status_code == 201, first.text
    again = client.post(f"{BASE}/contact-tags", json={"name": "vip"}, headers=world["hdr"])
    assert again.status_code == 200
    assert again.json() == first.json()
    listed = client.get(f"{BASE}/contact-tags", headers=world["hdr"]).json()["data"]
    assert listed == [{"id": first.json()["id"], "name": "VIP", "color": None, "emoji": None}]
    empty = client.post(f"{BASE}/contact-tags", json={"name": "  "}, headers=world["hdr"])
    assert empty.status_code == 422


def test_add_and_remove_leave_the_other_tags(client, world):
    assert _tags(client, world, add=["VIP", "Cold"]) == ["Cold", "VIP"]
    assert _tags(client, world, add=["Renovation"], remove=["cold", "never heard of it"]) == [
        "Renovation", "VIP",
    ]
    # A name only removed is never created.
    listed = client.get(f"{BASE}/contact-tags", headers=world["hdr"]).json()["data"]
    assert sorted(t["name"] for t in listed) == ["Cold", "Renovation", "VIP"]


def test_more_than_twenty_names_is_refused(client, world):
    res = client.post(
        f"{BASE}/contacts/{world['contact']}/tags",
        json={"add": [f"t{i}" for i in range(21)]},
        headers=world["hdr"],
    )
    assert res.status_code == 422


def test_a_tag_added_through_the_key_starts_a_tag_automation_once(client, session_factory, world):
    tag = client.post(f"{BASE}/contact-tags", json={"name": "VIP"}, headers=world["hdr"]).json()
    doc = {
        "schemaVersion": 1,
        "nodes": [
            {"id": "t", "kind": "trigger", "type": "omnichannel.contact_tag_added",
             "config": {"tagId": tag["id"]}, "position": {"x": 0, "y": 0}},
            {"id": "note", "kind": "action", "type": "omnichannel.add_comment",
             "config": {"contactId": "{{ trigger.contact.id }}", "body": "tagged"},
             "position": {"x": 0, "y": 160}},
        ],
        "edges": [{"id": "e1", "source": "t", "target": "note"}],
    }
    wf_id = _create(client, world["hdr"], name="Tagged", draftDefinition=doc).json()["id"]
    assert client.post(f"{BASE}/workflows/{wf_id}/publish", headers=world["hdr"]).status_code == 200
    client.put(f"{BASE}/workflows/{wf_id}/active", json={"isActive": True}, headers=world["hdr"])

    _tags(client, world, add=["VIP"])
    _tags(client, world, add=["vip"])  # nothing changes, nothing starts

    db = session_factory()
    assert db.query(WorkflowRun).filter(WorkflowRun.workflow_id == wf_id).count() == 1
    db.close()


def test_another_workspace_sees_neither_the_tags_nor_the_contact(client, session_factory, world):
    _tags(client, world, add=["VIP"])
    other_ws = _new_workspace(session_factory, "Other tags")
    _, other = _key(client, other_ws, "other")
    assert client.get(f"{BASE}/contact-tags", headers=other).json()["data"] == []
    res = client.post(f"{BASE}/contacts/{world['contact']}/tags", json={"add": ["x"]}, headers=other)
    assert res.status_code == 404
    assert client.get(f"{BASE}/contact-tags", headers=other).json()["data"] == []


def test_the_stages_of_the_workspace_are_listed_in_order(client, world):
    res = client.get(f"{BASE}/lifecycle-stages", headers=world["hdr"])
    assert res.status_code == 200, res.text
    stages = res.json()["data"]
    assert stages and [s["sortOrder"] for s in stages] == sorted(s["sortOrder"] for s in stages)
    assert set(stages[0]) == {"id", "key", "label", "color", "sortOrder"}
    moved = client.patch(
        f"{BASE}/contacts/{world['contact']}",
        json={"lifecycle": stages[1]["key"]},
        headers=world["hdr"],
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["lifecycle"]["key"] == stages[1]["key"]


def test_the_routes_need_a_key(client, world):
    assert client.get(f"{BASE}/contact-tags").status_code == 401
    assert client.get(f"{BASE}/lifecycle-stages", headers={"Authorization": "Bearer fxw_live_nope"}).status_code == 401
