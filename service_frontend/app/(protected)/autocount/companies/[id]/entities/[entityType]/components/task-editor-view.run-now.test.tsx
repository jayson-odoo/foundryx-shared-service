import { useEffect, type ReactNode } from 'react';
import { act, fireEvent, render as rtlRender, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { SettingsProvider } from '@/providers/settings-provider';
import type { AutocountEtlTask } from '@/types/autocount';
import { TaskEditorView } from './task-editor-view';
import { stubAuthFetch } from './task-editor-view.test-helpers';

stubAuthFetch();

/** Container/Toolbar read layout settings - provide the real provider. */
function render(ui: React.ReactElement) {
  return rtlRender(<SettingsProvider>{ui}</SettingsProvider>);
}

/**
 * F878 - "Run now" always answers. With a real worker the run is not written yet when the call
 * comes back: the page says "Run started." and reads the Runs tab again when the run shows and ends.
 */

const toastSuccess = vi.hoisted(() => vi.fn());
vi.mock('@/lib/toast', () => ({ toast: { success: toastSuccess, error: vi.fn(), fxDone: vi.fn() } }));
vi.mock('@/hooks/use-fx', () => ({ useFx: () => false }));
vi.mock('@/hooks/use-datetime', () => ({ useDatetime: () => ({ formatDateTime: String }) }));
const listEtlRuns = vi.hoisted(() => vi.fn());
vi.mock('@/services/autocount-service', () => ({ autocountService: { listEtlRuns } }));
const runNow = vi.hoisted(() => vi.fn());
const runsMounted = vi.hoisted(() => vi.fn());
vi.mock('@/components/platform/resource-list', () => ({
  ResourceList: () => {
    useEffect(() => runsMounted(), []);
    return null;
  },
}));

const canMock = vi.fn((): boolean => true);
vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({ can: canMock, ready: true }),
}));

interface FormConfig {
  tabs: { id: string; render: (ctx: { editing: boolean }) => ReactNode }[];
  actions: { id: string; run: (rows: unknown[], runtime: unknown) => Promise<void> }[];
}
vi.mock('@/components/platform/resource-form', () => ({
  ResourceForm: ({ config }: { config: FormConfig }) => (
    <div>
      <button onClick={() => void config.actions.find((a) => a.id === 'run-now')?.run([], {})}>Menu run now</button>
      {config.tabs.filter((t) => t.id === tabShown.current).map((t) => (
        <div key={t.id}>{t.render({ editing: false })}</div>
      ))}
    </div>
  ),
}));
const tabShown = vi.hoisted(() => ({ current: 'runs' }));

function task(over: Partial<AutocountEtlTask> = {}): AutocountEtlTask {
  return {
    companyId: 'c1',
    entityType: 'customer',
    etlStatus: 'active',
    activatedAt: null,
    sourceConfig: {
      connectionId: 'conn-sql-1',
      query: 'SELECT * FROM dbo.Debtor',
      lineQuery: null,
      keyColumns: ['AccNo'],
      watermarkColumn: null,
      comparedColumns: [],
      fromDate: null,
      docDateColumn: null,
      filterFormula: null,
      incrementalMinutes: 5,
      reconcileMode: 'dailyAt',
      reconcileHours: null,
      reconcileAt: '02:00',
    },
    resultColumns: ['AccNo'],
    lastPreviewAt: '2026-01-01T00:00:00Z',
    lastPreviewFailedCount: null,
    lastRunAt: null,
    lastRunError: null,
    lastRunErrorCode: null,
    nextIncrementalAt: null,
    nextReconcileAt: null,
    ...over,
  };
}

const detail = vi.hoisted(() => ({
  company: {
    id: 'c1', connectionId: 'conn-sql-1', databaseName: 'BOOK', companyName: 'Example', name: 'Example', isActive: true,
    sinkImpl: 'logging', sinkConnectionId: null, sorentoCompanyCode: null, createdAt: null, sourceKind: 'db',
    documentPrerequisites: [],
  },
  entities: [],
}));
vi.mock('@/hooks/use-autocount-company', () => ({
  useAutocountCompany: () => ({ detail, isLoading: false, notFound: false, reload: vi.fn() }),
}));

// A `vi.hoisted` mutable box - so a test can override the task the mocked
// hook returns (e.g. an unsaved-query task, to exercise the Schedule/Mapping
// tabs' `disabled: !querySaved` gate) before rendering.
const taskBox = vi.hoisted(() => ({ current: null as unknown }));

