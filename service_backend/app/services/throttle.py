"""Brute-force throttling for the public auth endpoints (plan 10 §5).

Dual counters (D6):
  - email: N fails per account per window → TEMP lock (never permanent - a
    hard lockout is an attacker DoS on victims). Success resets the counter.
  - ip:    N fails per client address per window → throttled until the window
    rolls over.

`ThrottleStore` is the small interface a future Redis adapter (BL-040)
implements; `DbThrottleStore` is the Postgres-backed default - auth traffic is
low-QPS and on-prem stays one-service (D5). Atomicity via row upsert + row
lock (`with_for_update`, a no-op on SQLite under tests).

The guard runs BEFORE any credential work (cheap rejection under attack) and
the 429 is deliberately distinct from the uniform 401 - locking is observable
anyway; clarity beats theater.
"""
import ipaddress
import math
from datetime import datetime, timedelta, timezone
from typing import Optional, Protocol

from fastapi import Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.auth_throttle import (
    THROTTLE_SCOPE_BUILD,
    THROTTLE_SCOPE_CHANNEL_TOKEN,
    THROTTLE_SCOPE_PAYMENT_WEBHOOK,
    THROTTLE_SCOPE_CONNECTOR,
    THROTTLE_SCOPE_CONNECTOR_CALL,
    THROTTLE_SCOPE_DOC_SHARE,
    THROTTLE_SCOPE_EMAIL,
    THROTTLE_SCOPE_EMBED,
    THROTTLE_SCOPE_FORM_PUBLIC,
    THROTTLE_SCOPE_IDEA_COMMENT_IP,
    THROTTLE_SCOPE_IDEA_COMMENT_TOKEN,
    THROTTLE_SCOPE_IDEA_FEEDBACK_LINK,
    THROTTLE_SCOPE_IDEA_FOLLOW_PHONE,
    THROTTLE_SCOPE_IDEA_PORTAL_COMMENT,
    THROTTLE_SCOPE_IDEA_PORTAL_SUBMIT,
    THROTTLE_SCOPE_IDEA_PORTAL_UPLOAD,
    THROTTLE_SCOPE_IDEA_SHARE_FILE,
    THROTTLE_SCOPE_IP,
    THROTTLE_SCOPE_LEAD_GATEWAY,
    THROTTLE_SCOPE_LEAD_GATEWAY_KEY,
    THROTTLE_SCOPE_LEAD_KEY_ADMIN,
    THROTTLE_SCOPE_DASHBOARDS_GATEWAY,
    THROTTLE_SCOPE_DASHBOARDS_GATEWAY_KEY,
    THROTTLE_SCOPE_HUB_API,
    THROTTLE_SCOPE_HUB_API_KEY,
    THROTTLE_SCOPE_PLANNER3D_GATEWAY,
    THROTTLE_SCOPE_PLANNER3D_GATEWAY_KEY,
    THROTTLE_SCOPE_PLANNER3D_PUBLIC,
    THROTTLE_SCOPE_PLANNER3D_RENDER,
    THROTTLE_SCOPE_PLANNER3D_SAVE,
    THROTTLE_SCOPE_PLANNER3D_STUDIO_GUEST,
    THROTTLE_SCOPE_PLANNER3D_STUDIO_START,
    THROTTLE_SCOPE_PORTAL,
    THROTTLE_SCOPE_PULL,
    THROTTLE_SCOPE_PULL_KEY,
    THROTTLE_SCOPE_WEBCHAT,
    AuthThrottle,
)


class Throttled(Exception):
    """Over the limit - the router translates to 429 + Retry-After."""

    def __init__(self, retry_after_seconds: int):
        super().__init__(f"throttled for {retry_after_seconds}s")
        self.retry_after_seconds = retry_after_seconds


def _now() -> datetime:
    # House convention since plan sprint-2/05: AWARE UTC everywhere (columns are timestamptz).
    return datetime.now(timezone.utc)


