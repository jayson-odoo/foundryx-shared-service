"""Events relay - the connector v1 flows (EVENTS-E2-SS).

  S1  CRM -> SS   ``POST /crm/v1/signals``: verify, dedupe on id, re-read the
                  event from the CRM (R1), deliver it to every mapped tenant's
                  EcoHub. Push is a thin signal, content is a pull.
  S2  CRM -> SS   ``GET /crm/v1/events/{company}/{code}/standing``: the live
                  standing EcoHub pushed, aggregates only, no bidder identity.
  E1  EcoHub->SS  standing push (per company map, signed with its secret).
  E2  EcoHub->SS  wins intake; each win is stored (name + phone encrypted) and
                  forwarded to the CRM wins intake (R2), idempotent on order ref.

Safety:
  * Every send sits behind a per-company switch that is OFF by default. OFF =
    the delivery is recorded as HELD and nothing leaves the Shared Service.
  * Every outbound URL is re-checked by the core SSRF guard right before the send.
  * Nothing here logs a request/response body; a win's name and phone exist in
    clear text only inside the R2 request body being built.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
from cryptography.fernet import InvalidToken
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.services.url_guard import UrlGuardError as OutboundUrlError
from app.services.url_guard import validate_public_https_url
from app.repositories.connection_repository import ConnectionRepository
from app.repositories.module_repository import ModuleRepository
from app.secrets import decrypt_secret, encrypt_secret

from .. import signing
from ..models import (
    DELIVERY_FAILED,
    DELIVERY_HELD,
    DELIVERY_PENDING,
    DELIVERY_SENT,
    KIND_EVENT_CHANGED,
    KIND_WIN,
    EvCompanyMap,
    EvDelivery,
    EvSignal,
    EvStanding,
    EvWin,
)
from ..provider import CRM_EVENTS_PROVIDER, R1_PATH, R2_PATH
from ..repositories import RelayRepository
from ..schemas import (
    MAX_WINS_PER_CALL,
    Signal,
    StandingItem,
    StandingOut,
    StandingPush,
    WinLine,
    WinLineResult,
    WinsPush,
    WinsResult,
    normalize_company,
)

logger = logging.getLogger("foundryx.events_relay")

MODULE_NAME = "events_relay"
# The CRM gives a signal 10 s; the R1 read + the EcoHub post must fit inside it.
HOP_TIMEOUT = 4.0
WINS_TIMEOUT = 10.0

# Test seam: tests install an ``httpx.MockTransport`` here (the fake receiver).
# Production leaves it ``None`` - real network.
TRANSPORT: Optional[httpx.BaseTransport] = None


class RelayError(Exception):
    """An HTTP-mappable refusal. ``message`` is user-safe and never carries
    personal data."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


UNAUTHORIZED = RelayError(401, "invalid_signature", "Invalid or missing signature.")


@dataclass
class CrmInstall:
    base_url: str
    signing_secret: str
    read_key: str
    wins_key: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(timeout=timeout, transport=TRANSPORT)


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    code = body.get("code") if isinstance(body, dict) else None
    return str(code)[:60] if code else ""


def _refusal(prefix: str, response: httpx.Response) -> str:
    code = _error_code(response)
    if response.status_code == 429:
        return f"{prefix} is busy (429). Try again later."
    return f"{prefix} refused it ({response.status_code}{' ' + code if code else ''})."


