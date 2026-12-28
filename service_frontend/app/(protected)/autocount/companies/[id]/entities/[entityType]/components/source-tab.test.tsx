import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type {
  AutocountEtlSourceConfig,
  AutocountFormulaTestResult,
  AutocountMappingPreset,
  AutocountSqlConnection,
} from '@/types/autocount';
import type {
  SqlPreviewState,
  UseAutocountSqlSchemaResult,
  UseHttpPreviewResult,
  UseSqlPreviewResult,
} from '@/hooks/use-autocount-etl';
import type { AutocountApiConnection } from '@/types/autocount';
import { emptyCombine } from '@/lib/autocount-combine';
import { SourceTab, type LockedApiConnection, type LockedConnection } from './source-tab';

/**
 * Query tab - plan 22 S5 additions (AC-22-24): the line-query test leg,
 * gated on the LINE preview (never the header one) and hidden entirely for a
 * non-document entity (foolproof-UI: no dead controls). Sprint-5/02
 * (AC-02-19/20): the line key/product/warehouse pickers are GONE (they moved
 * to persisted line mapping rows) - the document block instead carries a
 * Filter formula field (builder-only, no free text) and "Use preset".
 */

function config(over: Partial<AutocountEtlSourceConfig> = {}): AutocountEtlSourceConfig {
  return {
    connectionId: 'conn-sql-1',
    query: 'SELECT DocKey, DocNo, Status FROM SO',
    lineQuery: 'SELECT DtlKey, ItemCode FROM SODtl WHERE DocKey = :doc_key',
    keyColumns: ['DocKey'],
    watermarkColumn: null,
    comparedColumns: [],
    fromDate: '2026-08-30',
    docDateColumn: null,
    filterFormula: null,
    incrementalMinutes: 15,
    reconcileMode: 'dailyAt',
    reconcileHours: null,
    reconcileAt: '02:00',
    ...over,
  };
}

function passThroughServer(formula: string, value: unknown): Promise<AutocountFormulaTestResult> {
  return Promise.resolve({ ok: true, output: value, error: null });
}

const CONNECTIONS: AutocountSqlConnection[] = [
  { id: 'conn-sql-1', name: 'AutoCount DB', dialect: 'mssql', database: 'AED_2024' },
];

function idlePreview(): UseSqlPreviewResult {
  return { state: { status: 'idle' }, run: vi.fn(), reset: vi.fn() };
}

function successPreview(columns: string[]): UseSqlPreviewResult {
  const state: SqlPreviewState = {
    status: 'success',
    preview: {
      columns: columns.map((name) => ({ name, type: 'string' })),
      rows: [],
      rowCount: 0,
      truncated: false,
      durationMs: 12,
    },
  };
  return { state, run: vi.fn(), reset: vi.fn() };
}

const EMPTY_SCHEMA: UseAutocountSqlSchemaResult = {
  schema: null,
  isLoading: false,
  error: null,
  refresh: vi.fn(),
};

function renderSourceTab(over: {
  entityType?: string;
  cfg?: AutocountEtlSourceConfig;
  preview?: UseSqlPreviewResult;
  linePreview?: UseSqlPreviewResult;
  onChange?: (patch: Partial<AutocountEtlSourceConfig>) => void;
  connections?: AutocountSqlConnection[];
  lockedConnection?: LockedConnection | null;
  presets?: AutocountMappingPreset[];
  onUsePreset?: (preset: AutocountMappingPreset) => void;
} = {}) {
  const onChange = over.onChange ?? vi.fn();
  const onUsePreset = over.onUsePreset ?? vi.fn();
  render(
    <SourceTab
      editing
      entityType={over.entityType ?? 'sales_order'}
      sourceKind="db"
      onSourceKindChange={vi.fn()}
      config={over.cfg ?? config()}
      onChange={onChange}
      connections={over.connections ?? CONNECTIONS}
      connectionsLoading={false}
      lockedConnection={over.lockedConnection ?? null}
      schema={EMPTY_SCHEMA}
      preview={over.preview ?? idlePreview()}
      linePreview={over.linePreview ?? idlePreview()}
      fieldErrors={{}}
      presets={over.presets}
      onUsePreset={onUsePreset}
      onServerTest={passThroughServer}
      apiConnections={[]}
      apiConnectionsLoading={false}
      lockedApiConnection={null}
      httpPreview={{ state: { status: 'idle' }, run: vi.fn(), fieldErrors: {}, reset: vi.fn() }}
      companyId="company-1"
      columnsProbe={{ columnsByKey: {}, loadingKeys: {}, errorsByKey: {}, run: vi.fn() }}
      onCombineFormulaTest={passThroughServer}
    />,
  );
  return { onChange, onUsePreset };
}

