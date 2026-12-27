import { createTransport, SharedServiceError, type TransportOptions } from '@foundryx/shared-service-client';
import type { ListQuery } from '@/types/resource';
import { holdsReadableToken } from '@/lib/secret-headers';
import type {
  WorkflowDefinition,
  WorkflowRunDetail,
  WorkflowRunListItem,
  WorkflowRunStatus,
  WorkflowRunTrigger,
} from '@/types/workflows';
import type { PackageWorkflow, WorkflowBuilderAdapter, WorkflowPage, ServerCatalog } from './types';

export interface KeyAdapterOptions extends TransportOptions {
  /** IANA time zone for displayed times; the browser's when omitted. */
  timeZone?: string;
  /** Module keys the host has installed. Omitted: every module counts as active. */
  activeModules?: readonly string[];
}

const RUN_PAGE_LIMIT = 100;
const TRIGGERS: readonly string[] = ['manual', 'schedule', 'event'];

interface PublicRun {
  id: string;
  workflowId: string;
  status: WorkflowRunStatus;
  triggeredBy: string;
  actorId: string | null;
  /** Version 4: the colleague who ran it from a chat. */
  startedByName?: string | null;
  contactName?: string | null;
  channelName?: string | null;
  stopReason?: string | null;
  error: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  nodes?: Array<{
    nodeId: string;
    nodeType: string;
    status: string;
    input: Record<string, unknown> | null;
    output: Record<string, unknown> | null;
    error: string | null;
    visit?: number;
  }>;
}

function mapRun(run: PublicRun): WorkflowRunListItem {
  const started = run.startedAt ? Date.parse(run.startedAt) : NaN;
  const finished = run.finishedAt ? Date.parse(run.finishedAt) : NaN;
  return {
    id: run.id,
    status: run.status,
    triggeredBy: (TRIGGERS.includes(run.triggeredBy) ? run.triggeredBy : 'event') as WorkflowRunTrigger,
    isTest: false,
    actorName: run.startedByName ?? run.actorId ?? '',
    startedAt: run.startedAt,
    finishedAt: run.finishedAt,
    durationMs: Number.isFinite(started) && Number.isFinite(finished) ? finished - started : null,
    versionNumber: 0,
    correlationKey: null,
    error: run.error,
    createdAt: run.startedAt ?? '',
    pausedNodeId: null,
    contactName: run.contactName ?? null,
    channelName: run.channelName ?? null,
    startedByName: run.startedByName ?? null,
    stopReason: run.stopReason ?? null,
  };
}

function formatter(timeZone?: string) {
  return (iso: string | null | undefined): string => {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return '';
    return d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short', timeZone });
  };
}

/**
 * The adapter for a host that reaches the shared service through its own
 * forwarding route (`basePath`), as the "Install in a host" steps describe:
 * every call goes to `<basePath>/workflows...`, which the host forwards to
 * `/api/v1/omnichannel/workflows...` with its organisation's key. The package
 * never holds the key.
 */
