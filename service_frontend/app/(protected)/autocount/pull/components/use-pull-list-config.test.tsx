import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { ListQuery } from '@/types/resource';
import type { AutocountCompany } from '@/types/autocount';

vi.mock('@/hooks/use-datetime', () => ({
  useDatetime: () => ({
    formatDate: (v: string) => v,
    formatDateTime: (v: string) => v,
    formatTime: (v: string) => v,
  }),
}));

const listPullKeys = vi.fn();
const listPullSnapshots = vi.fn();
vi.mock('@/services/autocount-service', () => ({
  autocountService: {
    listPullKeys: (...a: unknown[]) => listPullKeys(...a),
    listPullSnapshots: (...a: unknown[]) => listPullSnapshots(...a),
  },
}));

const { useAutocountPullListConfig } = await import('./use-pull-list-config');

const COMPANIES: AutocountCompany[] = [
  {
    id: 'c1',
    connectionId: 'conn-1',
    databaseName: 'AED',
    companyName: 'AED',
    name: 'AED Sorento',
    isActive: true,
    sinkImpl: 'sorento',
    sinkConnectionId: 'conn-2',
    sorentoCompanyCode: 'SRT',
    createdAt: null,
    sourceKind: 'http',
    documentPrerequisites: [],
  },
];

function config() {
  return renderHook(() =>
    useAutocountPullListConfig({ companies: COMPANIES, onIssueKey: vi.fn(), onBuildSnapshot: vi.fn() }),
  ).result;
}

