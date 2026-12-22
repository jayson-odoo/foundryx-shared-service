import { describe, expect, it, vi } from 'vitest';

const history = vi.hoisted(() => vi.fn());
vi.mock('@/services/integration-service', () => ({ integrationService: { history } }));

import { connectionHistoryRows } from './connection-history';

describe('connectionHistoryRows', () => {
  it('names who and which fields changed, with no from or to value', async () => {
    history.mockResolvedValue([
      { id: '2', at: '2026-12-22T08:00:00Z', who: 'Operator', action: 'changed', fields: ['Client secret', 'Offer Google Forms'] },
      { id: '1', at: '2026-12-22T07:00:00Z', who: null, action: 'connected', fields: [] },
    ]);
    const rows = await connectionHistoryRows('c1');
    expect(history).toHaveBeenCalledWith('c1');
    expect(rows.map((r) => [r.who, r.action, r.from, r.to])).toEqual([
      ['Operator', 'Changed Client secret, Offer Google Forms', null, null],
      [null, 'Connected', null, null],
    ]);
  });
});
