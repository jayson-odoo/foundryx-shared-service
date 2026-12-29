'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { Play } from 'lucide-react';
import { toast } from '@/lib/toast';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ClampedText } from '@/components/platform/clamped-text';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { embeddedListConfig } from '@/components/platform/resource-list/embedded-list-config';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { useMediaQuery } from '@/hooks/use-media-query';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import type { ListQuery, ListResult } from '@/types/resource';

/** One scheduled / background task (owner standing rule: last run, last error, Run now). */
export interface ScheduledTask {
  key: string;
  name: string;
  schedule: string;
  lastRunAt: string | null;
  lastError: string | null;
  /** False while the task cannot run (its feature is off): no Run now. */
  canRun?: boolean;
  /** Run now only started it: last run and last error are still the run before. */
  running?: boolean;
}

/** Where a module's tasks come from: its own service calls + the permission that may run one. */
export interface ScheduledTaskSource {
  viewKey: string;
  managePermission: string;
  list: () => Promise<ScheduledTask[]>;
  /** Runs one task; answers the list after the run. */
  run: (key: string) => Promise<ScheduledTask[]>;
  errorMessage: (err: unknown, fallback: string) => string;
}

const stop = (e: React.MouseEvent) => e.stopPropagation();

const spec: ClientListSpec<ScheduledTask> = {
  searchText: (t) => [t.name, t.schedule],
  value: (t, field) => {
    switch (field) {
      case 'name':
        return t.name.toLowerCase();
      case 'schedule':
        return t.schedule.toLowerCase();
      case 'lastRunAt':
        return t.lastRunAt;
      case 'lastError':
        return t.lastError;
      default:
        return null;
    }
  },
};

/** Run one task now: toast the outcome, then reload the list. */
export function makeRunTaskAction(source: ScheduledTaskSource): ResourceAction<ScheduledTask> {
  return {
    id: 'run-now',
    label: 'Run now',
    icon: Play,
    permission: source.managePermission,
    surfaces: { row: true },
    isVisible: (rows) => rows.length === 1 && rows[0].canRun !== false,
    run: async (rows, runtime) => {
      try {
        const list = await source.run(rows[0].key);
        const after = list.find((t) => t.key === rows[0].key);
        if (after?.running) toast.success(`${rows[0].name} started.`);
        else if (after?.lastError) toast.error(after.lastError);
        else toast.success(`${rows[0].name} ran.`);
      } catch (err) {
        toast.error(source.errorMessage(err, 'Could not run the task. Please try again.'));
      }
      runtime.reload();
    },
  };
}

/** A module's scheduled tasks (gear > Scheduled tasks): a handful, loaded whole and paged client-side. */
export function useScheduledTasksListConfig(
  source: ScheduledTaskSource,
  /** Module-specific row actions after Run now (memoize them: they are a memo dependency). */
  extraActions?: ResourceAction<ScheduledTask>[],
): ResourceListConfig<ScheduledTask> {
  const { formatDmyDateTime } = useDatetime();
  const isPhone = useMediaQuery('(max-width: 639px)');

  return useMemo<ResourceListConfig<ScheduledTask>>(() => {
    const actions = [makeRunTaskAction(source), ...(extraActions ?? [])];
    const col = (
      id: string,
      title: string,
      size: number,
      cell: ColumnDef<ScheduledTask>['cell'],
    ): ColumnDef<ScheduledTask> => ({
      id,
      accessorFn: (r) => spec.value(r, id) as string | null,
      meta: { headerTitle: title },
      header: ({ column }) => <DataGridColumnHeader title={title} column={column} />,
      cell,
      size,
      enableSorting: true,
    });
    const columns: ColumnDef<ScheduledTask>[] = [
      // The first column stays in view on a phone: leave room for a whole time beside it.
      col('name', 'Task', isPhone ? 120 : 180, ({ row }) => <ClampedText text={row.original.name} lines={1} className="font-medium" />),
      col('schedule', 'Schedule', 160, ({ row }) => (
        <ClampedText text={row.original.schedule} lines={1} className="text-sm" />
      )),
      col('lastRunAt', 'Last run', 210, ({ row }) => (
        <ClampedText
          text={row.original.lastRunAt ? formatDmyDateTime(row.original.lastRunAt) : '-'}
          lines={1}
          className="text-sm text-muted-foreground"
        />
      )),
      col('lastError', 'Last error', 240, ({ row }) => (
        <ClampedText text={row.original.lastError || '-'} lines={1} className="text-sm" />
      )),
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
    const fetcher = async (query: ListQuery): Promise<ListResult<ScheduledTask>> =>
      applyClientQuery(await source.list(), query, spec);
    return {
      enableStatusViews: false,
      pinRowActions: true,
      ...embeddedListConfig<ScheduledTask>({
        viewKey: source.viewKey,
        columns,
        fetcher,
        getRowId: (t) => t.key,
        rowHref: () => '#',
        searchPlaceholder: 'Search tasks…',
        defaultSort: { id: 'name', desc: false },
        actions,
      }),
    };
  }, [isPhone, formatDmyDateTime, source, extraActions]);
}