describe('SourceTab - document line/ref columns (plan 22 S5, AC-22-24)', () => {
  it('shows the line query editor + Test line query button for a document entity', () => {
    renderSourceTab();
    expect(screen.getByTestId('sql-line-editor')).toBeInTheDocument();
    expect(screen.getByTestId('sql-test-line-query')).toBeInTheDocument();
  });

  it('hides the whole document block for a non-document entity', () => {
    renderSourceTab({ entityType: 'customer' });
    expect(screen.queryByTestId('sql-line-editor')).not.toBeInTheDocument();
    expect(screen.queryByTestId('sql-test-line-query')).not.toBeInTheDocument();
  });

  it('runs the line preview with a bound (never real) sample doc key on Test line query', () => {
    const linePreview = idlePreview();
    renderSourceTab({ linePreview });
    fireEvent.click(screen.getByTestId('sql-test-line-query'));
    expect(linePreview.run).toHaveBeenCalledWith(
      'conn-sql-1',
      'SELECT DtlKey, ItemCode FROM SODtl WHERE DocKey = :doc_key',
      { bindDocKey: true, docKey: null },
    );
  });

  it('Test line query is disabled until a line query is present', () => {
    renderSourceTab({ cfg: config({ lineQuery: '' }) });
    expect(screen.getByTestId('sql-test-line-query')).toBeDisabled();
  });

  it('the document date column picker is fed by the HEADER preview, not the line one', () => {
    renderSourceTab({
      preview: successPreview(['DocKey', 'DocNo', 'Status', 'DocDate']),
      linePreview: idlePreview(),
    });
    const picker = screen.getByLabelText('Document date column');
    expect(picker).not.toBeDisabled();
    fireEvent.click(picker);
    expect(screen.getByRole('option', { name: 'DocDate' })).toBeInTheDocument();
  });

  it('a document watermark picker never offers "None" (a document REQUIRES one, S5)', () => {
    renderSourceTab({ preview: successPreview(['DocKey', 'DocNo', 'Status', 'LastModified']) });
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.queryByRole('option', { name: 'None' })).not.toBeInTheDocument();
  });

  it('a non-document watermark picker still offers "None"', () => {
    renderSourceTab({
      entityType: 'customer',
      cfg: config({ lineQuery: null, keyColumns: ['AccNo'] }),
      preview: successPreview(['AccNo', 'CompanyName', 'LastModified']),
    });
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.getByRole('option', { name: 'None' })).toBeInTheDocument();
  });

});

