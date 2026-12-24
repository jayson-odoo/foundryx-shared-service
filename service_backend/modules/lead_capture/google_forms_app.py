"""Our Google app for Google Forms: the platform's own integration connection.

Settings > Integrations of the PLATFORM tenant holds it (provider
``google_forms``): the app is ours, so only platform operators see or change
it and every tenant just uses the channel. ``load`` reads the row each time,
so a changed key or switch works at once. No connection = not offered.

The page's switch: ``on`` | ``off`` | ``practice`` (sample forms, nothing
calls Google; never on production). The secret and the picker key are stored
encrypted and are left out of every repr.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session

from app.config import settings
from app.integrations.base import FieldProblem, TestResult
from app.models.connection import Connection
from app.models.tenant import PLATFORM_TENANT_ID
from app.secrets import decrypt_secret

from .google_oauth import TIMEOUT, TOKEN_URL, json_object

PROVIDER = "google_forms"
FORMS_BASE = "https://forms.googleapis.com/v1/forms"
CALLBACK_PATH = "/wa-callback"  # the one sign-in popup page
SWITCH_ON, SWITCH_OFF, SWITCH_PRACTICE = "on", "off", "practice"
PRACTICE_ENVIRONMENTS = frozenset({"development", "dev", "local", "test", "staging"})
_CLIENT_ID_RE = re.compile(r"^\d+-[A-Za-z0-9_]+\.apps\.googleusercontent\.com$")


@dataclass(frozen=True)
class GoogleFormsApp:
    client_id: str
    client_secret: str = field(repr=False)
    picker_api_key: str = field(repr=False)

    @property
    def simulated(self) -> bool:
        return not self.client_id

    @property
    def project_number(self) -> Optional[str]:
        """The picker's project number: the first part of the client id."""
        first = self.client_id.split("-", 1)[0]
        return first if first.isdigit() else None


PRACTICE_APP = GoogleFormsApp("", "", "")


def practice_allowed() -> bool:
    return (settings.environment or "").strip().lower() in PRACTICE_ENVIRONMENTS


def load(db: Session) -> Optional[GoogleFormsApp]:
    """The app as saved right now; None = Google Forms is not offered."""
    row = (
        db.query(Connection)
        .filter(
            Connection.tenant_id == PLATFORM_TENANT_ID, Connection.provider == PROVIDER, Connection.is_active.is_(True)
        )
        .first()
    )
    if row is None:
        return None
    config = row.config_json or {}
    if config.get("switch") == SWITCH_PRACTICE:
        return PRACTICE_APP if practice_allowed() else None
    if config.get("switch") != SWITCH_ON:
        return None
    try:
        secrets = decrypt_secret(row.credentials_json)
    except (InvalidToken, ValueError):
        return None
    app = GoogleFormsApp(
        str(config.get("clientId") or "").strip(),
        str(secrets.get("clientSecret") or "").strip(),
        str(secrets.get("pickerApiKey") or "").strip(),
    )
    return app if app.client_id and app.client_secret and app.picker_api_key else None


def _origin() -> str:
    return settings.frontend_url.rstrip("/")


