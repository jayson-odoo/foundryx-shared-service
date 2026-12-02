'use client';

import { use, useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { LoaderCircle } from 'lucide-react';
import { PageHeader } from '@/components/platform/page-header';
import { Container } from '@/components/common/container';
import { Card, CardContent, CardHeader, CardHeading, CardTitle } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { Badge } from '@/components/ui/badge';
import { Progress } from '@/components/ui/progress';
import { Skeleton } from '@/components/ui/skeleton';
import { ActionMenu } from '@/components/platform/resource-actions/action-menu';
import { ClampedText } from '@/components/platform/clamped-text';
import {
  JOB_STATUS_LABEL,
  JOB_STATUS_TONE,
  JOB_PROGRESS_INDICATOR,
  jobLabel,
  jobProgress,
} from '@/components/platform/jobs-drawer';
import { useDatetime } from '@/hooks/use-datetime';
import { jobsService } from '@/services/jobs-service';
import { JOB_IN_FLIGHT, type Job, type JobFailure, type JobLogEntry } from '@/types/jobs';
import { useJobActions } from '../use-job-actions';
import { FailedAssetsCard } from './failed-assets-card';
import { useFx } from '@/hooks/use-fx';
import { FxJobDetail } from './fx-job-detail';

const POLL_MS = 3000;

/** `/jobs/[id]` detail (sprint-4/10 AC-10-19) - job facts, progress, result
 * failures (for a migration), and the state-aware Abort/Retry/Complete actions.
 * Polls while the job is in flight. */
export default function JobDetailPage(props: { params: Promise<{ id: string }> }) {
  // Foundryx UIUX: the job's page with its red action following its state
  // (Stop while it runs, Try again when it failed); same requests and polling.
  return useFx() ? <FxJobDetail {...props} /> : <JobDetailPageLegacy {...props} />;
}

function JobDetailPageLegacy({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { formatDateTime } = useDatetime();
  const actions = useJobActions();
  const [job, setJob] = useState<Job | null>(null);
  const [notFound, setNotFound] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refresh = useCallback(async () => {
    try {
      setJob(await jobsService.getJob(id));
    } catch {
      setNotFound(true);
    }
  }, [id]);

  useEffect(() => {
    let active = true;
    const tick = async () => {
      if (!active) return;
      await refresh();
      if (!active) return;
      setJob((cur) => {
        if (cur && JOB_IN_FLIGHT.has(cur.status)) {
          timer.current = setTimeout(tick, POLL_MS);
        }
        return cur;
      });
    };
    void tick();
    return () => {
      active = false;
      if (timer.current) clearTimeout(timer.current);
    };
  }, [refresh]);

  if (notFound) {
    return (
      <Container width="fluid">
        <div className="flex flex-col items-center gap-3 py-24 text-center">
          <p className="text-sm font-medium">Job not found.</p>
          <Button variant="outline" size="sm" asChild>
            <Link href="/jobs">Back to jobs</Link>
          </Button>
        </div>
      </Container>
    );
  }

  if (!job) {
    return (
      <Container width="fluid">
        <Skeleton className="h-64 w-full" />
      </Container>
    );
  }

  const failures = (job.result?.failures as JobFailure[] | undefined) ?? [];
  const shown = jobProgress(job);
  const payload = job.payload ?? {};
  const logs: JobLogEntry[] = job.logs ?? [];

  return (
    <Container width="fluid">
      <PageHeader
        title={jobLabel(job)}
        description={
          <div className="flex items-center gap-2">
            <Badge variant={JOB_STATUS_TONE[job.status]} appearance="light">
              {JOB_STATUS_LABEL[job.status]}
            </Badge>
            {JOB_IN_FLIGHT.has(job.status) && (
              <LoaderCircle className="text-muted-foreground size-4 animate-spin" />
            )}
          </div>
        }
        actions={
          <ActionMenu
            actions={actions}
            rows={[job]}
            runtime={{ reload: () => void refresh() }}
            surface="form"
          />
        }
      />

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardHeading>
              <CardTitle>Progress</CardTitle>
            </CardHeading>
          </CardHeader>
          <CardContent className="space-y-4">
            {job.progressTotal > 0 ? (
              <>
                <Progress
                  value={shown.pct}
                  indicatorClassName={JOB_PROGRESS_INDICATOR[shown.tone]}
                />
                <div className="flex flex-wrap gap-2">
                  <Badge variant="secondary" appearance="light">
                    {shown.done}/{shown.total} copied
                  </Badge>
                  {job.progressFailed > 0 && (
                    <Badge variant="destructive" appearance="light">
                      {job.progressFailed} failed
                    </Badge>
                  )}
                </div>
              </>
            ) : (
              <p className="text-muted-foreground text-sm">Not started yet.</p>
            )}
            {job.error && (
              <ClampedText text={job.error} lines={3} className="text-destructive text-sm" />
            )}
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardHeading>
              <CardTitle>Details</CardTitle>
            </CardHeading>
          </CardHeader>
          <CardContent className="space-y-2 text-sm">
            <Row label="Type" value={jobLabel(job)} />
            <Row label="Status" value={JOB_STATUS_LABEL[job.status]} />
            <Row label="Started" value={job.startedAt ? formatDateTime(job.startedAt) : '-'} />
            <Row label="Finished" value={job.finishedAt ? formatDateTime(job.finishedAt) : '-'} />
            {typeof payload.toConnectionId === 'string' && (
              <Row label="New connection" value={payload.toConnectionId} mono />
            )}
            {typeof payload.fromConnectionId === 'string' && (
              <Row label="Old connection" value={payload.fromConnectionId} mono />
            )}
          </CardContent>
        </Card>
      </div>

      <Card className="mt-5">
        <CardHeader>
          <CardHeading>
            <CardTitle>Logs</CardTitle>
          </CardHeading>
        </CardHeader>
        <CardContent>
          {logs.length === 0 ? (
            <p className="text-muted-foreground text-sm">No log entries yet.</p>
          ) : (
            <ul className="space-y-1.5 font-mono text-xs">
              {logs.map((entry, i) => (
                <li key={i} className="flex flex-wrap gap-x-2 gap-y-0.5">
                  <span className="text-muted-foreground shrink-0">
                    {formatDateTime(entry.ts)}
                  </span>
                  <span
                    className={
                      entry.level === 'error'
                        ? 'text-destructive shrink-0 uppercase'
                        : entry.level === 'warning'
                          ? 'shrink-0 uppercase text-amber-600'
                          : 'text-muted-foreground shrink-0 uppercase'
                    }
                  >
                    {entry.level}
                  </span>
                  <span className="min-w-0 break-words">{entry.message}</span>
                </li>
              ))}
            </ul>
          )}
        </CardContent>
      </Card>

      {failures.length > 0 && <FailedAssetsCard failures={failures} />}
    </Container>
  );
}

function Row({ label, value, mono }: { label: string; value: string; mono?: boolean }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1">
      <span className="text-muted-foreground">{label}</span>
      <span className={mono ? 'truncate font-mono text-xs' : 'font-medium'}>{value}</span>
    </div>
  );
}