// sprint-5/02 (AC-02-19/20) - the line pickers are gone; a Filter formula
// field (builder-only) + "Use preset" take their place.
describe('SourceTab - Filter formula + presets (sprint-5/02)', () => {
  it('the three line pickers no longer exist', () => {
    renderSourceTab();
    expect(screen.queryByLabelText('Line key column')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Line product column')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Line warehouse column')).not.toBeInTheDocument();
  });

  it('shows "no filter" when unset, and the formula read-only once set', () => {
    renderSourceTab({ cfg: config({ filterFormula: null }) });
    expect(screen.getByText(/no filter/i)).toBeInTheDocument();

    renderSourceTab({ cfg: config({ filterFormula: 'startswith(upper(trim(DocNo)), "SPO-")' }) });
    expect(screen.getByText('startswith(upper(trim(DocNo)), "SPO-")')).toBeInTheDocument();
    // Never a free-text input for it (Q16 - builder-only).
    expect(screen.queryByRole('textbox', { name: /filter/i })).not.toBeInTheDocument();
  });

  it('opens the formula builder to edit the filter, never a bare text field', () => {
    renderSourceTab();
    fireEvent.click(screen.getByRole('button', { name: 'Build the filter formula' }));
    expect(screen.getByLabelText('Formula expression')).toBeInTheDocument();
  });

  it('applying a filter formula patches the config', () => {
    // `DocKey` is the fixture's only known variable (no preview run yet, so
    // the Variables panel offers only the saved key columns) - proves the
    // Apply wiring without needing a full preview run in this test.
    const { onChange } = renderSourceTab();
    fireEvent.click(screen.getByRole('button', { name: 'Build the filter formula' }));
    fireEvent.change(screen.getByLabelText('Formula expression'), {
      target: { value: 'startswith(upper(trim(DocKey)), "SPO-")' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(onChange).toHaveBeenCalledWith({ filterFormula: 'startswith(upper(trim(DocKey)), "SPO-")' });
  });

  it('offers "Use preset" only when presets exist, and inserts on pick', () => {
    const preset: AutocountMappingPreset = {
      entityType: 'sales_order',
      label: 'AutoCount SO',
      headerQuery: 'SELECT DocKey, DocNo FROM AED.dbo.SO_Header',
      lineQuery: 'SELECT DtlKey FROM AED.dbo.SO_Dtl WHERE DocKey = :doc_key',
      keyColumns: ['DocKey'],
      watermarkColumn: 'LastModified',
      docDateColumn: 'DocDate',
      fromDate: '2026-01-01',
      filterFormula: null,
    };
    const { onUsePreset } = renderSourceTab({ presets: [preset] });
    fireEvent.click(screen.getByRole('combobox', { name: 'Use preset' }));
    fireEvent.click(screen.getByRole('option', { name: 'AutoCount SO' }));
    expect(onUsePreset).toHaveBeenCalledWith(preset);
  });

  it('offers "Use preset" on the AutoCount user list, a master with a SQL preset', () => {
    const preset: AutocountMappingPreset = {
      entityType: 'external_user',
      label: 'AutoCount Users',
      headerQuery: 'SELECT u.UserID FROM BOOK_ONE.dbo.Users AS u',
      lineQuery: null,
      keyColumns: ['UserID'],
      watermarkColumn: null,
      docDateColumn: null,
      fromDate: null,
      filterFormula: null,
    };
    const { onUsePreset } = renderSourceTab({
      entityType: 'external_user',
      cfg: config({ query: '', lineQuery: null, keyColumns: [] }),
      presets: [preset],
    });
    fireEvent.click(screen.getByRole('combobox', { name: 'Use preset' }));
    fireEvent.click(screen.getByRole('option', { name: 'AutoCount Users' }));
    expect(onUsePreset).toHaveBeenCalledWith(preset);
  });

  it('gives the connection its own row on a phone, so the picker never covers it', () => {
    const lockedConnection = { id: 'conn-sql-1', label: 'AutoCount DB (AED_2024)' };
    const preset: AutocountMappingPreset = {
      entityType: 'external_user',
      label: 'AutoCount Users',
      headerQuery: 'SELECT u.UserID FROM AED_2024.dbo.Users AS u',
      lineQuery: null,
      keyColumns: ['UserID'],
      watermarkColumn: null,
      docDateColumn: null,
      fromDate: null,
      filterFormula: null,
    };
    renderSourceTab({ lockedConnection, presets: [preset] });
    const block = screen.getByTestId('locked-connection').parentElement;
    expect(block).toHaveClass('basis-full', 'sm:basis-56');
  });

  it('hides "Use preset" entirely when there is none (foolproof-UI)', () => {
    renderSourceTab({ presets: [] });
    expect(screen.queryByRole('combobox', { name: 'Use preset' })).not.toBeInTheDocument();
  });

  it('hides "Use preset" for a non-document entity even with presets passed', () => {
    renderSourceTab({
      entityType: 'customer',
      cfg: config({ lineQuery: null }),
      presets: [],
    });
    expect(screen.queryByRole('combobox', { name: 'Use preset' })).not.toBeInTheDocument();
  });
});

describe('SourceTab - DB company connection lock (plan sprint-5/01, AC-01-19)', () => {
  const LOCKED: LockedConnection = { id: 'conn-sql-1', label: 'AutoCount DB · AED_2024' };

  it('replaces the Connection picker with a read-only row on a DB company', () => {
    renderSourceTab({ entityType: 'customer', cfg: config({ lineQuery: null }), lockedConnection: LOCKED });
    expect(screen.getByTestId('locked-connection')).toHaveTextContent('AutoCount DB · AED_2024');
    expect(screen.queryByRole('combobox', { name: 'Connection' })).not.toBeInTheDocument();
  });

  it('an API company keeps the searchable Connection picker', () => {
    renderSourceTab({ entityType: 'customer', cfg: config({ lineQuery: null }) });
    expect(screen.getByRole('combobox', { name: 'Connection' })).toBeInTheDocument();
    expect(screen.queryByTestId('locked-connection')).not.toBeInTheDocument();
  });

  it('never patches connectionId on mount - the editor seeds it into the baseline (review fix)', () => {
    // A post-mount patch dirtied an untouched editor ("Discard changes?" on
    // Edit -> Cancel); the seed now lives in `TaskEditorView`'s baseline
    // (`task-editor-view.locked-connection.test.tsx`). Pin that the tab itself
    // stays silent even when the config disagrees with the lock.
    const onChange = vi.fn();
    renderSourceTab({
      entityType: 'customer',
      cfg: config({ lineQuery: null, connectionId: 'conn-other' }),
      lockedConnection: LOCKED,
      onChange,
    });
    expect(onChange).not.toHaveBeenCalled();
  });

  it('never shows the "No SQL database connection yet." warning on a DB company', () => {
    // Even with an empty connection list (still loading elsewhere / not visible):
    // the company connection IS the connection.
    renderSourceTab({
      entityType: 'customer',
      cfg: config({ lineQuery: null }),
      connections: [],
      lockedConnection: LOCKED,
    });
    expect(screen.queryByTestId('no-sql-connection')).not.toBeInTheDocument();
  });

  it('an API company with no SQL connection still gets the warning (regression pin)', () => {
    renderSourceTab({ entityType: 'customer', cfg: config({ lineQuery: null }), connections: [] });
    expect(screen.getByTestId('no-sql-connection')).toBeInTheDocument();
  });
});

// ═══════════════════════════════════════════════════════════════════════════
// SF3/SF4 (final reviewer pass) - the key-columns MultiSelect / watermark
// SearchSelect withhold each other's chosen column (BL-SS-087's foolproof
// half) by filtering the SHARED OPTIONS list. That's correct for a NORMAL
// save, but a LEGACY config saved before the guard existed can have the
// watermark column sitting INSIDE keyColumns - and today the exclusion
// filters that value out of BOTH pickers' options, which SILENTLY HIDES the
// already-selected value entirely (MultiSelect's pills + SearchSelect's
// trigger label both derive from `options`, not from `value` directly) -
// the operator can't even see what's wrong, let alone fix it by
// deselecting. Only UNSELECTED values should ever be excluded.
// ═══════════════════════════════════════════════════════════════════════════
describe('SourceTab - key/watermark exclusion keeps an already-selected offending column visible (SF3/SF4)', () => {
  function legacyCfg() {
    return config({
      keyColumns: ['DocKey', 'LastModified'],
      watermarkColumn: 'LastModified',
    });
  }

  it('SF3: the key-columns MultiSelect still shows a pill for a legacy watermark-inside-keyColumns value', () => {
    renderSourceTab({
      cfg: legacyCfg(),
      preview: successPreview(['DocKey', 'DocNo', 'Status', 'LastModified']),
    });
    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    expect(within(keyColumnsBox).getByText('LastModified')).toBeInTheDocument();
  });

  it('SF3: the watermark SearchSelect still shows its selected value, not the "None" placeholder, when that value is also (legacy) a key column', () => {
    renderSourceTab({
      cfg: legacyCfg(),
      preview: successPreview(['DocKey', 'DocNo', 'Status', 'LastModified']),
    });
    const watermarkPicker = screen.getByLabelText('Watermark column');
    expect(watermarkPicker).toHaveTextContent('LastModified');
  });

  it('SF4 (no test today, control): in the NORMAL (non-legacy) state the exclusion still works both ways - a chosen watermark is not offered as a key-column choice, and a chosen key column is not offered as a watermark choice', () => {
    renderSourceTab({
      cfg: config({ keyColumns: ['DocKey'], watermarkColumn: 'LastModified' }),
      preview: successPreview(['DocKey', 'DocNo', 'Status', 'LastModified']),
    });
    // Key-columns popover: LastModified (the watermark) must not be an
    // available option to add.
    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    fireEvent.click(within(keyColumnsBox).getByRole('combobox'));
    expect(screen.queryByRole('option', { name: 'LastModified' })).not.toBeInTheDocument();

    // Watermark popover: DocKey (the key column) must not be an available
    // option to pick as the watermark.
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.queryByRole('option', { name: 'DocKey' })).not.toBeInTheDocument();
  });
});

// ── open REST API source (sprint-5/08, S1 - AC-08-18/19/20) ──────────────────

function httpConfig(over: Partial<AutocountEtlSourceConfig> = {}): AutocountEtlSourceConfig {
  return config({
    lineQuery: null,
    keyColumns: [],
    connectionId: 'conn-api-sorento',
    path: '/itembypage',
    keyFields: ['ItemCode'],
    watermarkField: 'LastModified',
    comparedFields: [],
    ...over,
  });
}

function idleHttpPreview(): UseHttpPreviewResult {
  return { state: { status: 'idle' }, run: vi.fn(), fieldErrors: {}, reset: vi.fn() };
}

function successHttpPreview(): UseHttpPreviewResult {
  return {
    state: {
      status: 'success',
      preview: {
        envelope: 'paged',
        totalCount: 11826,
        columns: [
          { name: 'ItemCode', sample: 'SRT-01' },
          { name: 'LastModified', sample: '2026-08-01T00:00:00' },
        ],
        rows: [],
        durationMs: 220,
      },
    },
    run: vi.fn(),
    fieldErrors: {},
    reset: vi.fn(),
  };
}

const API_CONNECTIONS: AutocountApiConnection[] = [
  { id: 'conn-api-sorento', name: 'Sorento REST', baseUrl: 'https://autocount-wrapper.example.com/api/db1', auth: 'none' },
  { id: 'conn-api-vendor', name: 'AutoCount Vendor API', baseUrl: 'https://api.autocountcloud.com', auth: 'basic' },
];

function renderApiBranch(over: {
  entityType?: string;
  cfg?: AutocountEtlSourceConfig;
  httpPreview?: UseHttpPreviewResult;
  onChange?: (patch: Partial<AutocountEtlSourceConfig>) => void;
  onSourceKindChange?: (kind: 'db' | 'api') => void;
  apiConnections?: AutocountApiConnection[];
  lockedApiConnection?: LockedApiConnection | null;
  fieldErrors?: Record<string, string>;
} = {}) {
  const onChange = over.onChange ?? vi.fn();
  const onSourceKindChange = over.onSourceKindChange ?? vi.fn();
  render(
    <SourceTab
      editing
      entityType={over.entityType ?? 'product'}
      sourceKind="api"
      onSourceKindChange={onSourceKindChange}
      config={over.cfg ?? httpConfig()}
      onChange={onChange}
      connections={[]}
      connectionsLoading={false}
      lockedConnection={null}
      schema={EMPTY_SCHEMA}
      preview={idlePreview()}
      linePreview={idlePreview()}
      fieldErrors={over.fieldErrors ?? {}}
      onServerTest={passThroughServer}
      apiConnections={over.apiConnections ?? API_CONNECTIONS}
      apiConnectionsLoading={false}
      lockedApiConnection={over.lockedApiConnection ?? null}
      httpPreview={over.httpPreview ?? idleHttpPreview()}
      companyId="company-1"
      columnsProbe={{ columnsByKey: {}, loadingKeys: {}, errorsByKey: {}, run: vi.fn() }}
      onCombineFormulaTest={passThroughServer}
    />,
  );
  return { onChange, onSourceKindChange };
}

describe('SourceTab - Source toggle (sprint-5/08 D13, AC-08-19)', () => {
  it('renders API | Database segments', () => {
    renderApiBranch();
    expect(screen.getByRole('radio', { name: 'API' })).toHaveAttribute('data-state', 'on');
    expect(screen.getByRole('radio', { name: 'Database' })).toHaveAttribute('data-state', 'off');
  });

  it('toggling to Database calls onSourceKindChange', () => {
    const { onSourceKindChange } = renderApiBranch();
    fireEvent.click(screen.getByRole('radio', { name: 'Database' }));
    expect(onSourceKindChange).toHaveBeenCalledWith('db');
  });

  // fix/autocount-add-http-only-entity-on-db-company - `stock_balance` has no
  // `sql_db` variant (AC-10-39/D4): Database is never a working choice for
  // it, on ANY company kind, so the toggle drops that segment entirely
  // (foolproof-UI), the same carve-out the no-auth-company case already has.
  it('an HTTP-only entity (stock_balance) hides the Database segment entirely, even on a db company', () => {
    renderApiBranch({ entityType: 'stock_balance' });
    expect(screen.getByRole('radio', { name: 'API' })).toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: 'Database' })).not.toBeInTheDocument();
  });
});

