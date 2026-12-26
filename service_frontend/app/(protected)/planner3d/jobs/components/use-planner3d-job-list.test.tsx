/**
 * SS-PLANNER3D-JOBS-LIST: the Jobs list config - column set per scope, server
 * fetcher, detail links, plain-word cells and "-" for unknown values.
 */
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Planner3dJobRow } from '@/types/planner3d';
import { ResourceForm } from '@/components/platform/resource-form';
import { JobDetailView } from './job-detail-view';
import { JobErrorDialog } from './job-error-dialog';
import { usePlanner3dJobList } from './use-planner3d-job-list';
import { engineLabel, errorText, formatDuration, formatUsd, jobDetailHref } from './job-format';

vi.mock('@/components/common/container', () => ({ Container: ({ children }: { children: React.ReactNode }) => children }));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { permissions: [] } }, status: 'authenticated' }),
}));
const listJobs = vi.fn();
const getJob = vi.fn();
vi.mock('@/components/platform/resource-form', () => ({ ResourceForm: vi.fn(() => null) }));
vi.mock('@/services/planner3d-service', () => ({
  planner3dService: { listJobs: (...a: unknown[]) => listJobs(...a), getJob: (...a: unknown[]) => getJob(...a) },
}));
const listTenants = vi.fn();
vi.mock('@/services/tenant-admin-service', () => ({
  tenantAdminService: { list: (...a: unknown[]) => listTenants(...a) },
}));

/** The prod case shape: gateway model job, engine gpu, succeeded, 3 candidates. */
const PROD_ROW: Planner3dJobRow = {
  id: 'job-1',
  tenantId: null,
  tenantName: null,
  kind: 'model',
  status: 'succeeded',
  engine: 'gpu',
  productCode: 'ZZT-1',
  submittedBy: 'CRM live',
  submittedVia: 'key',
  createdAt: '2026-12-01T07:50:00Z',
  startedAt: '2026-12-01T07:51:00Z',
  finishedAt: '2026-12-01T07:58:12Z',
  durationSeconds: 432,
  attempts: 0,
  costUsd: 1.5,
  candidates: 3,
  error: null,
};

beforeEach(() => listTenants.mockReset().mockResolvedValue({ data: [], total: 0, page: 0 }));

describe('job actions (SHARED-SERVICE-3 F980)', () => {
  const LONG = { code: 'model_failed', message: 'x'.repeat(400) };
  const shown = (row: Planner3dJobRow, scope: 'tenant' | 'platform' = 'tenant') => {
    const { result } = renderHook(() => usePlanner3dJobList(scope));
    return result.current.actions.filter((a) => a.isVisible?.([row]) ?? true);
  };

  it.each(['tenant', 'platform'] as const)('the %s list keeps its row menu at the right edge', (scope) => {
    const { result } = renderHook(() => usePlanner3dJobList(scope));
    expect(result.current.pinRowActions).toBe(true);
  });

  it.each(['queued', 'running'] as const)('a %s job can be cancelled with the manage right, after a countdown', (status) => {
    const [cancel] = shown({ ...PROD_ROW, status });
    expect(cancel).toMatchObject({
      label: 'Cancel job',
      permission: 'planner3d.jobs.manage',
      surfaces: { row: true, form: true },
      deferred: { actionKey: 'planner3d_jobs.cancel', entityType: 'planner3d_job' },
    });
  });

  it('a finished job, and the operator view of every tenant, offer no Cancel job', () => {
    expect(shown(PROD_ROW)).toEqual([]);
    expect(shown({ ...PROD_ROW, status: 'running' }, 'platform')).toEqual([]);
  });

  it.each(['tenant', 'platform'] as const)('%s view: View full text shows the whole error', (scope) => {
    const onViewText = vi.fn();
    const row: Planner3dJobRow = { ...PROD_ROW, status: 'failed', error: LONG };
    const { result } = renderHook(() => usePlanner3dJobList(scope, onViewText));
    const view = result.current.actions.find((a) => a.label === 'View full text');
    expect(view?.isVisible?.([PROD_ROW])).toBe(false);
    expect(view?.isVisible?.([row])).toBe(true);
    act(() => void view?.run?.([row], { reload: vi.fn() }));
    expect(onViewText).toHaveBeenCalledWith(row);
    render(<JobErrorDialog job={row} onClose={vi.fn()} />);
    expect(screen.getByRole('dialog')).toHaveTextContent(`model_failed: ${LONG.message}`);
  });

  it('the job page offers Cancel job too', async () => {
    getJob.mockResolvedValue({ ...PROD_ROW, status: 'running', inputs: [], outputs: [] });
    render(<JobDetailView scope="tenant" jobId="job-1" />);
    await waitFor(() => expect(ResourceForm).toHaveBeenCalled());
    const { config } = vi.mocked(ResourceForm).mock.lastCall![0];
    expect(config.actions.map((a) => a.label)).toEqual(['Cancel job']);
  });
});

