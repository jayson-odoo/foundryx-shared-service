"""ecohub-nextjs #1489: the Date range step - Inside between two local date and
times (both minutes included), Outside before and after, in the time zone of the
workspace's Business hours."""
from datetime import datetime, timezone

import pytest

from app import clock
from app.models import DEFAULT_TENANT_ID
from app.models.workflow import RUN_FAILED, RUN_SUCCESS
from app.workflow_engine.schemas import definition_issues, parse_definition
from tests.test_omnichannel_api_gateway import _default_workspace_id
from tests.test_omnichannel_condition_contact import BASE, _start
from tests.test_omnichannel_conversations import _seed_thread
from tests.test_omnichannel_key_workflows import _key, _new_workspace

START, END = "2026-12-24T18:00", "2026-12-26T09:00"


def _range(workspace_id, start=START, end=END):
    return {
        "id": "d", "kind": "action", "type": "omnichannel.date_range",
        "config": {"workspaceId": workspace_id, "startAt": start, "endAt": end},
        "position": {"x": 0, "y": 0},
    }


def _trigger():
    return {"id": "t", "kind": "trigger", "type": "omnichannel.message_received", "config": {}, "position": {"x": 0, "y": 0}}


def _doc(node):
    return {"schemaVersion": 1, "nodes": [_trigger(), node], "edges": [{"id": "e", "source": "t", "target": "d"}]}


def _set_hours(session_factory, ws, tz="Asia/Kuala_Lumpur"):
    from modules.omnichannel.services.business_hours import BusinessHoursService

    db = session_factory()
    BusinessHoursService(db).set(DEFAULT_TENANT_ID, ws, timezone=tz, windows={})
    db.commit()
    db.close()


@pytest.fixture
def ws(session_factory):
    workspace_id = _default_workspace_id(session_factory)
    _set_hours(session_factory, workspace_id)
    return workspace_id


def _at(monkeypatch, *parts):
    """Pin "now" to a Kuala Lumpur wall time (UTC+8)."""
    from datetime import timedelta

    local = datetime(*parts, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(clock, "now", lambda: local.astimezone(timezone.utc))


@pytest.mark.parametrize(
    "when,port",
    [
        ((2026, 12, 24, 17, 59, 59), "outside"),
        ((2026, 12, 24, 18, 0, 0), "inside"),
        ((2026, 12, 25, 12, 0, 0), "inside"),
        ((2026, 12, 26, 9, 0, 59), "inside"),
        ((2026, 12, 26, 9, 1, 0), "outside"),
    ],
    ids=["before", "first-minute", "during", "last-minute", "after"],
)
def test_the_first_and_last_minute_are_inside_in_the_workspace_time_zone(session_factory, ws, monkeypatch, when, port):
    _at(monkeypatch, *when)
    status, error, nodes, _ = _start(session_factory, ws, _doc(_range(ws)), None)
    assert status == RUN_SUCCESS, error
    output = nodes["d"][1]
    assert output["branch"] == port and output["isInside"] is (port == "inside")
    assert output["timezone"] == "Asia/Kuala_Lumpur"


def test_without_a_time_zone_the_run_says_why(session_factory, monkeypatch):
    other = _new_workspace(session_factory, "No hours")
    status, _, nodes, _ = _start(session_factory, other, _doc(_range(other)), None)
    assert status == RUN_FAILED and "Business hours" in nodes["d"][2]


def test_another_workspace_is_refused(session_factory, ws):
    other = _new_workspace(session_factory, "Other")
    status, _, nodes, _ = _start(session_factory, ws, _doc(_range(other)), None)
    assert status == RUN_FAILED
    assert not nodes or "workspace" in (nodes["d"][2] or "")


@pytest.mark.parametrize(
    "start,end,message",
    [
        (END, START, "end is before the start"),
        ("", END, "is required"),
        ("tomorrow", END, "date and time"),
        (START, "2026-13-01T00:00", "date and time"),
    ],
)
def test_check_refuses_a_range_that_cannot_work(start, end, message):
    issues = definition_issues(parse_definition(_doc(_range("w", start, end))))
    assert any(message in i for i in issues), issues


def test_one_minute_is_a_range():
    assert definition_issues(parse_definition(_doc(_range("w", START, START)))) == []


def test_the_key_route_offers_it(client, ws):
    _, hdr = _key(client, ws, "range-key")
    nodes = {n["type"]: n for n in client.get(f"{BASE}/workflows/catalog", headers=hdr).json()["nodes"]}
    assert [f["type"] for f in nodes["omnichannel.date_range"]["fields"]] == ["omnichannelWorkspace", "dateTime", "dateTime"]
    body = client.post(f"{BASE}/workflows/validate", json={"draftDefinition": _doc(_range(ws, END, START))}, headers=hdr).json()
    assert any("end is before" in i["message"] for i in body["issues"])


def test_with_business_hours_a_holiday_reply_is_sent_on_a_working_day(client, session_factory, ws, monkeypatch):
    """25 December 2026 is a Friday inside working hours: the Date range sends
    the holiday reply and Business hours is never reached."""
    from modules.omnichannel.services.business_hours import BusinessHoursService

    db = session_factory()
    BusinessHoursService(db).set(
        DEFAULT_TENANT_ID, ws, timezone="Asia/Kuala_Lumpur", windows={"fri": [{"from": "09:00", "to": "18:00"}]}
    )
    db.commit()
    db.close()

    def note(node_id):
        return {"id": node_id, "kind": "action", "type": "omnichannel.add_comment",
                "config": {"contactId": contact, "body": node_id}, "position": {"x": 0, "y": 0}}

    contact = _seed_thread(session_factory, messages=[])
    hours = {"id": "h", "kind": "action", "type": "omnichannel.business_hours",
             "config": {"workspaceId": ws}, "position": {"x": 0, "y": 0}}
    doc = {
        "schemaVersion": 1,
        "nodes": [_trigger(), _range(ws), note("holiday"), hours, note("open"), note("closed")],
        "edges": [
            {"id": "1", "source": "t", "target": "d"},
            {"id": "2", "source": "d", "target": "holiday", "sourcePort": "inside"},
            {"id": "3", "source": "d", "target": "h", "sourcePort": "outside"},
            {"id": "4", "source": "h", "target": "open", "sourcePort": "inside"},
            {"id": "5", "source": "h", "target": "closed", "sourcePort": "outside"},
        ],
    }
    _at(monkeypatch, 2026, 12, 25, 10, 0, 0)

    status, error, nodes, _ = _start(session_factory, ws, doc, contact)

    assert status == RUN_SUCCESS, error
    assert nodes["holiday"][0] == "success"
    assert {nodes[n][0] for n in ("h", "open", "closed")} == {"skipped"}
