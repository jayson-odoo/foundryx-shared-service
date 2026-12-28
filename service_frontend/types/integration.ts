/**
 * Integration framework types (plan 09) - the core "connections" primitives
 * every external-service integration plugs into. SMTP (email) is the first
 * provider; future providers (storage, LLM, ERP) reuse these shapes, whether
 * they ship in core or as App Store modules.
 */

/** Integration category - drives grouping/iconography, not behavior. */
export type IntegrationType =
  | 'email'
  | 'storage'
  | 'llm'
  | 'erp'
  | 'payment'
  | 'consumer'
  // Meetings module (S0): the calendar reader and the notetaker bot account.
  // Two categories, not one, because the one-active-per-type invariant must
  // let a tenant hold BOTH at once.
  | 'calendar'
  | 'meeting_bot'
  // Plan 33 (roadmap A6): the respond.io migration source connection. A
  // distinct type (D-A6-2, not reused `erp`/`consumer`) so a tenant can hold
  // it alongside every other connection type without tripping the
  // one-active-per-type index.
  | 'migration'
  // PLANNER-3D-PUBLIC-S1: the public planner's product catalogue (CRM C1).
  | 'catalogue'
  // DESIGNER-3D-FINISH: the designer image's registry sign-in (operator workspace only).
  | 'image_registry'
  // Our own Google app for Google Forms (platform workspace only).
  | 'google_forms'
  // The servers inside our network an AutoCount source may use (platform
  // workspace only).
  | 'autocount_servers';

/** Connection health - UNVERIFIED until a test passes, ERROR on failures. */
export type ConnectionStatus = 'ACTIVE' | 'UNVERIFIED' | 'ERROR';

/** One wizard form field, declared by the provider (drives the configure step). */
export interface ProviderField {
  /** Key in `config` (or `credentials` when `secret`). */
  key: string;
  label: string;
  type: 'text' | 'textarea' | 'number' | 'password' | 'select';
  required: boolean;
  /** Secret values go to encrypted `credentials` and are write-only. */
  secret?: boolean;
  placeholder?: string;
  /** Select options (type === 'select'). */
  options?: Array<{ value: string; label: string }>;
  defaultValue?: string;
  /**
   * What this field actually runs at RIGHT NOW when unset (feat/sink-
   * concurrency-ui) - the provider computes it per request (e.g. the
   * platform default), so read mode and the edit prefill can show the truth
   * instead of a blank required field. See `storedOrEffective`.
   */
  effectiveValue?: string;
  /** Collapsed under the wizard's "Advanced" section. */
  advanced?: boolean;
  /**
   * Registry-driven dependent default (plan 22, AC-22-04): when the named
   * sibling `select` field changes, this field is reset to `values[<choice>]`
   * PROVIDED it still holds a stock default (blank or one of `values`) - an
   * operator-typed value is never clobbered. First use: the SQL provider's
   * port following its dialect (1433 / 5432 / 3306). Emitted by the backend
   * provider's `fields()`; the form handles it generically.
   */
  defaultsFrom?: { field: string; values: Record<string, string> };
  /**
   * Show this field ONLY when the named sibling non-secret field currently
   * holds one of `values` (plan sprint-5/08, D11) - conditional credentials
   * (an `autocount` connection's AppId/user/password fields, hidden when its
   * `auth` select is "none"). Absent = always shown. Generic, mirrors
   * `NodeField.show_when` on the workflow engine. Hidden fields are dropped
   * from the required-field check AND from the submitted config/credentials
   * (`connection-schema.ts requiredFieldErrors`/`toConnectionInput`).
   */
  showWhen?: { field: string; values: string[] };
}

/** Catalog entry (GET /integrations/providers) - config schema drives the wizard. */
export interface IntegrationProvider {
  /** API identity, e.g. "smtp". */
  provider: string;
  type: IntegrationType;
  title: string;
  description: string;
  /** Lucide icon key (graceful fallback for unknowns). */
  icon: string | null;
  fields: ProviderField[];
  /** Label for the OPTIONAL targeted test, e.g. "Send test email". The default
   *  test is always a plain connection check (connect + authenticate). */
  testLabel: string;
  /** Present = the provider offers an optional targeted test (SMTP: send a
   *  real email to an address). Null = connection check only. */
  testTarget: { label: string; placeholder: string } | null;
  /** Addresses to paste into the vendor's own console; none when absent. */
  copyValues?: Array<{ label: string; value: string }>;
}

/** One change to a connection: who, when, and the changed fields by NAME. */
export interface ConnectionHistoryItem {
  id: string;
  at: string; // ISO
  who: string | null;
  action: 'connected' | 'changed' | 'set_active' | 'disconnected';
  /** Field labels; a value is never sent. */
  fields: string[];
}

/**
 * SS-STOCK-PAGE-PAUSE-CONFIG - the hint under AutoCount's "Pause between
 * pages (seconds)": the connection's heaviest task's last successful run.
 */
export interface PageRunFieldHint {
  kind: 'pageRun';
  pages: number;
  lastRunSeconds: number;
  /** The pause between pages that last run used. */
  lastPauseSeconds: number;
  /** A run is stopped after this long (the worker's time limit). */
  maxRunSeconds: number;
}

/**
 * AUTOCOUNT-LOAD-STRATEGY - a fixed line under a field, e.g. the office hours
 * a Sorento connection's work calendar gives.
 */
export interface TextFieldHint {
  kind: 'text';
  text: string;
}

export type FieldHint = PageRunFieldHint | TextFieldHint;

/** A tenant's configured connection - credentials are NEVER returned. */
export interface Connection {
  id: string;
  tenantId: string;
  provider: string;
  type: IntegrationType;
  name: string;
  /** Non-secret config only (host, port, fromEmail, …). */
  config: Record<string, string>;
  status: ConnectionStatus;
  /** Storage write-target flag - exactly one active storage connection per
   * tenant; new uploads land there, resolve-by-type serves it. */
  isActive: boolean;
  lastTestedAt: string | null; // ISO
  lastError: string | null;
  /** Outbox dispatcher throttle (plan 09 §5 - low-spec SMTP guard). */
  rateLimitPerMinute: number;
  /**
   * Read-only hints a provider computes for ONE connection, keyed by field
   * key (single-connection read only; absent on list rows).
   */
  fieldHints?: Record<string, FieldHint>;
  /** Keys of the secret fields that hold a value, never the value. Absent or
   * null = the server does not say. */
  savedSecrets?: string[] | null;
  createdAt: string; // ISO
  updatedAt: string; // ISO
}

/** Create/update payload - secrets travel separately, write-only. */
export interface ConnectionInput {
  provider: string;
  name: string;
  config: Record<string, string>;
  /** Encrypted at rest; on update an OMITTED key means "keep existing". */
  credentials: Record<string, string>;
  rateLimitPerMinute?: number;
}

/** Inline test outcome (wizard test step / card Test action). */
export interface TestConnectionResult {
  ok: boolean;
  message: string;
  checkedAt: string; // ISO
}

/** Display state for the integration card StatusBadge (derived, not stored). */
export type ConnectionBadge = 'NOT_CONNECTED' | 'CONNECTED' | 'UNVERIFIED' | 'ERROR';

export function connectionBadge(c: Connection | undefined): ConnectionBadge {
  if (!c) return 'NOT_CONNECTED';
  if (c.status === 'ACTIVE') return 'CONNECTED';
  return c.status;
}
