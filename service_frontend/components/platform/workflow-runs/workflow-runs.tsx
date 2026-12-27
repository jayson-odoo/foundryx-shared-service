'use client';

/**
 * Logs tab (plan sprint-2/08 D16) - n8n-style two-pane: a run list on the LEFT,
 * the selected run's replay canvas + data on the RIGHT. "Debug in editor"
 * (inside the replay) hands the run off to the Editor tab.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { FlaskConical, LoaderCircleIcon } from 'lucide-react';
import type { WorkflowRunDetail, WorkflowRunListItem } from '@/types/workflows';
import { cn } from '@/lib/utils';
import { useBuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { Button } from '@/components/ui/button';
import { PRESSED_CLASS } from '@/components/ui/primitive-classes';
import { Skeleton } from '@/components/ui/skeleton';
import { SearchSelect } from '@/components/platform/search-select';
import { RunReplay } from './run-replay';
import { RunStatusBadge } from './run-status-badge';
import { ClampedText } from '@/components/platform/clamped-text';

const PAGE_SIZE = 25;
const SEGMENTS = [
  { value: 'all', label: 'All runs' },
  { value: 'success', label: 'Success' },
  { value: 'failed', label: 'Failed' },
  { value: 'running', label: 'Running' },
  // Plan 31 S6 (AC-WFP-65) - parked at an Ask a question / Wait / Business
  // hours node, awaiting an answer or a deadline.
  { value: 'waiting', label: 'Waiting' },
  { value: 'pending', label: 'Pending' },
  { value: 'cancelled', label: 'Cancelled' },
];

function formatDuration(ms: number | null): string {
  if (ms == null) return '-';
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

export interface WorkflowRunsProps {
  workflowId: string;
  onDebugInEditor: (runId: string) => void;
  /** Bump to force a reload (e.g. after a manual run). */
  reloadToken?: number;
  /** A run to open first instead of the newest one; read once, on mount. */
  initialRunId?: string;
}

export function WorkflowRuns({
  workflowId,
  onDebugInEditor,
  reloadToken = 0,
  initialRunId,
}: WorkflowRunsProps) {
  const { formatDateTime, workflows: workflowService } = useBuilderAdapter();
  const [rows, setRows] = useState<WorkflowRunListItem[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(0);
  const [loading, setLoading] = useState(true);
  const [segment, setSegment] = useState('all');
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [runDetail, setRunDetail] = useState<WorkflowRunDetail | null>(null);

  // A run named by the host is opened once; later reloads and filter changes
  // go back to selecting the newest run.
  const pendingRunId = useRef(initialRunId);

  const openRun = useCallback((runId: string) => {
    setSelectedRunId(runId);
    workflowService.getRun(runId).then((detail) => setRunDetail(detail));
  }, []);

  // First page (and reset on segment / reload). Paginate - never fetch all runs.
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    workflowService
      .listRuns(workflowId, { page: 0, pageSize: PAGE_SIZE, segment })
      .then((result) => {
        if (cancelled) return;
        setRows(result.data);
        setTotal(result.total);
        setPage(0);
        const requested = pendingRunId.current;
        pendingRunId.current = undefined;
        if (requested) openRun(requested);
        else if (result.data.length) openRun(result.data[0].id);
        else {
          setSelectedRunId(null);
          setRunDetail(null);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [workflowId, segment, reloadToken, openRun]);

  const loadMore = useCallback(() => {
    const next = page + 1;
    setLoading(true);
    workflowService
      .listRuns(workflowId, { page: next, pageSize: PAGE_SIZE, segment })
      .then((result) => {
        setRows((prev) => [...prev, ...result.data]);
        setTotal(result.total);
        setPage(next);
      })
      .finally(() => setLoading(false));
  }, [page, workflowId, segment]);

  return (
    <div
      className="flex flex-col items-stretch gap-4 lg:flex-row lg:items-start"
      data-testid="workflow-runs"
    >
      <aside className="w-full shrink-0 lg:w-72">
        <SearchSelect
          options={SEGMENTS}
          value={segment}
          onChange={setSegment}
          className="mb-2"
          ariaLabel="Filter runs by status"
        />

        <div className="flex max-h-[40vh] min-h-64 flex-col gap-1 overflow-auto rounded-lg border border-border p-1 lg:max-h-[calc(100vh-19rem)] lg:min-h-[420px]">
          {loading && rows.length === 0 && (
            <div className="flex flex-col gap-1.5 p-1" data-testid="run-list-loading">
              {Array.from({ length: 4 }).map((_, index) => (
                <Skeleton key={index} className="h-14 w-full" />
              ))}
            </div>
          )}
          {!loading && rows.length === 0 && (
            <p
              className="px-2 py-6 text-center text-xs text-muted-foreground"
              data-testid="run-list-empty"
            >
              No runs yet. Run the workflow to see executions here.
            </p>
          )}
          {rows.map((run) => (
            <button
              key={run.id}
              type="button"
              data-testid={`run-row-${run.id}`}
              onClick={() => openRun(run.id)}
              className={cn(
                PRESSED_CLASS,
                'flex flex-col gap-1 rounded-md border px-2.5 py-2 text-left transition-colors',
                selectedRunId === run.id
                  ? 'border-primary bg-accent'
                  : 'border-transparent hover:bg-accent/50',
              )}
            >
              <div className="flex items-center justify-between gap-2">
                <RunStatusBadge status={run.status} size="sm" />
                <span className="text-2xs text-muted-foreground">
                  {formatDuration(run.durationMs)}
                </span>
              </div>
              <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                <span>
                  {run.startedAt ? formatDateTime(run.startedAt) : '-'}
                </span>
                {run.isTest && <FlaskConical className="size-3" />}
              </div>
              {(run.contactName || run.channelName) && (
                <div className="text-xs text-foreground" data-testid="run-row-contact">
                  <ClampedText
                    text={[run.contactName, run.channelName].filter(Boolean).join(' · ')}
                    lines={1}
                  />
                </div>
              )}
              {run.startedByName && (
                <div className="text-2xs text-muted-foreground">
                  <ClampedText text={`Started by ${run.startedByName}`} lines={1} />
                </div>
              )}
              {run.stopReason && (
                <div className="text-2xs text-muted-foreground">
                  <ClampedText text={run.stopReason} lines={2} />
                </div>
              )}
              {run.correlationKey && (
                <div className="font-mono text-2xs text-muted-foreground">
                  <ClampedText text={run.correlationKey} lines={1} />
                </div>
              )}
            </button>
          ))}
          {rows.length < total && (
            <Button
              variant="ghost"
              size="sm"
              className="mt-1"
              disabled={loading}
              onClick={loadMore}
              data-testid="runs-load-more"
            >
              {loading ? <LoaderCircleIcon className="size-4 animate-spin" /> : `Load more (${total - rows.length})`}
            </Button>
          )}
        </div>
      </aside>

      <div className="min-w-0 flex-1">
        {runDetail ? (
          <RunReplay run={runDetail} onDebugInEditor={onDebugInEditor} />
        ) : (
          <div className="flex min-h-64 items-center justify-center rounded-lg border border-dashed border-border text-sm text-muted-foreground lg:h-[calc(100vh-23rem)] lg:min-h-[420px]">
            {rows.length ? 'Select a run to view it.' : 'No runs yet.'}
          </div>
        )}
      </div>
    </div>
  );
}
