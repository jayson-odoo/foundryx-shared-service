'use client';

import { useCallback, useEffect, useMemo, useState } from 'react';
import { ApiError } from '@/lib/api-client';
import type { HistorySource } from '@/components/platform/record-history';
import type { ScheduledTaskSource } from '@/components/platform/scheduled-tasks';
import { useCan } from '@/hooks/use-can';
import { useDatetime } from '@/hooks/use-datetime';
import { planner3dService } from '@/services/planner3d-service';
import { tenantAdminService } from '@/services/tenant-admin-service';
import type {
  Planner3dEvent,
  Planner3dJobDetail,
  Planner3dJobScope,
  Planner3dKeyCreated,
  Planner3dReceiverCreated,
  Planner3dSettings,
  Planner3dSettingsUpdate,
} from '@/types/planner3d';
import type { ListQuery } from '@/types/resource';

/**
 * Planner 3D hooks (lane PLANNER-3D-S1) - the Keys / Receivers screens' way to the
 * service layer (UI -> hook -> service -> api-client). Lists read through their
 * ResourceList fetchers; these cover the create mutations.
 */

/** Plain message for a failed call: the backend's `{code, message}` detail, else the error text. */
export function planner3dErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const detail = err.detail as { message?: unknown } | undefined;
    if (detail && typeof detail.message === 'string' && detail.message) return detail.message;
    if (err.message) return err.message;
  }
  return fallback;
}

function useBusy<A extends unknown[], R>(fn: (...args: A) => Promise<R>) {
  const [busy, setBusy] = useState(false);
  const run = useCallback(
    async (...args: A): Promise<R> => {
      setBusy(true);
      try {
        return await fn(...args);
      } finally {
        setBusy(false);
      }
    },
    [fn],
  );
  return { busy, run };
}

export function useCreatePlanner3dKey(): { creating: boolean; create: (name: string) => Promise<Planner3dKeyCreated> } {
  const { busy, run } = useBusy(planner3dService.createKey);
  return { creating: busy, create: run };
}

export function useCreatePlanner3dReceiver(): {
  creating: boolean;
  create: (url: string, events: Planner3dEvent[]) => Promise<Planner3dReceiverCreated>;
} {
  const { busy, run } = useBusy(planner3dService.createReceiver);
  return { creating: busy, create: run };
}

/* ── SS-PLANNER3D-JOBS-LIST: read-only job detail ──────────────────────────── */

export interface UsePlanner3dJob {
  job: Planner3dJobDetail | null;
  loading: boolean;
  /** A load that failed for a reason other than "not found". */
  error: string | null;
  reload: () => void;
}

