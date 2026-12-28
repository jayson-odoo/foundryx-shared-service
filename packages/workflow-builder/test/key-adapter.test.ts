import { describe, expect, it } from 'vitest';
import { createKeyAdapter, mapCatalog } from '../dist/index.js';
import { BASE, REJECTED_NAME, RUN, WORKFLOW, serviceFetch } from './helpers';

describe('key adapter', () => {
  it('sends each call to the host-given base path and never adds a workspace key', async () => {
    const { fetch, calls } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch, headers: { 'X-Host-Session': 's1' } });

    await adapter.catalog();
    await adapter.workflows.list();
    await adapter.workflows.get(WORKFLOW.id);
    await adapter.workflows.update(WORKFLOW.id, { name: 'Renamed', expectedUpdatedAt: WORKFLOW.updatedAt });
    await adapter.workflows.publish(WORKFLOW.id);

    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      `GET ${BASE}/workflows/catalog`,
      `GET ${BASE}/workflows?limit=50`,
      `GET ${BASE}/workflows/${WORKFLOW.id}`,
      `PATCH ${BASE}/workflows/${WORKFLOW.id}`,
      `POST ${BASE}/workflows/${WORKFLOW.id}/publish`,
    ]);
    expect(calls[3].body).toEqual({ name: 'Renamed', expectedUpdatedAt: WORKFLOW.updatedAt });
    for (const c of calls) {
      expect(c.headers.get('X-Host-Session')).toBe('s1');
      expect(c.headers.get('Authorization')).toBeNull();
    }
  });

  it('reads a run list page and a run with its graph in the editor shapes', async () => {
    const { fetch } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    const page = await adapter.workflows.listRuns(WORKFLOW.id, { page: 0, pageSize: 25, segment: 'all' });
    expect((page.data as { id: string }[]).map((r) => r.id)).toEqual([RUN.id]);
    expect(page.data[0]).toMatchObject({ status: 'success', durationMs: 2000, triggeredBy: 'event' });

    const detail = (await adapter.workflows.getRun(RUN.id)) as { nodes: { nodeId: string }[]; definition: { nodes: unknown[] } };
    expect(detail.nodes.map((n) => n.nodeId)).toEqual(['n1']);
    expect(detail.definition.nodes).toHaveLength(1);
  });

  it('uploads a step file as a multipart form to the host path', async () => {
    const { fetch, calls } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    const stored = await adapter.files!.upload(new File(['%PDF'], 'price-list.pdf'));
    expect(stored).toMatchObject({ fileId: 'wff_1', kind: 'DOCUMENT' });
    expect(`${calls[0].method} ${calls[0].url}`).toBe(`POST ${BASE}/workflows/files`);
    expect(((calls[0].body as FormData).get('file') as File).name).toBe('price-list.pdf');
    // fetch writes the multipart boundary itself.
    expect(calls[0].headers.get('Content-Type')).toBeNull();
  });

  it('reports a missing run as null and any other failure as a typed error', async () => {
    const { fetch } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    await expect(adapter.workflows.get('missing')).rejects.toMatchObject({ name: 'SharedServiceError', status: 404 });
    expect(await adapter.workflows.getRun('nope')).toBeNull();
  });

  it('turns a 422 answer into a typed error that carries the service message', async () => {
    const { fetch } = serviceFetch();
    const adapter = createKeyAdapter({ basePath: BASE, fetch });
    await expect(adapter.workflows.update(WORKFLOW.id, { name: REJECTED_NAME })).rejects.toMatchObject({
      name: 'SharedServiceError',
      status: 422,
      body: { error: { message: 'The definition is not valid.' } },
    });
  });
});

describe('catalog mapping', () => {
  // ecohub-nextjs #1487: a host must not keep offering the steps Update tags replaced.
  it('marks a replaced step, so the palette leaves it out where the server has the new one', () => {
    const node = (type: string) => ({ type, kind: 'action', label: type, description: '', fields: [], outputs: [] });
    const { entries } = mapCatalog({
      workspaceId: 'ws1',
      nodes: [node('omnichannel.add_tag'), node('omnichannel.remove_tag'), node('omnichannel.update_tags')],
      options: {},
    } as never);

    const replaced = (entries as { replacedBy?: string }[]).map((e) => e.replacedBy);
    expect(replaced).toEqual(['omnichannel.update_tags', 'omnichannel.update_tags', undefined]);
  });
});
