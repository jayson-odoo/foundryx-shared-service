"""The Jump to step (ecohub-nextjs #1484): go back to an earlier step, at most
a set number of times per run, then continue on the ``limit`` port.

The jump is the step's config, never an edge, so the graph stays loop-free. The
executor does the going back; this module decides whether to.
"""
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.workflow_engine.schemas import WorkflowDefinitionModel

JUMP_TYPE = "logic.jump"
LIMIT_PORT = "limit"
# The outcome that sends the walk back; no edge leaves from it.
JUMPED = "jump"
DEFAULT_JUMPS = 3
MAX_JUMPS = 10


def _jump_limit(config: Any) -> Optional[int]:
    """The configured number of jumps, or ``None`` when it is not 1..10."""
    raw = (config or {}).get("maxJumps")
    if raw is None or raw == "":
        return DEFAULT_JUMPS
    try:
        value = int(str(raw))
    except ValueError:
        return None
    return value if 1 <= value <= MAX_JUMPS else None


def descendants(doc: WorkflowDefinitionModel, node_id: str) -> set:
    """Every node reachable from ``node_id`` by edges, itself not included."""
    out: Dict[str, List[str]] = {}
    for edge in doc.edges:
        out.setdefault(edge.source, []).append(edge.target)
    seen: set = set()
    stack = [node_id]
    while stack:
        for target in out.get(stack.pop(), []):
            if target not in seen:
                seen.add(target)
                stack.append(target)
    seen.discard(node_id)
    return seen


def jump_config_issues(label: str, doc: WorkflowDefinitionModel, node_id: str) -> List[str]:
    """What stops a Jump to step from being published."""
    node = next(n for n in doc.nodes if n.id == node_id)
    issues: List[str] = []
    if _jump_limit(node.config) is None:
        issues.append(f'"{label}": the number of jumps is 1 to {MAX_JUMPS}.')
    target_id = str(node.config.get("targetNodeId") or "")
    target = next((n for n in doc.nodes if n.id == target_id), None)
    if not target_id:
        issues.append(f'"{label}": choose the step to jump to.')
    elif target is None:
        issues.append(f'"{label}" jumps to a step that was removed.')
    elif target.id == node_id:
        issues.append(f'"{label}" cannot jump to itself.')
    elif target.kind == "trigger":
        issues.append(f'"{label}" cannot jump to the trigger.')
    elif node_id not in descendants(doc, target.id):
        issues.append(f'"{label}" can only jump to an earlier step on its own path.')
    return issues


def jump(db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    counter = f"_workflow.jumps.{ctx.get('_workflow.nodeId')}"
    done = int(ctx.get(counter) or 0)
    target = str(config.get("targetNodeId") or "")
    limit = _jump_limit(config)
    if not target or limit is None:
        raise RuntimeError("This jump is not configured.")
    if done >= limit:
        return {"branch": LIMIT_PORT, "jumps": done}
    ctx[counter] = done + 1
    return {"branch": JUMPED, "jumps": done + 1, "target": target}
