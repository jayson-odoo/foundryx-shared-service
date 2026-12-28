'use client';

import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Send } from 'lucide-react';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { StatusBadge } from '@/components/platform/status-badge';
import { useDatetime } from '@/hooks/use-datetime';
import { useMediaQuery } from '@/hooks/use-media-query';
import { toast } from '@/lib/toast';
import type { FilterFieldDef, ListQuery } from '@/types/resource';
import { useLeadCapture } from '../context';
import { leadCaptureErrorMessage, useDeliveredLeadCalls, useLeadSources } from '../hooks/use-lead-capture';
import { deliveryStatuses } from '../lib/labels';
import { PLATFORM_LABELS } from '../sources/source-status';
import type { DeliveredLead } from '../types';
import { rememberedSort, rememberSort, toDeliveredLeadQuery } from './delivered-query';

const stop = (e: MouseEvent) => e.stopPropagation();

function column(
  id: string,
  title: string,
  size: number,
  value: (lead: DeliveredLead) => string | null,
  { cell, sortable = true }: { cell?: (lead: DeliveredLead) => ReactNode; sortable?: boolean } = {},
): ColumnDef<DeliveredLead> {
  return {
    id,
    accessorFn: value,
    meta: { headerTitle: title },
    header: ({ column: col }) => <DataGridColumnHeader title={title} column={col} />,
    cell: ({ row }) =>
      cell ? cell(row.original) : <ClampedText text={value(row.original) || '-'} lines={1} className="text-sm" />,
    size,
    enableSorting: sortable,
  };
}

export function useLeadDeliveriesListConfig(): ResourceListConfig<DeliveredLead> {
  const { words } = useLeadCapture();
  const { list, sendAgain } = useDeliveredLeadCalls();
  const { data: sources } = useLeadSources();
  const { formatDmyDateTime } = useDatetime();
  const isPhone = useMediaQuery('(max-width: 639px)');

  // Its own identity: the list must not read again when the source names arrive.
  // One request at a time: a newer one, or leaving the list, cancels the last.
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);
  const fetcher = useCallback(
    async (query: ListQuery) => {
      running.current?.abort();
      const { signal } = (running.current = new AbortController());
      rememberSort(query.sort);
      return { ...(await list(toDeliveredLeadQuery(query), signal)), page: query.page };
    },
    [list],
  );
  const [defaultSort] = useState(rememberedSort);

  const statuses = useMemo(() => deliveryStatuses(words), [words]);

  // Apart from the filters: new columns redraw every row, which would close a
  // row's open menu when the source names arrive.
  const { actions, columns } = useMemo(() => {
    const actions: ResourceAction<DeliveredLead>[] = [
      {
        id: 'send-again',
        label: words.sendAgain,
        icon: Send,
        permission: 'lead_capture.manage',
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1 && rows[0].canResend,
        run: async (rows, runtime) => {
          try {
            await sendAgain(rows[0].id);
            toast.success(words.leadSentAgain);
          } catch (err) {
            toast.error(leadCaptureErrorMessage(err, words.sendAgainFailed));
          }
          runtime.reload();
        },
      },
    ];

    const columns: ColumnDef<DeliveredLead>[] = [
      // First = the column a phone keeps in view beside the row's menu.
      // There it leaves room for a whole time between the two.
      // The one column that does not sort: the name is stored encrypted.
      column('name', words.fieldTypeName, isPhone ? 120 : 180, (r) => r.name, { sortable: false }),
      column('receivedAt', words.received, 210, (r) => formatDmyDateTime(r.receivedAt)),
      column('deliveryStatus', words.deliveryTitle, 130, (r) => r.deliveryStatus, {
        cell: (r) => <StatusBadge status={r.deliveryStatus} registry={statuses} />,
      }),
      column('platform', words.channel, 120, (r) => PLATFORM_LABELS[r.platform] ?? r.platform),
      column('sourceName', words.source, 180, (r) => r.sourceName),
      column('formName', words.form, 180, (r) => r.formName),
      column('email', words.fieldTypeEmail, 220, (r) => r.email),
      column('phone', words.fieldTypePhone, 160, (r) => r.phone),
      column('lastAttemptAt', words.lastSent, 210, (r) => (r.lastAttemptAt ? formatDmyDateTime(r.lastAttemptAt) : null)),
      column('lastError', words.reason, 220, (r) => r.lastError),
      column('isTest', words.testLead, 110, (r) => (r.isTest ? words.yes : words.no)),
      {
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) => {
          const meta = table.options.meta;
          return (
            <div onClick={stop} className="flex justify-end">
              <ActionMenu
                actions={actions}
                rows={[row.original]}
                runtime={{ ctx: meta?.resourceCtx, index: row.index, reload: meta?.reload ?? (() => {}) }}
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

    return { actions, columns };
  }, [formatDmyDateTime, isPhone, sendAgain, statuses, words]);

  return useMemo<ResourceListConfig<DeliveredLead>>(() => {
    const filterFields: FilterFieldDef[] = [
      {
        field: 'platform',
        label: words.channel,
        type: 'enum',
        operators: ['in'],
        options: Object.entries(PLATFORM_LABELS).map(([value, label]) => ({ value, label })),
      },
      {
        field: 'source',
        label: words.source,
        type: 'enum',
        operators: ['in'],
        options: (sources ?? []).map((s) => ({ value: s.id, label: s.name })),
      },
      {
        field: 'status',
        label: words.deliveryTitle,
        type: 'enum',
        operators: ['in'],
        options: Object.entries(statuses).map(([value, meta]) => ({ value, label: meta.label })),
      },
      { field: 'receivedAt', label: words.received, type: 'date' },
      { field: 'isTest', label: words.testLead, type: 'bool' },
    ];

    return {
      viewKey: 'lead-capture.delivered-leads',
      pageTitle: words.deliveredTitle,
      columns,
      pinRowActions: true, // wider than a 1280 px screen
      getRowId: (r) => r.id,
      rowHref: () => '#',
      fetcher,
      filterFields,
      exportColumns: [],
      enableStatusViews: false,
      urlState: true,
      searchInAddress: false, // often an email or a phone
      actions,
      searchPlaceholder: words.searchLeads,
      defaultSort,
    };
  }, [actions, columns, defaultSort, fetcher, sources, statuses, words]);
}