vi.mock('@/hooks/use-autocount-etl', () => ({
  useLineFetcher: () => ({ fetchLines: vi.fn().mockResolvedValue([]) }),
  useAutocountEtlTask: () => ({
    task: taskBox.current,
    isLoading: false,
    notFound: false,
    saveError: null,
    fieldErrors: {},
    isSaving: false,
    save: vi.fn(),
    apply: vi.fn(),
    reload: vi.fn(),
  }),
  useAutocountSqlConnections: () => ({ connections: [], isLoading: false, error: null }),
  useAutocountApiConnections: () => ({ connections: [], isLoading: false, error: null }),
  useAutocountSqlSchema: () => ({ schema: null, isLoading: false, error: null, refresh: vi.fn() }),
  useEtlTaskLifecycle: () => ({
    busy: null,
    error: null,
    activate: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
    runNow,
    clearError: vi.fn(),
  }),
  useEtlTaskPreview: () => ({ state: { status: 'idle' }, run: vi.fn(), reset: vi.fn() }),
  useSqlPreview: () => ({ state: { status: 'idle' }, run: vi.fn(), reset: vi.fn() }),
  useHttpPreview: () => ({ state: { status: 'idle' }, run: vi.fn(), fieldErrors: {}, reset: vi.fn() }),
}));

vi.mock('@/hooks/use-autocount-mapping', () => ({
  useAutocountMappingPresets: () => ({ presets: [], isLoading: false }),
  useAutocountMapping: () => ({
    view: null,
    isLoading: false,
    notFound: false,
    saveError: null,
    isSaving: false,
    save: vi.fn(),
    testFormula: vi.fn(),
    simulate: vi.fn(),
  }),
}));

vi.mock('../../../../components/use-runs-list-config', () => ({
  useAutocountRunsListConfig: () => ({}),
}));

const started = (over: object) => ({ runId: '', jobId: 'job-1', status: 'pending', task: task(), ...over });
const history = (finishedAt: string | null) => ({ data: [{ jobId: 'job-1', finishedAt }], total: 1 });
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers();
  canMock.mockReturnValue(true);
  taskBox.current = task();
  tabShown.current = 'runs';
  listEtlRuns.mockResolvedValue({ data: [], total: 0 });
});
afterEach(() => vi.useRealTimers());

describe('Run now', () => {
  it('says "Run started." and shows the run and its end by itself (a real worker)', async () => {
    runNow.mockResolvedValue(started({}));
    render(<TaskEditorView companyId="c1" entityType="customer" />);
    expect(runsMounted).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByText('Menu run now'));
    await wait(0);
    expect(toastSuccess.mock.calls).toEqual([['Run started.']]);
    expect(runsMounted).toHaveBeenCalledTimes(2);

    listEtlRuns.mockResolvedValue(history(null));
    await wait(2_000);
    expect(runsMounted).toHaveBeenCalledTimes(3);
    listEtlRuns.mockResolvedValue(history('2026-01-31T04:00:00Z'));
    await wait(2_000);
    expect(runsMounted).toHaveBeenCalledTimes(4);
    expect(toastSuccess).toHaveBeenCalledTimes(1);
  });

  it('answers the button on Review & Activate the same way', async () => {
    tabShown.current = 'activate';
    runNow.mockResolvedValue(started({}));
    render(<TaskEditorView companyId="c1" entityType="customer" />);
    fireEvent.click(screen.getByTestId('etl-run-now'));
    await wait(0);
    expect(toastSuccess.mock.calls).toEqual([['Run started.']]);
  });

  it('does not say "finished" of a run a fast worker has only begun', async () => {
    runNow.mockResolvedValue(started({ runId: 'run-1', status: 'running' }));
    render(<TaskEditorView companyId="c1" entityType="customer" />);
    fireEvent.click(screen.getByText('Menu run now'));
    await wait(0);
    expect(toastSuccess.mock.calls).toEqual([['Run started.']]);
  });

  it('says "Run finished." when the run is over at once', async () => {
    runNow.mockResolvedValue(started({ runId: 'run-1', status: 'done' }));
    render(<TaskEditorView companyId="c1" entityType="customer" />);
    fireEvent.click(screen.getByText('Menu run now'));
    await wait(5_000);
    expect(toastSuccess.mock.calls).toEqual([['Run finished.']]);
    expect(listEtlRuns).not.toHaveBeenCalled();
  });

  it('says nothing more when the run was refused (the reason stands on the page)', async () => {
    runNow.mockResolvedValue(null);
    render(<TaskEditorView companyId="c1" entityType="customer" />);
    fireEvent.click(screen.getByText('Menu run now'));
    await wait(0);
    expect(toastSuccess).not.toHaveBeenCalled();
    expect(runsMounted).toHaveBeenCalledTimes(1);
  });
});
