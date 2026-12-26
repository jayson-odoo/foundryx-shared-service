"""Public consumer gateway ``/api/v1/lead-capture`` (plan 64 section 5).

Bearer ``fxl_live_...`` gateway key (``gateway_auth``); errors use core's
``{"error": {"code", "message"}}`` envelope. Contract of record:
``documentation/lead-capture/consumer-integration-guide.md`` - a change here
without a guide change fails review (AC-64-66).
"""
from __future__ import annotations

from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.orm import Session

from app.api_errors import ApiError
from app.database import get_db

from .. import schemas
from ..gateway_auth import AuditedRoute, LeadGatewayKey, get_lead_gateway_key, require_manage_scope
from ..services import (
    backfill_service,
    connect_service,
    connect_session_service,
    delivered_lead_service,
    delivery_service,
    field_service,
    form_service,
    google_forms_service,
    google_signin_service,
    google_source_service,
    key_service,
    read_service,
    source_service,
)

router = APIRouter(route_class=AuditedRoute)


def _api(exc) -> ApiError:
    err = ApiError(exc.status_code, exc.code, exc.message)
    retry_after = getattr(exc, "retry_after", None)
    return err.with_retry_after(retry_after) if retry_after else err


def _key_admin_budget(db: Session, key: LeadGatewayKey) -> None:
    """FOSS-28: key create / revoke through the gateway have their own
    per-tenant budget (a manage key can mint keys)."""
    from app.services.throttle import Throttled, ThrottleService

    try:
        ThrottleService(db).enforce_lead_key_admin(tenant_id=key.tenant_id)
    except Throttled as exc:
        raise ApiError(429, "rate_limited", "Too many key changes. Try again later.").with_retry_after(
            exc.retry_after_seconds
        ) from None


def _no_nul(request: Request) -> None:
    """PostgreSQL refuses a NUL in any text: a bad request, not a 500."""
    if "\x00" in request.scope["path"] or b"%00" in request.scope["query_string"]:
        raise ApiError(400, "invalid_characters", "The request holds a character that is not allowed.")


def _actor(key: LeadGatewayKey) -> source_service.Actor:
    return source_service.Actor.key(key.key_id)


