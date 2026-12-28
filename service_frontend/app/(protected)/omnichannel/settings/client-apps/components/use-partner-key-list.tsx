'use client';

/** Partner keys of one client app, as an embedded Resource list - a small set,
 * client-side search/sort/page over the keys the section already holds. */
import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Ban, PencilLine } from 'lucide-react';
import type { PartnerKey } from '@/types/omnichannel';
import type { ListQuery, ListResult } from '@/types/resource';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import { toast } from '@/lib/toast';
import { useDatetime } from '@/hooks/use-datetime';
import { useMediaQuery } from '@/hooks/use-media-query';
import { Badge } from '@/components/ui/badge';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { OverflowPills } from '@/components/platform/overflow-pills';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import type {
  ResourceAction,
  ResourceListConfig,
} from '@/components/platform/resource-list';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import { StatusBadge } from '@/components/platform/status-badge';
import { PARTNER_KEY_STATUS_REGISTRY } from './partner-key-status';

const stop = (e: React.MouseEvent) => e.stopPropagation();

const spec: ClientListSpec<PartnerKey> = {
  searchText: (k) => [k.name, k.maskedKey],
  value: (k, field) => {
    switch (field) {
      case 'name':
        return k.name.toLowerCase();
      case 'status':
        return k.status;
      case 'lastUsed':
        return k.lastUsedAt ?? '';
      default:
        return '';
    }
  },
};

function header<T>(title: string): ColumnDef<T>['header'] {
  return function Header({ column }) {
    return <DataGridColumnHeader title={title} column={column} />;
  };
}

export interface UsePartnerKeyListParams {
  clientAppId: string;
  clientAppName: string;
  /** This client app's keys only. */
  keys: PartnerKey[];
  onCreate: () => void;
  onEditOrigins: (key: PartnerKey) => void;
  onRevoke: (id: string) => Promise<void>;
}

export function usePartnerKeyList({
  clientAppId,
  clientAppName,
  keys,
  onCreate,
  onEditOrigins,
  onRevoke,
}: UsePartnerKeyListParams): ResourceListConfig<PartnerKey> {
  const { formatDateTime } = useDatetime();
  const isPhone = useMediaQuery('(max-width: 639px)');

  const actions = useMemo<ResourceAction<PartnerKey>[]>(
    () => [
      {
        id: 'origins',
        label: 'Edit origins',
        icon: PencilLine,
        permission: 'partner_keys.manage',
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1 && rows[0]?.status === 'ACTIVE',
        run: (rows) => rows[0] && onEditOrigins(rows[0]),
      },
      {
        id: 'revoke',
        label: 'Revoke',
        icon: Ban,
        tone: 'destructive',
        permission: 'partner_keys.manage',
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1 && rows[0]?.status === 'ACTIVE',
        // A disclosed plain confirm (confirm-carve-outs.inventory.test.ts):
        // issue 357 asks for one, and partner keys have no server-side
        // deferred action to park.
        confirm: {
          title: (rows) => `Revoke ${rows[0]?.name ?? 'partner key'}?`,
          description: 'Servers using this key lose access at once, for good.',
          confirmLabel: 'Revoke',
        },
        run: async (rows) => {
          if (!rows[0]) return;
          await onRevoke(rows[0].id);
          toast.success('Partner key revoked.');
        },
      },
    ],
    [onEditOrigins, onRevoke],
  );

  return useMemo<ResourceListConfig<PartnerKey>>(() => {
    const columns: ColumnDef<PartnerKey>[] = [
      {
        id: 'name',
        accessorFn: (r) => r.name,
        meta: { headerTitle: 'Name' },
        header: header('Name'),
        cell: ({ row }) => (
          <ClampedText
            text={row.original.name}
            lines={1}
            className="font-medium"
          />
        ),
        // It stays in view on a phone, so there it must leave room for a whole time next to it.
        size: isPhone ? 120 : 145,
        enableSorting: true,
      },
      {
        id: 'key',
        accessorFn: (r) => r.maskedKey,
        meta: { headerTitle: 'Key' },
        header: header('Key'),
        cell: ({ row }) => (
          <ClampedText
            text={row.original.maskedKey}
            lines={1}
            className="font-mono text-sm text-muted-foreground"
          />
        ),
        size: 135,
        enableSorting: false,
      },
      {
        id: 'clientApp',
        accessorFn: (r) => r.clientAppName,
        meta: { headerTitle: 'Client app' },
        header: header('Client app'),
        cell: () => (
          <ClampedText text={clientAppName} lines={1} className="text-sm" />
        ),
        size: 100,
        enableSorting: false,
      },
      {
        id: 'status',
        accessorFn: (r) => r.status,
        meta: { headerTitle: 'Status' },
        header: header('Status'),
        cell: ({ row }) => (
          <div className="flex items-start">
            <StatusBadge
              status={row.original.status}
              registry={PARTNER_KEY_STATUS_REGISTRY}
            />
          </div>
        ),
        size: 125,
        enableSorting: true,
      },
      {
        id: 'origins',
        meta: { headerTitle: 'Allowed return origins' },
        header: header('Allowed return origins'),
        cell: ({ row }) => (
          <OverflowPills
            items={row.original.allowedReturnOrigins}
            keyFor={(o) => o}
            renderPill={(o) => (
              <Badge
                variant="secondary"
                appearance="outline"
                size="sm"
                className="font-mono"
              >
                {o}
              </Badge>
            )}
            emptyText="None"
          />
        ),
        size: 225,
        enableSorting: false,
      },
      {
        id: 'lastUsed',
        accessorFn: (r) => r.lastUsedAt,
        meta: { headerTitle: 'Last used' },
        header: header('Last used'),
        cell: ({ row }) => (
          <ClampedText
            text={
              row.original.lastUsedAt
                ? formatDateTime(row.original.lastUsedAt)
                : 'Never'
            }
            lines={1}
            className="text-sm text-muted-foreground"
          />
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
          const index = (meta?.pageStartIndex ?? 0) + row.index;
          return (
            <div onClick={stop} className="flex justify-end">
              <ActionMenu
                actions={actions}
                rows={[row.original]}
                runtime={{
                  ctx: meta?.resourceCtx,
                  index,
                  reload: meta?.reload ?? (() => {}),
                }}
                surface="row"
              />
            </div>
          );
        },
        size: 50,
        enableSorting: false,
        enableHiding: false,
        enableResizing: false,
      },
    ];

    const fetcher = async (query: ListQuery): Promise<ListResult<PartnerKey>> =>
      applyClientQuery(keys, query, spec);

    return {
      ...embeddedListConfig<PartnerKey>({
        viewKey: `omnichannel.partner-keys.${clientAppId}`,
        columns,
        getRowId: (k) => k.id,
        rowHref: () => '#', // no detail page
        fetcher,
        actions,
        searchPlaceholder: 'Search partner keys…',
        createLabel: 'Create partner key',
        createPermission: 'partner_keys.manage',
        onCreate,
      }),
      pinRowActions: true,
      enableStatusViews: false, // keys are revoked, never trashed
    };
  }, [isPhone, clientAppId, clientAppName, keys, actions, onCreate, formatDateTime]);
}
