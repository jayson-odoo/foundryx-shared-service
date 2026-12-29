import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useFollowEtlRun } from './use-follow-etl-run';

/** F878: a run a real worker takes up later shows by itself, and so does its end. */
const listEtlRuns = vi.fn();
vi.mock('@/services/autocount-service', () => ({
  autocountService: { listEtlRuns: (...a: unknown[]) => listEtlRuns(...a) },
}));

const answer = (...runs: { jobId: string; finishedAt: string | null }[]) => ({ data: runs, total: runs.length });
const wait = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

beforeEach(() => {
  vi.useFakeTimers();
  listEtlRuns.mockReset().mockResolvedValue(answer({ jobId: 'old', finishedAt: 'x' }));
});
afterEach(() => vi.useRealTimers());

describe('useFollowEtlRun', () => {
  it('says when the run shows and when it has ended, then stops', async () => {
    const onChange = vi.fn();
    const { result } = renderHook(() => useFollowEtlRun('c1', onChange));
    result.current('customer', 'mine');
    await wait(4_000);
    expect(listEtlRuns).toHaveBeenCalledWith('c1', 'customer', { page: 0, pageSize: 10 });
    expect(onChange).not.toHaveBeenCalled();

    listEtlRuns.mockResolvedValue(answer({ jobId: 'mine', finishedAt: null }));
    await wait(6_000);
    expect(onChange).toHaveBeenCalledTimes(1);

    listEtlRuns.mockResolvedValue(answer({ jobId: 'mine', finishedAt: '2026-01-31T04:00:00Z' }));
    await wait(2_000);
    expect(onChange).toHaveBeenCalledTimes(2);
    const reads = listEtlRuns.mock.calls.length;
    await wait(600_000);
    expect(listEtlRuns).toHaveBeenCalledTimes(reads);
  });

  it('goes on after a read that failed', async () => {
    const onChange = vi.fn();
    const { result } = renderHook(() => useFollowEtlRun('c1', onChange));
    listEtlRuns.mockRejectedValueOnce(new Error('offline'));
    listEtlRuns.mockResolvedValue(answer({ jobId: 'mine', finishedAt: 'x' }));
    result.current('customer', 'mine');
    await wait(4_000);
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('stops when the page is left, and after two hours', async () => {
    const { result, unmount } = renderHook(() => useFollowEtlRun('c1', vi.fn()));
    result.current('customer', 'mine');
    await wait(2 * 60 * 60_000 + 60_000);
    const reads = listEtlRuns.mock.calls.length;
    expect(reads).toBeLessThan(300);
    await wait(600_000);
    expect(listEtlRuns).toHaveBeenCalledTimes(reads);

    result.current('customer', 'again');
    unmount();
    await wait(60_000);
    expect(listEtlRuns).toHaveBeenCalledTimes(reads);
  });

  it('does not start for a page already left (Run now answered late)', async () => {
    const { result, unmount } = renderHook(() => useFollowEtlRun('c1', vi.fn()));
    unmount();
    result.current('customer', 'mine');
    await wait(60_000);
    expect(listEtlRuns).not.toHaveBeenCalled();
  });

  it('follows runs of two entities side by side (F1007)', async () => {
    const onChange = vi.fn();
    const { result } = renderHook(() => useFollowEtlRun('c1', onChange));
    result.current('customer', 'first');
    result.current('product', 'second');
    listEtlRuns.mockResolvedValue(answer({ jobId: 'first', finishedAt: 'x' }, { jobId: 'second', finishedAt: 'x' }));
    await wait(4_000);
    expect(onChange).toHaveBeenCalledTimes(2);
  });

  it('follows only the newest run', async () => {
    const onChange = vi.fn();
    const { result } = renderHook(() => useFollowEtlRun('c1', onChange));
    result.current('customer', 'first');
    result.current('customer', 'second');
    listEtlRuns.mockResolvedValue(answer({ jobId: 'first', finishedAt: 'x' }));
    await wait(4_000);
    expect(onChange).not.toHaveBeenCalled();
  });
});
