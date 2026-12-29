'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { Badge } from '@/components/ui/badge';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { formatDurationMs } from '@/lib/autocount-etl';
import { autocountService } from '@/services/autocount-service';
import type { DocFeedKey, DocFeedRun, DocFeedRunOutcome } from '@/types/autocount';
import type { FilterGroup, ListQuery } from '@/types/resource';
import { AC_DOC_FEED_KEYS, AC_DOC_FEED_RUN_OUTCOME_REGISTRY, docFeedLabel, docFeedRunKindLabel } from '../../components/autocount-meta';
import { formatVendorDay } from '@/lib/autocount-doc-lookup';
import { StatusBadge } from '@/components/platform/status-badge';

/** Read a single equality value out of the (whitelisted) filter for `field` -
 * mirrors `use-staged-list-config.tsx`'s own `readEq`. */
function readEq(filter: FilterGroup | null | undefined, field: string): string | undefined {
  const rule = filter?.rules.find((r) => r.kind === 'condition' && r.field === field);
  return rule && rule.kind === 'condition' && typeof rule.value === 'string' ? rule.value : undefined;
}

/** The window a run covers - a day range for a poll/sweep, nothing for a
 * branch pull (13.9: no per-day windowing there). */
function windowLabel(run: DocFeedRun): string {
  if (!run.dayFrom || !run.dayTo) return '-';
  const from = formatVendorDay(run.dayFrom);
  return run.dayFrom === run.dayTo ? from : `${from} - ${formatVendorDay(run.dayTo)}`;
}

/** The summary counters that apply to THIS run's kind (plan section 3.1) -
 * absent keys read as 0, never rendered as a false zero for a kind they do
 * not apply to (e.g. `candidates` only means something on a sweep). A null
 * summary (in-flight or legacy failed row) reads '-'; Outcome shows the state. */
function summaryLabel(run: DocFeedRun): string {
  const s = run.summary;
  if (!s) return '-';
  if (run.kind === 'sweep') {
    const deletions = `${s.candidates ?? 0} candidate(s), ${s.deactivated ?? 0} deactivated, ${s.notFound ?? 0} not found`;
    // DOC-FEED-WINDOW - a re-check run also counts what it re-read and
    // re-pushed; a pre-window sweep row has neither key.
    if (s.rechecked === undefined) return deletions;
    const parts = [`${s.rechecked} re-checked`, `${s.changed ?? 0} changed`];
    if (s.retryable) parts.push(`${s.retryable} waiting`);
    if (s.failed) parts.push(`${s.failed} failed`);
    if (s.staleIgnored) parts.push(`${s.staleIgnored} stale`);
    const deleteFailed = s.deleteFailed ? `, ${s.deleteFailed} delete failed` : '';
    return `${parts.join(', ')}, ${deletions}${deleteFailed}`;
  }
  const parts = [
    `${s.created ?? 0} created`,
    `${s.updated ?? 0} updated`,
    `${s.unchanged ?? 0} unchanged`,
  ];
  if (s.retryable) parts.push(`${s.retryable} waiting`);
  if (s.failed) parts.push(`${s.failed} failed`);
  // Plan 72 - CRM answers on project registrations (needs review is a kind of failed).
  if (s.needsReview) parts.push(`${s.needsReview} needs review`);
  if (s.skipped) parts.push(`${s.skipped} skipped`);
  if (s.switchedOff) parts.push(`${s.switchedOff} switched off`);
  if (s.staleIgnored) parts.push(`${s.staleIgnored} stale`);
  return parts.join(', ');
}

/** SS-ACCOUNT-NO s10/s19 - a poll's read / sent / not changed counts, each its
 * own column. A row without the key (an older poll, a re-check, a backfill)
 * has no such count: its cell stays empty, never 0. */
type PollCountKey = 'read' | 'sent' | 'notChanged';

function pollCount(run: DocFeedRun, key: PollCountKey): number | undefined {
  const s = run.summary;
  if (!s || s.read === undefined) return undefined;
  return s[key] ?? 0;
}

