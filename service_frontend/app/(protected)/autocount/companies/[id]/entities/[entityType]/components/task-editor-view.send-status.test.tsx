import {
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type {
  AutocountCompanyDetail,
  AutocountEtlTask,
  AutocountRepush,
} from '@/types/autocount';
import { TooltipProvider } from '@/components/ui/tooltip';
import { toast } from '@/lib/toast';
import { SettingsProvider } from '@/providers/settings-provider';
import { TaskEditorView } from './task-editor-view';
import { stubAuthFetch } from './task-editor-view.test-helpers';

stubAuthFetch();

/**
 * SS-REPUSH-ALL - the one line about what still waits to be sent, on every tab,
 * and "Re-push finished" beside the button only when nothing waits.
 */

function render(ui: React.ReactElement) {
  return rtlRender(
    <SettingsProvider>
      <TooltipProvider>{ui}</TooltipProvider>
    </SettingsProvider>,
  );
}

vi.mock('@/lib/toast', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/hooks/use-can', () => ({
  useCan: () => ({ can: () => true, ready: true }),
}));

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({
    timeZone: 'UTC',
    formatDate: (v: string) => `FMT<${v}>`,
    formatDateTime: (v: string) => `FMT<${v}>`,
    formatTime: (v: string) => `FMT<${v}>`,
  }),
}));

const pushSpy = vi.fn();
vi.mock('next/navigation', () => ({
  usePathname: () => '/autocount/companies/c1/entities/customer',
  useSearchParams: () => new URLSearchParams(),
  useRouter: () => ({ push: pushSpy, replace: vi.fn(), prefetch: vi.fn() }),
}));

vi.mock('@/hooks/use-autocount-pull', () => ({
  usePreviewColumnsMap: () => ({
    columnsByKey: {},
    loadingKeys: {},
    errorsByKey: {},
    run: vi.fn(),
  }),
  useSetDeliveryMode: () => ({
    saving: false,
    error: null,
    fieldErrors: {},
    save: vi.fn(),
    clearError: vi.fn(),
  }),
}));

function configuredTask(
  over: Partial<AutocountEtlTask> = {},
): AutocountEtlTask {
  return {
    companyId: 'c1',
    entityType: 'customer',
    etlStatus: 'active',
    activatedAt: '2026-09-01T00:00:00Z',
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
      incrementalMinutes: 15,
      reconcileMode: 'dailyAt',
      reconcileHours: null,
      reconcileAt: '02:00',
    },
    resultColumns: ['AccNo', 'CompanyName'],
    lastPreviewAt: '2026-09-01T00:00:00Z',
    lastPreviewFailedCount: 0,
    lastRunAt: null,
    lastRunError: null,
    lastRunErrorCode: null,
    nextIncrementalAt: null,
    nextReconcileAt: null,
    deliveryMode: 'push',
    alertsEnabled: true,
    alertAfterFailedRuns: 2,
    alertStaleMultiple: 3,
    alertEmails: [],
    openIncident: null,
    ...over,
  };
}

function companyDetail(): AutocountCompanyDetail {
  return {
    company: {
      id: 'c1',
      connectionId: 'conn-sql-1',
      databaseName: 'AED_2024',
      companyName: 'AED Trading',
      name: 'AED Trading',
      isActive: true,
      sinkImpl: 'logging',
      sinkConnectionId: null,
      sorentoCompanyCode: null,
      createdAt: null,
      sourceKind: 'db',
      documentPrerequisites: [],
    },
    entities: [],
  };
}

const taskBox = vi.hoisted(() => ({ current: null as unknown }));
const etlSaveSpy = vi.hoisted(() => vi.fn().mockResolvedValue(true));

vi.mock('@/hooks/use-autocount-company', () => ({
  useAutocountCompany: () => ({
    detail: companyDetail(),
    isLoading: false,
    notFound: false,
    reload: vi.fn(),
  }),
}));

