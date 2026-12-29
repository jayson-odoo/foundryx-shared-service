/**
 * The Jump to step (ecohub-nextjs #1484). Mirror of the backend
 * `jump_actions`: going back is the step's config, never an edge, so a loop
 * still cannot be drawn by hand.
 */
import type { WorkflowDefinition, WorkflowNode } from '@/types/workflows';

export const JUMP_TYPE = 'logic.jump';
export const LIMIT_PORT = 'limit';
export const DEFAULT_JUMPS = 3;
export const MAX_JUMPS = 10;

/** Every node reachable from `nodeId` by edges, itself not included. */
function descendants(doc: WorkflowDefinition, nodeId: string): Set<string> {
  const seen = new Set<string>();
  const stack = [nodeId];
  while (stack.length) {
    const id = stack.pop();
    for (const e of doc.edges) {
      if (e.source !== id || seen.has(e.target)) continue;
      seen.add(e.target);
      stack.push(e.target);
    }
  }
  seen.delete(nodeId);
  return seen;
}

/** The steps a jump may go back to: those on the way to it, never the trigger. */
export function earlierSteps(
  doc: WorkflowDefinition,
  nodeId: string,
): WorkflowNode[] {
  return doc.nodes.filter(
    (n) =>
      n.id !== nodeId &&
      n.kind !== 'trigger' &&
      descendants(doc, n.id).has(nodeId),
  );
}

/** What stops the step from being published. */
export function jumpIssues(
  label: string,
  doc: WorkflowDefinition,
  node: WorkflowNode,
): string[] {
  const issues: string[] = [];
  const raw = node.config.maxJumps;
  const limit =
    raw === undefined || raw === null || raw === ''
      ? DEFAULT_JUMPS
      : Number(raw);
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_JUMPS) {
    issues.push(`"${label}": the number of jumps is 1 to ${MAX_JUMPS}.`);
  }
  const targetId = String(node.config.targetNodeId ?? '');
  const target = doc.nodes.find((n) => n.id === targetId);
  if (!targetId) {
    issues.push(`"${label}": choose the step to jump to.`);
  } else if (!target) {
    issues.push(`"${label}" jumps to a step that was removed.`);
  } else if (target.id === node.id) {
    issues.push(`"${label}" cannot jump to itself.`);
  } else if (target.kind === 'trigger') {
    issues.push(`"${label}" cannot jump to the trigger.`);
  } else if (!descendants(doc, target.id).has(node.id)) {
    issues.push(`"${label}" can only jump to an earlier step on its own path.`);
  }
  return issues;
}
