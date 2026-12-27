"""``http.request`` - the generic outbound-HTTP core action (plan sprint-4/31
S5, AC-WFP-57..62). Gated by the CORE permission ``workflows.http``
(``ActionDef.permission``, mirrors ``workflows.code``'s gate on
``code.run``): an API-key-free, tenant-authored outbound HTTP call is the
same blast radius as a Code node (D-A5-12).

Security invariants:
- https-only, re-checked via ``app/services/url_guard.py`` IMMEDIATELY
  BEFORE every request (never trust publish-time validation alone - a URL
  that looked public at save can resolve internally by the time the node
  actually runs).
- Redirects are DISABLED on the client (``follow_redirects=False``) - a 3xx
  to an internal address would otherwise bypass the pre-flight-only guard.
- The response read is capped (``MAX_RESPONSE_BYTES``) so a hostile/huge body
  can never be buffered in full; a non-text response records size + content
  type only, never bytes.
- Header VALUES are merge-rendered here at execution time but the field is
  NOT declared ``mergeable`` on the ``ActionDef`` - the generic
  ``executor._node_input_json`` trace helper only renders fields flagged
  ``mergeable``, so a merge-TOKEN-authored header value is never written to
  the run trace. The ``headers`` field is ALSO flagged ``redacted=True``
  (plan 31 review B1) - this closes the gap the ``mergeable=False``
  convention alone missed: a LITERAL secret typed straight into the graph
  (no merge token at all) is masked (``"***"``) in the stored ``config``
  itself, before it ever reaches ``input_json``. The same masking applies to
  a transport error's message (h11 echoes a rejected header value verbatim).
  This is enforced by ``tests/test_http_workflow_action.py``, not by any
  further special case here.
"""
from __future__ import annotations

import json as json_module
import threading
import time
import zlib
from typing import Any, Dict, List, Sequence, Tuple
from urllib.parse import quote, quote_plus, urlencode

import httpx
from sqlalchemy.orm import Session

from app.services.url_guard import GuardedTransport, UrlGuardError, assert_deliverable, call_within
from app.template_engine.merge import render_tokens
from app.workflow_engine import secret_headers
from app.workflow_engine.context import render_field
from app.workflow_engine.registry import StepFailed


class ActionError(StepFailed):
    pass


METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
BODY_MODES = ("none", "json", "text", "form", "xml")
DEFAULT_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 30
MAX_RESPONSE_BYTES = 256 * 1024  # AC-WFP-57/59 response-read cap
MAX_JSON_FLATTEN_KEYS = 500  # safety valve - never explode an enormous body
MAX_REQUEST_BODY_BYTES = 1024 * 1024  # 1 MB - authored config, not a file upload
MAX_HEADER_NAME_LENGTH = 256
MAX_HEADER_VALUE_LENGTH = 8000  # generous (Bearer JWTs, signed cookies) but bounded


# Request headers that change the framing or the route of a request. A workflow
# may not set them, whoever authored it.
_FORBIDDEN_HEADER_NAMES = frozenset(
    {
        "host", "connection", "content-length", "transfer-encoding", "te",
        "upgrade", "keep-alive", "trailer", "expect",
        # headers a front proxy may read to pick a route or a host
        "forwarded", "x-forwarded-host", "x-original-url", "x-rewrite-url",
    }
)


def is_forbidden_header_name(name: str) -> bool:
    lowered = (name or "").strip().lower()
    return lowered in _FORBIDDEN_HEADER_NAMES or lowered.startswith("proxy-")


def _timeout_seconds(config: Dict[str, Any]) -> int:
    raw = config.get("timeoutSeconds")
    try:
        value = int(str(raw)) if raw not in (None, "") else DEFAULT_TIMEOUT_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    if value <= 0:
        value = DEFAULT_TIMEOUT_SECONDS
    return min(value, MAX_TIMEOUT_SECONDS)


