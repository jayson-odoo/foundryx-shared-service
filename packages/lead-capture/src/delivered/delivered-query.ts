import type { ListQuery } from '@/types/resource';
import { conditionsOf, valuesOf } from '../sources/source-rows';
import type { DeliveredLeadQuery } from '../types';

const SORTS = new Set([
  'receivedAt', 'sourceName', 'platform', 'formName', 'email', 'phone', 'isTest', 'deliveryStatus', 'lastAttemptAt', 'lastError',
]);

/** The list shell's query as the adapter's plain one. Days arrive as exact
 * times already (`lib/date-filter.ts`). */
export function toDeliveredLeadQuery({ page, pageSize, search, sort, filter }: ListQuery): DeliveredLeadQuery {
  const query: DeliveredLeadQuery = {
    page,
    pageSize,
    search: search || undefined,
    sort: sort && SORTS.has(sort.id) ? sort : null,
    platforms: valuesOf(filter, 'platform'),
    sourceIds: valuesOf(filter, 'source'),
    statuses: valuesOf(filter, 'status'),
  };
  for (const { field, operator, value } of conditionsOf(filter)) {
    if (field === 'isTest') query.isTest = operator === 'is_true';
    if (field !== 'receivedAt') continue;
    const [first, last] = Array.isArray(value) ? value : [String(value ?? '')];
    if (operator === 'between') Object.assign(query, { receivedFrom: first || undefined, receivedTo: last || undefined });
    if (operator === 'after' && first) query.receivedFrom = first;
    if (operator === 'before' && first) query.receivedTo = first;
  }
  return query;
}
