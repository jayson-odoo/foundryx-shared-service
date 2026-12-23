/**
 * Crew browser pass C34 on PR #451 (standing rule X6): a bulk Trash where the
 * server refuses one row (the permission ceiling) still trashes the others.
 * The list must then show what is left, and the toast must say how many went
 * through and which row was refused.
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { DeferredFailureDetail, UseDeferredActionOptions } from '@/hooks/use-deferred-action';
import type { ResourceAction } from '@/components/platform/resource-list/types';

const h = vi.hoisted(() => ({
  toastError: vi.fn(),
  opts: null as UseDeferredActionOptions | null,
}));

vi.mock('@/lib/toast', () => ({
  toast: { success: vi.fn(), error: (...a: unknown[]) => h.toastError(...a) },
}));
vi.mock('@/hooks/use-can', () => ({ useCan: () => ({ can: () => true, ready: true }) }));
vi.mock('./deferred-toast', () => ({ deferredToast: vi.fn(), dismissDeferredToast: vi.fn() }));
vi.mock('@/hooks/use-deferred-action', () => ({
  useDeferredAction: (opts: UseDeferredActionOptions) => {
    h.opts = opts;
    return {
      start: async (_key: string, entities: { entityId: string }[]) => ({
        commitAt: new Date(Date.now() + 10_000).toISOString(),
        windowSeconds: 10,
        failedCount: 0,
        parkedEntityIds: entities.map((e) => e.entityId),
      }),
      cancel: vi.fn(),
    };
  },
}));

import { useBulkActionRunner } from './bulk-actions';

interface Row {
  id: string;
  name: string;
}

const ROWS: Row[] = [
  { id: 'u-admin', name: 'Admin User' },
  { id: 'u-weak', name: 'Weak User' },
];

const TRASH: ResourceAction<Row> = {
  id: 'trash',
  label: 'Trash',
  surfaces: { row: true, bulk: true, form: true },
  deferred: {
    actionKey: 'users.trash',
    entityType: 'user',
    fxName: (rows) => rows[0]?.name || undefined,
  },
};

beforeEach(() => {
  vi.clearAllMocks();
  h.opts = null;
});

describe('bulk deferred action, partly refused at commit', () => {
  it('reloads the list and names the refused row', async () => {
    const reload = vi.fn();
    const { result } = renderHook(() =>
      useBulkActionRunner<Row>({ actions: [TRASH], rows: ROWS, runtime: { reload } }),
    );
    await act(async () => {
      await result.current.run(TRASH);
    });
    const detail: DeferredFailureDetail = { failedEntityIds: ['u-admin'], total: 2 };
    act(() => {
      h.opts!.onFailed!('You can only change users whose permissions you also have.', detail);
    });

    expect(reload).toHaveBeenCalledTimes(1);
    expect(h.toastError).toHaveBeenCalledWith(
      'User trashed. Not done for Admin User: You can only change users whose permissions you also have.',
    );
  });

  it('a batch where every row failed keeps the plain error', async () => {
    const reload = vi.fn();
    const { result } = renderHook(() =>
      useBulkActionRunner<Row>({ actions: [TRASH], rows: ROWS, runtime: { reload } }),
    );
    await act(async () => {
      await result.current.run(TRASH);
    });
    act(() => {
      h.opts!.onFailed!('refused', { failedEntityIds: ['u-admin', 'u-weak'], total: 2 });
    });

    expect(h.toastError).toHaveBeenCalledWith('refused');
  });
});