def _headers(
    config: Dict[str, Any], ctx: Dict[str, Any], reveal: Any = None
) -> Tuple[Dict[str, str], List[str]]:
    """Merge-render each header VALUE (never traced - see module docstring).
    Blank keys are dropped; a later duplicate key wins (author order).

    Name/value are length- and CRLF-checked HERE (plan 31 review nit) rather
    than left for h11 to reject as a raw transport exception - a clean
    ``ActionError`` is a better node failure than a translated protocol error,
    and it means the http-client library never even SEES an illegal value."""
    rows = config.get("headers")
    out: Dict[str, str] = {}
    secrets: List[str] = []
    if not isinstance(rows, list):
        return out, secrets
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        if row.get("secretId"):
            # Stored apart from the definition; never merge-rendered.
            value = reveal(str(row["secretId"]))
            secrets.append(value)
        else:
            value = render_field(row.get("value"), ctx)
        if len(key) > MAX_HEADER_NAME_LENGTH or len(value) > MAX_HEADER_VALUE_LENGTH:
            raise ActionError("A header name or value is too long.")
        if any(ch in key for ch in ("\r", "\n")) or any(ch in value for ch in ("\r", "\n")):
            raise ActionError("A header name or value contains an illegal character.")
        if is_forbidden_header_name(key):
            raise ActionError("A header name is not allowed on this request.")
        out[key] = value
    return out, secrets


def _secret_forms(secrets: Sequence[str]) -> List[str]:
    """Every way a server could plainly echo a secret back, longest first."""
    forms = set()
    for value in secrets:
        parts = [value]
        scheme, _, token = value.partition(" ")
        if scheme.lower() in ("bearer", "basic", "token", "apikey") and len(token) >= 6:
            parts.append(token)
        for part in parts:
            escaped = json_module.dumps(part)[1:-1]
            forms.update(
                {part, escaped, escaped.replace("/", "\\/"), quote(part, safe=""), quote_plus(part)}
            )
    return sorted((f for f in forms if f), key=len, reverse=True)


def _masked(value: Any, forms: Sequence[str]) -> Any:
    """``value`` with every secret form replaced, in keys and values."""
    if not forms:
        return value
    if isinstance(value, str):
        for form in forms:
            value = value.replace(form, "***")
        return value
    if isinstance(value, dict):
        return {_masked(k, forms): _masked(v, forms) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v, forms) for v in value]
    return value


def _is_text_content_type(content_type: str) -> bool:
    ct = (content_type or "").split(";")[0].strip().lower()
    if not ct:
        return False
    if ct.startswith("text/"):
        return True
    if ct in (
        "application/json",
        "application/xml",
        "application/javascript",
        "application/x-www-form-urlencoded",
    ):
        return True
    return ct.endswith("+json") or ct.endswith("+xml")


def _flatten_json(value: Any, prefix: str, out: Dict[str, Any], budget: List[int]) -> None:
    """Flatten a parsed JSON value into ``prefix.<dotted path>`` keys so the
    node output's flat-dotted contract (``nodes.<id>.json.<path>``) resolves
    through the SAME substitution-only merge renderer every other output
    already uses (no nested-object traversal support anywhere else in the
    engine - see ``app/template_engine/merge.py``). Capped so an enormous
    response body can never explode the run's output/trace row."""
    if budget[0] <= 0:
        return
    if isinstance(value, dict):
        for key, sub in value.items():
            if budget[0] <= 0:
                return
            _flatten_json(sub, f"{prefix}.{key}", out, budget)
    elif isinstance(value, list):
        for index, sub in enumerate(value):
            if budget[0] <= 0:
                return
            _flatten_json(sub, f"{prefix}.{index}", out, budget)
    else:
        out[prefix] = value
        budget[0] -= 1


