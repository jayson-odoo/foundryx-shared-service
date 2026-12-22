import { describe, expect, it } from 'vitest';
import { jobLabel, jobProgress, JOB_PROGRESS_INDICATOR } from './job-display';

const base = { progressTotal: 2, progressDone: 0, progressFailed: 0 };

describe('jobLabel', () => {
  it('uses the registered label the server sends', () => {
    expect(jobLabel({ type: 'meetings.calendar_sync', typeLabel: 'Meetings calendar sync' })).toBe(
      'Meetings calendar sync',
    );
  });
  it('falls back to the humanized key', () => {
    expect(jobLabel({ type: 'storage_migration', typeLabel: null })).toBe('Storage migration');
  });
});

describe('jobProgress', () => {
  it('a Done row never shows more done than total', () => {
    const p = jobProgress({ ...base, status: 'done', progressDone: 3 });
    expect(p.done).toBe(2);
    expect(p.total).toBe(2);
    expect(p.pct).toBe(100);
  });
  it('a clean Done row reads as success, not the error colour', () => {
    const p = jobProgress({ ...base, status: 'done', progressDone: 2 });
    expect(p.tone).toBe('ok');
    expect(JOB_PROGRESS_INDICATOR[p.tone]).toBe('bg-success');
  });
  it('a Done row with failed items uses the error colour and carries the count', () => {
    const p = jobProgress({ ...base, status: 'done', progressDone: 1, progressFailed: 1 });
    expect(p.tone).toBe('bad');
    expect(p.failed).toBe(1);
    expect(JOB_PROGRESS_INDICATOR[p.tone]).toBe('bg-destructive');
  });
  it('a running row keeps the bar default', () => {
    const p = jobProgress({ ...base, status: 'running', progressDone: 1 });
    expect(p.tone).toBe('run');
    expect(JOB_PROGRESS_INDICATOR[p.tone]).toBeUndefined();
  });
});
