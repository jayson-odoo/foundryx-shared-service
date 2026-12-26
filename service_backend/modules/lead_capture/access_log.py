"""The server logs every request address (``start.sh``: ``--access-logfile -``),
and a lead search is often an email or a phone, so its value never gets there."""
from __future__ import annotations

import logging
import re

_SEARCH = re.compile(r"([?&]search=)[^&]*")


class HideLeadSearch(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # uvicorn's own shape: (client, method, address, http version, status).
        if isinstance(record.args, tuple):
            record.args = tuple(
                _SEARCH.sub(r"\1***", arg) if isinstance(arg, str) and "/lead-capture/" in arg else arg
                for arg in record.args
            )
        return True


def install() -> None:
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HideLeadSearch) for f in log.filters):
        log.addFilter(HideLeadSearch())
