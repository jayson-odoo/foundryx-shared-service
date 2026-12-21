'use client';

import { useMemo, useState } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { Badge } from '@/components/ui/badge';
import { ClampedText } from '@/components/platform/clamped-text';
import { OverflowPills } from '@/components/platform/overflow-pills';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { StatusBadge } from '@/components/platform/status-badge';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { autocountService } from '@/services/autocount-service';
import type { AutocountCompany, AutocountPullSnapshotStatus } from '@/types/autocount';
import type { ListQuery, ListResult } from '@/types/resource';
import {
  AC_PULL_KEY_STATUS_REGISTRY,
  AC_PULL_MANAGE,
  AC_PULL_SNAPSHOT_STATUS_REGISTRY,
  acPullSnapshotHref,
  entityLabel,
  pullEntityFromWire,
} from '../../components/autocount-meta';
import { type AutocountPullListRow, pullRowId } from './pull-row';

export interface UsePullListConfigOptions {
  companies: AutocountCompany[];
  onIssueKey: () => void;
  onBuildSnapshot: () => void;
  /** Issuing a key also needs AutoCount Sync view on the server (a key reads
   *  goods received notes): without it, Issue key is not offered. */
  canIssueKey?: boolean;
  /** AutoCount Companies view: both Create dialogs pick companies, so
   *  without it neither is offered and the page names the missing right. */
  canReadCompanies?: boolean;
  /** AutoCount Pull manage: the hint is only for a user who could create. */
  canManagePull?: boolean;
}

const AC_COMPANIES_READ_LABEL = 'AutoCount Companies: View';
const AC_SYNC_READ_LABEL = 'AutoCount Sync: View';

function companyName(companies: AutocountCompany[], id: string): string {
  return companies.find((c) => c.id === id)?.name ?? id;
}

/** A click inside the row's action cell must not also open the row. */
const stopRowClick = (event: React.MouseEvent) => event.stopPropagation();

/**
 * `/autocount/pull` (AC-10-38) - ONE `ResourceList`, Keys | Snapshots as an
 * N-way segment (rendered as a `SearchSelect` by the shell). Columns/actions
 * differ entirely by segment; `activeSegment` is a side-channel the fetcher
 * itself reports (the shell owns segment SELECTION internally, but never
 * exposes it to the config as a prop) - the same "additive side channel"
 * shape `onFilterChange` already uses elsewhere.
 */
