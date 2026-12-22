import { describe, expect, it } from 'vitest';
import { HISTORY_LIMIT, canUndo, record, startHistory, undo } from './history';

describe('planner undo', () => {
  it('undoes changes in reverse order', () => {
    let h = startHistory({ n: 0 });
    h = record(h, { n: 1 });
    h = record(h, { n: 2 });
    expect(undo(h).present.n).toBe(1);
    expect(undo(undo(h)).present.n).toBe(0);
    expect(canUndo(undo(undo(h)))).toBe(false);
  });

  it('records nothing for an unchanged design', () => {
    const h = startHistory({ n: 0 });
    expect(record(h, h.present)).toBe(h);
  });

  it('keeps at most the limit', () => {
    let h = startHistory(0);
    for (let i = 1; i <= HISTORY_LIMIT + 10; i++) h = record(h, i);
    expect(h.past).toHaveLength(HISTORY_LIMIT);
  });
});
