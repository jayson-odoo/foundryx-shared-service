'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { LoaderCircleIcon } from 'lucide-react';
import type { NotListedServer } from '@/types/autocount-sql-host';
import type { FilterFieldDef, ListQuery, ListResult } from '@/types/resource';
import { matchesFilterGroup } from '@/lib/client-filter';
import { toCsv } from '@/lib/csv';
import { useCan } from '@/hooks/use-can';
import { useMediaQuery } from '@/hooks/use-media-query';
import { Button } from '@/components/ui/button';
import { Card, CardContent } from '@/components/ui/card';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import {
  ResourceList,
  type ResourceListConfig,
} from '@/components/platform/resource-list';
import { useNotListedServers } from './use-not-listed-servers';

const REASONS: Record<NotListedServer['reason'], string> = {
  internal: 'Inside our network',
  not_found: 'Name not found',
  not_a_server: 'Not a server name',
};

const COLUMNS: {
  id: string;
  title: string;
  size: number;
  text: (r: NotListedServer) => string;
}[] = [
  { id: 'server', title: 'Server', size: 224, text: (r) => r.server },
  {
    id: 'company',
    title: 'Company',
    size: 200,
    text: (r) => r.companies.join(', ') || '-',
  },
  {
    id: 'connection',
    title: 'Connection',
    size: 190,
    text: (r) => r.connectionName,
  },
  {
    id: 'inUse',
    title: 'In use',
    size: 90,
    text: (r) => (r.inUse ? 'Yes' : 'No'),
  },
  { id: 'reason', title: 'Why', size: 160, text: (r) => REASONS[r.reason] },
  { id: 'workspace', title: 'Workspace', size: 170, text: (r) => r.workspace },
];

/** Nobody may press Allow without seeing what it allows, so the server is held
 *  on the left at every width, in full, and cannot be moved, hidden or unpinned.
 *  Classes and not the grid's own pin, which has an unpin button. */
const SERVER_COLUMN: Partial<ColumnDef<NotListedServer>> = {
  meta: {
    headerTitle: 'Server',
    primary: true,
    reorderable: false,
    headerClassName: 'max-sm:px-2 sticky! start-0! z-(--z-sticky-header)! bg-muted!',
    cellClassName:
      'max-sm:px-2 sticky! start-0! z-(--z-sticky-content)! bg-background! group-hover:bg-(--pinned-cell-hover)! group-data-[state=selected]:bg-(--pinned-cell-selected)!',
  },
  enablePinning: false,
  enableHiding: false,
  enableResizing: false,
};

/** Between the server and Allow a phone needs room to read the other columns. */
const PHONE = '(max-width: 639px)';
const PHONE_SERVER_SIZE = 180;
const PHONE_ALLOW_SIZE = 70;
// Fits between the two, so a wrapped name is read without scrolling per line.
const PHONE_CONNECTION_SIZE = 112;

const FILTERS: FilterFieldDef[] = [
  ...['company', 'connection', 'server', 'workspace'].map((field) => ({
    field,
    label: COLUMNS.find((c) => c.id === field)!.title,
    type: 'text' as const,
  })),
  {
    field: 'inUse',
    label: 'In use',
    type: 'enum',
    options: ['Yes', 'No'].map((value) => ({ label: value, value })),
  },
  {
    field: 'reason',
    label: 'Why',
    type: 'enum',
    options: Object.values(REASONS).map((value) => ({ label: value, value })),
  },
];

const textOf = (row: NotListedServer, id: string) =>
  COLUMNS.find((c) => c.id === id)?.text(row) ?? '';

/** One page of the (small, fully loaded) rows; the ones in use come first. */
export function notListedPage(
  rows: NotListedServer[],
  query: ListQuery,
): ListResult<NotListedServer> {
  const words = query.search?.toLowerCase();
  const data = rows
    .filter(
      (r) =>
        !words || COLUMNS.some((c) => c.text(r).toLowerCase().includes(words)),
    )
    .filter((r) => matchesFilterGroup(r, query.filter, textOf));
  const sort = query.sort ?? { id: 'inUse', desc: true };
  data.sort(
    (a, b) =>
      (sort.desc ? -1 : 1) *
      textOf(a, sort.id).localeCompare(textOf(b, sort.id)),
  );
  const start = query.page * query.pageSize;
  return {
    data: data.slice(start, start + query.pageSize),
    total: data.length,
    page: query.page,
  };
}

