/**
 * The grace window without the dashboard's server: a destructive action waits
 * here for its window, then calls the adapter that was in use when it was
 * started. Leaving the page before the window closes means it never happens.
 */
import type { PendingActionsService } from '@/services/pending-actions-service';
import type { PendingAction, PendingActionOutcome } from '@/types/pending-actions';
import { leadCaptureErrorMessage } from '../lib/errors';
import type { LeadCaptureAdapter } from '../types';

const WINDOW_SECONDS = 10;

const ACTIONS: Record<string, (adapter: LeadCaptureAdapter, id: string) => Promise<unknown>> = {
  'lead_capture_sources.disconnect': (adapter, id) => adapter.disconnect(id),
  'lead_capture_receivers.remove': async (adapter, id) => adapter.receivers?.remove([id]),
  'lead_capture_fields.reset': (adapter) => adapter.saveFields([]),
};

interface Parked {
  row: PendingAction | null;
  outcome: PendingActionOutcome | null;
  timer: ReturnType<typeof setTimeout>;
}

const parked = new Map<string, Parked>();
let current: LeadCaptureAdapter | undefined;
let nextId = 1;

export function setPendingAdapter(adapter: LeadCaptureAdapter | undefined): void {
  current = adapter;
}

const keyOf = (entityType: string, entityId: string) => `${entityType}:${entityId}`;

function settle(entry: Parked, status: 'committed' | 'cancelled' | 'failed', errorText: string | null = null) {
  if (!entry.row) return;
  entry.outcome = { id: entry.row.id, actionKey: entry.row.actionKey, status, errorText, endedAt: new Date().toISOString() };
  entry.row = null;
}

export const pendingActionsService: PendingActionsService = {
  async park(actionKey, entityType, entityId) {
    const adapter = current;
    const run = ACTIONS[actionKey];
    if (!adapter || !run) throw new Error('This action is not available here.');
    const key = keyOf(entityType, entityId);
    if (parked.get(key)?.row) throw new Error('This is already under way.');
    const id = `local-${nextId++}`;
    const commitAt = new Date(Date.now() + WINDOW_SECONDS * 1000).toISOString();
    const entry: Parked = {
      row: {
        id,
        actionKey,
        entityType,
        entityId,
        commitAt,
        windowSeconds: WINDOW_SECONDS,
        requestedById: null,
        requestedByName: null,
        status: 'pending',
      },
      outcome: null,
      timer: setTimeout(async () => {
        if (!entry.row) return;
        entry.row = { ...entry.row, status: 'committing' };
        try {
          await run(adapter, entityId);
          settle(entry, 'committed');
        } catch (err) {
          settle(entry, 'failed', leadCaptureErrorMessage(err, 'The action failed.'));
        }
      }, WINDOW_SECONDS * 1000),
    };
    parked.set(key, entry);
    return { id, commitAt, windowSeconds: WINDOW_SECONDS };
  },
  async cancel(id) {
    const entry = [...parked.values()].find((p) => p.row?.id === id);
    if (!entry || entry.row?.status !== 'pending') throw new Error('It is too late to cancel.');
    clearTimeout(entry.timer);
    settle(entry, 'cancelled');
    return { id, status: 'cancelled' };
  },
  async current(entityType, entityId) {
    const entry = parked.get(keyOf(entityType, entityId));
    return { pending: entry?.row ?? null, lastOutcome: entry?.outcome ?? null };
  },
};
