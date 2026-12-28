"""Values a condition reads at the moment its step runs (ecohub-nextjs #1475).

The run context holds what the trigger and the earlier steps sent. A module can
also offer values read live: it registers a provider for a key prefix (the
omnichannel module owns ``contact.``), and the provider is asked only for the
keys the step's rules name. Core never learns what a contact is.

A provider raises when it cannot answer, which fails the step: nothing is
guessed. The values are never stored in the run or written to a log.
"""
from typing import Any, Callable, Dict, Iterable, Optional, Set

from sqlalchemy.orm import Session

from app.rule_engine.evaluator import collect_fact_keys

# (db, tenant_id, ctx, keys) -> {key: value}
Provider = Callable[[Session, str, Dict[str, Any], Set[str]], Dict[str, Any]]

_PROVIDERS: Dict[str, Provider] = {}


def register_condition_facts(prefix: str, provider: Provider) -> None:
    """Idempotent - modules re-register on every boot."""
    _PROVIDERS[prefix] = provider


def condition_facts(
    db: Session,
    tenant_id: str,
    ctx: Dict[str, Any],
    trees: Iterable[Optional[Dict[str, Any]]],
) -> Dict[str, Any]:
    """The facts to evaluate ``trees`` against: the run context, plus the live
    values their rules name. The context itself is not changed."""
    keys: Set[str] = set()
    for tree in trees:
        if isinstance(tree, dict):
            keys |= {k for k in collect_fact_keys(tree) if isinstance(k, str)}
    live: Dict[str, Any] = {}
    for prefix, provider in _PROVIDERS.items():
        wanted = {k for k in keys if k.startswith(prefix)}
        if wanted:
            live.update(provider(db, tenant_id, ctx, wanted))
    return {**ctx, **live} if live else ctx
