"""Integration schemas (plan 09 §6) - camelCase on the wire.

Credentials are WRITE-ONLY: accepted on create/update, never serialized back.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import Field

from app.schemas.base import ApiModel


class ProviderOut(ApiModel):
    """Catalog entry - `fields` is the config schema driving the wizard."""

    provider: str
    type: str
    title: str
    description: str
    icon: Optional[str] = None
    fields: List[Dict[str, Any]]
    testLabel: str
    testTarget: Optional[Dict[str, str]] = None
    # Read-only values to copy into the vendor's own console:
    # [{"label", "value"}]. Never a secret.
    copyValues: List[Dict[str, str]] = Field(default_factory=list)


class ConnectionOut(ApiModel):
    id: str
    tenantId: str
    provider: str
    type: str
    name: str
    # Non-secret config only - camelCase keys for the frontend.
    config: Dict[str, str]
    status: str
    # The write-target flag (storage): exactly one storage connection per tenant
    # is active; resolve-by-type serves it. Non-storage rows are typically active.
    isActive: bool = True
    lastTestedAt: Optional[datetime] = None
    lastError: Optional[str] = None
    rateLimitPerMinute: int
    createdAt: datetime
    updatedAt: datetime
    # Per-field read-only hints a provider computes for ONE connection
    # (``provider.field_hints(db, connection)``, optional) - only on the
    # single-connection read, never the list. Keyed by field key.
    fieldHints: Dict[str, Dict[str, Any]] = Field(default_factory=dict)
    # Which secret fields hold a value, by key, never the value. None = not
    # said (list rows, and providers that do not check their secrets at save).
    savedSecrets: Optional[List[str]] = None


class ConnectionHistoryItem(ApiModel):
    """One change: who, when, and which fields by NAME, never a value."""

    id: str
    at: datetime
    who: Optional[str] = None
    action: str  # connected | changed | set_active | disconnected
    fields: List[str] = Field(default_factory=list)


class ConnectionHistoryPage(ApiModel):
    data: List[ConnectionHistoryItem]
    total: int
    page: int


class ConnectionCreateRequest(ApiModel):
    provider: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=120)
    config: Dict[str, str] = Field(default_factory=dict)
    # Write-only secrets; on update an omitted key keeps the stored value.
    credentials: Dict[str, str] = Field(default_factory=dict)
    rateLimitPerMinute: int = Field(default=30, ge=1, le=600)


class ConnectionUpdateRequest(ApiModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    config: Optional[Dict[str, str]] = None
    credentials: Optional[Dict[str, str]] = None
    rateLimitPerMinute: Optional[int] = Field(default=None, ge=1, le=600)


class ConnectionListResponse(ApiModel):
    """Resource-shell page (plan 06 D6) - like every list entity."""

    data: List[ConnectionOut]
    total: int
    page: int


class ConnectionNeighborResponse(ApiModel):
    """Record-nav: the connection at `index` under the carried query."""

    connection: Optional[ConnectionOut] = None
    total: int


class TestRequest(ApiModel):
    # Optional targeted test (SMTP: recipient). Absent = connection check.
    target: Optional[str] = Field(default=None, max_length=254)


class TestResultOut(ApiModel):
    ok: bool
    message: str
    checkedAt: datetime
