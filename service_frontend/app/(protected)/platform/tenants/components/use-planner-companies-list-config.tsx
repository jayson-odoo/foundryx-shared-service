'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { CircleCheck, CircleOff, Pencil } from 'lucide-react';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { StatusBadge, type StatusRegistry } from '@/components/platform/status-badge';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import type { Planner3dCompany } from '@/types/planner3d-companies';
import type { ListQuery, ListResult } from '@/types/resource';

/** The platform key that gates every planner-company route (contract 8). */
export const PLANNER_COMPANIES_PERMISSION = 'tenants.manage_modules';

type CompanyState = 'ACTIVE' | 'OFF';

const COMPANY_STATE: StatusRegistry<CompanyState> = {
  ACTIVE: { label: 'Active', tone: 'success' },
  OFF: { label: 'Off', tone: 'secondary' },
};

const stateOf = (c: Planner3dCompany): CompanyState => (c.active ? 'ACTIVE' : 'OFF');

const spec: ClientListSpec<Planner3dCompany> = {
  searchText: (c) => [c.code, c.displayName ?? ''],
  value: (c, field) => {
    switch (field) {
      case 'code':
        return c.code.toLowerCase();
      case 'displayName':
        return (c.displayName ?? '').toLowerCase();
      case 'active':
        return stateOf(c);
      default:
        return null;
    }
  },
};

export interface PlannerCompaniesListOptions {
  list: () => Promise<Planner3dCompany[]>;
  refreshKey: number;
  onCreate: () => void;
  onEdit: (company: Planner3dCompany) => void;
  onSetActive: (company: Planner3dCompany, active: boolean) => Promise<void>;
}

/** A tenant's planner company codes inside the tenant record's tab. A tenant holds
 *  a handful, so the fetcher loads them whole and `applyClientQuery` pages. */
export function usePlannerCompaniesListConfig({
  list,
  refreshKey,
  onCreate,
  onEdit,
  onSetActive,
}: PlannerCompaniesListOptions): ResourceListConfig<Planner3dCompany> {
  return useMemo<ResourceListConfig<Planner3dCompany>>(() => {
    const actions: ResourceAction<Planner3dCompany>[] = [
      {
        id: 'edit',
        label: 'Edit',
        icon: Pencil,
        permission: PLANNER_COMPANIES_PERMISSION,
        surfaces: { row: true },
        run: (rows) => onEdit(rows[0]),
      },
      {
        id: 'turn-off',
        label: 'Turn off',
        icon: CircleOff,
        permission: PLANNER_COMPANIES_PERMISSION,
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1 && rows[0].active,
        run: (rows) => onSetActive(rows[0], false),
      },
      {
        id: 'turn-on',
        label: 'Turn on',
        icon: CircleCheck,
        permission: PLANNER_COMPANIES_PERMISSION,
        surfaces: { row: true },
        isVisible: (rows) => rows.length === 1 && !rows[0].active,
        run: (rows) => onSetActive(rows[0], true),
      },
    ];
    const columns: ColumnDef<Planner3dCompany>[] = [
      {
        id: 'code',
        accessorFn: (r) => r.code,
        meta: { headerTitle: 'Code' },
        header: ({ column }) => <DataGridColumnHeader title="Code" column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.code} lines={1} className="font-mono text-sm" />,
        size: 180,
        enableSorting: true,
      },
      {
        id: 'displayName',
        accessorFn: (r) => r.displayName ?? '',
        meta: { headerTitle: 'Display name' },
        header: ({ column }) => <DataGridColumnHeader title="Display name" column={column} />,
        cell: ({ row }) =>
          row.original.displayName ? (
            <ClampedText text={row.original.displayName} lines={1} className="font-medium" />
          ) : (
            <span className="text-muted-foreground">-</span>
          ),
        size: 220,
        enableSorting: true,
      },
      {
        id: 'active',
        accessorFn: (r) => stateOf(r),
        meta: { headerTitle: 'Active' },
        header: ({ column }) => <DataGridColumnHeader title="Active" column={column} />,
        cell: ({ row }) => (
          <div className="flex items-start">
            <StatusBadge status={stateOf(row.original)} registry={COMPANY_STATE} />
          </div>
        ),
        size: 110,
        enableSorting: true,
      },
      {
        id: 'actions',
        meta: { reorderable: false },
        header: () => null,
        cell: ({ row, table }) => (
          <div className="flex justify-end">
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
        enableResizing: false,
      },
    ];
    const fetcher = async (query: ListQuery): Promise<ListResult<Planner3dCompany>> => {
      void refreshKey;
      return applyClientQuery(await list(), query, spec);
    };
    return {
      enableStatusViews: false,
      pinRowActions: true,
      ...embeddedListConfig<Planner3dCompany>({
        viewKey: 'platform.tenant.planner-companies',
        columns,
        fetcher,
        getRowId: (c) => c.id,
        rowHref: () => '#',
        searchPlaceholder: 'Search codes…',
        defaultSort: { id: 'code', desc: false },
        createLabel: 'Create',
        createPermission: PLANNER_COMPANIES_PERMISSION,
        onCreate,
        actions,
      }),
      // A row click opens the record: the same Edit dialog as the row menu's Edit.
      onRowSelect: (row) => onEdit(row),
    };
  }, [list, refreshKey, onCreate, onEdit, onSetActive]);
}