export function createKeyAdapter(options: KeyAdapterOptions): WorkflowBuilderAdapter {
  const transport = createTransport(options);
  // Run pages come by cursor, so a page is reachable only from the one before
  // it: remember the cursor the newest page answered with, per workflow.
  const nextRunCursor = new Map<string, string | null>();

  async function listRuns(workflowId: string, query: ListQuery) {
    const size = Math.min(query.pageSize, RUN_PAGE_LIMIT);
    const cursor = query.page === 0 ? undefined : nextRunCursor.get(workflowId);
    let data: PublicRun[] = [];
    let nextCursor: string | null = null;
    if (query.page === 0 || cursor) {
      const res: { data: PublicRun[]; nextCursor: string | null } = await transport.request(
        'GET',
        `/workflows/${encodeURIComponent(workflowId)}/runs` as never,
        { query: { limit: size, cursor: cursor ?? undefined } },
      );
      data = res.data;
      nextCursor = res.nextCursor;
      nextRunCursor.set(workflowId, nextCursor);
    }
    const segment = query.segment && query.segment !== 'all' ? query.segment : null;
    const rows = data.filter((r) => !segment || r.status === segment).map(mapRun);
    return {
      data: rows,
      total: query.page * size + rows.length + (nextCursor ? 1 : 0),
      page: query.page,
    };
  }

  async function getRun(runId: string): Promise<WorkflowRunDetail | null> {
    let run: PublicRun;
    try {
      run = await transport.request('GET', `/workflows/runs/${encodeURIComponent(runId)}` as never);
    } catch (e) {
      if (e instanceof SharedServiceError && e.status === 404) return null;
      throw e;
    }
    // The public run carries no graph; the replay draws the workflow's own
    // current draft, which is the graph the run executed unless it was edited since.
    let definition: WorkflowDefinition = { schemaVersion: 1, nodes: [], edges: [] };
    try {
      const wf: PackageWorkflow = await transport.request('GET', `/workflows/${encodeURIComponent(run.workflowId)}` as never);
      definition = wf.draftDefinition;
    } catch {
      // The run is still readable without its graph.
    }
    return {
      ...mapRun(run),
      definition,
      triggerPayload: {},
      nodes: (run.nodes ?? []).map((n) => ({
        nodeId: n.nodeId,
        nodeType: n.nodeType,
        status: n.status as WorkflowRunDetail['nodes'][number]['status'],
        inputJson: n.input,
        outputJson: n.output,
        error: n.error,
        visit: n.visit,
        startedAt: null,
        finishedAt: null,
      })),
    };
  }

  const id = (workflowId: string) => encodeURIComponent(workflowId);
  const active = options.activeModules;

  return {
    workflows: {
      listRuns,
      getRun,
      list: (cursor) =>
        transport.request<WorkflowPage>('GET', '/workflows' as never, { query: { limit: 50, cursor: cursor ?? undefined } }),
      get: (wid) => transport.request<PackageWorkflow>('GET', `/workflows/${id(wid)}` as never),
      create: (input) => transport.request<PackageWorkflow>('POST', '/workflows' as never, { body: input }),
      update: (wid, input) => transport.request<PackageWorkflow>('PATCH', `/workflows/${id(wid)}` as never, { body: input }),
      archive: async (wid) => {
        await transport.request('DELETE', `/workflows/${id(wid)}` as never);
      },
      validate: (draftDefinition) => transport.request('POST', '/workflows/validate' as never, { body: { draftDefinition } }),
      publish: (wid) => transport.request<PackageWorkflow>('POST', `/workflows/${id(wid)}/publish` as never),
      unpublish: (wid) => transport.request<PackageWorkflow>('POST', `/workflows/${id(wid)}/unpublish` as never),
      setActive: (wid, isActive) =>
        transport.request<PackageWorkflow>('PUT', `/workflows/${id(wid)}/active` as never, { body: { isActive } }),
    },
    // Email templates are not part of the key's public routes: the email node
    // is not offered to a key, so these answer nothing rather than fail.
    templates: {
      getTemplate: async () => null,
      listContexts: async () => [],
      preview: async () => ({ subject: '', html: '', text: '' }),
    },
    tags: {
      create: (name) => transport.request<{ id: string; name: string }>('POST', '/contact-tags' as never, { body: { name } }),
    },
    incomingWebhook: {
      get: (wid) => transport.request('GET', `/workflows/${id(wid)}/incoming-webhook` as never),
      newSecret: (wid) => transport.request('POST', `/workflows/${id(wid)}/incoming-webhook/secret` as never),
    },
    files: {
      upload: (file) => {
        const body = new FormData();
        body.append('file', file);
        return transport.request('POST', '/workflows/files' as never, { body });
      },
    },
    secrets: {
      create: (input) => transport.request('POST', '/workflows/secrets' as never, { body: input }),
      replace: (secretId, input) =>
        transport.request('PUT', `/workflows/secrets/${encodeURIComponent(secretId)}` as never, {
          body: input,
        }),
      // The list already carries each definition; no other route is needed.
      readableTokens: async () => {
        const found: { id: string; name: string }[] = [];
        let cursor: string | undefined;
        do {
          const page = await transport.request<{
            data: { id: string; name: string; draftDefinition: WorkflowDefinition }[];
            nextCursor: string | null;
          }>('GET', '/workflows', { query: { limit: 50, cursor } });
          for (const w of page.data) {
            if (holdsReadableToken(w.draftDefinition)) found.push({ id: w.id, name: w.name });
          }
          cursor = page.nextCursor ?? undefined;
        } while (cursor);
        return found;
      },
    },
    isModuleActive: (key) => (active ? active.includes(key) : true),
    formatDateTime: formatter(options.timeZone),
    catalog: () => transport.request<ServerCatalog>('GET', '/workflows/catalog' as never),
  };
}
