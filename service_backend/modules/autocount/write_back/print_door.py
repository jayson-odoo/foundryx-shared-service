"""The AutoCount print door: AutoCount's own PDF of a sales document (IV, CS, CN, DN).

The door runs on the AutoCount PC (the vendor's API, or our own helper; one contract):

* ``GET /DocumentPDFbydockey?DocType=IV|CS|CN|DN&DocKey=<n>[&ReportName=<layout>]`` answers the PDF,
  ``Content-Disposition: attachment; filename="<DocNo>.pdf"``, or 404 when the document is unknown.
* ``GET /DocumentPDFLayouts?DocType=<type>`` lists the layout names (a JSON array of strings).

Settings live on the company's AutoCount write connection (``config_json``), never in code:
``printDoorUrl`` and one default layout per kind (``printLayoutIV`` ...). Unset = switched off.
Nothing here writes to AutoCount or stores a PDF.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from app.services.url_guard import UrlGuardError

from modules.autocount.http_client import shared_autocount_client
from modules.autocount.http_source import server_gate
from modules.autocount.write_back import call_log as cl

PDF_KINDS: Mapping[str, str] = {"iv": "IV", "cs": "CS", "cn": "CN", "dn": "DN"}
MAX_PDF_BYTES = 10 * 1024 * 1024
RENDER_SECONDS = 60.0
CONNECT_SECONDS = 10.0

PDF_NOT_SET_UP = "PDF_NOT_SET_UP"
DOC_NOT_FOUND = "DOC_NOT_FOUND"
UNREACHABLE = "UNREACHABLE"
RENDER_TIMEOUT = "RENDER_TIMEOUT"
NOT_A_PDF = "NOT_A_PDF"
INVALID_REQUEST = "INVALID_REQUEST"  # the door does not have the asked layout

_STATUS = {PDF_NOT_SET_UP: 503, DOC_NOT_FOUND: 404, UNREACHABLE: 502, RENDER_TIMEOUT: 504, NOT_A_PDF: 502,
           INVALID_REQUEST: 422}
_MESSAGES = {
    PDF_NOT_SET_UP: "The AutoCount PDF is not set up for this company and document kind.",
    DOC_NOT_FOUND: "AutoCount has no such document.",
    UNREACHABLE: "The AutoCount print door could not be reached.",
    RENDER_TIMEOUT: "AutoCount did not draw the PDF in time.",
    NOT_A_PDF: "AutoCount did not answer a PDF.",
    INVALID_REQUEST: "reportName is not a layout of the AutoCount print door.",
}
_FILENAME = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_MAX_LAYOUT = 100


class PrintDoorError(Exception):
    def __init__(self, code: str) -> None:
        self.code, self.status_code, self.message = code, _STATUS[code], _MESSAGES[code]
        super().__init__(code)


class PrintRefused(Exception):
    """A write-gate refusal (db3 guard, write off): ``code`` is the guard's own code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class PrintDoorSettings:
    url: str
    layouts: Mapping[str, str]  # kind code ("IV") -> default layout name

    def layout_for(self, doc_type: str) -> Optional[str]:
        return self.layouts.get(doc_type)


def settings_of(config: Optional[Mapping[str, Any]]) -> Optional[PrintDoorSettings]:
    """The door's settings from a connection's config, None when no address is set."""
    cfg = config or {}
    url = str(cfg.get("printDoorUrl") or "").strip().rstrip("/")
    if not url:
        return None
    layouts = {t: str(cfg.get(f"printLayout{t}") or "").strip() for t in PDF_KINDS.values()}
    return PrintDoorSettings(url, {t: n for t, n in layouts.items() if n})


def enabled_for(settings: Optional[PrintDoorSettings], doc_type: str) -> bool:
    """On only when the door has an address AND a default layout for the kind."""
    return settings is not None and settings.layout_for(doc_type) is not None


@dataclass(frozen=True)
class PrintedPdf:
    content: bytes
    doc_no: Optional[str]


def clean_report_name(value: Optional[str]) -> Optional[str]:
    """A caller's layout name, or None; control characters and absurd lengths are refused by the caller."""
    text = (value or "").strip()
    if not text:
        return None
    if len(text) > _MAX_LAYOUT or any(ord(c) < 0x20 for c in text):
        raise ValueError("reportName")
    return text


