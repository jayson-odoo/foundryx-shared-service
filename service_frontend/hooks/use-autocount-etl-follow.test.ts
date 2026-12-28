import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AutocountEtlTask } from '@/types/autocount';
import { useAutocountEtlTask } from './use-autocount-etl';

/** SS-REPUSH-ALL - the page follows a re-push by itself, quietly. */

const getEtlTask = vi.hoisted(() => vi.fn());
vi.mock('@/services/autocount-service', () => ({
  autocountService: { getEtlTask },
}));

const task = (over: Partial<AutocountEtlTask>) =>
  ({
    companyId: 'c1',
    entityType: 'customer',
    etlStatus: 'active',
    sourceConfig: { query: 'A' },
    ...over,
  }) as AutocountEtlTask;

const settle = (ms = 0) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers();
  getEtlTask.mockReset();
});
afterEach(() => vi.useRealTimers());

describe('useAutocountEtlTask while something waits', () => {
  it('reads again every 30 seconds, without a loading state or a new config, until nothing waits', async () => {
    getEtlTask.mockResolvedValueOnce(task({ waitingToSend: 5 }));
    const { result } = renderHook(() => useAutocountEtlTask('c1', 'customer'));
    await settle();
    const config = result.current.task?.sourceConfig;

    getEtlTask.mockResolvedValueOnce(
      task({ waitingToSend: 2, sourceConfig: { query: 'B' } as never }),
    );
    await settle(29_000);
    expect(getEtlTask).toHaveBeenCalledTimes(1);
    await settle(1_000);
    expect(result.current.task?.waitingToSend).toBe(2);
    expect(result.current.task?.sourceConfig).toBe(config);
    expect(result.current.isLoading).toBe(false);

    getEtlTask.mockResolvedValueOnce(task({ waitingToSend: 0 }));
    await settle(30_000);
    expect(result.current.task?.waitingToSend).toBe(0);
    await settle(120_000);
    expect(getEtlTask).toHaveBeenCalledTimes(3);
  });

  it('keeps the last number when a read fails, and drops an answer an action overtook', async () => {
    getEtlTask.mockResolvedValueOnce(task({ waitingToSend: 5 }));
    const { result } = renderHook(() => useAutocountEtlTask('c1', 'customer'));
    await settle();
    getEtlTask.mockRejectedValueOnce(new Error('down'));
    await settle(30_000);
    expect(result.current.task?.waitingToSend).toBe(5);

    let answer: (t: AutocountEtlTask) => void = () => {};
    getEtlTask.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    await settle(30_000);
    act(() => result.current.apply(task({ waitingToSend: 3 })));
    await act(async () => answer(task({ waitingToSend: 5 })));
    expect(result.current.task?.waitingToSend).toBe(3);
  });

  it('follows a pause and a resume made on another screen, never a save made there', async () => {
    getEtlTask.mockResolvedValueOnce(task({ etlStatus: 'paused', waitingToSend: 9 }));
    const { result } = renderHook(() => useAutocountEtlTask('c1', 'customer'));
    await settle();
    getEtlTask.mockResolvedValueOnce(task({ etlStatus: 'active', waitingToSend: 7 }));
    await settle(30_000);
    expect(result.current.task).toMatchObject({ etlStatus: 'active', waitingToSend: 7 });

    getEtlTask.mockResolvedValueOnce(task({ etlStatus: 'paused', waitingToSend: 7 }));
    await settle(30_000);
    expect(result.current.task?.etlStatus).toBe('paused');

    // A draft is a save made elsewhere: this page still shows the old source,
    // so it must not offer to activate it.
    getEtlTask.mockResolvedValueOnce(task({ etlStatus: 'draft', waitingToSend: 7 }));
    await settle(30_000);
    expect(result.current.task?.etlStatus).toBe('paused');
  });

  it('an older 30 second answer never displaces the read at the end of a run', async () => {
    getEtlTask.mockResolvedValueOnce(task({ waitingToSend: 5 }));
    const { result } = renderHook(() => useAutocountEtlTask('c1', 'customer'));
    await settle();
    const answers: ((t: AutocountEtlTask) => void)[] = [];
    getEtlTask.mockImplementation(() => new Promise((resolve) => answers.push(resolve)));
    await settle(30_000);
    act(() => void window.dispatchEvent(new Event('focus')));
    await act(async () => answers[0](task({ waitingToSend: 0, lastRunAt: 'old' })));
    await act(async () => answers[1](task({ waitingToSend: 0, lastRunAt: 'new' })));
    expect(result.current.task?.lastRunAt).toBe('new');
  });
});