class RelayService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = RelayRepository(db)

    # ── shared lookups ───────────────────────────────────────────────────────
    def crm_install(self, tenant_id: str) -> Optional[CrmInstall]:
        """The tenant's CRM connection (core integrations, provider crm_events).
        ``None`` when absent or its credentials can no longer be decrypted."""
        conn = ConnectionRepository(self.db).get_by_provider(tenant_id, CRM_EVENTS_PROVIDER)
        if conn is None or not conn.is_active:
            return None
        try:
            creds = decrypt_secret(conn.credentials_json) if conn.credentials_json else {}
        except (InvalidToken, ValueError):
            logger.warning("events relay: CRM connection credentials undecryptable (tenant %s)", tenant_id)
            return None
        return CrmInstall(
            base_url=str((conn.config_json or {}).get("baseUrl", "")).strip().rstrip("/"),
            signing_secret=str(creds.get("signingSecret", "")),
            read_key=str(creds.get("readKey", "")),
            wins_key=str(creds.get("winsKey", "")),
        )

    def _active(self, tenant_id: str) -> bool:
        return ModuleRepository(self.db).is_active(tenant_id, MODULE_NAME)

    def _verified_maps(
        self, company: str, header: Optional[str], payload: bytes
    ) -> List[Tuple[EvCompanyMap, CrmInstall]]:
        """Every tenant mapped to ``company`` whose CRM signing secret verifies
        the request. The cross-tenant map lookup only picks candidate secrets."""
        if signing.parse(header) is None:
            return []
        out: List[Tuple[EvCompanyMap, CrmInstall]] = []
        for cmap in self.repo.maps_for_company(company):
            if not self._active(cmap.tenant_id):
                continue
            crm = self.crm_install(cmap.tenant_id)
            if crm is None or not signing.verify(crm.signing_secret, header, payload):
                continue
            out.append((cmap, crm))
        return out

    @staticmethod
    def ecohub_secret(cmap: EvCompanyMap) -> Optional[str]:
        try:
            return str(decrypt_secret(cmap.ecohub_secret_enc).get("secret", "")) or None
        except (InvalidToken, ValueError):
            return None

    # ── S1: signal ───────────────────────────────────────────────────────────
    def receive_signal(self, raw: bytes, header: Optional[str]) -> Tuple[int, Dict[str, Any]]:
        try:
            signal = Signal.model_validate_json(raw)
        except ValidationError:
            # The body names the company whose secret verifies it, so a body we
            # cannot read cannot be authenticated either.
            raise RelayError(422, "invalid_body", "The signal body is not a valid v1 signal.")
        targets = self._verified_maps(signal.data.company, header, raw)
        if not targets:
            raise UNAUTHORIZED

        outcomes: List[str] = []
        for cmap, crm in targets:
            outcomes.append(self._signal_for_tenant(cmap, crm, signal))

        body = {"v": 1, "id": signal.id}
        if DELIVERY_FAILED in outcomes:
            return 502, {**body, "code": "delivery_failed",
                         "message": "The event could not be delivered to EcoHub."}
        if DELIVERY_HELD in outcomes:
            return 503, {**body, "code": "relay_switched_off",
                         "message": "Sending to EcoHub is switched off for this company."}
        return 200, {**body, "delivered": len(outcomes)}

    def _signal_for_tenant(self, cmap: EvCompanyMap, crm: CrmInstall, signal: Signal) -> str:
        tenant_id = cmap.tenant_id
        existing = self.repo.get_signal(tenant_id, signal.id)
        if existing is not None:
            delivery = (
                self.db.query(EvDelivery)
                .filter(
                    EvDelivery.tenant_id == tenant_id,
                    EvDelivery.kind == KIND_EVENT_CHANGED,
                    EvDelivery.signal_id == signal.id,
                )
                .first()
            )
            if delivery is not None and delivery.status == DELIVERY_SENT:
                return DELIVERY_SENT  # duplicate of a delivered signal
        else:
            self.db.add(EvSignal(
                tenant_id=tenant_id,
                signal_id=signal.id,
                company_code=cmap.company_code,
                event_code=signal.data.code,
            ))
            delivery = None

        if delivery is None:
            delivery = EvDelivery(
                tenant_id=tenant_id,
                map_id=cmap.id,
                kind=KIND_EVENT_CHANGED,
                event_code=signal.data.code,
                signal_id=signal.id,
                status=DELIVERY_HELD,
                attempts=0,
            )
            self.db.add(delivery)
        delivery.status = DELIVERY_PENDING if cmap.send_to_ecohub else DELIVERY_HELD
        self.db.commit()
        if delivery.status == DELIVERY_PENDING:
            self.dispatch_event(delivery, cmap, crm)
        return delivery.status

    def dispatch_event(self, delivery: EvDelivery, cmap: EvCompanyMap, crm: Optional[CrmInstall]) -> str:
        """One attempt: re-read the event (R1), post it to EcoHub. Commits."""
        delivery.attempts = (delivery.attempts or 0) + 1
        delivery.last_attempt_at = _now()
        error = self._send_event(delivery, cmap, crm)
        if error is None:
            delivery.status = DELIVERY_SENT
            delivery.sent_at = _now()
            delivery.last_error = None
        else:
            delivery.status = DELIVERY_FAILED
            delivery.last_error = error[:300]
        self.db.commit()
        logger.info(
            "events relay: event.changed delivery %s -> %s (attempt %s)",
            delivery.id, delivery.status, delivery.attempts,
        )
        return delivery.status

    def _send_event(self, delivery: EvDelivery, cmap: EvCompanyMap, crm: Optional[CrmInstall]) -> Optional[str]:
        if crm is None or not crm.base_url or not crm.read_key:
            return "The CRM connection is missing. Add it under Settings > Integrations."
        secret = self.ecohub_secret(cmap)
        if not cmap.ecohub_url or not secret:
            return "The EcoHub address is missing for this company."
        try:
            validate_public_https_url(crm.base_url, subject="CRM address")
            validate_public_https_url(cmap.ecohub_url, subject="EcoHub address")
        except OutboundUrlError as exc:
            return str(exc)

        read_url = crm.base_url + R1_PATH.format(company=cmap.company_code, code=delivery.event_code)
        try:
            with _client(HOP_TIMEOUT) as client:
                read = client.get(read_url, headers={"X-API-Key": crm.read_key})
                if read.status_code != 200:
                    return _refusal("The CRM", read)
                try:
                    event = read.json()
                except ValueError:
                    return "The CRM sent an event the relay could not read."
                if not isinstance(event, dict) or event.get("v") != 1:
                    return "The CRM sent an event in an unknown version."
                envelope = {
                    "v": 1,
                    "id": delivery.signal_id,
                    "type": KIND_EVENT_CHANGED,
                    "created_at": _iso(_now()),
                    "data": {"company": cmap.company_code, "code": delivery.event_code, "event": event},
                }
                body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
                sent = client.post(
                    cmap.ecohub_url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        signing.HEADER: signing.header_value(secret, body),
                        "Idempotency-Key": delivery.signal_id or delivery.id,
                    },
                )
        except httpx.HTTPError:
            return "Could not reach the CRM or EcoHub."
        if not 200 <= sent.status_code < 300:
            return _refusal("EcoHub", sent)
        return None

    # ── S2: standing read ────────────────────────────────────────────────────
    def read_standing(self, company: str, code: str, path: str, header: Optional[str]) -> StandingOut:
        try:
            company_code = normalize_company(company)
        except ValueError:
            raise UNAUTHORIZED
        targets = self._verified_maps(company_code, header, path.encode("utf-8"))
        if not targets:
            raise UNAUTHORIZED
        rows = [
            r for r in (
                self.repo.get_standing(cmap.tenant_id, company_code, code) for cmap, _ in targets
            ) if r is not None
        ]
        latest = max((r.as_of for r in rows), default=None)
        return StandingOut(
            company=company_code,
            code=code,
            as_of=_iso(latest),
            items=_merge_standing([r.items_json or [] for r in rows]),
        )

    # ── EcoHub intake: auth ──────────────────────────────────────────────────
    def _ecohub_map(self, map_id: str, header: Optional[str], payload: bytes) -> EvCompanyMap:
        cmap = self.repo.map_by_id_unscoped(map_id)
        if cmap is None or not self._active(cmap.tenant_id):
            raise UNAUTHORIZED
        secret = self.ecohub_secret(cmap)
        if not secret or not signing.verify(secret, header, payload):
            raise UNAUTHORIZED
        return cmap

    # ── E1: standing push ────────────────────────────────────────────────────
    def push_standing(self, map_id: str, code: str, raw: bytes, header: Optional[str]) -> Dict[str, Any]:
        cmap = self._ecohub_map(map_id, header, raw)
        try:
            push = StandingPush.model_validate_json(raw)
        except ValidationError as exc:
            raise RelayError(422, "invalid_body", _safe_errors(exc))
        as_of = datetime.fromisoformat(push.as_of.replace("Z", "+00:00")).astimezone(timezone.utc)
        row = self.repo.get_standing(cmap.tenant_id, cmap.company_code, code)
        items = [item.model_dump() for item in push.items]
        if row is None:
            row = EvStanding(tenant_id=cmap.tenant_id, company_code=cmap.company_code, event_code=code,
                             items_json=items, as_of=as_of)
            self.db.add(row)
        elif row.as_of is None or as_of >= row.as_of:
            # An older snapshot arriving late never overwrites a newer one.
            row.items_json = items
            row.as_of = as_of
        self.db.commit()
        return {"v": 1, "as_of": _iso(row.as_of)}

    # ── E2: wins intake ──────────────────────────────────────────────────────
    def receive_wins(self, map_id: str, code: str, raw: bytes, header: Optional[str]) -> WinsResult:
        cmap = self._ecohub_map(map_id, header, raw)
        try:
            push = WinsPush.model_validate_json(raw)
        except ValidationError as exc:
            raise RelayError(422, "invalid_body", _safe_errors(exc))

        results: List[WinLineResult] = []
        lines: List[Tuple[int, WinLine]] = []
        for index, payload in enumerate(push.wins):
            try:
                lines.append((index, WinLine.model_validate(payload)))
            except ValidationError as exc:
                ref = payload.get("order_ref") if isinstance(payload, dict) else None
                results.append(WinLineResult(
                    index=index, order_ref=str(ref)[:64] if ref else None,
                    outcome="rejected", reason=_safe_errors(exc),
                ))

        refs = [line.order_ref for _, line in lines]
        existing = {w.order_ref: w for w in self.repo.wins_by_order_refs(cmap.tenant_id, cmap.company_code, refs)}
        open_deliveries = {
            d.order_ref: d for d in self.repo.open_win_deliveries(cmap.tenant_id, cmap.id, refs)
        }
        changed: List[str] = []
        for index, line in lines:
            win = existing.get(line.order_ref)
            if win is not None and win.event_code != code:
                results.append(WinLineResult(index=index, order_ref=line.order_ref, outcome="rejected",
                                             reason="This order ref belongs to another event."))
                continue
            if win is None:
                win = EvWin(tenant_id=cmap.tenant_id, company_code=cmap.company_code, event_code=code,
                            order_ref=line.order_ref)
                self.db.add(win)
                existing[line.order_ref] = win
                is_change = True
            else:
                is_change = _win_differs(win, line)
            if not is_change:
                results.append(WinLineResult(index=index, order_ref=line.order_ref, outcome="unchanged"))
                continue
            _apply_win(win, line)
            changed.append(line.order_ref)
            delivery = open_deliveries.get(line.order_ref)
            if delivery is None:
                delivery = EvDelivery(tenant_id=cmap.tenant_id, map_id=cmap.id, kind=KIND_WIN,
                                      event_code=code, order_ref=line.order_ref, attempts=0,
                                      status=DELIVERY_HELD)
                self.db.add(delivery)
                open_deliveries[line.order_ref] = delivery
            delivery.status = DELIVERY_PENDING if cmap.send_wins_to_crm else DELIVERY_HELD
            results.append(WinLineResult(index=index, order_ref=line.order_ref, outcome="accepted"))
        self.db.commit()

        if cmap.send_wins_to_crm and changed:
            pending = [open_deliveries[ref] for ref in dict.fromkeys(changed)]
            self.dispatch_wins(cmap.tenant_id, pending)
        results.sort(key=lambda r: r.index)
        return WinsResult(results=results)

    # ── R2: forward wins ─────────────────────────────────────────────────────
    def dispatch_wins(self, tenant_id: str, deliveries: Sequence[EvDelivery]) -> None:
        """Send win deliveries to the CRM, grouped per (company, event) and
        chunked at the R2 limit - one request per chunk, never one per win."""
        if not deliveries:
            return
        maps = {m.id: m for m in self.repo.maps_by_ids(tenant_id, list({d.map_id for d in deliveries}))}
        crm = self.crm_install(tenant_id)
        groups: Dict[Tuple[str, str], List[EvDelivery]] = {}
        for d in deliveries:
            groups.setdefault((d.map_id, d.event_code), []).append(d)
        for (map_id, event_code), group in groups.items():
            cmap = maps.get(map_id)
            for start in range(0, len(group), MAX_WINS_PER_CALL):
                self._send_wins_chunk(tenant_id, cmap, crm, event_code, group[start:start + MAX_WINS_PER_CALL])
        self.db.commit()

    def _send_wins_chunk(
        self,
        tenant_id: str,
        cmap: Optional[EvCompanyMap],
        crm: Optional[CrmInstall],
        event_code: str,
        chunk: List[EvDelivery],
    ) -> None:
        now = _now()
        for d in chunk:
            d.attempts = (d.attempts or 0) + 1
            d.last_attempt_at = now

        def fail_all(reason: str) -> None:
            for d in chunk:
                d.status = DELIVERY_FAILED
                d.last_error = reason[:300]
            logger.info("events relay: %s win deliveries failed: %s", len(chunk), reason)

        if cmap is None:
            return fail_all("The company link was removed.")
        if crm is None or not crm.base_url or not crm.wins_key:
            return fail_all("The CRM connection is missing. Add it under Settings > Integrations.")
        try:
            validate_public_https_url(crm.base_url, subject="CRM address")
        except OutboundUrlError as exc:
            return fail_all(str(exc))

        wins = {w.order_ref: w for w in self.repo.wins_by_order_refs(
            tenant_id, cmap.company_code, [d.order_ref for d in chunk])}
        lines: List[Dict[str, Any]] = []
        for d in chunk:
            win = wins.get(d.order_ref)
            if win is None:
                continue
            try:
                winner = decrypt_secret(win.winner_enc)
            except (InvalidToken, ValueError):
                continue
            lines.append({
                "order_ref": win.order_ref,
                "product_code": win.product_code,
                "qty": win.qty,
                "price": win.price,
                "winner_name": winner.get("name", ""),
                "winner_phone": winner.get("phone", ""),
                "status": win.status,
                "won_at": win.won_at,
                "paid_at": win.paid_at,
                "lapsed_at": win.lapsed_at,
            })
        if not lines:
            return fail_all("The win could not be read back.")

        url = crm.base_url + R2_PATH.format(company=cmap.company_code, code=event_code)
        try:
            with _client(WINS_TIMEOUT) as client:
                response = client.post(url, json={"v": 1, "wins": lines},
                                       headers={"X-API-Key": crm.wins_key})
        except httpx.HTTPError:
            return fail_all("Could not reach the CRM.")
        finally:
            del lines  # personal data leaves memory with the request
        if response.status_code != 200:
            return fail_all(_refusal("The CRM", response))
        try:
            results = {str(r.get("order_ref")): r for r in (response.json().get("results") or [])
                       if isinstance(r, dict)}
        except (ValueError, AttributeError):
            return fail_all("The CRM answered in a shape the relay could not read.")
        sent_at = _now()
        for d in chunk:
            r = results.get(d.order_ref)
            outcome = (r or {}).get("outcome")
            if outcome in ("created", "updated", "unchanged"):
                d.status = DELIVERY_SENT
                d.sent_at = sent_at
                d.last_error = None
            else:
                d.status = DELIVERY_FAILED
                reason = str((r or {}).get("reason") or "")[:200]
                d.last_error = (f"The CRM skipped it: {reason}" if outcome == "skipped"
                                else "The CRM did not report a result for it.")
        logger.info("events relay: win chunk of %s -> CRM %s", len(chunk), response.status_code)

    # ── admin: send now / retry ──────────────────────────────────────────────
    def send_now(self, tenant_id: str, ids: Sequence[str]) -> Dict[str, int]:
        """Send held or failed deliveries. A delivery whose switch is still OFF
        (or already sent) is skipped - nothing goes out unless switched on."""
        deliveries = self.repo.deliveries_by_ids(tenant_id, ids)
        maps = {m.id: m for m in self.repo.maps_by_ids(tenant_id, list({d.map_id for d in deliveries}))}
        crm = self.crm_install(tenant_id)
        events: List[EvDelivery] = []
        wins: List[EvDelivery] = []
        skipped = len(set(ids)) - len(deliveries)
        for d in deliveries:
            cmap = maps.get(d.map_id)
            switch = cmap is not None and (
                cmap.send_to_ecohub if d.kind == KIND_EVENT_CHANGED else cmap.send_wins_to_crm
            )
            if d.status == DELIVERY_SENT or not switch:
                skipped += 1
                continue
            d.status = DELIVERY_PENDING
            (events if d.kind == KIND_EVENT_CHANGED else wins).append(d)
        self.db.commit()
        for d in events:
            self.dispatch_event(d, maps[d.map_id], crm)
        self.dispatch_wins(tenant_id, wins)
        attempted = events + wins
        sent = sum(1 for d in attempted if d.status == DELIVERY_SENT)
        return {"done": sent, "skipped": skipped, "failed": len(attempted) - sent}