describe('usePlanner3dJobList', () => {
  it('tenant view: every brief column, no Tenant column, newest first', () => {
    const { result } = renderHook(() => usePlanner3dJobList('tenant'));
    expect(result.current.columns.map((c) => c.id)).toEqual([
      'created', 'kind', 'status', 'engine', 'product', 'submittedBy', 'duration',
      'attempts', 'cost', 'candidates', 'error', 'actions',
    ]);
    expect(result.current.columns.every((c) => c.enableSorting || c.id === 'actions')).toBe(true);
    expect(result.current.defaultSort).toEqual({ id: 'created', desc: true });
    expect(result.current.filterFields.map((f) => f.field)).toEqual(['status', 'kind', 'engine', 'created']);
    expect(result.current.rowHref(PROD_ROW)).toBe('/planner3d/jobs/job-1');
    expect(listTenants).not.toHaveBeenCalled();
  });

  it('platform view: Tenant column + Tenant filter from the tenant list', async () => {
    listTenants.mockResolvedValue({ data: [{ id: 't-b', name: 'Planner B' }], total: 1, page: 0 });
    const { result } = renderHook(() => usePlanner3dJobList('platform'));
    expect(result.current.columns.map((c) => c.id).slice(0, 2)).toEqual(['created', 'tenant']);
    await waitFor(() =>
      expect(result.current.filterFields[0]).toMatchObject({ field: 'tenant', options: [{ value: 't-b', label: 'Planner B' }] }),
    );
    expect(result.current.rowHref(PROD_ROW)).toBe('/platform/planner3d-jobs/job-1');
    expect(result.current.viewKey).not.toBe('planner3d.jobs');
  });

  it('fetches through the service with the scope and the query', async () => {
    listJobs.mockResolvedValue({ data: [PROD_ROW], total: 1, page: 0 });
    const { result } = renderHook(() => usePlanner3dJobList('tenant'));
    const query = { page: 1, pageSize: 25, sort: { id: 'cost', desc: false } };
    const page = await result.current.fetcher(query);
    expect(listJobs).toHaveBeenCalledWith('tenant', query);
    expect(page.data[0].id).toBe('job-1');
  });

  it('renders the prod row shape in one line per cell', () => {
    const { result } = renderHook(() => usePlanner3dJobList('tenant'));
    const text = (id: string) => {
      const col = result.current.columns.find((c) => c.id === id);
      const fn = (col as { accessorFn?: (r: Planner3dJobRow, i: number) => unknown }).accessorFn;
      return fn ? fn(PROD_ROW, 0) : undefined;
    };
    expect(text('engine')).toBe('GPU worker');
    expect(text('duration')).toBe('7m 12s');
    expect(text('cost')).toBe('1.50');
    expect(text('candidates')).toBe('3');
    expect(text('error')).toBe('-');
    expect(text('status')).toBe('Succeeded');
  });

  it('exports the visible columns for the chosen rows', async () => {
    listJobs.mockResolvedValue({ data: [PROD_ROW, { ...PROD_ROW, id: 'job-2', productCode: 'X' }], total: 2, page: 0 });
    const { result } = renderHook(() => usePlanner3dJobList('tenant'));
    const csv = await result.current.exporter!({ page: 0, pageSize: 25 }, ['product', 'status'], ['job-1']);
    expect(csv.split(/\r?\n/).filter(Boolean)).toEqual(['"Product","Status"', '"ZZT-1","Succeeded"']);
  });
});

describe('export paging', () => {
  it('exports every row of the filtered list, not just the first 200', async () => {
    listJobs.mockReset();
    const page0 = Array.from({ length: 200 }, (_, i) => ({ ...PROD_ROW, id: `a${i}` }));
    listJobs
      .mockResolvedValueOnce({ data: page0, total: 201, page: 0 })
      .mockResolvedValueOnce({ data: [{ ...PROD_ROW, id: 'last', productCode: 'LAST-1' }], total: 201, page: 1 });
    const { result } = renderHook(() => usePlanner3dJobList('tenant'));
    const csv = await result.current.exporter!({ page: 3, pageSize: 25 }, ['product'], ['last']);
    expect(listJobs).toHaveBeenCalledTimes(2);
    expect(csv.split(/\r?\n/).filter(Boolean)).toEqual(['"Product"', '"LAST-1"']);
  });
});

describe('job-format', () => {
  it('shows "-" for values that cannot be worked out, never 0', () => {
    expect(formatUsd(null)).toBe('-');
    expect(formatUsd(0.004)).toBe('0.0040');
    expect(formatDuration(null)).toBe('-');
    expect(formatDuration(35)).toBe('35s');
    expect(formatDuration(3780)).toBe('1h 03m');
    expect(engineLabel(null)).toBe('-');
    expect(engineLabel('new-engine')).toBe('new-engine');
    expect(errorText({ code: 'claude_failed', message: 'no usable version' })).toBe('claude_failed: no usable version');
  });

  it('keeps the record-nav context on the detail link', () => {
    expect(jobDetailHref('tenant', 'j1', { ctx: 'abc', index: 3 })).toBe('/planner3d/jobs/j1?ctx=abc&i=3');
  });
});

