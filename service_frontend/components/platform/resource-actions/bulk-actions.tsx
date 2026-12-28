'use client';

import { useRef, useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { toast } from '@/lib/toast';
import { useCan } from '@/hooks/use-can';
import { useDeferredAction } from '@/hooks/use-deferred-action';
import { deferredDoneMessage, entityNoun, presentContinuous } from '@/lib/deferred-verb';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  trackPendingEntities,
  untrackPendingEntities,
} from '@/lib/pending-entity-store';
import type {
  ResourceAction,
  ResourceActionRuntime,
} from '@/components/platform/resource-list/types';
import { ConfirmActionDialog } from './confirm-action-dialog';
import { deferredToast, dismissDeferredToast } from './deferred-toast';
import { runResourceAction } from './run-action';

export interface BulkActionsProps<T> {
  actions: ResourceAction<T>[];
  rows: T[];
  runtime: ResourceActionRuntime;
  /** Called once a deferred action commits, with the ids it acted on. */
  onDeferredCommitted?: (entityIds: string[]) => void;
  /** Row id extractor for a `deferred` action's park - defaults to `row.id`. */
  getEntityId?: (row: T) => string;
}

function defaultEntityId<T>(row: T): string {
  return String((row as { id?: unknown }).id ?? '');
}

/**
 * Bulk toolbar as a single dropdown (plan 02 review) - scales as more bulk
 * actions are added per list. Typed-confirmation actions route through
 * `ConfirmActionDialog` (module uninstall / tenant purge ONLY); every other
 * destructive/reversible bulk action parks ONE deferred row per selected
 * record behind a SINGLE countdown naming the count (D13, AC-DLA-45).
 */
export function BulkActions<T>(props: BulkActionsProps<T>) {
  const [open, setOpen] = useState(false);
  const { visible, run, pending, setPending } = useBulkActionRunner(props);
  const { rows } = props;
  if (!visible.length) return null;

  return (
    <>
      <DropdownMenu open={open} onOpenChange={setOpen}>
        <DropdownMenuTrigger asChild>
          {/* aria-label disambiguates from the per-row "Actions" buttons. */}
          <Button variant="outline" size="sm" aria-label="Bulk actions">
            Actions
            <ChevronDown />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-48">
          {visible.map((action) => {
            const Icon = action.icon;
            return (
              <DropdownMenuItem
                key={action.id}
                disabled={action.isDisabled ? action.isDisabled(rows) : false}
                variant={
                  action.tone === 'destructive' ? 'destructive' : undefined
                }
                onSelect={(e) => {
                  // Same contract as ActionMenu: preventDefault avoids the
                  // Radix dialog race, the explicit close keeps the menu's
                  // overlay from swallowing later clicks (review finding).
                  e.preventDefault();
                  setOpen(false);
                  if (action.confirm) setPending(action);
                  else void run(action);
                }}
              >
                {Icon && <Icon />}
                {typeof action.label === 'function' ? action.label(rows) : action.label}
              </DropdownMenuItem>
            );
          })}
        </DropdownMenuContent>
      </DropdownMenu>

      <ConfirmActionDialog
        pending={pending}
        rows={rows}
        onClose={() => setPending(null)}
        onConfirm={(action) => void run(action)}
      />
    </>
  );
}

/**
 * What a bulk action does when chosen, shared by the bulk menu above and the
 * Foundryx UIUX selection bar (`components/fx/list/fx-selection-bar.tsx`), so
 * the two presentations cannot drift in behaviour: the visible actions for
 * these rows, `run` (deferred park with one countdown, or the action's own
 * `run`), and the confirm dialog's pending action.
 */
