"""The Google calls a Google Forms source needs: read one form's questions and
its answers (Forms API v1, https://forms.googleapis.com/$discovery/rest?version=v1).

Only the narrow scope ``drive.file``: the app sees the forms a person picks in
Google's picker and nothing else in their Drive.

Its OAuth client is the platform's Google Forms connection
(``google_forms_app``) and never the Google Ads one. In practice mode, or with
a ``dev`` sign-in, nothing calls Google and two sample forms with answers come
back.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx

from .google_forms_app import FORMS_BASE, GoogleFormsApp
from .google_oauth import GoogleError, GoogleOAuthClient, json_object
from .mapping import RESPONDENT_EMAIL, iso_z

logger = logging.getLogger(__name__)

FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
LOGIN_SCOPES = ("openid", "email", FILE_SCOPE)
PAGE_SIZE = 500
UNTITLED = "Untitled question"
_SURROGATE_RE = re.compile("[\ud800-\udfff]")
_FORM_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_TIME_RE = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?(Z|[+-]\d\d:\d\d)$")
_CHOICE_TYPES = {"RADIO": "radio", "CHECKBOX": "checkbox", "DROP_DOWN": "dropdown"}
_QUESTION_TYPES = (
    ("fileUploadQuestion", "file"),
    ("scaleQuestion", "scale"),
    ("ratingQuestion", "rating"),
    ("dateQuestion", "date"),
    ("timeQuestion", "time"),
)
UNREACHABLE = "Google could not be reached. It is tried again on the next run."
NOT_FOUND = "Google cannot find this form. It may have been deleted, or it was not shared with this sign-in."
NOT_ALLOWED = "Google does not let this account read this form. Ask the form's owner for edit access, or choose another form."


@dataclass(frozen=True)
class FormRead:
    title: str
    questions: List[Dict[str, Any]]  # [{"key", "label", "type", "options": [{"key", "value"}]}]


def valid_form_id(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if _FORM_ID_RE.fullmatch(text) else None


def parse_time(value: Any) -> Optional[datetime]:
    """Google's RFC 3339 time, with up to nine fraction digits."""
    found = _TIME_RE.match(value) if isinstance(value, str) else None
    if found is None:
        return None
    whole, fraction, zone = found.groups()
    try:
        parsed = datetime.fromisoformat(f"{whole}{(fraction or '.0')[:7].ljust(7, '0')}{'+00:00' if zone == 'Z' else zone}")
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc)


# ── simulated forms (practice mode: dev + tests) ─────────────────────────
_DEV_QUESTIONS = [
    {"key": "1a2b3c01", "label": "Your name", "type": "text", "options": []},
    {"key": "1a2b3c02", "label": "Mobile number", "type": "text", "options": []},
    {
        "key": "1a2b3c03",
        "label": "What are you looking for?",
        "type": "checkbox",
        "options": [{"key": v, "value": v} for v in ("Bathroom", "Kitchen", "Lighting")],
    },
]
DEV_FORMS: List[Dict[str, str]] = [
    {"id": "sample-form-enquiry", "name": "Sample enquiry form"},
    {"id": "sample-form-showroom", "name": "Sample showroom visit"},
]


def _dev_response(form_id: str, n: int, at: str, looking_for: Tuple[str, ...]) -> Dict[str, Any]:
    values = {"1a2b3c01": (f"Sample Person {n}",), "1a2b3c02": (f"+1555010000{n}",), "1a2b3c03": looking_for}
    return {
        "responseId": f"{form_id}-response-{n}",
        "createTime": at,
        "lastSubmittedTime": at,
        "answers": {k: {"questionId": k, "textAnswers": {"answers": [{"value": v} for v in vs]}} for k, vs in values.items()},
    }


def _dev_responses(form_id: str, since: Optional[datetime]) -> List[Dict[str, Any]]:
    """Two old answers for an import; one new answer for the first normal run."""
    if since is not None:
        return [_dev_response(form_id, 3, iso_z(since) or "", ("Bathroom", "Lighting"))]
    return [
        _dev_response(form_id, 1, "2026-01-05T02:00:00Z", ("Kitchen",)),
        _dev_response(form_id, 2, "2026-01-06T02:00:00Z", ("Bathroom", "Kitchen")),
    ]


# ── reading Google's shapes ─────────────────────────────────────────────────

def _dict(value: Any) -> Dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str:
    return " ".join(value.split()) if isinstance(value, str) else ""


def _choice(choice: Dict[str, Any]) -> Tuple[str, List[Dict[str, str]]]:
    values = [_text(_dict(o).get("value")) for o in _list(choice.get("options"))]
    return _CHOICE_TYPES.get(str(choice.get("type")), "radio"), [{"key": v, "value": v} for v in values if v]


def _question(question: Dict[str, Any], label: str) -> Optional[Dict[str, Any]]:
    key = question.get("questionId")
    if not isinstance(key, str) or not key:
        return None
    kind, options = "text", []
    if isinstance(question.get("choiceQuestion"), dict):
        kind, options = _choice(question["choiceQuestion"])
    elif _dict(question.get("textQuestion")).get("paragraph"):
        kind = "paragraph"
    else:
        kind = next((name for field, name in _QUESTION_TYPES if isinstance(question.get(field), dict)), "text")
    return {"key": key[:200], "label": (label or UNTITLED)[:200], "type": kind, "options": options}


