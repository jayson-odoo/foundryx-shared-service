'use client';

import { useCallback, useMemo } from 'react';
import Link from 'next/link';
import { Box, Download, Info, LoaderCircleIcon } from 'lucide-react';
import { useForm } from 'react-hook-form';
import { Container } from '@/components/common/container';
import { Button } from '@/components/ui/button';
import { Form } from '@/components/ui/form';
import { Badge } from '@/components/ui/badge';
import { ResourceForm, type ResourceFormConfig } from '@/components/platform/resource-form';
import { FormRow } from '@/components/platform/resource-form/form-row';
import { StatusBadge } from '@/components/platform/status-badge';
import { ClampedText } from '@/components/platform/clamped-text';
import { AttachmentThumbs } from '@/components/platform/attachment-preview/attachment-thumbs';
import { useDownloads } from '@/components/platform/document-drive/downloads-manager';
import { useDatetime } from '@/hooks/use-datetime';
import {
  usePlanner3dFileFetcher,
  usePlanner3dFileLink,
  usePlanner3dJob,
  usePlanner3dJobAt,
} from '@/hooks/use-planner3d';
import type { IdeaAttachment } from '@/types/ideation';
import {
  PLANNER3D_JOB_KIND_LABELS,
  type Planner3dJobDetail,
  type Planner3dJobFile,
  type Planner3dJobScope,
} from '@/types/planner3d';
import { cancelJobActions } from './job-actions';
import {
  JOBS_PATH,
  PLANNER3D_JOB_STATUS,
  engineLabel,
  formatBytes,
  formatDuration,
  formatUsd,
  jobDetailHref,
} from './job-format';

const THUMB_SUFFIX = '?variant=thumb';

/** The job's input photos in the shared thumbnail strip + lightbox. */
function InputPhotos({ scope, job }: { scope: Planner3dJobScope; job: Planner3dJobDetail }) {
  const fetchFile = usePlanner3dFileFetcher(scope, job.id);
  const { requestFile } = useDownloads();
  const attachments = useMemo<IdeaAttachment[]>(
    () =>
      job.inputs.map((f) => ({
        id: f.name,
        kind: f.mime.startsWith('image/') ? 'image' : 'file',
        name: f.name,
        url: '',
        sizeBytes: f.size,
        contentPath: f.name,
      })),
    [job.inputs],
  );
  const fetchContent = useCallback(
    (a: IdeaAttachment) => {
      const path = a.contentPath ?? a.name;
      const thumb = path.endsWith(THUMB_SUFFIX);
      return fetchFile(thumb ? path.slice(0, -THUMB_SUFFIX.length) : path, thumb);
    },
    [fetchFile],
  );
  // Download goes through My downloads (owner rule, 2 Dec). An input photo never
  // gets a bearer-less link, so its bytes come through the authed route.
  const onDownload = useCallback(
    (a: IdeaAttachment) =>
      requestFile({
        key: `planner3d:${job.id}:in:${a.name}`,
        filename: a.name,
        resolve: async () => URL.createObjectURL(await fetchFile(a.name, false)),
      }),
    [requestFile, fetchFile, job.id],
  );
  if (attachments.length === 0) return <span className="text-sm text-muted-foreground">-</span>;
  return <AttachmentThumbs attachments={attachments} fetchContent={fetchContent} onDownload={onDownload} />;
}

/** Result files (candidate models, renders, exports), one line each. */
function ResultFiles({ scope, job }: { scope: Planner3dJobScope; job: Planner3dJobDetail }) {
  const { open } = usePlanner3dFileLink(scope, job.id);
  const { requestFile } = useDownloads();
  // Download goes through My downloads (owner rule, 2 Dec): the file is added
  // there and the drawer opens; its Download fetches a fresh signed link.
  const download = useCallback(
    (file: Planner3dJobFile) =>
      requestFile({
        key: `planner3d:${job.id}:out:${file.name}`,
        filename: file.name,
        resolve: () => open(file.name),
      }),
    [requestFile, open, job.id],
  );
  if (job.outputs.length === 0) return <span className="text-sm text-muted-foreground">-</span>;
  return (
    <ul className="flex flex-col divide-y rounded-md border" data-testid="planner3d-job-outputs">
      {job.outputs.map((f) => (
        <li key={f.name} className="flex items-center gap-3 px-3 py-2">
          <Box className="size-4 shrink-0 text-muted-foreground" aria-hidden />
          <ClampedText text={f.name} lines={1} className="min-w-0 flex-1 text-sm font-medium" />
          {f.approved && <Badge variant="success" appearance="light" size="sm">Approved</Badge>}
          <span className="hidden w-20 text-right text-sm text-muted-foreground sm:inline">{formatBytes(f.size)}</span>
          {job.kind === 'model' && (
            <span className="hidden w-20 text-right text-sm text-muted-foreground sm:inline">US$ {formatUsd(f.costUsd)}</span>
          )}
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => download(f)}
            aria-label={`Download ${f.name}`}
          >
            <Download className="size-4" />
            Download
          </Button>
        </li>
      ))}
    </ul>
  );
}

function dims(job: Planner3dJobDetail): string {
  const d = job.dimensionsMm;
  if (!d) return '-';
  return `${d.length} x ${d.width} x ${d.height}`;
}

/**
 * Detail of one 3D Planner job (SS-PLANNER3D-JOBS-LIST): Overview
 * (timeline, caller, cost, error) + Files (input photos, result files opened
 * through a fresh signed link). Prev/next follows the list's filtered order.
 */
