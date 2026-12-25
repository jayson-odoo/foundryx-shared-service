'use client';

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import Link from 'next/link';
import { FileText, LoaderCircleIcon } from 'lucide-react';
import type { ColumnDef } from '@tanstack/react-table';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { useDownloads } from '@/components/platform/document-drive/downloads-manager';
import { ResourceList, type ResourceAction, type ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { matchesFilterGroup, type ClientFilterValue } from '@/lib/client-filter';
import { toCsv } from '@/lib/csv';
import type { FilterFieldDef, ListQuery, ListResult } from '@/types/resource';
import type { HistoryEntry } from '@/types/record-history';

const DASH = '-';

const SORT_KEYS: Record<string, (r: HistoryEntry) => string> = {
  at: (r) => r.at ?? '',
  who: (r) => (r.who ?? '').toLowerCase(),
  onBehalfOf: (r) => (r.onBehalfOf ?? '').toLowerCase(),
  action: (r) => r.action.toLowerCase(),
  from: (r) => (r.from ?? '').toLowerCase(),
  to: (r) => (r.to ?? '').toLowerCase(),
};

function filterValue(r: HistoryEntry, field: string): ClientFilterValue {
  if (field === 'at') return r.at;
  if (field === 'who') return r.who;
  if (field === 'onBehalfOf') return r.onBehalfOf;
  if (field === 'action') return r.action;
  return null;
}

/** One page of a (small, fully loaded) history: search, filter, sort. Newest
 * first unless a column sort is chosen. */
export function historyPage(rows: HistoryEntry[], query: ListQuery): ListResult<HistoryEntry> {
  let data = rows;
  if (query.search) {
    const s = query.search.toLowerCase();
    data = data.filter((r) =>
      [r.who, r.onBehalfOf, r.action, r.from, r.to].some((v) => (v ?? '').toLowerCase().includes(s)),
    );
  }
  data = data.filter((r) => matchesFilterGroup(r, query.filter, filterValue));
  const sort = query.sort ?? { id: 'at', desc: true };
  const key = SORT_KEYS[sort.id];
  if (key) {
    const dir = sort.desc ? -1 : 1;
    data = [...data].sort((a, b) => dir * key(a).localeCompare(key(b)));
  }
  const start = query.page * query.pageSize;
  return { data: data.slice(start, start + query.pageSize), total: data.length, page: query.page };
}

const COLUMNS: { id: keyof typeof SORT_KEYS; title: string; size: number }[] = [
  { id: 'at', title: 'When', size: 210 },
  { id: 'who', title: 'Who', size: 160 },
  { id: 'onBehalfOf', title: 'On behalf of', size: 150 },
  { id: 'action', title: 'Action', size: 170 },
  { id: 'from', title: 'From', size: 200 },
  { id: 'to', title: 'To', size: 200 },
];

/** A history the server pages (it can grow without end), with its Excel file. */
export interface HistorySource {
  fetchPage: (query: ListQuery) => Promise<ListResult<HistoryEntry>>;
  /** Every action the record writes, for the Action filter. */
  actions: string[];
  /** Makes the file of the same rows and columns; answers a link to it. Called at download. */
  exportFile: (query: ListQuery, columns: string[], ids?: string[]) => Promise<string>;
  exportFilename: string;
}

interface ViewProps {
  /** Per-user column preferences key, e.g. `ideation.idea.history`. */
  viewKey: string;
}

export type RecordHistoryProps = ViewProps &
  (
    | {
        /** Loads the record's whole history (records keep it small). */
        load: () => Promise<HistoryEntry[]>;
        source?: undefined;
      }
    | { source: HistorySource; load?: undefined }
  );

/**
 * The shared History view of a record (owner standing rule: every tracked
 * action shows here - who, on behalf of, when, plain action, old -> new), on
 * the standard list shell: search, filters, sortable columns, column choice,
 * export. Values the system never recorded read "-".
 */
export function RecordHistory(props: RecordHistoryProps) {
  return props.source ? (
    <PagedHistory viewKey={props.viewKey} source={props.source} />
  ) : (
    <LoadedHistory viewKey={props.viewKey} load={props.load} />
  );
}

/** Refetch when this window regains focus: actions can happen in another one
 * (a contact following from their own board). */
function useOnFocus(run: () => void) {
  useEffect(() => {
    window.addEventListener('focus', run);
    return () => window.removeEventListener('focus', run);
  }, [run]);
}

/** What every History list has: its columns, filters and View full text. */
function useHistoryList(viewKey: string, onViewText: (row: HistoryEntry) => void) {
  const { formatDmyDateTime } = useDatetime();
  return useMemo(() => {
    const text = (r: HistoryEntry, id: string): string => {
      if (id === 'at') return r.at ? formatDmyDateTime(r.at) : DASH;
      const v = r[id as keyof HistoryEntry];
      return v ? String(v) : DASH;
    };
    const href = (r: HistoryEntry, id: string) => (id === 'from' ? r.fromHref : id === 'to' ? r.toHref : null);
    const columns: ColumnDef<HistoryEntry>[] = COLUMNS.map((c) => ({
      id: c.id,
      accessorFn: (r: HistoryEntry) => SORT_KEYS[c.id](r),
      meta: { headerTitle: c.title },
      header: ({ column }) => <DataGridColumnHeader title={c.title} column={column} />,
      cell: ({ row }) => {
        const words = <ClampedText text={text(row.original, c.id)} lines={1} />;
        const to = href(row.original, c.id);
        return to ? (
          <Link href={to} className="block text-primary hover:underline">
            {words}
          </Link>
        ) : (
          words
        );
      },
      size: c.size,
    }));
    const viewText: ResourceAction<HistoryEntry> = {
      id: 'view-text',
      label: 'View full text',
      icon: FileText,
      surfaces: { row: true },
      isVisible: (rows) => rows.length === 1,
      run: ([row]) => onViewText(row),
    };
    const filterFields = (actions: string[]): FilterFieldDef[] => [
      { field: 'action', label: 'Action', type: 'enum', options: actions.map((a) => ({ label: a, value: a })) },
      { field: 'who', label: 'Who', type: 'text' },
      { field: 'onBehalfOf', label: 'On behalf of', type: 'text' },
      { field: 'at', label: 'When', type: 'date' },
    ];
    const base: Omit<ResourceListConfig<HistoryEntry>, 'fetcher' | 'filterFields'> = {
      viewKey,
      getRowId: (r) => r.id,
      rowHref: () => '#',
      searchPlaceholder: 'Search history…',
      enableStatusViews: false,
      columns,
      exportColumns: COLUMNS.map((c) => ({ id: c.id, label: c.title })),
      actions: [viewText],
    };
    return { base, text, filterFields };
  }, [viewKey, formatDmyDateTime, onViewText]);
}

/** Every value of one row in full (the list cuts each to one line). */
function FullTextDialog({
  row,
  text,
  onClose,
}: {
  row: HistoryEntry | null;
  text: (row: HistoryEntry, id: string) => string;
  onClose: () => void;
}) {
  return (
    <Dialog open={row !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>Full text</DialogTitle>
        </DialogHeader>
        <DialogBody className="max-h-[60vh] overflow-y-auto">
          <dl className="flex flex-col gap-3 text-sm">
            {row &&
              COLUMNS.map((c) => (
                <div key={c.id}>
                  <dt className="text-muted-foreground">{c.title}</dt>
                  <dd className="whitespace-pre-wrap break-words">{text(row, c.id)}</dd>
                </div>
              ))}
          </dl>
        </DialogBody>
      </DialogContent>
    </Dialog>
  );
}

function LoadError({ onRetry }: { onRetry: () => void }) {
  return (
    <Card>
      <CardContent className="flex items-center gap-2 py-6 text-sm text-destructive" role="alert">
        <span>Could not load the history.</span>
        <Button mode="link" size="sm" onClick={onRetry}>
          Try again
        </Button>
      </CardContent>
    </Card>
  );
}

function PagedHistory({ viewKey, source }: ViewProps & { source: HistorySource }) {
  const [shown, setShown] = useState<HistoryEntry | null>(null);
  const { base, text, filterFields } = useHistoryList(viewKey, setShown);
  const { requestFile } = useDownloads();
  // A new fetcher is what makes the list ask again.
  const [tick, setTick] = useState(0);
  const [error, setError] = useState(false);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  // Only the newest request may raise or clear the message.
  const newest = useRef(0);
  useOnFocus(reload);

  const config = useMemo<ResourceListConfig<HistoryEntry>>(
    () => ({
      ...base,
      // The list itself would show a failed load as an empty history.
      fetcher: async (query) => {
        const mine = (newest.current += 1);
        const settle = (failed: boolean) => mine === newest.current && setError(failed);
        try {
          const page = await source.fetchPage(query);
          settle(false);
          return page;
        } catch (err) {
          settle(true);
          throw err;
        }
      },
      filterFields: filterFields(source.actions),
      urlState: true,
      exportFile: (query, columns, ids) =>
        requestFile({
          key: `history:${viewKey}`,
          filename: source.exportFilename,
          resolve: () => source.exportFile(query, columns, ids),
        }),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- tick: see above
    [base, filterFields, source, requestFile, viewKey, tick],
  );

  // Above the list, not in its place: a search the server refuses can then be cleared.
  return (
    <>
      {error && (
        <div className="mb-3">
          <LoadError onRetry={reload} />
        </div>
      )}
      <ResourceList config={config} hideHeader restoreFromCtx />
      <FullTextDialog row={shown} text={text} onClose={() => setShown(null)} />
    </>
  );
}

function LoadedHistory({ viewKey, load }: ViewProps & { load: () => Promise<HistoryEntry[]> }) {
  const [shown, setShown] = useState<HistoryEntry | null>(null);
  const { base, text, filterFields } = useHistoryList(viewKey, setShown);
  const [rows, setRows] = useState<HistoryEntry[] | null>(null);
  const [error, setError] = useState(false);
  const [tick, setTick] = useState(0);

  useEffect(() => {
    let active = true;
    setError(false);
    load()
      .then((r) => active && setRows(r))
      .catch(() => {
        if (!active) return;
        setRows(null);
        setError(true);
      });
    return () => {
      active = false;
    };
  }, [load, tick]);

  const reload = useCallback(() => setTick((t) => t + 1), []);

  useOnFocus(reload);

  const config = useMemo<ResourceListConfig<HistoryEntry>>(() => {
    const data = rows ?? [];
    return {
      ...base,
      fetcher: async (query: ListQuery) => historyPage(data, query),
      exporter: async (query, cols, ids) => {
        const picked = COLUMNS.filter((c) => cols.includes(c.id));
        const all = historyPage(data, { ...query, page: 0, pageSize: 100_000 }).data;
        const chosen = ids && ids.length ? all.filter((r) => ids.includes(r.id)) : all;
        return toCsv(
          picked.map((c) => c.title),
          chosen.map((r) => picked.map((c) => text(r, c.id))),
        );
      },
      exportFilename: 'history',
      filterFields: filterFields(Array.from(new Set(data.map((r) => r.action))).sort()),
    };
  }, [rows, base, text, filterFields]);

  if (error) return <LoadError onRetry={reload} />;
  if (rows === null) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center py-12 text-muted-foreground">
          <LoaderCircleIcon className="size-5 animate-spin" />
        </CardContent>
      </Card>
    );
  }
  if (rows.length === 0) {
    return (
      <Card>
        <CardContent className="py-8 text-center text-sm text-muted-foreground">No history yet.</CardContent>
      </Card>
    );
  }
  return (
    <Card>
      <CardContent className="py-4">
        <ResourceList key={rows.length} config={config} hideHeader />
        <FullTextDialog row={shown} text={text} onClose={() => setShown(null)} />
      </CardContent>
    </Card>
  );
}
