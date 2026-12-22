"""Opening the designer asks for the same product list many times at once. Equal reads that overlap share one
CRM read, so the page never runs into the per-tenant cap; nothing is kept once the read has ended."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from modules.planner3d.services import catalogue_service as cs


class SlowCrm(cs._CrmSource):
    """One product, answered only when the test opens the gate."""

    def __init__(self, crm, key="k"):
        super().__init__("https://crm.example.com", key)
        self.crm = crm

    def products_page(self, company, offset):
        with self.crm.lock:
            self.crm.reads.append(company)
        assert self.crm.gate.wait(5)
        if self.crm.fails:
            raise self.crm.fails
        return {"data": [{"code": company, "price": len(self.crm.reads)}], "total": 1}


class Crm:
    def __init__(self):
        self.lock, self.gate, self.reads, self.fails, self.key = threading.Lock(), threading.Event(), [], None, "k"


@pytest.fixture
def crm(monkeypatch):
    crm = Crm()
    monkeypatch.setattr(cs, "_slots", {})
    monkeypatch.setattr(cs, "_source", lambda db, tenant_id: SlowCrm(crm, crm.key))
    monkeypatch.setattr(cs, "public_product", lambda raw, allow_relative: dict(raw))
    return crm


def _ask(company="SRT", tenant="t1"):
    try:
        return cs.products(None, tenant, company)["data"]
    except cs.CatalogueUnavailable:
        return "unavailable"


def _together(crm, asks):
    with ThreadPoolExecutor(len(asks)) as pool:
        futures = [pool.submit(_ask, *a) for a in asks]
        time.sleep(0.4)
        crm.gate.set()
        return [f.result(5) for f in futures]


def test_equal_reads_at_the_same_time_share_one_crm_read(crm):
    answers = _together(crm, [()] * 12)
    assert answers == [[{"code": "SRT", "price": 1}]] * 12
    assert crm.reads == ["SRT"]


def test_the_next_read_asks_the_crm_again(crm):
    crm.gate.set()
    assert _ask() == [{"code": "SRT", "price": 1}]
    assert _ask() == [{"code": "SRT", "price": 2}]


def test_a_failed_read_fails_for_everyone_who_shared_it_and_is_not_kept(crm):
    crm.fails = cs.CatalogueUnavailable("status 500")
    assert _together(crm, [()] * 6) == ["unavailable"] * 6
    assert crm.reads == ["SRT"]
    crm.fails = None
    assert _ask() == [{"code": "SRT", "price": 2}]


def test_companies_and_tenants_never_share_a_read(crm):
    answers = _together(crm, [("SRT", "t1"), ("MCH", "t1"), ("SRT", "t2")])
    assert [a[0]["code"] for a in answers] == ["SRT", "MCH", "SRT"]
    assert sorted(crm.reads) == ["MCH", "SRT", "SRT"]


def test_a_slow_crm_holds_a_limited_number_of_requests_of_one_tenant(crm, monkeypatch):
    """The limit counts every waiting request of the tenant, whichever company it asks for."""
    monkeypatch.setattr(cs, "MAX_WAITING_PER_TENANT", 3)
    with ThreadPoolExecutor(13) as pool:
        first = [pool.submit(_ask, c) for c in ("SRT", "MCH")]
        time.sleep(0.2)
        more = [pool.submit(_ask, c) for c in ("SRT", "MCH") * 5]
        other = pool.submit(_ask, "SRT", "t2")
        time.sleep(0.4)
        assert sum(f.done() for f in more) == 7
        crm.gate.set()
        answers = [f.result(5) for f in more]
        assert answers.count("unavailable") == 7
        assert "unavailable" not in [f.result(5) for f in (*first, other)]
    # The places are free again.
    crm.gate.clear()
    assert "unavailable" not in _together(crm, [()] * 4)


def test_an_unexpected_error_does_not_block_the_next_read(crm):
    crm.fails = RuntimeError("bug")
    crm.gate.set()
    with pytest.raises(RuntimeError):
        cs.products(None, "t1", "SRT")
    crm.fails = None
    assert _ask() == [{"code": "SRT", "price": 2}]


def test_a_changed_connection_does_not_share_the_old_connections_read(crm):
    with ThreadPoolExecutor(2) as pool:
        old = pool.submit(_ask)
        time.sleep(0.2)
        crm.key = "new key"
        new = pool.submit(_ask)
        time.sleep(0.2)
        crm.gate.set()
        old.result(5), new.result(5)
    assert crm.reads == ["SRT", "SRT"]


def test_a_waiting_request_gives_its_database_connection_back(crm, monkeypatch):
    released = []
    monkeypatch.setattr(cs, "release_read_transactions", lambda: released.append(1))
    _together(crm, [()] * 4)
    assert len(released) == 3


def test_a_waiting_request_gives_up_at_the_time_limit(crm, monkeypatch):
    with ThreadPoolExecutor(2) as pool:
        reader = pool.submit(_ask)
        time.sleep(0.2)
        monkeypatch.setattr(cs, "TIMEOUT_SECONDS", 0.2)
        assert pool.submit(_ask).result(2) == "unavailable"
        crm.gate.set()
        assert reader.result(5) == [{"code": "SRT", "price": 1}]


def test_one_reader_changing_its_rows_does_not_change_anothers(crm):
    first, second = _together(crm, [(), ()])
    first[0]["code"] = "changed"
    assert second[0]["code"] == "SRT"