export function JobDetailView({ scope, jobId }: { scope: Planner3dJobScope; jobId: string }) {
  const { job, loading, error, reload } = usePlanner3dJob(scope, jobId);
  const { formatDmyDateTime } = useDatetime();
  const form = useForm({ mode: 'onTouched' });
  const listPath = JOBS_PATH[scope];

  const fetchRecordAt = usePlanner3dJobAt(scope);
  const buildRecordHref = useCallback(
    (recordId: string, ctx: string, index: number) => jobDetailHref(scope, recordId, { ctx, index }),
    [scope],
  );

  const config = useMemo<ResourceFormConfig<Planner3dJobDetail> | null>(() => {
    if (!job) return null;
    const date = (iso: string | null) => (iso ? formatDmyDateTime(iso) : '-');
    const kind = PLANNER3D_JOB_KIND_LABELS[job.kind] ?? job.kind;
    const title = job.productCode ? `${kind} job ${job.productCode}` : `${kind} job`;
    return {
      breadcrumb: [
        { label: scope === 'platform' ? 'Platform' : '3D Planner' },
        { label: scope === 'platform' ? '3D Planner jobs' : 'Jobs', href: listPath },
        { label: title },
      ],
      backHref: listPath,
      title,
      entityNoun: 'job',
      subtitle: (
        <span className="flex items-center gap-2">
          <StatusBadge status={job.status} registry={PLANNER3D_JOB_STATUS} size="sm" />
          {scope === 'platform' && job.tenantName && <span>{job.tenantName}</span>}
        </span>
      ),
      tabs: [
        {
          id: 'overview',
          label: 'Overview',
          icon: Info,
          render: () => (
            <div className="flex flex-col py-2">
              {scope === 'platform' && <FormRow label="Tenant">{job.tenantName ?? '-'}</FormRow>}
              <FormRow label="Kind">{kind}</FormRow>
              <FormRow label="Engine">{engineLabel(job.engine)}</FormRow>
              <FormRow label="Product">{job.productCode ?? '-'}</FormRow>
              {job.company && <FormRow label="Company">{job.company}</FormRow>}
              <FormRow label="Dimensions (mm)">{dims(job)}</FormRow>
              <FormRow label="Submitted by">{job.submittedBy ?? '-'}</FormRow>
              <FormRow label="Created">{date(job.createdAt)}</FormRow>
              <FormRow label="Started">{date(job.startedAt)}</FormRow>
              <FormRow label="Finished">{date(job.finishedAt)}</FormRow>
              <FormRow label="Duration">{formatDuration(job.durationSeconds)}</FormRow>
              <FormRow label="Retries">{String(job.attempts)}</FormRow>
              <FormRow label="Compute time">{formatDuration(job.computeSeconds)}</FormRow>
              <FormRow label="Cost (US$, kept candidates)">{formatUsd(job.costUsd)}</FormRow>
              {job.kind === 'model' && (
                <FormRow label="Candidates">{job.candidates === null ? '-' : String(job.candidates)}</FormRow>
              )}
              {job.error && (
                <FormRow label="Error">
                  <pre
                    data-testid="planner3d-job-error"
                    className="whitespace-pre-wrap rounded-md bg-destructive/5 px-3 py-2 font-mono text-xs text-destructive"
                  >
                    {job.error.message ? `${job.error.code}: ${job.error.message}` : job.error.code}
                  </pre>
                </FormRow>
              )}
            </div>
          ),
        },
        {
          id: 'files',
          label: 'Files',
          icon: Box,
          render: () => (
            <div className="flex flex-col py-2">
              <FormRow label="Input photos">
                <InputPhotos scope={scope} job={job} />
              </FormRow>
              <FormRow label={job.kind === 'model' ? 'Candidate models' : 'Results'}>
                <ResultFiles scope={scope} job={job} />
              </FormRow>
            </div>
          ),
        },
      ],
      initialTabId: 'overview',
      actions: cancelJobActions<Planner3dJobDetail>(scope),
      actionRows: [job],
      editable: false,
      isDirty: false,
      onSave: () => true,
      onCancel: reload,
      onReload: reload,
      recordNav: { fetchAt: fetchRecordAt, buildHref: buildRecordHref },
    };
  }, [job, scope, listPath, formatDmyDateTime, reload, fetchRecordAt, buildRecordHref]);

  if (loading && !job) {
    return (
      <Container width="fluid">
        <div className="flex items-center justify-center py-24 text-muted-foreground">
          <LoaderCircleIcon className="size-6 animate-spin" />
        </div>
      </Container>
    );
  }

  if (error) {
    return (
      <Container width="fluid">
        <div className="flex flex-col items-center gap-3 py-24 text-center">
          <p className="text-sm font-medium">{error}</p>
          <Button variant="outline" size="sm" onClick={reload}>
            Try again
          </Button>
        </div>
      </Container>
    );
  }

  if (!job || !config) {
    return (
      <Container width="fluid">
        <div className="flex flex-col items-center gap-3 py-24 text-center">
          <p className="text-sm font-medium">Job not found.</p>
          <Button variant="outline" size="sm" asChild>
            <Link href={listPath}>Back to jobs</Link>
          </Button>
        </div>
      </Container>
    );
  }

  return (
    <Container width="fluid">
      <Form {...form}>
        <ResourceForm config={config} />
      </Form>
    </Container>
  );
}
