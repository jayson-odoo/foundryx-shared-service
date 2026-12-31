import type { ColumnDef, RowData } from '@tanstack/react-table';
import type { LucideIcon } from 'lucide-react';
import type {
  FilterFieldDef,
  FilterGroup,
  ListQuery,
  ListResult,
  SortState,
} from '@/types/resource';

// Row-surface context the shell threads to cell-rendered action menus.
declare module '@tanstack/react-table' {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface TableMeta<TData extends RowData> {
    /** Encoded list query for preserving record-nav on row navigation. */
    resourceCtx?: string;
    /** Global index of the first row on the current page. */
    pageStartIndex?: number;
    /** Refresh the list after a row action. */
    reload?: () => void;
  }
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  interface ColumnMeta<TData extends RowData, TValue> {
    /** When false, the column can't be drag-reordered (e.g. select, actions). */
    reorderable?: boolean;
    /** The column a phone keeps on the left, also when it cannot be moved. */
    primary?: boolean;
    /**
     * Foundryx UIUX switch only (FX-13): `'end'` right-aligns the column's
     * header and cells together (amounts). Ignored with the switch off and on
     * phone cards.
     */
    fxAlign?: 'start' | 'end';
  }
}

/** Runtime passed to an action's `run` - lets row actions preserve nav ctx + refresh. */
export interface ResourceActionRuntime {
  /** Encoded list query (row surface only) - for preserving record-nav on navigation. */
  ctx?: string;
  /** Global index of the row within the current query (row surface only). */
  index?: number;
  /**
   * The list href a FORM-surface action should navigate to after a delete/
   * trash success (AC-DLA-30 fix round 1, "post-delete navigation") - the
   * SAME href the record's own Back button computes: `config.backHref` with
   * the record's current `ctx`/`i`/`from` reattached, so leaving via a
   * delete restores the exact list state the user came from rather than a
   * bare default path. Form surface only (row/bulk actions already have
   * `ctx` and stay on the list).
   */
  backHref?: string;
  /** Refresh the list after a mutating action. */
  reload: () => void;
}

/** Fields every action shares, regardless of how it runs. */
interface ResourceActionCommon<T> {
  id: string;
  /**
   * Menu label. A function receives the target rows so the label can be derived
   * from state - e.g. a status_engine "advance" action reads the row's allowed
   * next transition and renders "Move to Triaged" instead of a static verb.
   */
  label: string | ((rows: T[]) => string);
  icon?: LucideIcon;
  tone?: 'default' | 'destructive';
  surfaces: { row?: boolean; bulk?: boolean; form?: boolean };
  /** Permission key required to see/run this action (UX gate; backend enforces). */
  permission?: string;
  /** Hide entirely for these rows (e.g. "Restore" only in trashed view). */
  isVisible?: (rows: T[]) => boolean;
  /** Show but disable (e.g. "Send invitation" only for INVITED users). */
  isDisabled?: (rows: T[]) => boolean;
  /**
   * Foundryx UIUX switch only (F3b): why the action is greyed for these rows,
   * shown as its tooltip in the selection bar ("2 are already sent").
   * Ignored with the switch off.
   */
  fxDisabledReason?: (rows: T[]) => string | undefined;
}

/**
 * One entry in an entity's action registry. The SAME action can surface in the
 * row `...` menu, the bulk toolbar, and the form `...` menu (plan 02 §3c).
 *
 * A discriminated union (fix round 1, T5, item 12) - `confirm`/`run` and
 * `deferred` cannot coexist on one action. Before this, `run` was required on
 * EVERY action, so a migrated `confirm:` -> `deferred:` action kept a `run:`
 * body the shell never calls (`ActionMenu`/`BulkActions` branch on
 * `action.deferred` and return before reaching `run`) - dead code that reads
 * as live. TypeScript now rejects supplying both.
 */
