'use client';

import { useEffect, useMemo, useRef, useState } from 'react';
import { useRouter } from 'next/navigation';
import type { DragEndEvent } from '@dnd-kit/core';
import { arrayMove, useSortable } from '@dnd-kit/sortable';
import {
  getCoreRowModel,
  useReactTable,
  type ColumnDef,
  type PaginationState,
  type RowSelectionState,
  type SortingState,
} from '@tanstack/react-table';
import {
  Columns3,
  Download,
  Filter,
  GripVertical,
  Info,
  LayoutGrid,
  List,
  Plus,
  Upload,
  X,
} from 'lucide-react';
import { buildListNav, encodeListQuery } from '@/lib/list-context';
import { keepListCtxOnSamePathClick, writeListUrlState } from '@/lib/list-url-state';
import { cn } from '@/lib/utils';
import { useCan } from '@/hooks/use-can';
import { useDatetime } from '@/hooks/use-datetime';
import { useFx } from '@/hooks/use-fx';
import { useResourceList } from '@/hooks/use-resource-list';
import { useViewPreferences } from '@/hooks/use-view-preferences';
import { useImportActivity } from '@/providers/import-activity-provider';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Card,
  CardFooter,
  CardHeader,
  CardHeading,
  CardTable,
  CardToolbar,
} from '@/components/ui/card';
import { Checkbox } from '@/components/ui/checkbox';
import { firstDataColumnIndex } from '@/components/ui/data-grid-table';
import { DataGrid } from '@/components/ui/data-grid';
import { DataGridColumnVisibility } from '@/components/ui/data-grid-column-visibility';
import { DataGridPagination } from '@/components/ui/data-grid-pagination';
import { DataGridTableDnd } from '@/components/ui/data-grid-table-dnd';
import { DataGridTableDndRows } from '@/components/ui/data-grid-table-dnd-rows';
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from '@/components/ui/hover-card';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover';
import { Skeleton } from '@/components/ui/skeleton';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { ListSearchInput } from '@/components/platform/list-search-input';
import { PageHeader } from '@/components/platform/page-header';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { BulkActions } from '@/components/platform/resource-actions/bulk-actions';
import { SearchSelect } from '@/components/platform/search-select';
import { ExportDialog } from './export-dialog';
import { FilterBuilder } from './filter-builder';
import type { ResourceListConfig } from './types';
import { FxResourceList } from '@/components/fx/list/fx-resource-list';

/**
 * Row drag handle - a plain muted GripVertical (matches the triage board's card
 * grip so the two surfaces read consistently, per UX feedback). Grabs the same
 * `useSortable(id)` listeners the DndRows body wires up.
 */
function RowDragGrip({ rowId }: { rowId: string }) {
  const { attributes, listeners, setActivatorNodeRef } = useSortable({
    id: rowId,
  });
  return (
    <button
      type="button"
      ref={setActivatorNodeRef}
      aria-label="Drag to reorder"
      onClick={(e) => e.stopPropagation()}
      className="flex cursor-grab touch-none items-center text-muted-foreground/60 hover:text-foreground active:cursor-grabbing"
      {...attributes}
      {...listeners}
    >
      <GripVertical className="size-4" />
    </button>
  );
}

function countConditions(
  group: { rules: unknown[] } | null | undefined,
): number {
  if (!group) return 0;
  return (group.rules as { kind: string; rules?: unknown[] }[]).reduce(
    (n, r) =>
      n + (r.kind === 'group' ? countConditions(r as { rules: unknown[] }) : 1),
    0,
  );
}