def read_form(body: Dict[str, Any]) -> FormRead:
    """Google's ``Form`` -> its title and questions, in form order. A grid row
    is its own question; a form that collects email addresses has one more."""
    info = _dict(body.get("info"))
    questions: List[Optional[Dict[str, Any]]] = []
    for item in (_dict(i) for i in _list(body.get("items"))):
        title = _text(item.get("title"))
        single = _dict(item.get("questionItem")).get("question")
        if isinstance(single, dict):
            questions.append(_question(single, title))
        group = _dict(item.get("questionGroupItem"))
        columns = _dict(_dict(group.get("grid")).get("columns"))
        for row in (_dict(q) for q in _list(group.get("questions"))):
            words = " - ".join(w for w in (title, _text(_dict(row.get("rowQuestion")).get("title"))) if w)
            questions.append(_question({**row, "choiceQuestion": columns}, words))
    if _dict(body.get("settings")).get("emailCollectionType") in ("VERIFIED", "RESPONDER_INPUT"):
        questions.append({"key": RESPONDENT_EMAIL, "label": "Email", "type": "email", "options": []})
    return FormRead(
        title=(_text(info.get("title")) or _text(info.get("documentTitle")) or "Google Form")[:200],
        questions=[q for q in questions if q],
    )


def storable(value: Any) -> Any:
    """Google's JSON with half characters (a lone surrogate, which no database
    or answer can carry) shown as the replacement character."""
    if isinstance(value, str):
        return _SURROGATE_RE.sub("\ufffd", value)
    if isinstance(value, list):
        return [storable(v) for v in value]
    if isinstance(value, dict):
        return {storable(k): storable(v) for k, v in value.items()}
    return value


def answers_from_response(response: Dict[str, Any], labels: Dict[str, str]) -> List[Dict[str, Any]]:
    """One ``FormResponse`` -> ``[{"key", "label", "values"}]`` in the order of
    ``labels`` (question id -> its words); a file upload gives file names only.
    The respondent's email comes last, so a mapped question fills first."""
    given = _dict(response.get("answers"))
    out: List[Dict[str, Any]] = []
    for key in [k for k in labels if k in given] + [k for k in given if k not in labels]:
        answer = _dict(given[key])
        texts = [_dict(a).get("value") for a in _list(_dict(answer.get("textAnswers")).get("answers"))]
        files = [_dict(a).get("fileName") for a in _list(_dict(answer.get("fileUploadAnswers")).get("answers"))]
        values = [v.replace("\x00", "") for v in texts + files if isinstance(v, str)]
        out.append({"key": str(key)[:200], "label": labels.get(key) or UNTITLED, "values": values})
    email = response.get("respondentEmail")
    if isinstance(email, str) and email:
        out.append({"key": RESPONDENT_EMAIL, "label": "Email", "values": [email]})
    return out


# ── the client ──────────────────────────────────────────────────────────────

def _refusal(res: httpx.Response) -> GoogleError:
    """``refused`` = this sign-in cannot read this form (a person must act);
    ``unreachable`` = a limit, an outage or this server's own Google set-up."""
    error = _dict(json_object(res).get("error"))
    reasons = {str(_dict(d).get("reason")) for d in _list(error.get("details"))}
    if res.status_code == 401:
        return GoogleError("token_invalid", "Google stopped sharing this account. Sign in again.")
    if res.status_code == 404:
        return GoogleError("refused", NOT_FOUND)
    if res.status_code == 403 and not reasons & {"SERVICE_DISABLED", "RATE_LIMIT_EXCEEDED", "BILLING_DISABLED"}:
        return GoogleError("refused", NOT_ALLOWED)
    return GoogleError("unreachable", UNREACHABLE)


class GoogleFormsClient(GoogleOAuthClient):
    scopes = LOGIN_SCOPES

    def __init__(self, app: GoogleFormsApp, client: Optional[httpx.Client] = None):
        super().__init__(client)
        self.app = app

    def _oauth_client(self) -> Tuple[str, str]:
        return self.app.client_id, self.app.client_secret

    def _get(self, path: str, access_token: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        try:
            res = self._http().get(
                f"{FORMS_BASE}/{path}", params=params, headers={"Authorization": f"Bearer {access_token}"}
            )
        except httpx.HTTPError:
            raise GoogleError("unreachable", UNREACHABLE) from None
        if res.status_code != 200:
            logger.info("google forms read refused (status %s)", res.status_code)
            raise _refusal(res)
        return storable(json_object(res))

    def form(self, access_token: str, form_id: str, *, dev: bool) -> FormRead:
        if dev:
            name = next((f["name"] for f in DEV_FORMS if f["id"] == form_id), None)
            if name is None:
                raise GoogleError("refused", NOT_FOUND)
            return FormRead(title=name, questions=[dict(q) for q in _DEV_QUESTIONS])
        return read_form(self._get(form_id, access_token))

    def check_answers(self, access_token: str, form_id: str, *, dev: bool) -> None:
        """Raise when this sign-in may not read the form's answers."""
        if not dev:
            self._get(f"{form_id}/responses", access_token, {"pageSize": 1})

    def response_pages(
        self, access_token: str, form_id: str, *, since: Optional[datetime], dev: bool
    ) -> Iterator[List[Dict[str, Any]]]:
        """Every page of answers; ``since`` = only those submitted from then on."""
        if dev:
            yield _dev_responses(form_id, since)
            return
        params: Dict[str, Any] = {"pageSize": PAGE_SIZE}
        if since is not None:
            params["filter"] = f"timestamp >= {iso_z(since)}"
        while True:
            body = self._get(f"{form_id}/responses", access_token, params)
            yield [r for r in _list(body.get("responses")) if isinstance(r, dict)]
            token = body.get("nextPageToken")
            if not isinstance(token, str) or not token or token == params.get("pageToken"):
                return
            params = {**params, "pageToken": token}
