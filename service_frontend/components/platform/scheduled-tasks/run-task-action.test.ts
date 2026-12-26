import { describe, expect, it, vi } from 'vitest';
import { toast } from '@/lib/toast';
import { makeRunTaskAction, type ScheduledTask } from './index';

const TASK: ScheduledTask = { key: 'a', name: 'A', schedule: 'Every day', lastRunAt: null, lastError: null };

describe('makeRunTaskAction', () => {
  const action = makeRunTaskAction({
    viewKey: 'x',
    managePermission: 'x.manage',
    list: vi.fn(),
    run: vi.fn(),
    errorMessage: (_e, fallback) => fallback,
  });

  it('offers Run now, except for a task that says it cannot run', () => {
    expect(action.isVisible?.([TASK])).toBe(true);
    expect(action.isVisible?.([{ ...TASK, canRun: true }])).toBe(true);
    expect(action.isVisible?.([{ ...TASK, canRun: false }])).toBe(false);
  });

  it('says a queued run has started and does not show the error of an earlier one', async () => {
    const started = vi.spyOn(toast, 'success').mockReturnValue('1');
    const failed = vi.spyOn(toast, 'error').mockReturnValue('1');
    const queued = makeRunTaskAction({
      viewKey: 'x',
      managePermission: 'x.manage',
      list: vi.fn(),
      run: vi.fn().mockResolvedValue([{ ...TASK, running: true, lastError: 'An old error.' }]),
      errorMessage: (_e, fallback) => fallback,
    });
    await queued.run?.([TASK], { ctx: undefined, index: 0, reload: vi.fn() } as never);
    expect(started).toHaveBeenCalledWith('A started.');
    expect(failed).not.toHaveBeenCalled();
  });
});
