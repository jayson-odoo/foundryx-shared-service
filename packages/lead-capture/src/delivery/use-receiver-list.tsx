'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Send, Trash2 } from 'lucide-react';
import { toast } from '@/lib/toast';
import { Badge } from '@/components/ui/badge';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { OverflowPills } from '@/components/platform/overflow-pills';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import type { ListQuery, ListResult } from '@/types/resource';
import { useLeadCapture } from '../context';
import { eventLabels as labelsOf, LEAD_EVENTS } from '../lib/labels';
import type { LeadEvent, LeadReceiverItem } from '../types/lead-capture';
import { useDatetime } from '@/hooks/use-datetime';
import { useMediaQuery } from '@/hooks/use-media-query';
import { leadCaptureErrorMessage, useReceiverCalls, useSendTestPush } from '../hooks/use-lead-capture';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import { toCsv } from '@/lib/csv';

const MANAGE = 'lead_capture.manage';

type EventNames = (events: LeadEvent[]) => string[];

const specFor = (eventLabels: EventNames): ClientListSpec<LeadReceiverItem> => ({
  searchText: (r) => [r.url, ...eventLabels(r.events)],
  value: (r, field) => {
    switch (field) {
      case 'url':
        return r.url.toLowerCase();
      case 'events':
        return r.events;
      case 'created':
        return r.createdAt;
      case 'lastSuccess':
        return r.lastSuccessAt;
      default:
        return null;
    }
  },
});

const stop = (e: React.MouseEvent) => e.stopPropagation();

/**
 * The product's receivers (lane L-D, AC-64-57) on the Resource shell. Row
 * actions: Send test push (one signed sample lead to that receiver) and Remove
 * (grace-window `lead_capture_receivers.remove`). Create opens the add dialog.
 */
export function useReceiverList(
  onCreate: () => void,
  onChanged: () => void,
  /** Bump to refetch (after an Add) without remounting the list, which would
   *  restore the address bar's state from page load. */
  refreshKey = 0,
): ResourceListConfig<LeadReceiverItem> {
  const { formatDmyDateTime } = useDatetime();
  const { words } = useLeadCapture();
  const isPhone = useMediaQuery('(max-width: 639px)');
  const { list: listReceivers } = useReceiverCalls();
  const sendTestPush = useSendTestPush();

  const actions = useMemo<ResourceAction<LeadReceiverItem>[]>(
    () => [
      {
        id: 'test-push',
        label: words.sendTestPush,
        icon: Send,
        permission: MANAGE,
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1,
        run: async (rows, runtime) => {
          const [receiver] = rows;
          if (!receiver) return;
          try {
            await sendTestPush(receiver.id);
            toast.success(words.testPushSent);
          } catch (err) {
            toast.error(leadCaptureErrorMessage(err, words.testPushFailed));
          }
          runtime.reload();
        },
      },
      {
        id: 'remove',
        label: words.remove,
        icon: Trash2,
        tone: 'destructive',
        permission: MANAGE,
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1,
        deferred: { actionKey: 'lead_capture_receivers.remove', entityType: 'lead_capture_receiver' },
      },
    ],
    [sendTestPush, words],
  );

  return useMemo<ResourceListConfig<LeadReceiverItem>>(() => {
    const names = labelsOf(words);
    const eventLabels: EventNames = (events) => events.map((e) => names[e] ?? e);
    const spec = specFor(eventLabels);
    const columns: ColumnDef<LeadReceiverItem>[] = [
      {
        id: 'url',
        accessorFn: (r) => r.url,
        meta: { headerTitle: words.url },
        header: ({ column }) => <DataGridColumnHeader title={words.url} column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.url} lines={1} className="font-medium" />,
        // It stays in view on a phone, so there it must leave room for a whole time next to it.
        size: isPhone ? 120 : 270,
        enableSorting: true,
      },
      {
        id: 'events',
        accessorFn: (r) => eventLabels(r.events).join(', '),
        meta: { headerTitle: words.events },
        header: ({ column }) => <DataGridColumnHeader title={words.events} column={column} />,
        cell: ({ row }) => (
          <OverflowPills
            items={eventLabels(row.original.events)}
            keyFor={(label) => label}
            renderPill={(label) => (
              <Badge variant="secondary" appearance="light" size="sm">
                {label}
              </Badge>
            )}
          />
        ),
        size: 190,
        enableSorting: true,
      },
      {
        id: 'created',
        accessorFn: (r) => r.createdAt,
        meta: { headerTitle: words.added },
        header: ({ column }) => <DataGridColumnHeader title={words.added} column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">{formatDmyDateTime(row.original.createdAt)}</span>
        ),
        size: 210,
        enableSorting: true,
      },
      {
        id: 'lastSuccess',
        accessorFn: (r) => r.lastSuccessAt,
        meta: { headerTitle: words.lastDelivered },
        header: ({ column }) => <DataGridColumnHeader title={words.lastDelivered} column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            {row.original.lastSuccessAt ? formatDmyDateTime(row.original.lastSuccessAt) : '-'}
          </span>
        ),
        size: 210,
        enableSorting: true,
      },
      {
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) => {
          const meta = table.options.meta;
          const reload = () => {
            meta?.reload?.();
            onChanged();
          };
          return (
            <div onClick={stop} className="flex justify-end">
              <ActionMenu
                actions={actions}
                rows={[row.original]}
                runtime={{ ctx: meta?.resourceCtx, index: (meta?.pageStartIndex ?? 0) + row.index, reload }}
                surface="row"
              />
            </div>
          );
        },
        size: 60,
        enableSorting: false,
        enableHiding: false,
        enableResizing: false,
      },
    ];

    const fetcher = async (query: ListQuery): Promise<ListResult<LeadReceiverItem>> => {
      // A new refreshKey = a new fetcher, which the list refetches with its
      // current query (no remount).
      void refreshKey;
      return applyClientQuery(await listReceivers(), query, spec);
    };

    const exporter = async (query: ListQuery): Promise<string> => {
      const { data } = await fetcher({ ...query, page: 0, pageSize: 10_000 });
      return toCsv(
        [words.url, words.events, words.added, words.lastDelivered],
        data.map((r) => [
          r.url,
          eventLabels(r.events).join(', '),
          formatDmyDateTime(r.createdAt),
          r.lastSuccessAt ? formatDmyDateTime(r.lastSuccessAt) : '-',
        ]),
      );
    };

    return {
      viewKey: 'lead-capture.receivers',
      columns,
      getRowId: (r) => r.id,
      rowHref: () => '#',
      fetcher,
      exporter,
      filterFields: [
        {
          field: 'events',
          label: words.events,
          type: 'enum',
          options: LEAD_EVENTS.map((value) => ({ value, label: names[value] })),
        },
      ],
      exportColumns: [
        { id: 'url', label: words.url },
        { id: 'events', label: words.events },
        { id: 'created', label: words.added },
        { id: 'lastSuccess', label: words.lastDelivered },
      ],
      actions,
      searchPlaceholder: words.searchReceivers,
      defaultSort: { id: 'created', desc: false },
      exportFilename: 'lead-capture-receivers',
      enableStatusViews: false,
      urlState: true,
      createLabel: words.create,
      createPermission: MANAGE,
      onCreate,
      // The right-click / long-press menu (#253) reloads only the list; the
      // page's Push / Pull only state follows the receivers too.
      onDeferredCommitted: () => onChanged(),
    };
  }, [isPhone, actions, formatDmyDateTime, listReceivers, onCreate, onChanged, refreshKey, words]);
}