/** The saved connections that "Refuse servers that are not on the list" would stop. */
export function NotListedServers({
  onAllowed,
}: {
  onAllowed: (server: string) => void;
}) {
  const { rows, error, allowing, allow, reload } =
    useNotListedServers(onAllowed);
  const { can } = useCan();
  const canManage = can('integrations.manage');
  const phone = useMediaQuery(PHONE);

  const config = useMemo<ResourceListConfig<NotListedServer>>(() => {
    const data = rows ?? [];
    const columns: ColumnDef<NotListedServer>[] = COLUMNS.map((c) => ({
      id: c.id,
      accessorFn: c.text,
      meta: { headerTitle: c.title },
      header: ({ column }) => (
        <DataGridColumnHeader title={c.title} column={column} />
      ),
      cell: ({ row }) => <ClampedText text={c.text(row.original)} lines={1} />,
      size: c.size,
      // A phone cannot hover for the full name, so a long one wraps.
      ...(phone &&
        c.id === 'connection' && {
          size: PHONE_CONNECTION_SIZE,
          meta: {
            headerTitle: c.title,
            headerClassName: 'max-sm:px-2',
            cellClassName: 'max-sm:px-2',
          },
          cell: ({ row }) => (
            <p className="whitespace-normal break-words">{c.text(row.original)}</p>
          ),
        }),
      ...(c.id === 'server' && {
        ...SERVER_COLUMN,
        size: phone ? PHONE_SERVER_SIZE : c.size,
        cell: ({ row }) => (
          <>
            <p className="whitespace-normal break-all max-sm:text-xs">
              {row.original.server}
            </p>
            {phone && (
              <p className="whitespace-normal break-words text-xs text-muted-foreground">
                {textOf(row.original, 'company')}
              </p>
            )}
          </>
        ),
      }),
    }));
    if (canManage) {
      columns.push({
        id: 'actions',
        meta: {
          reorderable: false,
          headerClassName: 'max-sm:px-2',
          cellClassName: 'max-sm:px-2',
        },
        header: () => null,
        cell: ({ row }) =>
          row.original.reason !== 'internal' ? null : (
            <div
              className="flex justify-end"
              onClick={(e) => e.stopPropagation()}
            >
              <Button
                type="button"
                size="sm"
                variant="outline"
                // Its own box, not an overflowing target: that would reach
                // into the next row and allow the wrong server.
                className="pointer-coarse:h-11 pointer-coarse:min-w-11"
                disabled={allowing !== null}
                aria-label={`Allow ${row.original.server}`}
                onClick={() => void allow(row.original)}
              >
                {allowing === row.original.connectionId && (
                  <LoaderCircleIcon className="size-3.5 animate-spin" />
                )}
                Allow
              </Button>
            </div>
          ),
        size: phone ? PHONE_ALLOW_SIZE : 100,
        enableSorting: false,
        enableHiding: false,
        enableResizing: false,
      });
    }
    return {
      viewKey: 'integrations.autocount-servers.not-listed',
      columns,
      getRowId: (r) => r.connectionId,
      rowHref: () => '#',
      fetcher: async (query) => notListedPage(data, query),
      exporter: async (query, cols, ids) => {
        const picked = COLUMNS.filter((c) => cols.includes(c.id));
        const all = notListedPage(data, {
          ...query,
          page: 0,
          pageSize: 100_000,
        }).data;
        const chosen = ids?.length
          ? all.filter((r) => ids.includes(r.connectionId))
          : all;
        return toCsv(
          picked.map((c) => c.title),
          chosen.map((r) => picked.map((c) => c.text(r))),
        );
      },
      exportFilename: 'servers-not-on-the-list',
      searchPlaceholder: 'Search connections…',
      enableStatusViews: false,
      filterFields: FILTERS,
      exportColumns: COLUMNS.map((c) => ({ id: c.id, label: c.title })),
      actions: [],
      pinRowActions: true,
      fx: { compactStates: true },
    };
  }, [rows, canManage, allowing, allow, phone]);

  if (error) {
    return (
      <Card>
        <CardContent
          className="flex items-center gap-2 py-6 text-sm text-destructive"
          role="alert"
        >
          <span>{error}</span>
          <Button mode="link" size="sm" onClick={reload}>
            Try again
          </Button>
        </CardContent>
      </Card>
    );
  }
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
        <CardContent className="py-8 text-center text-sm text-muted-foreground">
          Every saved connection is on the list or outside our network.
        </CardContent>
      </Card>
    );
  }
  return <ResourceList key={rows.length} config={config} hideHeader />;
}
