"""Set the AutoCount server list for a test that has no database of its own."""
from __future__ import annotations

from modules.autocount.sql_source import host_guard
from modules.autocount.sql_source.host_list import HostPolicy


def set_policy(monkeypatch, *entries: str, refuse: bool = True) -> None:
    monkeypatch.setattr(host_guard, "load_policy", lambda: HostPolicy(tuple(entries), refuse=refuse))