vi.mock('@/hooks/use-autocount-etl', () => ({
  useLineFetcher: () => ({ fetchLines: vi.fn().mockResolvedValue([]) }),
  useAutocountEtlTask: () => ({
    task: taskBox.current,
    isLoading: false,
    notFound: false,
    saveError: null,
    fieldErrors: {},
    isSaving: false,
    save: etlSaveSpy,
    apply: vi.fn(),
    reload: vi.fn(),
  }),
  useAutocountSqlConnections: () => ({
    connections: [
      {
        id: 'conn-sql-1',
        name: 'AutoCount DB',
        dialect: 'postgresql',
        database: 'AED_2024',
      },
    ],
    isLoading: false,
    error: null,
  }),
  useAutocountApiConnections: () => ({
    connections: [],
    isLoading: false,
    error: null,
  }),
  useAutocountSqlSchema: () => ({
    schema: null,
    isLoading: false,
    error: null,
    refresh: vi.fn(),
  }),
  useEtlTaskLifecycle: (
    _c: string,
    _e: string,
    onTask: (t: unknown) => void,
  ) => ({
    busy: null,
    error: null,
    activate: vi.fn(),
    pause: vi.fn(),
    resume: vi.fn(),
    runNow: async () => {
      onTask(taskBox.current);
      return { runId: 'run-1', jobId: 'job-1', status: 'done', task: taskBox.current };
    },
    clearError: vi.fn(),
  }),
  useEtlTaskPreview: () => ({
    state: { status: 'idle' },
    run: vi.fn(),
    reset: vi.fn(),
  }),
  useSqlPreview: () => ({
    state: { status: 'idle' },
    run: vi.fn(),
    reset: vi.fn(),
  }),
  useHttpPreview: () => ({
    state: { status: 'idle' },
    run: vi.fn(),
    fieldErrors: {},
    reset: vi.fn(),
  }),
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
    reload: vi.fn(),
    testFormula: vi.fn(),
    simulate: vi.fn(),
  }),
}));

vi.mock('@/components/platform/resource-list', () => ({
  ResourceList: () => <div data-testid="runs-list-stub" />,
}));

vi.mock('../../../../components/use-runs-list-config', () => ({
  useAutocountRunsListConfig: () => ({}),
}));

beforeEach(() => {
  etlSaveSpy.mockClear();
  pushSpy.mockClear();
  taskBox.current = configuredTask();
});

function repush(over: Partial<AutocountRepush> = {}): AutocountRepush {
  return {
    state: 'sending',
    startedAt: '2026-12-23T01:00:00Z',
    finishedAt: null,
    refused: 0,
    ...over,
  };
}

const RAN = { lastRunAt: '2026-12-23T02:00:00Z' };

