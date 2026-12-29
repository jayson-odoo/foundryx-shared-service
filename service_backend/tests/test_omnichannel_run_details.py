"""ecohub-nextjs #1404: run history says who a run is about."""
from datetime import timedelta

from app.models.workflow import RUN_CANCELLED, WorkflowRun, WorkflowRunNode
from modules.omnichannel.models import Contact, ContactRun
from tests.test_omnichannel_incoming_webhook import (  # noqa: F401
    BASE,
    PHONE,
    _automation,
    _post,
    _secret,
    world,
)

NEW = ("contactId", "contactName", "channelId", "channelName", "startedByName", "stopReason")


def _v4(world):
    return {**world["hdr"], "X-Fx-Api-Version": "4"}


def _run(client, world):
    wf = _automation(client, world)
    path, secret = _secret(client, world, wf)
    assert _post(client, path, secret).status_code == 202
    return wf, client.get(f"{BASE}/workflows/runs", headers=_v4(world)).json()["data"][0]


def test_every_run_read_names_the_contact_at_version_4_only(client, world):
    wf, run = _run(client, world)
    assert run["contactId"] == world["contact"] and run["contactName"]
    assert (run["channelId"], run["channelName"], run["stopReason"]) == (None, None, None)
    per_workflow = client.get(f"{BASE}/workflows/{wf}/runs", headers=_v4(world)).json()["data"][0]
    detail = client.get(f"{BASE}/workflows/runs/{run['id']}", headers=_v4(world)).json()
    assert per_workflow["contactName"] == detail["contactName"] == run["contactName"]
    assert [n["visit"] for n in detail["nodes"]] == [1, 1]
    old = client.get(f"{BASE}/workflows/runs/{run['id']}", headers=world["hdr"]).json()
    assert not set(NEW) & set(old) and "visit" not in old["nodes"][0]


def test_channel_stop_reason_and_a_second_visit(client, session_factory, world):
    _, run = _run(client, world)
    db = session_factory()
    row = db.query(WorkflowRun).filter(WorkflowRun.id == run["id"]).one()
    channel = db.query(Contact).filter(Contact.id == world["contact"]).one()
    from modules.omnichannel.models import Channel

    channel = db.query(Channel).filter(Channel.workspace_id == channel.workspace_id).first()
    row.trigger_payload_json = {**row.trigger_payload_json, "omnichannel": {"channelId": channel.id}}
    row.status = RUN_CANCELLED
    db.query(ContactRun).filter(ContactRun.run_id == row.id).one().stop_reason = "Stopped by Aina"
    first = db.query(WorkflowRunNode).filter(
        WorkflowRunNode.run_id == row.id, WorkflowRunNode.node_id == "note"
    ).one()
    db.add(WorkflowRunNode(
        run_id=row.id, node_id="note", node_type=first.node_type, status="success",
        order_index=first.order_index, started_at=first.started_at + timedelta(seconds=1),
    ))
    name = channel.name
    db.commit()
    db.close()
    detail = client.get(f"{BASE}/workflows/runs/{run['id']}", headers=_v4(world)).json()
    assert detail["channelName"] == name and detail["stopReason"] == "Stopped by Aina"
    assert sorted(n["visit"] for n in detail["nodes"] if n["nodeId"] == "note") == [1, 2]


def test_an_erased_contact_is_not_named(client, world):
    _, run = _run(client, world)
    assert client.delete(f"{BASE}/contacts/{world['contact']}", headers=world["hdr"]).status_code == 200
    after = client.get(f"{BASE}/workflows/runs/{run['id']}", headers=_v4(world)).json()
    assert (after["contactId"], after["contactName"]) == (None, None)