export type ResourceAction<T> =
  | (ResourceActionCommon<T> & {
      /**
       * When set, a confirm dialog gates the action - RESERVED for the
       * disclosed typed-confirmation carve-outs (module uninstall, tenant
       * purge, and Documents > Shares' BULK revoke - T5 fix round 2, S1;
       * D2/D13): every other destructive/reversible action uses `deferred`
       * instead (the grace-window engine, sprint-4/23 T5). See
       * `confirm-action-dialog.tsx` for the full disclosed list.
       */
      confirm?: {
        /** Static, or derived from the target rows (e.g. "Revoke 2 grants?"). */
        title: string | ((rows: T[]) => string);
        description?: string | ((rows: T[]) => string);
        confirmLabel?: string | ((rows: T[]) => string);
        /**
         * Typed confirmation (sprint-2/02 - module-uninstall UX): the confirm
         * button stays disabled until the user types `expected(rows)`
         * exactly. For irreversible actions (hard delete).
         */
        input?: {
          expected: (rows: T[]) => string;
          hint?: (rows: T[]) => string;
          /**
           * Foundryx UIUX switch only (playbook-uiux.md, gap-audit choice
           * "type the record name/number to delete"): what the fx confirm asks
           * to type, the record's own name or number. Falls back to
           * `expected`. Ignored with the switch off.
           */
          fxExpected?: (rows: T[]) => string;
        };
        /**
         * Foundryx UIUX switch only: the safe button's words, named for what
         * it keeps ("Keep tenant"). Default: "Keep" + the action label's
         * object. Ignored with the switch off.
         */
        fxKeepLabel?: string | ((rows: T[]) => string);
      };
      deferred?: undefined;
      run: (rows: T[], runtime: ResourceActionRuntime) => void | Promise<void>;
    })
  | (ResourceActionCommon<T> & {
      confirm?: undefined;
      /**
       * Deferred (grace-window) action (sprint-4/23 T5, D2/AC-DLA-43): no
       * confirm dialog - the action parks on the server for the tenant-
       * configured window (10s destructive / 5s reversible, read from
       * `tenant_settings` - never authored here, so no `window` field: fix
       * round 1 item 12 removed the field this type used to carry, which no
       * caller ever read) and applies when it lapses. `actionKey` is the
       * backend registry key (`<entity>.<verb>`,
       * `app/deferred_actions/registry.py`). `run` is NOT called by the
       * shell - the shell drives `useDeferredAction` itself, so a
       * `deferred` action has no `run`. `entityType` (the deferred-actions
       * registry's entity type, e.g. `"user"`) is co-located here rather
       * than threaded as a new prop through every
       * ActionMenu/BulkActions/ResourceForm call site (AC-DLA-43's shape
       * omits it - a deliberate, disclosed addition; see the T5 report).
       */
      deferred: {
        actionKey: string;
        entityType: string;
        /**
         * A static park payload the server's handler reads (fix round 1, T5,
         * item 15) - e.g. a toggle action's target state
         * (`{ active: !rows[0].isActive }`). A function of the rows being
         * acted on so a toggle's target can be derived from current state;
         * omit for an action that needs no payload.
         */
        payload?: (rows: T[]) => Record<string, unknown>;
        /**
         * Row surface only. Called before parking; return true when the caller
         * takes over (e.g. opens a choice dialog) and will call `park` itself
         * with the extra payload it collected, which merges over `payload`.
         * Return false to park straight away.
         */
        intercept?: (
          rows: T[],
          park: (extraPayload?: Record<string, unknown>) => Promise<void>,
        ) => boolean;
        /**
         * Foundryx UIUX switch only (FX-03): the record's name for a
         * one-record countdown, "Deleting Barcode scanner in 10 s". Without
         * it (or when it returns nothing) the countdown keeps "Deleting in
         * 10 s". Ignored with the switch off.
         */
        fxName?: (rows: T[]) => string | undefined;
      };
      run?: undefined;
    });

/**
 * Column kinds for the Foundryx UIUX header search and filter (F3a): text
 * search, date range, number or amount range, status ticks.
 */
export type FxColumnKind = 'text' | 'date' | 'number' | 'amount' | 'status';

/**
 * Foundryx UIUX switch only (playbook-uiux.md, build plan 1.3): the page-level
 * choices a list makes under the switch. Every field is optional and ignored
 * with the switch off. The foundation adds the fields once; page slices fill
 * them in their own config files.
 */
