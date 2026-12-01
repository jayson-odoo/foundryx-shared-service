'use client';

import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '@/lib/api-client';
import type { ScheduledTaskSource } from '@/components/platform/scheduled-tasks';
import { planner3dService } from '@/services/planner3d-service';
import type {
  Planner3dEvent,
  Planner3dKeyCreated,
  Planner3dReceiverCreated,
  Planner3dSettings,
  Planner3dSettingsUpdate,
} from '@/types/planner3d';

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

/** 3D Planner scheduled tasks (Claude 3D models, webhook retries) for the shared Scheduled tasks dialog. */
export const PLANNER3D_TASK_SOURCE: ScheduledTaskSource = {
  viewKey: 'planner3d.scheduled-tasks',
  managePermission: 'planner3d.settings.manage',
  list: () => planner3dService.listScheduledTasks(),
  run: (key) => planner3dService.runScheduledTask(key),
  errorMessage: planner3dErrorMessage,
};
