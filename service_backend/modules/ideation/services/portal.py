"""Idea portal (lane IDEA-PORTAL) - the signed-in Canny-style portal.

Plan + contract: ``documentation/plans/sprint-5/idea-portal/``
(``acceptance-criteria.md`` AC-P-xx, ``behaviour-card.md`` Q1..Q5).

WHO (owner answers 13 Oct, Q1): staff only - salespeople and office staff.
Dealers / WhatsApp contacts can NOT sign in. Every portal request carries a
PORTAL token: a JWT signed with a key DERIVED from ``settings.jwt_secret``
(HMAC, own label) and carrying its own ``aud`` - so a portal token can never
authenticate a staff endpoint and a core JWT can never authenticate the
portal. Two exchanges mint one, each tenant-bound by its own credential:

- ``staff`` - a shared-service user (core login) holding ``ideation.ideas.view``;
- ``crm``   - a Sorento CRM user arriving through the ideation embed SSO (the
              embed token's ``sub``/``name``/``phone``/product scope).

Managers (``can_manage``) may hide an idea from the portal (Q5), edit its
changelog note (Q3) and delete anyone's comment: shared-service staff holding
``ideation.triage.manage``; a CRM user only when the host sent
``ideas_manage=true``.

Every resolve re-checks liveness (tenant sign-in, ideation module ACTIVE, the
user still active with the view permission / the embed connection still
active), so suspending a tenant or disabling the module kills live portal
sessions on the next request.

WHAT (visibility, AC-P-10/11): tenant-scoped; never draft (``is_initial``),
``is_test`` (except a contact's own test items on their own personal board,
lane FEEDBACK-TEST-BOARD-LINK; never in the changelog) or merged children (a merged child's page resolves to its
survivor, scoped by the child's own tenant); ``portal_hidden`` ideas only for
managers and their own submitter; a product-scoped embed connection sees only its
product. Off-ramp statuses (``is_archived`` and not mapped) are left out of the
roadmap and only listed with ``includeClosed``.

Roadmap columns (Q2) are a code default keyed on the PLATFORM status keys (a
tenant fork copies keys verbatim); a status outside the map that is neither
initial nor archived gets its OWN column at its sort position, so nothing ever
disappears when a tenant adds a status.
"""
import hashlib
import hmac
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

import jwt
from jwt import PyJWTError
from fastapi import HTTPException
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.models.catalog import Product
from app.models.status import Status
from app.models.tenant import Tenant
from app.models.user import User

from ..models import (
    Idea,
    IdeaActivity,
    IdeaAttachment,
    IdeaComment,
    IdeaCommentLike,
    IdeaStatusEvent,
    IdeaVote,
)
from . import followers, history
from .history import HistoryActor
from .attachments import IdeaAttachmentService
from .comments import AUTHOR_CONTACT, AUTHOR_EMBED, AUTHOR_USER, CommentViewer, IdeaCommentService
from .ownership import SubmitterIdentity, owned_filter
from .public_status import PublicIdeaStatusService, project_first_name
from .statuses import IDEA_ENTITY
from .numbering import display_idea_number, stored_idea_number

PORTAL_TYP = "idea_portal"
PORTAL_AUD = "ideation-portal"
# Security review: the staff token is bound to the staff login on the client
# and re-checked per request; the CRM token lives in iframe memory and is
# re-exchanged on every load, so it stays close to the embed token's own TTL.
# A contact token (lane PUBLIC-IDEAS-BOARD) lives in page memory and is
# re-exchanged from the personal link on every load; the link itself is
# re-checked on every request, so cancelling it ends the session at once.
PORTAL_TTL = {"staff": timedelta(hours=12), "crm": timedelta(hours=2), "contact": timedelta(hours=2)}
ROADMAP_COLUMN_CAP = 100
CHANGELOG_CAP = 200

KIND_STAFF = "staff"
KIND_CRM = "crm"
# A dealer / WhatsApp contact opening the portal through a personal feedback
# link (lane PUBLIC-IDEAS-BOARD, owner 15 Nov) - view, upvote, comment; never
# submit or manage. "Dealer" is the label the portal already gives a contact
# voter (``voters`` below).
KIND_CONTACT = "contact"
DEALER_ROLE = "Dealer"
ROLE_BY_KIND = {KIND_STAFF: "Staff", KIND_CRM: "Staff", KIND_CONTACT: DEALER_ROLE}
STAFF_ROLE = "Staff"
# Lane FEEDBACK-SUBSCRIBE: anyone opening one item's read-only share link. Never
# in ``ROLE_BY_KIND`` on purpose: no portal token is ever minted for it, so a
# token claiming this kind is refused by ``resolve_portal_token``.
KIND_SHARE = "share"
SHARE_ROLE = "Visitor"

VIEW_PERMISSION = "ideation.ideas.view"
MANAGE_PERMISSION = "ideation.triage.manage"

# (column key, title, colour, platform status keys) - Q2.
DEFAULT_COLUMNS: Tuple[Tuple[str, str, str, Tuple[str, ...]], ...] = (
    ("under_review", "Under review", "blue", ("captured", "triaged")),
    ("planned", "Planned", "violet", ("linked",)),
    ("in_progress", "In progress", "amber", ("building",)),
    ("complete", "Complete", "green", ("delivered", "closed")),
)
_KEY_TO_COLUMN = {k: col for col, _t, _c, keys in DEFAULT_COLUMNS for k in keys}
CLOSED_COLUMN = "closed"
CHANGELOG_STATUS_KEYS = ("delivered",)

# IDEA-CORE fields (owner ruling 13 Oct; PR #124 0017_ideation_canny_fields):
# desired_outcome / current_workaround TEXT, use_cases JSON list[str]. Read
# defensively: the column once IDEA-CORE ships it, else the captured_json
# answer, else null. use_cases is ALWAYS a list on the wire.
CORE_FIELDS = (
    ("desiredOutcome", "desired_outcome"),
    ("useCases", "use_cases"),
    ("currentWorkaround", "current_workaround"),
)

MAX_PAGE_SIZE = 100

# Owner ruling (b), strict: on an item a dealer (contact principal) did not
# create, these keys never leave the server. Cards drop the submitter/product
# keys; the item page additionally drops the free text and the submitter name.
WITHHELD_CARD_KEYS = ("submittedAt", "productName")
WITHHELD_DETAIL_KEYS = WITHHELD_CARD_KEYS + (
    "problem", "desiredOutcome", "useCases", "currentWorkaround", "submitterFirstName",
    "attachments",
)
# Where the board serves a file (the manifest mounts the portal router here).
PORTAL_CONTENT_PREFIX = "/portal/ideas"


def share_content_prefix(token: str) -> str:
    """Where a share link's page reads its files: the token-checked share route
    (the share page has no portal session to send)."""
    from urllib.parse import quote

    return f"{PORTAL_CONTENT_PREFIX}/shared/{quote(token, safe='')}"


def as_use_case_list(value: Any) -> Optional[List[str]]:
    """``use_cases`` as a list of non-empty strings (IDEA-CORE stores JSON
    list[str]; a textarea / older captured answer is one use case per line,
    list markers stripped). ``None`` when there are none."""
    if value is None:
        return None
    items = value if isinstance(value, list) else str(value).splitlines()
    out = []
    for item in items:
        text = str(item).strip().lstrip("-*\u2022").strip()
        if text:
            out.append(text)
    return out or None


