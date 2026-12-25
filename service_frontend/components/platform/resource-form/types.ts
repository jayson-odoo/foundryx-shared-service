import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';
import type { ListQuery } from '@/types/resource';
import type { ResourceAction } from '@/components/platform/resource-list/types';
import type { FxIconRef } from '@/components/fx/icons';

/**
 * Foundryx UIUX switch only (playbook-uiux.md, build plan 1.3): the page-level
 * choices a record page makes under the switch. Every field is optional and
 * ignored with the switch off.
 */
export interface FxFormConfig<T> {
  /** The action that becomes the page's red action: an `actions` id, or
   *  `'save'` for the form's own Save/Create button. */
  mainActionId?: string;
  /** The red action's full label on hover and focus, from the record. */
  fullLabel?: (rows: T[]) => string;
  /** The icon each Other Action shows, by action id (one icon per meaning):
   *  a meaning's name, or a drawn icon node. */
  iconFor?: Record<string, FxIconRef>;
  /** Action ids that always sit in the More menu. */
  moreActionIds?: string[];
  /** Field ids whose values Hold to Copy copies (F3b). */
  copyable?: string[];
  /** The record's name for "Discard changes to <name>?". Default: the
   *  title when it is plain text. */
  discardName?: string;
}

export interface FormTab {
  id: string;
  label: string;
  icon?: LucideIcon;
  /** Render tab content; `editing` flips fields read ↔ editable (global edit). */
  render: (ctx: { editing: boolean; setActiveTab?: (id: string) => void }) => ReactNode;
  /**
   * Shown but not selectable - a tab whose surface is not yet available on
   * this record (e.g. a task's Schedule before its query exists). Keeps the
   * full structure visible without offering a dead-end (foolproof-UI).
   */
  disabled?: boolean;
}

export interface BreadcrumbStep {
  label: string;
  href?: string;
}

/** Record-nav wiring (the form re-runs the carried list query at index±1). */
export interface RecordNavConfig {
  fetchAt: (query: ListQuery, index: number) => Promise<{ recordId: string | null; total: number }>;
  /** Build the neighbour's form href from id + (encoded) ctx + index. */
  buildHref: (recordId: string, ctx: string, index: number) => string;
}

/**
 * A page-specific call to action (D12): renders as ONE plain primary button in
 * the record-actions slot where Edit sits. While it is set the shell moves Edit
 * into the "..." menu as its first item. `href` renders it as an external link
 * (new tab) instead of a button; `reason` is the muted line under the row when
 * the CTA is disabled.
 */
export interface FormPrimaryAction {
  id: string;
  label: string;
  icon?: LucideIcon;
  disabled?: boolean;
  reason?: ReactNode;
  onRun?: () => void | Promise<void>;
  href?: string;
}

/** Structured actions note: plain text plus one external link (e.g. the issue). */
export interface FormActionsNote {
  text: string;
  href?: string;
  linkLabel?: string;
}

export interface ResourceFormConfig<T> {
  breadcrumb: BreadcrumbStep[];
  /** Where the breadcrumb "back" + Back button return to (the list). */
  backHref: string;
  backLabel?: string;
  title: string;
  /**
   * Override for the "Save <noun>"/"Create <noun>" primary-button noun
   * (AC-DLA-35 fix round 1). Without it, `ResourceForm` derives the noun from
   * the SIDEBAR ancestor for the current route - correct for a page whose
   * URL sits directly under its own list entry, but a form embedded on a
   * FOREIGN parent's route (the AutoCount task editor lives under a company
   * detail page, the mapping editor under a connection's own route) resolved
   * to that ancestor's noun instead ("Save company"). Set this when the
   * form's route isn't its own list's route.
   */
  entityNoun?: string;
  /** Sub-identifier under the title. Accepts a node so it can carry a link
   * (e.g. a clickable trace id) - a bare string is still valid (string ⊂ node). */
  subtitle?: ReactNode;
  /** Identity avatar node (e.g. initials). */
  avatar?: ReactNode;
  tabs: FormTab[];
  /** Full-width notice between the record card and the tabs (e.g. an open
   * incident); receives `setActiveTab` so its action can jump to a tab. */
  banner?: (ctx: { setActiveTab: (id: string) => void }) => ReactNode;
  /** Tab to open on mount (defaults to the first tab). */
  initialTabId?: string;
  /** Below 640px an inactive tab that has an icon shows the icon only (label
   *  kept for screen readers and as the title), so a four-tab strip fits at
   *  375px without scrolling a tab out of view. Off by default. */
  compactTabs?: boolean;
  /** Form-surface actions for the "…" menu. */
  actions: ResourceAction<T>[];
  /** The record, wrapped for action runtime ([] when creating). */
  actionRows: T[];
  /**
   * A `deferred` form action's park/current/cancel entity id (T5 fix round
   * 2, S2) - defaults to `row.id`, which a record with no `id` field (e.g.
   * `StoreModule`, keyed by `name`) doesn't have.
   */
  getEntityId?: (row: T) => string;
  /**
   * Refresh the loaded record after a mutating form-surface action (e.g. a
   * Test that flips status). Without it, `runtime.reload` is a no-op on the
   * form (plan 06 - the connection Health card went stale otherwise).
   */
  onReload?: () => void;

  /** Page CTA taking Edit's slot (Edit moves into the "..." menu). Omit for the
   * plain Edit primary. */
  primaryAction?: FormPrimaryAction;
  /** Where Edit sits when a `primaryAction` exists (plan 19, AC-19-18): `'menu'`
   * (default) = first item of the "..." menu; `'beside-primary'` = an outline
   * button immediately left of the primary, not in the menu. */
  editPlacement?: 'menu' | 'beside-primary';
  /** Muted line under the record-actions row; wins over `primaryAction.reason`. */
  actionsNote?: ReactNode | FormActionsNote;

  /** Whether the Edit toggle is offered (false for create/new). */
  editable: boolean;
  /** Permission key required to show the Edit toggle (UX gate; backend enforces). */
  editPermission?: string;
  /** Start in edit mode (create page, or ?edit=1). */
  initialEditing?: boolean;
  /** RHF dirty flag - gates the unsaved-changes guard. */
  isDirty: boolean;
  /** Commit edits. Return false to stay in edit mode (validation failed). */
  onSave: (ctx?: { setActiveTab: (id: string) => void }) => Promise<boolean> | boolean;
  /**
   * Withhold the Save/Create button while a REQUIRED pick is still missing
   * (foolproof-UI: a create form whose only input is a picker must not offer a
   * Create that is guaranteed to fail). Distinct from `isDirty`, which gates
   * the unsaved-changes guard, not the button.
   */
  saveDisabled?: boolean;
  /** Revert edits (RHF reset). */
  onCancel: () => void;

  recordNav?: RecordNavConfig;

  /**
   * Embedded (form-in-form) mode - when true the form renders WITHOUT the
   * breadcrumb and uses `onBack` + `inlineNav` instead of URL navigation, so it
   * can live inside a parent form's tab (MasterDetail). Same chrome otherwise
   * (title, icon tabs, record-nav, FormRow fields).
   */
  embedded?: boolean;
  /** Back button as an in-place action (vs the URL Link) - used when embedded. */
  onBack?: () => void;
  /** In-memory record-nav (vs the URL RecordNav) - used when embedded. */
  inlineNav?: {
    index: number;
    total: number;
    onPrev: () => void;
    onNext: () => void;
  };
  /** Foundryx UIUX switch choices for this record page (ignored while off). */
  fx?: FxFormConfig<T>;
}