function pollCountColumn(id: PollCountKey, title: string): ColumnDef<DocFeedRun> {
  return {
    id,
    accessorFn: (row) => pollCount(row, id) ?? '',
    meta: { headerTitle: title },
    header: ({ column }) => <DataGridColumnHeader title={title} column={column} />,
    cell: ({ row }) => <span className="text-sm tabular-nums text-foreground">{pollCount(row.original, id) ?? ''}</span>,
    size: 100,
    enableSorting: false,
  };
}

/** Plan 72 - a run whose summary carries counts by month (a registrations backfill). */
export function hasMonthCounts(run: DocFeedRun): boolean {
  return Object.keys(run.summary?.byMonth ?? {}).length > 0;
}

export interface DocFeedRunsListOptions {
  /** Opens the "Counts by month" popup for one run. */
  onMonthCounts?: (run: DocFeedRun) => void;
}

/** Stops a click in the row's menu cell from reaching the row. */
function stopRowClick(event: React.MouseEvent) {
  event.stopPropagation();
}

/**
 * Document feed run history (AC-14-94, 83) - the tab's second embedded list.
 * A feed filter (`SearchSelect` segment) lets an operator narrow to one of
 * the three feeds; newest first (the fetcher's own default order).
 */
export function useDocFeedRunsListConfig(
  companyId: string,
  options: DocFeedRunsListOptions = {},
): ResourceListConfig<DocFeedRun> {
  const { formatDateTime } = useDatetime();
  const { onMonthCounts } = options;

  return useMemo<ResourceListConfig<DocFeedRun>>(() => {
    const actions: ResourceAction<DocFeedRun>[] = onMonthCounts
      ? [
          {
            id: 'month-counts',
            label: 'Counts by month',
            surfaces: { row: true },
            isVisible: (rows) => rows.length === 1 && hasMonthCounts(rows[0]),
            run: (rows) => onMonthCounts(rows[0]),
          },
        ]
      : [];
    const columns: ColumnDef<DocFeedRun>[] = [
      {
        id: 'feed',
        accessorFn: (row) => row.feed,
        meta: { headerTitle: 'Feed' },
        header: ({ column }) => <DataGridColumnHeader title="Feed" column={column} />,
        cell: ({ row }) => <span className="text-sm font-medium text-foreground">{docFeedLabel(row.original.feed)}</span>,
        size: 160,
        enableSorting: false,
      },
      {
        id: 'kind',
        accessorFn: (row) => row.kind,
        meta: { headerTitle: 'Kind' },
        header: ({ column }) => <DataGridColumnHeader title="Kind" column={column} />,
        cell: ({ row }) => <span className="text-sm text-foreground">{docFeedRunKindLabel(row.original.kind)}</span>,
        size: 100,
        enableSorting: false,
      },
      {
        id: 'dryRun',
        accessorFn: (row) => row.dryRun,
        meta: { headerTitle: 'Dry run' },
        header: ({ column }) => <DataGridColumnHeader title="Dry run" column={column} />,
        cell: ({ row }) =>
          row.original.dryRun ? (
            <Badge variant="info" appearance="light" size="sm">
              Dry run
            </Badge>
          ) : (
            <Badge variant="secondary" appearance="light" size="sm">
              Live
            </Badge>
          ),
        size: 96,
        enableSorting: false,
      },
      {
        id: 'window',
        accessorFn: (row) => windowLabel(row),
        meta: { headerTitle: 'Window' },
        header: ({ column }) => <DataGridColumnHeader title="Window" column={column} />,
        cell: ({ row }) => <span className="text-sm text-muted-foreground">{windowLabel(row.original)}</span>,
        size: 240,
        enableSorting: false,
      },
      {
        id: 'fetchedCount',
        accessorFn: (row) => row.fetchedCount,
        meta: { headerTitle: 'Fetched' },
        header: ({ column }) => <DataGridColumnHeader title="Fetched" column={column} />,
        cell: ({ row }) => <span className="text-sm tabular-nums text-foreground">{row.original.fetchedCount}</span>,
        size: 90,
        enableSorting: false,
      },
      pollCountColumn('read', 'Read'),
      pollCountColumn('sent', 'Sent'),
      pollCountColumn('notChanged', 'Not changed'),
      {
        id: 'summary',
        accessorFn: (row) => summaryLabel(row),
        meta: { headerTitle: 'Counters' },
        header: ({ column }) => <DataGridColumnHeader title="Counters" column={column} />,
        cell: ({ row }) => <span className="text-sm text-muted-foreground">{summaryLabel(row.original)}</span>,
        size: 280,
        enableSorting: false,
      },
      {
        id: 'outcome',
        accessorFn: (row) => row.outcome ?? '',
        meta: { headerTitle: 'Outcome' },
        header: ({ column }) => <DataGridColumnHeader title="Outcome" column={column} />,
        cell: ({ row }) => (
          <StatusBadge
            status={(row.original.outcome ?? 'RUNNING') as DocFeedRunOutcome | 'RUNNING'}
            registry={AC_DOC_FEED_RUN_OUTCOME_REGISTRY}
            size="sm"
          />
        ),
        size: 130,
        enableSorting: false,
      },
      {
        id: 'error',
        accessorFn: (row) => row.error ?? '',
        meta: { headerTitle: 'Error' },
        header: ({ column }) => <DataGridColumnHeader title="Error" column={column} />,
        cell: ({ row }) =>
          row.original.error ? (
            <ClampedText text={row.original.error} lines={2} className="text-sm text-destructive" />
          ) : (
            <span className="text-sm text-muted-foreground">-</span>
          ),
        size: 220,
        enableSorting: false,
      },
      {
        id: 'finishedAt',
        accessorFn: (row) => row.finishedAt,
        meta: { headerTitle: 'Finished' },
        header: ({ column }) => <DataGridColumnHeader title="Finished" column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            {row.original.finishedAt ? formatDateTime(row.original.finishedAt) : '-'}
          </span>
        ),
        size: 210,
        enableSorting: false,
      },
      {
        id: 'durationMs',
        accessorFn: (row) => row.durationMs ?? 0,
        meta: { headerTitle: 'Duration' },
        header: ({ column }) => <DataGridColumnHeader title="Duration" column={column} />,
        cell: ({ row }) => (
          <span className="text-sm tabular-nums text-muted-foreground">
            {row.original.durationMs !== null ? formatDurationMs(row.original.durationMs) : '-'}
          </span>
        ),
        size: 90,
        enableSorting: false,
      },
    ];
    if (actions.length > 0) {
      columns.push({
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) => (
          <div onClick={stopRowClick} className="flex justify-end">
            <ActionMenu
              actions={actions}
              rows={[row.original]}
              runtime={{ reload: table.options.meta?.reload ?? (() => {}) }}
              surface="row"
            />
          </div>
        ),
        size: 60,
        enableSorting: false,
        enableHiding: false,
      });
    }

    return {
      ...embeddedListConfig<DocFeedRun>({
        viewKey: 'autocount.doc-feed-runs.list',
        columns,
        getRowId: (r) => r.id,
        rowHref: () => '#',
        fetcher: (query: ListQuery) =>
          autocountService.listDocFeedRuns(companyId, {
            page: query.page,
            pageSize: query.pageSize,
            feed: readEq(query.filter, 'feed') as DocFeedKey | undefined,
          }),
        actions,
      }),
      filterFields: [
        {
          field: 'feed',
          label: 'Feed',
          type: 'enum',
          options: AC_DOC_FEED_KEYS.map((feed) => ({ label: docFeedLabel(feed), value: feed })),
        },
      ],
      enableStatusViews: false,
    };
  }, [companyId, formatDateTime, onMonthCounts]);
}
