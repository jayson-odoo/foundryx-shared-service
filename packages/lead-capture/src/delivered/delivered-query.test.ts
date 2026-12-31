import { describe, expect, it } from 'vitest';
import type { FilterCondition, ListQuery } from '@/types/resource';
import { toDeliveredLeadQuery } from './delivered-query';

const rule = (field: string, operator: FilterCondition['operator'], value: FilterCondition['value'] = null) =>
  ({ kind: 'condition', field, operator, value }) as const;
const ask = (rules: FilterCondition[], rest: Partial<ListQuery> = {}) =>
  toDeliveredLeadQuery({ page: 0, pageSize: 25, filter: { kind: 'group', combinator: 'and', rules }, ...rest });

describe('toDeliveredLeadQuery', () => {
  it('carries the source, channel, state and test filters', () => {
    expect(
      ask([
        rule('platform', 'in', ['facebook', 'google']),
        rule('source', 'in', ['src-1']),
        rule('status', 'in', ['NONE']),
        rule('isTest', 'is_false'),
      ]),
    ).toMatchObject({ platforms: ['facebook', 'google'], sourceIds: ['src-1'], statuses: ['NONE'], isTest: false });
  });

  it('carries the received time: between, half open, after and before', () => {
    expect(ask([rule('receivedAt', 'between', ['a', 'b'])])).toMatchObject({ receivedFrom: 'a', receivedTo: 'b' });
    expect(ask([rule('receivedAt', 'between', ['', 'b'])])).toMatchObject({ receivedFrom: undefined, receivedTo: 'b' });
    expect(ask([rule('receivedAt', 'after', 'a')]).receivedTo).toBeUndefined();
    expect(ask([rule('receivedAt', 'after', 'a')]).receivedFrom).toBe('a');
    expect(ask([rule('receivedAt', 'before', 'b')]).receivedTo).toBe('b');
  });

  it('asks for the whole last day, its last millisecond included', () => {
    expect(ask([rule('receivedAt', 'between', ['a', '2026-11-19T15:59:59.999Z'])]).receivedTo).toBe('2026-11-19T16:00:00.000Z');
  });

  it('sends only a sort the service knows', () => {
    expect(ask([], { sort: { id: 'email', desc: true } }).sort).toEqual({ id: 'email', desc: true });
    expect(ask([], { sort: { id: 'lastAttemptAt', desc: true } }).sort).toEqual({ id: 'lastAttemptAt', desc: true });
    expect(ask([], { sort: { id: 'lastError', desc: false } }).sort).toEqual({ id: 'lastError', desc: false });
    expect(ask([], { sort: { id: 'name', desc: true } }).sort).toBeNull(); // stored encrypted
  });
});
