"""Hub Connector wire shapes (camelCase; datetime-bearing models inherit ApiModel)."""
from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, Any, Dict, List, Literal, Optional, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, model_validator

from app.schemas.base import ApiModel


class Option(BaseModel):
    code: str
    name: str


class OptionList(BaseModel):
    data: List[Option]


class HubItem(ApiModel):
    id: str
    name: str
    code: str
    callbackUrl: Optional[str] = None
    exposePrice: bool
    active: bool
    sendEvents: bool = False
    sendWins: bool = False
    customerCount: int = 0
    lastSuccessAt: Optional[datetime] = None
    createdAt: Optional[datetime] = None
    updatedAt: Optional[datetime] = None


class HubPage(BaseModel):
    data: List[HubItem]
    total: int


class HubCreate(BaseModel):
    name: str = Field(max_length=200)
    code: str = Field(max_length=64)
    callbackUrl: Optional[str] = Field(default=None, max_length=2000)
    exposePrice: bool = False


class HubCreated(BaseModel):
    hub: HubItem
    signingSecret: str


class HubUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=200)
    callbackUrl: Optional[str] = Field(default=None, max_length=2000)
    exposePrice: Optional[bool] = None
    active: Optional[bool] = None
    sendEvents: Optional[bool] = None
    sendWins: Optional[bool] = None


class SecretOut(BaseModel):
    signingSecret: str


class QueuedOut(BaseModel):
    queued: int


class HubCustomerItem(ApiModel):
    id: str
    hubId: str
    customerCode: str
    customerName: str
    locationCodes: List[str]
    brandCodes: List[str]
    locations: List[Option]
    brands: List[Option]
    active: bool
    updatedAt: Optional[datetime] = None


class HubCustomerPage(BaseModel):
    data: List[HubCustomerItem]
    total: int


class HubCustomerCreate(BaseModel):
    customerCode: str = Field(max_length=64)
    customerName: str = Field(max_length=300)
    locationCodes: List[str] = Field(default_factory=list, max_length=500)
    brandCodes: List[str] = Field(default_factory=list, max_length=500)


class HubCustomerUpdate(BaseModel):
    customerName: Optional[str] = Field(default=None, max_length=300)
    locationCodes: Optional[List[str]] = Field(default=None, max_length=500)
    brandCodes: Optional[List[str]] = Field(default=None, max_length=500)
    active: Optional[bool] = None


class PreviewOut(BaseModel):
    items: List[Dict[str, Any]]


class DeliveryItem(ApiModel):
    id: str
    event: str
    customerCode: Optional[str] = None
    customerName: Optional[str] = None
    eventCode: Optional[str] = None
    itemCount: int = 0
    status: str
    attempt: int
    lastCode: Optional[int] = None
    lastError: Optional[str] = None
    createdAt: Optional[datetime] = None
    lastAttemptAt: Optional[datetime] = None


class DeliveryPage(BaseModel):
    data: List[DeliveryItem]
    total: int


class KeyItem(ApiModel):
    id: str
    name: str
    masked: str
    createdAt: Optional[datetime] = None
    lastUsedAt: Optional[datetime] = None
    revokedAt: Optional[datetime] = None


class KeyCreated(KeyItem):
    key: str


class KeyList(BaseModel):
    data: List[KeyItem]


class KeyCreate(BaseModel):
    name: str = Field(default="", max_length=200)


# ── hub read API ────────────────────────────────────────────────────────────

class HubProductPage(BaseModel):
    """Served with ``response_model_exclude_unset``: the four ``updated_since``
    fields are only SET (and so only on the wire) when the caller sent
    ``updated_since`` - without it the body is byte-identical to v1."""

    data: List[Dict[str, Any]]
    total: int
    limit: int
    offset: int
    removed: Optional[List[str]] = None
    as_of: Optional[str] = None
    full_resync_required: Optional[bool] = None
    next_updated_since: Optional[str] = None


class SyncStateOut(ApiModel):
    configured: bool
    lastRunAt: Optional[datetime] = None
    lastSuccessAt: Optional[datetime] = None
    lastError: Optional[str] = None
    products: int = 0
    queued: int = 0
    lastFullAt: Optional[datetime] = None
    running: bool = False
    intervalMinutes: int = 10


class SyncSettingsIn(BaseModel):
    # Strict: true / "5" / 5.0 are refused (422), never coerced.
    intervalMinutes: StrictInt


class HistoryItem(ApiModel):
    model_config = {"populate_by_name": True}

    id: str
    at: Optional[datetime] = None
    who: Optional[str] = None
    onBehalfOf: Optional[str] = None
    action: str
    from_: Optional[str] = Field(default=None, alias="from")
    to: Optional[str] = None


class HistoryList(BaseModel):
    data: List[HistoryItem]


class ScheduledTask(ApiModel):
    key: str
    name: str
    schedule: str
    lastRunAt: Optional[datetime] = None
    lastError: Optional[str] = None


class ScheduledTaskList(BaseModel):
    data: List[ScheduledTask]


# ── Events E2 (connector v1) ─────────────────────────────────────────────────
# snake_case plain models matching the connector contract: "v": 1 on every
# payload, codes not ids, money a string with 2 places, qty a string with 4,
# times ISO 8601 with an offset. ``extra="ignore"`` inbound: whatever a sender
# adds beyond these fields (a bidder name on a standing row) is dropped here
# and never stored.
EVENTS_VERSION = 1
MAX_WINS_PER_PUSH = 200


