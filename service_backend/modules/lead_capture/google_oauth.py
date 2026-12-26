"""Google's OAuth 2.0 web server flow, shared by the Google Ads and the Google
Forms sign-in (doc: https://developers.google.com/identity/protocols/oauth2/web-server).

A subclass names its own OAuth client and scopes; the two never fall back to
each other. Every token rides the ``Authorization`` header or the token
endpoint's body, never a URL. Errors carry a short code and a plain message,
never a token or a body.

Dev rule: with no client id, nothing calls Google and canned answers come back.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import httpx

TOKEN_URL = "https://oauth2.googleapis.com/token"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
# Google does not accept our own client: a setting on this server is wrong.
CLIENT_ERRORS = ("invalid_client", "deleted_client", "disabled_client")
TIMEOUT = 15.0
DEV_EMAIL = "signed-in@example.com"


class GoogleError(Exception):
    """``code``: ``login_failed`` | ``token_invalid`` | ``refused`` |
    ``unreachable``. ``message`` is safe to show and to log."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def json_object(res: httpx.Response) -> Dict[str, Any]:
    try:
        body = res.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


class GoogleOAuthClient:
    scopes: Tuple[str, ...] = ()

    def __init__(self, client: Optional[httpx.Client] = None):
        self._client = client

    def _http(self) -> httpx.Client:
        return self._client or httpx.Client(timeout=TIMEOUT)

    def _oauth_client(self) -> Tuple[str, str]:
        """``(client id, client secret)``; an empty id = simulated."""
        raise NotImplementedError

    def exchange_code(self, code: str, redirect_uri: Optional[str]) -> Dict[str, Any]:
        """``{"accessToken", "refreshToken", "scopes": [..], "expiresIn", "dev"}``."""
        client_id, client_secret = self._oauth_client()
        if not client_id:
            return {"accessToken": "dev", "refreshToken": "dev", "scopes": list(self.scopes), "expiresIn": 3600, "dev": True}
        try:
            res = self._http().post(
                TOKEN_URL,
                data={
                    "code": code,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri or "",
                    "grant_type": "authorization_code",
                },
            )
        except httpx.HTTPError:
            raise GoogleError("unreachable", "Google could not be reached. Try again.") from None
        body = json_object(res)
        if res.status_code != 200 or not body.get("access_token"):
            raise GoogleError("login_failed", "Google did not finish the sign-in. Try again.")
        expires = body.get("expires_in")
        return {
            "accessToken": str(body["access_token"]),
            "refreshToken": str(body.get("refresh_token") or ""),
            "scopes": str(body.get("scope") or "").split(),
            "expiresIn": expires if isinstance(expires, int) and not isinstance(expires, bool) else 3600,
            "dev": False,
        }

    def refresh(self, refresh_token: str, *, other_client: bool = False) -> str:
        """A fresh access token. ``token_invalid`` only when Google says this
        sign-in is over (``invalid_grant``): an outage, a limit or a wrong
        client setting on this server is ``unreachable`` and is tried again,
        so it never asks every customer to sign in again.

        ``other_client``: the sign-in was made with another Client ID. Google
        knowing today's client and still refusing (any 400 but a client error)
        then means the sign-in is over too, whatever word Google uses."""
        client_id, client_secret = self._oauth_client()
        if not client_id:
            return "dev"
        try:
            res = self._http().post(
                TOKEN_URL,
                data={
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.HTTPError:
            raise GoogleError("unreachable", "Google could not be reached. Try again.") from None
        body = json_object(res)
        if res.status_code == 200 and body.get("access_token"):
            return str(body["access_token"])
        error = body.get("error")
        if error == "invalid_grant" or (
            other_client and res.status_code in (400, 401) and error and error not in CLIENT_ERRORS
        ):
            raise GoogleError("token_invalid", "Google stopped sharing this account. Sign in again.")
        raise GoogleError("unreachable", "Google could not be reached. Try again.")

    def email(self, access_token: str, *, dev: bool) -> Optional[str]:
        if dev:
            return DEV_EMAIL
        try:
            res = self._http().get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
        except httpx.HTTPError:
            return None
        value = json_object(res).get("email") if res.status_code == 200 else None
        return str(value)[:254] if value else None