class GoogleFormsProvider:
    provider = PROVIDER
    type = "google_forms"
    title = "Google Forms"
    description = "Our own Google app: every workspace connects its Google Forms through it."
    icon = "clipboard-list"
    test_label = "Test connection"
    test_target = None
    platform_only = True

    def copy_values(self) -> List[Dict[str, str]]:
        """What Google asks for when its client and its key are made."""
        return [
            {"label": "Authorised JavaScript origin", "value": _origin()},
            {"label": "Authorised redirect URI", "value": f"{_origin()}{CALLBACK_PATH}"},
        ]

    def fields(self) -> List[Dict[str, Any]]:
        switch = [{"value": SWITCH_ON, "label": "On"}, {"value": SWITCH_OFF, "label": "Off"}]
        if practice_allowed():
            switch.append({"value": SWITCH_PRACTICE, "label": "Practice (sample forms)"})
        real = {"field": "switch", "values": [SWITCH_ON]}  # hidden otherwise; the stored keys stay
        return [
            {
                "key": "switch", "label": "Offer Google Forms", "type": "select", "required": True,
                "options": switch, "defaultValue": SWITCH_ON,
            },
            {
                "key": "clientId", "label": "Client ID", "type": "text", "required": True,
                "placeholder": "1234567890-abc.apps.googleusercontent.com", "showWhen": real,
            },
            {"key": "clientSecret", "label": "Client secret", "type": "password", "required": True, "secret": True, "showWhen": real},
            {"key": "pickerApiKey", "label": "Picker API key", "type": "password", "required": True, "secret": True, "showWhen": real},
        ]

    def validate_config(self, config: Dict[str, Any]) -> Optional[str]:
        switch = config.get("switch")
        if switch == SWITCH_PRACTICE:
            return None if practice_allowed() else FieldProblem("switch", "Practice is not available on this server.")
        if switch not in (SWITCH_ON, SWITCH_OFF):
            return FieldProblem("switch", "Choose On or Off.")
        if switch == SWITCH_OFF:
            return None
        if not _CLIENT_ID_RE.fullmatch(str(config.get("clientId") or "").strip()):
            return FieldProblem("clientId", "The Client ID must look like 1234567890-abc.apps.googleusercontent.com.")
        return None

    def validate_credentials(self, config: Dict[str, Any], credentials: Dict[str, Any]) -> Optional[str]:
        """On with a key missing would look saved and offer nothing."""
        if config.get("switch") != SWITCH_ON:
            return None
        for key, label in (("clientSecret", "Client secret"), ("pickerApiKey", "Picker API key")):
            if not str(credentials.get(key) or "").strip():
                return FieldProblem(key, f"The {label} is missing.")
        return None

    # ── the Test button ──────────────────────────────────────────────────
    def _http(self) -> httpx.Client:
        return httpx.Client(timeout=TIMEOUT)

    def test(self, config: Dict[str, Any], credentials: Dict[str, Any], target: Optional[str] = None) -> TestResult:
        if config.get("switch") == SWITCH_PRACTICE:
            return TestResult(True, "Practice mode: sample forms only, Google is not used.")
        client_id = str(config.get("clientId") or "").strip()
        secret = str(credentials.get("clientSecret") or "").strip()
        key = str(credentials.get("pickerApiKey") or "").strip()
        for value, label in ((client_id, "Client ID"), (secret, "Client secret"), (key, "Picker API key")):
            if not value:
                return TestResult(False, f"The {label} is missing.")
            if not value.isascii():
                return TestResult(False, f"The {label} has a character Google never uses. Copy it again from Google.")
        try:
            problem = self._client_problem(client_id, secret) or self._key_problem(key)
        except httpx.HTTPError:
            return TestResult(False, "Google could not be reached. Try again.")
        if problem:
            return TestResult(False, problem)
        return TestResult(True, "Google accepts the Client ID, the Client secret and the Picker API key.")

    def _client_problem(self, client_id: str, secret: str) -> Optional[str]:
        """A refresh with a token that cannot exist: Google checks the client
        first, so ``invalid_grant`` means the ID and the secret are right."""
        with self._http() as http:
            res = http.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token", "refresh_token": "connection-test",
                    "client_id": client_id, "client_secret": secret,
                },
            )
        body = json_object(res)
        error = body.get("error")
        if error == "invalid_grant":
            return None
        if error == "invalid_client":
            if "secret" in str(body.get("error_description") or "").lower():
                return "The Client secret does not belong to this Client ID. Copy it again from Google."
            return "Google does not know this Client ID, or the Client secret is wrong. Copy both again from Google."
        if error in ("unauthorized_client", "deleted_client", "disabled_client"):
            return "Google does not let this Client ID be used. Check in Google that it is a Web application and is switched on."
        return "Google gave no clear answer about the Client ID. Try again."

    def _key_problem(self, key: str) -> Optional[str]:
        """Asked as our own page would (``Referer``), key in a header. A form
        needs a sign-in too, so a good key still ends in a refusal: only what
        Google says about the KEY counts."""
        with self._http() as http:
            res = http.get(
                f"{FORMS_BASE}/connection-test", headers={"X-Goog-Api-Key": key, "Referer": f"{_origin()}/"}
            )
        if res.status_code == 429 or res.status_code >= 500:
            return "Google gave no clear answer about the Picker API key. Try again."
        error = json_object(res).get("error")
        details = error.get("details") if isinstance(error, dict) else None
        reasons = {d.get("reason") for d in details or [] if isinstance(d, dict)}
        if reasons & {"API_KEY_INVALID", "API_KEY_EXPIRED"}:
            return "Google does not know this Picker API key. Copy it again from Google."
        if "API_KEY_HTTP_REFERRER_BLOCKED" in reasons:
            return f"The Picker API key is not allowed on {_origin()}. Add that address to the key in Google."
        if reasons & {"API_KEY_IP_ADDRESS_BLOCKED", "API_KEY_ANDROID_APP_BLOCKED", "API_KEY_IOS_APP_BLOCKED"}:
            return "The Picker API key is limited to something other than websites. Limit it to websites in Google."
        if "SERVICE_DISABLED" in reasons:
            return "The Google Forms API is switched off in this Google project. Switch it on in Google."
        return None
