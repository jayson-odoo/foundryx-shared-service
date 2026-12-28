"""The Branch step (ecohub-nextjs #1476): named paths, each with its own rules,
checked top to bottom; the first that matches is taken, else ``else``.

The node is an ordinary branching action: its outgoing edges leave from a port
named after the path's id, so renaming or reordering a path keeps them.
"""
import re
from typing import Any, Dict, List

from sqlalchemy.orm import Session

from app.rule_engine.evaluator import collect_fact_keys, evaluate
from app.workflow_engine.condition_facts import condition_facts

BRANCH_TYPE = "logic.branch"
ELSE_PORT = "else"
MAX_PATHS = 10
MAX_PATH_NAME = 60
_PATH_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def branch_paths(config: Any) -> List[Dict[str, Any]]:
    """The stored paths that can be read, in their order."""
    paths = (config or {}).get("paths")
    if not isinstance(paths, list):
        return []
    return [p for p in paths[:MAX_PATHS] if isinstance(p, dict)]


def _path_name(path: Dict[str, Any]) -> str:
    return str(path.get("name") or "").strip()


def _has_rule(tree: Any) -> bool:
    return isinstance(tree, dict) and bool(collect_fact_keys(tree))


def branch_config_issues(label: str, config: Any) -> List[str]:
    """What stops a Branch step from being published."""
    paths = (config or {}).get("paths")
    if not isinstance(paths, list) or not paths:
        return [f'"{label}" needs at least one path.']
    if len(paths) > MAX_PATHS:
        return [f'"{label}" can have at most {MAX_PATHS} paths.']
    issues: List[str] = []
    ids: set = set()
    names: set = set()
    for path in paths:
        if not isinstance(path, dict):
            return [f'"{label}" has a path that cannot be read again.']
        path_id, name = str(path.get("id") or ""), _path_name(path)
        if not _PATH_ID_RE.match(path_id) or path_id == ELSE_PORT or path_id in ids:
            issues.append(f'"{label}" has a path that cannot be read again. Remove it and add it.')
        ids.add(path_id)
        if not name:
            issues.append(f'"{label}": every path needs a name.')
            continue
        if len(name) > MAX_PATH_NAME:
            issues.append(f'"{label}": a path name can have at most {MAX_PATH_NAME} characters.')
        if name.casefold() in names or name.casefold() == ELSE_PORT:
            issues.append(f'"{label}": two paths have the same name "{name}".')
        names.add(name.casefold())
        if not _has_rule(path.get("conditions")):
            issues.append(f'"{label}": path "{name}" has no rule.')
    return issues


def branch(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    paths = branch_paths(config)
    facts = condition_facts(db, tenant_id, ctx, [p.get("conditions") for p in paths])
    for path in paths:
        tree = path.get("conditions")
        # No rule is never a match (an IF with no rule always passes).
        if _has_rule(tree) and evaluate(tree, facts):
            return {"branch": str(path.get("id") or ""), "path": _path_name(path)}
    return {"branch": ELSE_PORT, "path": "Else"}
