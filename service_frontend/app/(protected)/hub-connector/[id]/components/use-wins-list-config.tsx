'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Send } from 'lucide-react';
import { toast } from '@/lib/toast';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { DataGridTableRowSelect, DataGridTableRowSelectAll } from '@/components/ui/data-grid-table';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { StatusBadge } from '@/components/platform/status-badge';
import { hubConnectorErrorMessage } from '@/hooks/use-hub-connector';
import { useDatetime } from '@/hooks/use-datetime';
import { hubConnectorService } from '@/services/hub-connector-service';
import type { HubWin } from '@/types/hub-connector';
import type { ListQuery, ListResult } from '@/types/resource';
import {
  HUB_MANAGE,
  WIN_SEND_STATUS_FILTER,
  WIN_SEND_STATUS_REGISTRY,
  WIN_STATUS_FILTER,
  WIN_STATUS_REGISTRY,
} from '../../components/hub-meta';

const stop = (e: React.MouseEvent) => e.stopPropagation();

const sendable = (w: HubWin) => w.sendStatus === 'HELD' || w.sendStatus === 'FAILED';

/** What happened to the send, in plain words. */
export function winResult(w: HubWin): string {
  if (w.sendStatus === 'SENT') return 'Sent to the CRM';
  if (w.sendStatus === 'HELD') return 'Held: Send winners is off';
  return w.lastError ?? '-';
}

/**
 * The winners a hub reported (Winners tab). Never shows a winner's name or
 * phone: the backend does not list them. "Send now" works only while the
 * hub's Send winners switch is on.
 */
export function useWinsListConfig(hubId: string, sendWinsOn: boolean): ResourceListConfig<HubWin> {
  const { formatDmyDateTime } = useDatetime();

  return useMemo<ResourceListConfig<HubWin>>(() => {
    const actions: ResourceAction<HubWin>[] = [
      {
        id: 'send-now',
        label: 'Send now',
        icon: Send,
        permission: HUB_MANAGE,
        surfaces: { row: true, bulk: true },
        isVisible: (rows) => rows.length > 0 && rows.every(sendable),
        isDisabled: () => !sendWinsOn,
        fxDisabledReason: () => (sendWinsOn ? undefined : 'Send winners is off for this hub'),
        run: async (rows, runtime) => {
          try {
            const res = await hubConnectorService.sendWins(hubId, rows.map((r) => r.id));
            if (res.failed) toast.error(`${res.sent} sent, ${res.failed} failed.`);
            else toast.success(`${res.sent} sent to the CRM.`);
            runtime.reload();
          } catch (err) {
            toast.error(hubConnectorErrorMessage(err, 'Could not send. Please try again.'));
          }
        },
      },
    ];

    const columns: ColumnDef<HubWin>[] = [
      {
        id: 'select',
        meta: { reorderable: false },
        header: () => (
          <div onClick={stop}>
            <DataGridTableRowSelectAll />
          </div>
        ),
        cell: ({ row }) => (
          <div onClick={stop}>
            <DataGridTableRowSelect row={row} />
          </div>
        ),
        size: 48,
        enableSorting: false,
        enableHiding: false,
        enableResizing: false,
      },
      {
        id: 'orderRef',
        accessorFn: (r) => r.orderRef,
        meta: { headerTitle: 'Order' },
        header: ({ column }) => <DataGridColumnHeader title="Order" column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.orderRef} lines={1} className="font-medium font-mono text-sm" />,
        size: 150,
        enableSorting: true,
      },
      {
        id: 'eventCode',
        accessorFn: (r) => r.eventCode,
        meta: { headerTitle: 'Event' },
        header: ({ column }) => <DataGridColumnHeader title="Event" column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.eventCode} lines={1} className="font-mono text-sm" />,
        size: 130,
        enableSorting: true,
      },
      {
        id: 'productCode',
        accessorFn: (r) => r.productCode,
        meta: { headerTitle: 'Product' },
        header: ({ column }) => <DataGridColumnHeader title="Product" column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.productCode} lines={1} className="font-mono text-sm" />,
        size: 130,
        enableSorting: true,
      },
      {
        id: 'price',
        accessorFn: (r) => r.price,
        meta: { headerTitle: 'Price' },
        header: ({ column }) => <DataGridColumnHeader title="Price" column={column} />,
        cell: ({ row }) => <span className="text-sm tabular-nums">{row.original.price}</span>,
        size: 110,
        enableSorting: false,
      },
      {
        id: 'status',
        accessorFn: (r) => r.status,
        meta: { headerTitle: 'Result' },
        header: ({ column }) => <DataGridColumnHeader title="Result" column={column} />,
        cell: ({ row }) => (
          <div className="flex items-start">
            <StatusBadge status={row.original.status} registry={WIN_STATUS_REGISTRY} />
          </div>
        ),
        size: 110,
        enableSorting: true,
      },
      {
        id: 'sendStatus',
        accessorFn: (r) => r.sendStatus,
        meta: { headerTitle: 'Sent to CRM' },
        header: ({ column }) => <DataGridColumnHeader title="Sent to CRM" column={column} />,
        cell: ({ row }) => (
          <div className="flex items-start">
            <StatusBadge status={row.original.sendStatus} registry={WIN_SEND_STATUS_REGISTRY} />
          </div>
        ),
        size: 130,
        enableSorting: true,
      },
      {
        id: 'result',
        accessorFn: (r) => winResult(r),
        meta: { headerTitle: 'Details' },
        header: ({ column }) => <DataGridColumnHeader title="Details" column={column} />,
        cell: ({ row }) => (
          <ClampedText text={winResult(row.original)} lines={1} className="text-sm text-muted-foreground" />
        ),
        size: 240,
        enableSorting: false,
      },
      {
        id: 'createdAt',
        accessorFn: (r) => r.createdAt,
        meta: { headerTitle: 'Received' },
        header: ({ column }) => <DataGridColumnHeader title="Received" column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">{formatDmyDateTime(row.original.createdAt)}</span>
        ),
        size: 170,
        enableSorting: true,
      },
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
                runtime={{
                  ctx: meta?.resourceCtx,
                  index: (meta?.pageStartIndex ?? 0) + row.index,
                  reload: meta?.reload ?? (() => {}),
                }}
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

    const fetcher = async (query: ListQuery): Promise<ListResult<HubWin>> => {
      const res = await hubConnectorService.listWins(hubId, query);
      return { data: res.data, total: res.total, page: query.page };
    };

    return {
      // A winners log has no trash: no Active | Trashed switch.
      enableStatusViews: false,
      ...embeddedListConfig<HubWin>({
        viewKey: 'hub-connector.wins',
        columns,
        fetcher,
        getRowId: (r) => r.id,
        rowHref: () => '#',
        searchPlaceholder: 'Search winners…',
        defaultSort: { id: 'createdAt', desc: true },
        actions,
      }),
      filterFields: [WIN_STATUS_FILTER, WIN_SEND_STATUS_FILTER],
    };
  }, [formatDmyDateTime, hubId, sendWinsOn]);
}
