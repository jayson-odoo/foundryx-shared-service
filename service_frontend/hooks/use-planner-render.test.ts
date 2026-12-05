import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { mockPlannerPublicService } from '@/services/planner-public-service.mock';
import type { PlannerRender, PlannerRenderResult } from '@/types/planner3d-public';
import { RENDER_MESSAGES, usePlannerRender } from './use-planner-render';

const edit = { designId: 'dsn_a', editToken: 't' };

function job(status: PlannerRender['status'], extra: Partial<PlannerRender> = {}): PlannerRender {
  return { jobId: 'job_1', status, view: 'hero', revision: 1, prompt: 'warmer lighting', files: [], products: [], error: null, ...extra };
}

function service(start: PlannerRenderResult, reads: PlannerRenderResult[] = []) {
  const read = vi.fn<(c: string, e: typeof edit, id: string) => Promise<PlannerRenderResult>>();
  for (const r of reads) read.mockResolvedValueOnce(r);
  read.mockResolvedValue(reads[reads.length - 1] ?? { ok: true, render: job('running') });
  return { ...mockPlannerPublicService, startRender: vi.fn().mockResolvedValue(start), render: read };
}

async function flush() {
  await act(async () => {
    await Promise.resolve();
  });
}

describe('usePlannerRender', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('polls every 3 s while queued or running, then shows the render', async () => {
    const done = job('succeeded', { files: [{ role: 'render', url: 'https://x/r.png', expiresAt: 'x' }] });
    const svc = service({ ok: true, render: job('queued') }, [{ ok: true, render: job('running') }, { ok: true, render: done }]);
    const { result } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('warmer lighting');
    });
    expect(svc.startRender).toHaveBeenCalledWith('acme', edit, { view: 'hero', prompt: 'warmer lighting' });
    expect(result.current.state.kind).toBe('running');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(svc.render).toHaveBeenCalledTimes(1);
    expect(result.current.state.kind).toBe('running');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(result.current.state).toEqual({ kind: 'done', render: done });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(svc.render).toHaveBeenCalledTimes(2);
  });

  it('a 429 on the poll backs off and keeps polling; it is not the limit message', async () => {
    const done = job('succeeded');
    const svc = service({ ok: true, render: job('queued') }, [
      { ok: false, kind: 'busy' },
      { ok: false, kind: 'busy' },
      { ok: true, render: done },
    ]);
    const { result } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('x');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(svc.render).toHaveBeenCalledTimes(1);
    expect(result.current.state.kind).toBe('running');
    // backed off: 6 s, not 3 s, to the next poll
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(svc.render).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(svc.render).toHaveBeenCalledTimes(2);
    expect(result.current.state.kind).toBe('running');
    // then 10 s (capped), and the render arrives
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(svc.render).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(result.current.state).toEqual({ kind: 'done', render: done });
  });

  it('a render that is already finished at submit needs no poll', async () => {
    const svc = service({ ok: true, render: job('succeeded') });
    const { result } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('x');
    });
    expect(result.current.state.kind).toBe('done');
    expect(svc.render).not.toHaveBeenCalled();
  });

  it('maps limit, failed job, unavailable and network to plain states', async () => {
    let svc = service({ ok: false, kind: 'limit' });
    let hook = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await hook.result.current.start('x');
    });
    expect(hook.result.current.state).toEqual({ kind: 'failed', message: RENDER_MESSAGES.limit, previous: null });
    expect(RENDER_MESSAGES.limit).toBe('No more pictures for this design right now.');

    svc = service({ ok: true, render: job('failed', { error: { code: 'x', message: 'y' } }) });
    hook = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await hook.result.current.start('x');
    });
    expect(hook.result.current.state).toEqual({ kind: 'failed', message: 'The picture could not be made.', previous: null });

    svc = service({ ok: false, kind: 'unavailable' });
    hook = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await hook.result.current.start('x');
    });
    expect(hook.result.current.state).toEqual({ kind: 'unavailable' });

    svc = service({ ok: false, kind: 'error' });
    hook = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await hook.result.current.start('x');
    });
    expect(hook.result.current.state).toEqual({ kind: 'failed', message: 'Something went wrong.', previous: null });
  });

  it('keeps the previous render while rendering again', async () => {
    const first = job('succeeded');
    const svc = service({ ok: true, render: first });
    const { result } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('x');
    });
    svc.startRender.mockResolvedValueOnce({ ok: true, render: job('queued', { jobId: 'job_2' }) });
    await act(async () => {
      await result.current.start('y');
    });
    expect(result.current.state).toEqual({ kind: 'running', previous: first });
  });

  it('stops polling on unmount', async () => {
    const svc = service({ ok: true, render: job('queued') });
    const { result, unmount } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('x');
    });
    unmount();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(svc.render).not.toHaveBeenCalled();
  });

  it('gives up after about 3 minutes', async () => {
    const svc = service({ ok: true, render: job('queued') });
    const { result } = renderHook(() => usePlannerRender('acme', edit, svc));
    await act(async () => {
      await result.current.start('x');
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(181_000);
    });
    expect(result.current.state).toEqual({ kind: 'failed', message: 'The picture could not be made.', previous: null });
    await flush();
  });

  it('without a saved design there is nothing to render', async () => {
    const svc = service({ ok: true, render: job('succeeded') });
    const { result } = renderHook(() => usePlannerRender('acme', null, svc));
    await act(async () => {
      await result.current.start('x');
    });
    expect(svc.startRender).not.toHaveBeenCalled();
    expect(result.current.state.kind).toBe('failed');
  });
});