describe('SourceTab - API branch, free picker (AC-08-19)', () => {
  it('lists every autocount connection, badged by auth (an API-capable entity sees both auths)', () => {
    renderApiBranch({ entityType: 'customer', cfg: httpConfig({ connectionId: null }) });
    fireEvent.click(screen.getByRole('combobox', { name: 'Connection' }));
    expect(screen.getByRole('option', { name: 'Sorento REST (No auth)' })).toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'AutoCount Vendor API (Basic auth)' })).toBeInTheDocument();
  });

  it('picking a connection resets the preview and calls onChange', () => {
    const httpPreview = idleHttpPreview();
    const { onChange } = renderApiBranch({ cfg: httpConfig({ connectionId: null }), httpPreview });
    fireEvent.click(screen.getByRole('combobox', { name: 'Connection' }));
    fireEvent.click(screen.getByRole('option', { name: 'Sorento REST (No auth)' }));
    expect(onChange).toHaveBeenCalledWith({ connectionId: 'conn-api-sorento' });
    expect(httpPreview.reset).toHaveBeenCalled();
  });
});

describe('SourceTab - API branch, locked connection (AC-08-19)', () => {
  it('shows a read-only locked row with the auth badge, no picker', () => {
    renderApiBranch({
      lockedApiConnection: { id: 'conn-api-sorento', label: 'Sorento REST', auth: 'none' },
    });
    expect(screen.getByTestId('locked-api-connection')).toHaveTextContent('Sorento REST');
    expect(screen.getByTestId('locked-api-connection')).toHaveTextContent('No auth');
    expect(screen.queryByRole('combobox', { name: 'Connection' })).not.toBeInTheDocument();
  });
});

