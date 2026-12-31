"""The server logs every request address (``start.sh``: ``--access-logfile -``),
and a lead search is often an email or a phone, so its value never gets there."""
from __future__ import annotations

import logging
from urllib.parse import unquote, unquote_plus


def _hide(address: str) -> str:
    # The log has the address as it came; the route matches it decoded.
    path, asked, query = address.partition("?")
    if not asked or "/lead-capture/" not in unquote(path):
        return address
    pairs = []
    for pair in query.split("&"):
        name, _, _value = pair.partition("=")
        pairs.append(f"{name}=***" if unquote_plus(name) == "search" else pair)
    return f"{path}?{'&'.join(pairs)}"


class HideLeadSearch(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's own shape: (client, method, address, http version, status).
        if isinstance(record.args, tuple):
            record.args = tuple(_hide(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def install() -> None:
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HideLeadSearch) for f in log.filters):
        log.addFilter(HideLeadSearch())