export interface FxListConfig<T> {
  /** The action that becomes the page's red action: an `actions` id, or
   *  `'create'` for the list's own Create button. */
  mainActionId?: string;
  /** The red action's full label on hover and focus, from the ticked rows
   *  (or none): "Send 3 reminders for RM 18,200.00". */
  fullLabel?: (rows: T[]) => string;
  /** The icon each Other Action shows, by action id (one icon per meaning):
   *  a meaning's name, or a drawn icon node. */
  iconFor?: Record<string, import('@/components/fx/icons').FxIconRef>;
  /** Action ids that always sit in the More menu. */
  moreActionIds?: string[];
  /** Column ids whose values Hold to Copy copies (F3b). */
  copyable?: string[];
  /** Column ids dropped from phone cards (F3b). */
  phoneHidden?: string[];
  /** Header search and filter kind per column id (F3a). A `'status'` column
   *  also takes the phone card's top line, with or without a filter field
   *  (FX-13). */
  columnKind?: Record<string, FxColumnKind>;
  /** Phone card lines (F3b): column ids per line, in order. */
  cardLines?: string[][];
  /** What the list holds, plural and lower case ("products"), for its
   *  empty, nothing-matches and couldn't-load words (F3b). Default: the
   *  page title in lower case, else "records". */
  noun?: string;
  /** A list rendered without its own header (`hideHeader`) hands its Create
   *  to the page header as the red action only when this is set (FX-17).
   *  A list with its own header always does. */
  createInPageHeader?: boolean;
  /** The smaller empty, nothing-matches and couldn't-load words, for a list
   *  inside a card or a record's tab (FX-17). `embeddedListConfig` sets it;
   *  every other list shows the full size. */
  compactStates?: boolean;
}

export interface ExportColumn {
  id: string;
  label: string;
}