class PortalError(Exception):
    """A typed refusal - the router emits ``{error:{code,message}}``."""

    def __init__(self, status_code: int, code: str, message: str, retry_after: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _unauthorized() -> PortalError:
    return PortalError(401, "unauthorized", "Sign in to continue.")


def _not_found() -> PortalError:
    return PortalError(404, "not_found", "Feedback not found.")


TEST_NOT_SHAREABLE = "Test items cannot be shared."
TEST_NOT_FOLLOWABLE = "Test items cannot be followed."


def _forbidden() -> PortalError:
    return PortalError(403, "forbidden", "Only managers can change this.")


def _now() -> datetime:
    return datetime.now(timezone.utc)



# ── principal + token ─────────────────────────────────────────────────────────


@dataclass
class PortalPrincipal:
    tenant_id: str
    kind: str
    subject: str
    name: Optional[str] = None
    product_id: Optional[str] = None
    phone: Optional[str] = None
    connection_id: Optional[str] = None
    can_manage: bool = False
    # kind=contact: the personal link row the session was minted from.
    link_id: Optional[str] = None

    @property
    def role(self) -> str:
        return ROLE_BY_KIND.get(self.kind, SHARE_ROLE)

    @property
    def voter_id(self) -> str:
        """One namespace per kind. Staff = the bare user id and crm =
        ``embed-user:<sub>`` - the SAME ids the operator board and the embed
        iframe already vote with, so a person's vote is one vote everywhere."""
        if self.kind == KIND_STAFF:
            return self.subject
        if self.kind == KIND_CONTACT:
            # The bare contact id: the SAME voter id the WhatsApp intake upvote
            # uses, so a dealer has one vote per item everywhere.
            return self.subject
        if self.kind == KIND_SHARE:
            # Matches no vote / like / comment author: the share view is read-only.
            return f"share:{self.subject}"
        return f"embed-user:{self.subject}"

    @property
    def identity(self) -> SubmitterIdentity:
        return SubmitterIdentity(
            crm_user_id=self.subject if self.kind == KIND_CRM else None, phone=self.phone
        )

    @property
    def comment_kind(self) -> str:
        if self.kind == KIND_CONTACT:
            return AUTHOR_CONTACT
        return AUTHOR_USER if self.kind == KIND_STAFF else AUTHOR_EMBED

    @property
    def viewer(self) -> CommentViewer:
        return CommentViewer(kind=self.comment_kind, id=self.voter_id, can_moderate=self.can_manage)


def _signing_key() -> str:
    return hmac.new(
        settings.jwt_secret.encode("utf-8"), b"ideation-portal-token-v1", hashlib.sha256
    ).hexdigest()


def mint_portal_token(p: PortalPrincipal, extra: Optional[Dict[str, Any]] = None) -> str:
    now = _now()
    claims: Dict[str, Any] = dict(extra or {})
    claims.update({
        "typ": PORTAL_TYP,
        "aud": PORTAL_AUD,
        "tenant_id": p.tenant_id,
        "kind": p.kind,
        "sub": p.subject,
        "pid": p.product_id,
        "cid": p.connection_id,
        "lid": p.link_id,
        "iat": int(now.timestamp()),
        "exp": int((now + PORTAL_TTL[p.kind]).timestamp()),
    })
    return jwt.encode(claims, _signing_key(), algorithm="HS256")


first_name = project_first_name


def _module_active(db: Session, tenant_id: str) -> bool:
    from app.repositories.module_repository import ModuleRepository

    return ModuleRepository(db).is_active(tenant_id, "ideation")


def _can_manage_staff(user: User) -> bool:
    from app.dependencies import effective_permission_keys

    return MANAGE_PERMISSION in effective_permission_keys(user)


def _tenant_ok(db: Session, tenant_id: str) -> bool:
    tenant = db.query(Tenant).filter(Tenant.id == tenant_id).first()
    return tenant is not None and tenant.signin_allowed and _module_active(db, tenant_id)


def _staff_user(db: Session, tenant_id: str, user_id: str) -> Optional[User]:
    from app.dependencies import effective_permission_keys
    from app.models.user import UserStatus
    from app.repositories.user_repository import UserRepository

    user = UserRepository(db).get_by_id(user_id, tenant_id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        return None
    if VIEW_PERMISSION not in effective_permission_keys(user):
        return None
    return user


def resolve_portal_token(db: Session, token: str) -> PortalPrincipal:
    try:
        # ``iat`` is informational (python-jose never refused a future one);
        # PyJWT's zero-leeway check would 401 a token from a host a second ahead.
        claims = jwt.decode(
            token, _signing_key(), algorithms=["HS256"], audience=PORTAL_AUD, options={"verify_iat": False}
        )
    except PyJWTError:
        raise _unauthorized()
    if claims.get("typ") != PORTAL_TYP:
        raise _unauthorized()
    tenant_id, kind, sub = claims.get("tenant_id"), claims.get("kind"), claims.get("sub")
    if not tenant_id or not sub or kind not in ROLE_BY_KIND:
        raise _unauthorized()
    if not _tenant_ok(db, tenant_id):
        raise _unauthorized()

    p = PortalPrincipal(tenant_id=tenant_id, kind=kind, subject=sub, product_id=claims.get("pid"))
    if kind == KIND_STAFF:
        user = _staff_user(db, tenant_id, sub)
        if user is None:
            raise _unauthorized()
        p.name = first_name(user.name) or "Staff"
        p.can_manage = _can_manage_staff(user)
    elif kind == KIND_CONTACT:
        from .feedback_links import resolve_link_by_id

        resolved = resolve_link_by_id(db, tenant_id, claims.get("lid") or "")
        if resolved is None or resolved[1].id != sub:
            raise _unauthorized()
        _link, contact = resolved
        p.link_id = _link.id
        # The link row decides the product (lane SS-MULTI-PRODUCT-BOARD),
        # re-read per request like the link itself.
        p.product_id = _link.product_id
        p.name = first_name(contact.first_name)
        p.phone = contact.phone
    else:
        from ..models import EmbedConnection

        conn = (
            db.query(EmbedConnection)
            .filter(
                EmbedConnection.connection_id == claims.get("cid"),
                EmbedConnection.tenant_id == tenant_id,
            )
            .first()
        )
        if conn is None or not conn.is_active:
            raise _unauthorized()
        p.connection_id = conn.connection_id
        p.product_id = conn.product_id
        # The CRM user's name/phone ride the token (signed by us at exchange).
        p.name = claims.get("nm") or "Staff"
        p.phone = claims.get("ph")
        p.can_manage = claims.get("mg") is True
    return p


def share_principal(db: Session, token: str) -> Tuple[PortalPrincipal, str]:
    """``(read-only principal, idea id)`` for a live share link (lane
    FEEDBACK-SUBSCRIBE), else a uniform 404. Scoped to the link's own tenant
    and the item's product; the tenant must be active with the module on."""
    from .share_links import resolve_share

    resolved = resolve_share(db, token)
    if resolved is None:
        raise _not_found()
    link, idea = resolved
    if not _tenant_ok(db, link.tenant_id):
        raise _not_found()
    p = PortalPrincipal(
        tenant_id=link.tenant_id,
        kind=KIND_SHARE,
        subject=link.id,
        product_id=idea.product_id,
    )
    return p, idea.id


# ── sessions ──────────────────────────────────────────────────────────────────


def _session_out(
    db: Session, p: PortalPrincipal, extra: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    return {"token": mint_portal_token(p, extra), "principal": principal_out(p, db)}


def board_brand(db: Session, tenant_id: str, product_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """The product's look on its feedback board (lane SS-MULTI-PRODUCT-BOARD):
    ``{name, color}`` from the product's delivery settings, read with the
    principal's OWN tenant. ``None`` (= the shared-service default look) for an
    unscoped board or a product with neither a colour nor a name."""
    if not product_id:
        return None
    from ..models import ProductDelivery

    row = (
        db.query(ProductDelivery)
        .filter(ProductDelivery.tenant_id == tenant_id, ProductDelivery.product_id == product_id)
        .first()
    )
    if row is None or not (row.board_color or row.board_name):
        return None
    return {"name": row.board_name, "color": row.board_color}


def principal_out(p: PortalPrincipal, db: Optional[Session] = None) -> Dict[str, Any]:
    return {
        "kind": p.kind,
        "name": p.name,
        "role": p.role,
        "productId": p.product_id,
        "canManage": p.can_manage,
        "brand": board_brand(db, p.tenant_id, p.product_id) if db is not None else None,
    }


def session_for_staff(db: Session, user: User, *, impersonating: bool = False) -> Dict[str, Any]:
    """Security review #1: never while impersonating - a portal token minted as
    the target would attribute the admin's votes/comments to the target and
    outlive the impersonation session."""
    if impersonating:
        raise PortalError(403, "impersonating", "Stop impersonating to open the feedback portal.")
    if not _tenant_ok(db, user.tenant_id):
        raise PortalError(403, "module_inactive", "Feedback is not available.")
    if _staff_user(db, user.tenant_id, user.id) is None:
        raise PortalError(403, "forbidden", "You do not have access to feedback.")
    p = PortalPrincipal(
        tenant_id=user.tenant_id,
        kind=KIND_STAFF,
        subject=user.id,
        name=first_name(user.name) or "Staff",
        can_manage=_can_manage_staff(user),
    )
    return _session_out(db, p)


def session_for_embed(db: Session, embed_token: str) -> Dict[str, Any]:
    from .embed import IdeationEmbedError, resolve_embed_token

    try:
        ep = resolve_embed_token(db, embed_token)
    except IdeationEmbedError:
        raise _unauthorized()
    sub = (ep.sub or "").strip()
    if not sub or not _tenant_ok(db, ep.tenant_id):
        raise _unauthorized()
    name = first_name(ep.name) or "Staff"
    p = PortalPrincipal(
        tenant_id=ep.tenant_id,
        kind=KIND_CRM,
        subject=sub,
        name=name,
        product_id=ep.product_id,
        phone=ep.phone,
        connection_id=ep.connection_id,
        # Security review: manager rights only when the host EXPLICITLY sends
        # ideas_manage=true (a host that never sends the claim gets
        # non-managers - moderation is never a silent default).
        can_manage=ep.ideas_manage is True,
    )
    return _session_out(db, p, extra={"nm": name, "ph": ep.phone, "mg": ep.ideas_manage is True})


def session_for_link(db: Session, token: str, *, ip: str) -> Dict[str, Any]:
    """A dealer opens the portal through a personal feedback link (lane
    PUBLIC-IDEAS-BOARD). Every failure is the same 401 (no enumeration) and is
    counted against the caller's IP; over the limit = 429."""
    from app.services.throttle import Throttled, ThrottleService

    from .feedback_links import resolve_link

    throttle = ThrottleService(db)
    try:
        throttle.enforce_idea_feedback_link(ip=ip)
    except Throttled as exc:
        raise PortalError(429, "too_many_attempts", "Too many attempts. Try again later.", exc.retry_after_seconds)
    resolved = resolve_link(db, token)
    if resolved is None or not _tenant_ok(db, resolved[0].tenant_id):
        throttle.record_idea_feedback_link(ip=ip)
        raise _unauthorized()
    link, contact = resolved
    p = PortalPrincipal(
        tenant_id=link.tenant_id,
        kind=KIND_CONTACT,
        subject=contact.id,
        name=first_name(contact.first_name),
        phone=contact.phone,
        link_id=link.id,
        product_id=link.product_id,
    )
    return _session_out(db, p)


# ── status map ────────────────────────────────────────────────────────────────


@dataclass
class _Column:
    key: str
    title: str
    color: str
    position: float
    status_ids: Set[str] = field(default_factory=set)


@dataclass
class _StatusMap:
    by_id: Dict[str, Status]
    columns: List[_Column]  # roadmap columns, ordered
    column_of: Dict[str, str]  # status id -> column key
    initial_ids: Set[str]
    offramp_ids: Set[str]

    def column(self, status_id: str) -> Optional[str]:
        if status_id in self.column_of:
            return self.column_of[status_id]
        if status_id in self.offramp_ids:
            return CLOSED_COLUMN
        return None


def _status_map(db: Session, tenant_id: str) -> _StatusMap:
    rows = (
        db.query(Status)
        .filter(
            Status.entity_type == IDEA_ENTITY,
            or_(Status.tenant_id == tenant_id, Status.tenant_id.is_(None)),
        )
        .all()
    )
    by_id = {r.id: r for r in rows}
    columns: Dict[str, _Column] = {}
    for i, (key, title, color, _keys) in enumerate(DEFAULT_COLUMNS):
        columns[key] = _Column(key=key, title=title, color=color, position=float("inf"))
    column_of: Dict[str, str] = {}
    initial_ids: Set[str] = set()
    offramp_ids: Set[str] = set()
    for r in rows:
        if r.is_initial:
            initial_ids.add(r.id)
            continue
        col = _KEY_TO_COLUMN.get(r.key)
        if col is not None:
            column_of[r.id] = col
            columns[col].status_ids.add(r.id)
            columns[col].position = min(columns[col].position, float(r.sort_order or 0))
        elif r.is_archived:
            offramp_ids.add(r.id)
        else:
            key = f"status:{r.key}"
            if key not in columns:
                columns[key] = _Column(
                    key=key, title=r.label, color=r.color or "gray",
                    position=float(r.sort_order or 0) + 0.5,
                )
            columns[key].status_ids.add(r.id)
            column_of[r.id] = key
    # A default column with no status row anywhere keeps its seed order.
    for i, (key, *_rest) in enumerate(DEFAULT_COLUMNS):
        if columns[key].position == float("inf"):
            columns[key].position = float(i + 2)
    ordered = sorted(columns.values(), key=lambda c: c.position)
    return _StatusMap(by_id, ordered, column_of, initial_ids, offramp_ids)


# ── the service ───────────────────────────────────────────────────────────────


class IdeaPortalService:
    def __init__(self, db: Session, principal: PortalPrincipal, content_prefix: str = PORTAL_CONTENT_PREFIX):
        self.db = db
        self.p = principal
        # Where this caller's files are served from: the portal route (portal
        # token) or, for a read-only share link, the share route (the share
        # token is the only credential that page has - lane
        # FEEDBACK-IMAGE-PREVIEW).
        self.content_prefix = content_prefix
        self._smap: Optional[_StatusMap] = None

    @property
    def smap(self) -> _StatusMap:
        if self._smap is None:
            self._smap = _status_map(self.db, self.p.tenant_id)
        return self._smap

    # ---- visibility -------------------------------------------------------

    def _test_filter(self, *, allow_own: bool = True):
        """Test ideas (Chatbot Console filings) stay off every portal view,
        except a contact's OWN test items on their own personal board (owner
        17 Nov, lane FEEDBACK-TEST-BOARD-LINK: a Console filing behaves like a
        real one for the link). "Own" = the ``_owned_q`` contact rule (the
        link's contact + same-phone siblings), never by name; staff and CRM
        sessions never see a test item."""
        if not allow_own or self.p.kind != KIND_CONTACT:
            return Idea.is_test.is_(False)
        return or_(
            Idea.is_test.is_(False),
            Idea.submitter_contact_id.in_(self._my_voter_ids() or ["-"]),
        )

    def _visible(self, q=None, *, include_closed: bool = False, allow_own_test: bool = True):
        p = self.p
        q = q if q is not None else self.db.query(Idea)
        q = q.filter(
            Idea.tenant_id == p.tenant_id,
            self._test_filter(allow_own=allow_own_test),
            Idea.merged_into_id.is_(None),
        )
        allowed = set(self.smap.column_of)
        if include_closed:
            allowed |= self.smap.offramp_ids
        q = q.filter(Idea.status_id.in_(allowed or {"-"}))
        if p.product_id:
            q = q.filter(Idea.product_id == p.product_id)
        if not p.can_manage:
            q = q.filter(or_(Idea.portal_hidden.is_(False), Idea.id.in_(self._owned_q().subquery())))
        return q

    def _owned_q(self):
        """Ids of the viewer's OWN ideas (tenant-scoped): a staff user owns what
        they created (``submitter_user_id``); a CRM user owns by CRM id / phone
        (the embed's ownership rule). Never by name."""
        q = self.db.query(Idea.id).filter(Idea.tenant_id == self.p.tenant_id)
        if self.p.kind == KIND_STAFF:
            return q.filter(Idea.submitter_user_id == self.p.subject)
        if self.p.kind == KIND_CONTACT:
            # The link's own contact + every same-tenant contact with the same
            # phone digits (one person, several workspace rows). Never by name.
            # Same (cached) set the vote uses.
            return q.filter(Idea.submitter_contact_id.in_(self._my_voter_ids()))
        return owned_filter(self.db, q, self.p.tenant_id, self.p.identity)

    def _resolve(self, idea_id: str, *, follow_merge: bool) -> Idea:
        """A visible idea by id, or 404. ``follow_merge``: a merged child
        resolves to its survivor (scoped by the child's own tenant); without
        it a merged child is a 409 (writes always target the survivor)."""
        # ``idea_id`` is the row id, or the idea number a personal feedback
        # link carries (lane PUBLIC-IDEAS-BOARD: no internal ids in links).
        row = (
            self.db.query(Idea)
            .filter(
                or_(
                    Idea.id == idea_id,
                    # A link carries the shown number (FB-0016); older links
                    # carry the stored one (IDEA-0016). Both resolve.
                    Idea.idea_number.in_({idea_id, stored_idea_number(idea_id) or idea_id}),
                ),
                Idea.tenant_id == self.p.tenant_id,
                self._test_filter(),
            )
            .first()
        )
        if row is None:
            raise _not_found()
        idea_id = row.id
        if row.merged_into_id:
            if not follow_merge:
                raise PortalError(409, "merged", "This feedback was merged into another one.")
            idea_id = row.merged_into_id
        idea = self._visible(include_closed=True).filter(Idea.id == idea_id).first()
        if idea is None:
            raise _not_found()
        return idea

    # ---- cards ------------------------------------------------------------

    def _cards(self, ideas: Sequence[Idea]) -> List[Dict[str, Any]]:
        ids = [i.id for i in ideas]
        if not ids:
            return []
        counts = dict(
            self.db.query(IdeaComment.idea_id, func.count(IdeaComment.id))
            .filter(
                IdeaComment.idea_id.in_(ids),
                IdeaComment.tenant_id == self.p.tenant_id,
                IdeaComment.deleted_at.is_(None),
            )
            .group_by(IdeaComment.idea_id)
            .all()
        )
        voted = {
            r[0]
            for r in self.db.query(IdeaVote.idea_id)
            .filter(
                IdeaVote.idea_id.in_(ids),
                IdeaVote.voter_id.in_(self._my_voter_ids()),
                IdeaVote.dir == "up",
            )
            .all()
        }
        mine = {r[0] for r in self._owned_q().filter(Idea.id.in_(ids)).all()}
        products = self._product_names({i.product_id for i in ideas})
        out = []
        for i in ideas:
            st = self.smap.by_id.get(i.status_id)
            out.append(
                {
                    "id": i.id,
                    "ideaNumber": i.idea_number,
                    # A dealer never gets another submitter's problem text as a
                    # title fallback (owner ruling (b)): the number stands in.
                    "title": (
                        (i.title or "").strip() or (display_idea_number(i.idea_number) or "")
                        if self._text_withheld(i.id in mine)
                        else (i.title or i.problem or "").strip()
                    ),
                    "upvotes": i.upvotes or 0,
                    "commentCount": counts.get(i.id, 0),
                    "isMine": i.id in mine,
                    "myVote": i.id in voted,
                    "column": self.smap.column(i.status_id),
                    "statusLabel": st.label if st else None,
                    "statusColor": st.color if st else None,
                    "productName": products.get(i.product_id),
                    "submittedAt": i.created_at,
                }
            )
            if self._text_withheld(i.id in mine):
                self._withhold_card(out[-1])
        return out

    def _product_names(self, ids: Iterable[str]) -> Dict[str, str]:
        ids = [i for i in ids if i]
        if not ids:
            return {}
        rows = (
            self.db.query(Product.id, Product.name)
            .filter(Product.id.in_(ids), Product.tenant_id == self.p.tenant_id)
            .all()
        )
        return dict(rows)

    def _mine_filter(self, q):
        return q.filter(Idea.id.in_(self._owned_q().subquery()))

    # ---- roadmap / feedback / changelog ------------------------------------

    def roadmap(self, *, product_id: Optional[str] = None, mine: bool = False) -> Dict[str, Any]:
        q = self._visible()
        if product_id:
            q = q.filter(Idea.product_id == product_id)
        if mine:
            q = self._mine_filter(q)
        order = (Idea.upvotes.desc(), Idea.created_at.desc(), Idea.id.asc())
        counts = dict(
            q.with_entities(Idea.status_id, func.count(Idea.id)).group_by(Idea.status_id).all()
        )
        # Top ROADMAP_COLUMN_CAP cards per column by votes (one query per
        # column, bounded); the full set is the Feedback list.
        columns = []
        for col in self.smap.columns:
            rows = (
                q.filter(Idea.status_id.in_(col.status_ids or {"-"}))
                .order_by(*order)
                .limit(ROADMAP_COLUMN_CAP)
                .all()
            )
            columns.append(
                {
                    "key": col.key,
                    "title": col.title,
                    "color": col.color,
                    "count": sum(counts.get(s, 0) for s in col.status_ids),
                    "ideas": self._cards(rows),
                }
            )
        return {"columns": columns}

    def list(
        self,
        *,
        q: Optional[str] = None,
        columns: Optional[List[str]] = None,
        sort: str = "top",
        mine: bool = False,
        product_id: Optional[str] = None,
        include_closed: bool = False,
        page: int = 1,
        page_size: int = 25,
    ) -> Dict[str, Any]:
        query = self._visible(include_closed=include_closed)
        if product_id:
            query = query.filter(Idea.product_id == product_id)
        if mine:
            query = self._mine_filter(query)
        if q and q.strip():
            like = f"%{q.strip().lower()}%"
            # A user types the number as shown (FB-0016); match the stored form.
            number_like = f"%{(stored_idea_number(q.strip()) or q.strip()).lower()}%"
            text_match = func.lower(Idea.problem).like(like)
            if self.p.kind == KIND_CONTACT:
                # Ruling (b): a dealer's search must not probe other
                # submitters' problem text - only their own items' text.
                text_match = and_(text_match, Idea.id.in_(self._owned_q().subquery()))
            query = query.filter(
                or_(
                    func.lower(func.coalesce(Idea.title, "")).like(like),
                    func.lower(func.coalesce(Idea.idea_number, "")).like(number_like),
                    text_match,
                )
            )
        if columns:
            wanted: Set[str] = set()
            for key in columns:
                if key == CLOSED_COLUMN:
                    wanted |= self.smap.offramp_ids
                for col in self.smap.columns:
                    if col.key == key:
                        wanted |= col.status_ids
            query = query.filter(Idea.status_id.in_(wanted or {"-"}))
        total = query.count()
        if sort == "new":
            query = query.order_by(Idea.created_at.desc(), Idea.id.desc())
        else:
            query = query.order_by(Idea.upvotes.desc(), Idea.created_at.desc(), Idea.id.asc())
        rows = query.offset((page - 1) * page_size).limit(page_size).all()
        return {"items": self._cards(rows), "total": total, "page": page, "pageSize": page_size}

    def changelog(self) -> Dict[str, Any]:
        delivered = {
            sid for sid, st in self.smap.by_id.items() if st.key in CHANGELOG_STATUS_KEYS
        }
        ideas = (
            # The changelog is a public listing: never a test item, even the
            # viewer's own (FEEDBACK-TEST-BOARD-LINK AC-TB-13).
            self._visible(allow_own_test=False)
            .filter(Idea.status_id.in_(delivered or {"-"}))
            .order_by(Idea.updated_at.desc())
            .limit(CHANGELOG_CAP)
            .all()
        )
        ids = [i.id for i in ideas]
        last_move = dict(
            self.db.query(IdeaActivity.idea_id, func.max(IdeaActivity.created_at))
            .filter(IdeaActivity.idea_id.in_(ids or ["-"]), IdeaActivity.tenant_id == self.p.tenant_id)
            .group_by(IdeaActivity.idea_id)
            .all()
        )
        cards = self._cards(ideas)
        for c, i in zip(cards, ideas):
            c["deliveredAt"] = last_move.get(i.id) or i.updated_at or i.created_at
            c["note"] = i.portal_note
        cards.sort(key=lambda c: c["deliveredAt"], reverse=True)
        return {"items": cards}

    # ---- idea page ---------------------------------------------------------

    def _core_field(self, idea: Idea, attr: str) -> Any:
        value = getattr(idea, attr, None)
        if not value:
            value = (idea.captured_json or {}).get(attr)
        if attr == "use_cases":
            return as_use_case_list(value)
        return value if isinstance(value, str) and value.strip() else None

    def _timeline(self, idea: Idea) -> List[Dict[str, Any]]:
        current = self.smap.column(idea.status_id)
        cols = self.smap.columns
        idx = next((i for i, c in enumerate(cols) if c.key == current), None)
        if idx is None:
            st = self.smap.by_id.get(idea.status_id)
            steps = [{"key": cols[0].key, "label": cols[0].title, "color": cols[0].color, "state": "done"}] if cols else []
            steps.append({"key": CLOSED_COLUMN, "label": st.label if st else "Closed", "color": (st.color if st and st.color else "gray"), "state": "current"})
            return steps
        return [
            {
                "key": c.key,
                "label": c.title,
                "color": c.color,
                "state": "done" if i < idx else "current" if i == idx else "upcoming",
            }
            for i, c in enumerate(cols)
        ]

    def detail(self, idea_id: str) -> Dict[str, Any]:
        idea = self._resolve(idea_id, follow_merge=True)
        card = self._cards([idea])[0]
        out = {
            **card,
            "problem": idea.problem,
            "submitterFirstName": PublicIdeaStatusService(self.db)._first_name(idea),
            "timeline": self._timeline(idea),
            "portalHidden": bool(idea.portal_hidden) if self.p.can_manage else None,
        }
        for wire, attr in CORE_FIELDS:
            out[wire] = self._core_field(idea, attr)
        out["note"] = idea.portal_note
        out["attachments"] = IdeaAttachmentService(self.db).report_level(
            idea.tenant_id, idea.id, self.content_prefix
        )
        # Lane FEEDBACK-SUBSCRIBE: follower count + "Following" for this viewer.
        # crew s4: the board hides Share / Follow on a test item.
        out["isTest"] = bool(idea.is_test)
        out["followerCount"] = followers.follower_count(self.db, self.p.tenant_id, idea.id)
        out["following"] = self.p.kind == KIND_CONTACT and followers.is_following(
            self.db, self.p.tenant_id, idea.id, self._my_voter_ids()
        )
        if self._text_withheld(card["isMine"]):
            # Owner ruling (b), strict (15 Nov + crew-pass): a dealer sees the
            # full text only on their own items; on everyone else's ONLY title,
            # status, steps, votes and comments. The keys are OMITTED (never
            # sent as null); the routes serialize with exclude_unset.
            for key in WITHHELD_DETAIL_KEYS:
                out.pop(key, None)
        return out

    # ---- follow + share (lane FEEDBACK-SUBSCRIBE) -------------------------

    def _follow_target(self, idea_id: str) -> Idea:
        if self.p.kind != KIND_CONTACT:
            # Updates go to a phone: only a contact (personal link) follows
            # here; staff add followers on the operator idea page.
            raise _forbidden()
        idea = self._resolve(idea_id, follow_merge=True)
        if idea.is_test:
            raise PortalError(409, "test_item", TEST_NOT_FOLLOWABLE)
        return idea

    def _follow_state(self, idea: Idea) -> Dict[str, Any]:
        return {
            "following": followers.is_following(
                self.db, self.p.tenant_id, idea.id, self._my_voter_ids()
            ),
            "followerCount": followers.follower_count(self.db, self.p.tenant_id, idea.id),
        }

    def _history_actor(self) -> HistoryActor:
        """The viewer as the History tab names them (a contact's full name)."""
        if self.p.kind == KIND_CONTACT:
            return HistoryActor(name=followers.contact_name_by_id(self.db, self.p.tenant_id, self.p.subject))
        return HistoryActor(name=self.p.name)

    def follow(self, idea_id: str) -> Dict[str, Any]:
        idea = self._follow_target(idea_id)
        mine = self._my_voter_ids()
        if not followers.is_following(self.db, self.p.tenant_id, idea.id, mine):
            if followers.follow(self.db, self.p.tenant_id, idea, self.p.subject):
                actor = self._history_actor()
                history.record(
                    self.db, self.p.tenant_id, idea.id, history.ACTION_FOLLOWER_ADDED, actor, to_value=actor.name
                )
            self.db.commit()
        return self._follow_state(idea)

    def unfollow(self, idea_id: str) -> Dict[str, Any]:
        idea = self._follow_target(idea_id)
        if followers.unfollow(self.db, self.p.tenant_id, idea.id, self._my_voter_ids()):
            actor = self._history_actor()
            history.record(
                self.db, self.p.tenant_id, idea.id, history.ACTION_FOLLOWER_REMOVED, actor, from_value=actor.name
            )
        self.db.commit()
        return self._follow_state(idea)

    def share(self, idea_id: str) -> Dict[str, Any]:
        """The item's read-only share link (any signed-in portal viewer)."""
        from .share_links import get_or_create_share_link, share_url

        if self.p.kind == KIND_SHARE:
            raise _forbidden()
        idea = self._resolve(idea_id, follow_merge=True)
        row = get_or_create_share_link(self.db, idea, self._history_actor())
        if row is None:  # a test item (the only refusal): say why
            raise PortalError(409, "test_item", TEST_NOT_SHAREABLE)
        self.db.commit()
        return {"url": share_url(self.db, row)}

    def _is_owned(self, idea_id: str) -> bool:
        return self._owned_q().filter(Idea.id == idea_id).first() is not None

    def _my_voter_ids(self) -> List[str]:
        """Every voter id that is THIS person. A dealer = their contact plus every
        same-tenant contact with the same exact phone digits (the "My requests"
        rule), so a second contact row cannot add a second vote (crew-pass fix
        3). Sorted: the first id is the canonical one a new vote is stored
        under, so two of the person's links racing on the same item collide on
        ``uq_idea_vote_voter`` instead of both landing."""
        if self.p.kind != KIND_CONTACT:
            return [self.p.voter_id]
        cached = getattr(self, "_voter_ids_cache", None)
        if cached is None:
            from .ownership import person_contact_ids

            cached = self._voter_ids_cache = person_contact_ids(self.db, self.p.tenant_id, self.p.subject)
        return cached

    def _withhold_card(self, card: Dict[str, Any]) -> Dict[str, Any]:
        for key in WITHHELD_CARD_KEYS:
            card.pop(key, None)
        return card

    def _text_withheld(self, is_mine: bool) -> bool:
        """A dealer on a personal link never reads another submitter's free
        text (owner ruling (b), security review #3)."""
        return self.p.kind in (KIND_CONTACT, KIND_SHARE) and not is_mine

    def set_hidden(self, idea_id: str, hidden: bool) -> Dict[str, Any]:
        """Q5: managers hide/show an idea on the portal."""
        if not self.p.can_manage:
            raise _forbidden()
        idea = self._resolve(idea_id, follow_merge=False)
        idea.portal_hidden = bool(hidden)
        self.db.commit()
        return self.detail(idea.id)

    def set_note(self, idea_id: str, note: Optional[str]) -> Dict[str, Any]:
        """Q3: managers edit the idea's changelog note (blank clears it)."""
        if not self.p.can_manage:
            raise _forbidden()
        idea = self._resolve(idea_id, follow_merge=False)
        idea.portal_note = (note or "").strip() or None
        self.db.commit()
        return self.detail(idea.id)

    # ---- votes -------------------------------------------------------------

    def vote(self, idea_id: str) -> Dict[str, Any]:
        from .actions import IdeaActionService

        idea = self._resolve(idea_id, follow_merge=False)
        mine_ids = self._my_voter_ids()
        rows = (
            self.db.query(IdeaVote)
            .filter(IdeaVote.idea_id == idea.id, IdeaVote.voter_id.in_(mine_ids))
            .order_by(IdeaVote.voter_id.asc())
            .all()
        )
        # One person = one vote (a dealer's same-phone contacts included): any
        # up-vote of theirs means "on", and turning it off removes every one of
        # them (legacy double votes from two contact rows collapse too).
        ups = [r for r in rows if r.dir == "up"]
        existing = ups[0] if ups else (rows[0] if rows else None)
        # Decided BEFORE the row changes (review: reading ``existing.dir``
        # after switching a legacy down-vote to up reported the vote as off).
        voted = not ups
        if ups:
            for r in ups:
                self.db.delete(r)
        elif existing is not None:
            existing.dir = "up"
            existing.voter_name, existing.voter_role = self.p.name, self.p.role
        else:
            self.db.add(
                IdeaVote(
                    tenant_id=idea.tenant_id,
                    idea_id=idea.id,
                    voter_id=mine_ids[0],
                    dir="up",
                    voter_name=self.p.name,
                    voter_role=self.p.role,
                    created_at=_now(),
                )
            )
        try:
            self.db.flush()
        except IntegrityError:
            # A concurrent double-click already inserted this vote: it is on.
            self.db.rollback()
            idea = self._resolve(idea_id, follow_merge=False)
            voted = True
        IdeaActionService(self.db)._recount(idea)
        self.db.commit()
        self.db.refresh(idea)
        return {"id": idea.id, "upvotes": idea.upvotes or 0, "myVote": voted}


    def voters(self, idea_id: str) -> List[Dict[str, Any]]:
        idea = self._resolve(idea_id, follow_merge=True)
        rows = (
            self.db.query(IdeaVote)
            .filter(IdeaVote.idea_id == idea.id, IdeaVote.tenant_id == idea.tenant_id, IdeaVote.dir == "up")
            .order_by(IdeaVote.created_at.desc(), IdeaVote.id.asc())
            .all()
        )
        # Votes cast outside the portal carry no name. A bare id is a tenant
        # user (operator board) or, failing that, a WhatsApp requester's
        # contact id (the intake upvote) - a dealer. Both resolved
        # tenant-scoped; ``embed-user:`` ids are Sorento staff.
        bare = [r.voter_id for r in rows if ":" not in r.voter_id]
        users: Dict[str, Optional[str]] = {}
        contacts: Dict[str, Optional[str]] = {}
        if bare:
            users = {
                u.id: first_name(u.name)
                for u in self.db.query(User).filter(User.id.in_(bare), User.tenant_id == idea.tenant_id)
            }
            from modules.omnichannel.models import Contact

            rest = [i for i in bare if i not in users]
            if rest:
                contacts = {
                    c.id: first_name(c.first_name)
                    for c in self.db.query(Contact).filter(
                        Contact.id.in_(rest), Contact.tenant_id == idea.tenant_id
                    )
                }

        def _who(r: IdeaVote) -> Tuple[Optional[str], str]:
            if r.voter_name:
                return first_name(r.voter_name), r.voter_role or STAFF_ROLE
            if r.voter_id.startswith("embed"):
                return None, STAFF_ROLE
            if r.voter_id in users:
                return users[r.voter_id], STAFF_ROLE
            return contacts.get(r.voter_id), DEALER_ROLE

        out = []
        mine = set(self._my_voter_ids())
        for r in rows:
            name, role = _who(r)
            out.append({"name": name, "role": role, "isMe": r.voter_id in mine})
        return out

    # ---- comments ----------------------------------------------------------

    def _comment_rows(self, idea: Idea) -> List[Dict[str, Any]]:
        rows = IdeaCommentService(self.db, self.content_prefix).list(
            idea.tenant_id, idea.id, self.p.viewer, project_names=True
        )
        ids = [r.id for r in rows]
        counts = dict(
            self.db.query(IdeaCommentLike.comment_id, func.count(IdeaCommentLike.id))
            .filter(IdeaCommentLike.comment_id.in_(ids or ["-"]), IdeaCommentLike.tenant_id == idea.tenant_id)
            .group_by(IdeaCommentLike.comment_id)
            .all()
        )
        liked = {
            r[0]
            for r in self.db.query(IdeaCommentLike.comment_id)
            .filter(IdeaCommentLike.comment_id.in_(ids or ["-"]), IdeaCommentLike.liker_id == self.p.voter_id)
            .all()
        }
        out = []
        for r in rows:
            d = r.model_dump()
            if r.authorKind in (AUTHOR_USER, AUTHOR_EMBED):
                d["authorRole"] = STAFF_ROLE
            elif r.authorKind == AUTHOR_CONTACT:
                d["authorRole"] = DEALER_ROLE
            else:
                d["authorRole"] = "Submitter"
            if d["authorName"]:
                d["authorName"] = first_name(d["authorName"]) or d["authorRole"]
            d["likeCount"] = counts.get(r.id, 0)
            d["likedByMe"] = r.id in liked
            out.append(d)
        return out

    def comments(self, idea_id: str) -> List[Dict[str, Any]]:
        return self._comment_rows(self._resolve(idea_id, follow_merge=True))

    def add_comment(self, idea_id: str, *, body: str, parent_id: Optional[str]) -> Dict[str, Any]:
        from app.services.throttle import Throttled, ThrottleService

        idea = self._resolve(idea_id, follow_merge=False)
        throttle = ThrottleService(self.db)
        key = hashlib.sha256(f"{self.p.tenant_id}:{self.p.voter_id}".encode("utf-8")).hexdigest()
        try:
            throttle.enforce_idea_portal_comment(principal_key=key)
        except Throttled as exc:
            raise PortalError(429, "too_many_comments", "Too many comments. Try again later.", exc.retry_after_seconds)
        created = IdeaCommentService(self.db, self.content_prefix).create(
            idea.tenant_id,
            idea.id,
            body=body,
            parent_id=parent_id,
            author_kind=self.p.comment_kind,
            author_id=self.p.voter_id,
            author_name=self.p.name,
            viewer=self.p.viewer,
        )
        throttle.record_idea_portal_comment(principal_key=key)
        d = created.model_dump()
        d.update(authorRole=self.p.role, likeCount=0, likedByMe=False)
        return d

    def begin_upload(self, idea_id: str, comment_id: Optional[str] = None) -> Idea:
        """Authorise + throttle an upload BEFORE its body is read: a report file
        needs its owner or a manager, a comment file the comment's author. Every
        attempt counts against the caller's upload bucket (refused ones too)."""
        from app.services.throttle import Throttled, ThrottleService

        idea = self._resolve(idea_id, follow_merge=False)
        if comment_id:
            IdeaCommentService(self.db, self.content_prefix).assert_author(
                idea.tenant_id, idea.id, comment_id, self.p.viewer
            )
        elif not (self.p.can_manage or self._is_owned(idea.id)):
            raise _forbidden()
        throttle = ThrottleService(self.db)
        key = hashlib.sha256(f"{self.p.tenant_id}:{self.p.voter_id}".encode("utf-8")).hexdigest()
        try:
            throttle.enforce_idea_portal_upload(principal_key=key)
        except Throttled as exc:
            raise PortalError(429, "too_many_uploads", "Too many uploads. Try again later.", exc.retry_after_seconds)
        throttle.record_idea_portal_upload(principal_key=key)
        return idea

    def store_upload(
        self, idea: Idea, filename: str, content: bytes, comment_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Store a file authorised by :meth:`begin_upload` through the ONE
        ``IdeaAttachmentService.upload`` (same sniff / caps / storage as staff)."""
        return IdeaAttachmentService(self.db).upload(
            idea.tenant_id,
            idea.id,
            filename,
            content,
            content_prefix=self.content_prefix,
            comment_id=comment_id or None,
        )

    def attachment_content(
        self, idea_id: str, attachment_id: str, variant: Optional[str] = None
    ) -> Tuple[str, str, str]:
        """``(storage_key, mime, filename)`` of a file the caller may read: a
        report file only where the report text is not withheld from them, a
        comment file only while its comment is live."""
        idea = self._resolve(idea_id, follow_merge=True)
        files = IdeaAttachmentService(self.db)
        owner_id = (
            self.db.query(IdeaAttachment.idea_id)
            .filter(IdeaAttachment.id == attachment_id, IdeaAttachment.tenant_id == idea.tenant_id)
            .scalar()
        )
        if owner_id is not None and owner_id != idea.id:
            # A merged child's comment thread shows on its survivor; its comment
            # files are served there too (never the child's report files).
            merged_child = (
                self.db.query(Idea.id)
                .filter(
                    Idea.id == owner_id,
                    Idea.tenant_id == idea.tenant_id,
                    Idea.merged_into_id == idea.id,
                )
                .first()
            )
            if merged_child is None or files.comment_id_of(idea.tenant_id, owner_id, attachment_id) is None:
                raise _not_found()
        source_id = owner_id or idea.id
        # Refuse BEFORE any file work (a thumbnail is generated on first read, so
        # a viewer who may not see the file must never trigger it).
        comment_id = files.comment_id_of(idea.tenant_id, source_id, attachment_id)
        if comment_id is None:
            if self._text_withheld(self._is_owned(idea.id)):
                raise _not_found()
        else:
            live = (
                self.db.query(IdeaComment.id)
                .filter(
                    IdeaComment.id == comment_id,
                    IdeaComment.idea_id == source_id,
                    IdeaComment.tenant_id == idea.tenant_id,
                    IdeaComment.deleted_at.is_(None),
                )
                .first()
            )
            if live is None:
                raise _not_found()
        try:
            found = files.content(idea.tenant_id, source_id, attachment_id, variant)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise _not_found()
            raise
        return found

    def shared_attachment_content(
        self, shared_idea_id: str, idea_id: str, attachment_id: str, variant: Optional[str] = None
    ) -> Tuple[str, str, str]:
        """A share link's file read (lane FEEDBACK-IMAGE-PREVIEW): only the
        shared item's own files - the path's idea must resolve to the item the
        token shares (a merged child's comment files show on its survivor), then
        the SAME rules as :meth:`attachment_content`. Anything else is the
        uniform 404 (never says whether the file exists)."""
        shown = self._resolve(shared_idea_id, follow_merge=True)
        if self._resolve(idea_id, follow_merge=True).id != shown.id:
            raise _not_found()
        return self.attachment_content(idea_id, attachment_id, variant)

    def delete_comment(self, idea_id: str, comment_id: str) -> None:
        idea = self._resolve(idea_id, follow_merge=True)
        IdeaCommentService(self.db).delete(
            idea.tenant_id, idea.id, comment_id, viewer=self.p.viewer, can_comment=True
        )

    def toggle_like(self, idea_id: str, comment_id: str) -> Dict[str, Any]:
        idea = self._resolve(idea_id, follow_merge=True)
        comment = (
            self.db.query(IdeaComment)
            .filter(
                IdeaComment.id == comment_id,
                IdeaComment.idea_id == idea.id,
                IdeaComment.tenant_id == idea.tenant_id,
                IdeaComment.deleted_at.is_(None),
            )
            .first()
        )
        if comment is None:
            raise PortalError(404, "not_found", "Comment not found.")
        existing = (
            self.db.query(IdeaCommentLike)
            .filter(IdeaCommentLike.comment_id == comment.id, IdeaCommentLike.liker_id == self.p.voter_id)
            .first()
        )
        if existing is not None:
            self.db.delete(existing)
        else:
            self.db.add(
                IdeaCommentLike(
                    tenant_id=idea.tenant_id,
                    idea_id=idea.id,
                    comment_id=comment.id,
                    liker_id=self.p.voter_id,
                    liker_name=self.p.name,
                    created_at=_now(),
                )
            )
        try:
            self.db.commit()
        except IntegrityError:
            # A concurrent double-click already liked it.
            self.db.rollback()
            existing = None
        count = (
            self.db.query(func.count(IdeaCommentLike.id))
            .filter(IdeaCommentLike.comment_id == comment.id)
            .scalar()
        )
        return {"likeCount": int(count or 0), "likedByMe": existing is None}

    # ---- activity ----------------------------------------------------------

    def activity(self, idea_id: str, *, order: str = "desc") -> List[Dict[str, Any]]:
        idea = self._resolve(idea_id, follow_merge=True)
        events: List[Tuple[datetime, int, Dict[str, Any]]] = []
        # Strict ruling (b): who submitted it (and when, over which channel)
        # is not shown on another dealer's item.
        if not self._text_withheld(self._is_owned(idea.id)):
            events.append(
                (
                    idea.created_at,
                    0,
                    {
                        "kind": "submitted",
                        "at": idea.created_at,
                        "by": PublicIdeaStatusService(self.db)._first_name(idea),
                        "source": idea.source,
                    },
                )
            )
        for a in (
            self.db.query(IdeaActivity)
            .filter(IdeaActivity.idea_id == idea.id, IdeaActivity.tenant_id == idea.tenant_id)
            .all()
        ):
            events.append(
                (a.created_at, 1, {"kind": a.kind, "at": a.created_at, "fromLabel": a.from_label, "toLabel": a.to_label, "toColor": a.to_color})
            )
        comments = self._comment_rows(idea)
        replies: Dict[str, List[Dict[str, Any]]] = {}
        for c in comments:
            if c["parentId"]:
                replies.setdefault(c["parentId"], []).append(c)
        for c in comments:
            if not c["parentId"]:
                events.append((c["createdAt"], 1, {"kind": "comment", "at": c["createdAt"], "comment": c, "replies": replies.get(c["id"], [])}))
        # One entry per upvote; the client groups them by the VIEWER's local
        # day (review: grouping by UTC day mislabels days for UTC+8 viewers).
        for v in (
            self.db.query(IdeaVote)
            .filter(IdeaVote.idea_id == idea.id, IdeaVote.tenant_id == idea.tenant_id, IdeaVote.dir == "up")
            .all()
        ):
            events.append((v.created_at, 1, {"kind": "upvote", "at": v.created_at, "by": first_name(v.voter_name)}))
        live = {c["id"]: c for c in comments if not c["isDeleted"]}
        for like in (
            self.db.query(IdeaCommentLike)
            .filter(IdeaCommentLike.idea_id == idea.id, IdeaCommentLike.tenant_id == idea.tenant_id)
            .all()
        ):
            if like.comment_id in live:
                events.append(
                    (like.created_at, 1, {"kind": "comment_like", "at": like.created_at, "by": first_name(like.liker_name), "commentId": like.comment_id})
                )

        def _key(e):
            at = e[0]
            if at is not None and at.tzinfo is None:
                at = at.replace(tzinfo=timezone.utc)
            return (at or datetime.min.replace(tzinfo=timezone.utc), e[1])

        events.sort(key=_key, reverse=(order != "asc"))
        return [e[2] for e in events]

    # ---- products + submit -------------------------------------------------

    def products(self) -> List[Dict[str, Any]]:
        q = self.db.query(Product).filter(
            Product.tenant_id == self.p.tenant_id,
            Product.kind == "software",
            Product.is_deleted.is_(False),
            Product.is_active.is_(True),
        )
        if self.p.product_id:
            q = q.filter(Product.id == self.p.product_id)
        return [{"id": r.id, "name": r.name} for r in q.order_by(Product.name.asc()).all()]

    def submit(
        self,
        *,
        title: str,
        problem: str,
        product_id: Optional[str],
        desired_outcome: Optional[str] = None,
        use_cases: Optional[List[str]] = None,
        current_workaround: Optional[str] = None,
    ) -> Dict[str, Any]:
        from .actions import IdeaActionService
        from .numbering import mint_idea_identity

        from app.services.throttle import Throttled, ThrottleService

        p = self.p
        if p.kind == KIND_CONTACT:
            # Owner 15 Nov, QB a: dealers submit on WhatsApp, never on the board.
            raise _forbidden()
        throttle = ThrottleService(self.db)
        key = hashlib.sha256(f"{p.tenant_id}:{p.voter_id}".encode("utf-8")).hexdigest()
        try:
            throttle.enforce_idea_portal_submit(principal_key=key)
        except Throttled as exc:
            raise PortalError(429, "too_many_ideas", "Too much feedback sent. Try again later.", exc.retry_after_seconds)
        product_id = p.product_id or product_id
        if not product_id or product_id not in {x["id"] for x in self.products()}:
            raise PortalError(422, "invalid_product", "Choose a product.")
        actor = _staff_user(self.db, p.tenant_id, p.subject) if p.kind == KIND_STAFF else None
        out = IdeaActionService(self.db).create_operator(
            p.tenant_id,
            product_id=product_id,
            problem=problem,
            source="portal",
            actor=actor,
            submitter_crm_user_id=p.subject if p.kind == KIND_CRM else None,
            submitter_name=p.name if p.kind == KIND_CRM else None,
        )
        idea = self.db.query(Idea).filter(Idea.id == out.id, Idea.tenant_id == p.tenant_id).first()
        idea.title = title.strip()
        captured = dict(idea.captured_json or {})
        for value, attr in (
            (desired_outcome, "desired_outcome"),
            (as_use_case_list(use_cases), "use_cases"),
            (current_workaround, "current_workaround"),
        ):
            if isinstance(value, str):
                value = value.strip() or None
            if value:
                captured[attr] = value
                if hasattr(Idea, attr):
                    setattr(idea, attr, value)
        idea.captured_json = captured
        mint_idea_identity(self.db, idea)
        self.db.commit()
        throttle.record_idea_portal_submit(principal_key=key)
        return self.detail(idea.id)


# ── activity log writers ──────────────────────────────────────────────────────


def record_status_activity(
    db: Session,
    *,
    tenant_id: str,
    idea_id: str,
    from_label: Optional[str],
    to_label: Optional[str],
    to_color: Optional[str] = None,
    actor_name: Optional[str] = None,
) -> None:
    db.add(
        IdeaActivity(
            tenant_id=tenant_id,
            idea_id=idea_id,
            kind="status_changed",
            from_label=from_label,
            to_label=to_label,
            to_color=to_color,
            actor_name=actor_name,
            created_at=_now(),
        )
    )
    db.flush()


def on_domain_event(db: Session, ev: Dict[str, Any]) -> None:
    """Bus subscriber: one ``idea_activity`` row per idea status move, for
    EVERY idea (the requester feed only keeps rows for requesters with a
    phone). The bus runs it on its own post-commit session and isolates a
    failure, so it can never break the triggering request."""
    if ev.get("entity_type") != IDEA_ENTITY or ev.get("action") != "status_changed":
        return
    tenant_id, idea_id = ev.get("tenant_id"), ev.get("record_id")
    extra = ev.get("extra") or {}
    from_id = extra.get("from_status_id")
    if not tenant_id or not idea_id or not from_id:
        return
    scope = or_(Status.tenant_id == tenant_id, Status.tenant_id.is_(None))
    from_status = db.query(Status).filter(Status.id == from_id, scope).first()
    if from_status is None or from_status.is_initial:
        return  # draft -> captured is the "submitted" entry, not a move
    exists = db.query(Idea.id).filter(Idea.id == idea_id, Idea.tenant_id == tenant_id).first()
    if exists is None:
        return
    to_status = None
    to_id = extra.get("to_status_id")
    if to_id:
        to_status = db.query(Status).filter(Status.id == to_id, scope).first()
    record_status_activity(
        db,
        tenant_id=tenant_id,
        idea_id=idea_id,
        from_label=from_status.label,
        to_label=extra.get("to_status_label") or (to_status.label if to_status else None),
        to_color=to_status.color if to_status else None,
        # Who moved it, for the operator History tab (lane FEEDBACK-SUBSCRIBE).
        actor_name=((ev.get("actor") or {}).get("name") or None),
    )
    db.commit()


def bus_subscriber(db: Session, ev: Dict[str, Any]) -> None:
    """Stable-identity proxy (see ``status_events.bus_subscriber``)."""
    on_domain_event(db, ev)


def backfill_activity_from_status_events(db: Session) -> int:
    """ORM twin of migration 0017's backfill (unit-tested; the migration runs
    the same INSERT..SELECT in SQL). Idempotent via ``source_event_id``."""
    done = {r[0] for r in db.query(IdeaActivity.source_event_id).filter(IdeaActivity.source_event_id.isnot(None))}
    added = 0
    for e in db.query(IdeaStatusEvent).filter(IdeaStatusEvent.kind == "status_changed").all():
        if e.id in done:
            continue
        payload = e.payload_json or {}
        db.add(
            IdeaActivity(
                id=f"ise:{e.id}",
                tenant_id=e.tenant_id,
                idea_id=e.idea_id,
                kind="status_changed",
                from_label=payload.get("from_status_label"),
                to_label=payload.get("status_label"),
                source_event_id=e.id,
                created_at=e.created_at,
            )
        )
        added += 1
    db.flush()
    return added
