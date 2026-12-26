"""Provider contract + registry (plan 09 §4).

A provider declares its identity, a config schema (drives the frontend wizard)
and the runtime operations: `test` (no target = connection check; with target =
the provider's targeted test, e.g. send a real email) and - for email-type
providers - `send` (used by the outbox dispatcher).
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, List, Optional, Protocol


class FieldProblem(str):
    """Why a config may not be saved, plus the config key it is about, so the
    form can say it beside that field. A plain string to every other reader."""

    field: str

    def __new__(cls, field: str, message: str) -> "FieldProblem":
        problem = super().__new__(cls, message)
        problem.field = field
        return problem


@dataclass
class TestResult:
    ok: bool
    message: str


@dataclass
class CheckoutResult:
    """A hosted-checkout session (AC-07-27). ``redirect_url`` = where to send the
    buyer; ``external_payment_id`` = the gateway's id for the intent/bill, stored
    on the payment row for later reconciliation."""

    redirect_url: str
    external_payment_id: str


@dataclass
class WebhookEvent:
    """A verified, parsed inbound webhook (AC-07-29..32/36). The gateway adapter
    is the ONLY place ``amount``/``fee`` cross the integer-cents ↔ Decimal
    boundary - these are already exact ``Decimal`` (major units)."""

    event_id: str  # provider event id (idempotency key)
    event_type: str  # normalised: payment.succeeded | payment.failed | refund | dispute
    external_payment_id: Optional[str]  # gateway charge/bill id
    external_ref: Optional[str]  # OUR payment row id (passed at checkout)
    amount: Optional["Decimal"] = None  # noqa: F821 (Decimal - imported lazily)
    gateway_fee: Optional["Decimal"] = None  # noqa: F821
    raw: Optional[Dict[str, Any]] = None


@dataclass
class RefundResult:
    external_refund_id: str
    gateway_fee: Optional["Decimal"] = None  # noqa: F821


class IntegrationProvider(Protocol):
    """What an integration provider implements (core or App Store module)."""

    provider: str  # registry key, e.g. "smtp"
    type: str  # email | storage | llm | erp
    title: str
    description: str
    icon: Optional[str]  # frontend lucide key
    test_label: str  # CTA for the optional targeted test
    # None = connection check only; else {"label", "placeholder"}.
    test_target: Optional[Dict[str, str]]
    # True = this provider's `test` needs the caller's session and tenant, and
    # IntegrationService passes them as `db=` / `tenant_id=` keywords. Absent or
    # False (the default for every provider) = the three-argument call below.
    # Only a test that must READ the tenant's own rows should opt in.
    test_needs_context: bool

    # Optional (absent = off): ``platform_only = True`` marks something of ours
    # (our own app at a vendor). Only the platform tenant is offered it, plus a
    # tenant for which ``also_offered_to(db, tenant_id)`` is true.
    # ``copy_values()`` returns [{"label", "value"}] to copy into the vendor's
    # console, shown on the connection's page.
    # ``check_change(db, before, after)`` returns why a new config may not be
    # saved (409), ``check_disconnect(config)`` why the connection may not go.
    # ``validate_config(config)`` returns why a config may not be saved (422).
    # The save checks return a ``FieldProblem`` whenever one field is wrong.
    # ``validate_credentials(config, credentials)`` returns why the secrets
    # may not be saved (422). It sees what WILL be stored at every save; a connection of such a
    # provider also says which secrets are saved (``savedSecrets``, names only).

    def fields(self) -> List[Dict[str, Any]]:
        """Config schema rows (key/label/type/required/secret/…) for the
        wizard. Every row is a plain dict (no typed schema class - the
        wire IS the contract); the keys the frontend form understands:

        * ``key``/``label``/``type`` (``text``/``textarea``/``password``/``select``/…)/
          ``required``/``secret``/``placeholder``/``default`` - the base
          shape every field carries.
        * ``options`` - ``[{"value", "label"}, ...]`` for a ``select`` field.
        * ``defaultsFrom`` - ``{"field": <key>, "values": {<that field's
          value>: <this field's default>}}`` (sql_provider.py's per-dialect
          port). A DEPENDENT default, not conditional visibility - the
          field still always renders.
        * ``showWhen`` (sprint-5/08, D11) - ``{"field": <key>, "values":
          [<value>, ...]}``. Conditional VISIBILITY: the form hides this
          field (and drops it from the required set AND the submitted
          config) unless the named sibling field's current value is one of
          ``values``. Absent = always shown (every pre-existing provider's
          behaviour is unchanged). See ``modules/autocount/provider.py``'s
          ``auth`` select for the reference usage (the three vendor
          credential fields carry ``showWhen: {"field": "auth", "values":
          ["basic"]}`` so the open/no-auth mode never asks for them).
        """
        ...

    def test(
        self, config: Dict[str, Any], credentials: Dict[str, Any], target: Optional[str] = None
    ) -> TestResult:
        """Verify the connection; optionally run the targeted test."""
        ...


@dataclass
class ModelOption:
    """One selectable chat model (AC-BI-05). ``created`` (epoch seconds, when the
    provider reports it) drives newest-first ordering in the picker."""

    id: str
    label: str
    created: Optional[int] = None


@dataclass
class LLMResult:
    """One completion (AC-BI-01).

    ``text`` XOR ``structured`` - a call made WITHOUT an ``output_schema``
    returns prose in ``text``; a call made WITH one returns the parsed object in
    ``structured`` (and leaves ``text`` None). ``usage`` is NORMALIZED across
    vendors (``tokens_in``/``tokens_out``) so cost tracking never branches on
    provider.
    """

    text: Optional[str] = None
    structured: Optional[Dict[str, Any]] = None
    tokens_in: int = 0
    tokens_out: int = 0
    model: str = ""
    # Provider's own stop reason, kept verbatim for traces (not branched on).
    finish_reason: Optional[str] = None

    def __post_init__(self) -> None:
        if (self.text is None) == (self.structured is None):
            raise ValueError("LLMResult carries exactly one of text | structured.")


@dataclass
class ImageResult:
    """One generated picture. The bytes are the vendor's: the caller checks type and size before use."""

    data: bytes
    tokens_in: int = 0
    image_tokens: int = 0
    other_tokens: int = 0


class LLMError(Exception):
    """An LLM provider call failed (bad key, retired model, transport, unparsable
    structured output). Callers map this to a clean message - never a raw vendor
    traceback and never the API key (AC-BI-04)."""


class PaymentError(Exception):
    """A gateway API call failed (create_checkout / refund). The caller maps this
    to a clean HTTP error and leaves local state untouched (atomicity)."""


class PaymentProvider(IntegrationProvider, Protocol):
    """An ``IntegrationProvider`` of ``type == 'payment'`` (Stripe, Billplz).

    The adapter owns the integer-cents ↔ Decimal conversion at its boundary
    (AC-07-51) - every amount that crosses into the rest of the system is an
    exact ``Decimal`` in major units.
    """

    def create_checkout(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        *,
        amount: Decimal,
        currency: str,
        external_ref: str,
        description: str,
        success_url: str,
        cancel_url: str,
    ) -> CheckoutResult:
        """Open a hosted-checkout session; return the buyer redirect + the
        gateway's payment id. ``external_ref`` is OUR Pending payment row id -
        the gateway echoes it back on the webhook so we can reconcile."""
        ...

    def verify_webhook(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        *,
        body: bytes,
        headers: Dict[str, str],
        tolerance_seconds: int,
    ) -> WebhookEvent:
        """Verify the signature + timestamp tolerance, then parse to a
        normalised ``WebhookEvent``. Raises ``PaymentError`` on an invalid
        signature or a stale event (anti-replay, AC-07-29)."""
        ...

    def refund(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        *,
        external_payment_id: str,
        amount: Decimal,
        currency: str,
    ) -> RefundResult:
        """Issue a gateway refund against a prior charge (AC-07-37)."""
        ...


class LLMProvider(IntegrationProvider, Protocol):
    """An ``IntegrationProvider`` of ``type == 'llm'`` (anthropic/openai/gemini).

    The adapter owns EVERY provider-specific detail of structured output
    (Anthropic tool-use · OpenAI ``json_schema`` response format · Gemini
    ``responseSchema``) - no caller ever branches on provider (AC-BI-01).
    """

    def complete(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        *,
        model: str,
        system: str,
        messages: List[Dict[str, str]],
        output_schema: Optional[Dict[str, Any]] = None,
        temperature: float = 0,
    ) -> LLMResult:
        """One completion. ``messages`` = ``[{"role": "user"|"assistant",
        "content": str}, …]``. With ``output_schema`` (a JSON Schema object) the
        adapter forces the vendor's structured-output mode and returns the parsed
        object in ``LLMResult.structured``. Raises ``LLMError`` on any failure -
        including a model id the provider has retired, which must fail LOUDLY
        rather than silently substituting another model (AC-BI-05)."""
        ...

    def models(self, config: Dict[str, Any], credentials: Dict[str, Any]) -> List[ModelOption]:
        """The provider's live chat-capable model list, newest first. Raises
        ``LLMError`` when the catalog can't be fetched - the caller falls back to
        the curated static list so the picker still renders (AC-BI-05)."""
        ...


_REGISTRY: Dict[str, IntegrationProvider] = {}


def register_provider(provider: IntegrationProvider) -> None:
    _REGISTRY[provider.provider] = provider


def get_provider(key: str) -> Optional[IntegrationProvider]:
    return _REGISTRY.get(key)


def all_providers() -> List[IntegrationProvider]:
    return list(_REGISTRY.values())