describe('useAutocountPullListConfig (AC-10-38)', () => {
  it('offers Issue key only to a user who may issue one (the server also needs AutoCount Sync view)', () => {
    const onIssueKey = vi.fn();
    const allowed = renderHook(() =>
      useAutocountPullListConfig({ companies: COMPANIES, onIssueKey, onBuildSnapshot: vi.fn() }),
    ).result;
    expect(allowed.current.onCreate).toBe(onIssueKey);
    const refused = renderHook(() =>
      useAutocountPullListConfig({
        companies: COMPANIES,
        onIssueKey,
        onBuildSnapshot: vi.fn(),
        canIssueKey: false,
      }),
    ).result;
    expect(refused.current.onCreate).toBeUndefined();
  });

  it('without AutoCount Companies view, offers neither Create action and shows the permission hint instead', async () => {
    const onIssueKey = vi.fn();
    const onBuildSnapshot = vi.fn();
    const result = renderHook(() =>
      useAutocountPullListConfig({ companies: [], onIssueKey, onBuildSnapshot, canReadCompanies: false }),
    ).result;
    expect(result.current.onCreate).toBeUndefined();
    render(<>{result.current.pageDescription}</>);
    expect(screen.getByText('Issuing a key requires the AutoCount Companies: View permission.')).toBeTruthy();
    listPullSnapshots.mockResolvedValueOnce({ data: [], total: 0, page: 0 });
    await act(async () => {
      await result.current.fetcher({ page: 0, pageSize: 25, segment: 'snapshots' });
    });
    expect(result.current.onCreate).toBeUndefined();
    render(<>{result.current.pageDescription}</>);
    expect(screen.getByText('Building a snapshot requires the AutoCount Companies: View permission.')).toBeTruthy();
  });

  it('the Issue key hint names every missing right', () => {
    const result = renderHook(() =>
      useAutocountPullListConfig({
        companies: [],
        onIssueKey: vi.fn(),
        onBuildSnapshot: vi.fn(),
        canReadCompanies: false,
        canIssueKey: false,
      }),
    ).result;
    render(<>{result.current.pageDescription}</>);
    expect(
      screen.getByText('Issuing a key requires the AutoCount Companies: View and AutoCount Sync: View permissions.'),
    ).toBeTruthy();
  });

  it('shows no hint to a user who may not manage pull at all, or who holds every right', () => {
    const full = renderHook(() =>
      useAutocountPullListConfig({ companies: COMPANIES, onIssueKey: vi.fn(), onBuildSnapshot: vi.fn() }),
    ).result;
    expect(full.current.pageDescription).toBeUndefined();
    const viewer = renderHook(() =>
      useAutocountPullListConfig({
        companies: [],
        onIssueKey: vi.fn(),
        onBuildSnapshot: vi.fn(),
        canReadCompanies: false,
        canManagePull: false,
      }),
    ).result;
    expect(viewer.current.pageDescription).toBeUndefined();
  });

  it('the keys segment fetches keys and shapes rows as kind: "key"', async () => {
    listPullKeys.mockResolvedValueOnce([
      { id: 'k1', name: 'Prod', companyIds: ['c1'], keyPrefix: 'fxa_live_ab', createdAt: null, lastUsedAt: null, revokedAt: null },
    ]);
    const result = config();
    const query: ListQuery = { page: 0, pageSize: 25, segment: 'keys' };
    let page;
    await act(async () => {
      page = await result.current.fetcher(query);
    });
    expect(page!.data).toEqual([expect.objectContaining({ kind: 'key', id: 'k1' })]);
  });

  it('the snapshots segment fetches snapshots and shapes rows as kind: "snapshot"', async () => {
    listPullSnapshots.mockResolvedValueOnce({
      data: [{ id: 's1', entityType: 'product', companyId: 'c1', status: 'ready' }],
      total: 1,
      page: 0,
    });
    const result = config();
    const query: ListQuery = { page: 0, pageSize: 25, segment: 'snapshots' };
    let page;
    await act(async () => {
      page = await result.current.fetcher(query);
    });
    expect(page!.data).toEqual([expect.objectContaining({ kind: 'snapshot', id: 's1' })]);
  });

  it('columns swap entirely per segment - Keys carries name/companies, Snapshots carries entity/records', async () => {
    listPullKeys.mockResolvedValueOnce([]);
    listPullSnapshots.mockResolvedValueOnce({ data: [], total: 0, page: 0 });
    const result = config();

    await act(async () => {
      await result.current.fetcher({ page: 0, pageSize: 25, segment: 'keys' });
    });
    await waitFor(() => expect(result.current.columns.some((c) => c.id === 'name')).toBe(true));
    expect(result.current.columns.some((c) => c.id === 'records')).toBe(false);

    await act(async () => {
      await result.current.fetcher({ page: 0, pageSize: 25, segment: 'snapshots' });
    });
    await waitFor(() => expect(result.current.columns.some((c) => c.id === 'records')).toBe(true));
    expect(result.current.columns.some((c) => c.id === 'name')).toBe(false);
  });

  it('the create button label/handler follow the active segment', async () => {
    listPullSnapshots.mockResolvedValueOnce({ data: [], total: 0, page: 0 });
    const onIssueKey = vi.fn();
    const onBuildSnapshot = vi.fn();
    const { result } = renderHook(() =>
      useAutocountPullListConfig({ companies: COMPANIES, onIssueKey, onBuildSnapshot }),
    );
    await act(async () => {
      await result.current.fetcher({ page: 0, pageSize: 25, segment: 'snapshots' });
    });
    await waitFor(() => expect(result.current.createLabel).toBe('Build snapshot'));
    result.current.onCreate?.();
    expect(onBuildSnapshot).toHaveBeenCalled();
    expect(onIssueKey).not.toHaveBeenCalled();
  });

  it('Revoke is a deferred action, never a hand-rolled confirm (AC-10-38)', () => {
    const result = config();
    const revoke = result.current.actions.find((a) => a.id === 'revoke')!;
    expect(revoke.deferred).toEqual({
      actionKey: 'autocount_pull_api_key.revoke',
      entityType: 'autocount_pull_api_key',
      fxName: expect.any(Function),
    });
    expect(revoke.confirm).toBeUndefined();
  });

  it('getEntityId reads the raw backend id, not the shell-prefixed row id', () => {
    const result = config();
    expect(result.current.getEntityId?.({ kind: 'key', id: 'k1' } as never)).toBe('k1');
  });

  it('the Keys table renders an "actions" column carrying the row ActionMenu (browser round 2 defect, AC-10-37/38: Revoke was unreachable with no column and rowHref "#")', async () => {
    listPullKeys.mockResolvedValueOnce([]);
    const result = config();
    await act(async () => {
      await result.current.fetcher({ page: 0, pageSize: 25, segment: 'keys' });
    });
    await waitFor(() => expect(result.current.columns.some((c) => c.id === 'name')).toBe(true));
    expect(result.current.columns.some((c) => c.id === 'actions')).toBe(true);
  });

  it('Revoke is offered for an active key but hidden entirely for an already-revoked one (no disabled dead control)', () => {
    const result = config();
    const revoke = result.current.actions.find((a) => a.id === 'revoke')!;
    const activeRow = { kind: 'key', id: 'k1', revokedAt: null } as never;
    const revokedRow = { kind: 'key', id: 'k2', revokedAt: '2026-09-01T00:00:00Z' } as never;
    expect(revoke.isVisible?.([activeRow])).toBe(true);
    expect(revoke.isVisible?.([revokedRow])).toBe(false);
  });

  it('rowHref opts Key rows out of navigation ("#") since Snapshots is the only row with a detail page', () => {
    const result = config();
    expect(result.current.rowHref?.({ kind: 'key', id: 'k1' } as never)).toBe('#');
  });
});
