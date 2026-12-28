/**
 * Tidy for the workflow canvas: a top-to-bottom tree layout that keeps each
 * branch under the port it leaves from. A node's children sit left to right in
 * the order of its ports (an IF node's true port is on the left, false on the
 * right), and every subtree gets its own column range, so the lines of two
 * branches never cross. dagre, used before, orders siblings by its own
 * crossing heuristic and ignores ports, so it could put the false branch under
 * the true port and cross the two lines.
 *
 * A node reached from two parents (branches that join again) sits under the
 * first parent the walk reaches, in port order; a line back to an earlier node
 * is ignored for ranking. Pure function - the caller persists the positions.
 */

export interface TidyNode {
  id: string;
  width: number;
  height: number;
  /** The node's source ports, left to right as the node draws them. */
  ports: readonly string[];
}

export interface TidyEdge {
  source: string;
  target: string;
  /** The port the line leaves from; `out` when absent. */
  sourcePort?: string;
}

export interface TidyOptions {
  /** Horizontal space between neighbouring subtrees. */
  gapX?: number;
  /** Vertical space between ranks. */
  gapY?: number;
  /** Space around the whole drawing. */
  margin?: number;
}

export function tidyLayout(
  nodes: readonly TidyNode[],
  edges: readonly TidyEdge[],
  { gapX = 60, gapY = 130, margin = 40 }: TidyOptions = {},
): Record<string, { x: number; y: number }> {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const portIndex = (edge: TidyEdge): number => {
    const ports = byId.get(edge.source)?.ports ?? [];
    const i = ports.indexOf(edge.sourcePort ?? 'out');
    return i < 0 ? ports.length : i;
  };
  // Out-edges in port order; Array.prototype.sort is stable, so lines from
  // the same port keep the order they were drawn in.
  const outs = new Map<string, TidyEdge[]>();
  const hasParent = new Set<string>();
  for (const edge of edges) {
    if (!byId.has(edge.source) || !byId.has(edge.target)) continue;
    if (edge.source === edge.target) continue;
    outs.set(edge.source, [...(outs.get(edge.source) ?? []), edge]);
    hasParent.add(edge.target);
  }
  Array.from(outs.values()).forEach((list) =>
    list.sort((a, b) => portIndex(a) - portIndex(b)),
  );

  // Depth-first walk in port order: the first visit claims a node as a tree
  // child, and a line to a node still on the walk's path is a loop back.
  const children = new Map<string, string[]>();
  const forward = new Map<string, string[]>();
  const roots: string[] = [];
  const state = new Map<string, 'open' | 'done'>();
  const visit = (id: string) => {
    state.set(id, 'open');
    for (const edge of outs.get(id) ?? []) {
      const seen = state.get(edge.target);
      if (seen === 'open') continue;
      forward.set(id, [...(forward.get(id) ?? []), edge.target]);
      if (seen === 'done') continue;
      children.set(id, [...(children.get(id) ?? []), edge.target]);
      visit(edge.target);
    }
    state.set(id, 'done');
  };
  const startFrom = (id: string) => {
    if (state.has(id)) return;
    roots.push(id);
    visit(id);
  };
  for (const n of nodes) if (!hasParent.has(n.id)) startFrom(n.id);
  // Nodes only reachable inside a loop have a parent but no root above them.
  for (const n of nodes) startFrom(n.id);

  // Rank = longest path from a root over the forward lines, so a node always
  // sits below every node that leads to it.
  const rank = new Map<string, number>();
  const rankOf = (id: string): number => {
    const known = rank.get(id);
    if (known !== undefined) return known;
    let r = 0;
    for (const n of nodes) {
      if ((forward.get(n.id) ?? []).includes(id))
        r = Math.max(r, rankOf(n.id) + 1);
    }
    rank.set(id, r);
    return r;
  };
  for (const n of nodes) rankOf(n.id);

  const span = new Map<string, number>();
  const spanOf = (id: string): number => {
    const kids = children.get(id) ?? [];
    const own = byId.get(id)!.width;
    const total =
      kids.reduce((sum, k) => sum + spanOf(k), 0) +
      gapX * Math.max(0, kids.length - 1);
    const width = Math.max(own, total);
    span.set(id, width);
    return width;
  };

  const centerX = new Map<string, number>();
  const place = (id: string, left: number) => {
    const kids = children.get(id) ?? [];
    const width = span.get(id)!;
    if (kids.length === 0) {
      centerX.set(id, left + width / 2);
      return;
    }
    const total =
      kids.reduce((sum, k) => sum + span.get(k)!, 0) + gapX * (kids.length - 1);
    let cursor = left + (width - total) / 2;
    for (const k of kids) {
      place(k, cursor);
      cursor += span.get(k)! + gapX;
    }
    const first = centerX.get(kids[0])!;
    const last = centerX.get(kids[kids.length - 1])!;
    centerX.set(id, (first + last) / 2);
  };
  let left = margin;
  for (const root of roots) {
    spanOf(root);
    place(root, left);
    left += span.get(root)! + gapX;
  }

  const rowHeight: number[] = [];
  for (const n of nodes) {
    const r = rank.get(n.id)!;
    rowHeight[r] = Math.max(rowHeight[r] ?? 0, n.height);
  }
  const rowTop: number[] = [];
  let top = margin;
  for (let r = 0; r < rowHeight.length; r++) {
    rowTop[r] = top;
    top += (rowHeight[r] ?? 0) + gapY;
  }

  const positions: Record<string, { x: number; y: number }> = {};
  for (const n of nodes) {
    positions[n.id] = {
      x: centerX.get(n.id)! - n.width / 2,
      y: rowTop[rank.get(n.id)!],
    };
  }
  return positions;
}
