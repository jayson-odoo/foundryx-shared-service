"""A stand-in AutoCount print door (no network), beside ``fake_vendor.py``: the contract the
vendor path and our own helper share, served behind an ``httpx.MockTransport``.

``GET /DocumentPDFbydockey?DocType=&DocKey=[&ReportName=]`` answers the seeded PDF with
``Content-Disposition: attachment; filename="<DocNo>.pdf"``, or 404 for a document it was not given;
``GET /DocumentPDFLayouts?DocType=`` answers the layout names. Failure injection (``mode``) is
consumed by every call until reset: ``timeout`` (read timeout), ``connect`` (refused), ``html``
(a login page instead of a PDF), ``huge`` (over the size cap), ``error`` (500).
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional, Tuple

import httpx

PDF_BYTES = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class FakePrintDoor:
    def __init__(self) -> None:
        self.docs: Dict[Tuple[str, int], str] = {}  # (DocType, DocKey) -> DocNo
        self.layouts: Dict[str, List[str]] = {}
        self.calls: List[httpx.Request] = []
        self.mode: Optional[str] = None
        self.transport = httpx.MockTransport(self._handle)

    def seed(self, doc_type: str, doc_key: int, doc_no: str) -> None:
        self.docs[(doc_type, doc_key)] = doc_no

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.mode == "timeout":
            raise httpx.ReadTimeout("injected")
        if self.mode == "connect":
            raise httpx.ConnectError("injected")
        leaf = request.url.path.rsplit("/", 1)[-1].lower()
        params = dict(request.url.params)
        if leaf == "documentpdflayouts":
            return httpx.Response(200, content=json.dumps(self.layouts.get(params.get("DocType", ""), [])),
                                  headers={"content-type": "application/json"})
        if leaf != "documentpdfbydockey":
            return httpx.Response(404, text="no such door")
        if self.mode == "error":
            return httpx.Response(500, text="boom")
        doc_no = self.docs.get((params.get("DocType", ""), int(params.get("DocKey") or 0)))
        if doc_no is None:
            return httpx.Response(404, text="no such document")
        if self.mode == "html":
            return httpx.Response(200, content=b"<html>sign in</html>", headers={"content-type": "text/html"})
        content = PDF_BYTES + (b"0" * (11 * 1024 * 1024) if self.mode == "huge" else b"")
        return httpx.Response(200, content=content, headers={
            "content-type": "application/pdf", "content-disposition": f'attachment; filename="{doc_no}.pdf"'})