# ── helpers ───────────────────────────────────────────────────────────────────
def _safe_errors(exc: ValidationError) -> str:
    """Field path + message only - NEVER the input value (it may be a phone)."""
    parts = []
    for err in exc.errors(include_input=False, include_url=False)[:5]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg', 'invalid')}" if loc else str(err.get("msg", "invalid")))
    return "; ".join(parts)[:300] or "Invalid."


def _win_differs(win: EvWin, line: WinLine) -> bool:
    try:
        winner = decrypt_secret(win.winner_enc)
    except (InvalidToken, ValueError):
        return True
    return (
        win.product_code != line.product_code
        or win.qty != line.qty
        or win.price != line.price
        or win.status != line.status
        or win.won_at != line.won_at
        or win.paid_at != line.paid_at
        or win.lapsed_at != line.lapsed_at
        or winner.get("name") != line.winner_name
        or winner.get("phone") != line.winner_phone
    )


def _apply_win(win: EvWin, line: WinLine) -> None:
    win.product_code = line.product_code
    win.qty = line.qty
    win.price = line.price
    win.status = line.status
    win.won_at = line.won_at
    win.paid_at = line.paid_at
    win.lapsed_at = line.lapsed_at
    win.winner_enc = encrypt_secret({"name": line.winner_name, "phone": line.winner_phone})


def _merge_standing(snapshots: List[List[Dict[str, Any]]]) -> List[StandingItem]:
    """One standing per product across every mapped tenant: bids and units add
    up, the lowest/highest winning bid is the min/max. A single snapshot passes
    through unchanged."""
    merged: Dict[str, Dict[str, Any]] = {}
    for items in snapshots:
        for raw in items:
            item = StandingItem.model_validate(raw)
            cur = merged.get(item.product_code)
            if cur is None:
                merged[item.product_code] = item.model_dump()
                continue
            cur["bids"] += item.bids
            cur["units_with_winning_bid"] = format(
                Decimal(cur["units_with_winning_bid"]) + Decimal(item.units_with_winning_bid), "f")
            for key, pick in (("lowest_winning_bid", min), ("highest_winning_bid", max)):
                values = [Decimal(v) for v in (cur[key], getattr(item, key)) if v is not None]
                cur[key] = format(pick(values), "f") if values else None
    return [StandingItem.model_validate(v) for v in merged.values()]
