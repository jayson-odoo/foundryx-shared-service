'use client';

import { useMemo } from 'react';
import type { ColumnDef } from '@tanstack/react-table';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { StatusBadge, type StatusRegistry } from '@/components/platform/status-badge';
import { ClampedText } from '@/components/platform/clamped-text';
import type { ResourceListConfig } from '@/components/platform/resource-list';
import type { ListQuery, ListResult } from '@/types/resource';
import { applyClientQuery, type ClientListSpec } from '@/lib/client-list-query';
import { toCsv } from '@/lib/csv';
import { formMapRows, type FormMapRow, type FormNames } from '../lib/lead-field-map';
import { useLeadCapture } from '../context';
import type { LeadCaptureMessages } from '../messages';

const formMapStatus = (words: LeadCaptureMessages): StatusRegistry<FormMapRow['status']> => ({
  NEEDS_MAPPING: { label: words.needsMapping, tone: 'warning' },
  MAPPED: { label: words.mapped, tone: 'success' },
});

const spec: ClientListSpec<FormMapRow> = {
  searchText: (r) => [r.pageName, r.formName],
  value: (r, field) => {
    switch (field) {
      case 'page':
        return r.pageName.toLowerCase();
      case 'form':
        return r.formName.toLowerCase();
      case 'mapped':
        return r.mappedCount;
      case 'unmapped':
        return r.unmappedCount;
      case 'status':
        return r.status;
      default:
        return null;
    }
  },
};

/**
 * Form maps (lane L-D, AC-64-57): one row per (Page, form) the company knows -
 * forms with a map and forms with a "Map fields" notice. A row click opens the
 * Map fields popup; Create adds a form by its Instant Form id.
 */
export function useFormMapList(
  onOpen: (row: FormMapRow) => void,
  onCreate: () => void,
  onlySourceId?: string,
): ResourceListConfig<FormMapRow> {
  const { adapter, words } = useLeadCapture();
  return useMemo<ResourceListConfig<FormMapRow>>(() => {
    const statuses = formMapStatus(words);
    const columns: ColumnDef<FormMapRow>[] = [
      {
        id: 'page',
        accessorFn: (r) => r.pageName,
        meta: { headerTitle: words.page },
        header: ({ column }) => <DataGridColumnHeader title={words.page} column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.pageName} lines={1} />,
        size: 220,
        enableSorting: true,
      },
      {
        id: 'form',
        accessorFn: (r) => r.formName,
        meta: { headerTitle: words.form },
        header: ({ column }) => <DataGridColumnHeader title={words.form} column={column} />,
        cell: ({ row }) => <ClampedText text={row.original.formName} lines={1} className="font-medium" />,
        size: 260,
        enableSorting: true,
      },
      {
        id: 'mapped',
        accessorFn: (r) => r.mappedCount,
        meta: { headerTitle: words.mappedQuestions },
        header: ({ column }) => <DataGridColumnHeader title={words.mappedQuestions} column={column} />,
        cell: ({ row }) => <span className="text-sm">{row.original.mappedCount}</span>,
        size: 160,
        enableSorting: true,
      },
      {
        id: 'unmapped',
        accessorFn: (r) => r.unmappedCount,
        meta: { headerTitle: words.answersInNotes },
        header: ({ column }) => <DataGridColumnHeader title={words.answersInNotes} column={column} />,
        cell: ({ row }) => (
          <span className="text-sm">{row.original.unmappedCount === null ? '-' : row.original.unmappedCount}</span>
        ),
        size: 160,
        enableSorting: true,
      },
      {
        id: 'status',
        accessorFn: (r) => r.status,
        meta: { headerTitle: words.status },
        header: ({ column }) => <DataGridColumnHeader title={words.status} column={column} />,
        cell: ({ row }) => (
          <div className="flex items-start">
            <StatusBadge status={row.original.status} registry={statuses} />
          </div>
        ),
        size: 150,
        enableSorting: true,
      },
    ];

    const fetcher = async (query: ListQuery): Promise<ListResult<FormMapRow>> => {
      const all = await adapter.allSources();
      const sources = onlySourceId ? all.filter((s) => s.id === onlySourceId) : all;
      // Form names from each Page's form list (one Meta read per Page); a Page
      // whose list cannot be read falls back to the notice name / form id.
      const names: FormNames = {};
      await Promise.all(
        sources.map(async (source) => {
          try {
            const forms = await adapter.listForms(source.id);
            names[source.id] = Object.fromEntries(forms.data.map((f) => [f.id, f.name]));
          } catch {
            names[source.id] = {};
          }
        }),
      );
      return applyClientQuery(formMapRows(sources, names), query, spec);
    };

    const exporter = async (query: ListQuery): Promise<string> => {
      const { data } = await fetcher({ ...query, page: 0, pageSize: 10_000 });
      return toCsv(
        [words.page, words.form, words.mappedQuestions, words.answersInNotes, words.status],
        data.map((r) => [
          r.pageName,
          r.formName,
          String(r.mappedCount),
          r.unmappedCount === null ? '-' : String(r.unmappedCount),
          statuses[r.status].label,
        ]),
      );
    };

    return {
      viewKey: 'lead-capture.form-maps',
      columns,
      getRowId: (r) => r.id,
      rowHref: () => '#',
      onRowSelect: (row) => onOpen(row),
      fetcher,
      exporter,
      filterFields: [
        {
          field: 'status',
          label: words.status,
          type: 'enum',
          options: [
            { label: words.needsMapping, value: 'NEEDS_MAPPING' },
            { label: words.mapped, value: 'MAPPED' },
          ],
        },
      ],
      exportColumns: [
        { id: 'page', label: words.page },
        { id: 'form', label: words.form },
        { id: 'mapped', label: words.mappedQuestions },
        { id: 'unmapped', label: words.answersInNotes },
        { id: 'status', label: words.status },
      ],
      actions: [],
      searchPlaceholder: words.searchForms,
      defaultSort: { id: 'status', desc: true },
      exportFilename: 'lead-capture-form-maps',
      enableStatusViews: false,
      urlState: true,
      createLabel: words.create,
      createPermission: 'lead_capture.manage',
      onCreate,
    };
  }, [adapter, onOpen, onCreate, onlySourceId, words]);
}