def _body_and_content_type(
    config: Dict[str, Any], ctx: Dict[str, Any]
) -> Tuple[bytes, str]:
    """Merge-render the body per ``bodyMode``. AC-WFP-62: a ``json`` body mode
    must parse as JSON post-render, or the node fails BEFORE sending anything."""
    mode = str(config.get("bodyMode") or "none")
    if mode not in BODY_MODES:
        mode = "none"
    if mode == "none":
        return b"", ""
    if mode == "form":
        rows = config.get("formFields")
        pairs = [
            (str(row.get("key") or "").strip(), render_field(row.get("value"), ctx))
            for row in (rows if isinstance(rows, list) else [])
            if isinstance(row, dict) and str(row.get("key") or "").strip()
        ]
        encoded = urlencode(pairs).encode("ascii")
        if len(encoded) > MAX_REQUEST_BODY_BYTES:
            raise ActionError("The request body exceeds the size limit.")
        return encoded, "application/x-www-form-urlencoded"
    if mode == "xml":
        # Merged values are escaped, so a contact's text stays text.
        facts = {k: ("" if v is None else str(v)) for k, v in ctx.items()}
        rendered = render_tokens(str(config.get("body") or ""), facts, mode="send", escape=True)
    else:
        rendered = render_field(config.get("body"), ctx)
    if mode == "json":
        if not rendered.strip():
            raise ActionError("The request body is not valid JSON after merging.")
        try:
            json_module.loads(rendered)
        except (ValueError, TypeError) as exc:
            raise ActionError(
                "The request body is not valid JSON after merging."
            ) from exc
        content_type = "application/json"
    elif mode == "xml":
        content_type = "application/xml; charset=utf-8"
    else:
        content_type = "text/plain; charset=utf-8"
    encoded = rendered.encode("utf-8")
    if len(encoded) > MAX_REQUEST_BODY_BYTES:
        raise ActionError("The request body exceeds the size limit.")
    return encoded, content_type


_ENCODING_UNSUPPORTED = "The response uses a content encoding that is not supported."
_ENCODING_UNREADABLE = "The response body could not be decoded."


def _single_encoding(header_value: str) -> str:
    """The one content coding to decode: "" (none), "gzip" or "deflate". A
    stacked list or any other coding fails the node."""
    tokens = [t.strip().lower() for t in (header_value or "").split(",") if t.strip()]
    tokens = [t for t in tokens if t != "identity"]
    if not tokens:
        return ""
    if len(tokens) > 1:
        raise ActionError(_ENCODING_UNSUPPORTED)
    token = tokens[0]
    if token in ("gzip", "x-gzip"):
        return "gzip"
    if token == "deflate":
        return "deflate"
    raise ActionError(_ENCODING_UNSUPPORTED)


def _decode_bounded(coding: str, wire: bytes) -> Tuple[bytes, bool]:
    """Decode ONE gzip or deflate layer, producing at most MAX_RESPONSE_BYTES.
    Returns (bytes, cut) where cut means the output hit the cap."""
    attempts = [16 + zlib.MAX_WBITS] if coding == "gzip" else [zlib.MAX_WBITS, -zlib.MAX_WBITS]
    last: Exception = ValueError("no attempt")
    for wbits in attempts:
        decoder = zlib.decompressobj(wbits)
        out = bytearray()
        try:
            data = wire
            while data and len(out) <= MAX_RESPONSE_BYTES:
                out += decoder.decompress(data, MAX_RESPONSE_BYTES + 1 - len(out))
                data = decoder.unconsumed_tail
        except zlib.error as exc:
            last = exc
            continue
        if len(out) > MAX_RESPONSE_BYTES:
            return bytes(out[:MAX_RESPONSE_BYTES]), True
        return bytes(out), False
    raise ActionError(_ENCODING_UNREADABLE) from last


