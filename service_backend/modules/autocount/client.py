"""AutoCount session-auth HTTP client (AC-13-03 / AC-13-04 / AC-13-04a).

    !!  EVERY RULE HERE WAS VERIFIED AGAINST THE LIVE DEMO INSTANCE (2026-07-21). !!
    !!  The vendor Postman collection is stale and partly WRONG - where the two   !!
    !!  disagree, this file is right and the collection is not.                   !!

Four things about this API are counter-intuitive enough to cost a diagnostic
cycle each, so they are stated up front:

1. **Use ``JWTToken``, not ``Token``.** ``POST /api/Server/Login`` returns a BARE
   JSON ARRAY whose ``[0]`` carries BOTH a ``Token`` (a GUID) and a ``JWTToken``.
   The collection stores the GUID in ``{{token}}``; it is rejected by every
   endpoint with a misleading ``HTTP 500 "Stream was not readable."`` that looks
   exactly like a broken server. Send the JWT as a BARE ``Authorization:
   <JWTToken>`` header - **no ``Bearer`` prefix, not ``X-API-Key``.**

2. **Success is ``Status == "Success"``.** NOT the HTTP status code (business
   failures come back ``HTTP 200``) and NOT the presence of ``ResultTable``
   (which is present-but-EMPTY on failure). Testing for ``ResultTable`` reads a
   failure as an empty-but-successful fetch - silent wrong data.

3. **There is no 401.** An invalid or expired token returns the same
   ``HTTP 500 "Stream was not readable."`` as any other relay fault, so expiry is
   not reliably detectable. Defence is twofold: proactive age-based re-login
   (primary) plus exactly ONE re-login-and-retry on that specific error
   (backstop). Slice-1 calls are reads, so the retry is safe.

4. **A malformed filter is SILENTLY IGNORED** - verified: ``{"DocNo":"not-an-array"}``
   returns the ENTIRE table with ``Status:"Success"``. A bad filter degrades to a
   full table scan indistinguishable from a successful delta. Hence
   ``validate_read_filter`` before send and ``assert_window`` after (AC-13-04a).

Company is DISCOVERED, never configured: login returns ``DatabaseName`` and
``CompanyName``. There is no company parameter anywhere - the server resolves it
from the ``AppId`` header, so **AppId IS the company selector** (D16).
"""
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional, Sequence

import httpx

from app.integrations.masking import mask_payload

from .envelopes import (
    LOGIN,
    STATUS_DICT,
    ResponseEnvelope,
    Unwrapped,
)
from .mapping import read_path
from .payloads import bound_payload, mark_truncated

logger = logging.getLogger(__name__)

# The relay's catch-all fault string. It is what an invalid/expired token
# produces, and ALSO what several unrelated faults produce - it is not a
# reliable expiry signal, only a "worth one re-login" signal.
STREAM_NOT_READABLE = "stream was not readable"

# Re-login this long after the token was issued, before it can go stale. There
# is no 401 to react to, so this proactive renewal is the PRIMARY defence.
DEFAULT_TOKEN_MAX_AGE_SECONDS = 20 * 60
DEFAULT_TIMEOUT_SECONDS = 30.0

# The vendor's date format for read filters. Three formats appear in RESPONSES
# (see the plan's hazard table); requests use this one.
FILTER_DATE_FORMAT = "%Y/%m/%d"

# Read filters take LIST values for their identifier keys. A scalar here is the
# silent-full-scan trap (rule 4).
_LIST_FILTER_KEYS = ("DocNo", "AccNo", "ItemCode", "DebtorCode", "CreditorCode")
_DATE_FILTER_KEYS = (
    "DateFrom", "DateTo",
    "CreatedTimeFrom", "CreatedTimeTo",
    "LastModifiedFrom", "LastModifiedTo",
)


class AutoCountError(Exception):
    """Base for every AutoCount failure. ``message`` is safe to show an operator
    (never a raw .NET stack trace)."""

    def __init__(self, message: str, *, detail: Optional[str] = None):
        super().__init__(message)
        self.message = message
        # Full technical detail for the log; NEVER surfaced to a user.
        self.detail = detail


class AutoCountAuthError(AutoCountError):
    """Login was rejected - bad UserID/Password, or a bad AppId."""


class AutoCountAppError(AutoCountError):
    """App-level failure: ``HTTP 200`` + ``{"Status":"Fail","Message":…}``.
    ``Message`` is the vendor's own business explanation - surface it verbatim."""


