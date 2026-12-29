import catalog from './fixtures/catalog.json';
import type { ServerCatalog } from '../dist/index.js';

export const BASE = '/api/shared';

export const WORKFLOW = {
  id: 'wf_example_1',
  name: 'Reply to hello',
  description: '',
  isActive: true,
  publishedVersionId: null,
  triggerType: 'omnichannel.message_received',
  draftDefinition: {
    schemaVersion: 1,
    nodes: [
      {
        id: 'n1',
        kind: 'trigger',
        type: 'omnichannel.message_received',
        config: {},
        position: { x: 0, y: 0 },
      },
    ],
    edges: [],
  },
  createdBy: 'apikey:key_example_1',
  createdAt: '2026-11-04T08:00:00Z',
  updatedAt: '2026-11-04T08:00:00Z',
};

export const RUN = {
  id: 'run_example_1',
  workflowId: WORKFLOW.id,
  status: 'success',
  triggeredBy: 'event',
  actorId: null,
  error: null,
  startedAt: '2026-11-04T08:01:00Z',
  finishedAt: '2026-11-04T08:01:02Z',
  nodes: [{ nodeId: 'n1', nodeType: 'omnichannel.message_received', status: 'success', input: null, output: {}, error: null }],
};

/** A workflow name the fake service refuses with a 422. */
export const REJECTED_NAME = 'Refused by the service';

export interface Call {
  method: string;
  url: string;
  body?: unknown;
  headers: Headers;
}

/** A fetch that answers the shared service's public routes the way a host's
 * forwarding route would, and records every call. */
export function serviceFetch(
  catalogBody: ServerCatalog = catalog as unknown as ServerCatalog,
  stored: typeof WORKFLOW = WORKFLOW,
) {
  const calls: Call[] = [];
  let saved: typeof WORKFLOW = stored;
  const json = (body: unknown, status = 200) =>
    new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const impl = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ method, url, body: init?.body instanceof FormData ? init.body : init?.body ? JSON.parse(String(init.body)) : undefined, headers: new Headers(init?.headers) });
    const path = url.slice(BASE.length).split('?')[0];
    if (path === '/workflows/catalog') return json(catalogBody);
    if (path === '/workflows' && method === 'POST') {
      saved = { ...WORKFLOW, ...JSON.parse(String(init?.body)), updatedAt: '2026-11-04T09:00:00Z' };
      return json(saved, 201);
    }
    if (path === '/workflows' && method === 'GET') return json({ data: [WORKFLOW], nextCursor: null });
    if (path === `/workflows/${WORKFLOW.id}` && method === 'GET') return json(saved);
    if (path === `/workflows/${WORKFLOW.id}` && method === 'PATCH') {
      const sent = JSON.parse(String(init?.body));
      if (sent.name === REJECTED_NAME) {
        return json({ error: { code: 'validation_failed', message: 'The definition is not valid.' } }, 422);
      }
      saved = { ...saved, ...sent, updatedAt: '2026-11-04T09:00:00Z' };
      return json(saved);
    }
    if (path === `/workflows/${WORKFLOW.id}/publish`) {
      if (saved.name === REJECTED_NAME) {
        return json({ error: { code: 'validation_failed', message: 'The definition is not valid.' } }, 422);
      }
      return json({ ...saved, publishedVersionId: 'ver_1' });
    }
    if (path === `/workflows/${WORKFLOW.id}/runs`) return json({ data: [{ ...RUN, nodes: undefined }], nextCursor: null });
    if (path === `/workflows/runs/${RUN.id}`) return json(RUN);
    if (path === '/workflows/files')
      return json({ fileId: 'wff_1', name: 'price-list.pdf', mimeType: 'application/pdf', sizeBytes: 4, kind: 'DOCUMENT' }, 201);
    if (path === '/workflows/validate') return json({ valid: false, issues: [{ code: 'invalid_definition', message: 'Node "n1": channelId is not in this workspace.', nodeId: 'n1', field: 'channelId' }] });
    if (path === '/workflows/missing') return json({ error: { code: 'not_found', message: 'Workflow not found.' } }, 404);
    return json({ error: { code: 'not_found', message: 'unexpected ' + path } }, 404);
  };
  return { fetch: impl as typeof fetch, calls };
}
