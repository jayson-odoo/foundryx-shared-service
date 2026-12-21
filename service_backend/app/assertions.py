"""Shared helpers for externally signed assertions (FOSS-27).

Every ``jwt.decode`` of an assertion signed by another system (the CRM's
feedback embed, a webchat host) passes ``options={"require_exp": True}``: a
signed assertion without ``exp`` would never expire. This module turns the
verify failure into the one plain message a consumer can act on.
"""
from jose import jwt
from jose.exceptions import JWTError

EXP_REQUIRED_MESSAGE = "Assertion must carry an exp claim."
VERIFY_FAILED_MESSAGE = "Assertion verification failed."


def assertion_failure_message(assertion: str) -> str:
    """The 401 message for a failed assertion verify: say that ``exp`` is
    required when the assertion carries none, else the generic message (the
    signature is never confirmed or denied in words)."""
    try:
        claims = jwt.get_unverified_claims(assertion)
    except (JWTError, ValueError, TypeError):
        return VERIFY_FAILED_MESSAGE
    if isinstance(claims, dict) and "exp" not in claims:
        return EXP_REQUIRED_MESSAGE
    return VERIFY_FAILED_MESSAGE


# An assertion lives at most 15 minutes (the documented lifetime is
# ``iat + 900``), plus the same clock-skew tolerance the embeds give ``iat``.
# A longer-lived signed assertion is a replayable credential.
MAX_ASSERTION_LIFETIME_SECONDS = 900
EXP_SKEW_SECONDS = 60
EXP_TOO_FAR_MESSAGE = "Assertion exp must be at most 15 minutes ahead."


def exp_too_far(claims: dict, now_ts: float) -> bool:
    """True when ``exp`` lies further ahead than an assertion may live."""
    exp = claims.get("exp")
    return isinstance(exp, (int, float)) and exp > now_ts + MAX_ASSERTION_LIFETIME_SECONDS + EXP_SKEW_SECONDS
