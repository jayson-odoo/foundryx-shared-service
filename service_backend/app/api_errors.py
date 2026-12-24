"""Structured error envelope for the public gateway API (`/api/v1/*`).

Every public-API error returns ``{"error": {"code", "message", "details"?}}``
with a stable, machine-readable ``code`` (plan sprint-1/01 AC-01-36). Internal
(session-authed) endpoints keep FastAPI's default ``{"detail": …}`` shape.
"""
import logging
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

from app.db_errors import error_code_of

logger = logging.getLogger(__name__)

PUBLIC_API_PREFIX = "/api/v1/"


class ApiError(Exception):
    """Raise inside a public `/api/v1/*` handler to emit the structured envelope."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: Optional[Any] = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers: dict[str, str] = {}

    def with_retry_after(self, seconds: int) -> "ApiError":
        """Attach a ``Retry-After`` header (429 throttling). Returns self so it
        chains at the raise site."""
        self.headers["Retry-After"] = str(int(seconds))
        return self

    def to_body(self) -> dict:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details is not None:
            err["details"] = self.details
        return {"error": err}


class FieldRefusal(HTTPException):
    """A refused save on an internal endpoint that knows which form field is
    wrong: ``detail`` stays the plain sentence, ``fieldErrors`` sits beside it
    (``{"config.host": "..."}``, the form's own field names)."""

    def __init__(self, status_code: int, field: str, message: str):
        super().__init__(status_code, message)
        self.field_errors = {field: message}


def _scrub_secrets(errors: Any) -> Any:
    """A validation error echoes the rejected ``input``; never for a secret.
    An error on a secret-named field (token, secret, password, api key...)
    loses its input; a whole-object input (e.g. a missing field reports the
    entire body) is passed through the activity-log ``redact``, which masks
    secret-named keys and keeps the rest."""
    from app.activity_log.redaction import MASK, _is_secret_key, redact

    if not isinstance(errors, (list, tuple)):
        return errors
    out = []
    for err in errors:
        if not isinstance(err, dict):
            out.append(err)
            continue
        err = dict(err)
        loc = err.get("loc") or ()
        if any(isinstance(part, str) and _is_secret_key(part) for part in loc):
            if "input" in err:
                err["input"] = MASK
            err.pop("ctx", None)
        elif isinstance(err.get("input"), (dict, list, tuple)):
            err["input"] = redact(err["input"])
        out.append(err)
    return out


def _encodable(value: Any) -> Any:
    """Scrub lone UTF-16 surrogates from echoed validation input: they cannot be
    UTF-8 encoded, so the 422 response itself would otherwise 500 (AC-19-44)."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, list):
        return [_encodable(v) for v in value]
    if isinstance(value, dict):
        return {_encodable(k): _encodable(v) for k, v in value.items()}
    return value


BUSY_MESSAGE = "This record is busy with another change. Please try again in a moment."
BUSY_RETRY_AFTER_SECONDS = 5
_LOCK_NOT_AVAILABLE = "55P03"


def install_api_error_handler(app: FastAPI) -> None:
    @app.exception_handler(DBAPIError)
    async def _handle_db_error(request: Request, exc: DBAPIError) -> JSONResponse:  # noqa: ANN202
        # Only a lock-wait timeout becomes the busy answer; every other
        # database error keeps today's unhandled 500 behaviour.
        if error_code_of(exc) != _LOCK_NOT_AVAILABLE:
            raise exc
        route = request.scope.get("route")
        template = getattr(route, "path", None) or "<unmatched>"
        logger.warning("lock wait timed out on %s %s", request.method, template)
        headers = {"Retry-After": str(BUSY_RETRY_AFTER_SECONDS)}
        if request.url.path.startswith(PUBLIC_API_PREFIX):
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content=ApiError(503, "busy_try_again", BUSY_MESSAGE).to_body(),
                headers=headers,
            )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"detail": BUSY_MESSAGE},
            headers=headers,
        )

    @app.exception_handler(FieldRefusal)
    async def _handle_field_refusal(_: Request, exc: FieldRefusal) -> JSONResponse:  # noqa: ANN202
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "fieldErrors": exc.field_errors},
        )

    @app.exception_handler(ApiError)
    async def _handle_api_error(_: Request, exc: ApiError) -> JSONResponse:  # noqa: ANN202
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.to_body(),
            headers=exc.headers or None,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation(  # noqa: ANN202
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Public gateway paths get the structured envelope (AC-01-36); internal
        # endpoints keep FastAPI's default {detail:[...]} shape.
        if request.url.path.startswith(PUBLIC_API_PREFIX):
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                content=ApiError(
                    422,
                    "invalid_request",
                    "Request validation failed.",
                    _encodable(jsonable_encoder(_scrub_secrets(exc.errors()))),
                ).to_body(),
            )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"detail": _encodable(jsonable_encoder(_scrub_secrets(exc.errors())))},
        )
