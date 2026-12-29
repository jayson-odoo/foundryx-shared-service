'use client';

import { useEffect, useMemo, useState } from 'react';
import { Card, CardContent } from '@/components/ui/card';
import { ResourceList, type ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import type { HistoryEntry } from '@/types/record-history';
import type { ListQuery, ListResult } from '@/types/resource';
import { historyColumns, historyCsv, historyFilterFields } from './history-columns';

/** What the server sorts and filters by; the other columns only show. */
const SERVER_FIELDS = ['at', 'who', 'action'];
const EXPORT_PAGE = 200;

export interface PagedRecordHistoryProps {
  viewKey: string;
  /** One page from the server: it searches, filters, sorts and pages. */
  fetchPage: (query: ListQuery) => Promise<ListResult<HistoryEntry>>;
  /** The action filter's choices, in the server's own values. */
  actions: { label: string; value: string }[];
}

/** The shared History view for a trail that can grow: `RecordHistory` with
 * every page asked of the server. */
export function PagedRecordHistory({ viewKey, fetchPage, actions }: PagedRecordHistoryProps) {
  const { formatDmyDateTime } = useDatetime();
  const [tick, setTick] = useState(0);

  // As in `RecordHistory`: a change can happen in another window.
  useEffect(() => {
    const reload = () => setTick((t) => t + 1);
    window.addEventListener('focus', reload);
    return () => window.removeEventListener('focus', reload);
  }, []);

  const config = useMemo<ResourceListConfig<HistoryEntry>>(
    () => ({
      viewKey,
      getRowId: (r) => r.id,
      rowHref: () => '#',
      fetcher: (query) => fetchPage(query),
      exporter: async (query, cols, ids) => {
        const all: HistoryEntry[] = [];
        for (let page = 0, total = 1; all.length < total; page += 1) {
          const res = await fetchPage({ ...query, page, pageSize: EXPORT_PAGE });
          if (res.data.length === 0) break;
          all.push(...res.data);
          total = res.total;
        }
        return historyCsv(ids?.length ? all.filter((r) => ids.includes(r.id)) : all, cols, formatDmyDateTime);
      },
      exportFilename: 'history',
      searchPlaceholder: 'Search history…',
      enableStatusViews: false,
      columns: historyColumns(formatDmyDateTime, SERVER_FIELDS),
      filterFields: historyFilterFields(actions).filter((f) => SERVER_FIELDS.includes(f.field)),
      exportColumns: historyColumns(formatDmyDateTime).map((c) => ({ id: c.id!, label: c.meta!.headerTitle! })),
      actions: [],
    }),
    // `tick`: a new config reads the page again.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [viewKey, fetchPage, actions, formatDmyDateTime, tick],
  );

  return (
    <Card>
      <CardContent className="py-4">
        <ResourceList config={config} hideHeader />
      </CardContent>
    </Card>
  );
}
