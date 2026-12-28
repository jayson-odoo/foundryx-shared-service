/**
 * Tidy keeps a condition's true branch under its true port and the false
 * branch under its false port, with no crossing lines (reported in the
 * workflow builder feedback of 23 Dec 2026: Tidy swapped the true and false
 * nodes and crossed the two lines).
 */
import { describe, expect, it } from 'vitest';
import { tidyLayout, type TidyEdge, type TidyNode } from './tidy-layout';

const card = (id: string, ports: readonly string[] = ['out']): TidyNode => ({
  id,
  width: 240,
  height: 72,
  ports,
});
const IF_PORTS = ['true', 'false'] as const;

describe('tidyLayout', () => {
  it('puts the true branch left of the false branch, whichever line was drawn first', () => {
    const nodes = [
      card('opened'),
      card('ifGotHi', IF_PORTS),
      card('sendReply'),
      card('addTag'),
    ];
    const edges: TidyEdge[] = [
      { source: 'opened', target: 'ifGotHi' },
      // The false line was drawn first; the order of lines must not matter.
      { source: 'ifGotHi', target: 'addTag', sourcePort: 'false' },
      { source: 'ifGotHi', target: 'sendReply', sourcePort: 'true' },
    ];
    const at = tidyLayout(nodes, edges);

    expect(at.sendReply.x).toBeLessThan(at.addTag.x);
    expect(at.sendReply.y).toBe(at.addTag.y);
    expect(at.ifGotHi.y).toBeGreaterThan(at.opened.y);
    expect(at.sendReply.y).toBeGreaterThan(at.ifGotHi.y);
  });

  it('keeps every node of the true subtree left of every node of the false subtree', () => {
    const nodes = [
      card('opened'),
      card('ifGotHi', IF_PORTS),
      card('falseStep'),
      card('falseNext'),
      card('trueStep'),
      card('trueWait'),
      card('trueNext'),
    ];
    const edges: TidyEdge[] = [
      { source: 'opened', target: 'ifGotHi' },
      { source: 'ifGotHi', target: 'falseStep', sourcePort: 'false' },
      { source: 'falseStep', target: 'falseNext' },
      { source: 'ifGotHi', target: 'trueStep', sourcePort: 'true' },
      { source: 'trueStep', target: 'trueWait' },
      { source: 'trueWait', target: 'trueNext' },
    ];
    const at = tidyLayout(nodes, edges);
    const rightEdge = (id: string) => at[id].x + 240;

    const trueSide = ['trueStep', 'trueWait', 'trueNext'];
    const falseSide = ['falseStep', 'falseNext'];
    const trueRight = Math.max(...trueSide.map(rightEdge));
    const falseLeft = Math.min(...falseSide.map((id) => at[id].x));
    // Disjoint columns: no line of one branch can cross into the other.
    expect(trueRight).toBeLessThan(falseLeft);
  });

  it('places every node of a looping graph and never stacks two on one spot', () => {
    const nodes = [
      card('opened'),
      card('ask', ['answer', 'timeout']),
      card('retry'),
      card('done'),
    ];
    const edges: TidyEdge[] = [
      { source: 'opened', target: 'ask' },
      { source: 'ask', target: 'done', sourcePort: 'answer' },
      { source: 'ask', target: 'retry', sourcePort: 'timeout' },
      { source: 'retry', target: 'ask' }, // a loop back
    ];
    const at = tidyLayout(nodes, edges);

    expect(Object.keys(at).sort()).toEqual(['ask', 'done', 'opened', 'retry']);
    const spots = new Set(Object.values(at).map((p) => `${p.x},${p.y}`));
    expect(spots.size).toBe(4);
  });
});