/** The per-entity config that drives `ResourceList`. New entity = write one of these. */
export interface ResourceListConfig<T extends object> {
  /** Stable key for per-user column prefs (e.g. 'users.list'). */
  viewKey: string;
  /**
   * Overrides `PageHeader`'s auto-resolved (menu-derived) title. Omit for the
   * common case - the sidebar entry's own label already reads right.
   */
  pageTitle?: string;
  /** Optional meta line under the `PageHeader` breadcrumb trail. */
  pageDescription?: import('react').ReactNode;
  columns: ColumnDef<T>[];
  /**
   * Optional card renderer. When set, the list offers a card/list view toggle
   * (persisted per `viewKey`); this returns the card BODY - the shell wraps it
   * with the selection checkbox + row action menu chrome. The card grid reuses
   * the same data/search/filter/segment/pagination as the table.
   */
  cardRender?: (row: T) => import('react').ReactNode;
  /** Initial view when `cardRender` is set (default 'list'). */
  defaultView?: 'card' | 'list';
  getRowId: (row: T) => string;
  /**
   * Opt-in drag-to-reorder ROWS (order = the entity's manual priority). When set,
   * the table renders a left grip handle per row and persists the new id order via
   * `onReorder`. Row order should be the fetcher's default order (disable column
   * sorting so drag order is meaningful). Mutually exclusive with column-drag.
   */
  rowReorder?: { onReorder: (orderedIds: string[]) => void | Promise<void> };
  /** Start the row "..." column (id `actions`) pinned to the right edge, so
   *  row actions stay on screen when a wide grid scrolls inside its card. The
   *  header pin menu can still unpin it. Off by default. */
  pinRowActions?: boolean;
  /** Base form path for a row; the shell appends ctx + index for record-nav. */
  rowHref: (row: T) => string;
  /**
   * Inline master-detail: when set, a row click calls this instead of navigating
   * (rowHref is ignored). Receives the row, its index on the page, and the page
   * rows - used by `<MasterDetail>` to open a detail panel with record-nav.
   */
  onRowSelect?: (row: T, index: number, rows: T[]) => void;
  fetcher: (query: ListQuery) => Promise<ListResult<T>>;
  /**
   * Omit (rather than a no-op returning `''`) when the list has nothing to
   * export - the shell hides the Export button entirely when `exportColumns`
   * is empty (T7 fix round 1: a no-op exporter still rendered an Export
   * button that produced an empty file).
   */
  exporter?: (
    query: ListQuery,
    columns: string[],
    ids?: string[],
  ) => Promise<string>;
  filterFields: FilterFieldDef[];
  exportColumns: ExportColumn[];
  actions: ResourceAction<T>[];
  /**
   * Row id extractor for a bulk `deferred` action's park (fix round 1, T5,
   * item 15) - defaults to `getRowId`. Only needed when a bulk-surfaced
   * deferred action's registered `entityId` isn't the row's own id (e.g. a
   * parent-owned join row keyed off a composite id the row type doesn't
   * carry, like the ideation BR<->idea unlink).
   */
  getEntityId?: (row: T) => string;
  /**
   * Called once a grace-window (deferred) action commits, from any surface
   * (row button, right-click / long-press menu, card, bulk bar), with the ids it
   * acted on. A page whose list is built from data it holds refreshes here.
   */
  onDeferredCommitted?: (entityIds: string[]) => void;
  searchPlaceholder?: string;
  /**
   * Keep the list query (page, sort, filters, search) in the address bar so a
   * reload or a shared link reopens the same view. A list that owns its page
   * always does; this turns it on for an embedded one. The query rides the
   * same `ctx` parameter a restored list already reads.
   */
  urlState?: boolean;
  /**
   * `false` keeps the search text out of the address (the rest of the list state
   * stays): for a list people search by email or phone, whose address ends up in
   * server logs and shared links. Default: kept.
   */
  searchInAddress?: boolean;
  /**
   * Human labels for the fields the general search matches (e.g. ['Name',
   * 'Email']). Shown in a friendly "what can I search?" hint beside the box.
   */
  searchHints?: string[];
  defaultSort?: SortState;
  /** Show the Active | Trashed segmented control (default true). */
  enableStatusViews?: boolean;
  /**
   * Per-entity labels for the status-view toggle (default Active | Trashed).
   * The underlying StatusView semantics stay 'active' | 'trashed' - e.g.
   * tenants relabel 'trashed' as "Archived" (soft archive, plan 07 §4).
   */
  statusViewLabels?: { active: string; trashed: string };
  /**
   * N-way segmented control for entities with more views than Active|Trashed
   * (e.g. email log All|Pending|Sent|Failed|Cancelled). When set it REPLACES
   * the binary status views; the selected id rides ListQuery.segment. Row
   * selection clears on switch (same invariant as status views).
   */
  segments?: { id: string; label: string }[];
  /** Initial segment id (default = first entry). */
  defaultSegment?: string;
  /**
   * Round-3 fix: whether `segments` reflects its FINAL set (vs still
   * loading, e.g. a `segmentOptions()` catalog that always prepends an
   * `all` sentinel before the async segment list resolves). The shell's
   * "segment no longer exists -> fall back to the first segment" recovery
   * (below) can't tell "deleted" from "not loaded yet" from `segments`
   * alone - a mount with a `ctx`-restored segment id would get stomped back
   * to the default before the real list arrives. Omit (default `undefined`)
   * for a config whose `segments` is always the complete, static list (the
   * common case) - the fallback effect runs on every render as before.
   * Pass `false` while the real segments are still loading to defer the
   * fallback check until they've arrived.
   */
  segmentsReady?: boolean;
  /**
   * Read-only mirror of the current ad-hoc filter tree (plan 26, contacts
   * module "Save as segment" flow) - fires whenever the applied filter
   * changes. Purely additive side channel; existing consumers are unaffected.
   */
  onFilterChange?: (filter: FilterGroup | null) => void;
  /** Filename stem for CSV export (default 'export'). */
  exportFilename?: string;
  createLabel?: string;
  /** Toolbar Create button style: `outline` when the page already has its own
   * filled main button (an embedded list in a record tab). Default `primary`. */
  createVariant?: 'primary' | 'outline';
  onCreate?: () => void;
  /** Permission key required to show the create button (UX gate). */
  createPermission?: string;
  /**
   * Opt-in bulk import (plan sprint-3/09, F8). When set AND the user holds
   * `writePermission`, the toolbar renders an Import button → the import wizard.
   * `context` (optional) scopes an embedded-list import to a parent record (D17).
   */
  importer?: {
    entityType: string;
    writePermission: string;
    context?: Record<string, unknown>;
  };
  /** Foundryx UIUX switch choices for this list (ignored while off). */
  fx?: FxListConfig<T>;
}
