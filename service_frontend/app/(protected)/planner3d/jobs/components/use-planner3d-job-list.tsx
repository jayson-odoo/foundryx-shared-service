'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { StatusBadge } from '@/components/platform/status-badge';
import { ClampedText } from '@/components/platform/clamped-text';
import type { ResourceListConfig } from '@/components/platform/resource-list';
import type { FilterFieldDef, ListQuery } from '@/types/resource';
import {
  PLANNER3D_JOB_KIND_LABELS,
  type Planner3dJobRow,
  type Planner3dJobScope,
} from '@/types/planner3d';
import { useDatetime } from '@/hooks/use-datetime';
import { usePlanner3dTenantOptions } from '@/hooks/use-planner3d';
import { toCsv } from '@/lib/csv';
import { planner3dService } from '@/services/planner3d-service';
import {
  ENGINE_FILTER_OPTIONS,
  PLANNER3D_JOB_STATUS,
  engineLabel,
  errorText,
  formatDuration,
  formatUsd,
  jobDetailPath,
} from './job-format';
import { cancelJobActions, viewErrorAction } from './job-actions';

/** Column id + header + export value, in column order. One list feeds the
 *  grid, the Columns menu and the export, so they never drift apart. */
interface JobColumn {
  id: string;
  title: string;
  size: number;
  cell: (row: Planner3dJobRow) => React.ReactNode;
  text: (row: Planner3dJobRow) => string;
  platformOnly?: boolean;
}

const noop = () => {};

const muted = (text: string) => <ClampedText text={text} lines={1} className="text-sm text-muted-foreground" />;

/**
 * 3D Planner > Jobs (SS-PLANNER3D-JOBS-LIST) on the Resource shell.
 * `scope` 'tenant' = the signed-in tenant's jobs; 'platform' = every tenant's,
 * with a Tenant column + filter. Paging, sort, filter and search run on the
 * server (`/planner3d/job-list`, `/platform/planner3d/jobs`).
 */
