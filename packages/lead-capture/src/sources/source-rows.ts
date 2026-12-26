/**
 * The Sources list with the host's own kinds in it: one row shape for both,
 * and one page of the joined list. Without host kinds the service pages the
 * list itself and nothing here runs.
 */
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import type { FilterCondition, FilterGroup, ListQuery, ListResult } from '@/types/resource';
import type { HostSource, HostSourceKind, LeadCaptureAdapter, LeadSource, SourceQuery } from '../types';
import { PLATFORM_LABELS } from './source-status';

/** One row: a source of the shared service, or one of the host's own. */
export type SourceRow = LeadSource & {
  host?: { kind: HostSourceKind; id: string };
  /** Its channel is switched off, so nothing is read and nothing can be asked. */
  channelOff?: boolean;
};

/** `<kind>:<id>`: a host id can never collide with a service id. */
function hostRow(kind: HostSourceKind, source: HostSource): SourceRow {
  return {
    id: `${kind.key}:${source.id}`,
    platform: kind.key,
    name: source.name,
    status: source.status,
    pageId: null,
    pageName: source.account ?? null,
    formsMode: null,
    needsMapping: [],
    fieldMap: {},
    lastLeadAt: source.lastLeadAt ?? null,
    createdAt: source.createdAt,
    host: { kind, id: source.id },
  };
}

export const channelLabel = (row: SourceRow): string =>
  row.host?.kind.label ?? PLATFORM_LABELS[row.platform] ?? row.platform;

/** The conditions that all apply (an "any of" group has none here). */
export function conditionsOf(group: FilterGroup | null | undefined): FilterCondition[] {
  if (!group || group.combinator !== 'and') return [];
  return group.rules.flatMap((rule) => (rule.kind === 'group' ? conditionsOf(rule) : [rule]));
}

export function valuesOf(group: FilterGroup | null | undefined, field: string): string[] {
  return conditionsOf(group)
    .filter((rule) => rule.field === field)
    .flatMap(({ value }) => (Array.isArray(value) ? value.map(String) : value ? [String(value)] : []));
}

/** The list shell's query as the adapter's plain one. */
export function toSourceQuery(query: ListQuery): SourceQuery {
  return {
    page: query.page,
    pageSize: query.pageSize,
    search: query.search || undefined,
    sort: query.sort ?? null,
    statuses: valuesOf(query.filter, 'status'),
    platforms: valuesOf(query.filter, 'platform'),
  };
}

const JOINED: ClientListSpec<SourceRow> = {
  searchText: (r) => [r.name, r.pageName ?? '', channelLabel(r)],
  value: (r, field) => {
    switch (field) {
      case 'platform':
        return r.platform;
      case 'name':
        return r.name;
      case 'pageName':
        return r.pageName;
      case 'status':
        return r.status;
      case 'needsMapping':
        return r.needsMapping.length;
      case 'leads7d':
        return r.leads7d ?? null;
      case 'lastLeadAt':
        return r.lastLeadAt;
      case 'createdAt':
        return r.createdAt;
      default:
        return null;
    }
  },
};

/** One page of a list already held here. */
export function pageSources(rows: SourceRow[], query: SourceQuery): { data: SourceRow[]; total: number } {
  const kept = rows.filter(
    (r) =>
      (query.statuses.length === 0 || query.statuses.includes(r.status)) &&
      (query.platforms.length === 0 || query.platforms.includes(r.platform)),
  );
  const { data, total } = applyClientQuery(kept, { ...query, sort: query.sort ?? undefined }, JOINED);
  return { data, total };
}

/** Marks the Google Forms rows while that channel is off. Read with every
 * page, so a switch shows on the next load; not known = shown as on. */
async function markOff(adapter: LeadCaptureAdapter, rows: SourceRow[]): Promise<SourceRow[]> {
  const isForm = (r: SourceRow) => r.platform === 'google_forms' && !r.host;
  if (!adapter.channels || !rows.some(isForm)) return rows;
  const on = await adapter.channels().catch(() => null);
  if (!on || on.includes('google_forms')) return rows;
  return rows.map((r) => (isForm(r) ? { ...r, channelOff: true } : r));
}

/** One page. A host kind that fails to load is reported and left out; the
 * other rows still show. */
export async function fetchSources(
  adapter: LeadCaptureAdapter,
  hostKinds: HostSourceKind[],
  query: ListQuery,
  onHostError: (kind: HostSourceKind) => void,
): Promise<ListResult<SourceRow>> {
  if (hostKinds.length === 0) {
    const res = await adapter.listSources(toSourceQuery(query));
    return { data: await markOff(adapter, res.data), total: res.total, page: query.page };
  }
  const [own, ...hosts] = await Promise.all([
    adapter.allSources(),
    ...hostKinds.map(async (kind) => {
      try {
        return (await kind.list()).map((s) => hostRow(kind, s));
      } catch {
        onHostError(kind);
        return [];
      }
    }),
  ]);
  const { data, total } = pageSources([...own, ...hosts.flat()], toSourceQuery(query));
  return { data: await markOff(adapter, data), total, page: query.page };
}