def _doc_no_of(disposition: str) -> Optional[str]:
    match = _FILENAME.search(disposition or "")
    if not match:
        return None
    name = match.group(1).strip()
    name = name[:-4] if name.lower().endswith(".pdf") else name
    name = _SAFE_NAME.sub("_", name).strip("._")
    return name[:80] or None


def fetch_pdf(
    settings: PrintDoorSettings, doc_type: str, doc_key: int, report_name: str, *,
    headers: Optional[Mapping[str, str]] = None, log: Optional[cl.CallLog] = None, book_url: str = "",
    transport: Optional[httpx.BaseTransport] = None, tenant_id: str = "",
) -> PrintedPdf:
    """One GET to the print door through the guarded client (redirects off), logged as one call row.
    Raises ``PrintDoorError``. The answer must start ``%PDF-``, be at most 10 MB and arrive within 60 s.
    The call takes the print door server's turn like every person-waited AutoCount call (load strategy):
    it queues behind the page in flight and counts toward the safety stop, which never refuses it."""
    params: Dict[str, str] = {"DocType": doc_type, "DocKey": str(doc_key), "ReportName": report_name}
    path = "/DocumentPDFbydockey"
    started = log.started() if log else None
    sent_path = str(httpx.URL(path, params=params))

    def done(status: Optional[int], text: Optional[str], outcome: str, code: Optional[str]) -> None:
        if log is not None and started is not None:
            log.record(base_url=book_url or settings.url, method="GET", path=sent_path, started=started,
                       status=status, body=text, outcome=outcome, error_code=code)
        # counted toward the safety stop like every person-waited call: a refused or unreachable door is a failure
        server_gate.record_result(settings.url, ok=bool(status and status < 500), tenant_id=tenant_id)

    timeout = httpx.Timeout(RENDER_SECONDS, connect=CONNECT_SECONDS)
    client = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False) if transport else None
    try:
        with server_gate.turn(settings.url, priority=server_gate.PRIORITY_USER, hold_seconds=RENDER_SECONDS,
                              tenant_id=tenant_id):
            deadline = time.monotonic() + RENDER_SECONDS  # the render's clock starts when the turn is ours
            http = client or shared_autocount_client()
            request = http.build_request("GET", settings.url + path, params=params, headers=dict(headers or {}), timeout=timeout)
            response = http.send(request, stream=True)
            try:
                if response.status_code == 404:
                    done(404, None, cl.HTTP_ERROR, DOC_NOT_FOUND)
                    raise PrintDoorError(DOC_NOT_FOUND)
                if response.status_code == 400:
                    done(400, None, cl.HTTP_ERROR, INVALID_REQUEST)
                    raise PrintDoorError(INVALID_REQUEST)
                if not response.is_success:
                    done(response.status_code, None, cl.HTTP_ERROR, UNREACHABLE)
                    raise PrintDoorError(UNREACHABLE)
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_PDF_BYTES:
                        done(response.status_code, f"over {MAX_PDF_BYTES} bytes", cl.HTTP_ERROR, NOT_A_PDF)
                        raise PrintDoorError(NOT_A_PDF)
                    if time.monotonic() > deadline:
                        raise httpx.ReadTimeout("deadline")
                    chunks.append(chunk)
                content = b"".join(chunks)
                if not content.startswith(b"%PDF-"):
                    done(response.status_code, "not a PDF", cl.HTTP_ERROR, NOT_A_PDF)
                    raise PrintDoorError(NOT_A_PDF)
                done(response.status_code, f"PDF {len(content)} bytes", cl.OK, None)
                return PrintedPdf(content, _doc_no_of(response.headers.get("content-disposition", "")))
            finally:
                response.close()
    except PrintDoorError:
        raise
    except httpx.ConnectTimeout:
        done(None, None, cl.TIMEOUT, UNREACHABLE)
        raise PrintDoorError(UNREACHABLE) from None
    except httpx.TimeoutException:
        done(None, None, cl.TIMEOUT, RENDER_TIMEOUT)
        raise PrintDoorError(RENDER_TIMEOUT) from None
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, UrlGuardError):  # refused, guard, broken stream
        done(None, None, cl.CONNECT_ERROR, UNREACHABLE)
        raise PrintDoorError(UNREACHABLE) from None
    finally:
        if client is not None:
            client.close()


def same_host(door_url: str, book_url: str) -> bool:
    """Whether the door is on the book connection's own host (only then does it get the connection's API key)."""
    try:
        return bool(urlsplit(door_url).hostname) and urlsplit(door_url).hostname == urlsplit(book_url).hostname
    except ValueError:
        return False
