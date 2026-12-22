import { describe, expect, it, vi } from 'vitest';
import type { FilterCondition, ListQuery } from '@/types/resource';
import { fakeAdapter } from '../testing';
import type { HostSourceKind, LeadSource } from '../types';
import { fetchSources, toSourceQuery } from './source-rows';

const own: LeadSource = {
  id: 'a',
  platform: 'facebook',
  name: 'Page',
  status: 'LIVE',
  pageId: '1',
  pageName: 'Page',
  formsMode: 'all',
  needsMapping: [],
  fieldMap: {},
  lastLeadAt: null,
  createdAt: '2026-11-01T00:00:00Z',
};
const kind = (list: HostSourceKind['list']): HostSourceKind => ({
  key: 'own_form',
  label: 'Own form',
  list,
  create: { open: vi.fn() },
});
const base: ListQuery = { page: 0, pageSize: 25 };

describe('toSourceQuery', () => {
  it('flattens the filter to statuses and channels, and ignores OR groups rather than narrowing wrongly', () => {
    const rule: FilterCondition = { kind: 'condition', field: 'status', operator: 'in', value: ['LIVE'] };
    expect(toSourceQuery({ ...base, filter: { kind: 'group', combinator: 'and', rules: [rule] } }).statuses).toEqual(['LIVE']);
    expect(toSourceQuery({ ...base, filter: { kind: 'group', combinator: 'or', rules: [rule] } }).statuses).toEqual([]);
  });
});

describe('fetchSources', () => {
  it('lets the service page the list when the host adds no kind', async () => {
    const listSources = vi.fn().mockResolvedValue({ data: [own], total: 60 });
    const res = await fetchSources(fakeAdapter({ listSources }), [], { ...base, page: 2 }, vi.fn());
    expect(res).toEqual({ data: [own], total: 60, page: 2 });
  });

  it("joins the host's own sources, and filters and sorts over both", async () => {
    const adapter = fakeAdapter({ allSources: async () => [own] });
    const forms = kind(async () => [{ id: 'a', name: 'Counter form', status: 'LIVE', createdAt: '2026-11-02T00:00:00Z' }]);
    const all = await fetchSources(adapter, [forms], { ...base, sort: { id: 'createdAt', desc: true } }, vi.fn());
    expect(all.data.map((r) => r.id)).toEqual(['own_form:a', 'a']);
    const found = await fetchSources(adapter, [forms], { ...base, search: 'own form' }, vi.fn());
    expect(found.data.map((r) => r.name)).toEqual(['Counter form']);
  });

  it('still shows the other sources when a host kind fails, and says which one', async () => {
    const failed = vi.fn();
    const broken = kind(() => Promise.reject(new Error('down')));
    const res = await fetchSources(fakeAdapter({ allSources: async () => [own] }), [broken], base, failed);
    expect(res.data).toHaveLength(1);
    expect(failed).toHaveBeenCalledWith(broken);
  });
});