describe('SourceTab - API branch, path + Test + preview (AC-08-14/19)', () => {
  it('the path input is editable and preset-filled', () => {
    renderApiBranch();
    expect(screen.getByLabelText('Endpoint path')).toHaveValue('/itembypage');
  });

  it('Test is disabled until connectionId + path are set', () => {
    renderApiBranch({ cfg: httpConfig({ connectionId: null }) });
    expect(screen.getByTestId('http-test-path')).toBeDisabled();
  });

  it('Test runs the http preview with connectionId/path/distinctOf AND the owning company/entity (B3, sprint-5/08 review round 1 - AC-08-14 stamps result_columns/lastPreviewAt only when both are sent)', () => {
    const httpPreview = idleHttpPreview();
    renderApiBranch({
      httpPreview, cfg: httpConfig({ distinctOf: ['BaseUOM'] }), entityType: 'product',
    });
    fireEvent.click(screen.getByTestId('http-test-path'));
    expect(httpPreview.run).toHaveBeenCalledWith('conn-api-sorento', '/itembypage', ['BaseUOM'], {
      companyId: 'company-1',
      entityType: 'product',
    });
  });

  it('shows the envelope badge (D14 - a run walks every page)', () => {
    renderApiBranch({ httpPreview: successHttpPreview() });
    expect(screen.getByTestId('http-preview-badge')).toHaveTextContent(
      'Paged · 11,826 total · 12 pages of 1000 - a run walks every page',
    );
  });

  it('reuses SqlPreviewGrid for the results (AC-08-19 - never a parallel grid)', () => {
    renderApiBranch({ httpPreview: successHttpPreview() });
    const grid = screen.getByTestId('sql-preview-success');
    expect(grid).toBeInTheDocument();
    expect(within(grid).getByText('ItemCode')).toBeInTheDocument();
  });

  it('shows the "derived from distinct values of" chips when distinctOf is set', () => {
    renderApiBranch({ cfg: httpConfig({ distinctOf: ['BaseUOM', 'SalesUOM'] }) });
    expect(screen.getByText('BaseUOM')).toBeInTheDocument();
    expect(screen.getByText('SalesUOM')).toBeInTheDocument();
  });

  it('surfaces a 422 on the path field inline', () => {
    renderApiBranch({ fieldErrors: { path: "'/bogus' was not found." } });
    expect(screen.getByText("'/bogus' was not found.")).toBeInTheDocument();
  });

  it('feeds the key/watermark/compared pickers from the preview columns', () => {
    renderApiBranch({ httpPreview: successHttpPreview() });
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.getByRole('option', { name: 'LastModified' })).toBeInTheDocument();
  });
});

describe('SourceTab - API branch, no connection (AC-08-20)', () => {
  it('warns and links to Settings -> Integrations when there is nothing to pick', () => {
    renderApiBranch({ apiConnections: [] });
    expect(screen.getByTestId('no-api-connection')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Settings -> Integrations' })).toHaveAttribute(
      'href',
      '/settings/integrations/new',
    );
  });
});

describe('SourceTab - API branch, basic-auth connection (D13 - no endpoint to configure)', () => {
  it('a GRN/supplier/customer entity on a basic-auth connection shows the read-only message, no path/Test/pickers', () => {
    renderApiBranch({
      entityType: 'customer',
      cfg: httpConfig({ connectionId: 'conn-api-vendor' }),
    });
    expect(screen.getByTestId('basic-auth-source')).toBeInTheDocument();
    expect(screen.queryByLabelText('Endpoint path')).not.toBeInTheDocument();
    expect(screen.queryByTestId('http-test-path')).not.toBeInTheDocument();
  });

  it('a non-capable entity never offers a basic-auth connection in the free picker (foolproof-UI)', () => {
    renderApiBranch({ entityType: 'product', cfg: httpConfig({ connectionId: null }) });
    fireEvent.click(screen.getByRole('combobox', { name: 'Connection' }));
    expect(screen.queryByRole('option', { name: 'AutoCount Vendor API (Basic auth)' })).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'Sorento REST (No auth)' })).toBeInTheDocument();
  });
});

