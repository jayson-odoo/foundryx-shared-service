/** Display helpers for 3D Planner jobs (SS-PLANNER3D-JOBS-LIST). Pure functions. */
import type { StatusRegistry } from '@/components/platform/status-badge';
import type { Planner3dJobScope, Planner3dJobStatus } from '@/types/planner3d';

export const PLANNER3D_JOB_STATUS: StatusRegistry<Planner3dJobStatus> = {
  queued: { label: 'Queued', tone: 'warning' },
  running: { label: 'Running', tone: 'info' },
  succeeded: { label: 'Succeeded', tone: 'success' },
  failed: { label: 'Failed', tone: 'destructive' },
  cancelled: { label: 'Cancelled', tone: 'secondary' },
};

/** Plain names for the stored engine keys; an unknown key shows as stored. */
const ENGINE_LABELS: Record<string, string> = {
  gpu: 'GPU worker',
  claude: 'Claude',
  triposr: 'TripoSR',
  stub: 'Test engine',
  gemini: 'Gemini picture',
};

export function engineLabel(engine: string | null): string {
  if (!engine) return '-';
  return ENGINE_LABELS[engine] ?? engine;
}

export const ENGINE_FILTER_OPTIONS = Object.entries(ENGINE_LABELS).map(([value, label]) => ({ value, label }));

/** "4m 12s", "1h 03m", "35s"; "-" when unknown. */
export function formatDuration(seconds: number | null): string {
  if (seconds === null || !Number.isFinite(seconds)) return '-';
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`;
  if (m > 0) return `${m}m ${String(s).padStart(2, '0')}s`;
  return `${s}s`;
}

/** US$ amount without the symbol (the column says "Cost (US$)"); "-" when not reported. */
export function formatUsd(value: number | null): string {
  if (value === null || !Number.isFinite(value)) return '-';
  return value > 0 && value < 0.01 ? value.toFixed(4) : value.toFixed(2);
}

/** "1.2 MB", "860 KB". */
export function formatBytes(size: number): string {
  if (size >= 1024 * 1024) return `${(size / (1024 * 1024)).toFixed(1)} MB`;
  if (size >= 1024) return `${Math.round(size / 1024)} KB`;
  return `${size} B`;
}

export function errorText(error: { code: string; message: string } | null): string {
  if (!error) return '-';
  return error.message ? `${error.code}: ${error.message}` : error.code;
}

export const JOBS_PATH: Record<Planner3dJobScope, string> = {
  tenant: '/planner3d/jobs',
  platform: '/platform/planner3d-jobs',
};

export function jobDetailPath(scope: Planner3dJobScope, id: string): string {
  return `${JOBS_PATH[scope]}/${id}`;
}

/** Detail href keeping the record-nav context (ctx + index). */
export function jobDetailHref(scope: Planner3dJobScope, id: string, opts?: { ctx?: string; index?: number }): string {
  const params = new URLSearchParams();
  if (opts?.ctx) params.set('ctx', opts.ctx);
  if (typeof opts?.index === 'number') params.set('i', String(opts.index));
  const qs = params.toString();
  return qs ? `${jobDetailPath(scope, id)}?${qs}` : jobDetailPath(scope, id);
}