export function useBulkActionRunner<T>({
  actions,
  rows,
  runtime,
  getEntityId = defaultEntityId,
  onDeferredCommitted,
}: BulkActionsProps<T>) {
  const [pending, setPending] = useState<ResourceAction<T> | null>(null);
  const { can } = useCan();

  const activeRef = useRef<{
    ids: string[];
    toastId: string | number;
    label: string;
    entityType: string;
    nameOf: (id: string) => string;
  } | null>(null);
  const settleActive = () => {
    const active = activeRef.current;
    if (active) {
      untrackPendingEntities(active.ids);
      dismissDeferredToast(active.toastId);
    }
    activeRef.current = null;
    return active;
  };
  const deferred = useDeferredAction({
    onCommitted: () => {
      const active = settleActive();
      toast.success(
        active ? deferredDoneMessage(active.label, active.entityType, active.ids.length) : 'Done.',
      );
      runtime.reload();
      if (active) onDeferredCommitted?.(active.ids);
    },
    onFailed: (error, detail) => {
      const active = settleActive();
      const failedIds = detail?.failedEntityIds ?? [];
      const doneCount = detail ? detail.total - failedIds.length : 0;
      if (active && detail && doneCount > 0) {
        // Partly refused batch (X6): the rest went through, so say how many
        // and which ones were refused, and show the list as it now is.
        const names = failedIds.map((id) => active.nameOf(id)).join(', ');
        toast.error(
          `${deferredDoneMessage(active.label, active.entityType, doneCount)} Not done for ${names}: ${error || 'The action failed.'}`,
        );
        runtime.reload();
        if (onDeferredCommitted) onDeferredCommitted(active.ids.filter((id) => !failedIds.includes(id)));
        return;
      }
      toast.error(error || 'The action failed.');
    },
    onCancelledElsewhere: () => {
      settleActive();
    },
  });

  const visible = actions.filter(
    (a) =>
      a.surfaces.bulk &&
      (!a.permission || can(a.permission)) &&
      (a.isVisible ? a.isVisible(rows) : true),
  );
  async function run(action: ResourceAction<T>) {
    if (action.deferred) {
      const entityIds = rows.map(getEntityId);
      const label = typeof action.label === 'function' ? action.label(rows) : action.label;
      const entityType = action.deferred.entityType;
      trackPendingEntities(entityIds);
      try {
        const { commitAt, windowSeconds, failedCount, parkedEntityIds: parkedIds } =
          await deferred.start(
            action.deferred.actionKey,
            entityIds.map((id) => ({ entityType, entityId: id })),
            action.deferred.payload?.(rows),
          );
        untrackPendingEntities(entityIds.filter((id) => !parkedIds.includes(id)));
        const toastId = `pending-action-bulk-${Date.now()}`;
        const fxName = action.deferred.fxName;
        const nameOf = (id: string) => {
          const i = entityIds.indexOf(id);
          return (i >= 0 && fxName ? fxName([rows[i]]) : undefined) || '1 more';
        };
        activeRef.current = { ids: parkedIds, toastId, label, entityType, nameOf };
        deferredToast({
          id: toastId,
          verb: presentContinuous(label),
          commitAt,
          windowSeconds,
          count: parkedIds.length > 1 ? parkedIds.length : undefined,
          noun: entityNoun(entityType, parkedIds.length),
          fxName:
            parkedIds.length === 1
              ? action.deferred.fxName?.(rows.filter((_, i) => parkedIds.includes(entityIds[i])))
              : undefined,
          onCancel: () => {
            void deferred.cancel();
            untrackPendingEntities(parkedIds);
            dismissDeferredToast(toastId);
            activeRef.current = null;
          },
        });
        if (failedCount > 0) {
          // Fix round 1 item 3: `start()` used `Promise.allSettled` - the
          // rows that DID park stay tracked above; ONE toast names the rest.
          toast.error(
            `Could not start "${label}" on ${failedCount} of ${entityIds.length} - another action may already be pending on ${failedCount === 1 ? 'it' : 'them'}.`,
          );
        }
      } catch (error) {
        untrackPendingEntities(entityIds);
        toast.error(error instanceof Error ? error.message : 'Could not start that action.');
      }
      return;
    }
    await runResourceAction(action, rows, runtime);
  }

  return { visible, run, pending, setPending };
}
