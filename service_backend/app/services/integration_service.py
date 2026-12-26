"""Integration service (plan 09 §4, §6) - business rules over the connection
registry: one-per-type (plan 06 D7), credential encryption (write-only),
inline test with status upkeep, Resource-list reads (plan 06 D6).
"""
import csv
import logging
import io
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from cryptography.fernet import InvalidToken
from fastapi import HTTPException, status
from sqlalchemy import String, and_, cast, func, or_
from sqlalchemy.orm import Session

from app.api_errors import FieldRefusal
from app.integrations import all_providers, get_provider
from app.integrations.base import FieldProblem, IntegrationProvider, TestResult
from app.models.connection import (
    CONNECTION_STATUS_ACTIVE,
    CONNECTION_STATUS_ERROR,
    CONNECTION_STATUS_UNVERIFIED,
    EXEMPT_FROM_ONE_PER_TYPE,
    Connection,
)
from app.models.connection_event import (
    CONNECTION_ACTION_WORDS,
    CONNECTION_CHANGED,
    CONNECTION_CONNECTED,
    CONNECTION_DISCONNECTED,
    CONNECTION_SET_ACTIVE,
    ConnectionEvent,
)
from app.models.tenant import PLATFORM_TENANT_ID
from app.models.user import User
from app.repositories.connection_repository import ConnectionRepository
from app.schemas.integration import (
    ConnectionCreateRequest,
    ConnectionHistoryItem,
    ConnectionOut,
    ConnectionUpdateRequest,
    ProviderOut,
    TestResultOut,
)
from app.schemas.user import FilterGroup
from app.secrets import decrypt_secret, encrypt_secret
from app.services.filter_translator import translate_filter
from app.workflow_engine.entity_events import emit_entity_event
from app.import_engine.sanitize import sanitize_row

logger = logging.getLogger("foundryx.integrations")

# Whitelisted filterable columns (never arbitrary attributes - the translator
# contract). Wire names are camelCase like every Resource entity.
_CONNECTION_FILTER_COLUMNS = {
    "name": Connection.name,
    "provider": Connection.provider,
    "type": Connection.type,
    "status": Connection.status,
    "lastTestedAt": Connection.last_tested_at,
    "created": Connection.created_at,
}


# The types whose name is not just the key in words; the same names as the screens
# (service_frontend connection-types.ts).
_TYPE_LABELS = {
    "llm": "LLM", "erp": "ERP", "scm": "Source control", "image_registry": "App image",
    "google_forms": "Google Forms", "autocount_servers": "AutoCount",
}


def type_label(key: str) -> str:
    """A connection type in the words people read, never the raw key."""
    return _TYPE_LABELS.get(key) or key.replace("_", " ").capitalize()


def _with_article(name: str) -> str:
    return f'{"An" if name[0] in "AEIOU" else "A"} {name}'


# The words the screens show (service_frontend connection-status.ts).
_STATUS_LABELS = {
    CONNECTION_STATUS_ACTIVE: "Connected",
    CONNECTION_STATUS_UNVERIFIED: "Unverified",
    CONNECTION_STATUS_ERROR: "Error",
}


def _zone(*names: Optional[str]) -> ZoneInfo:
    """The first usable zone name, else UTC. Never a refusal: it only decides how a time is written."""
    for name in names:
        if name:
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                continue
    return ZoneInfo("UTC")


def _dmy(value: datetime, zone: ZoneInfo) -> str:
    """"05/11/2026, 3:04 pm", as ``formatDmyDateTime`` writes it on screen."""
    at = value.astimezone(zone)
    return f"{at:%d/%m/%Y}, {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}"


def _now() -> datetime:
    # House convention since plan sprint-2/05: AWARE UTC everywhere (columns are timestamptz).
    return datetime.now(timezone.utc)


_STALE_CIPHERTEXT_MSG = (
    "Stored credentials can no longer be decrypted (the encryption key changed - "
    "e.g. FERNET_KEY was unset, so a restart rotated the ephemeral key). "
    "Re-enter the credentials and save to fix this connection."
)


def _decrypt_or_none(ciphertext: str) -> Optional[Dict[str, str]]:
    """Decrypt stored credentials; None when the key no longer matches."""
    if not ciphertext:
        return {}
    try:
        return decrypt_secret(ciphertext)
    except InvalidToken:
        return None


