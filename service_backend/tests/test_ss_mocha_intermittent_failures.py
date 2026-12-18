"""R178 - the shared service's Mocha (db2 open-REST wrapper) connection fails
now and then. The wrapper answers a bare 400 / 5xx / dropped connection on a
request it served fine a minute earlier (owner probe, SS-SO-FAST-QUEUE). The
page walk already retried that; the connection Test button / open-company
probe and the DO / GRN document feeds did not and failed on the first hiccup."""
import httpx
import pytest

from modules.autocount.doc_feed.vendor import DocFeedVendor, DocFeedVendorError
from modules.autocount.http_client import OpenProbeError, probe_open_connection

BASE = "https://autocount-wrapper.example.com/api"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)


def _client(answers):
    calls = []

    def handler(request):
        calls.append(request)
        answer = answers[min(len(calls), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return httpx.Client(transport=httpx.MockTransport(handler)), calls


LOCATIONS = httpx.Response(200, json=[{"Location": "HQ"}])


@pytest.mark.parametrize(
    "first",
    [httpx.Response(400, text="busy"), httpx.Response(502), httpx.ConnectError("reset"),
     httpx.ReadTimeout("slow")],
)
def test_probe_survives_one_transient_failure(first):
    client, calls = _client([first, LOCATIONS])
    assert probe_open_connection(BASE, transport=client) == [{"Location": "HQ"}]
    assert len(calls) == 2


def test_probe_gives_up_on_a_persistent_400_after_two_retries():
    client, calls = _client([httpx.Response(400, text="bad")])
    with pytest.raises(OpenProbeError) as raised:
        probe_open_connection(BASE, transport=client)
    assert "HTTP 400" in raised.value.message
    assert len(calls) == 3


def test_probe_never_retries_a_genuine_client_fault():
    client, calls = _client([httpx.Response(404)])
    with pytest.raises(OpenProbeError):
        probe_open_connection(BASE, transport=client)
    assert len(calls) == 1


class _StubClient:
    base_url = BASE
    last_latency_seconds = 0.1

    def __init__(self, answers):
        self.calls = 0
        self._answers = answers

    def get(self, path, params):
        self.calls += 1
        return self._answers[min(self.calls, len(self._answers)) - 1]


def test_document_feed_read_survives_one_transient_400():
    stub = _StubClient([httpx.Response(400, text="busy"), httpx.Response(200, json=[{"DocNo": "DO1"}])])
    rows = DocFeedVendor(stub).get_day("/deliveryorder", {"d": "20261201"})
    assert rows == [{"DocNo": "DO1"}]
    assert stub.calls == 2


def test_document_feed_read_fails_on_a_persistent_400():
    stub = _StubClient([httpx.Response(400, text="bad")])
    with pytest.raises(DocFeedVendorError):
        DocFeedVendor(stub).get_day("/deliveryorder", {"d": "20261201"})
    assert stub.calls == 3