class AutoCountRelayError(AutoCountError):
    """Relay-level failure: ``HTTP 500`` + a .NET exception object
    (``ClassName``/``Message``/``StackTraceString``). The stack trace goes to the
    log only; the operator gets a mapped message."""

    def __init__(self, message: str, *, detail: Optional[str] = None, raw_message: str = ""):
        super().__init__(message, detail=detail)
        # The .NET exception's own Message - used to recognise the
        # "Stream was not readable." case that warrants a re-login retry.
        self.raw_message = raw_message


class AutoCountTransportError(AutoCountError):
    """The host could not be reached at all - DNS, refused, TLS, or timeout.
    Distinct from an auth rejection (AC-13-04)."""


class AutoCountFilterError(AutoCountError):
    """A read filter that AutoCount would silently ignore (AC-13-04a). Raised
    BEFORE the request leaves us - never let a full table scan masquerade as a
    delta."""


class AutoCountWindowError(AutoCountError):
    """The returned set is inconsistent with the requested window - evidence the
    filter was ignored server-side. Fails loudly (AC-13-04a)."""


@dataclass
class CallRecord:
    """ONE observed HTTP interaction, already MASKED and BOUNDED for storage
    (plan §11, AC-13-42/46).

        !!  ``request``/``response`` ARE SAFE TO PERSIST AS-IS.  !!

    They are built in ``_record_call`` by running the real headers and bodies
    through ``mask_payload`` and then ``bound_payload``. That ordering is not
    cosmetic: the vendor JWT **base64-decodes to the user's password** (BL-131),
    so an ``Authorization`` header reaching storage unmasked would leak the
    credential outright. Masking first also guarantees a truncation PREVIEW
    string can never carry a secret the mask would have caught.

    ``ok`` is the vendor's own notion of success, not the HTTP code: a business
    failure comes back ``HTTP 200`` with ``Status:"Fail"`` (rule 2 above), and a
    log that badges those green is a log nobody can diagnose from.
    """

    method: str
    path: str
    status_code: Optional[int]
    latency_ms: int
    ok: bool
    request: Dict[str, Any] = field(default_factory=dict)
    response: Any = None
    error_message: Optional[str] = None


# Bound the in-memory buffer. A slice-1 sync makes two calls; a pathological
# retry loop must not grow this without limit. Oldest are evicted (a deque with
# maxlen), because the most RECENT calls are the ones a diagnostician wants.
MAX_BUFFERED_CALLS = 100


@dataclass
class Session:
    """A held login. ``jwt_token`` is the credential actually sent; ``token``
    (the GUID) is captured only so it is never accidentally used."""

    jwt_token: str
    token: str
    database_name: str
    company_name: str
    issued_at: datetime

    def age_seconds(self, now: Optional[datetime] = None) -> float:
        return ((now or datetime.now(timezone.utc)) - self.issued_at).total_seconds()

    def is_stale(self, max_age_seconds: float, now: Optional[datetime] = None) -> bool:
        return self.age_seconds(now) >= max_age_seconds


def _safe(value: Any) -> str:
    """A string safe to log/surface - secrets masked, length-capped."""
    return str(mask_payload(value))[:2000]


def validate_read_filter(payload: Dict[str, Any]) -> None:
    """Reject a filter AutoCount would silently ignore (AC-13-04a).

    Verified live: ``{"DocNo":"not-an-array"}`` returns the ENTIRE table with
    ``Status:"Success"``. There is no server-side error to catch, so this is the
    ONLY line of defence against a full scan reading as a narrow fetch.
    """
    if not isinstance(payload, dict):
        raise AutoCountFilterError("Read filter must be an object.")

    for key in _LIST_FILTER_KEYS:
        if key in payload and not isinstance(payload[key], (list, tuple)):
            raise AutoCountFilterError(
                f"Read filter '{key}' must be a list (AutoCount silently ignores "
                f"a non-list and returns the entire table)."
            )

    for key in _DATE_FILTER_KEYS:
        value = payload.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or not value.strip():
            raise AutoCountFilterError(
                f"Read filter '{key}' must be a non-empty date string."
            )

    count = payload.get("RecordCount")
    if count is not None and (not isinstance(count, int) or isinstance(count, bool) or count <= 0):
        raise AutoCountFilterError("Read filter 'RecordCount' must be a positive integer.")


