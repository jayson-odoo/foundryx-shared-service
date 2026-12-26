import { describe, expect, it, vi } from 'vitest';

const history = vi.hoisted(() => vi.fn());
vi.mock('@/services/integration-service', () => ({ integrationService: { history } }));

import { connectionHistoryPage } from './connection-history';

describe('connectionHistoryPage', () => {
  it('names who and which fields changed, with no from or to value', async () => {
    history.mockResolvedValue({ total: 40, page: 1, data: [
      { id: '2', at: '2026-12-22T08:00:00Z', who: 'Operator', action: 'changed', fields: ['Client secret', 'Offer Google Forms'] },
      { id: '1', at: '2026-12-22T07:00:00Z', who: null, action: 'connected', fields: [] },
    ] });
    const query = { page: 1, pageSize: 25, search: 'x' };
    const res = await connectionHistoryPage('c1', query);
    expect(history).toHaveBeenCalledWith('c1', query);
    expect([res.total, res.page]).toEqual([40, 1]);
    expect(res.data.map((r) => [r.who, r.action, r.from, r.to])).toEqual([
      ['Operator', 'Changed Client secret, Offer Google Forms', null, null],
      [null, 'Connected', null, null],
    ]);
  });
});
