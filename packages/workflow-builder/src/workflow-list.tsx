import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useBuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { BuilderRoot } from './root';
import type { PackageWorkflow, WorkflowBuilderAdapter } from './types';

export interface WorkflowListProps {
  adapter: WorkflowBuilderAdapter;
  /** Open a workflow, or `null` to start a new one. */
  onOpen: (workflowId: string | null) => void;
  /** Hides the built-in heading and New workflow button. */
  hideToolbar?: boolean;
  /** Shown in place of the built-in "No workflows yet." line. */
  emptyState?: ReactNode;
  className?: string;
}

function ListBody({ onOpen, hideToolbar, emptyState }: Pick<WorkflowListProps, 'onOpen' | 'hideToolbar' | 'emptyState'>) {
  const adapter = useBuilderAdapter() as unknown as WorkflowBuilderAdapter;
  const [rows, setRows] = useState<PackageWorkflow[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [state, setState] = useState<'loading' | 'ready' | 'error'>('loading');

  const load = useCallback(
    (cursor: string | null) => {
      adapter.workflows
        .list(cursor)
        .then((page) => {
          setRows((prev) => (cursor ? [...prev, ...page.data] : page.data));
          setNext(page.nextCursor);
          setState('ready');
        })
        .catch(() => setState('error'));
    },
    [adapter],
  );
  useEffect(() => load(null), [load]);

  return (
    <div className="flex flex-col gap-4" data-testid="workflow-list">
      {!hideToolbar && (
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-lg font-semibold">Workflows</h2>
          <Button onClick={() => onOpen(null)}>New workflow</Button>
        </div>
      )}
      {state === 'loading' && <Skeleton className="h-16 w-full" />}
      {state === 'error' && (
        <Alert variant="destructive">
          <AlertDescription>The workflows could not be loaded.</AlertDescription>
        </Alert>
      )}
      {state === 'ready' && rows.length === 0 &&
        (emptyState ?? <p className="text-sm text-muted-foreground">No workflows yet.</p>)}
      <ul className="flex flex-col gap-2">
        {rows.map((w) => (
          <li key={w.id}>
            <button
              type="button"
              onClick={() => onOpen(w.id)}
              className="flex w-full items-center justify-between gap-3 rounded-lg border border-border p-3 text-left hover:bg-muted/50"
            >
              <span className="min-w-0">
                <span className="block truncate text-sm font-medium">{w.name}</span>
                <span className="block truncate text-xs text-muted-foreground">
                  {w.triggerType ?? 'No trigger'} · updated {adapter.formatDateTime(w.updatedAt)}
                </span>
              </span>
              <span className="flex shrink-0 gap-1">
                <Badge variant={w.publishedVersionId ? 'success' : 'secondary'}>
                  {w.publishedVersionId ? 'Published' : 'Draft'}
                </Badge>
                {!w.isActive && <Badge variant="secondary">Inactive</Badge>}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {next && (
        <Button variant="outline" onClick={() => load(next)}>
          Load more
        </Button>
      )}
    </div>
  );
}

export function WorkflowList({ adapter, onOpen, className, hideToolbar, emptyState }: WorkflowListProps) {
  return (
    <BuilderRoot adapter={adapter} className={className}>
      <ListBody onOpen={onOpen} hideToolbar={hideToolbar} emptyState={emptyState} />
    </BuilderRoot>
  );
}
