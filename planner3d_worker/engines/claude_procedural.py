"""Mac wiring of the shared ``claude-procedural`` engine (``planner3d_engine``): the API key
comes from the login keychain, spend goes to the JSONL ledger file, scripts run under the
macOS ``sandbox-exec`` profile. The engine itself lives in
``service_backend/planner3d_engine/claude_procedural.py`` (one copy, also run by Shared Service)."""

from __future__ import annotations

from typing import Any

from planner3d_engine.claude_procedural import ClaudeProceduralEngine as _SharedEngine
from planner3d_engine.claude_procedural import EngineFailure

from planner3d_worker import keychain

KEY_ACCOUNT = "planner3d"
KEY_SERVICE = "anthropic-api-key"

__all__ = ["ClaudeProceduralEngine", "EngineFailure", "keychain_client"]


def keychain_client() -> Any:
    try:
        key = keychain.read_secret(KEY_ACCOUNT, KEY_SERVICE)
    except keychain.KeychainError:
        raise EngineFailure("no_api_key", "no Anthropic API key in the keychain") from None
    import anthropic

    return anthropic.Anthropic(api_key=key)


class ClaudeProceduralEngine(_SharedEngine):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("client_factory", keychain_client)
        super().__init__(*args, **kwargs)
