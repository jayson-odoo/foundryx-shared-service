import type { ListQuery, SortState } from '@/types/resource';
import { conditionsOf, valuesOf } from '../sources/source-rows';
import type { DeliveredLeadQuery } from '../types';

const SORTS = new Set([
  'receivedAt', 'sourceName', 'platform', 'formName', 'email', 'phone', 'isTest', 'deliveryStatus', 'lastAttemptAt', 'lastError',
]);

const SORT_KEY = 'foundryx-lead-capture:lead-capture.delivered-leads:sort';
const NEWEST: SortState = { id: 'receivedAt', desc: true };

/** The sort this person left the list on, kept in this browser as its column widths are. */
export function rememberedSort(): SortState {
  try {
    const sort = JSON.parse(window.localStorage.getItem(SORT_KEY) ?? 'null') as Partial<SortState> | null;
    return sort?.id && SORTS.has(sort.id) ? { id: sort.id, desc: sort.desc === true } : NEWEST;
  } catch {
    return NEWEST;
  }
}

/** The list's last day ends at its last millisecond; the service leaves the
 * time it is given out, so the day needs the next one. */
const after = (end: string) => (end.endsWith('.999Z') ? new Date(Date.parse(end) + 1).toISOString() : end);

export function rememberSort(sort: SortState | null | undefined): void {
  try {
    if (sort) window.localStorage.setItem(SORT_KEY, JSON.stringify(sort));
    else window.localStorage.removeItem(SORT_KEY);
  } catch {
    /* storage blocked: the sort lasts until the page closes */
  }
}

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
    if (operator === 'between') Object.assign(query, { receivedFrom: first || undefined, receivedTo: last ? after(last) : undefined });
    if (operator === 'after' && first) query.receivedFrom = first;
    if (operator === 'before' && first) query.receivedTo = first;
  }
  return query;
}
