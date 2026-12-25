import { describe, expect, it, vi } from 'vitest';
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
});
