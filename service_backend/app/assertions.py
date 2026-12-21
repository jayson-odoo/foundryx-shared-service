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