/** One job's detail; `job` null + no error = not found (or another tenant's). */
export function usePlanner3dJob(scope: Planner3dJobScope, id: string): UsePlanner3dJob {
  const [job, setJob] = useState<Planner3dJobDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    planner3dService
      .getJob(scope, id)
      .then((row) => {
        if (active) setJob(row);
      })
      .catch((err: unknown) => {
        if (active) setError(planner3dErrorMessage(err, 'The job could not be loaded.'));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [scope, id, nonce]);
  const reload = useCallback(() => setNonce((n) => n + 1), []);
  return { job, loading, error, reload };
}

/** Record prev/next: the job id at `index` of the list's filtered, sorted order. */
export function usePlanner3dJobAt(scope: Planner3dJobScope) {
  return useCallback(
    (query: ListQuery, index: number) =>
      planner3dService.jobAt(scope, query, index).then((r) => ({ recordId: r.job?.id ?? null, total: r.total })),
    [scope],
  );
}

/** Opens a result file through a fresh signed link (asked for at click time). */
export function usePlanner3dFileLink(scope: Planner3dJobScope, jobId: string) {
  const [busyName, setBusyName] = useState<string | null>(null);
  const open = useCallback(
    async (name: string): Promise<string> => {
      setBusyName(name);
      try {
        const link = await planner3dService.fileLink(scope, jobId, name);
        return link.url;
      } finally {
        setBusyName(null);
      }
    },
    [scope, jobId],
  );
  return { busyName, open };
}

/** Bytes of a job file through the authed route (thumbnails, previews). */
export function usePlanner3dFileFetcher(scope: Planner3dJobScope, jobId: string) {
  return useCallback(
    (name: string, thumb: boolean) => planner3dService.fileBlob(scope, jobId, name, thumb),
    [scope, jobId],
  );
}

/** Tenant names for the operator view's Tenant filter. */
export function usePlanner3dTenantOptions(enabled: boolean): { value: string; label: string }[] {
  const [options, setOptions] = useState<{ value: string; label: string }[]>([]);
  useEffect(() => {
    if (!enabled) return;
    let active = true;
    (async () => {
      const all: { value: string; label: string }[] = [];
      for (let page = 0; ; page += 1) {
        const res = await tenantAdminService.list({ page, pageSize: 200 });
        all.push(...res.data.map((t) => ({ value: t.id, label: t.name })));
        if (res.data.length === 0 || all.length >= res.total) break;
      }
      if (active) setOptions(all);
    })().catch(() => undefined);
    return () => {
      active = false;
    };
  }, [enabled]);
  return options;
}

export interface UsePlanner3dSettings {
  settings: Planner3dSettings | null;
  loading: boolean;
  /** Load failure, shown with Try again. */
  error: string | null;
  reload: () => void;
  saving: boolean;
  save: (body: Planner3dSettingsUpdate) => Promise<Planner3dSettings>;
}

/** Planner 3D > Settings (SS-PLANNER3D-CLAUDE-WORKER): model engine, Anthropic connection, caps. */
export function usePlanner3dSettings(): UsePlanner3dSettings {
  const [settings, setSettings] = useState<Planner3dSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [nonce, setNonce] = useState(0);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError(null);
    planner3dService
      .getSettings()
      .then((s) => {
        if (live) setSettings(s);
      })
      .catch((err: unknown) => {
        if (live) setError(planner3dErrorMessage(err, 'Could not load the settings.'));
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [nonce]);

  const reload = useCallback(() => setNonce((n) => n + 1), []);

  const save = useCallback(async (body: Planner3dSettingsUpdate) => {
    setSaving(true);
    try {
      const next = await planner3dService.updateSettings(body);
      setSettings(next);
      return next;
    } finally {
      setSaving(false);
    }
  }, []);

  return { settings, loading, error, reload, saving, save };
}

const connectionHref = (id: string | null) => (id ? `/settings/integrations/${encodeURIComponent(id)}` : null);

/** The settings' history, for the shared History view: a connection's name opens it, for who may see connections. */
export function usePlanner3dSettingsHistory(): HistorySource {
  const { can } = useCan();
  const { timeZone } = useDatetime();
  const mayOpen = can('integrations.read');
  return useMemo(
    () => ({
      fetchPage: async (query) => {
        const res = await planner3dService.settingsHistory(query);
        const data = res.data.map((row) => ({
          ...row,
          fromHref: mayOpen ? connectionHref(row.fromConnectionId) : null,
          toHref: mayOpen ? connectionHref(row.toConnectionId) : null,
        }));
        return { ...res, data };
      },
      actions: ['AI room pictures', 'Gemini connection'],
      exportFile: async (query, columns, ids) =>
        URL.createObjectURL(await planner3dService.exportSettingsHistory(query, columns, ids, timeZone)),
      exportFilename: 'Designer history.xlsx',
    }),
    [mayOpen, timeZone],
  );
}

/** 3D Planner scheduled tasks (Claude 3D models, webhook retries) for the shared Scheduled tasks dialog. */
export const PLANNER3D_TASK_SOURCE: ScheduledTaskSource = {
  viewKey: 'planner3d.scheduled-tasks',
  // FOSS-28: both ticks are platform-wide, so Run now is a platform operator
  // right (a platform key, never held by a tenant user): tenants see the list only.
  managePermission: 'tenants.manage_modules',
  list: () => planner3dService.listScheduledTasks(),
  run: (key) => planner3dService.runScheduledTask(key),
  errorMessage: planner3dErrorMessage,
};