@router.post("/sources/facebook", response_model=schemas.SourceItem, status_code=201)
def connect_facebook(
    body: schemas.ConnectFacebookRequest,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.SourceItem:
    """Connect a Facebook Page, or reconnect it (same Page again = the same
    source, AC-64-29). The product's own door to the ONE connect function."""
    try:
        token = _connect_token(db, key, body)
        row = connect_service.connect_facebook(
            db,
            key.tenant_id,
            page_id=body.pageId,
            system_user_token=token,
            forms_mode=body.formsMode,
            actor=_actor(key),
        )
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    except connect_service.ConnectError as exc:
        raise _api(exc)
    return read_service.source_item(row)


def _connect_token(db: Session, key: LeadGatewayKey, body: schemas.ConnectFacebookRequest) -> str:
    """Exactly one of ``systemUserToken`` / ``loginId`` (L-C)."""
    if bool(body.systemUserToken) == bool(body.loginId):
        raise connect_session_service.SessionError(
            422, "invalid_token", "Send either systemUserToken or loginId."
        )
    if body.loginId:
        return connect_session_service.login_token(db, key.tenant_id, body.loginId, key.key_id)
    return body.systemUserToken or ""


@router.post("/sources/google", response_model=schemas.GuidedSourceCreated, status_code=201)
def create_google_source(
    key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.GuidedSourceCreated:
    """A Google Ads lead form source (card 68a): the product shows the URL +
    key to its customer to paste into the Google Ads lead form."""
    row, url, secret = google_source_service.create_guided_source(db, key.tenant_id, actor=_actor(key))
    return schemas.GuidedSourceCreated(source=read_service.source_item(row), url=url, key=secret)


@router.post("/sources/{source_id}/rotate-key", response_model=schemas.KeyRotated)
def rotate_source_key(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.KeyRotated:
    try:
        url, secret = google_source_service.rotate_key(db, key.tenant_id, source_id, actor=_actor(key))
    except source_service.SourceError as exc:
        raise _api(exc)
    return schemas.KeyRotated(url=url, key=secret)


@router.get("/sources", response_model=schemas.SourceList)
def list_sources(key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)) -> schemas.SourceList:
    rows = connect_service.list_sources(db, key.tenant_id)
    return schemas.SourceList(data=[read_service.source_item(r) for r in rows])


@router.get("/settings", response_model=schemas.SettingsItem)
def get_settings(key: LeadGatewayKey = Depends(require_manage_scope), db: Session = Depends(get_db)) -> schemas.SettingsItem:
    return read_service.settings_item(db, key.tenant_id)


@router.put("/settings", response_model=schemas.SettingsItem)
def put_settings(
    body: schemas.SettingsUpdate,
    key: LeadGatewayKey = Depends(require_manage_scope),
    db: Session = Depends(get_db),
) -> schemas.SettingsItem:
    connect_service.set_allow_shared_pages(db, key.tenant_id, body.allowSharedPages, None)
    return read_service.settings_item(db, key.tenant_id)


@router.get("/keys", response_model=schemas.KeyList)
def list_keys(key: LeadGatewayKey = Depends(require_manage_scope), db: Session = Depends(get_db)) -> schemas.KeyList:
    return schemas.KeyList(data=[read_service.key_item(r) for r in key_service.list_keys(db, key.tenant_id)])


@router.post("/keys", response_model=schemas.KeyCreated, status_code=201)
def create_key(
    body: schemas.KeyCreate,
    key: LeadGatewayKey = Depends(require_manage_scope),
    db: Session = Depends(get_db),
) -> schemas.KeyCreated:
    _key_admin_budget(db, key)
    try:
        row, full_key = key_service.issue(
            db,
            key.tenant_id,
            name=body.name,
            created_by=None,
            scope=body.scope or key.scope,
            caller_scope=key.scope,
        )
    except key_service.ScopeTooWide:
        raise ApiError(403, "insufficient_scope", "A key can't create a key wider than its own scope.") from None
    return schemas.KeyCreated(**read_service.key_item(row).model_dump(), key=full_key)


@router.delete("/keys/{key_id}", status_code=204)
def revoke_key(
    key_id: str, key: LeadGatewayKey = Depends(require_manage_scope), db: Session = Depends(get_db)
) -> Response:
    _key_admin_budget(db, key)
    try:
        key_service.revoke(db, key.tenant_id, key_id, calling_key_id=key.key_id)
    except key_service.KeyNotFound:
        raise ApiError(404, "key_not_found", "Key not found.") from None
    except key_service.KeyInUse:
        raise ApiError(409, "key_in_use", "This request uses that key. Revoke it with another key.") from None
    return Response(status_code=204)


@router.get("/webhooks", response_model=schemas.WebhookList)
def list_webhooks(key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)) -> schemas.WebhookList:
    rows = delivery_service.list_endpoints(db, key.tenant_id)
    return schemas.WebhookList(data=[read_service.webhook_item(r) for r in rows])


@router.post("/webhooks", response_model=schemas.WebhookCreated, status_code=201)
def create_webhook(
    body: schemas.WebhookCreate,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.WebhookCreated:
    try:
        row, secret = delivery_service.create_endpoint(db, key.tenant_id, body.url, body.events)
    except delivery_service.DeliveryError as exc:
        raise _api(exc)
    return schemas.WebhookCreated(**read_service.webhook_item(row).model_dump(), secret=secret)


@router.delete("/webhooks/{endpoint_id}", status_code=204)
def delete_webhook(
    endpoint_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> Response:
    try:
        delivery_service.delete_endpoint(db, key.tenant_id, endpoint_id)
    except delivery_service.DeliveryError as exc:
        raise _api(exc)
    return Response(status_code=204)


@router.post("/webhooks/{endpoint_id}/test", response_model=schemas.DeliveryItem, status_code=202)
def test_webhook(
    endpoint_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.DeliveryItem:
    try:
        row = delivery_service.send_test_push(db, key.tenant_id, endpoint_id)
    except delivery_service.DeliveryError as exc:
        raise _api(exc)
    return read_service.delivery_item(row)


@router.get("/leads", response_model=schemas.LeadPage)
def pull_leads(
    since: Optional[str] = Query(default=None),
    cursor: Optional[str] = Query(default=None),
    source: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=read_service.MAX_PAGE),
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.LeadPage:
    try:
        return read_service.pull_leads(db, key.tenant_id, since=since, cursor=cursor, source_id=source, limit=limit)
    except read_service.ReadError as exc:
        raise _api(exc)


@router.post("/deliveries/{delivery_id}/redeliver", response_model=schemas.DeliveryItem)
def redeliver(
    delivery_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.DeliveryItem:
    try:
        row = delivery_service.redeliver(db, key.tenant_id, delivery_id)
    except delivery_service.DeliveryError as exc:
        raise _api(exc)
    return read_service.delivery_item(row)


@router.get("/delivered-leads", response_model=schemas.DeliveredLeadPage, dependencies=[Depends(_no_nul)])
def delivered_leads(
    search: Optional[str] = Query(default=None, max_length=200),
    sourceIds: Optional[List[str]] = Query(default=None),
    platform: Optional[List[str]] = Query(default=None),
    status: Optional[List[Literal["NONE", "PENDING", "RETRYING", "SUCCESS", "FAILED"]]] = Query(default=None),
    isTest: Optional[bool] = Query(default=None),
    receivedFrom: Optional[str] = Query(default=None, max_length=40),
    receivedTo: Optional[str] = Query(default=None, max_length=40),
    sort: Literal[
        "receivedAt", "sourceName", "platform", "formName", "email", "phone", "isTest", "deliveryStatus",
        "lastAttemptAt", "lastError",
    ] = Query(default="receivedAt"),
    order: Literal["asc", "desc"] = Query(default="desc"),
    page: int = Query(default=0, ge=0, le=100_000),
    pageSize: int = Query(default=25, ge=1, le=200),
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.DeliveredLeadPage:
    try:
        return delivered_lead_service.list_page(
            db,
            key.tenant_id,
            search=search,
            sources=delivered_lead_service.parse_sources(sourceIds),
            platforms=platform,
            statuses=status,
            is_test=isTest,
            received_from=receivedFrom,
            received_to=receivedTo,
            sort=sort,
            order=order,
            page=page,
            page_size=pageSize,
        )
    except read_service.ReadError as exc:
        raise _api(exc)


@router.post(
    "/delivered-leads/{lead_id}/send-again",
    response_model=schemas.DeliveredLeadItem,
    dependencies=[Depends(_no_nul)],
)
def send_lead_again(
    lead_id: str,
    sourceIds: Optional[List[str]] = Query(default=None),
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.DeliveredLeadItem:
    try:
        sources = delivered_lead_service.parse_sources(sourceIds)
        return delivered_lead_service.send_again(db, key.tenant_id, lead_id, _actor(key), sources)
    except (delivery_service.DeliveryError, read_service.ReadError) as exc:
        raise _api(exc)


@router.get("/fields", response_model=schemas.ConsumerFieldList)
def get_fields(key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)) -> schemas.ConsumerFieldList:
    return read_service.fields_item(db, key.tenant_id)


@router.put("/fields", response_model=schemas.ConsumerFieldList)
def put_fields(
    body: List[schemas.ConsumerField],
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.ConsumerFieldList:
    try:
        field_service.set_fields(db, key.tenant_id, [f.model_dump() for f in body])
    except field_service.FieldError as exc:
        raise _api(exc)
    return read_service.fields_item(db, key.tenant_id)


@router.put("/sources/{source_id}/field-map", response_model=schemas.SourceItem)
def put_field_map(
    source_id: str,
    body: schemas.FieldMapUpdate,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.SourceItem:
    try:
        row = field_service.set_field_map(db, key.tenant_id, source_id, body.formId, body.map)
    except field_service.FieldError as exc:
        raise _api(exc)
    return read_service.source_item(row)


@router.get("/sources/{source_id}/forms/{form_id}/questions", response_model=schemas.FormQuestionList)
def form_questions(
    source_id: str,
    form_id: str,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.FormQuestionList:
    try:
        return schemas.FormQuestionList(**form_service.form_questions(db, key.tenant_id, source_id, form_id))
    except form_service.FormError as exc:
        raise _api(exc)


@router.post("/sources/{source_id}/test-lead", response_model=schemas.TestLeadAccepted, status_code=202)
def send_test_lead(
    source_id: str,
    body: schemas.TestLeadRequest,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.TestLeadAccepted:
    try:
        return schemas.TestLeadAccepted(**form_service.send_test_lead(db, key.tenant_id, source_id, body.formId))
    except form_service.FormError as exc:
        raise _api(exc)


# ── lane L-B: forms, backfill, history, disconnect ──────────────────────────

@router.get("/sources/{source_id}/forms", response_model=schemas.FormList)
def list_forms(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.FormList:
    try:
        return source_service.list_forms(db, key.tenant_id, source_id)
    except source_service.SourceError as exc:
        raise _api(exc)


@router.put("/sources/{source_id}/forms", response_model=schemas.SourceItem)
def put_forms(
    source_id: str,
    body: schemas.FormsUpdate,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.SourceItem:
    try:
        row = source_service.set_forms(db, key.tenant_id, source_id, body.formsMode, body.formIds, _actor(key))
    except source_service.SourceError as exc:
        raise _api(exc)
    return read_service.source_item(row)


@router.post("/sources/{source_id}/backfill", response_model=schemas.BackfillAccepted, status_code=202)
def run_backfill(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.BackfillAccepted:
    try:
        return schemas.BackfillAccepted(sourceId=backfill_service.request_backfill(db, key.tenant_id, source_id))
    except source_service.SourceError as exc:
        raise _api(exc)


@router.post("/sources/{source_id}/import-existing", response_model=schemas.ImportAccepted, status_code=202)
def import_existing(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.ImportAccepted:
    """Google Forms: bring in every answer sent before the form was connected."""
    try:
        return schemas.ImportAccepted(sourceId=google_forms_service.request_import(db, key.tenant_id, source_id))
    except source_service.SourceError as exc:
        raise _api(exc)


@router.get("/sources/{source_id}/history", response_model=schemas.SourceEventList, response_model_by_alias=True)
def source_history(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.SourceEventList:
    try:
        return source_service.history(db, key.tenant_id, source_id)
    except source_service.SourceError as exc:
        raise _api(exc)


@router.delete("/sources/{source_id}", status_code=204)
def disconnect_source(
    source_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> Response:
    try:
        source_service.disconnect(db, key.tenant_id, source_id, actor=_actor(key))
    except source_service.SourceError as exc:
        raise _api(exc)
    return Response(status_code=204)



# ── lane L-C: connect sessions + Facebook login (a product's own wizard) ─────

@router.post("/connect-sessions", response_model=schemas.ConnectSessionCreated, status_code=201)
def create_connect_session(
    body: schemas.ConnectSessionCreate,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.ConnectSessionCreated:
    """A single-use hosted wizard URL, 10 minutes (AC-64-06)."""
    row_key = connect_session_service.gateway_key(db, key.tenant_id, key.key_id)
    if row_key is None:
        raise ApiError(401, "invalid_api_key", "Missing, malformed, unknown or revoked key.")
    try:
        row, url = connect_session_service.create_session(
            db, key.tenant_id, return_origin=body.returnOrigin, key=row_key, source_id=body.sourceId,
            channel=body.channel, stop_after=body.stopAfter,
        )
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    except source_service.SourceError as exc:
        raise _api(exc)
    return schemas.ConnectSessionCreated(url=url, expiresAt=row.expires_at)


@router.get("/channels", response_model=schemas.ChannelList)
def list_channels(
    key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.ChannelList:
    return schemas.ChannelList(data=[schemas.Channel(**c) for c in connect_session_service.channels(db)])


@router.get("/google/login-config", response_model=schemas.GoogleLoginConfig)
def google_login_config(key: LeadGatewayKey = Depends(get_lead_gateway_key)) -> schemas.GoogleLoginConfig:
    return schemas.GoogleLoginConfig(**google_signin_service.login_config())


@router.post("/google/login", response_model=schemas.GoogleLogin, status_code=201)
def google_login(
    body: schemas.GoogleLoginRequest,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.GoogleLogin:
    """A product's own wizard (plan 68): exchange a Google code; the tokens
    stay here, the product gets an opaque ``loginId`` (30 minutes)."""
    try:
        out = google_signin_service.create_login(db, key.tenant_id, key.key_id, body.code, body.redirectUri)
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    return schemas.GoogleLogin(
        loginId=out["loginId"], accounts=[schemas.GoogleAccount(**a) for a in out["accounts"]], expiresAt=out["expiresAt"]
    )


@router.get("/google/logins/{login_id}/accounts/{account_id}/forms", response_model=schemas.GoogleLeadFormList)
def google_login_forms(
    login_id: str, account_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.GoogleLeadFormList:
    try:
        principal = google_signin_service.login_principal(db, key.tenant_id, login_id, key.key_id)
        rows = google_signin_service.forms(principal, account_id)
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    return schemas.GoogleLeadFormList(data=[schemas.GoogleLeadForm(**f) for f in rows])


@router.post("/sources/google/connect", response_model=schemas.GoogleConnectResult)
def google_connect(
    body: schemas.GatewayGoogleConnectRequest,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.GoogleConnectResult:
    """Write our URL + the source key into each ticked lead form (the same
    function as the hosted wizard). A refused form is named; the rest connect."""
    try:
        principal = google_signin_service.login_principal(db, key.tenant_id, body.loginId, key.key_id)
        row, results = google_signin_service.connect(db, principal, body.accountId, body.formIds)
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    except source_service.SourceError as exc:
        raise _api(exc)
    return schemas.GoogleConnectResult(
        source=read_service.source_item(row), forms=[schemas.GoogleFormResult(**r) for r in results]
    )


@router.get("/facebook/login-config", response_model=schemas.LoginConfig)
def facebook_login_config(key: LeadGatewayKey = Depends(get_lead_gateway_key)) -> schemas.LoginConfig:
    return schemas.LoginConfig(**connect_session_service.login_config())


@router.post("/facebook/login", response_model=schemas.FacebookLogin, status_code=201)
def facebook_login(
    body: schemas.FacebookLoginRequest,
    key: LeadGatewayKey = Depends(get_lead_gateway_key),
    db: Session = Depends(get_db),
) -> schemas.FacebookLogin:
    try:
        out = connect_session_service.create_login(db, key.tenant_id, key.key_id, body.code, body.redirectUri)
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    return schemas.FacebookLogin(
        loginId=out["loginId"], pages=[schemas.FacebookPage(**p) for p in out["pages"]], expiresAt=out["expiresAt"]
    )


@router.get("/facebook/logins/{login_id}/pages", response_model=schemas.FacebookPageList)
def facebook_login_pages(
    login_id: str, key: LeadGatewayKey = Depends(get_lead_gateway_key), db: Session = Depends(get_db)
) -> schemas.FacebookPageList:
    try:
        pages = connect_session_service.login_pages(db, key.tenant_id, login_id, key.key_id)
    except connect_session_service.SessionError as exc:
        raise _api(exc)
    return schemas.FacebookPageList(data=[schemas.FacebookPage(**p) for p in pages])
