import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { AutocountEtlTask } from '@/types/autocount';

/** SHARED-SERVICE-3 F1030: a task page left open reads itself again when you come back to it. */
const getEtlTask = vi.fn();
const updateEtlTask = vi.fn();
vi.mock('@/services/autocount-service', () => ({
  autocountService: {
    getEtlTask: (...a: unknown[]) => getEtlTask(...a),
    updateEtlTask: (...a: unknown[]) => updateEtlTask(...a),
  },
}));
const { useAutocountEtlTask } = await import('./use-autocount-etl');

const task = (lastRunAt: string, query = 'SELECT 1') =>
  ({ companyId: 'c1', entityType: 'customer', etlStatus: 'active', lastRunAt, sourceConfig: { query } }) as unknown as AutocountEtlTask;
const comeBack = () => act(async () => void window.dispatchEvent(new Event('focus')));

async function opened(editing = { current: false }, runs = { current: 0 }) {
  getEtlTask.mockResolvedValueOnce(task('1'));
  const view = renderHook(() => useAutocountEtlTask('c1', 'customer', editing, runs.current));
  await waitFor(() => expect(view.result.current.isLoading).toBe(false));
  return view;
}

describe('useAutocountEtlTask on focus', () => {
  beforeEach(() => {
    getEtlTask.mockReset();
    updateEtlTask.mockReset();
  });

  it('shows what changed elsewhere, without a loader', async () => {
    const { result } = await opened();
    let answer: (t: AutocountEtlTask) => void = () => {};
    getEtlTask.mockReturnValueOnce(new Promise((r) => (answer = r)));
    await comeBack();
    expect(result.current.isLoading).toBe(false);
    await act(async () => answer(task('2')));
    expect(result.current.task?.lastRunAt).toBe('2');
  });

  it('keeps the form of a page with unsaved edits, and still shows the new state', async () => {
    const { result } = await opened({ current: true });
    getEtlTask.mockResolvedValueOnce(task('2', 'SELECT 2'));
    await comeBack();
    expect(result.current.task).toMatchObject({ lastRunAt: '2', sourceConfig: { query: 'SELECT 1' } });
  });

  it('shows the new state when a run it followed has ended', async () => {
    const runs = { current: 0 };
    const { result, rerender } = await opened(undefined, runs);
    getEtlTask.mockResolvedValueOnce(task('2'));
    runs.current = 1;
    await act(async () => rerender());
    expect(result.current.task?.lastRunAt).toBe('2');
    expect(result.current.isLoading).toBe(false);
  });

  it('a failed read changes nothing', async () => {
    const { result } = await opened();
    getEtlTask.mockRejectedValueOnce(new Error('offline'));
    await comeBack();
    expect(result.current.task?.lastRunAt).toBe('1');
    expect(result.current.notFound).toBe(false);
  });

  it('an answer older than a save is dropped', async () => {
    const { result } = await opened();
    let answer: (t: AutocountEtlTask) => void = () => {};
    getEtlTask.mockReturnValueOnce(new Promise((r) => (answer = r)));
    await comeBack();
    updateEtlTask.mockResolvedValue(task('3'));
    await act(async () => void (await result.current.save(null)));
    await act(async () => answer(task('2')));
    expect(result.current.task?.lastRunAt).toBe('3');
  });

  it('of two reads at once the newer one counts, whichever answers first', async () => {
    const { result } = await opened();
    const answers: ((t: AutocountEtlTask) => void)[] = [];
    getEtlTask.mockImplementation(() => new Promise((r) => answers.push(r)));
    await comeBack();
    await comeBack();
    await act(async () => answers[0](task('2')));
    await act(async () => answers[1](task('3')));
    expect(result.current.task?.lastRunAt).toBe('3');
  });

  it('a page that is gone reads nothing', async () => {
    const { unmount } = await opened();
    unmount();
    await comeBack();
    expect(getEtlTask).toHaveBeenCalledTimes(1);
  });
});