def http_request(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    method = str(config.get("method") or "").strip().upper()
    if method not in METHODS:
        raise ActionError("Method is not configured.")
    url = render_field(config.get("url"), ctx).strip()
    if not url:
        raise ActionError("URL is empty after merging.")
    timeout = _timeout_seconds(config)
    started = time.monotonic()
    try:
        # The pre-flight resolves the host: it counts against the same deadline.
        call_within(timeout, assert_deliverable, url)
    except UrlGuardError as exc:
        # AC-WFP-58: uniform refusal message, no request ever sent.
        raise ActionError(f"URL refused: {exc}") from exc
    except TimeoutError as exc:
        raise ActionError("Request timed out.") from exc

    def reveal(secret_id: str) -> str:
        scope = secret_headers.scope_of(db, tenant_id, ctx.get("_workflow.workflowId"))
        try:
            return secret_headers.reveal(
                db, tenant_id, scope, secret_id, secret_headers.url_host(url)
            )
        except secret_headers.SecretError as exc:
            raise ActionError(str(exc)) from exc

    headers, secrets = _headers(config, ctx, reveal)
    body, default_content_type = _body_and_content_type(config, ctx)
    try:
        return perform_request(
            method, url, headers, body, default_content_type, timeout, started, secrets=secrets
        )
    except ActionError:
        raise
    except Exception as exc:
        if not secrets:
            raise
        # An unexpected error's text could quote a header: keep its class only.
        raise ActionError(f"Request failed: {type(exc).__name__}") from None


def perform_request(
    method: str,
    url: str,
    headers: Dict[str, str],
    body: bytes,
    default_content_type: str,
    timeout: int,
    started: float,
    fail_on_status: bool = True,
    secrets: Sequence[str] = (),
) -> Dict[str, Any]:
    """Send an already-built request through the guarded transport and read the
    capped response. ``started`` is the monotonic start of the whole node: the
    deadline covers everything since then. Shared by ``http.request`` and the
    signed host call, which builds its body itself and must not have it
    merge-rendered a second time. ``fail_on_status=False`` returns a non-2xx
    reply (``ok`` false, ``body``) so the caller can read the host's own message."""
    if default_content_type and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = default_content_type

    # Ask for an unencoded body; a server that encodes anyway is handled below.
    for existing in [k for k in headers if k.lower() == "accept-encoding"]:
        del headers[existing]
    headers["Accept-Encoding"] = "identity"

    # Resolving and connecting get what is left of the overall deadline.
    transport = GuardedTransport(budget=max(timeout - (time.monotonic() - started), 0.05))
    expired = threading.Event()

    def _expire() -> None:
        # The deadline covers the whole exchange (connect, status line,
        # headers, body): cut the open sockets so a blocked read ends now.
        expired.set()
        abort = getattr(transport, "abort_connections", None)
        if abort is not None:
            abort()

    watchdog = threading.Timer(max(timeout - (time.monotonic() - started), 0.05), _expire)
    watchdog.daemon = True
    status_code = 0
    content_type = ""
    is_text = False
    raw = b""
    total = 0
    truncated = False
    watchdog.start()
    try:
        # A fresh client per request whose transport connects only to an
        # address that passed the guard at connect time. `follow_redirects=
        # False` is explicit (never inherited from a default that could
        # change) - a 302 to an internal address must never be auto-followed
        # past the guard.
        with httpx.Client(
            transport=transport, timeout=timeout, follow_redirects=False,
        ) as client, client.stream(
            method, url, headers=headers, content=body or None,
        ) as resp:
            status_code = resp.status_code
            content_type = resp.headers.get("content-type", "")
            is_text = _is_text_content_type(content_type)
            # Take the coding out of the headers so the client hands over the
            # bytes as they came; at most ONE gzip or deflate layer is decoded
            # below, bounded by the same cap.
            encoding = resp.headers.pop("content-encoding", "") or ""
            # A HEAD reply names the body's coding but has no body.
            coding = "" if method == "HEAD" else _single_encoding(encoding)
            chunks: List[bytes] = []
            try:
                for chunk in resp.iter_bytes():
                    # Wall-clock deadline (plan 31 review S3): `timeout=` on
                    # the client is a PER-OPERATION budget, not a cap on total
                    # elapsed time - a hostile endpoint drip-feeding one byte
                    # every few seconds under the read timeout would otherwise
                    # hold this worker slot indefinitely. Checked BEFORE
                    # counting the chunk so a slow-drip response truncates even
                    # when every individual read succeeds.
                    if time.monotonic() - started > timeout:
                        truncated = True
                        break
                    total += len(chunk)
                    if total > MAX_RESPONSE_BYTES:  # the cap counts bytes on the wire
                        truncated = True
                        break
                    chunks.append(chunk)
            except httpx.HTTPError:
                if not expired.is_set():
                    raise
                truncated = True  # the deadline cut the body: keep what arrived
            raw = b"".join(chunks)
    except UrlGuardError as exc:
        raise ActionError(f"URL refused: {exc}") from exc
    except httpx.HTTPError as exc:
        if expired.is_set():
            raise ActionError("Request timed out.") from exc
        # AC-WFP-60: a transport error fails the node with its error class in
        # the message - no silent success. Scrub any CONFIGURED header value
        # out of the message (B1, second leg): `httpx.LocalProtocolError` (an
        # `HTTPError`) is what h11 raises for an illegal header value, and its
        # message ECHOES the raw value - without this, a value that never
        # reaches `input_json` could still leak via `WorkflowRunNode.error`.
        # A plain `str.replace` scrub relies on the value here being the
        # SAME string that could appear verbatim in `exc` - it works because
        # every value already passed the CRLF/length pre-check above (line
        # ~88) unmodified (h11 raises on the raw value, not a mutated copy);
        # if that pre-check ever normalizes/truncates a value before this
        # point, this scrub would need to replace on the ORIGINAL, not the
        # checked one.
        if secrets:
            # The client may quote a header in a changed form: no detail at all.
            raise ActionError(f"Request failed: {type(exc).__name__}") from None
        message = f"Request failed: {type(exc).__name__}: {exc}"
        for secret_value in headers.values():
            if secret_value:
                message = message.replace(secret_value, "***")
        raise ActionError(message) from exc
    finally:
        watchdog.cancel()
    if coding and raw:
        raw, cut = _decode_bounded(coding, raw)
        truncated = truncated or cut
    total = len(raw)
    duration_ms = int((time.monotonic() - started) * 1000)

    forms = _secret_forms(secrets)
    ok = 200 <= status_code < 300
    output: Dict[str, Any] = {
        "statusCode": status_code,
        "ok": ok,
        "durationMs": duration_ms,
    }
    if is_text:
        text_body = raw.decode("utf-8", errors="replace")
        if truncated and forms:
            # A cut can leave half a secret at the end, which would not match.
            text_body = text_body[: -len(forms[0])]
        text_body = _masked(text_body, forms)
        output["body"] = text_body + (" (truncated)" if truncated else "")
        if not truncated:
            # A truncated body is incomplete by definition - never attempt to
            # parse it as JSON (a false "successful" parse of a cut-off
            # document would be worse than no parse at all).
            try:
                parsed = json_module.loads(text_body) if text_body.strip() else None
            except (ValueError, TypeError):
                parsed = None
            if parsed is not None and forms:
                # A JSON escape can spell a value many ways: keep the body as
                # the parsed document with the secrets masked.
                parsed = _masked(parsed, forms)
                output["body"] = json_module.dumps(parsed, separators=(",", ":"))
            if parsed is not None:
                output["json"] = json_module.dumps(parsed, separators=(",", ":"))
                # Only flatten a CONTAINER root (dict/list) - a scalar root
                # (`5`, `"hi"`) would otherwise write `flat["json"] = 5` and
                # `output.update(flat)` clobbers the compact-dumps STRING
                # above with the raw scalar, flipping the output's type
                # (plan 31 review nit). A scalar root has no dotted sub-path
                # to expose anyway - `output["json"]` already carries it.
                if isinstance(parsed, (dict, list)):
                    flat: Dict[str, Any] = {}
                    _flatten_json(parsed, "json", flat, [MAX_JSON_FLATTEN_KEYS])
                    output.update(flat)
    else:
        # AC-WFP-59: a non-text response records size + content type only -
        # never the raw bytes. A TRUNCATED size is reported as a rounded cap
        # ("256 KB+"), not the exact byte count at the moment of the break -
        # that count is an artifact of chunk boundaries, not a real size
        # (plan 31 review nit).
        size_text = f"{MAX_RESPONSE_BYTES // 1024} KB+" if truncated else f"{total} bytes"
        output["body"] = f"[{content_type or 'binary'}, {size_text}]"
    output = _masked(output, forms)

    if not ok and fail_on_status:
        # AC-WFP-60: a non-2xx response fails the node (with the status code
        # in the message) - the run FAILS and downstream nodes skip.
        raise ActionError(f"Request returned status {status_code}.", output=output)
    return output