def _refusal(status_code: int, reason: str, group: str = "config") -> HTTPException:
    if isinstance(reason, FieldProblem):
        return FieldRefusal(status_code, f"{group}.{reason.field}", str(reason))
    return HTTPException(status_code, reason)


def _validate_provider_config(
    provider: IntegrationProvider, config: Dict, tenant_id: Optional[str] = None
) -> None:
    """S5 (sprint-5/08 review round 1) - a save-time schema check BEYOND
    `required`, for a provider that opts in. `validate_config`, when a
    provider defines one (duck-typed - not every provider needs a format
    rule beyond `required`), returns an error message or `None`; a
    non-`None` result is a 422. A `FieldProblem` also says which field is
    wrong, so the form shows it there.

    Kept GENERIC here rather than special-cased per provider: today only
    `modules.autocount.provider.AutoCountProvider` defines one (`baseUrl`'s
    scheme, previously checked only at Test time, so a bad scheme could sit
    in storage indefinitely waiting for someone to click Test), but any
    future provider gets the same save-time gate for free by defining the
    same method.
    """
    validate = getattr(provider, "validate_config", None)
    if tenant_id == PLATFORM_TENANT_ID:
        # The platform's own rows are operator-owned: a provider may relax its
        # rule for them with `validate_platform_config`.
        validate = getattr(provider, "validate_platform_config", validate)
    if validate is None:
        return
    error = validate(config)
    if error:
        raise _refusal(status.HTTP_422_UNPROCESSABLE_ENTITY, error)


def _refuse_unsafe_change(db: Session, provider: Optional[IntegrationProvider], before: Dict, after: Dict) -> None:
    """A provider's optional ``check_change``: a 409 with its reason when the
    new config would break something that works today."""
    check = getattr(provider, "check_change", None)
    reason = check(db, before, after) if check is not None else None
    if reason:
        raise _refusal(status.HTTP_409_CONFLICT, reason)


def _validate_provider_credentials(
    provider: Optional[IntegrationProvider], config: Dict, credentials: Dict
) -> None:
    """The secrets half of the same hook, on what WILL be stored."""
    validate = getattr(provider, "validate_credentials", None)
    error = validate(config, credentials) if validate else None
    if error:
        raise _refusal(status.HTTP_422_UNPROCESSABLE_ENTITY, error, "credentials")


def _saved_secrets(connection: Connection) -> Optional[List[str]]:
    """Keys of the secrets that hold a value; None = the provider does not
    check them, so nothing is said."""
    if not hasattr(get_provider(connection.provider), "validate_credentials"):
        return None
    stored = _decrypt_or_none(connection.credentials_json) or {}
    return sorted(k for k, v in stored.items() if str(v or "").strip())


def _offered_to(db: Session, provider: IntegrationProvider, tenant_id: str) -> bool:
    """A ``platform_only`` provider holds something of ours (our own app at a
    vendor): only the platform tenant is offered it, and whoever the provider's
    own optional ``also_offered_to`` names."""
    if tenant_id == PLATFORM_TENANT_ID or not getattr(provider, "platform_only", False):
        return True
    also = getattr(provider, "also_offered_to", None)
    return also is not None and also(db, tenant_id)


def _refuse_secret_in_config(provider: IntegrationProvider, config: Dict) -> None:
    """``config`` is shown again; a secret belongs in ``credentials``."""
    for f in provider.fields():
        if f.get("secret") and f["key"] in config:
            raise FieldRefusal(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f'credentials.{f["key"]}',
                f'{f["label"]} is a secret: send it in credentials.',
            )


def _changed_fields(provider: Optional[IntegrationProvider], keys: List[str]) -> List[str]:
    labels = {f["key"]: f["label"] for f in provider.fields()} if provider is not None else {}
    return [labels.get(key, key) for key in keys]


def _provider_out(p: IntegrationProvider) -> ProviderOut:
    copy_values = getattr(p, "copy_values", None)
    return ProviderOut(
        provider=p.provider,
        type=p.type,
        title=p.title,
        description=p.description,
        icon=p.icon,
        fields=p.fields(),
        testLabel=p.test_label,
        testTarget=p.test_target,
        copyValues=copy_values() if copy_values else [],
    )


def _connection_out(c: Connection) -> ConnectionOut:
    return ConnectionOut(
        id=c.id,
        tenantId=c.tenant_id,
        provider=c.provider,
        type=c.type,
        name=c.name,
        config={k: str(v) for k, v in (c.config_json or {}).items()},
        status=c.status,
        isActive=bool(c.is_active),
        lastTestedAt=c.last_tested_at,
        lastError=c.last_error,
        rateLimitPerMinute=c.rate_limit_per_minute,
        createdAt=c.created_at,
        updatedAt=c.updated_at,
    )