export function usePlanner3dJobList(
  scope: Planner3dJobScope,
  onViewText: (job: Planner3dJobRow) => void = noop,
): ResourceListConfig<Planner3dJobRow> {
  const { formatDmyDateTime } = useDatetime();
  const tenantOptions = usePlanner3dTenantOptions(scope === 'platform');

  const actions = useMemo(() => [viewErrorAction(onViewText), ...cancelJobActions<Planner3dJobRow>(scope)], [onViewText, scope]);

  return useMemo<ResourceListConfig<Planner3dJobRow>>(() => {
    const date = (iso: string | null) => (iso ? formatDmyDateTime(iso) : '-');
    const all: JobColumn[] = [
      {
        id: 'created',
        title: 'Created',
        size: 210,
        cell: (r) => muted(date(r.createdAt)),
        text: (r) => date(r.createdAt),
      },
      {
        id: 'tenant',
        title: 'Tenant',
        size: 170,
        platformOnly: true,
        cell: (r) => <ClampedText text={r.tenantName ?? '-'} lines={1} className="font-medium" />,
        text: (r) => r.tenantName ?? '-',
      },
      {
        id: 'kind',
        title: 'Kind',
        size: 100,
        cell: (r) => <span className="text-sm">{PLANNER3D_JOB_KIND_LABELS[r.kind] ?? r.kind}</span>,
        text: (r) => PLANNER3D_JOB_KIND_LABELS[r.kind] ?? r.kind,
      },
      {
        id: 'status',
        title: 'Status',
        size: 120,
        cell: (r) => (
          <div className="flex items-start">
            <StatusBadge status={r.status} registry={PLANNER3D_JOB_STATUS} size="sm" />
          </div>
        ),
        text: (r) => PLANNER3D_JOB_STATUS[r.status]?.label ?? r.status,
      },
      {
        id: 'engine',
        title: 'Engine',
        size: 120,
        cell: (r) => muted(engineLabel(r.engine)),
        text: (r) => engineLabel(r.engine),
      },
      {
        id: 'product',
        title: 'Product',
        size: 150,
        cell: (r) => <ClampedText text={r.productCode ?? '-'} lines={1} className="text-sm" />,
        text: (r) => r.productCode ?? '-',
      },
      {
        id: 'submittedBy',
        title: 'Submitted by',
        size: 160,
        cell: (r) => muted(r.submittedBy ?? '-'),
        text: (r) => r.submittedBy ?? '-',
      },
      {
        id: 'duration',
        title: 'Duration',
        size: 100,
        cell: (r) => muted(formatDuration(r.durationSeconds)),
        text: (r) => formatDuration(r.durationSeconds),
      },
      {
        id: 'attempts',
        title: 'Retries',
        size: 90,
        cell: (r) => muted(String(r.attempts)),
        text: (r) => String(r.attempts),
      },
      {
        id: 'cost',
        title: 'Cost (US$)',
        size: 110,
        cell: (r) => muted(formatUsd(r.costUsd)),
        text: (r) => formatUsd(r.costUsd),
      },
      {
        id: 'candidates',
        title: 'Candidates',
        size: 110,
        cell: (r) => muted(r.candidates === null ? '-' : String(r.candidates)),
        text: (r) => (r.candidates === null ? '-' : String(r.candidates)),
      },
      {
        id: 'error',
        title: 'Error',
        size: 260,
        cell: (r) => <ClampedText text={errorText(r.error)} lines={1} className={r.error ? 'text-sm text-destructive' : 'text-sm text-muted-foreground'} />,
        text: (r) => errorText(r.error),
      },
    ];
    const visible = all.filter((c) => !c.platformOnly || scope === 'platform');

    const columns: ColumnDef<Planner3dJobRow>[] = visible.map((c) => ({
      id: c.id,
      accessorFn: (r) => c.text(r),
      meta: { headerTitle: c.title },
      header: ({ column }) => <DataGridColumnHeader title={c.title} column={column} />,
      cell: ({ row }) => c.cell(row.original),
      size: c.size,
      enableSorting: true,
    }));
    columns.push({
      id: 'actions',
      meta: { reorderable: false },
      header: () => null,
      cell: ({ row, table }) => {
        const meta = table.options.meta;
        return (
          <div onClick={(e) => e.stopPropagation()} className="flex justify-end">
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
    });

    const filterFields: FilterFieldDef[] = [
      {
        field: 'status',
        label: 'Status',
        type: 'enum',
        options: Object.entries(PLANNER3D_JOB_STATUS).map(([value, meta]) => ({ value, label: meta.label })),
      },
      {
        field: 'kind',
        label: 'Kind',
        type: 'enum',
        options: Object.entries(PLANNER3D_JOB_KIND_LABELS).map(([value, label]) => ({ value, label })),
      },
      { field: 'engine', label: 'Engine', type: 'enum', options: ENGINE_FILTER_OPTIONS },
      { field: 'created', label: 'Created', type: 'date' },
    ];
    if (scope === 'platform') {
      filterFields.unshift({ field: 'tenant', label: 'Tenant', type: 'enum', options: tenantOptions });
    }

    const exporter = async (query: ListQuery, columnIds: string[], ids?: string[]): Promise<string> => {
      // Every row of the filtered list, page by page (the endpoint caps a page at 200).
      const data: Planner3dJobRow[] = [];
      for (let page = 0; ; page += 1) {
        const res = await planner3dService.listJobs(scope, { ...query, page, pageSize: 200 });
        data.push(...res.data);
        if (res.data.length === 0 || data.length >= res.total) break;
      }
      const rows = ids && ids.length ? data.filter((r) => ids.includes(r.id)) : data;
      const picked = columnIds
        .map((id) => visible.find((c) => c.id === id))
        .filter((c): c is JobColumn => Boolean(c));
      const cols = picked.length ? picked : visible;
      return toCsv(
        cols.map((c) => c.title),
        rows.map((r) => cols.map((c) => c.text(r))),
      );
    };

    return {
      viewKey: scope === 'platform' ? 'platform.planner3d.jobs' : 'planner3d.jobs',
      columns,
      pinRowActions: true,
      getRowId: (r) => r.id,
      rowHref: (r) => jobDetailPath(scope, r.id),
      fetcher: (query) => planner3dService.listJobs(scope, query),
      exporter,
      filterFields,
      exportColumns: visible.map((c) => ({ id: c.id, label: c.title })),
      actions,
      searchPlaceholder: 'Search product or job…',
      defaultSort: { id: 'created', desc: true },
      exportFilename: scope === 'platform' ? 'planner3d-jobs-all-tenants' : 'planner3d-jobs',
      enableStatusViews: false,
      urlState: true,
    };
  }, [actions, formatDmyDateTime, scope, tenantOptions]);
}