export function useAutocountPullListConfig({
  companies,
  onIssueKey,
  onBuildSnapshot,
  canIssueKey = true,
  canReadCompanies = true,
  canManagePull = true,
}: UsePullListConfigOptions): ResourceListConfig<AutocountPullListRow> {
  const { formatDateTime } = useDatetime();
  const [activeSegment, setActiveSegment] = useState<'keys' | 'snapshots'>('keys');

  return useMemo<ResourceListConfig<AutocountPullListRow>>(() => {
    // Permission hint standard: a manager missing a right the Create dialog
    // needs sees which one, instead of a button that would 403.
    const missing: string[] = [];
    if (!canReadCompanies) missing.push(AC_COMPANIES_READ_LABEL);
    if (activeSegment === 'keys' && !canIssueKey) missing.push(AC_SYNC_READ_LABEL);
    const action = activeSegment === 'snapshots' ? 'Building a snapshot' : 'Issuing a key';
    const hint =
      canManagePull && missing.length > 0
        ? `${action} requires the ${missing.join(' and ')} ${missing.length > 1 ? 'permissions' : 'permission'}.`
        : null;
    // Hoisted so the Keys table's own `actions` column (below) and the
    // config-level `actions` field (bulk/card surfaces) share the SAME
    // registry - browser round 2, AC-10-37/38: Revoke was declared here but
    // never reachable because no column rendered an `ActionMenu` for the
    // (non-card) table view, and Key rows carry `rowHref: '#'` so there is
    // no row-click affordance either.
    const actions: ResourceAction<AutocountPullListRow>[] = [
      {
        id: 'revoke',
        label: 'Revoke',
        tone: 'destructive',
        surfaces: { row: true },
        permission: AC_PULL_MANAGE,
        // A revoked key offers no Revoke at all (foolproof-UI, the same
        // dead-control rule the Entities tab's "Edit first-run window"
        // follows) - the row's `StatusBadge` already reads "Revoked", so a
        // second, disabled affordance would only invite a needless click.
        isVisible: (rows) => rows[0]?.kind === 'key' && !rows[0].revokedAt,
        // The CORE deferred-action grace window (AC-10-38) - never a
        // hand-rolled confirm dialog. Registered server-side (S3/S4)
        // beside `autocount_etl_task.repush`.
        deferred: {
          actionKey: 'autocount_pull_api_key.revoke',
          entityType: 'autocount_pull_api_key',
          // Foundryx UIUX switch only (slice W5-AC-OPS): names the key in the
          // grace-window toast.
          fxName: (rows) => {
            const row = rows[0];
            return row?.kind === 'key' ? row.name : undefined;
          },
        },
      },
    ];

    const keyColumns: ColumnDef<AutocountPullListRow>[] = [
      {
        id: 'name',
        accessorFn: (row) => (row.kind === 'key' ? row.name : ''),
        meta: { headerTitle: 'Name', reorderable: false },
        header: ({ column }) => <DataGridColumnHeader title="Name" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'key' ? (
            <div className="flex min-w-0 flex-col gap-0.5">
              <span className="text-sm font-medium text-foreground">{row.original.name}</span>
              <code className="text-xs text-muted-foreground">{row.original.keyPrefix}...</code>
            </div>
          ) : null,
        size: 220,
        enableSorting: false,
      },
      {
        id: 'companies',
        meta: { headerTitle: 'Companies' },
        header: ({ column }) => <DataGridColumnHeader title="Companies" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'key' ? (
            <OverflowPills
              items={row.original.companyIds}
              keyFor={(id) => id}
              renderPill={(id) => (
                <Badge variant="secondary" appearance="light" size="sm">
                  {companyName(companies, id)}
                </Badge>
              )}
            />
          ) : null,
        size: 220,
        enableSorting: false,
      },
      {
        id: 'createdAt',
        accessorFn: (row) => (row.kind === 'key' ? row.createdAt : null),
        meta: { headerTitle: 'Created' },
        header: ({ column }) => <DataGridColumnHeader title="Created" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'key' ? (
            <span className="text-sm text-muted-foreground">
              {row.original.createdAt ? formatDateTime(row.original.createdAt) : '-'}
            </span>
          ) : null,
        size: 170,
        enableSorting: false,
      },
      {
        id: 'lastUsedAt',
        accessorFn: (row) => (row.kind === 'key' ? row.lastUsedAt : null),
        meta: { headerTitle: 'Last used' },
        header: ({ column }) => <DataGridColumnHeader title="Last used" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'key' ? (
            <span className="text-sm text-muted-foreground">
              {row.original.lastUsedAt ? formatDateTime(row.original.lastUsedAt) : 'Never'}
            </span>
          ) : null,
        size: 170,
        enableSorting: false,
      },
      {
        id: 'status',
        meta: { headerTitle: 'Status' },
        header: ({ column }) => <DataGridColumnHeader title="Status" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'key' ? (
            <StatusBadge
              status={row.original.revokedAt ? 'revoked' : 'active'}
              registry={AC_PULL_KEY_STATUS_REGISTRY}
              size="sm"
            />
          ) : null,
        size: 120,
        enableSorting: false,
      },
      {
        // The table view renders the row `…` menu from an explicit column
        // (the shell only auto-wraps it in CARD view) - same shape the
        // Entities tab and Terminology/Connections/Workflows use.
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) =>
          row.original.kind === 'key' ? (
            <div onClick={stopRowClick} className="flex justify-end">
              <ActionMenu
                actions={actions}
                rows={[row.original]}
                runtime={{ reload: table.options.meta?.reload ?? (() => {}) }}
                surface="row"
              />
            </div>
          ) : null,
        size: 60,
        enableSorting: false,
        enableHiding: false,
      },
    ];

    const snapshotColumns: ColumnDef<AutocountPullListRow>[] = [
      {
        id: 'entity',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.entityType : ''),
        meta: { headerTitle: 'Entity', reorderable: false },
        header: ({ column }) => <DataGridColumnHeader title="Entity" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <span className="text-sm font-medium text-foreground">
              {entityLabel(pullEntityFromWire(row.original.entityType))}
            </span>
          ) : null,
        size: 160,
        enableSorting: false,
      },
      {
        id: 'company',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.companyId : ''),
        meta: { headerTitle: 'Company' },
        header: ({ column }) => <DataGridColumnHeader title="Company" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <span className="text-sm text-foreground">{companyName(companies, row.original.companyId)}</span>
          ) : null,
        size: 180,
        enableSorting: false,
      },
      {
        id: 'status',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.status : ''),
        meta: { headerTitle: 'Status' },
        header: ({ column }) => <DataGridColumnHeader title="Status" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <StatusBadge
              status={row.original.status as AutocountPullSnapshotStatus}
              registry={AC_PULL_SNAPSHOT_STATUS_REGISTRY}
              size="sm"
            />
          ) : null,
        size: 130,
        enableSorting: false,
      },
      {
        id: 'records',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.recordCount : 0),
        meta: { headerTitle: 'Records', fxAlign: 'end' },
        header: ({ column }) => <DataGridColumnHeader title="Records" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <span className="text-sm text-muted-foreground">
              {row.original.status === 'ready' ? row.original.recordCount.toLocaleString('en-US') : '-'}
            </span>
          ) : null,
        size: 120,
        enableSorting: false,
      },
      {
        id: 'complete',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.complete : false),
        meta: { headerTitle: 'Complete' },
        header: ({ column }) => <DataGridColumnHeader title="Complete" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' && row.original.status === 'ready' ? (
            <Badge variant={row.original.complete ? 'success' : 'warning'} appearance="light" size="sm">
              {row.original.complete ? 'Complete' : 'Partial'}
            </Badge>
          ) : null,
        size: 120,
        enableSorting: false,
      },
      {
        id: 'built',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.extractedAt : null),
        meta: { headerTitle: 'Built' },
        header: ({ column }) => <DataGridColumnHeader title="Built" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <span className="text-sm text-muted-foreground">
              {row.original.extractedAt ? formatDateTime(row.original.extractedAt) : '-'}
            </span>
          ) : null,
        size: 170,
        enableSorting: false,
      },
      {
        id: 'expires',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.expiresAt : null),
        meta: { headerTitle: 'Expires' },
        header: ({ column }) => <DataGridColumnHeader title="Expires" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <span className="text-sm text-muted-foreground">
              {row.original.expiresAt ? formatDateTime(row.original.expiresAt) : '-'}
            </span>
          ) : null,
        size: 170,
        enableSorting: false,
      },
      {
        id: 'requestedVia',
        accessorFn: (row) => (row.kind === 'snapshot' ? row.requestedVia : ''),
        meta: { headerTitle: 'Requested via' },
        header: ({ column }) => <DataGridColumnHeader title="Requested via" column={column} />,
        cell: ({ row }) =>
          row.original.kind === 'snapshot' ? (
            <ClampedText
              text={row.original.requestedVia === 'gateway' ? 'Consumer' : 'Operator'}
              lines={1}
              className="text-sm text-muted-foreground"
            />
          ) : null,
        size: 140,
        enableSorting: false,
      },
    ];

    return {
      viewKey: 'autocount.pull.list',
      columns: activeSegment === 'snapshots' ? snapshotColumns : keyColumns,
      getRowId: pullRowId,
      // The deferred-actions engine parks against the BACKEND row id, never
      // the shell's own prefixed `getRowId` (a union row's discriminant).
      getEntityId: (row) => row.id,
      rowHref: (row) => (row.kind === 'snapshot' ? acPullSnapshotHref(row.id) : '#'),
      fetcher: async (query: ListQuery): Promise<ListResult<AutocountPullListRow>> => {
        const segment = query.segment === 'snapshots' ? 'snapshots' : 'keys';
        setActiveSegment(segment);
        if (segment === 'snapshots') {
          const result = await autocountService.listPullSnapshots({
            page: query.page,
            pageSize: query.pageSize,
          });
          return {
            data: result.data.map((s) => ({ kind: 'snapshot', ...s }) as AutocountPullListRow),
            total: result.total,
            page: result.page,
          };
        }
        const keys = await autocountService.listPullKeys();
        const start = query.page * query.pageSize;
        const data: AutocountPullListRow[] = keys
          .slice(start, start + query.pageSize)
          .map((k) => ({ kind: 'key', ...k }) as AutocountPullListRow);
        return { data, total: keys.length, page: query.page };
      },
      searchPlaceholder: activeSegment === 'snapshots' ? 'Search snapshots' : 'Search keys',
      filterFields: [],
      exportColumns: [],
      actions,
      enableStatusViews: false,
      segments: [
        { id: 'keys', label: 'Keys' },
        { id: 'snapshots', label: 'Snapshots' },
      ],
      defaultSegment: 'keys',
      createLabel: activeSegment === 'snapshots' ? 'Build snapshot' : 'Issue key',
      createPermission: AC_PULL_MANAGE,
      onCreate: !canReadCompanies
        ? undefined
        : activeSegment === 'snapshots'
          ? onBuildSnapshot
          : canIssueKey
            ? onIssueKey
            : undefined,
      pageDescription: hint ? <p className="text-xs text-warning">{hint}</p> : undefined,
      // Foundryx UIUX switch only (slice W5-AC-OPS); ignored while off. Issue
      // key and Build snapshot stay the list's own red action (Create).
      fx: {
        noun: activeSegment === 'snapshots' ? 'snapshots' : 'keys',
        columnKind: { status: 'status' },
      },
    };
  }, [
    activeSegment,
    canIssueKey,
    canManagePull,
    canReadCompanies,
    companies,
    formatDateTime,
    onBuildSnapshot,
    onIssueKey,
  ]);
}