// sprint-5/10 (AC-10-01, D23) - a lookup alias may never be offered as a key
// or watermark field (a miss leaves it absent), but IS offered as a compared
// field (Mapping's own separate picker reads the SAME `httpPreviewColumns`/
// `resultColumns` untouched, so it carries the alias by construction - not
// re-tested here).
describe('SourceTab - a lookup alias is excluded from key/watermark, offered in compared (AC-10-01)', () => {
  function previewWithAlias(): UseHttpPreviewResult {
    return {
      state: {
        status: 'success',
        preview: {
          envelope: 'paged',
          totalCount: 11826,
          columns: [
            { name: 'ItemCode', sample: 'SRT-01' },
            { name: 'LastModified', sample: '2026-08-01T00:00:00' },
            { name: 'BaseUOMPrice', sample: '63.00' },
          ],
          rows: [],
          durationMs: 220,
          lookups: [{ alias: 'uom', matched: 48, missed: 2 }],
        },
      },
      run: vi.fn(),
      fieldErrors: {},
      reset: vi.fn(),
    };
  }

  function cfgWithLookup() {
    return httpConfig({
      lookups: [
        {
          path: '/itemuombypage',
          as: 'uom',
          on: [{ local: 'ItemCode', remote: 'ItemCode' }],
          fields: [{ remote: 'Price', as: 'BaseUOMPrice' }],
        },
      ],
    });
  }

  it('the key-columns picker never offers the alias', () => {
    renderApiBranch({ cfg: cfgWithLookup(), httpPreview: previewWithAlias() });
    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    fireEvent.click(within(keyColumnsBox).getByRole('combobox'));
    expect(screen.queryByRole('option', { name: 'BaseUOMPrice' })).not.toBeInTheDocument();
  });

  it('the watermark picker never offers the alias', () => {
    renderApiBranch({ cfg: cfgWithLookup(), httpPreview: previewWithAlias() });
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.queryByRole('option', { name: 'BaseUOMPrice' })).not.toBeInTheDocument();
  });

  it('the compared-fields picker DOES offer the alias', () => {
    renderApiBranch({ cfg: cfgWithLookup(), httpPreview: previewWithAlias() });
    const comparedLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Compared columns'),
    );
    const comparedBox = comparedLabel.parentElement as HTMLElement;
    fireEvent.click(within(comparedBox).getByRole('combobox'));
    expect(screen.getByRole('option', { name: 'BaseUOMPrice' })).toBeInTheDocument();
  });
});

