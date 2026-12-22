/** Shared display helpers for background jobs (generic, type-aware). */
import type { Job, JobStatus, JobType } from '@/types/jobs';

/** Human label for a job type (extensible - falls back to a humanized key). */
export function jobTypeLabel(type: JobType): string {
  const known: Record<string, string> = {
    storage_migration: 'Storage migration',
  };
  return (
    known[type] ??
    type
      .split('_')
      .map((w) => (w ? w[0].toUpperCase() + w.slice(1) : w))
      .join(' ')
  );
}

/** Badge tone per status (maps to the shared Badge variants). */
export const JOB_STATUS_TONE: Record<
  JobStatus,
  'success' | 'destructive' | 'secondary' | 'primary' | 'warning'
> = {
  pending: 'secondary',
  running: 'primary',
  needs_review: 'warning',
  done: 'success',
  failed: 'destructive',
  aborted: 'secondary',
};

export const JOB_STATUS_LABEL: Record<JobStatus, string> = {
  pending: 'Pending',
  running: 'Running',
  needs_review: 'Needs review',
  done: 'Done',
  failed: 'Failed',
  aborted: 'Aborted',
};

/** Percent complete (0-100) for a job's progress bar. */
export function jobProgressPct(progressDone: number, progressTotal: number): number {
  if (progressTotal <= 0) return 0;
  return Math.min(100, Math.round((progressDone / progressTotal) * 100));
}

/** The label a job shows on screen: the server's registered type label
 * (the same text the list search matches), else the humanized key. */
export function jobLabel(job: Pick<Job, 'type' | 'typeLabel'>): string {
  return job.typeLabel || jobTypeLabel(job.type);
}

/** How a job's progress reads on screen. */
export interface JobProgressView {
  /** Done count, never above the total. */
  done: number;
  total: number;
  failed: number;
  pct: number;
  /** `run` = in flight (brand bar), `ok` = finished clean, `bad` = finished
   * with failed items (the only case the error colour is used). */
  tone: 'run' | 'ok' | 'bad';
}

/** One shared reading of a job's progress for the list, drawer and job page.
 * A Done job never shows more done than total, and only shows the error
 * colour when items failed (then the caller adds "n failed"). */
export function jobProgress(
  job: Pick<Job, 'status' | 'progressDone' | 'progressTotal' | 'progressFailed'>,
): JobProgressView {
  const total = Math.max(0, job.progressTotal);
  const failed = Math.max(0, job.progressFailed || 0);
  const done = Math.min(Math.max(0, job.progressDone), total);
  let tone: JobProgressView['tone'] = 'run';
  if (job.status === 'done') tone = failed > 0 ? 'bad' : 'ok';
  return { done, total, failed, pct: jobProgressPct(done, total), tone };
}

/** Indicator colour per tone for the shared `Progress` bar (`run` keeps the
 * bar's own default). */
export const JOB_PROGRESS_INDICATOR: Record<JobProgressView['tone'], string | undefined> = {
  run: undefined,
  ok: 'bg-success',
  bad: 'bg-destructive',
};
