"""Channel routes - thin; gated by omnichannel `channels.*` permissions.
Channels are CREATED via onboarding (Embedded Signup), not here."""
import csv
import io
from typing import List, Optional

from pydantic import ValidationError
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import PlainTextResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_permission
from app.models.user import User
from app.schemas.filters import FilterGroup
from app.services.throttle import Throttled
from app.services.filter_translator import FilterError
from app.import_engine.sanitize import sanitize_row
from ..origins import InvalidOrigin
from ..schemas import (
    ChannelItem,
    ChannelListResponse,
    ChannelNeighborResponse,
    ChannelProfileOut,
    ChannelProfileUpdate,
    ChannelUpdate,
    ExportRequest,
    IdsRequest,
    ReplaceTokenRequest,
    ReplaceTokenResult,
    RotateWidgetSecretResult,
    SignOutVisitorsResult,
    TestConnectionResult,
    UpdateWebchatConfigInput,
    WebchatConfig,
)
from ..services.channel_guards import ChannelTypeUnsupported
from ..services.channel_profile_service import ChannelProfileService
from ..services.channel_service import ChannelNotFound, ChannelService
from ..services.token_health import REFUSAL_MESSAGE, TokenRefused, replace_token
from ..services.webchat_service import WebchatService

router = APIRouter()


def _unsupported(exc: ChannelTypeUnsupported) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, {"reason": exc.reason})


def _parse_filter(raw: Optional[str]) -> Optional[FilterGroup]:
    if not raw:
        return None
    try:
        return FilterGroup.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid filter.") from exc


