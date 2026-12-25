"""Planner 3D wire shapes (camelCase, ISO-Z). Contract of record: the Phase 1
contract block of documentation/plans/planner3d-s3-gpu-worker.md (the GPU / TripoSR model
engine in it is dropped: SS-PLANNER3D-REMOVE-GPU-ENGINE; documentation/planner3d/module-contract.md
is current)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import ApiModel
from app.schemas.filters import FilterGroup


class JobFileOut(BaseModel):
    direction: str
    role: str
    name: str
    mime: str
    size: int
    sha256: str


class JobErrorOut(BaseModel):
    code: str
    message: str


class JobOut(ApiModel):
    id: str
    kind: str
    status: str
    engine: Optional[str] = None
    progress: int = 0
    params: Optional[Dict[str, Any]] = None
    error: Optional[JobErrorOut] = None
    gpuSeconds: Optional[float] = None
    peakRssMb: Optional[int] = None
    costUsd: Optional[float] = None
    attempts: int = 0
    approvedCandidate: Optional[str] = None
    sourceJobId: Optional[str] = None
    files: List[JobFileOut] = []
    createdAt: datetime
    startedAt: Optional[datetime] = None
    finishedAt: Optional[datetime] = None


class JobList(BaseModel):
    items: List[JobOut]
    total: int


class ApproveRequest(BaseModel):
    candidate: str = Field(min_length=1, max_length=64)


# ── worker wire ─────────────────────────────────────────────────────────────

class ClaimRequest(BaseModel):
    # A pull worker only ever gets render / convert jobs: "model" is accepted (older
    # workers send it) and ignored, and so is an "engine" field they may send.
    kinds: List[Literal["model", "render", "convert"]] = Field(min_length=1)


class ClaimInput(BaseModel):
    role: str
    name: str
    mime: str
    size: int
    sha256: str


class ClaimResponse(BaseModel):
    jobId: str
    kind: str
    params: Optional[Dict[str, Any]] = None
    inputs: List[ClaimInput]


class HeartbeatRequest(BaseModel):
    progress: Optional[int] = Field(default=None, ge=0, le=100)


class OutputAck(BaseModel):
    name: str
    size: int
    sha256: str


class FinishError(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    message: str = Field(default="", max_length=2000)


class FinishRequest(BaseModel):
    status: Literal["succeeded", "failed"]
    error: Optional[FinishError] = None
    gpuSeconds: Optional[float] = Field(default=None, ge=0)
    peakRssMb: Optional[float] = Field(default=None, ge=0)


# ── S1 gateway (contract 3.1-3.3; lane PLANNER-3D-S1) ───────────────────────
# Times are already ISO-Z strings (``gateway_service._z``), so plain models.


class UploadOut(BaseModel):
    id: str
    mime: str
    size: int
    sha256: str
    expiresAt: str


class DimensionsMm(BaseModel):
    length: float = Field(gt=0, le=100000)
    width: float = Field(gt=0, le=100000)
    height: float = Field(gt=0, le=100000)


class CreateModelRequest(BaseModel):
    productCode: str = Field(min_length=1, max_length=100)
    uploadIds: List[str] = Field(min_length=1, max_length=3)
    dimensionsMm: DimensionsMm
    company: Optional[str] = Field(default=None, max_length=100)
    engine: Optional[Literal["default"]] = None


class GatewayFileOut(BaseModel):
    role: str
    name: str
    mime: str
    size: int
    sha256: str
    url: str
    expiresAt: str


class GatewayResult(BaseModel):
    files: List[GatewayFileOut] = []


class GatewayInput(BaseModel):
    productCode: Optional[str] = None
    company: Optional[str] = None
    uploadIds: List[str] = []
    dimensionsMm: Optional[Dict[str, float]] = None


class GatewayUsage(BaseModel):
    paidCost: Optional[Dict[str, str]] = None


class GatewayJobOut(BaseModel):
    id: str
    kind: str
    status: str
    state: str
    queuePosition: Optional[int] = None
    engine: Optional[str] = None
    createdAt: Optional[str] = None
    startedAt: Optional[str] = None
    finishedAt: Optional[str] = None
    progress: int = 0
    input: GatewayInput
    result: GatewayResult
    error: Optional[JobErrorOut] = None
    sourceJobId: Optional[str] = None
    approvedCandidate: Optional[str] = None
    usage: GatewayUsage


# ── S1 staff: keys + receivers ──────────────────────────────────────────────


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class KeyItem(ApiModel):
    id: str
    name: str
    keyMasked: str
    createdAt: datetime
    lastUsedAt: Optional[datetime] = None
    revokedAt: Optional[datetime] = None


class KeyCreated(KeyItem):
    key: str


class KeyList(BaseModel):
    data: List[KeyItem]


class ReceiverCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    events: List[str] = Field(min_length=1, max_length=10)


class ReceiverItem(ApiModel):
    id: str
    url: str
    events: List[str]
    createdAt: datetime
    lastSuccessAt: Optional[datetime] = None


class ReceiverCreated(ReceiverItem):
    secret: str


class ReceiverList(BaseModel):
    data: List[ReceiverItem]


# ── SS-PLANNER3D-JOBS-LIST: admin Jobs list + read-only detail ─────────────
# Never carries a key, a storage key, a request hash or an idempotency ref.


class AdminJobError(BaseModel):
    code: str
    message: str


class AdminJobRow(ApiModel):
    id: str
    tenantId: Optional[str] = None
    tenantName: Optional[str] = None
    kind: str
    status: str
    engine: Optional[str] = None
    productCode: Optional[str] = None
    submittedBy: Optional[str] = None
    submittedVia: Optional[Literal["key", "user"]] = None
    createdAt: datetime
    startedAt: Optional[datetime] = None
    finishedAt: Optional[datetime] = None
    durationSeconds: Optional[float] = None
    attempts: int = 0
    costUsd: Optional[float] = None
    candidates: Optional[int] = None
    error: Optional[AdminJobError] = None


class AdminJobList(BaseModel):
    data: List[AdminJobRow]
    total: int
    page: int


class AdminJobAt(BaseModel):
    job: Optional[AdminJobRow] = None
    total: int


class AdminJobFile(BaseModel):
    name: str
    role: str
    mime: str
    size: int
    approved: bool = False
    costUsd: Optional[float] = None


class AdminJobDetail(AdminJobRow):
    company: Optional[str] = None
    dimensionsMm: Optional[Dict[str, float]] = None
    computeSeconds: Optional[float] = None
    approvedCandidate: Optional[str] = None
    sourceJobId: Optional[str] = None
    inputs: List[AdminJobFile] = []
    outputs: List[AdminJobFile] = []


class AdminFileLink(BaseModel):
    url: str
    expiresAt: str


# ── settings (SS-PLANNER3D-CLAUDE-WORKER) ────────────────────────────────────

class ConnectionOption(BaseModel):
    id: str
    name: str


class SettingsOut(BaseModel):
    modelEngine: Literal["claude"]
    anthropicConnectionId: Optional[str] = None
    anthropicConnectionName: Optional[str] = None
    jobCapUsd: float
    monthlyCapUsd: float
    spentThisMonthUsd: float
    connections: List[ConnectionOption] = []
    publicPlannerEnabled: bool = False
    # PLANNER-3D-PUB-S5 (contract 4, 6.3)
    publicRendersPerDesign: int = 3
    publicDailyRenders: int = 20
    stubRendersOnPublicPage: bool = False
    # Read only: with a pull worker the stub switch has no effect (the settings form hides it).
    workerConfigured: bool = False
    # PLANNER-CODE-SETTING: the tenant's public planner link code (/p/<code>/planner)
    plannerCode: Optional[str] = None
    # DESIGNER-3D-FINISH S2: the designer studio's two switches
    studioStaffEnabled: bool = False
    studioPublicEnabled: bool = False
    studioDailyStarts: int = 200
    studioHourlyStarts: int = 30
    # DESIGNER-3D-AI-RENDER: paid AI room pictures in the studio
    studioPicturesEnabled: bool = False
    geminiConnectionId: Optional[str] = None
    geminiConnections: List[ConnectionOption] = []
    picturesThisMonth: int = 0
    picturesSpentThisMonthUsd: float = 0


class SettingsHistoryItem(ApiModel):
    """One row of the shared History view (frontend ``types/record-history.ts``)."""

    id: str
    at: datetime
    who: Optional[str] = None
    onBehalfOf: Optional[str] = None
    action: str
    from_: Optional[str] = Field(default=None, serialization_alias="from")
    to: Optional[str] = None
    # Link targets, only while that connection is there (never shown).
    fromConnectionId: Optional[str] = None
    toConnectionId: Optional[str] = None


class SettingsHistoryPage(ApiModel):
    data: List[SettingsHistoryItem]
    total: int


class SettingsHistoryExport(BaseModel):
    columns: List[Literal["at", "who", "onBehalfOf", "action", "from", "to"]] = Field(min_length=1, max_length=6)
    ids: Optional[List[str]] = Field(default=None, max_length=1000)
    search: Optional[str] = Field(default=None, max_length=100)
    sortBy: Optional[str] = Field(default=None, max_length=32)
    sortDir: Literal["asc", "desc"] = "desc"
    filter: Optional[FilterGroup] = None
    timezone: str = "UTC"

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except Exception:
            raise ValueError("Unknown timezone.")
        return value


class SettingsUpdate(BaseModel):
    modelEngine: Literal["claude"]
    anthropicConnectionId: Optional[str] = Field(default=None, max_length=64)
    jobCapUsd: float
    monthlyCapUsd: float
    # PLANNER-3D-PUBLIC-S1: absent = keep the stored value
    publicPlannerEnabled: Optional[bool] = None
    # PLANNER-3D-PUB-S5: absent = keep the stored value
    publicRendersPerDesign: Optional[int] = Field(default=None, ge=0, le=100)
    publicDailyRenders: Optional[int] = Field(default=None, ge=0, le=10000)
    stubRendersOnPublicPage: Optional[bool] = None
    # PLANNER-CODE-SETTING: absent = keep the stored code (rule in company_service)
    plannerCode: Optional[str] = Field(default=None, max_length=64)
    # DESIGNER-3D-FINISH S2: absent = keep the stored value
    studioStaffEnabled: Optional[bool] = None
    studioPublicEnabled: Optional[bool] = None
    studioDailyStarts: Optional[int] = Field(default=None, ge=0, le=10000)
    studioHourlyStarts: Optional[int] = Field(default=None, ge=1, le=1000)
    # DESIGNER-3D-AI-RENDER: absent = keep the stored value (a null connection clears it)
    studioPicturesEnabled: Optional[bool] = None
    geminiConnectionId: Optional[str] = Field(default=None, max_length=64)


class ScheduledTask(ApiModel):
    key: str
    name: str
    schedule: str
    lastRunAt: Optional[datetime] = None
    lastError: Optional[str] = None


class ScheduledTaskList(BaseModel):
    data: List[ScheduledTask]