// sprint-5/10 S5b-FE (AC-10-82) - the Source tab's own Test button proves the
// combine step: it sends `combine` in the request when the task carries one,
// and the Combine editor renders the response's SERVER funnel, not a
// client-side simulation.
describe('SourceTab - Test sends the combine step + feeds the server funnel (AC-10-82)', () => {
  function successHttpPreviewWithFunnel(): UseHttpPreviewResult {
    return {
      state: {
        status: 'success',
        preview: {
          envelope: 'list',
          columns: [
            { name: 'item_code', sample: 'SRT-01' },
            { name: 'qty', sample: 5 },
          ],
          rows: [{ item_code: 'SRT-01', qty: 5 }],
          durationMs: 40,
          rowsIn: 6,
          excludedCount: 1,
          groups: 2,
          droppedByRule: { zero: 1 },
          rowsOut: 1,
          roundedCount: 0,
        },
      },
      run: vi.fn(),
      fieldErrors: {},
      reset: vi.fn(),
    };
  }

  it('Test sends the combine block when the task carries one', () => {
    const httpPreview = idleHttpPreview();
    const combine = { ...emptyCombine(), groupBy: ['item_code'] };
    renderApiBranch({ httpPreview, cfg: httpConfig({ combine }) });
    fireEvent.click(screen.getByTestId('http-test-path'));
    expect(httpPreview.run).toHaveBeenCalledWith('conn-api-sorento', '/itembypage', undefined, {
      companyId: 'company-1',
      entityType: 'product',
      lookups: undefined,
      combine,
    });
  });

  it('Test omits combine (undefined) for a task with none configured', () => {
    const httpPreview = idleHttpPreview();
    renderApiBranch({ httpPreview, cfg: httpConfig({ combine: null }) });
    fireEvent.click(screen.getByTestId('http-test-path'));
    expect(httpPreview.run).toHaveBeenCalledWith(
      'conn-api-sorento',
      '/itembypage',
      undefined,
      expect.objectContaining({ combine: null }),
    );
  });

  it('feeds the Combine editor the SERVER funnel once a combine-inclusive Test lands, alongside the combined rows in the existing preview grid', () => {
    renderApiBranch({
      cfg: httpConfig({ combine: { ...emptyCombine(), groupBy: ['item_code'] } }),
      httpPreview: successHttpPreviewWithFunnel(),
    });
    const funnel = screen.getByTestId('combine-funnel');
    expect(funnel).toHaveTextContent('6 in');
    expect(funnel).toHaveTextContent('1 excluded');
    expect(funnel).toHaveTextContent('2 groups');
    expect(funnel).toHaveTextContent('zero: 1 dropped');
    expect(funnel).toHaveTextContent('1 out');
    // The SAME response's combined rows land in the reused preview grid.
    const grid = screen.getByTestId('sql-preview-success');
    expect(within(grid).getByText('item_code')).toBeInTheDocument();
  });

  // B1 (blocker, review round 1, AC-10-82/AC-10-40/41) - a brand-new
  // entity's FIRST Test never gets a `task` echo (no `ac_entity_config` row
  // exists yet), and a preset-seeded stock task sends `combine` on that
  // very first Test - so the old fallback-to-`preview.columns` read the
  // COMBINED, post-group shape (`qty`) straight into the watermark/compared/
  // Lookups/Combine pickers. This pair regresses if the pre-combine
  // preference (`preview.preCombineColumns`) is ever removed.
  // Two separate `it`s (one popover interaction each) - Radix's Popover
  // leaves a transitional aria-hidden state on a same-test second open that
  // has nothing to do with the app code under test.
  function combinedNoTaskEchoPreview(): UseHttpPreviewResult {
    return {
      state: {
        status: 'success',
        preview: {
          envelope: 'list',
          columns: [
            { name: 'item_code', sample: 'SRT-01' },
            { name: 'qty', sample: 5 },
          ],
          rows: [{ item_code: 'SRT-01', qty: 5 }],
          durationMs: 40,
          rowsIn: 6,
          excludedCount: 1,
          groups: 2,
          droppedByRule: { zero: 1 },
          rowsOut: 1,
          roundedCount: 0,
          preCombineColumns: ['ItemCode', 'BalQty', 'UOM', 'ItemBaseUOM'],
          // NO `task` - the entity has no config row yet.
        },
      },
      run: vi.fn(),
      fieldErrors: {},
      reset: vi.fn(),
    };
  }

  it('the watermark picker offers only PRE-combine names, never a measure alias like "qty" (combined preview, no task echo)', () => {
    renderApiBranch({
      cfg: httpConfig({
        keyFields: [],
        watermarkField: null,
        combine: { ...emptyCombine(), groupBy: ['item_code'] },
      }),
      httpPreview: combinedNoTaskEchoPreview(),
    });

    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.getByRole('option', { name: 'ItemCode' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'qty' })).not.toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'item_code' })).not.toBeInTheDocument();
  });

  it('the compared-fields picker offers only PRE-combine names, never a measure alias like "qty" (combined preview, no task echo)', () => {
    renderApiBranch({
      cfg: httpConfig({
        keyFields: [],
        watermarkField: null,
        combine: { ...emptyCombine(), groupBy: ['item_code'] },
      }),
      httpPreview: combinedNoTaskEchoPreview(),
    });

    const comparedLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Compared columns'),
    );
    const comparedBox = comparedLabel.parentElement as HTMLElement;
    fireEvent.click(within(comparedBox).getByRole('combobox'));
    expect(screen.getByRole('option', { name: 'BalQty' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'qty' })).not.toBeInTheDocument();
  });

  // S2 (review round 1) - an unsaved lookup's alias must not vanish from the
  // compared/Combine pickers just because the echoed `task` (when there is
  // one) reflects only the SAVED lookups.
  function draftLookupPreview(): UseHttpPreviewResult {
    return {
      state: {
        status: 'success',
        preview: {
          envelope: 'list',
          columns: [
            { name: 'ItemCode', sample: 'SRT-01' },
            { name: 'LastModified', sample: '2026-08-01T00:00:00' },
          ],
          rows: [],
          durationMs: 40,
          // NO `task` - a draft this session has not yet been saved.
        },
      },
      run: vi.fn(),
      fieldErrors: {},
      reset: vi.fn(),
    };
  }

  function cfgWithDraftLookup() {
    return httpConfig({
      lookups: [
        {
          path: '/itemuombypage',
          as: 'uom',
          on: [{ local: 'ItemCode', remote: 'ItemCode' }],
          fields: [{ remote: 'Price', as: 'BaseUOMPrice' }],
        },
      ],
    });
  }

  it('an unsaved (draft) lookup`s alias is offered in the compared picker even though the response carries no task echo', () => {
    renderApiBranch({ cfg: cfgWithDraftLookup(), httpPreview: draftLookupPreview() });

    const comparedLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Compared columns'),
    );
    const comparedBox = comparedLabel.parentElement as HTMLElement;
    fireEvent.click(within(comparedBox).getByRole('combobox'));
    expect(screen.getByRole('option', { name: 'BaseUOMPrice' })).toBeInTheDocument();
  });

  it('an unsaved (draft) lookup`s alias is never offered in the key-columns picker, even with no task echo', () => {
    renderApiBranch({ cfg: cfgWithDraftLookup(), httpPreview: draftLookupPreview() });

    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    fireEvent.click(within(keyColumnsBox).getByRole('combobox'));
    expect(screen.queryByRole('option', { name: 'BaseUOMPrice' })).not.toBeInTheDocument();
  });

  it('no funnel renders for a plain (no-combine) Test', () => {
    // S4b (review round 1) - the ORIGINAL version of this test used
    // `httpConfig()`'s default (`combine` absent entirely), so the Combine
    // editor itself renders collapsed ("No combine step configured.") and
    // never even reaches the funnel-rendering branch - a vacuous pass. A
    // combine-CARRYING config (the switch is on) with a funnel-less success
    // preview (`rowsIn` absent, as a Test run BEFORE this combine was added
    // would be) is the real "no funnel yet" case.
    renderApiBranch({
      cfg: httpConfig({ combine: { ...emptyCombine(), groupBy: ['item_code'] } }),
      httpPreview: successHttpPreview(),
    });
    expect(screen.queryByTestId('combine-funnel')).not.toBeInTheDocument();
  });
});