class IntegrationService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = ConnectionRepository(db)

    # ── catalog ──────────────────────────────────────────────────────────
    def providers(self, tenant_id: str) -> List[ProviderOut]:
        return [_provider_out(p) for p in all_providers() if _offered_to(self.db, p, tenant_id)]

    # ── connections (Resource-list contract, plan 06 D6) ─────────────────
    def list(
        self,
        tenant_id: str,
        *,
        page: int = 0,
        page_size: int = 25,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        filter_group: Optional[FilterGroup] = None,
    ) -> Tuple[List[ConnectionOut], int]:
        clause = translate_filter(filter_group, _CONNECTION_FILTER_COLUMNS)
        rows, total = self.repo.list(
            tenant_id,
            page=page,
            page_size=page_size,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_clause=clause,
            providers=self._registered_providers(),
        )
        return [_connection_out(c) for c in rows], total

    @staticmethod
    def _registered_providers() -> List[str]:
        """Provider keys the Integrations surface owns. Infrastructure rows in
        the same ``connections`` table under an unregistered provider (e.g. the
        embed ``omnichannel_shared`` connection) are deliberately excluded - the
        integrations Disconnect action would otherwise destroy them and mint a
        new connection id, invalidating every consumer's embed iframe."""
        return [p.provider for p in all_providers()]

    def get(self, tenant_id: str, connection_id: str) -> ConnectionOut:
        connection = self._get_or_404(tenant_id, connection_id)
        out = _connection_out(connection)
        out.fieldHints = self._field_hints(connection)
        out.savedSecrets = _saved_secrets(connection)
        return out

    def _field_hints(self, connection: Connection) -> Dict[str, Dict]:
        """A provider's optional per-connection hints. Cosmetic: a failure
        logs and yields none - it must never break opening the connection."""
        hints = getattr(get_provider(connection.provider), "field_hints", None)
        if hints is None:
            return {}
        try:
            # A savepoint: a failed hint query must not leave this request's
            # transaction aborted (Postgres).
            with self.db.begin_nested():
                return hints(self.db, connection) or {}
        except Exception:  # noqa: BLE001 - a hint is advisory
            logger.warning(
                "field hints failed for connection %s", connection.id, exc_info=True
            )
            return {}

    def get_at(
        self,
        tenant_id: str,
        index: int,
        *,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        filter_group: Optional[FilterGroup] = None,
    ) -> Tuple[Optional[ConnectionOut], int]:
        rows, total = self.list(
            tenant_id,
            page=max(index, 0),
            page_size=1,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=filter_group,
        )
        return (rows[0] if rows else None), total

    def export_csv(
        self,
        tenant_id: str,
        columns: List[str],
        *,
        ids: Optional[List[str]] = None,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "asc",
        filter_group: Optional[FilterGroup] = None,
        time_zones: Tuple[Optional[str], ...] = (),
    ) -> str:
        """The rows as the screen words them; times in the first usable of ``time_zones``."""
        rows, _ = self.list(
            tenant_id,
            page=0,
            page_size=100_000,
            search=search,
            sort_by=sort_by,
            sort_dir=sort_dir,
            filter_group=filter_group,
        )
        if ids:
            id_set = set(ids)
            rows = [c for c in rows if c.id in id_set]
        titles = {p.provider: p.title for p in all_providers()}
        zone = _zone(*time_zones)
        labels = {
            "name": "Name",
            "provider": "Provider",
            "type": "Type",
            "status": "Status",
            "lastTestedAt": "Last tested",
            "lastError": "Last error",
            "created": "Created",
        }

        def cell(c: ConnectionOut, col: str) -> str:
            if col == "provider":
                return titles.get(c.provider, c.provider)
            value = {
                "name": c.name,
                "type": type_label(c.type),
                "status": _STATUS_LABELS.get(c.status, c.status),
                "lastTestedAt": _dmy(c.lastTestedAt, zone) if c.lastTestedAt else "Never",
                "lastError": c.lastError,
                "created": _dmy(c.createdAt, zone),
            }.get(col)
            return "" if value is None else str(value)

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(sanitize_row(labels.get(c, c) for c in columns))
        for row in rows:
            writer.writerow(sanitize_row(cell(row, c) for c in columns))
        return buffer.getvalue()

    # ── history ──────────────────────────────────────────────────────────
    def _record(
        self, connection: Connection, action: str, actor_id: Optional[str], fields: Optional[List[str]] = None
    ) -> None:
        """In the caller's transaction: a change and its author land together."""
        self.db.add(
            ConnectionEvent(
                tenant_id=connection.tenant_id,
                connection_id=connection.id,
                action=action,
                fields_json=fields or None,
                actor_user_id=actor_id,
                created_at=_now(),
            )
        )

    def history(
        self,
        tenant_id: str,
        connection_id: str,
        *,
        page: int = 0,
        page_size: int = 25,
        search: Optional[str] = None,
        sort_by: Optional[str] = None,
        sort_dir: str = "desc",
        filter_group: Optional[FilterGroup] = None,
    ) -> Tuple[List[ConnectionHistoryItem], int]:
        connection = self._get_or_404(tenant_id, connection_id)
        who = func.coalesce(func.nullif(User.name, ""), User.email)
        columns = {"at": ConnectionEvent.created_at, "who": who, "action": ConnectionEvent.action}
        q = (
            self.db.query(ConnectionEvent, who)
            .outerjoin(User, and_(User.id == ConnectionEvent.actor_user_id, User.tenant_id == ConnectionEvent.tenant_id))
            .filter(ConnectionEvent.tenant_id == tenant_id, ConnectionEvent.connection_id == connection.id)
        )
        term = (search or "").strip()
        if term:
            named = [k for k, word in CONNECTION_ACTION_WORDS.items() if term.lower() in word.lower()]
            q = q.filter(
                or_(
                    who.icontains(term, autoescape=True),
                    cast(ConnectionEvent.fields_json, String).icontains(term, autoescape=True),
                    ConnectionEvent.action.in_(named),
                )
            )
        clause = translate_filter(filter_group, columns)
        if clause is not None:
            q = q.filter(clause)
        total = q.count()
        # A column this trail holds no value for (from, to) leaves newest first.
        order = columns.get(sort_by or "at")
        if order is not None:
            q = q.order_by(order.asc() if sort_dir == "asc" else order.desc())
        q = q.order_by(ConnectionEvent.created_at.desc(), ConnectionEvent.id.desc())
        rows = q.offset(page * page_size).limit(page_size).all()
        items = [
            ConnectionHistoryItem(
                id=event.id, at=event.created_at, who=name, action=event.action, fields=event.fields_json or []
            )
            for event, name in rows
        ]
        return items, total

    def create(
        self, tenant_id: str, req: ConnectionCreateRequest, *, actor_id: Optional[str] = None
    ) -> ConnectionOut:
        provider = get_provider(req.provider)
        if provider is None or not _offered_to(self.db, provider, tenant_id):
            raise FieldRefusal(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "provider", f'Unknown provider "{req.provider}".'
            )
        # ONE connection per TYPE per tenant (plan 06 D7) - resolution must
        # stay deterministic (which bucket does StorageService write to?).
        # Subsumes the old per-provider rule; multiple-per-provider = BL-043.
        # RELAXED for ``payment`` (AC-07-24): a tenant may hold several payment
        # connections (Stripe + Billplz) for per-project resolution; only a
        # SAME-PROVIDER duplicate is rejected (the (tenant, provider) unique).
        # RELAXED for ``llm`` too (Bi-D21 / AC-BI-03b) - agents resolve by
        # connection_id, so Anthropic + OpenAI + Gemini coexist. The exempt set
        # is shared with the DB index so the 409 and the constraint agree.
        # ``erp`` is exempt from the per-PROVIDER rule as well: the
        # ``uq_connection_tenant_provider`` index (app/models/connection.py)
        # carries ``type != 'erp'`` in its predicate because one AutoCount
        # company = one ``autocount``/``sql_database`` connection (sprint-4/13
        # D16/D17, plan 22). Mirror the index exactly - no 409 for erp.
        if provider.type == "erp":
            pass
        elif provider.type in EXEMPT_FROM_ONE_PER_TYPE:
            dup = self.repo.get_by_provider(tenant_id, provider.provider)
            if dup is not None:
                raise FieldRefusal(
                    status.HTTP_409_CONFLICT,
                    "provider",
                    f'{_with_article(provider.title)} connection ("{dup.name}") already exists '
                    "for this workspace - disconnect it first.",
                )
        else:
            existing = self.repo.get_by_type(tenant_id, provider.type)
            if existing is not None:
                raise FieldRefusal(
                    status.HTTP_409_CONFLICT,
                    "provider",
                    f'{_with_article(type_label(existing.type))} connection ("{existing.name}") already exists '
                    "for this workspace - disconnect it first.",
                )
        _refuse_secret_in_config(provider, req.config)
        _validate_provider_config(provider, dict(req.config), tenant_id)
        _refuse_unsafe_change(self.db, provider, {}, dict(req.config))
        _validate_provider_credentials(provider, req.config, req.credentials)
        connection = Connection(
            tenant_id=tenant_id,
            provider=provider.provider,
            type=provider.type,
            name=req.name,
            config_json=dict(req.config),
            credentials_json=encrypt_secret(dict(req.credentials)),
            status=CONNECTION_STATUS_UNVERIFIED,
            rate_limit_per_minute=req.rateLimitPerMinute,
        )
        self.repo.create(connection)
        self.db.flush()
        self._record(connection, CONNECTION_CONNECTED, actor_id)
        emit_entity_event(self.db, "connection", "created", connection, tenant_id=tenant_id)
        self.db.commit()
        self.db.refresh(connection)
        return _connection_out(connection)

    def _guard_not_migrating(self, tenant_id: str, connection_id: str) -> None:
        """A connection tied to a live storage migration (as source A or
        target B) is frozen against edit/delete (sprint-4/10 AC-10-14)."""
        from app.storage_migration.service import StorageMigrationService

        if StorageMigrationService(self.db).is_connection_locked(tenant_id, connection_id):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "This connection is part of a storage migration in progress and "
                "cannot be changed until it finishes.",
            )

    def update(
        self, tenant_id: str, connection_id: str, req: ConnectionUpdateRequest, *, actor_id: Optional[str] = None
    ) -> ConnectionOut:
        connection = self._get_or_404(tenant_id, connection_id)
        self._guard_not_migrating(tenant_id, connection_id)
        changes: dict = {}
        provider = get_provider(connection.provider)
        if hasattr(provider, "check_change"):
            # Two saves at once must not each check, then drop, the other. Before
            # any assignment: the refresh would put the stored value back.
            self.db.refresh(connection, with_for_update=True)
        touched: List[str] = []  # names only: a value never reaches the history
        if req.name is not None and connection.name != req.name:
            changes["name"] = {"from": connection.name, "to": req.name}
            connection.name = req.name
            touched.append("Name")
        if req.config is not None:
            # MERGE, don't replace - config is a partial PATCH field (its
            # sibling `credentials` merges too); wholesale replace would let a
            # partial body silently wipe omitted keys.
            before = connection.config_json or {}
            merged_config = {**before, **req.config}
            if provider is not None:
                _refuse_secret_in_config(provider, req.config)
                _validate_provider_config(provider, merged_config, tenant_id)
                _refuse_unsafe_change(self.db, provider, before, merged_config)
            connection.config_json = merged_config
            touched += _changed_fields(
                provider, [k for k, v in req.config.items() if str(before.get(k) or "") != str(v or "")]
            )
        if req.rateLimitPerMinute is not None:
            if req.rateLimitPerMinute != connection.rate_limit_per_minute:
                touched.append("Rate limit")
            connection.rate_limit_per_minute = req.rateLimitPerMinute
        # Write-only secrets: omitted/empty keys keep the stored values.
        if req.credentials:
            # Undecryptable stored blob (key rotated) → start fresh from the
            # incoming values rather than 500ing.
            stored = _decrypt_or_none(connection.credentials_json) or {}
            given = {k: v for k, v in req.credentials.items() if v}
            touched += _changed_fields(provider, [k for k, v in given.items() if stored.get(k) != v])
            stored.update(given)
            connection.credentials_json = encrypt_secret(stored)
        _validate_provider_credentials(
            provider, connection.config_json or {}, _decrypt_or_none(connection.credentials_json) or {}
        )
        # Config changes invalidate the last verification.
        connection.status = CONNECTION_STATUS_UNVERIFIED
        connection.last_error = None
        if touched:
            self._record(connection, CONNECTION_CHANGED, actor_id, touched)
        emit_entity_event(self.db, "connection", "updated", connection, tenant_id=tenant_id, changes=changes or None)
        self.db.commit()
        self.db.refresh(connection)
        # The form keeps the PATCH answer as its record: carry the hints too,
        # or they vanish until the next reload.
        out = _connection_out(connection)
        out.fieldHints = self._field_hints(connection)
        out.savedSecrets = _saved_secrets(connection)
        return out

    def set_active(self, tenant_id: str, connection_id: str, *, actor_id: Optional[str] = None) -> ConnectionOut:
        """Make a STORAGE connection the tenant's single active write-target
        (sprint-4/12). New uploads land here; resolve-by-type serves it. The
        partial-unique index permits only one active row per (tenant, type), so
        deactivate every other storage row of this tenant FIRST, then activate
        the target - one transaction. Blobs written under a now-retired
        connection keep resolving by key (resolve-by-id ignores is_active)."""
        connection = self._get_or_404(tenant_id, connection_id)
        if connection.type != "storage":
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Only a storage connection has an active write-target.",
            )
        self._guard_not_migrating(tenant_id, connection_id)
        if connection.status == CONNECTION_STATUS_ERROR:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Test this connection successfully before making it active.",
            )
        # Two flushes so we never hold two active storage rows at once (the
        # partial-unique index forbids it): deactivate ALL this tenant's storage
        # rows first, flush to zero-active, THEN activate the target.
        rows = (
            self.db.query(Connection)
            .filter(Connection.tenant_id == tenant_id, Connection.type == "storage")
            .all()
        )
        for row in rows:
            row.is_active = False
        self.db.flush()
        connection.is_active = True
        self._record(connection, CONNECTION_SET_ACTIVE, actor_id)
        self.db.flush()
        self.db.commit()
        self.db.refresh(connection)
        return _connection_out(connection)

    def delete(self, tenant_id: str, connection_id: str, *, actor_id: Optional[str] = None) -> None:
        connection = self._get_or_404(tenant_id, connection_id)
        self._guard_not_migrating(tenant_id, connection_id)
        check = getattr(get_provider(connection.provider), "check_disconnect", None)
        reason = check(connection.config_json or {}) if check is not None else None
        if reason:
            raise HTTPException(status.HTTP_409_CONFLICT, reason)
        self._record(connection, CONNECTION_DISCONNECTED, actor_id)
        emit_entity_event(self.db, "connection", "deleted", connection, tenant_id=tenant_id)
        self.repo.delete(connection)
        self.db.commit()

    def test(self, tenant_id: str, connection_id: str, target: Optional[str] = None) -> TestResultOut:
        connection = self._get_or_404(tenant_id, connection_id)
        provider = get_provider(connection.provider)
        if provider is None:  # provider unregistered (module uninstalled)
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Provider is not available.")
        # A provider may legitimately offer NO test (the meetings notetaker
        # account: verifying it means a real interactive sign-in). Refuse rather
        # than run something weaker and stamp the connection ACTIVE on the
        # strength of it - the row stays UNVERIFIED, which is the truth.
        if not getattr(provider, "test_label", ""):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "This connection has no test.",
            )
        credentials = _decrypt_or_none(connection.credentials_json)
        if credentials is None:
            # Key rotation made the stored secret unreadable - surface a clean,
            # actionable failure instead of a 500.
            result = TestResult(ok=False, message=_STALE_CIPHERTEXT_MSG)
        elif getattr(provider, "test_needs_context", False):
            # A provider whose test has to READ the tenant's own rows opts in
            # with this attribute (meetings' shared-calendar mode probes each
            # opted-in user's calendar). Handing the session over beats making
            # the provider open one of its own, which no test could then steer.
            result = provider.test(
                connection.config_json or {},
                credentials,
                target,
                db=self.db,
                tenant_id=tenant_id,
            )
        else:
            result = provider.test(connection.config_json or {}, credentials, target)
        checked_at = _now()
        connection.status = CONNECTION_STATUS_ACTIVE if result.ok else CONNECTION_STATUS_ERROR
        connection.last_tested_at = checked_at
        connection.last_error = None if result.ok else result.message
        self.db.commit()
        return TestResultOut(ok=result.ok, message=result.message, checkedAt=checked_at)

    def _get_or_404(self, tenant_id: str, connection_id: str) -> Connection:
        connection = self.repo.get(connection_id, tenant_id)
        # Infrastructure rows under an unregistered provider (embed
        # ``omnichannel_shared``) are not part of the Integrations surface - hide
        # them from detail/test/disconnect just as they're hidden from the list.
        if connection is None or get_provider(connection.provider) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Connection not found.")
        return connection
