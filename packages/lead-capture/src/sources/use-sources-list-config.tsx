'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { History, KeyRound, Link2, RefreshCw, Unplug } from 'lucide-react';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { ClampedText } from '@/components/platform/clamped-text';
import { StatusBadge } from '@/components/platform/status-badge';
import type { ResourceAction, ResourceListConfig } from '@/components/platform/resource-list';
import { useDatetime } from '@/hooks/use-datetime';
import { toast } from '@/lib/toast';
import { useLeadCapture } from '../context';
import { leadCaptureErrorMessage } from '../lib/errors';
import { sourceStatuses } from '../lib/labels';
import { fill, type LeadCaptureMessages } from '../messages';
import type { HostSourceKind, LeadSourcesProps } from '../types';
import type { FilterFieldDef } from '@/types/resource';
import { PLATFORM_LABELS } from './source-status';
import { channelLabel, fetchSources, type SourceRow } from './source-rows';

const stop = (e: React.MouseEvent) => e.stopPropagation();

const filterFields = (words: LeadCaptureMessages, hostKinds: HostSourceKind[]): FilterFieldDef[] => [
  {
    field: 'status',
    label: words.status,
    type: 'enum',
    operators: ['in'],
    options: Object.entries(sourceStatuses(words)).map(([value, meta]) => ({ value, label: meta.label })),
  },
  {
    field: 'platform',
    label: words.channel,
    type: 'enum',
    operators: ['in'],
    options: [
      ...Object.entries(PLATFORM_LABELS).map(([value, label]) => ({ value, label })),
      ...hostKinds.map((k) => ({ value: k.key, label: k.label })),
    ],
  },
];

/** Parked by the published package (`host/pending-actions.ts`). */
export const DISCONNECT_ACTION = 'lead_capture_sources.disconnect';

/** Google Ads leads arrive by key, so only these can lose their sign-in. */
const SIGN_IN_AGAIN = new Set(['facebook', 'google_forms']);
const ROUTING = new Set(['WAITING_FOR_TEST', 'LIVE']);

/** One badge per row: what a person must know wins over "Live". */
function shownStatus(r: SourceRow) {
  if (r.channelOff && ROUTING.has(r.status)) return 'READING_OFF';
  return r.problem ? 'QUESTION_REMOVED' : r.status;
}

export interface SourcesListOptions
  extends Pick<LeadSourcesProps, 'onOpenSource' | 'sourceHref' | 'onMapFields' | 'allowDisconnect'> {
  hostKinds: HostSourceKind[];
  openWizard: (sourceId?: string) => void;
  onCreate: () => void;
}

/** The host kinds' own row actions; each shows only on rows of its kind. */
function hostActions(kinds: HostSourceKind[], failed: string): ResourceAction<SourceRow>[] {
  return kinds.flatMap((kind) =>
    (kind.actions ?? []).map((action) => ({
      id: `${kind.key}:${action.key}`,
      label: action.label,
      surfaces: { row: true },
      permission: action.needsManage ? 'lead_capture.manage' : undefined,
      isVisible: (rows: SourceRow[]) => rows.every((r) => r.host?.kind.key === kind.key),
      run: async (rows: SourceRow[], runtime: { reload: () => void }) => {
        try {
          await action.run(rows[0].host!.id);
          runtime.reload();
        } catch (err) {
          toast.error(err instanceof Error && err.message ? err.message : failed);
        }
      },
    })),
  );
}