def parse_last_modified(value: Any) -> Optional[datetime]:
    """Parse a vendor ``LastModified`` into an aware-UTC datetime.

    Three formats occur in responses (plan hazard table). Returns None when the
    value is absent or unparseable - the CALLER decides whether that is fatal
    (``assert_window`` treats it as fatal, since an unverifiable record cannot be
    confirmed inside the requested window)."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    for fmt in ("%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:  # ISO-8601 fallback (e.g. "2024-09-15T16:37:34Z")
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def assert_window(
    records: Sequence[Dict[str, Any]],
    *,
    start: datetime,
    end: datetime,
    field_name: str = "LastModified",
    path: Optional[str] = None,
) -> None:
    """Assert every record falls inside the requested window (AC-13-04a).

    This is the post-hoc half of the silent-ignored-filter defence: if the server
    ignored our ``LastModifiedFrom``/``To`` we get the whole table back with
    ``Status:"Success"``, and the ONLY evidence is records outside the window.
    Fail loudly rather than advance a watermark over data we never asked for.

    ``start``/``end`` are aware-UTC. **Both bounds are widened to whole DAYS**
    because the vendor filter is date-only (``FILTER_DATE_FORMAT``): asking for
    ``LastModifiedTo=2026/07/21`` legitimately returns a record stamped
    ``2026/07/21 16:37:34``. Comparing against the caller's exact instant would
    reject correct data - a false alarm on the very first real sync. The
    comparison must model what the SERVER was actually asked, not what the caller
    had in mind.

    ``path`` overrides ``field_name`` for entities that do not carry the stamp at
    the top level: a MASTER record nests its real DB row under ``Data[0]``, so
    the stamp lives at ``Data.0.LastModified``. Reading the top level there finds
    nothing and would raise "no parseable LastModified" on EVERY row - turning a
    perfectly good master fetch into a hard failure.
    """
    lookup = path or field_name
    start = start.astimezone(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end = end.astimezone(timezone.utc).replace(
        hour=23, minute=59, second=59, microsecond=999999
    )
    for record in records:
        raw = read_path(record, lookup)
        stamp = parse_last_modified(raw)
        if stamp is None:
            raise AutoCountWindowError(
                f"A returned record has no parseable '{lookup}' "
                f"({_safe(raw)}) - the requested window cannot be verified."
            )
        if stamp < start or stamp > end:
            raise AutoCountWindowError(
                f"AutoCount returned a record modified {stamp.isoformat()}, outside "
                f"the requested window {start.isoformat()}..{end.isoformat()} - the "
                f"filter was ignored and this is a full table scan, not a delta."
            )


class AutoCountClient:
    """One client per (connection, company). Holds a session; re-logs in on age
    or on the one ambiguous relay error that means "probably expired".

    ``transport`` is the httpx client seam - tests inject a mock; nothing here
    ever touches a live instance under test.
    """

    def __init__(
        self,
        *,
        base_url: str,
        app_id: str,
        user_id: str,
        password: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        token_max_age_seconds: float = DEFAULT_TOKEN_MAX_AGE_SECONDS,
        verify_tls: bool = True,
        transport: Optional[httpx.Client] = None,
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.app_id = app_id
        self._user_id = user_id
        self._password = password
        self.timeout_seconds = timeout_seconds
        self.token_max_age_seconds = token_max_age_seconds
        # Customer endpoints may be plain HTTP or self-signed (plan §11) - the
        # policy is EXPLICIT per connection, never silently downgraded.
        self.verify_tls = verify_tls
        self._transport = transport
        self.session: Optional[Session] = None
        # Observability buffer (plan §11). The client has no DB session and no
        # tenant, so it cannot WRITE an activity row itself - it records what
        # happened and the caller drains it at a transaction boundary
        # (``activity.record_client_calls``). That split is deliberate:
        # ``ActivityLogService.record`` COMMITS the session it is given, so
        # logging from inside a fetch would commit the caller's uncommitted work.
        self._calls: Deque[CallRecord] = deque(maxlen=MAX_BUFFERED_CALLS)

    # ── transport ──────────────────────────────────────────────────────────

    @property
    def _client(self) -> httpx.Client:
        if self._transport is None:
            self._transport = httpx.Client(
                timeout=self.timeout_seconds, verify=self.verify_tls
            )
        return self._transport

    def close(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def __enter__(self) -> "AutoCountClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ── observability buffer ───────────────────────────────────────────────

    def drain_calls(self) -> List[CallRecord]:
        """Take and clear the buffered call records.

        Draining (rather than reading) means a caller that logs twice cannot
        write the same interaction twice - the log's own idempotency.
        """
        drained = list(self._calls)
        self._calls.clear()
        return drained

    def _record_call(
        self,
        path: str,
        headers: Dict[str, str],
        json_body: Any,
        response: Optional[httpx.Response],
        started: float,
        *,
        error: Optional[str] = None,
        envelope: ResponseEnvelope = STATUS_DICT,
    ) -> None:
        """Buffer ONE masked, bounded record of a call. Never raises.

        Called on BOTH the success and the transport-failure path - a failed
        call is precisely the one a diagnostician needs, and it used to be the
        one that logged nothing at all.
        """
        try:
            latency_ms = int((time.monotonic() - started) * 1000)
            status_code = response.status_code if response is not None else None

            body: Any = None
            if response is not None:
                try:
                    body = response.json()
                except ValueError:
                    body = response.text

            ok = status_code is not None and 200 <= status_code < 300
            if ok:
                # Success is the ENVELOPE's rule, not the HTTP code - a business
                # failure arrives as HTTP 200 (rule 2).
                #
                #   !!  THE SAME ``verdict`` DECIDES WHETHER ``_unwrap`` RAISES.  !!
                #
                # These were two separate rules once, and they disagreed on one
                # reachable input (a 200 body with no ``Status`` key - the
                # vendor's own error envelope, which carries only ``Message``):
                # the call raised and the log badged the leg GREEN. The run
                # failed, the operator opened the exact leg the failure pointed
                # at, and saw no problem. Fixed in 6d3e21c by making the two
                # mirror each other; kept fixed by there now being only ONE rule,
                # owned by the envelope. Do not reintroduce a success check here.
                verdict = envelope.verdict(body)
                if not verdict.ok:
                    ok = False
                    error = error or verdict.message

            # MASK first, BOUND second - so nothing a preview keeps can be a
            # secret, and the Authorization header (a JWT that decodes to the
            # password, BL-131) is redacted before it is ever stored.
            request_payload, request_truncated = bound_payload(
                {
                    "method": "POST",
                    "url": f"{self.base_url}{path}",
                    "headers": mask_payload(dict(headers or {})),
                    "body": mask_payload(json_body),
                }
            )
            response_body, response_truncated = bound_payload(mask_payload(body))

            self._calls.append(
                CallRecord(
                    method="POST",
                    path=path,
                    status_code=status_code,
                    latency_ms=latency_ms,
                    ok=ok,
                    request=mark_truncated(
                        request_payload
                        if isinstance(request_payload, dict)
                        else {"body": request_payload},
                        request_truncated,
                    ),
                    response=mark_truncated(
                        {"statusCode": status_code, "body": response_body},
                        response_truncated,
                    ),
                    error_message=(str(mask_payload(error))[:1000] if error else None),
                )
            )
        except Exception:  # noqa: BLE001 - observability NEVER breaks a call
            logger.exception("failed to buffer an AutoCount call record for %s", path)

    def _post(
        self,
        path: str,
        *,
        headers: Dict[str, str],
        json_body: Any,
        envelope: ResponseEnvelope = STATUS_DICT,
    ) -> httpx.Response:
        url = f"{self.base_url}{path}"
        started = time.monotonic()
        try:
            response = self._client.post(url, headers=headers, json=json_body)
        except httpx.TimeoutException as exc:
            self._record_call(
                path,
                headers,
                json_body,
                None,
                started,
                error=f"timeout: {exc}",
                envelope=envelope,
            )
            raise AutoCountTransportError(
                f"AutoCount at {self.base_url} did not respond within "
                f"{self.timeout_seconds:g}s.",
                detail=str(exc),
            ) from exc
        except httpx.HTTPError as exc:
            self._record_call(
                path,
                headers,
                json_body,
                None,
                started,
                error=f"{type(exc).__name__}: {exc}",
                envelope=envelope,
            )
            raise AutoCountTransportError(
                f"Could not reach AutoCount at {self.base_url} ({type(exc).__name__}). "
                f"Check the base URL, that the host is running, and that our egress "
                f"IP is whitelisted.",
                detail=str(exc),
            ) from exc
        self._record_call(path, headers, json_body, response, started, envelope=envelope)
        return response

    # ── envelope handling ──────────────────────────────────────────────────

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError as exc:
            raise AutoCountRelayError(
                "AutoCount returned a response that was not JSON.",
                # Through ``_safe`` like every other detail in this file: a relay
                # fault can echo the REQUEST back, and the request to
                # ``/api/Server/Login`` is ``{UserID, Password}``.
                detail=_safe(f"HTTP {response.status_code}: {response.text[:1000]}"),
            ) from exc

    @classmethod
    def _raise_relay(cls, response: httpx.Response) -> None:
        """Relay-level failure: HTTP 500 + a .NET exception object.

        The .NET ``StackTraceString`` NEVER reaches an operator (AC-13-04) - it
        goes to ``detail`` for the log only.

            !!  ``detail`` IS INTENDED TO BE LOGGED, SO IT IS MASKED.  !!

        A .NET relay fault routinely echoes the REQUEST inside its exception
        text, and the request to ``/api/Server/Login`` is literally
        ``{"UserID": ..., "Password": ...}`` under an ``AppId`` header. So every
        path out of here goes through ``_safe`` (``mask_payload`` + length cap),
        exactly like the other seven ``detail=`` sites in this file.

        Where the body PARSES, it is masked STRUCTURALLY first - that redacts a
        ``Password``/``AppId`` key anywhere in the .NET object graph, which
        masking the composed string could not do. Residual limitation, stated
        rather than hidden: a credential embedded in free-form trace TEXT
        (``"...Login failed for AppId=xyz..."``) is not key-addressable and
        survives; the structural pass is the defence that scales.
        """
        raw_message = ""
        detail = _safe(f"HTTP {response.status_code}: {response.text[:2000]}")
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            # Mask the object graph FIRST, then compose out of the masked copy -
            # so a ``Password``/``AppId`` key nested anywhere in the .NET
            # exception is already redacted by the time it reaches a string, in
            # the OPERATOR-facing ``friendly``/``raw_message`` as well as in
            # ``detail``.
            masked = mask_payload(body)
            raw_message = str(masked.get("Message") or "")
            class_name = str(masked.get("ClassName") or "")
            detail = _safe(
                f"HTTP {response.status_code} {class_name}: {raw_message}\n"
                f"{str(masked.get('StackTraceString') or '')[:2000]}"
            )
        friendly = (
            f"AutoCount returned an internal error (HTTP {response.status_code})"
            + (f": {raw_message}" if raw_message else ".")
        )
        raise AutoCountRelayError(friendly, detail=detail, raw_message=raw_message)

    @classmethod
    def _unwrap(
        cls, response: httpx.Response, envelope: ResponseEnvelope = STATUS_DICT
    ) -> Any:
        """HTTP response → the successful body, or the right exception.

        Success is the ENVELOPE's ``verdict`` - NEVER the HTTP code, NEVER the
        presence of ``ResultTable`` (present-but-empty on failure). That same
        verdict badges the call in the activity log (see ``_record_call``), so
        the two can no longer disagree.
        """
        if response.status_code >= 500:
            cls._raise_relay(response)

        body = cls._json(response)
        verdict = envelope.verdict(body)
        if not verdict.ok:
            raise AutoCountAppError(
                verdict.message
                or "AutoCount rejected the request without giving a reason.",
                detail=_safe(body),
            )
        return body

    # ── auth ───────────────────────────────────────────────────────────────

    def login(self) -> Session:
        """``POST /api/Server/Login`` - the ONE auth step (there is no
        ``/api/Auth/Login`` and no AppSecret).

        The response is a BARE JSON ARRAY; the session lives at ``[0]``.
        """
        response = self._post(
            "/api/Server/Login",
            headers={"AppId": self.app_id, "Content-Type": "application/json"},
            # Password is in the body - never log this dict unmasked.
            json_body={"UserID": self._user_id, "Password": self._password},
            # Login has its OWN shape, so it has its own envelope: under the GRN
            # rule a SUCCESSFUL login (a bare array, no ``Status``) would badge
            # red in the log, and under no rule at all a FAILED one (a dict
            # carrying only ``Message``) badged green.
            envelope=LOGIN,
        )

        if response.status_code >= 500:
            # A relay fault at login is indistinguishable from a bad AppId in
            # shape, but the AppId is the thing the operator can actually fix.
            self._raise_relay(response)

        body = self._json(response)
        # A bare ARRAY is the success shape. A dict here is an error envelope.
        if isinstance(body, dict):
            message = str(body.get("Message") or "").strip()
            raise AutoCountAuthError(
                message or "AutoCount rejected the sign-in.", detail=_safe(body)
            )
        if not isinstance(body, list) or not body or not isinstance(body[0], dict):
            raise AutoCountAuthError(
                "AutoCount's sign-in response was not the expected array.",
                detail=_safe(body),
            )

        entry = body[0]
        jwt_token = str(entry.get("JWTToken") or "").strip()
        if not jwt_token:
            # Guard the exact trap: a response carrying only the GUID would
            # otherwise sail through and then 500 on every subsequent call.
            raise AutoCountAuthError(
                "AutoCount's sign-in response carried no JWTToken. The 'Token' GUID "
                "is NOT usable as a credential - every endpoint rejects it.",
                detail=_safe({k: v for k, v in entry.items() if k != "JWTToken"}),
            )

        self.session = Session(
            jwt_token=jwt_token,
            token=str(entry.get("Token") or ""),
            # Company is DISCOVERED here, never configured (D16).
            database_name=str(entry.get("DatabaseName") or ""),
            company_name=str(entry.get("CompanyName") or ""),
            issued_at=datetime.now(timezone.utc),
        )
        return self.session

    def ensure_session(self) -> Session:
        """Public form of ``_ensure_session``. A WRITE calls this first so that a
        sign-in failure is known to have happened BEFORE anything was sent - the
        difference between "refused, safe to retry" and "outcome unknown"."""
        return self._ensure_session()

    def _ensure_session(self) -> Session:
        """Return a fresh-enough session, re-logging in proactively on age.

        There is no 401 to react to, so age is the primary expiry defence.
        """
        if self.session is None:
            return self.login()
        if self.session.is_stale(self.token_max_age_seconds):
            logger.debug(
                "AutoCount token exceeded max age (%.0fs) - re-logging in.",
                self.token_max_age_seconds,
            )
            return self.login()
        return self.session

    def auth_headers(self) -> Dict[str, str]:
        """The credential header for every non-login call.

        BARE ``Authorization: <JWTToken>``. No ``Bearer`` prefix. Not
        ``X-API-Key``. The ``Token`` GUID is never sent.
        """
        session = self._ensure_session()
        return {
            "AppId": self.app_id,
            "Authorization": session.jwt_token,
            "Content-Type": "application/json",
        }

    # ── calls ──────────────────────────────────────────────────────────────

    def call(
        self,
        path: str,
        payload: Dict[str, Any],
        *,
        envelope: ResponseEnvelope = STATUS_DICT,
        retry_on_expiry: bool = True,
    ) -> Any:
        """One authenticated POST, with EXACTLY ONE re-login-and-retry on the
        ambiguous ``"Stream was not readable."`` relay error.

        ``retry_on_expiry=False`` for WRITES: the retry is only safe because a
        read is idempotent. A write that hit that error may still have committed
        (plan 13 §4 - no vendor idempotency), so it must surface as an ambiguous
        failure and be READ BACK, never resent blind (AC-13-32).

        The retry counter is PER CALL (a local), never shared state - a session
        making many calls must not exhaust one global retry budget, and one bad
        call must never loop.
        """
        attempted_relogin = False
        while True:
            response = self._post(
                path,
                headers=self.auth_headers(),
                json_body=payload,
                envelope=envelope,
            )
            try:
                return self._unwrap(response, envelope)
            except AutoCountRelayError as exc:
                is_probably_expired = STREAM_NOT_READABLE in exc.raw_message.lower()
                if not is_probably_expired or attempted_relogin or not retry_on_expiry:
                    raise
                # This error is what an invalid/expired token produces (there is
                # no 401). One re-login + retry; reads are idempotent so it is
                # safe. If it fails again the error propagates untouched.
                logger.info(
                    "AutoCount returned the ambiguous relay error on %s - "
                    "re-logging in and retrying once.",
                    path,
                )
                attempted_relogin = True
                self.session = None
                self.login()

    def read(
        self,
        entity: str,
        payload: Dict[str, Any],
        *,
        window: Optional["tuple[datetime, datetime]"] = None,
        envelope: ResponseEnvelope = STATUS_DICT,
        last_modified_path: str = "LastModified",
    ) -> Unwrapped:
        """``POST /api/{Entity}/Get{Entity}`` - the uniform read.

        Validates the filter BEFORE sending (a malformed one is silently ignored
        and returns the whole table) and, when a window is given, asserts every
        returned record falls inside it. Both halves of AC-13-04a.

            !!  ONE SIGNATURE, N ENVELOPES (AC-14-03 / D1).  !!

        The vendor returns two different OUTER shapes - GRN a dict carrying
        ``Status``, masters a bare ARRAY whose rows carry their own - and neither
        is derivable from the other. The strategy is chosen per entity from
        ``ac_entity_config.envelope`` and passed in; there is deliberately NO
        branch here. Adding a third envelope is a class plus a registry line:
        this signature and its callers do not change.
        """
        validate_read_filter(payload)
        body = self.call(f"/api/{entity}/Get{entity}", payload, envelope=envelope)

        try:
            unwrapped = envelope.unwrap(body)
        except ValueError as exc:
            raise AutoCountAppError(str(exc), detail=_safe(body)) from exc

        if window is not None:
            assert_window(
                unwrapped.records,
                start=window[0],
                end=window[1],
                path=last_modified_path,
            )
        return unwrapped


# ── writes (plan 19) ──────────────────────────────────────────────────────────


def write_first_record(client: AutoCountClient, path: str, payload: Any) -> Dict[str, Any]:
    """ONE write POST, NO retry of any kind, returning ``ResultTable[0]``.

    Writes are synchronous and return the persisted document (plan 13 §4). A
    success envelope without a document is raised as a RELAY-class (ambiguous)
    error: the write may well have landed, so the caller must read back.
    """
    body = client.call(path, payload, retry_on_expiry=False)
    records = body.get("ResultTable") if isinstance(body, dict) else None
    if not isinstance(records, list) or not records or not isinstance(records[0], dict):
        raise AutoCountRelayError(
            "AutoCount reported success but returned no document.",
            detail=_safe(body),
        )
    return records[0]


def create_sales_order(client: AutoCountClient, record: Dict[str, Any]) -> Dict[str, Any]:
    """``POST /api/SalesOrder`` - the body is an ARRAY of documents (vendor
    collection); we always send exactly one."""
    return write_first_record(client, "/api/SalesOrder", [record])


def cancel_sales_order(client: AutoCountClient, doc_no: str) -> Dict[str, Any]:
    """``POST /api/SalesOrder/CancelSalesOrder`` ``{"DocNo":[..], "Cancelled":true}``.

    ``DocNo`` MUST be a list - the same silent-ignore trap as the read filter.
    """
    return write_first_record(
        client,
        "/api/SalesOrder/CancelSalesOrder",
        {"DocNo": [doc_no], "Cancelled": True},
    )


def build_read_filter(
    *,
    record_count: int,
    last_modified_from: Optional[datetime] = None,
    last_modified_to: Optional[datetime] = None,
    doc_numbers: Optional[Sequence[str]] = None,
    identifier_key: str = "DocNo",
) -> Dict[str, Any]:
    """Build a well-formed read filter (the shape ``validate_read_filter`` accepts).

    Callers should prefer this over hand-building a dict - the identifier keys
    MUST be lists, and that is precisely the mistake AutoCount does not report.

    ``identifier_key`` is the entity's natural identifier: ``DocNo`` for
    documents, ``AccNo`` for masters. An empty list is a no-op filter (verified
    live for ``DocNo`` in slice 1); it is sent rather than omitted so the shape
    matches what the wrapper expects per entity.

    ``last_modified_from=None`` sends **no lower bound at all** - that is the
    unbounded initial master load (AC-14-25), not an oversight. A master list is
    a standing set whose purpose is to mirror current state, so any lookback
    window imports a fraction of it and reports success.
    """
    payload: Dict[str, Any] = {
        identifier_key: list(doc_numbers or []),
        "RecordCount": record_count,
    }
    if last_modified_from is not None:
        payload["LastModifiedFrom"] = last_modified_from.strftime(FILTER_DATE_FORMAT)
    if last_modified_to is not None:
        payload["LastModifiedTo"] = last_modified_to.strftime(FILTER_DATE_FORMAT)
    validate_read_filter(payload)
    return payload