function downloadCsv(filename: string, text: string) {
  const blob = new Blob([text], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export interface ResourceListProps<T extends object> {
  config: ResourceListConfig<T>;
  /**
   * Suppresses the list's own `PageHeader` - for a list embedded inside
   * another record's tab (a form's Templates/Submissions/etc. tab, master-
   * detail) or a chrome-less host, where the PARENT surface already owns the
   * page's one `PageHeader` (or, for a chrome-less embed, none at all).
   */
  hideHeader?: boolean;
  /**
   * AC-DLA-30 fix round 1: restore page/sort/filter/search from the URL's
   * `ctx` on mount (Back lands with the list exactly as the user left it).
   * Defaults to `!hideHeader` - a list that owns its own page IS the thing
   * `ctx` was encoded for; a list embedded in a record's tab sits under that
   * record's OWN `ctx` (its record-nav pager) and must never read it as its
   * own query. The couple of pages that hide their header for purely
   * cosmetic reasons (their own custom wrapper renders the real
   * `PageHeader`) while still owning a real list route pass this explicitly.
   */
  restoreFromCtx?: boolean;
}

/** 341 px of table on a 375 px phone, less a whole date and time (155) and the row menu (60). */
const PHONE_FIRST_COLUMN = 120;

/**
 * The system-wide list view. Driven by a per-entity config (plan 02 §3a):
 * server-side search/filter/sort/paginate, resizable + reorderable + hideable
 * columns persisted per user, row-click into the form (carrying record-nav
 * ctx), bulk actions, and CSV export.
 */
export function ResourceList<T extends object>(props: ResourceListProps<T>) {
  return useFx() ? <FxResourceList {...props} /> : <ResourceListLegacy {...props} />;
}

function ResourceListLegacy<T extends object>({
  config,
  hideHeader,
  restoreFromCtx,
}: ResourceListProps<T>) {
  const router = useRouter();
  const { can } = useCan();
  const { openImport } = useImportActivity();
  // Day filters on moments go out as the user's own local days.
  const { timeZone } = useDatetime();
  const list = useResourceList<T>({
    fetcher: config.fetcher,
    defaultSort: config.defaultSort,
    defaultSegment: config.segments
      ? (config.defaultSegment ?? config.segments[0]?.id)
      : undefined,
    restoreFromCtx: restoreFromCtx ?? !hideHeader,
    filterFields: config.filterFields,
    timeZone,
    listKey: config.viewKey,
  });
  const prefs = useViewPreferences(config.viewKey);
  // Right-click (long-press on touch) on a row opens that row's actions at
  // the cursor (owner standing rule: row actions live in right-click). `n`
  // remounts the menu so a second right-click reopens it.
  const [rowMenu, setRowMenu] = useState<{ row: T; x: number; y: number; n: number } | null>(null);
  const hasRowActions = config.actions.some((a) => a.surfaces.row);
  const pageCommitted = config.onDeferredCommitted;
  const onDeferredCommitted = useMemo(
    () => (pageCommitted ? (_a: unknown, ids: string[]) => pageCommitted(ids) : undefined),
    [pageCommitted],
  );

  // Opt-in (config.urlState): mirror the live query into the address bar's
  // `ctx` so reload / a shared link restores the exact view.
  // Written as the router's own entry (no router action, so a click that is
  // still loading is never dropped) and remembered for a remount (#259).
  const urlState = config.urlState;
  const viewKey = config.viewKey;
  useEffect(() => {
    if (!urlState) return;
    writeListUrlState(viewKey, encodeListQuery(list.query));
  }, [urlState, viewKey, list.query]);
  // Its own sidebar link (same path) would drop `ctx` without a remount:
  // that click is kept from navigating (no timing involved).
  useEffect(() => {
    if (!urlState) return;
    return keepListCtxOnSamePathClick();
  }, [urlState]);

  // The sort this user left last time, once it is loaded: not over a sort in
  // the address (Back, a shared link) or one just chosen, and only by a column
  // this list still sorts by.
  const sortChosen = useRef(false);
  const { isLoaded: prefsLoaded, sort: keptSort } = prefs;
  useEffect(() => {
    if (!prefsLoaded) return;
    if (sortChosen.current) {
      // Chosen before the preferences arrived: it was used, now it is kept too.
      prefs.setSort(list.sort);
      return;
    }
    if (list.isRestored || !keptSort) return;
    if (!config.columns.some((c) => c.id === keptSort.id && c.enableSorting !== false)) return;
    list.setSort(keptSort);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once, when the preferences arrive
  }, [prefsLoaded]);

  // Mirror the current ad-hoc filter tree out to the parent page (opt-in,
  // plan 26 "Save as segment") - purely additive, no behavior change for
  // configs that don't set onFilterChange.
  const onFilterChange = config.onFilterChange;
  useEffect(() => {
    onFilterChange?.(list.filter);
  }, [list.filter, onFilterChange]);

  const [rowSelection, setRowSelection] = useState<RowSelectionState>({});

  // A segment can be deleted out from under the currently-selected view (e.g.
  // "Manage segments" removes the one the list is showing) - fall back to the
  // first configured segment rather than stranding the list on a 404 for an
  // id that no longer exists. Generic for any N-way-segmented list, not just
  // Contacts (plan 26 review round 2, should-fix 3).
  //
  // Round-3 fix: `config.segments.length === 0` can't tell "segment deleted"
  // from "the real segment list hasn't loaded yet" - a config like Contacts'
  // `segmentOptions()` always prepends an `all` sentinel, so `length` is
  // never 0 even before the async list resolves. On a mount that restores a
  // `ctx`-encoded segment (list -> form -> Back, or a shared URL), this
  // effect used to reset to `all` before the real segments arrived. Defer
  // the whole check while `config.segmentsReady === false`; a config that
  // never sets it (segments are always complete) is unaffected.
  const segmentIds = config.segments?.map((s) => s.id).join(' ');
  useEffect(() => {
    if (config.segmentsReady === false) return;
    if (!config.segments || config.segments.length === 0) return;
    if (list.segment && config.segments.some((s) => s.id === list.segment)) return;
    setRowSelection({});
    list.setSegment(config.segments[0].id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- segmentIds is the stable dep for config.segments' identity; list.segment/list.setSegment are read fresh each run
  }, [segmentIds, list.segment, config.segmentsReady]);
  const [filterOpen, setFilterOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);

  // Card/list view - only offered when the config supplies a card renderer.
  // Persisted per user per list in localStorage (no backend column-prefs change).
  const canCard = Boolean(config.cardRender);
  const viewStorageKey = `resource-view:${config.viewKey}`;
  const [view, setView] = useState<'card' | 'list'>('list');
  useEffect(() => {
    if (!canCard) return;
    const saved =
      typeof window !== 'undefined'
        ? window.localStorage.getItem(viewStorageKey)
        : null;
    setView(
      saved === 'card' || saved === 'list'
        ? saved
        : (config.defaultView ?? 'list'),
    );
  }, [canCard, viewStorageKey, config.defaultView]);
  const changeView = (v: 'card' | 'list') => {
    setView(v);
    if (typeof window !== 'undefined')
      window.localStorage.setItem(viewStorageKey, v);
  };
  const cardView = canCard && view === 'card';

  const sorting: SortingState = list.sort
    ? [{ id: list.sort.id, desc: list.sort.desc }]
    : [];
  const pagination: PaginationState = {
    pageIndex: list.page,
    pageSize: list.pageSize,
  };
  // N-way segments replace the binary status views when configured.
  const showStatusViews =
    config.enableStatusViews !== false && !config.segments;

  // Opt-in row drag-to-reorder: prepend a fixed left grip column and swap the
  // table body renderer (below). Existing lists (no rowReorder) are unaffected.
  const effectiveColumns = useMemo<ColumnDef<T>[]>(() => {
    if (!config.rowReorder) return config.columns;
    const grip: ColumnDef<T> = {
      id: '__drag',
      header: () => null,
      cell: ({ row }) => (
        <div className="flex justify-center">
          <RowDragGrip rowId={row.id} />
        </div>
      ),
      size: 44,
      enableSorting: false,
      enableResizing: false,
      enableHiding: false,
      meta: { reorderable: false },
    };
    return [grip, ...config.columns];
  }, [config.rowReorder, config.columns]);

  function handleRowDragEnd(event: DragEndEvent) {
    const { active, over } = event;
    if (!over || active.id === over.id || !config.rowReorder) return;
    const ids = list.data.map((r) => config.getRowId(r));
    const from = ids.indexOf(String(active.id));
    const to = ids.indexOf(String(over.id));
    if (from < 0 || to < 0) return;
    void config.rowReorder.onReorder(arrayMove(ids, from, to));
  }

  // Column order: saved prefs, else the config's declared order. Required for
  // both drag-reorder and the header "move" actions to have a baseline.
  const defaultColumnOrder = useMemo(
    () =>
      effectiveColumns
        .map((c) => c.id)
        .filter((id): id is string => Boolean(id)),
    [effectiveColumns],
  );
  // Columns that can't be reordered (e.g. select, actions) stay pinned at their
  // default slot regardless of drags.
  const fixedIds = useMemo(
    () =>
      new Set(
        effectiveColumns
          .filter((c) => c.meta?.reorderable === false)
          .map((c) => c.id as string),
      ),
    [effectiveColumns],
  );
  // Normalize: fixed columns always sit at their default slots; movable columns
  // follow the saved order (new columns appended). Self-heals any stale prefs
  // where a fixed column had drifted.
  const columnOrder = useMemo(() => {
    const raw = prefs.columnOrder.length
      ? prefs.columnOrder
      : defaultColumnOrder;
    const movableDefault = defaultColumnOrder.filter((id) => !fixedIds.has(id));
    const movableOrdered = [
      ...raw.filter((id) => !fixedIds.has(id) && movableDefault.includes(id)),
      ...movableDefault.filter((id) => !raw.includes(id)),
    ];
    let m = 0;
    return defaultColumnOrder.map((id) =>
      fixedIds.has(id) ? id : movableOrdered[m++],
    );
  }, [prefs.columnOrder, defaultColumnOrder, fixedIds]);

  // On a phone the first data column stays in view while the rest scrolls, so it starts narrow
  // enough for a whole date and time beside it. A width chosen on the phone wins.
  const columnSizing = useMemo(() => {
    if (!prefs.isPhone) return prefs.columnSizing;
    const shown = columnOrder
      .filter((id) => prefs.columnVisibility[id] !== false)
      .flatMap((id) => effectiveColumns.filter((c) => c.id === id).map((columnDef) => ({ id, columnDef })));
    const inView = shown[firstDataColumnIndex<T>(shown)];
    if (!inView) return prefs.columnSizing;
    const size = Math.min(inView.columnDef.size ?? PHONE_FIRST_COLUMN, PHONE_FIRST_COLUMN);
    return { [inView.id]: size, ...prefs.columnSizing };
  }, [prefs.isPhone, prefs.columnSizing, prefs.columnVisibility, columnOrder, effectiveColumns]);

  function handleColumnDragEnd(event: DragEndEvent) {
    const { active, over } = event;
    if (!over || active.id === over.id) return;

    // Reorder only the movable subset, then rebuild the full order with fixed
    // columns held at their default positions - so select/actions never drift.
    const movable = columnOrder.filter((id) => !fixedIds.has(id));
    const from = movable.indexOf(String(active.id));
    const to = movable.indexOf(String(over.id));
    if (from < 0 || to < 0) return;
    const reordered = arrayMove(movable, from, to);

    let m = 0;
    const next = defaultColumnOrder.map((id) =>
      fixedIds.has(id) ? id : reordered[m++],
    );
    prefs.setColumnOrder(next);
  }

  const table = useReactTable<T>({
    data: list.data,
    columns: effectiveColumns,
    getRowId: (row) => config.getRowId(row),
    pageCount: Math.max(1, Math.ceil(list.total / list.pageSize)),
    // The row "..." column starts pinned right, unless the config says no.
    ...(config.pinRowActions !== false && effectiveColumns.some((c) => c.id === 'actions')
      ? { initialState: { columnPinning: { right: ['actions'] } } }
      : {}),
    state: {
      pagination,
      sorting,
      rowSelection,
      columnOrder,
      columnVisibility: prefs.columnVisibility,
      columnSizing,
    },
    manualPagination: true,
    manualSorting: true,
    manualFiltering: true,
    columnResizeMode: 'onChange',
    enableRowSelection: true,
    onRowSelectionChange: setRowSelection,
    onColumnOrderChange: prefs.setColumnOrder,
    onColumnVisibilityChange: prefs.setColumnVisibility,
    onColumnSizingChange: prefs.setColumnSizing,
    onPaginationChange: (updater) => {
      const next =
        typeof updater === 'function' ? updater(pagination) : updater;
      if (next.pageIndex !== list.page) list.setPage(next.pageIndex);
      if (next.pageSize !== list.pageSize) list.setPageSize(next.pageSize);
    },
    onSortingChange: (updater) => {
      const next = typeof updater === 'function' ? updater(sorting) : updater;
      const first = next[0];
      const sort = first ? { id: first.id, desc: first.desc } : null;
      sortChosen.current = true;
      list.setSort(sort);
      prefs.setSort(sort);
    },
    meta: {
      resourceCtx: encodeListQuery(list.query),
      pageStartIndex: list.page * list.pageSize,
      reload: list.reload,
    },
    getCoreRowModel: getCoreRowModel(),
  });

  const selectedIds = useMemo(
    () => Object.keys(rowSelection).filter((id) => rowSelection[id]),
    [rowSelection],
  );
  const selectedRows = useMemo(
    () => list.data.filter((r) => selectedIds.includes(config.getRowId(r))),
    [list.data, selectedIds, config],
  );

  // `loadedQuery`, not the live `list.query`/`list.page` (AC-DLA-15/32 fix
  // round 1): while a refetch is in flight the rows still on screen (and
  // still clickable - AC-DLA-15 keeps the strip interactive) are from
  // `loadedQuery`'s page, not whatever page the user has already advanced
  // to. Indexing/encoding against the live query would silently mis-number
  // a row clicked during that window.
  const ctx = encodeListQuery(list.loadedQuery);
  // A row's position on the CURRENT page, O(1) (fix round 1, nit) - was
  // `list.data.indexOf(row)` on every call site (buildRowHref per row PER
  // COLUMN before the DataGrid-side fix above, and again in openRow), an
  // O(n) scan each time. Recomputed only when the page's rows actually
  // change.
  const rowIndexMap = useMemo(() => {
    const map = new Map<T, number>();
    list.data.forEach((row, i) => map.set(row, i));
    return map;
  }, [list.data]);
  // The row's href, carrying ctx + global index + from=<rowId> (AC-DLA-29/30):
  // `from` is what lets Back re-find and highlight this exact row later.
  // A config without a detail page returns '#'/'' - the DataGrid primitive's
  // own opt-out sentinel (AC-DLA-14) - so it passes through untouched.
  function buildRowHref(row: T, indexOnPage: number): string {
    const href = config.rowHref(row);
    if (!href || href === '#') return href;
    const globalIndex =
      list.loadedQuery.page * list.loadedQuery.pageSize + indexOnPage;
    return buildListNav(href, {
      ctx,
      i: globalIndex,
      from: config.getRowId(row),
    });
  }
  // `rowHref` (not `onRowClick`) for every navigable list (AC-DLA-29) - the
  // primitive renders a true `<a href>` in the primary cell and the row's
  // own click/keyboard handling delegates to it. `onRowSelect` (inline
  // master-detail) keeps the in-place open instead, so no `rowHref` at all.
  // `DataGrid` now calls this at most once per row (data-grid-table.tsx fix
  // round 1), so together with the O(1) index lookup this is once per row,
  // not once per cell.
  const rowHrefFn = config.onRowSelect
    ? undefined
    : (row: T) => buildRowHref(row, rowIndexMap.get(row) ?? 0);
  // Card view (and `onRowSelect`) still call this directly - it's the same
  // href/ctx contract, just pushed imperatively instead of via a real anchor.
  function openRow(row: T) {
    const indexOnPage = rowIndexMap.get(row) ?? 0;
    if (config.onRowSelect) {
      config.onRowSelect(row, indexOnPage, list.data);
      return;
    }
    const href = buildRowHref(row, indexOnPage);
    if (!href || href === '#') return;
    router.push(href);
  }

  const runtime = { reload: list.reload };
  const filterCount = countConditions(list.filter);

  const canExport = config.exportColumns.length > 0 && Boolean(config.exporter ?? config.exportFile);

  async function handleExport(columnIds: string[]) {
    const ids = selectedIds.length ? selectedIds : undefined;
    if (config.exportFile) {
      config.exportFile(list.serverQuery, columnIds, ids);
      setRowSelection({});
      return;
    }
    if (!config.exporter) return;
    const csv = await config.exporter(list.serverQuery, columnIds, ids);
    downloadCsv(`${config.exportFilename ?? 'export'}.csv`, csv);
    setRowSelection({});
  }

  const createButton =
    config.onCreate &&
    (!config.createPermission || can(config.createPermission)) ? (
      <Button variant={config.createVariant ?? 'primary'} size="sm" onClick={config.onCreate}>
        <Plus />
        {config.createLabel ?? 'Create'}
      </Button>
    ) : undefined;

  return (
    <>
      {!hideHeader && (
        <PageHeader
          title={config.pageTitle}
          description={config.pageDescription}
          actions={createButton}
        />
      )}
      <DataGrid
        table={table}
        recordCount={list.total}
        isLoading={list.isLoading}
        isPlaceholderData={list.isPlaceholderData}
        rowHref={rowHrefFn}
        // Only inline master-detail (config.onRowSelect) uses onRowClick -
        // every other list navigates through rowHref's real <a href> (AC-
        // DLA-29). Passing it unconditionally made the DataGrid primitive
        // treat an opt-out row (rowHref '#'/'') as clickable too (cursor-
        // pointer with a dead click, since openRow no-ops on '#'/'').
        onRowClick={config.onRowSelect ? openRow : undefined}
        onRowContextMenu={
          hasRowActions
            ? (row, event) =>
                setRowMenu((prev) => ({ row, x: event.clientX, y: event.clientY, n: (prev?.n ?? 0) + 1 }))
            : undefined
        }
        tableLayout={{
          columnsResizable: true,
          columnsMovable: true,
          columnsDraggable: true,
          columnsVisibility: true,
          columnsPinnable: true,
          headerBackground: true,
          rowBorder: true,
        }}
      >
        <Card>
          <CardHeader className="flex-wrap gap-3 py-4">
            <CardHeading>
              <div className="flex flex-wrap items-center gap-2.5">
                <ListSearchInput
                  className="w-64"
                  value={list.search}
                  onChange={list.setSearch}
                  placeholder={config.searchPlaceholder ?? 'Search…'}
                  ariaLabel={config.searchPlaceholder ?? 'Search'}
                  // T6 fix round 1 item 7 - also gate the settling spinner
                  // on the list's OWN in-flight fetch (sort/filter/page
                  // changes, not just search), same 250ms delay gate.
                  busy={list.isLoading}
                />

                {config.searchHints && config.searchHints.length > 0 && (
                  <HoverCard openDelay={100} closeDelay={50}>
                    <HoverCardTrigger asChild>
                      <Button
                        variant="ghost"
                        size="sm"
                        mode="icon"
                        className="size-8 text-muted-foreground"
                        aria-label="What can I search?"
                      >
                        <Info />
                      </Button>
                    </HoverCardTrigger>
                    <HoverCardContent align="start" className="w-64">
                      <p className="mb-1.5 text-xs font-semibold text-foreground">
                        You can search by
                      </p>
                      <ul className="flex flex-col gap-1">
                        {config.searchHints.map((hint) => (
                          <li
                            key={hint}
                            className="flex items-center gap-2 text-sm text-muted-foreground"
                          >
                            <span className="size-1 rounded-full bg-muted-foreground/60" />
                            {hint}
                          </li>
                        ))}
                      </ul>
                    </HoverCardContent>
                  </HoverCard>
                )}

                {config.segments && (
                  /* Dropdown, not a toggle row - segment sets grow (user
                   feedback: a long status list would stretch the toolbar). */
                  <SearchSelect
                    className="w-36"
                    ariaLabel="View segment"
                    options={config.segments.map((s) => ({
                      label: s.label,
                      value: s.id,
                    }))}
                    value={list.segment ?? null}
                    onChange={(v) => {
                      // Same invariant as status views: selection belongs to the
                      // segment it was made in.
                      setRowSelection({});
                      list.setSegment(v);
                    }}
                  />
                )}

                {showStatusViews && (
                  <ToggleGroup
                    type="single"
                    size="sm"
                    variant="outline"
                    value={list.statusView}
                    onValueChange={(v) => {
                      if (!v) return;
                      // Selection belongs to the view it was made in - carrying it
                      // across views silently exports/acts on rows the user can no
                      // longer see (review finding: cross-view export dropped rows).
                      setRowSelection({});
                      list.setStatusView(v as 'active' | 'trashed');
                    }}
                  >
                    {/* Selected segment is filled primary - the default bg-accent
                      "on" state was too subtle to read which view is active. */}
                    <ToggleGroupItem
                      value="active"
                      className="data-[state=on]:bg-primary data-[state=on]:text-primary-foreground data-[state=on]:border-primary"
                    >
                      {config.statusViewLabels?.active ?? 'Active'}
                    </ToggleGroupItem>
                    <ToggleGroupItem
                      value="trashed"
                      className="data-[state=on]:bg-primary data-[state=on]:text-primary-foreground data-[state=on]:border-primary"
                    >
                      {config.statusViewLabels?.trashed ?? 'Trashed'}
                    </ToggleGroupItem>
                  </ToggleGroup>
                )}

                {canCard && (
                  <ToggleGroup
                    type="single"
                    size="sm"
                    variant="outline"
                    value={view}
                    onValueChange={(v) => v && changeView(v as 'card' | 'list')}
                    aria-label="View mode"
                  >
                    <ToggleGroupItem
                      value="card"
                      aria-label="Card view"
                      className="data-[state=on]:bg-primary data-[state=on]:text-primary-foreground data-[state=on]:border-primary"
                    >
                      <LayoutGrid />
                    </ToggleGroupItem>
                    <ToggleGroupItem
                      value="list"
                      aria-label="List view"
                      className="data-[state=on]:bg-primary data-[state=on]:text-primary-foreground data-[state=on]:border-primary"
                    >
                      <List />
                    </ToggleGroupItem>
                  </ToggleGroup>
                )}
              </div>
            </CardHeading>

            <CardToolbar>
              {selectedRows.length > 0 ? (
                <div className="flex flex-wrap items-center justify-end gap-2">
                  <span className="text-sm text-muted-foreground">
                    {selectedRows.length} selected
                  </span>
                  <BulkActions
                    actions={config.actions}
                    rows={selectedRows}
                    runtime={runtime}
                    getEntityId={config.getEntityId}
                    onDeferredCommitted={config.onDeferredCommitted}
                  />
                  {canExport && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setExportOpen(true)}
                    >
                      <Upload /> Export
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => setRowSelection({})}
                    aria-label="Clear selection"
                  >
                    <X /> Clear
                  </Button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-end gap-2">
                  {config.filterFields.length > 0 && (
                    <Popover open={filterOpen} onOpenChange={setFilterOpen}>
                      <PopoverTrigger asChild>
                        <Button variant="outline" size="sm">
                          <Filter />
                          Filters
                          {filterCount > 0 && (
                            <Badge
                              variant="primary"
                              size="sm"
                              shape="circle"
                              appearance="default"
                            >
                              {filterCount}
                            </Badge>
                          )}
                        </Button>
                      </PopoverTrigger>
                      <PopoverContent align="end" className="w-auto p-3">
                        <FilterBuilder
                          fields={config.filterFields}
                          onApply={(g) => list.setFilter(g)}
                          onClose={() => setFilterOpen(false)}
                        />
                      </PopoverContent>
                    </Popover>
                  )}

                  {config.importer && can(config.importer.writePermission) && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        openImport({
                          entityType: config.importer!.entityType,
                          context: config.importer!.context,
                        })
                      }
                    >
                      <Download />
                      Import
                    </Button>
                  )}

                  {canExport && (
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => setExportOpen(true)}
                    >
                      <Upload />
                      Export
                    </Button>
                  )}

                  {!cardView && (
                    <DataGridColumnVisibility
                      table={table}
                      trigger={
                        <Button variant="outline" size="sm">
                          <Columns3 />
                          Columns
                        </Button>
                      }
                    />
                  )}

                  {/* Embedded lists (hideHeader) have no PageHeader actions
                    slot to move Create into, so it stays on the toolbar. */}
                  {hideHeader && createButton}
                </div>
              )}
            </CardToolbar>
          </CardHeader>

          {cardView ? (
            <div className="p-4">
              {list.isLoading ? (
                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {[0, 1, 2].map((i) => (
                    <div key={i} className="rounded-lg border p-5">
                      <Skeleton className="size-10 rounded-lg" />
                      <Skeleton className="mt-3 h-5 w-2/5" />
                      <Skeleton className="mt-2 h-4 w-full" />
                    </div>
                  ))}
                </div>
              ) : list.data.length === 0 ? (
                <div className="py-16 text-center text-sm text-muted-foreground">
                  No records
                </div>
              ) : (
                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {list.data.map((row) => {
                    const id = config.getRowId(row);
                    const selected = Boolean(rowSelection[id]);
                    return (
                      <div
                        key={id}
                        role="button"
                        tabIndex={0}
                        onClick={() => openRow(row)}
                        onKeyDown={(e) => e.key === 'Enter' && openRow(row)}
                        data-testid={`resource-card-${id}`}
                        className={cn(
                          'group relative flex flex-col rounded-lg border bg-card text-left transition-colors hover:border-primary/40 focus-visible:outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                          selected && 'border-primary ring-1 ring-primary',
                        )}
                      >
                        <div
                          className="absolute start-3 top-3 z-10"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <Checkbox
                            checked={selected}
                            onCheckedChange={(c) =>
                              setRowSelection((prev) => ({
                                ...prev,
                                [id]: Boolean(c),
                              }))
                            }
                            aria-label="Select card"
                          />
                        </div>
                        <div
                          className="absolute end-2 top-2 z-10"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <ActionMenu
                            actions={config.actions}
                            rows={[row]}
                            getEntityId={config.getEntityId}
                            runtime={runtime}
                            surface="row"
                            onDeferredCommitted={onDeferredCommitted}
                          />
                        </div>
                        <div className="p-5 pt-10">
                          {config.cardRender!(row)}
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          ) : (
            // The grid brings its own horizontal scroller (AC-DLA-13,
            // `DataGridTableBase`) - wrapping it in a Radix `ScrollArea` gives it
            // a `display: table` ancestor that shrink-fits, so the grid never
            // measures an overflow and the page cannot scroll sideways at all.
            <CardTable>
              {config.rowReorder ? (
                <DataGridTableDndRows
                  handleDragEnd={handleRowDragEnd}
                  dataIds={list.data.map((r) => config.getRowId(r))}
                />
              ) : (
                <DataGridTableDnd handleDragEnd={handleColumnDragEnd} />
              )}
            </CardTable>
          )}

          <CardFooter
            className={cn(
              'justify-center md:justify-between flex-col md:flex-row gap-3',
            )}
          >
            <DataGridPagination sizes={[10, 25, 50, 100]} />
          </CardFooter>
        </Card>

        <ExportDialog
          open={exportOpen}
          onOpenChange={setExportOpen}
          columns={config.exportColumns}
          selectedCount={selectedIds.length}
          format={config.exportFile ? 'Excel' : 'CSV'}
          onExport={handleExport}
        />
      </DataGrid>
      {rowMenu && (
        <ActionMenu
          key={rowMenu.n}
          defaultOpen
          actions={config.actions}
          rows={[rowMenu.row]}
          getEntityId={config.getEntityId}
          runtime={runtime}
          surface="row"
          onDeferredCommitted={onDeferredCommitted}
          align="start"
          trigger={
            <span
              aria-hidden
              className="pointer-events-none fixed size-0"
              style={{ left: rowMenu.x, top: rowMenu.y }}
            />
          }
        />
      )}
    </>
  );
}
