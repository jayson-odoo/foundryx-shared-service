"""The open AutoCount REST wrapper answers a bare 400 / 5xx or drops a
connection now and then on a request it served fine a minute earlier (owner
probe, 1-8 Nov). The page walk retried that; the connection probe, the
document feeds and the task preview must too. conftest stubs time.sleep and
DNS for this filename scope."""
import httpx
import pytest

from modules.autocount.doc_feed.vendor import DocFeedVendor, DocFeedVendorError
from modules.autocount.http_client import (
    OpenProbeError, probe_open_connection, probe_open_connection_timed,
)
from modules.autocount.http_source.preview import HttpPreviewError, run_http_preview

BASE = "https://autocount-wrapper.example.com/api"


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


def test_probe_latency_is_the_answering_attempts_own(monkeypatch):
    clock = iter([0.0, 10.0, 10.5])  # attempt 2 starts at 10 s, answers at 10.5 s
    monkeypatch.setattr("time.monotonic", lambda: next(clock))
    client, _ = _client([httpx.ReadTimeout("slow"), LOCATIONS])
    rows, elapsed = probe_open_connection_timed(BASE, transport=client)
    assert rows == [{"Location": "HQ"}]
    assert elapsed == pytest.approx(0.5)


_PAGE = {"Data": [{"ItemCode": "A1"}], "Page": 1, "PageSize": 5, "TotalRecords": 1}


def test_task_preview_survives_one_transient_400():
    client, calls = _client([httpx.Response(400, text="busy"), httpx.Response(200, json=_PAGE)])
    result = run_http_preview(BASE, "/itembypage", transport=client)
    assert len(calls) == 2
    assert result.rows


def test_task_preview_fails_on_a_persistent_400():
    client, calls = _client([httpx.Response(400, text="bad")])
    with pytest.raises(HttpPreviewError) as raised:
        run_http_preview(BASE, "/itembypage", transport=client)
    assert "HTTP 400" in str(raised.value)
    assert len(calls) == 3


def test_preview_without_timeout_retry_skips_a_timeout_but_still_retries_a_400():
    # AC-11-29: retry_timeouts=False (what the column probe passes) ends under Cloudflare's cut.
    client, calls = _client([httpx.ReadTimeout("slow"), httpx.Response(200, json=_PAGE)])
    with pytest.raises(HttpPreviewError):
        run_http_preview(BASE, "/itembypage", transport=client, retry_timeouts=False)
    assert len(calls) == 1

    client, calls = _client([httpx.Response(400, text="busy"), httpx.Response(200, json=_PAGE)])
    assert run_http_preview(BASE, "/itembypage", transport=client, retry_timeouts=False).rows
    assert len(calls) == 2