def _scope_policy(scope: str) -> tuple[int, timedelta, Optional[timedelta]]:
    """(max_fails, window, lock) for a scope - read at call time so tests and
    ops tune Settings without restarts."""
    if scope == THROTTLE_SCOPE_EMAIL:
        return (
            settings.throttle_email_max_fails,
            timedelta(minutes=settings.throttle_email_window_minutes),
            timedelta(minutes=settings.throttle_email_lock_minutes),
        )
    if scope == THROTTLE_SCOPE_FORM_PUBLIC:
        return (
            settings.throttle_form_public_max_fails,
            timedelta(minutes=settings.throttle_form_public_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_DOC_SHARE:
        return (
            settings.throttle_doc_share_max_fails,
            timedelta(minutes=settings.throttle_doc_share_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_PORTAL:
        return (
            settings.throttle_portal_max_fails,
            timedelta(minutes=settings.throttle_portal_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_EMBED:
        return (
            settings.throttle_embed_max_fails,
            timedelta(minutes=settings.throttle_embed_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_CONNECTOR_CALL:
        return (
            settings.throttle_connector_call_max,
            timedelta(minutes=settings.throttle_connector_call_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_CONNECTOR:
        return (
            settings.throttle_connector_max_fails,
            timedelta(minutes=settings.throttle_connector_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_WEBCHAT:
        return (
            settings.throttle_webchat_max_fails,
            timedelta(minutes=settings.throttle_webchat_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_PULL:
        return (
            settings.throttle_pull_max_fails,
            timedelta(minutes=settings.throttle_pull_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_BUILD:
        return (
            settings.throttle_build_max_fails,
            timedelta(minutes=settings.throttle_build_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_COMMENT_TOKEN:
        return (
            settings.throttle_idea_comment_token_max,
            timedelta(minutes=settings.throttle_idea_comment_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_COMMENT_IP:
        return (
            settings.throttle_idea_comment_ip_max,
            timedelta(minutes=settings.throttle_idea_comment_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_FEEDBACK_LINK:
        return (
            settings.throttle_idea_feedback_link_max_fails,
            timedelta(minutes=settings.throttle_idea_feedback_link_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    if scope == THROTTLE_SCOPE_IDEA_SHARE_FILE:
        return (
            settings.throttle_idea_share_file_max,
            timedelta(minutes=settings.throttle_idea_share_file_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_FOLLOW_PHONE:
        return (
            settings.throttle_idea_follow_phone_max,
            timedelta(minutes=settings.throttle_idea_follow_phone_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_PORTAL_SUBMIT:
        return (
            settings.throttle_idea_portal_submit_max,
            timedelta(minutes=settings.throttle_idea_portal_comment_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_PORTAL_UPLOAD:
        return (
            settings.throttle_idea_portal_upload_max,
            timedelta(minutes=settings.throttle_idea_portal_comment_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_IDEA_PORTAL_COMMENT:
        return (
            settings.throttle_idea_portal_comment_max,
            timedelta(minutes=settings.throttle_idea_portal_comment_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PAYMENT_WEBHOOK:
        return (
            settings.throttle_payment_webhook_max_fails,
            timedelta(minutes=settings.throttle_payment_webhook_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_CHANNEL_TOKEN:
        return (
            settings.throttle_channel_token_max,
            timedelta(minutes=settings.throttle_channel_token_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_LEAD_GATEWAY:
        return (
            settings.throttle_lead_gateway_max_fails,
            timedelta(minutes=settings.throttle_lead_gateway_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_LEAD_GATEWAY_KEY:
        return (
            settings.throttle_lead_gateway_key_max_requests,
            timedelta(minutes=settings.throttle_lead_gateway_key_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_LEAD_KEY_ADMIN:
        return (
            settings.throttle_lead_key_admin_max,
            timedelta(minutes=settings.throttle_lead_key_admin_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_DASHBOARDS_GATEWAY:
        return (
            settings.throttle_dashboards_gateway_max_fails,
            timedelta(minutes=settings.throttle_dashboards_gateway_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_DASHBOARDS_GATEWAY_KEY:
        return (
            settings.throttle_dashboards_gateway_key_max_requests,
            timedelta(minutes=settings.throttle_dashboards_gateway_key_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_HUB_API:
        return (
            settings.throttle_hub_api_max_fails,
            timedelta(minutes=settings.throttle_hub_api_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_HUB_API_KEY:
        return (
            settings.throttle_hub_api_key_max_requests,
            timedelta(minutes=settings.throttle_hub_api_key_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_GATEWAY:
        return (
            settings.throttle_planner3d_gateway_max_fails,
            timedelta(minutes=settings.throttle_planner3d_gateway_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_GATEWAY_KEY:
        return (
            settings.throttle_planner3d_gateway_key_max_requests,
            timedelta(minutes=settings.throttle_planner3d_gateway_key_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_PUBLIC:
        return (
            settings.throttle_planner3d_public_max_requests,
            timedelta(minutes=settings.throttle_planner3d_public_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_RENDER:
        return (
            settings.throttle_planner3d_render_max_requests,
            timedelta(minutes=settings.throttle_planner3d_render_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_SAVE:
        return (
            settings.throttle_planner3d_save_max_requests,
            timedelta(minutes=settings.throttle_planner3d_save_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_STUDIO_START:
        return (
            settings.throttle_planner3d_studio_start_max_requests,
            timedelta(minutes=settings.throttle_planner3d_studio_start_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PLANNER3D_STUDIO_GUEST:
        return (
            settings.throttle_planner3d_studio_guest_max_requests,
            timedelta(minutes=settings.throttle_planner3d_studio_guest_window_minutes),
            None,
        )
    if scope == THROTTLE_SCOPE_PULL_KEY:
        return (
            settings.throttle_pull_key_max_requests,
            timedelta(minutes=settings.throttle_pull_key_window_minutes),
            None,  # over-limit throttles until the window rolls over (like IP)
        )
    return (
        settings.throttle_ip_max_fails,
        timedelta(minutes=settings.throttle_ip_window_minutes),
        None,  # IP over-limit throttles until the window rolls over
    )


class ThrottleStore(Protocol):
    """Counter backend. Small on purpose - the Redis impl (BL-040) is one file."""

    def check(self, scope: str, key: str) -> Optional[int]:
        """None = allowed; int = seconds until the caller may retry."""
        ...

    def record_failure(self, scope: str, key: str) -> None: ...

    def take(self, scope: str, key: str, *, limit: Optional[int] = None) -> Optional[int]:
        """Check and record in one step: None = allowed and counted; int = refused, not counted. ``limit`` (at least 1)
        replaces the scope's own number of requests."""
        ...

    def reset(self, scope: str, key: str) -> None: ...


class DbThrottleStore:
    def __init__(self, db: Session):
        self.db = db

    def _get(self, scope: str, key: str, *, for_update: bool = False) -> Optional[AuthThrottle]:
        q = self.db.query(AuthThrottle).filter(
            AuthThrottle.scope == scope, AuthThrottle.key == key
        )
        if for_update:
            q = q.with_for_update().populate_existing()
        return q.first()

    def check(self, scope: str, key: str) -> Optional[int]:
        return self._retry_after(self._get(scope, key), _now())

    def take(self, scope: str, key: str, *, limit: Optional[int] = None) -> Optional[int]:
        """``check`` then ``record_failure`` lets requests of the same moment all pass before the first is counted;
        here the row stays locked from the check to the count."""
        now = _now()
        row = self._get(scope, key, for_update=True)
        if row is None:
            self.db.add(AuthThrottle(scope=scope, key=key, window_start=now, fail_count=1))
            try:
                self.db.commit()
                return None
            except IntegrityError:
                self.db.rollback()  # another request made the row first: count on that one
                row = self._get(scope, key, for_update=True)
        retry = self._retry_after(row, now, limit)
        if retry is not None or row is None:
            self.db.rollback()  # gives the row back
            return retry
        self._bump(row, now, *_scope_policy(scope))
        return None

    @staticmethod
    def _retry_after(row: Optional[AuthThrottle], now: datetime, limit: Optional[int] = None) -> Optional[int]:
        if row is None:
            return None
        if row.locked_until is not None and row.locked_until > now:
            return math.ceil((row.locked_until - now).total_seconds())
        max_fails, window, _lock = _scope_policy(row.scope)
        window_end = row.window_start + window
        if window_end <= now:
            return None  # stale window - counters no longer apply
        if row.fail_count >= (max_fails if limit is None else limit):
            return math.ceil((window_end - now).total_seconds())
        return None

    def record_failure(self, scope: str, key: str) -> None:
        now = _now()
        max_fails, window, lock = _scope_policy(scope)
        row = self._get(scope, key, for_update=True)
        if row is None:
            row = AuthThrottle(scope=scope, key=key, window_start=now, fail_count=1)
            self.db.add(row)
            try:
                self.db.commit()
            except IntegrityError:
                # Concurrent first-failure race - retry against the winner's row.
                self.db.rollback()
                row = self._get(scope, key, for_update=True)
                if row is None:  # pragma: no cover - row vanished between statements
                    return
                self._bump(row, now, max_fails, window, lock)
            else:
                return
        else:
            self._bump(row, now, max_fails, window, lock)

    def _bump(
        self,
        row: AuthThrottle,
        now: datetime,
        max_fails: int,
        window: timedelta,
        lock: Optional[timedelta],
    ) -> None:
        if row.window_start + window <= now:
            # New window - start over (also clears an expired lock).
            row.window_start = now
            row.fail_count = 1
            row.locked_until = None
        else:
            row.fail_count += 1
        if lock is not None and row.fail_count >= max_fails:
            row.locked_until = now + lock
        self.db.add(row)
        self.db.commit()

    def reset(self, scope: str, key: str) -> None:
        self.db.query(AuthThrottle).filter(
            AuthThrottle.scope == scope, AuthThrottle.key == key
        ).delete(synchronize_session=False)
        self.db.commit()


def prune_stale(db: Session) -> int:
    """Housekeeping - drop rows whose window AND lock are long past. Piggybacks
    the email-dispatcher housekeeping pass (plan 10 §5)."""
    horizon = _now() - timedelta(
        minutes=2
        * max(
            settings.throttle_email_window_minutes,
            settings.throttle_ip_window_minutes,
            settings.throttle_email_lock_minutes,
            settings.throttle_idea_portal_comment_window_minutes,
        )
    )
    deleted = (
        db.query(AuthThrottle)
        .filter(
            AuthThrottle.window_start < horizon,
            (AuthThrottle.locked_until.is_(None)) | (AuthThrottle.locked_until < horizon),
        )
        .delete(synchronize_session=False)
    )
    db.commit()
    return deleted


# ── request-level helpers (used by the auth router) ──────────────────────────


def _parse_networks(raw: str) -> Optional[list]:
    """`trusted_proxies` CSV -> networks. Any invalid entry = None (trust
    nobody): a typo must fail closed, never widen trust."""
    try:
        return [ipaddress.ip_network(p.strip(), strict=False)
                for p in (raw or "").split(",") if p.strip()]
    except ValueError:
        return None


def _parse_ip(value: str):
    try:
        addr = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    # ::ffff:10.0.0.1 is 10.0.0.1 - one key, and it matches IPv4 ranges.
    return getattr(addr, "ipv4_mapped", None) or addr


def client_ip(request: Request) -> str:
    """The caller's address, for throttle keys and IP allowlists.

    X-Forwarded-For is honored only when `trust_proxy_headers` is on AND the
    socket peer is a configured trusted proxy (`trusted_proxies`, empty =
    nobody). The chain is then walked RIGHT to left, skipping trusted hops, and
    the first untrusted hop wins: everything left of it was written by the
    client and is forgeable (issue #118 - the old first-hop read let any caller
    claim an allowlisted IP or mint a fresh throttle bucket per request)."""
    peer = request.client.host if request.client else None
    if peer is None:
        return "unknown"
    if not settings.trust_proxy_headers:
        return peer
    networks = _parse_networks(settings.trusted_proxies)
    if not networks:
        return peer

    def trusted(addr) -> bool:
        return any(addr in net for net in networks if net.version == addr.version)

    peer_addr = _parse_ip(peer)
    if peer_addr is None or not trusted(peer_addr):
        return peer if peer_addr is None else str(peer_addr)
    # Every header line, in order: a forged first line must not hide a proxy's
    # own line appended after it.
    raw = ",".join(request.headers.getlist("x-forwarded-for"))
    hops = [h.strip() for h in raw.split(",")]
    resolved = peer
    for hop in reversed([h for h in hops if h]):
        addr = _parse_ip(hop)
        if addr is None:
            # Junk can only sit on the client side of the chain: keep the last
            # address a trusted proxy vouched for, never key on the junk.
            return resolved
        resolved = str(addr)
        if not trusted(addr):
            return resolved
    return resolved


def normalize_email(email: str) -> str:
    return email.strip().lower()


class ThrottleService:
    """Orchestrates the dual check for the auth endpoints. Check order: IP
    first (cheapest, broadest), then email (login only)."""

    def __init__(self, db: Session, store: Optional[ThrottleStore] = None):
        self.store: ThrottleStore = store or DbThrottleStore(db)

    def enforce(self, *, ip: str, email: Optional[str] = None) -> None:
        retry = self.store.check(THROTTLE_SCOPE_IP, ip)
        if retry is None and email is not None:
            retry = self.store.check(THROTTLE_SCOPE_EMAIL, normalize_email(email))
        if retry is not None:
            raise Throttled(retry)

    def record_login_failure(self, *, ip: str, email: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IP, ip)
        self.store.record_failure(THROTTLE_SCOPE_EMAIL, normalize_email(email))

    def record_ip_attempt(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IP, ip)

    def reset_email(self, email: str) -> None:
        self.store.reset(THROTTLE_SCOPE_EMAIL, normalize_email(email))

    # ---- public form submissions (own bucket, plan sprint-3/02 D12) ----

    def enforce_form_public(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_FORM_PUBLIC, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_form_public(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_FORM_PUBLIC, ip)

    # ---- public document-share access (own bucket, plan sprint-3/05 D6) ----

    def enforce_doc_share(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_DOC_SHARE, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_doc_share(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_DOC_SHARE, ip)

    # ---- Profile Portal auth (own bucket, sprint-4/06 slice 0a, AC-06-16) ----

    def enforce_portal(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PORTAL, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_portal(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PORTAL, ip)

    # ---- omnichannel embed session exchange (own bucket, sprint-4/11H AC-11H-08) ----

    def enforce_embed(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_EMBED, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_embed(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_EMBED, ip)

    # ---- Claude connector OAuth (own bucket, plan sprint-4/19) ----

    def enforce_connector(self, *, key: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_CONNECTOR, key)
        if retry is not None:
            raise Throttled(retry)

    def record_connector(self, *, key: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_CONNECTOR, key)

    def enforce_connector_call(self, *, grant_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_CONNECTOR_CALL, grant_id)
        if retry is not None:
            raise Throttled(retry)

    def record_connector_call(self, *, grant_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_CONNECTOR_CALL, grant_id)

    # ---- omnichannel web chat public visitor API (own bucket, plan
    # sprint-4/34 / A7b S2, AC-WEB-30, D-A7B-22) ----
    #
    # TWO independent key namespaces inside the ONE scope: `ip:<ip>` (the
    # cheap, zero-DB-dependent gate checked first on every request) and
    # `v:<visitorId>` (checked on `POST /messages` ONLY, after Bearer
    # verification resolves the visitor id - review round 1, N6: the session
    # endpoint has no verified visitor id to key on at the point it
    # throttles, so it checks the IP namespace alone). Either tripping
    # refuses the request - a single abusive visitor id is caught on ITS OWN
    # counter without waiting for a whole office's shared IP budget to
    # exhaust, and a single IP minting fresh visitor ids to dodge the visitor
    # bucket still trips the IP bucket.

    def enforce_webchat(self, *, ip: Optional[str] = None, visitor_id: Optional[str] = None) -> None:
        """Either or both of `ip`/`visitor_id` may be checked in one call -
        callers pass `ip` alone BEFORE a visitor id is known (session start,
        pre-token-verify) and `visitor_id` alone for a SECOND, later check
        once Bearer verification resolves it (avoids double-counting the IP
        bucket per request)."""
        retry = self.store.check(THROTTLE_SCOPE_WEBCHAT, f"ip:{ip}") if ip else None
        if retry is None and visitor_id:
            retry = self.store.check(THROTTLE_SCOPE_WEBCHAT, f"v:{visitor_id}")
        if retry is not None:
            raise Throttled(retry)

    def record_webchat(self, *, ip: Optional[str] = None, visitor_id: Optional[str] = None) -> None:
        if ip:
            self.store.record_failure(THROTTLE_SCOPE_WEBCHAT, f"ip:{ip}")
        if visitor_id:
            self.store.record_failure(THROTTLE_SCOPE_WEBCHAT, f"v:{visitor_id}")

    # ---- AutoCount pull gateway (own bucket, sprint-5/10 S4, AC-10-35) ----

    def enforce_pull(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PULL, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_pull_failure(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PULL, ip)

    # ---- AutoCount pull gateway - per-KEY request budget (own bucket,
    # sprint-5/10 S4 security round 1, MEDIUM 4; additive to AC-10-35) ----

    def enforce_pull_key(self, *, key_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PULL_KEY, key_id)
        if retry is not None:
            raise Throttled(retry)

    def record_pull_key_request(self, *, key_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PULL_KEY, key_id)

    # ---- Lead Capture gateway (own buckets, plan 64 AC-64-72) ----

    def enforce_lead_gateway(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_LEAD_GATEWAY, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_lead_gateway_failure(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_LEAD_GATEWAY, ip)

    def enforce_lead_gateway_key(self, *, key_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_LEAD_GATEWAY_KEY, key_id)
        if retry is not None:
            raise Throttled(retry)

    def record_lead_gateway_key_request(self, *, key_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_LEAD_GATEWAY_KEY, key_id)

    def enforce_lead_key_admin(self, *, tenant_id: str) -> None:
        """FOSS-28: check THEN count one gateway key create / revoke."""
        retry = self.store.check(THROTTLE_SCOPE_LEAD_KEY_ADMIN, tenant_id)
        if retry is not None:
            raise Throttled(retry)
        self.store.record_failure(THROTTLE_SCOPE_LEAD_KEY_ADMIN, tenant_id)

    # ---- Planner 3D gateway (own buckets, lane PLANNER-3D-S1) ----

    def enforce_dashboards_gateway(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_DASHBOARDS_GATEWAY, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_dashboards_gateway_failure(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_DASHBOARDS_GATEWAY, ip)

    def enforce_dashboards_gateway_key(self, *, key_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_DASHBOARDS_GATEWAY_KEY, key_id)
        if retry is not None:
            raise Throttled(retry)

    def record_dashboards_gateway_key_request(self, *, key_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_DASHBOARDS_GATEWAY_KEY, key_id)

    def enforce_planner3d_gateway(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_GATEWAY, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_gateway_failure(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_GATEWAY, ip)

    def enforce_planner3d_gateway_key(self, *, key_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_GATEWAY_KEY, key_id)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_gateway_key_request(self, *, key_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_GATEWAY_KEY, key_id)

    # ---- Public bathroom planner (own bucket, PLANNER-3D-PUBLIC-S1) ----

    def enforce_planner3d_public(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_PUBLIC, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_public_request(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_PUBLIC, ip)

    def enforce_planner3d_save(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_SAVE, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_save(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_SAVE, ip)

    def take_planner3d_studio_start(self, *, ip: str, limit: int) -> None:
        retry = self.store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, ip, limit=limit)
        if retry is not None:
            raise Throttled(retry)

    def enforce_planner3d_studio_no_page(self, *, ip: str) -> None:
        """The one count of a connection's starts for codes that open no page; asked before the code is looked up."""
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, f"no-page:{ip}")
        if retry is not None:
            raise Throttled(retry)

    def take_planner3d_studio_no_page(self, *, ip: str) -> None:
        retry = self.store.take(THROTTLE_SCOPE_PLANNER3D_STUDIO_START, f"no-page:{ip}")
        if retry is not None:
            raise Throttled(retry)

    def enforce_planner3d_studio_guest(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_STUDIO_GUEST, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_studio_guest(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_STUDIO_GUEST, ip)

    def enforce_planner3d_render(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PLANNER3D_RENDER, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_planner3d_render(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PLANNER3D_RENDER, ip)

    # ---- Omnichannel replace-token (own bucket, plan 42) ----

    def enforce_channel_token(self, *, channel_id: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_CHANNEL_TOKEN, channel_id)
        if retry is not None:
            raise Throttled(retry)

    def record_channel_token(self, *, channel_id: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_CHANNEL_TOKEN, channel_id)

    # ---- public payment webhook receiver (own bucket, FOSS-23) ----

    def enforce_payment_webhook(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_PAYMENT_WEBHOOK, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_payment_webhook_rejected(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_PAYMENT_WEBHOOK, ip)

    # ---- Ideation BR build write-back gateway (own bucket, AC-STB-16) ----

    def enforce_build(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_BUILD, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_build_failure(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_BUILD, ip)

    # ---- Ideation public status-page comments (own buckets, plan 19 AC-19-30) ----

    def enforce_idea_comment(self, *, ip: str, token_key: str) -> None:
        """``token_key`` = sha256 hex of the status token (never the raw token)."""
        retry = self.store.check(THROTTLE_SCOPE_IDEA_COMMENT_TOKEN, token_key)
        if retry is None:
            retry = self.store.check(THROTTLE_SCOPE_IDEA_COMMENT_IP, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_comment(self, *, ip: str, token_key: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_COMMENT_TOKEN, token_key)
        self.store.record_failure(THROTTLE_SCOPE_IDEA_COMMENT_IP, ip)

    # ---- Ideation idea portal (own buckets, lane IDEA-PORTAL) ----

    def enforce_idea_portal_comment(self, *, principal_key: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_IDEA_PORTAL_COMMENT, principal_key)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_portal_comment(self, *, principal_key: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_PORTAL_COMMENT, principal_key)

    def enforce_idea_feedback_link(self, *, ip: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_IDEA_FEEDBACK_LINK, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_feedback_link(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_FEEDBACK_LINK, ip)

    def enforce_idea_follow_phone(self, *, ip: str, phone_key: str) -> None:
        """Share-link phone step (lane FEEDBACK-SUBSCRIBE): over the limit for
        the IP OR the phone -> ``Throttled``."""
        for key in (f"ip:{ip}", f"phone:{phone_key}"):
            retry = self.store.check(THROTTLE_SCOPE_IDEA_FOLLOW_PHONE, key)
            if retry is not None:
                raise Throttled(retry)

    def record_idea_follow_phone(self, *, ip: str, phone_key: str) -> None:
        for key in (f"ip:{ip}", f"phone:{phone_key}"):
            self.store.record_failure(THROTTLE_SCOPE_IDEA_FOLLOW_PHONE, key)

    def enforce_idea_share_file(self, *, ip: str) -> None:
        """A file read through a share link (lane FEEDBACK-IMAGE-PREVIEW)."""
        retry = self.store.check(THROTTLE_SCOPE_IDEA_SHARE_FILE, ip)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_share_file(self, *, ip: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_SHARE_FILE, ip)

    def enforce_idea_portal_upload(self, *, principal_key: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_IDEA_PORTAL_UPLOAD, principal_key)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_portal_upload(self, *, principal_key: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_PORTAL_UPLOAD, principal_key)

    def enforce_idea_portal_submit(self, *, principal_key: str) -> None:
        retry = self.store.check(THROTTLE_SCOPE_IDEA_PORTAL_SUBMIT, principal_key)
        if retry is not None:
            raise Throttled(retry)

    def record_idea_portal_submit(self, *, principal_key: str) -> None:
        self.store.record_failure(THROTTLE_SCOPE_IDEA_PORTAL_SUBMIT, principal_key)