export function useSourcesListConfig({
  hostKinds,
  openWizard,
  onCreate,
  onOpenSource,
  sourceHref,
  onMapFields,
  allowDisconnect,
}: SourcesListOptions): ResourceListConfig<SourceRow> {
  const { adapter, words } = useLeadCapture();
  const { formatDmyDateTime } = useDatetime();

  return useMemo<ResourceListConfig<SourceRow>>(() => {
    const actions: ResourceAction<SourceRow>[] = [
      {
        id: 'reconnect',
        label: words.reconnect,
        icon: RefreshCw,
        surfaces: { row: true },
        permission: 'lead_capture.manage',
        isVisible: (rows) => rows.every((r) => SIGN_IN_AGAIN.has(r.platform) && !ROUTING.has(r.status) && !r.channelOff),
        run: (rows) => openWizard(rows[0].id),
      },
      {
        // Google Ads (card 68a R8): the wizard shows the URL with a new key; the old key stops at once.
        id: 'new-key',
        label: words.newKey,
        icon: KeyRound,
        surfaces: { row: true },
        permission: 'lead_capture.manage',
        isVisible: (rows) => rows.every((r) => r.platform === 'google' && r.status !== 'DISCONNECTED'),
        run: (rows) => openWizard(rows[0].id),
      },
      {
        id: 'map-fields',
        label: words.mapFields,
        icon: Link2,
        surfaces: { row: true },
        permission: 'lead_capture.manage',
        isVisible: (rows) =>
          rows.every(
            (r) =>
              // The setup page has no fields step for a Google Form.
              (r.platform === 'facebook' || (r.platform === 'google_forms' && onMapFields !== undefined)) &&
              ROUTING.has(r.status) &&
              !r.channelOff &&
              r.needsMapping.length > 0,
          ),
        run: (rows) => (onMapFields ?? openWizard)(rows[0].id),
      },
      ...(adapter.importExisting
        ? [
            {
              id: 'import-existing',
              label: words.importExisting,
              icon: History,
              surfaces: { row: true },
              permission: 'lead_capture.manage',
              isVisible: (rows: SourceRow[]) =>
                rows.every((r) => r.platform === 'google_forms' && r.status === 'LIVE' && !r.channelOff),
              run: async (rows: SourceRow[]) => {
                try {
                  await adapter.importExisting!(rows[0].id);
                  toast.success(words.importStarted);
                } catch (err) {
                  toast.error(leadCaptureErrorMessage(err, words.actionFailed));
                }
              },
            },
          ]
        : []),
      ...(allowDisconnect
        ? [
            {
              id: 'disconnect',
              label: words.disconnect,
              icon: Unplug,
              tone: 'destructive' as const,
              surfaces: { row: true },
              permission: 'lead_capture.manage',
              isVisible: (rows: SourceRow[]) => rows.every((r) => !r.host && r.status !== 'DISCONNECTED'),
              // A countdown with Cancel, never a confirm dialog.
              deferred: { actionKey: DISCONNECT_ACTION, entityType: 'lead_capture_source' },
            },
          ]
        : []),
      ...hostActions(hostKinds, words.actionFailed),
    ];
    const shown = {
      ...sourceStatuses(words),
      READING_OFF: { label: words.readingOff, tone: 'warning' as const },
      QUESTION_REMOVED: { label: words.questionRemoved, tone: 'destructive' as const },
    };

    const leads7d: ColumnDef<SourceRow> = {
      id: 'leads7d',
      accessorFn: (r) => r.leads7d,
      meta: { headerTitle: words.leads7d },
      header: ({ column }) => <DataGridColumnHeader title={words.leads7d} column={column} />,
      cell: ({ row }) => <span className="text-sm">{row.original.leads7d ?? '-'}</span>,
      size: 130,
      enableSorting: true,
    };

    const columns: ColumnDef<SourceRow>[] = [
      {
        id: 'platform',
        accessorFn: (r) => r.platform,
        meta: { headerTitle: words.channel },
        header: ({ column }) => <DataGridColumnHeader title={words.channel} column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-foreground">{channelLabel(row.original)}</span>
        ),
        size: 120,
        enableSorting: true,
      },
      {
        id: 'name',
        accessorFn: (r) => r.name,
        meta: { headerTitle: words.source },
        header: ({ column }) => <DataGridColumnHeader title={words.source} column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.name} lines={1} className="font-medium text-foreground" />,
        size: 240,
        enableSorting: true,
      },
      {
        id: 'pageName',
        accessorFn: (r) => r.pageName,
        meta: { headerTitle: words.account },
        header: ({ column }) => <DataGridColumnHeader title={words.account} column={column} />,
        // A form's title is its name already: say whose sign-in reads it.
        cell: ({ row: { original: r } }) => (
          <ClampedText
            text={(r.platform === 'google_forms' && r.accountEmail) || (r.pageName ?? '-')}
            lines={1}
            className="text-sm"
          />
        ),
        size: 220,
        enableSorting: true,
      },
      {
        id: 'status',
        accessorFn: (r) => r.status,
        meta: { headerTitle: words.status },
        header: ({ column }) => <DataGridColumnHeader title={words.status} column={column} />,
        cell: ({ row }) => (
          <StatusBadge status={shownStatus(row.original)} registry={shown} />
        ),
        // "Waiting for test" must fit at 1280 px without being cut (crew pass 3208a91e).
        size: 190,
        minSize: 190,
        enableSorting: true,
      },
      {
        id: 'needsMapping',
        accessorFn: (r) => r.needsMapping.length,
        meta: { headerTitle: words.unmappedForms },
        header: ({ column }) => <DataGridColumnHeader title={words.unmappedForms} column={column} />,
        cell: ({ row }) => <span className="text-sm">{row.original.needsMapping.length || '-'}</span>,
        size: 140,
        enableSorting: true,
      },
      ...(adapter.countsLeads ? [leads7d] : []),
      {
        id: 'lastLeadAt',
        accessorFn: (r) => r.lastLeadAt,
        meta: { headerTitle: words.lastLead },
        header: ({ column }) => <DataGridColumnHeader title={words.lastLead} column={column} />,
        cell: ({ row }) => (
          <span className="text-sm text-muted-foreground">
            {row.original.lastLeadAt ? formatDmyDateTime(row.original.lastLeadAt) : '-'}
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

    // Rows open in the host: its own page for a source, or a kind's `onOpen`.
    const opensInHost = !sourceHref && Boolean(onOpenSource || hostKinds.some((k) => k.onOpen));

    return {
      viewKey: 'lead-capture.sources',
      pageTitle: words.sourcesTitle,
      columns,
      // Wider than a 1280 px screen, so the row menu stays at the right edge.
      pinRowActions: true,
      getRowId: (r) => r.id,
      rowHref: (r) => (r.host || !sourceHref ? '#' : sourceHref(r)),
      onRowSelect: opensInHost
        ? (r) => {
            if (r.host) r.host.kind.onOpen?.(r.host.id);
            else onOpenSource?.(r);
          }
        : undefined,
      fetcher: (q) =>
        fetchSources(adapter, hostKinds, q, (kind) => toast.error(fill(words.hostSourcesFailed, { label: kind.label }))),
      filterFields: filterFields(words, hostKinds),
      exportColumns: [],
      enableStatusViews: false,
      urlState: true,
      actions,
      searchPlaceholder: words.searchSources,
      defaultSort: { id: 'createdAt', desc: true },
      createLabel: words.create,
      createPermission: 'lead_capture.manage',
      onCreate,
    };
  }, [
    adapter,
    allowDisconnect,
    formatDmyDateTime,
    hostKinds,
    onCreate,
    onMapFields,
    onOpenSource,
    openWizard,
    sourceHref,
    words,
  ]);
}