// sprint-5/10 (AC-10-80) - a combine step's `groupBy` becomes the task's key
// fields, derived, never separately typed: the Key fields picker turns into
// read-only chips the moment one is set, and reverts the moment it is not.
describe('SourceTab - combine groupBy locks the Key fields picker to read-only chips (AC-10-80)', () => {
  function keyColumnsBox(): HTMLElement {
    const label = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    return label.parentElement as HTMLElement;
  }

  it('renders chips of groupBy, no picker, when combine.groupBy is set', () => {
    renderApiBranch({
      cfg: httpConfig({
        keyFields: [],
        combine: { ...emptyCombine(), groupBy: ['item_code', 'location_code'] },
      }),
    });
    const box = keyColumnsBox();
    expect(within(box).queryByRole('combobox')).not.toBeInTheDocument();
    expect(within(box).getByText('item_code')).toBeInTheDocument();
    expect(within(box).getByText('location_code')).toBeInTheDocument();
  });

  it('the picker returns once combine is unset', () => {
    renderApiBranch({ cfg: httpConfig({ keyFields: ['ItemCode'], combine: null }) });
    expect(within(keyColumnsBox()).getByRole('combobox')).toBeInTheDocument();
  });

  it('the picker also returns for a combine with no groupBy yet (mid-edit, not yet locked)', () => {
    renderApiBranch({ cfg: httpConfig({ keyFields: ['ItemCode'], combine: emptyCombine() }) });
    expect(within(keyColumnsBox()).getByRole('combobox')).toBeInTheDocument();
  });
});

// S6 browser round defect D1 - on an ALREADY-SAVED combine task the saved
// `comparedFields` (which may legitimately hold a combine measure alias,
// AC-10-80) must not leak into the key/watermark pickers' own options
// through a shared saved-picks pool.
describe('SourceTab - a saved combine task never leaks a measure alias into the watermark/key pickers (S6 defect D1)', () => {
  function combinedSavedTaskPreview(): UseHttpPreviewResult {
    return {
      state: {
        status: 'success',
        preview: {
          envelope: 'list',
          columns: [
            { name: 'item_code', sample: 'SRT-01' },
            { name: 'location_code', sample: 'WH1' },
            { name: 'qty', sample: 5 },
          ],
          rows: [{ item_code: 'SRT-01', location_code: 'WH1', qty: 5 }],
          durationMs: 40,
          rowsIn: 6,
          excludedCount: 1,
          groups: 2,
          droppedByRule: { zero: 1 },
          rowsOut: 1,
          roundedCount: 0,
          preCombineColumns: ['ItemCode', 'Location', 'BalQty', 'UOM', 'ItemBaseUOM'],
        },
      },
      run: vi.fn(),
      fieldErrors: {},
      reset: vi.fn(),
    };
  }

  function savedCombineConfig(over: Partial<AutocountEtlSourceConfig> = {}) {
    return httpConfig({
      keyFields: [],
      watermarkField: null,
      comparedFields: ['qty'],
      combine: {
        ...emptyCombine(),
        groupBy: ['item_code', 'location_code'],
        measures: [{ source: 'base_qty', op: 'sum', alias: 'qty' }],
      },
      ...over,
    });
  }

  it('the watermark picker never offers the saved combine measure alias', () => {
    renderApiBranch({ cfg: savedCombineConfig(), httpPreview: combinedSavedTaskPreview() });
    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.queryByRole('option', { name: 'qty' })).not.toBeInTheDocument();
    expect(screen.getByRole('option', { name: 'ItemCode' })).toBeInTheDocument();
  });

  it('the compared picker still shows the saved measure alias as its own selected pill', () => {
    renderApiBranch({ cfg: savedCombineConfig(), httpPreview: combinedSavedTaskPreview() });
    const comparedLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Compared columns'),
    );
    const comparedBox = comparedLabel.parentElement as HTMLElement;
    expect(within(comparedBox).getByText('qty')).toBeInTheDocument();
  });

  it('the key picker (not locked - combine.groupBy empty mid-edit) never offers the saved measure alias', () => {
    renderApiBranch({
      cfg: savedCombineConfig({
        combine: {
          ...emptyCombine(),
          groupBy: [],
          measures: [{ source: 'base_qty', op: 'sum', alias: 'qty' }],
        },
      }),
      httpPreview: combinedSavedTaskPreview(),
    });
    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    fireEvent.click(within(keyColumnsBox).getByRole('combobox'));
    expect(screen.queryByRole('option', { name: 'qty' })).not.toBeInTheDocument();
  });

  it('a saved compared pick that is NOT a measure alias and NOT a preview/preCombine column stays scoped to the compared picker only (per-picker scoping, independent of the measureAliases filter)', () => {
    renderApiBranch({
      cfg: savedCombineConfig({
        keyFields: [],
        watermarkField: null,
        comparedFields: ['StaleCol'],
        combine: {
          ...emptyCombine(),
          groupBy: [],
          measures: [{ source: 'base_qty', op: 'sum', alias: 'qty' }],
        },
      }),
      httpPreview: combinedSavedTaskPreview(),
    });

    fireEvent.click(screen.getByLabelText('Watermark column'));
    expect(screen.queryByRole('option', { name: 'StaleCol' })).not.toBeInTheDocument();

    const keyColumnsLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Key columns'),
    );
    const keyColumnsBox = keyColumnsLabel.parentElement as HTMLElement;
    fireEvent.click(within(keyColumnsBox).getByRole('combobox', { hidden: true }));
    expect(screen.queryByRole('option', { name: 'StaleCol' })).not.toBeInTheDocument();

    const comparedLabel = screen.getByText(
      (_, el) => el?.tagName === 'LABEL' && (el.textContent ?? '').startsWith('Compared columns'),
    );
    const comparedBox = comparedLabel.parentElement as HTMLElement;
    expect(within(comparedBox).getByText('StaleCol')).toBeInTheDocument();
  });
});