@router.get("", response_model=ChannelListResponse)
def list_channels(
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
    page: int = Query(0, ge=0),
    page_size: int = Query(25, ge=1, le=200),
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    status_view: str = Query("active"),
    filter: Optional[str] = None,
) -> ChannelListResponse:
    try:
        items, total = ChannelService(db).list(
            current_user.tenant_id, page=page, page_size=page_size, search=search,
            sort_by=sort_by, sort_dir=sort_dir, status_view=status_view,
            filter_group=_parse_filter(filter),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid filter.") from exc
    return ChannelListResponse(data=items, total=total, page=page)


@router.get("/at", response_model=ChannelNeighborResponse)
def channel_at(
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
    index: int = Query(..., ge=0),
    search: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = Query("asc", pattern="^(asc|desc)$"),
    status_view: str = Query("active"),
    filter: Optional[str] = None,
) -> ChannelNeighborResponse:
    try:
        ch, total = ChannelService(db).get_at(
            index, current_user.tenant_id, status_view=status_view,
            search=search, sort_by=sort_by, sort_dir=sort_dir,
            filter_group=_parse_filter(filter),
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid filter.") from exc
    return ChannelNeighborResponse(channel=ch, total=total)


@router.get("/by-workspace/{ws_id}", response_model=List[ChannelItem])
def channels_by_workspace(
    ws_id: str,
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
) -> List[ChannelItem]:
    return ChannelService(db).list_by_workspace(ws_id, current_user.tenant_id)


@router.post("/disconnect", status_code=status.HTTP_204_NO_CONTENT)
def disconnect_channels(
    body: IdsRequest,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> Response:
    ChannelService(db).disconnect(body.ids, current_user.tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/restore", status_code=status.HTTP_204_NO_CONTENT)
def restore_channels(
    body: IdsRequest,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> Response:
    ChannelService(db).restore(body.ids, current_user.tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/delete", status_code=status.HTTP_204_NO_CONTENT)
def delete_channels(
    body: IdsRequest,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> Response:
    ChannelService(db).remove(body.ids, current_user.tenant_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/export", response_class=PlainTextResponse)
def export_channels(
    body: ExportRequest,
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
) -> str:
    try:
        items, _ = ChannelService(db).list(
            current_user.tenant_id, page=0, page_size=10_000, search=body.search,
            sort_by=body.sortBy, sort_dir=body.sortDir or "asc", status_view=body.statusView or "active",
            filter_group=body.filter,
        )
    except FilterError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid filter.") from exc
    if body.ids:
        keep = set(body.ids)
        items = [c for c in items if c.id in keep]
    col_value = {
        "name": lambda c: c.name,
        "channelType": lambda c: c.channelType,
        "phone": lambda c: c.displayPhoneNumber or "",
        "status": lambda c: c.status,
        "created": lambda c: c.createdAt.isoformat(),
    }
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(sanitize_row(body.columns))
    for c in items:
        writer.writerow(sanitize_row(col_value.get(col, lambda _c: "")(c) for col in body.columns))
    return buf.getvalue()


@router.get("/{channel_id}", response_model=ChannelItem)
def get_channel(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
) -> ChannelItem:
    try:
        return ChannelService(db).get(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")


@router.patch("/{channel_id}", response_model=ChannelItem)
def update_channel(
    channel_id: str,
    body: ChannelUpdate,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> ChannelItem:
    try:
        return ChannelService(db).update(channel_id, body, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")


@router.post("/{channel_id}/test", response_model=TestConnectionResult)
def test_channel(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> TestConnectionResult:
    try:
        return ChannelService(db).test_connection(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")


@router.post("/{channel_id}/replace-token", response_model=ReplaceTokenResult)
def replace_channel_token(
    channel_id: str,
    body: ReplaceTokenRequest,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> ReplaceTokenResult:
    """Try a new token on the channel's own number; save it in place only if it
    works (plan 42). The refusal text is fixed and carries nothing from Meta."""
    try:
        return replace_token(db, channel_id, body.accessToken, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)
    except Throttled as exc:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many attempts. Try again shortly.",
            headers={"Retry-After": str(exc.retry_after_seconds)},
        )
    except TokenRefused:
        # A plain string so the api-client surfaces it as the error message.
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, REFUSAL_MESSAGE)


# ── WABA configuration + WhatsApp Business Profile (plan 06 Slice A) ──────────
@router.post("/{channel_id}/sync-config", response_model=ChannelItem)
def sync_channel_config(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> ChannelItem:
    """Pull live phone + WABA identity from Meta into the local mirror."""
    try:
        return ChannelProfileService(db).sync_config(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


@router.get("/{channel_id}/profile", response_model=ChannelProfileOut)
def get_channel_profile(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
) -> ChannelProfileOut:
    try:
        return ChannelProfileService(db).get_profile(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


@router.patch("/{channel_id}/profile", response_model=ChannelProfileOut)
def update_channel_profile(
    channel_id: str,
    body: ChannelProfileUpdate,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> ChannelProfileOut:
    """Validate → write-through to Meta → refresh local on success."""
    try:
        return ChannelProfileService(db).save_profile(channel_id, body, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


@router.post("/{channel_id}/profile/sync", response_model=ChannelProfileOut)
def sync_channel_profile(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> ChannelProfileOut:
    try:
        return ChannelProfileService(db).sync_profile(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


# ── Web chat widget config (plan 34 S1, A7b) ─────────────────────────────────
@router.get("/{channel_id}/widget", response_model=WebchatConfig)
def get_channel_widget(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.read")),
    db: Session = Depends(get_db),
) -> WebchatConfig:
    try:
        return WebchatService(db).get_config(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


@router.put("/{channel_id}/widget", response_model=WebchatConfig)
def update_channel_widget(
    channel_id: str,
    body: UpdateWebchatConfigInput,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> WebchatConfig:
    try:
        return WebchatService(db).update_config(channel_id, body, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)
    except InvalidOrigin as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            {"fieldErrors": {"allowedOrigins": exc.message}},
        )


@router.post("/{channel_id}/widget/rotate-secret", response_model=RotateWidgetSecretResult)
def rotate_widget_secret(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> RotateWidgetSecretResult:
    try:
        return WebchatService(db).rotate_secret(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


@router.post("/{channel_id}/widget/sign-out-visitors", response_model=SignOutVisitorsResult)
def sign_out_widget_visitors(
    channel_id: str,
    current_user: User = Depends(require_permission("channels.manage")),
    db: Session = Depends(get_db),
) -> SignOutVisitorsResult:
    try:
        return WebchatService(db).sign_out_visitors(channel_id, current_user.tenant_id)
    except ChannelNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Channel not found.")
    except ChannelTypeUnsupported as exc:
        raise _unsupported(exc)


# NOTE: ``GET /{channel_id}/templates`` (composer send-picker) moved to the
# PUBLIC ``embed_reads`` router so BOTH the native session AND an embed access
# token reach it (workspace-scoped for embed). Native perm ``conversations.reply``
# is preserved there.