def _code(value: str) -> str:
    value = (value or "").strip()
    if not value or len(value) > 64:
        raise ValueError("must be 1-64 characters")
    return value


def _decimal_places(places: int):
    quantum = Decimal(1).scaleb(-places)

    def check(value: str) -> str:
        text = str(value).strip()
        try:
            d = Decimal(text)
        except (InvalidOperation, ValueError):
            raise ValueError(f"must be a decimal string with {places} places")
        if not d.is_finite() or d < 0 or d >= Decimal(10) ** 15:
            raise ValueError(f"must be a decimal string with {places} places")
        q = d.quantize(quantum, rounding=ROUND_HALF_UP)
        if q != d:
            raise ValueError(f"must have at most {places} decimal places")
        return format(q, "f")

    return check


def _iso_with_offset(value: str) -> str:
    value = (value or "").strip()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("must be an ISO 8601 time with an offset")
    if parsed.tzinfo is None:
        raise ValueError("must be an ISO 8601 time with an offset")
    return value


EvCode = Annotated[str, AfterValidator(_code)]
Money = Annotated[str, AfterValidator(_decimal_places(2))]
Qty = Annotated[str, AfterValidator(_decimal_places(4))]
IsoTime = Annotated[str, AfterValidator(_iso_with_offset)]


class EventSignalData(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: EvCode
    code: EvCode


class EventSignal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    id: Annotated[str, Field(pattern=r"^evt_[0-9a-f]{32}$")]
    type: Literal["event.changed"]
    created_at: IsoTime
    data: EventSignalData


MODEL_READY_MAX_CODES = 200  # one /products?codes= call


class ModelReadySignalData(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: EvCode
    codes: Annotated[List[EvCode], Field(min_length=1, max_length=MODEL_READY_MAX_CODES)]


class ModelReadySignal(BaseModel):
    """The CRM finished a product's 3D model: re-read those products."""

    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    id: Annotated[str, Field(pattern=r"^evt_[0-9a-f]{32}$")]
    type: Literal["model.ready"]
    created_at: IsoTime
    data: ModelReadySignalData


CrmSignal = Annotated[Union[EventSignal, ModelReadySignal], Field(discriminator="type")]


class EventStandingItem(BaseModel):
    """Aggregates only - never a bidder."""

    model_config = ConfigDict(extra="ignore")

    product_code: EvCode
    bids: int = Field(ge=0)
    lowest_winning_bid: Optional[Money] = None
    highest_winning_bid: Optional[Money] = None
    units_with_winning_bid: Qty = "0.0000"


class EventStandingPush(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    as_of: IsoTime
    items: List[EventStandingItem] = Field(default_factory=list, max_length=2000)


class EventStandingOut(BaseModel):
    v: int = EVENTS_VERSION
    company: str
    code: str
    as_of: Optional[str] = None
    items: List[EventStandingItem]


class EventWinLine(BaseModel):
    """One won line, applied line by line: one bad line never fails the batch."""

    model_config = ConfigDict(extra="ignore")

    order_ref: EvCode
    product_code: EvCode
    qty: Qty
    price: Money
    winner_name: Annotated[str, Field(min_length=1, max_length=200)]
    # A walk-in at the till has no phone: null or absent is valid, a given one is 3 to 40 chars.
    winner_phone: Optional[Annotated[str, Field(min_length=3, max_length=40)]] = None
    status: Literal["won", "paid", "lapsed", "cancelled"]
    channel: Optional[Literal["counter", "online", "bidding"]] = None
    won_at: IsoTime
    paid_at: Optional[IsoTime] = None
    lapsed_at: Optional[IsoTime] = None

    @model_validator(mode="after")
    def _status_times(self) -> "EventWinLine":
        if self.status == "paid" and not self.paid_at:
            raise ValueError("paid_at is required when status is paid")
        if self.status == "lapsed" and not self.lapsed_at:
            raise ValueError("lapsed_at is required when status is lapsed")
        return self


class EventWinsPush(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    wins: List[Any] = Field(min_length=1, max_length=MAX_WINS_PER_PUSH)


class EventWinItem(ApiModel):
    """Staff list row: never the winner's name or phone."""

    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: str
    eventCode: str = Field(validation_alias="event_code")
    orderRef: str = Field(validation_alias="order_ref")
    productCode: str = Field(validation_alias="product_code")
    qty: str
    price: str
    status: str
    channel: Optional[str] = None
    sendStatus: str = Field(validation_alias="send_status")
    attempt: int = 0
    lastError: Optional[str] = Field(default=None, validation_alias="last_error")
    lastAttemptAt: Optional[datetime] = Field(default=None, validation_alias="last_attempt_at")
    sentAt: Optional[datetime] = Field(default=None, validation_alias="sent_at")
    createdAt: Optional[datetime] = Field(default=None, validation_alias="created_at")


class EventWinPage(BaseModel):
    data: List[EventWinItem]
    total: int


class EventWinIds(BaseModel):
    ids: List[str] = Field(min_length=1, max_length=500)


class EventWinSendOut(BaseModel):
    sent: int
    skipped: int
    failed: int


CRM_SIGNAL = TypeAdapter(CrmSignal)
