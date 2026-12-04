"""Wire shapes.

Two families:
  * admin (tenant UI) - camelCase ``ApiModel``s, house convention;
  * connector v1 (CRM / EcoHub) - snake_case plain ``BaseModel``s matching the
    contract exactly. Rules: every payload has ``"v": 1``; keys are company
    code + event code + product code, never ids of the other system; money is
    a string with 2 places, qty a string with 4 places, times ISO 8601 with an
    offset. ``extra="ignore"`` everywhere inbound: whatever a sender adds beyond
    the whitelisted fields (a bidder name on a standing row) is dropped here and
    never stored.
"""
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Annotated, List, Literal, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.schemas.base import ApiModel

CONTRACT_VERSION = 1
MAX_WINS_PER_CALL = 200  # R2 accepts 1..200 wins


def _code(value: str) -> str:
    value = (value or "").strip()
    if not value or len(value) > 64:
        raise ValueError("must be 1-64 characters")
    return value


def normalize_company(value: str) -> str:
    """Company codes compare case-insensitively; stored upper-case."""
    return _code(value).upper()


def _decimal_places(places: int):
    quantum = Decimal(1).scaleb(-places)

    def check(value: str) -> str:
        try:
            d = Decimal(str(value).strip())
        except (InvalidOperation, ValueError):
            raise ValueError(f"must be a decimal string with {places} places")
        if not d.is_finite() or d < 0:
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


Code = Annotated[str, AfterValidator(_code)]
Company = Annotated[str, AfterValidator(normalize_company)]
Money = Annotated[str, AfterValidator(_decimal_places(2))]
Qty = Annotated[str, AfterValidator(_decimal_places(4))]
IsoTime = Annotated[str, AfterValidator(_iso_with_offset)]


# ── admin (tenant UI) ─────────────────────────────────────────────────────────
class CompanyMapCreate(BaseModel):
    companyCode: Company
    ecohubUrl: str = ""


class CompanyMapUpdate(BaseModel):
    ecohubUrl: Optional[str] = None
    sendToEcohub: Optional[bool] = None
    sendWinsToCrm: Optional[bool] = None


class CompanyMapItem(ApiModel):
    id: str
    companyCode: str
    ecohubUrl: str
    sendToEcohub: bool
    sendWinsToCrm: bool
    problems: List[str] = []
    createdAt: Optional[datetime] = None
    updatedAt: Optional[datetime] = None


class CompanyMapCreated(ApiModel):
    """``ecohubSecret`` is shown ONCE - on create and on rotate."""

    item: CompanyMapItem
    ecohubSecret: str


class CompanyMapPage(ApiModel):
    data: List[CompanyMapItem]
    total: int
    page: int
    pageSize: int


class DeliveryItem(ApiModel):
    id: str
    mapId: str
    companyCode: str
    kind: str
    eventCode: str
    orderRef: Optional[str] = None
    status: str
    attempts: int
    lastError: Optional[str] = None
    lastAttemptAt: Optional[datetime] = None
    sentAt: Optional[datetime] = None
    createdAt: Optional[datetime] = None


class DeliveryPage(ApiModel):
    data: List[DeliveryItem]
    total: int
    page: int
    pageSize: int


class BulkIds(BaseModel):
    ids: List[str] = Field(min_length=1, max_length=500)


class BulkResult(ApiModel):
    done: int
    skipped: int
    failed: int = 0


# ── connector v1: S1 signal (CRM -> SS) ───────────────────────────────────────
class SignalData(BaseModel):
    model_config = ConfigDict(extra="ignore")

    company: Company
    code: Code


class Signal(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    id: Annotated[str, Field(pattern=r"^evt_[0-9a-f]{32}$")]
    type: Literal["event.changed"]
    created_at: IsoTime
    data: SignalData


# ── connector v1: standing (EcoHub -> SS push, SS -> CRM S2 read) ─────────────
class StandingItem(BaseModel):
    """Aggregates only - never a bidder."""

    model_config = ConfigDict(extra="ignore")

    product_code: Code
    bids: int = Field(ge=0)
    lowest_winning_bid: Optional[Money] = None
    highest_winning_bid: Optional[Money] = None
    units_with_winning_bid: Qty = "0.0000"


class StandingPush(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    as_of: IsoTime
    items: List[StandingItem] = Field(default_factory=list, max_length=2000)


class StandingOut(BaseModel):
    v: int = CONTRACT_VERSION
    company: str
    code: str
    as_of: Optional[str] = None
    items: List[StandingItem]


# ── connector v1: wins (EcoHub -> SS intake, SS -> CRM R2) ────────────────────
class WinLine(BaseModel):
    """One won line. Applied LINE BY LINE by the service so one bad line never
    fails the batch."""

    model_config = ConfigDict(extra="ignore")

    order_ref: Code
    product_code: Code
    qty: Qty
    price: Money
    winner_name: Annotated[str, Field(min_length=1, max_length=200)]
    winner_phone: Annotated[str, Field(min_length=3, max_length=40)]
    status: Literal["won", "paid", "lapsed"]
    won_at: IsoTime
    paid_at: Optional[IsoTime] = None
    lapsed_at: Optional[IsoTime] = None

    @model_validator(mode="after")
    def _status_times(self) -> "WinLine":
        if self.status == "paid" and not self.paid_at:
            raise ValueError("paid_at is required when status is paid")
        if self.status == "lapsed" and not self.lapsed_at:
            raise ValueError("lapsed_at is required when status is lapsed")
        return self


class WinsPush(BaseModel):
    model_config = ConfigDict(extra="ignore")

    v: Literal[1]
    wins: List[dict] = Field(min_length=1, max_length=MAX_WINS_PER_CALL)


class WinLineResult(BaseModel):
    index: int
    order_ref: Optional[str] = None
    outcome: Literal["accepted", "unchanged", "rejected"]
    reason: Optional[str] = None


class WinsResult(BaseModel):
    v: int = CONTRACT_VERSION
    results: List[WinLineResult]
