import type { ColumnDef } from '@tanstack/react-table';
import { ClampedText } from '@/components/platform/clamped-text';
import { DataGridColumnHeader } from '@/components/ui/data-grid-column-header';
import { toCsv } from '@/lib/csv';
import type { HistoryEntry } from '@/types/record-history';
import type { FilterFieldDef } from '@/types/resource';

const DASH = '-';

export const HISTORY_COLUMNS: { id: Exclude<keyof HistoryEntry, 'id'>; title: string; size: number }[] = [
  { id: 'at', title: 'When', size: 200 },
  { id: 'who', title: 'Who', size: 160 },
  { id: 'onBehalfOf', title: 'On behalf of', size: 150 },
  { id: 'action', title: 'Action', size: 170 },
  { id: 'from', title: 'From', size: 200 },
  { id: 'to', title: 'To', size: 200 },
];

type FormatAt = (iso: string) => string;

function text(r: HistoryEntry, id: keyof HistoryEntry, formatAt: FormatAt): string {
  if (id === 'at') return r.at ? formatAt(r.at) : DASH;
  return r[id] || DASH;
}

/** The six columns both History views show. `sortable` limits the sorting. */
export function historyColumns(formatAt: FormatAt, sortable?: string[]): ColumnDef<HistoryEntry>[] {
  return HISTORY_COLUMNS.map((c) => ({
    id: c.id,
    accessorFn: (r: HistoryEntry) => (c.id === 'at' ? (r.at ?? '') : (r[c.id] ?? '').toLowerCase()),
    enableSorting: sortable ? sortable.includes(c.id) : undefined,
    meta: { headerTitle: c.title },
    header: ({ column }) => <DataGridColumnHeader title={c.title} column={column} />,
    cell: ({ row }) => <ClampedText text={text(row.original, c.id, formatAt)} lines={1} />,
    size: c.size,
  }));
}

export function historyFilterFields(actions: { label: string; value: string }[]): FilterFieldDef[] {
  return [
    { field: 'action', label: 'Action', type: 'enum', options: actions },
    { field: 'who', label: 'Who', type: 'text' },
    { field: 'onBehalfOf', label: 'On behalf of', type: 'text' },
    { field: 'at', label: 'When', type: 'date' },
  ];
}

export function historyCsv(rows: HistoryEntry[], columnIds: string[], formatAt: FormatAt): string {
  const picked = HISTORY_COLUMNS.filter((c) => columnIds.includes(c.id));
  return toCsv(
    picked.map((c) => c.title),
    rows.map((r) => picked.map((c) => text(r, c.id, formatAt))),
  );
}
