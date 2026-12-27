/**
 * The Branch step's named paths (ecohub-nextjs #1476). Mirror of the backend
 * `branch_actions`: each path's edges leave from a port named after its id, so
 * renaming or reordering a path keeps them.
 */
import type { RuleCondition, RuleGroup } from '@/types/rules';

export const BRANCH_TYPE = 'logic.branch';
export const ELSE_PORT = 'else';
export const ELSE_LABEL = 'Else';
export const MAX_BRANCH_PATHS = 10;
export const MAX_PATH_NAME = 60;

/** Steps whose outgoing ports are their own: never offered as a swap for, or
 * of, another step, which would strand the connections. */
export function ownsPorts(type: string | undefined): boolean {
  return type === BRANCH_TYPE || type === 'logic.jump';
}

export interface BranchPath {
  id: string;
  name: string;
  conditions: RuleGroup | null;
}

export function branchPaths(config: Record<string, unknown>): BranchPath[] {
  const paths = config.paths;
  if (!Array.isArray(paths)) return [];
  return paths
    .slice(0, MAX_BRANCH_PATHS)
    .filter((p): p is BranchPath => Boolean(p) && typeof p === 'object');
}

/** The step's ports, top to bottom as its card draws them. */
export function branchPorts(config: Record<string, unknown>): string[] {
  return [...branchPaths(config).map((p) => p.id), ELSE_PORT];
}

export function branchPortLabel(
  config: Record<string, unknown>,
  port: string,
): string {
  if (port === ELSE_PORT) return ELSE_LABEL;
  return branchPaths(config).find((p) => p.id === port)?.name ?? '';
}

function hasRule(node: RuleCondition | RuleGroup): boolean {
  return node.kind === 'condition' || node.rules.some(hasRule);
}

/** What stops the step from being published. */
export function branchIssues(
  label: string,
  config: Record<string, unknown>,
): string[] {
  const paths = branchPaths(config);
  if (!paths.length) return [`"${label}" needs at least one path.`];
  const issues: string[] = [];
  const names = new Set<string>();
  for (const path of paths) {
    const name = (path.name ?? '').trim();
    if (!name) {
      issues.push(`"${label}": every path needs a name.`);
      continue;
    }
    const folded = name.toLowerCase();
    if (names.has(folded) || folded === ELSE_PORT) {
      issues.push(`"${label}": two paths have the same name "${name}".`);
    }
    names.add(folded);
    if (!path.conditions || !hasRule(path.conditions)) {
      issues.push(`"${label}": path "${name}" has no rule.`);
    }
  }
  return issues;
}