describe('TaskEditorView send status', () => {
  it.each(['query', 'mapping', 'schedule', 'activate', 'runs'] as const)(
    'shows what waits on the %s tab',
    (tab) => {
      taskBox.current = configuredTask({
        ...RAN,
        waitingToSend: 165000,
        repush: repush(),
      });
      render(
        <TaskEditorView
          companyId="c1"
          entityType="customer"
          initialTab={tab}
        />,
      );
      expect(screen.getByTestId('task-send-status')).toHaveTextContent(
        'Re-push: 165,000 waiting to be sent',
      );
      expect(screen.queryByTestId('etl-repush-done')).toBeNull();
      expect(document.body.textContent).not.toMatch(/finished|all sent/i);
    },
  );

  it('is not an alert: a screen reader does not read out each new number', () => {
    taskBox.current = configuredTask({ ...RAN, waitingToSend: 3, repush: repush() });
    render(<TaskEditorView companyId="c1" entityType="customer" initialTab="query" />);
    expect(screen.getByRole('note')).toBe(screen.getByTestId('task-send-status'));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('leaves no empty box while something waits before the first run', () => {
    taskBox.current = configuredTask({ lastRunAt: null, waitingToSend: 3 });
    render(<TaskEditorView companyId="c1" entityType="customer" initialTab="query" />);
    expect(screen.queryByTestId('task-banners')).toBeNull();
  });

  it('gives the error of a re-push whose read failed', () => {
    taskBox.current = configuredTask({
      ...RAN,
      waitingToSend: 0,
      repush: repush({ state: 'reading' }),
      sendError: 'Fetch failed.',
    });
    render(<TaskEditorView companyId="c1" entityType="customer" initialTab="query" />);
    expect(screen.getByTestId('task-send-status')).toHaveTextContent(
      'Re-push: reading customers. Fetch failed.',
    );
  });

  it('adds the error of a run that sent none', () => {
    taskBox.current = configuredTask({
      ...RAN,
      waitingToSend: 3,
      repush: repush(),
      sendError: 'The CRM answered HTTP 503.',
    });
    render(
      <TaskEditorView
        companyId="c1"
        entityType="customer"
        initialTab="query"
      />,
    );
    expect(screen.getByTestId('task-send-status')).toHaveTextContent(
      'Re-push: 3 waiting to be sent. The CRM answered HTTP 503.',
    );
  });

  it('is gone when nothing waits, and the finished line links to the refused ones', async () => {
    taskBox.current = configuredTask({
      ...RAN,
      waitingToSend: 0,
      repush: repush({
        state: 'done',
        finishedAt: '2026-12-23T06:20:00Z',
        refused: 12,
      }),
    });
    render(
      <TaskEditorView
        companyId="c1"
        entityType="customer"
        initialTab="activate"
      />,
    );
    expect(screen.queryByTestId('task-send-status')).toBeNull();
    expect(screen.getByTestId('etl-repush-done')).toHaveTextContent(
      'Re-push finished FMT<2026-12-23T06:20:00Z>, all sent',
    );
    fireEvent.click(screen.getByRole('button', { name: '12 refused' }));
    expect(await screen.findByTestId('runs-list-stub')).toBeInTheDocument();
  });

  it('hides the finished line while a later change waits', () => {
    taskBox.current = configuredTask({
      ...RAN,
      waitingToSend: 1,
      repush: repush({ state: 'done', finishedAt: '2026-12-23T06:20:00Z' }),
    });
    render(
      <TaskEditorView
        companyId="c1"
        entityType="customer"
        initialTab="activate"
      />,
    );
    expect(screen.queryByTestId('etl-repush-done')).toBeNull();
    expect(screen.getByTestId('task-send-status')).toHaveTextContent(
      '1 waiting to be sent',
    );
  });

  it.each([
    [2000, 'Run done, 2,000 waiting to be sent.'],
    [0, 'Run finished.'],
  ])('Run now with %i waiting says "%s"', async (waitingToSend, words) => {
    taskBox.current = configuredTask({ ...RAN, waitingToSend });
    render(
      <TaskEditorView
        companyId="c1"
        entityType="customer"
        initialTab="query"
      />,
    );
    fireEvent.pointerDown(
      screen.getByRole('button', { name: 'Actions' }),
      new window.PointerEvent('pointerdown', { ctrlKey: false, button: 0 }),
    );
    fireEvent.click(await screen.findByText('Run now'));
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith(words));
  });
});

/** Owner banner rule W7: one row by default, longer text behind an expand control. */
describe('TaskEditorView banners take one row', () => {
  const INCIDENT = {
    openedAt: '2026-08-30T12:00:00Z',
    firstFailureAt: '2026-08-30T11:40:00Z',
    failedRuns: 14,
    lastError: 'AutoCount answered HTTP 502 on page 3.',
    reason: 'consecutive' as const,
  };

  /** jsdom has no layout: make every text wider than its box, or not. */
  function layout(cut: boolean) {
    vi.spyOn(HTMLElement.prototype, 'scrollWidth', 'get').mockReturnValue(cut ? 500 : 100);
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(100);
  }

  afterEach(() => vi.restoreAllMocks());

  function show() {
    taskBox.current = configuredTask({
      ...RAN, waitingToSend: 165000, repush: repush({ state: 'reading' }),
      sendError: 'The CRM answered HTTP 503.', openIncident: INCIDENT,
    });
    render(<TaskEditorView companyId="c1" entityType="customer" initialTab="query" />);
    return [screen.getByTestId('task-incident-banner'), screen.getByTestId('task-send-status')];
  }

  it('collapses each banner by itself and expands it to the full text', () => {
    layout(true);
    const [incident, sending] = show();
    for (const [el, other] of [[incident, sending], [sending, incident]]) {
      const more = within(el).getByRole('button', { name: 'Show more' });
      expect(more).toHaveAttribute('aria-expanded', 'false');
      expect(el.querySelector('.truncate')).not.toBeNull();
      fireEvent.click(more);
      expect(el.querySelector('.truncate')).toBeNull();
      expect(within(other).getByRole('button', { name: 'Show more' })).toBeInTheDocument();
      fireEvent.click(within(el).getByRole('button', { name: 'Show less' }));
      expect(el.querySelector('.truncate')).not.toBeNull();
    }
  });

  it('never cuts the number that waits', () => {
    layout(true);
    const [, sending] = show();
    const number = within(sending).getByText('165,000 waiting');
    expect(number.closest('.truncate')).toBeNull();
    expect(number).toHaveClass('shrink-0');
    // A cut part drops the spaces at its ends, so the kept part carries them.
    expect(number.textContent).toBe(' 165,000 waiting ');
    expect(sending).toHaveTextContent(
      'Re-push: reading customers, 165,000 waiting to be sent. The CRM answered HTTP 503.',
    );
  });

  it('has no control when the text fits', () => {
    layout(false);
    for (const el of show()) {
      expect(within(el).queryByRole('button', { name: /Show/ })).toBeNull();
    }
  });
});

it('the refused link can be tapped on a phone', () => {
  taskBox.current = configuredTask({
    ...RAN, waitingToSend: 0,
    repush: repush({ state: 'done', finishedAt: '2026-12-23T06:20:00Z', refused: 12 }),
  });
  render(<TaskEditorView companyId="c1" entityType="customer" initialTab="activate" />);
  expect(screen.getByRole('button', { name: '12 refused' }).className).toContain('min-h-11');
});
