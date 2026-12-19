import { useCallback, useEffect, useMemo, useState } from 'react';
import { WorkflowCanvas } from '@/components/platform/workflow-canvas';
import { useBuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import { WorkflowRuns } from '@/components/platform/workflow-runs';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { SharedServiceError } from '@foundryx/shared-service-client';
import type { WorkflowDefinition } from '@/types/workflows';
import { withKeyWorkspace, withoutKeyWorkspace } from './catalog';
import { BuilderRoot } from './root';
import type { DefinitionIssue, PackageWorkflow, WorkflowBuilderAdapter } from './types';
import { useServerCatalog } from './use-catalog';

export interface WorkflowEditorProps {
  adapter: WorkflowBuilderAdapter;
  /** The workflow to edit, or `null` for a new one. */
  workflowId: string | null;
  /** Called with the new id once a new workflow is first saved. */
  onSaved?: (workflowId: string) => void;
  /** Called after an archive, and from the back button. */
  onBack?: () => void;
  className?: string;
}

const EMPTY: WorkflowDefinition = { schemaVersion: 1, nodes: [], edges: [] };

function errorText(e: unknown): string {
  if (e instanceof SharedServiceError) {
    const body = e.body as { error?: { message?: string }; message?: string } | undefined;
    return body?.error?.message ?? body?.message ?? `The shared service answered ${e.status}.`;
  }
  return 'The request failed.';
}

function EditorBody({ workflowId, onSaved, onBack }: Omit<WorkflowEditorProps, 'adapter' | 'className'>) {
  const adapter = useBuilderAdapter() as WorkflowBuilderAdapter;
  const catalog = useServerCatalog();
  const [workflow, setWorkflow] = useState<PackageWorkflow | null>(null);
  const [name, setName] = useState('');
  const [doc, setDoc] = useState<WorkflowDefinition>(EMPTY);
  const [dirty, setDirty] = useState(false);
  const [tab, setTab] = useState<'editor' | 'runs'>('editor');
  const [message, setMessage] = useState<string | null>(null);
  const [issues, setIssues] = useState<DefinitionIssue[]>([]);
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(workflowId === null);

  const adopt = useCallback((w: PackageWorkflow) => {
    setWorkflow(w);
    setName(w.name);
    setDoc(withKeyWorkspace(w.draftDefinition));
    setDirty(false);
  }, []);

  useEffect(() => {
    if (workflowId === null) return;
    let cancelled = false;
    adapter.workflows
      .get(workflowId)
      .then((w) => {
        if (cancelled) return;
        adopt(w);
        setLoaded(true);
      })
      .catch((e) => {
        if (!cancelled) setMessage(errorText(e));
      });
    return () => {
      cancelled = true;
    };
  }, [adapter, workflowId, adopt]);

  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setMessage(null);
    try {
      await action();
    } catch (e) {
      setMessage(errorText(e));
    } finally {
      setBusy(false);
    }
  }, []);

  const save = useCallback(
    () =>
      run(async () => {
        const draftDefinition = withoutKeyWorkspace(doc);
        const saved = workflow
          ? await adapter.workflows.update(workflow.id, {
              name,
              draftDefinition,
              expectedUpdatedAt: workflow.updatedAt,
            })
          : await adapter.workflows.create({ name: name.trim() || 'Untitled workflow', draftDefinition });
        adopt(saved);
        if (!workflow) onSaved?.(saved.id);
      }),
    [adapter, adopt, doc, name, onSaved, run, workflow],
  );

  const validate = () =>
    run(async () => {
      const res = await adapter.workflows.validate(withoutKeyWorkspace(doc));
      setIssues(res.issues);
      setMessage(res.valid ? 'The workflow is valid.' : null);
    });

  const publish = () =>
    run(async () => {
      let current = workflow;
      if (dirty || !current) {
        const draftDefinition = withoutKeyWorkspace(doc);
        current = current
          ? await adapter.workflows.update(current.id, { name, draftDefinition, expectedUpdatedAt: current.updatedAt })
          : await adapter.workflows.create({ name: name.trim() || 'Untitled workflow', draftDefinition });
        if (!workflow) onSaved?.(current.id);
      }
      adopt(await adapter.workflows.publish(current.id));
    });

  const unpublish = () =>
    run(async () => {
      if (workflow) adopt(await adapter.workflows.unpublish(workflow.id));
    });

  const archive = () =>
    run(async () => {
      if (!workflow) return;
      await adapter.workflows.archive(workflow.id);
      onBack?.();
    });

  const ready = catalog.status === 'ready' && loaded;
  const mapped = catalog.status === 'ready' ? catalog.catalog : null;
  const published = Boolean(workflow?.publishedVersionId);
  const titleBadge = useMemo(
    () => (published ? <Badge variant="success">Published</Badge> : <Badge variant="secondary">Draft</Badge>),
    [published],
  );

  if (catalog.status === 'error') {
    return (
      <Alert variant="destructive">
        <AlertDescription>The node catalog could not be loaded.</AlertDescription>
      </Alert>
    );
  }

  return (
    <div className="flex flex-col gap-4" data-testid="workflow-editor">
      <div className="flex flex-wrap items-center gap-2">
        {onBack && (
          <Button variant="outline" onClick={onBack}>
            Back
          </Button>
        )}
        <Input
          aria-label="Workflow name"
          className="max-w-sm"
          value={name}
          placeholder="Workflow name"
          onChange={(e) => {
            setName(e.target.value);
            setDirty(true);
          }}
        />
        {titleBadge}
        <div className="ms-auto flex flex-wrap gap-2">
          <Button variant="outline" disabled={busy || !ready} onClick={validate}>
            Validate
          </Button>
          <Button variant="outline" disabled={busy || !ready || !dirty} onClick={save}>
            Save
          </Button>
          {published ? (
            <Button variant="outline" disabled={busy} onClick={unpublish}>
              Unpublish
            </Button>
          ) : null}
          <Button disabled={busy || !ready} onClick={publish}>
            {published ? 'Publish changes' : 'Publish'}
          </Button>
          {workflow && (
            <Button variant="destructive" appearance="ghost" disabled={busy} onClick={archive}>
              Archive
            </Button>
          )}
        </div>
      </div>

      {message && (
        <Alert variant="info">
          <AlertDescription>{message}</AlertDescription>
        </Alert>
      )}
      {issues.length > 0 && (
        <Alert variant="warning" data-testid="definition-issues">
          <AlertDescription>
            <ul className="list-disc ps-4">
              {issues.map((i, n) => (
                <li key={`${i.nodeId ?? 'definition'}-${n}`}>{i.message}</li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}

      {workflow && (
        <div className="flex gap-2" role="tablist">
          <Button variant={tab === 'editor' ? 'primary' : 'outline'} onClick={() => setTab('editor')}>
            Editor
          </Button>
          <Button variant={tab === 'runs' ? 'primary' : 'outline'} onClick={() => setTab('runs')}>
            Runs
          </Button>
        </div>
      )}

      {!ready || !mapped ? (
        <Skeleton className="h-96 w-full" />
      ) : tab === 'runs' && workflow ? (
        <WorkflowRuns workflowId={workflow.id} onDebugInEditor={() => setTab('editor')} />
      ) : (
        <WorkflowCanvas
          doc={doc}
          onChange={(next) => {
            setDoc(next);
            setDirty(true);
          }}
          editing
          templateOptions={mapped.templateOptions}
          metadata={mapped.metadata}
          canCode={false}
          canHttp
          currentWorkflowId={workflow?.id}
        />
      )}
    </div>
  );
}

export function WorkflowEditor({ adapter, className, ...rest }: WorkflowEditorProps) {
  return (
    <BuilderRoot adapter={adapter} className={className}>
      <EditorBody key={rest.workflowId ?? 'new'} {...rest} />
    </BuilderRoot>
  );
}
