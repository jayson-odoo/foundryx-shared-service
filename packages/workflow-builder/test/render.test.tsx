import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { WorkflowBuilder, WorkflowEditor, WorkflowList, createKeyAdapter } from '../dist/index.js';
import type { ServerCatalog } from '../dist/index.js';
import catalog from './fixtures/catalog.json';
import { BASE, REJECTED_NAME, RUN, WORKFLOW, serviceFetch } from './helpers';

const NEW_TYPE = {
  type: 'demo.zebra_stamp',
  kind: 'action',
  label: 'Zebra stamp',
  description: 'A node type only this server knows.',
  fields: [{ key: 'stampText', label: 'Stamp text', type: 'text', required: true, options: null, showWhen: null, mergeable: false }],
  outputs: [],
};

const SERVED = catalog as unknown as ServerCatalog;

/** The saved workflow with extra nodes after its trigger. */
function withNodes(...nodes: Array<{ id: string; kind: string; type: string; config: Record<string, unknown> }>) {
  return {
    ...WORKFLOW,
    draftDefinition: {
      ...WORKFLOW.draftDefinition,
      nodes: [
        ...WORKFLOW.draftDefinition.nodes,
        ...nodes.map((n, i) => ({ ...n, position: { x: 0, y: 160 * (i + 1) } })),
      ],
    },
  };
}

/** The saved workflow with a condition right after its trigger. */
function withCondition() {
  const stored = withNodes({ id: 'n2', kind: 'if', type: 'if', config: {} });
  return {
    ...stored,
    draftDefinition: { ...stored.draftDefinition, edges: [{ id: 'e1', source: 'n1', target: 'n2' }] as never[] },
  };
}

async function openEditor(served: ServerCatalog, stored?: typeof WORKFLOW) {
  const { fetch, calls } = serviceFetch(served, stored);
  render(<WorkflowBuilder adapter={createKeyAdapter({ basePath: BASE, fetch })} />);
  fireEvent.click(await screen.findByText(WORKFLOW.name));
  await screen.findByTestId('node-palette');
  return calls;
}

function paletteSearch(text: string) {
  fireEvent.change(screen.getByTestId('palette-search'), { target: { value: text } });
}

describe('built workflow builder against a captured catalog', () => {
  it('lists workflows, then opens the editor with the server catalog in the palette', async () => {
    const calls = await openEditor(catalog as unknown as ServerCatalog);
    expect(calls.some((c) => c.url === `${BASE}/workflows/catalog`)).toBe(true);

    paletteSearch('Incoming omnichannel message');
    expect(within(screen.getByTestId('node-palette')).getByText('Incoming omnichannel message')).toBeInTheDocument();
    paletteSearch('Business hours');
    expect(within(screen.getByTestId('node-palette')).getByText('Business hours')).toBeInTheDocument();
  });

  it('shows a node type that only the server lists, with no package release', async () => {
    await openEditor({ ...(catalog as unknown as ServerCatalog), nodes: [...(catalog as unknown as ServerCatalog).nodes, NEW_TYPE] });
    paletteSearch('Zebra');
    expect(within(screen.getByTestId('node-palette')).getByText('Zebra stamp')).toBeInTheDocument();
  });

  it('omits a node type the server does not list', async () => {
    const nodes = (catalog as unknown as ServerCatalog).nodes.filter((n) => n.type !== 'omnichannel.wait');
    await openEditor({ ...(catalog as unknown as ServerCatalog), nodes });
    paletteSearch('Wait');
    await waitFor(() => expect(within(screen.getByTestId('node-palette')).queryByText('Wait')).not.toBeInTheDocument());
  });

  it('draws the workflow from its saved definition and lists its runs', async () => {
    await openEditor(catalog as unknown as ServerCatalog);
    expect(await screen.findByTestId('workflow-node-n1')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
    expect(await screen.findByTestId('run-row-run_example_1')).toBeInTheDocument();
  });

  it('shows a catalog failure instead of a blank page', async () => {
    const { fetch } = serviceFetch();
    const failing = (async (input: RequestInfo | URL, init?: RequestInit) =>
      String(input).endsWith('/workflows/catalog') ? new Response('{}', { status: 502 }) : fetch(input, init)) as typeof globalThis.fetch;
    render(<WorkflowBuilder adapter={createKeyAdapter({ basePath: BASE, fetch: failing })} />);
    fireEvent.click(await screen.findByText(WORKFLOW.name));
    expect(await screen.findByText('The node catalog could not be loaded.')).toBeInTheDocument();
  });

  it('names the key workspace on an action that needs one when saving, which the server never stamps', async () => {
    const stored = withNodes({ id: 'n2', kind: 'action', type: 'omnichannel.add_tag', config: {} });
    const calls = await openEditor(SERVED, stored);
    fireEvent.change(screen.getByLabelText('Workflow name'), { target: { value: 'Renamed' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PATCH')).toBe(true));
    const sent = calls.find((c) => c.method === 'PATCH')!.body as { draftDefinition: { nodes: Array<{ id: string; config: Record<string, unknown> }> } };
    const byId = Object.fromEntries(sent.draftDefinition.nodes.map((n) => [n.id, n.config]));
    expect(byId.n2.workspaceId).toBe(SERVED.workspaceId);
    expect(byId.n1.workspaceId).toBeUndefined();
  });

  it('keeps the tag picker usable on a saved node that names the real workspace', async () => {
    const withTag = { ...SERVED, options: { ...SERVED.options, contactTags: [{ id: 'tag_vip', name: 'VIP' }] } };
    const stored = withNodes({
      id: 'n2',
      kind: 'action',
      type: 'omnichannel.add_tag',
      config: { workspaceId: SERVED.workspaceId, contactId: '{{trigger.contact.id}}' },
    });
    await openEditor(withTag, stored);
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    const tag = await screen.findByRole('combobox', { name: 'Tag' });
    expect(tag).not.toBeDisabled();
  });

  // Workflow builder feedback of 23 Dec 2026: a condition offered only the
  // two actor fields, and adding one threw on a host with no tooltip provider.
  it("adds a condition with no host tooltip provider and offers the trigger's own fields", async () => {
    const stored = withCondition();
    await openEditor(SERVED, stored);
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    fireEvent.click(await screen.findByRole('button', { name: /add condition/i }));
    fireEvent.click(await screen.findByRole('combobox', { name: 'Fact' }));
    const list = await screen.findByRole('listbox');
    expect(within(list).getByText('Actor email')).toBeInTheDocument();
    expect(within(list).getByText('Contact · phone')).toBeInTheDocument();
  });

  // Workflow builder feedback of 23 Dec 2026: inside a host page area with
  // `container-type` (EcoHub's), the field dropdown opened away from its field.
  it("opens dropdowns in a themed layer on the page body, outside the host's page area", async () => {
    const stored = withCondition();
    const { fetch } = serviceFetch(SERVED, stored);
    render(
      <div className="dark" data-fx="on" data-testid="host-page" style={{ containerType: 'inline-size' }}>
        <WorkflowEditor adapter={createKeyAdapter({ basePath: BASE, fetch })} workflowId={WORKFLOW.id} />
      </div>,
    );
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    fireEvent.click(await screen.findByRole('button', { name: /add condition/i }));
    fireEvent.click(await screen.findByRole('combobox', { name: 'Fact' }));
    const list = await screen.findByRole('listbox');

    const layer = list.closest('[data-wfb-layer]') as HTMLElement;
    expect(layer.parentElement).toBe(document.body);
    expect(screen.getByTestId('host-page').contains(list)).toBe(false);
    expect(layer).toHaveClass('fx-wfb', 'dark');
    expect(layer).toHaveAttribute('data-fx', 'on');
  });

  // Workflow builder feedback of 24 Dec 2026: on the Runs tab inside EcoHub's
  // page area, the All runs list opened away from its picker.
  it("opens the Runs tab's All runs list in the layer on the page body", async () => {
    const { fetch } = serviceFetch(SERVED);
    render(
      <div data-testid="host-page" style={{ containerType: 'inline-size' }}>
        <WorkflowEditor adapter={createKeyAdapter({ basePath: BASE, fetch })} workflowId={WORKFLOW.id} initialView="runs" />
      </div>,
    );
    fireEvent.click(await screen.findByRole('combobox', { name: 'Filter runs by status' }));
    const list = await screen.findByRole('listbox');
    expect(within(list).getByText('Waiting')).toBeInTheDocument();
    expect(list.closest('[data-wfb-layer]')?.parentElement).toBe(document.body);
    expect(screen.getByTestId('host-page').contains(list)).toBe(false);
  });

  // Same feedback: the tooltips the builder draws moved with the host's page
  // area the same way its dropdowns did.
  it('shows tooltips in the layer on the page body, outside the host page area', async () => {
    const stored = withCondition();
    const { fetch } = serviceFetch(SERVED, stored);
    render(
      <div data-testid="host-page" style={{ containerType: 'inline-size' }}>
        <WorkflowEditor adapter={createKeyAdapter({ basePath: BASE, fetch })} workflowId={WORKFLOW.id} />
      </div>,
    );
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    fireEvent.click(await screen.findByRole('button', { name: /add condition/i }));
    fireEvent.focus(await screen.findByRole('button', { name: 'Compare to field' }));
    const tip = await screen.findByRole('tooltip');
    expect(tip).toHaveTextContent(/Compare with another field/);
    expect(tip.closest('[data-wfb-layer]')?.parentElement).toBe(document.body);
    expect(screen.getByTestId('host-page').contains(tip)).toBe(false);
  });

  it("lists the host's own contact fields on Update contact field", async () => {
    const stored = withNodes({
      id: 'n2',
      kind: 'action',
      type: 'omnichannel.update_field',
      config: { workspaceId: SERVED.workspaceId, contactId: '{{trigger.contact.id}}' },
    });
    const { fetch } = serviceFetch(SERVED, stored);
    const adapter = {
      ...createKeyAdapter({ basePath: BASE, fetch }),
      contactFields: { list: async () => [{ key: 'ecohub:custom:41', label: 'Preferred colour', group: 'Custom fields' }] },
    };
    render(<WorkflowEditor adapter={adapter} workflowId={WORKFLOW.id} />);
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    const field = await screen.findByRole('combobox', { name: 'Field' });
    await waitFor(() => expect(field).not.toBeDisabled());
    fireEvent.click(field);
    expect(within(await screen.findByRole('listbox')).getByText('Preferred colour')).toBeInTheDocument();
  });

  it("picks Assign to's person from the host's staff", async () => {
    const assign = {
      type: 'omnichannel.assign_to',
      kind: 'action',
      label: 'Assign to',
      description: 'Ask the host app to assign the chat.',
      fields: [{ key: 'staffId', label: 'Person', type: 'hostStaff', required: true, options: null, showWhen: null, mergeable: false }],
      outputs: [{ key: 'assigned', label: 'Was anyone assigned' }],
    };
    const stored = withNodes({ id: 'n2', kind: 'action', type: 'omnichannel.assign_to', config: {} });
    const { fetch } = serviceFetch({ ...SERVED, nodes: [...SERVED.nodes, assign] }, stored);
    const adapter = {
      ...createKeyAdapter({ basePath: BASE, fetch }),
      staff: { list: async () => [{ id: 'user_a', name: 'Aina' }] },
    };
    render(<WorkflowEditor adapter={adapter} workflowId={WORKFLOW.id} />);
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    const person = await screen.findByRole('combobox', { name: 'Person' });
    await waitFor(() => expect(person).not.toBeDisabled());
    fireEvent.click(person);
    expect(within(await screen.findByRole('listbox')).getByText('Aina')).toBeInTheDocument();
  });

  it("picks Assign to's AI agent from the host's agents", async () => {
    const shown = { field: 'mode', value: 'ai_agent' };
    const assign = {
      type: 'omnichannel.assign_to',
      kind: 'action',
      label: 'Assign to',
      description: 'Ask the host app to assign the chat.',
      fields: [
        { key: 'mode', label: 'Assign to', type: 'select', required: true, options: [{ value: 'user', label: 'A named person' }, { value: 'ai_agent', label: 'An AI agent' }], showWhen: null, mergeable: false },
        { key: 'agentId', label: 'AI agent', type: 'hostAiAgent', required: true, options: null, showWhen: shown, mergeable: false },
        { key: 'alsoFromPerson', label: 'Also when a person has this chat', type: 'boolean', required: false, options: null, showWhen: shown, mergeable: false },
      ],
      outputs: [{ key: 'whyNot', label: 'Why not' }],
    };
    const stored = withNodes({ id: 'n2', kind: 'action', type: 'omnichannel.assign_to', config: { mode: 'ai_agent' } });
    const { fetch } = serviceFetch({ ...SERVED, nodes: [...SERVED.nodes, assign] }, stored);
    const adapter = {
      ...createKeyAdapter({ basePath: BASE, fetch }),
      staff: { list: async () => [{ id: 'user_a', name: 'Aina' }] },
      aiAgents: { help: 'Only agents that are switched on.', list: async () => [{ id: 'agent_1', name: 'Sales helper' }] },
    };
    render(<WorkflowEditor adapter={adapter} workflowId={WORKFLOW.id} />);
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    const agent = await screen.findByRole('combobox', { name: 'AI agent' });
    await waitFor(() => expect(agent).not.toBeDisabled());
    expect(agent).toHaveAccessibleDescription('Only agents that are switched on.');
    fireEvent.click(agent);
    expect(within(await screen.findByRole('listbox')).getByText('Sales helper')).toBeInTheDocument();
    expect(screen.getByLabelText('Also when a person has this chat')).not.toBeChecked();
  });

  it('offers the entity the server lists on the entity shortcut trigger', async () => {
    const stored = withNodes({
      id: 'n2',
      kind: 'trigger',
      type: 'entity.shortcut',
      config: { entityType: 'omnichannel_contact' },
    });
    await openEditor(SERVED, { ...stored, draftDefinition: { ...stored.draftDefinition, nodes: stored.draftDefinition.nodes.slice(1) } });
    fireEvent.click(await screen.findByTestId('workflow-node-n2'));
    const entity = await screen.findByRole('combobox', { name: 'Entity' });
    expect(entity).toHaveTextContent('Contact');
  });

  it('shows a refused save with the service message', async () => {
    await openEditor(SERVED);
    fireEvent.change(screen.getByLabelText('Workflow name'), { target: { value: REJECTED_NAME } });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('The definition is not valid.')).toBeInTheDocument();
  });

  it('keeps a new workflow open after its first save, so a refused publish is still shown', async () => {
    const { fetch } = serviceFetch();
    render(<WorkflowBuilder adapter={createKeyAdapter({ basePath: BASE, fetch })} />);
    fireEvent.click(await screen.findByRole('button', { name: 'New workflow' }));
    await screen.findByTestId('node-palette');
    fireEvent.change(screen.getByLabelText('Workflow name'), { target: { value: REJECTED_NAME } });
    fireEvent.click(screen.getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('The definition is not valid.')).toBeInTheDocument();
    expect(screen.getByLabelText('Workflow name')).toHaveValue(REJECTED_NAME);
    expect(screen.getByRole('button', { name: 'Runs' })).toBeInTheDocument();
  });

  it('tells the host about a new workflow even when its first publish is refused', async () => {
    const { fetch } = serviceFetch();
    const onSaved = vi.fn();
    render(<WorkflowEditor adapter={createKeyAdapter({ basePath: BASE, fetch })} workflowId={null} onSaved={onSaved} />);
    await screen.findByTestId('node-palette');
    fireEvent.change(screen.getByLabelText('Workflow name'), { target: { value: REJECTED_NAME } });
    fireEvent.click(screen.getByRole('button', { name: 'Publish' }));
    expect(await screen.findByText('The definition is not valid.')).toBeInTheDocument();
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onSaved).toHaveBeenCalledWith(WORKFLOW.id);
  });

  it('opens a run into its replay with the nodes it ran', async () => {
    await openEditor(SERVED);
    fireEvent.click(screen.getByRole('button', { name: 'Runs' }));
    fireEvent.click(await screen.findByTestId('run-row-run_example_1'));
    expect(await screen.findByTestId('run-replay')).toBeInTheDocument();
  });
});

describe('host options', () => {
  it('hides the built-in toolbar and reports state and actions to the host', async () => {
    const { fetch, calls } = serviceFetch();
    const onStateChange = vi.fn();
    const onPublished = vi.fn();
    const actionsRef = { current: null as null | { publish(): Promise<void>; setName(n: string): void } };
    render(
      <WorkflowEditor
        adapter={createKeyAdapter({ basePath: BASE, fetch })}
        workflowId={WORKFLOW.id}
        hideToolbar
        onStateChange={onStateChange}
        actionsRef={actionsRef as never}
        onPublished={onPublished}
      />,
    );
    await screen.findByTestId('node-palette');
    expect(screen.queryByLabelText('Workflow name')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Publish' })).not.toBeInTheDocument();
    // The state is reported just after the palette is drawn.
    await waitFor(() =>
      expect(onStateChange).toHaveBeenLastCalledWith(
        expect.objectContaining({ workflowId: WORKFLOW.id, name: WORKFLOW.name, dirty: false, published: false, saving: false, ready: true }),
      ),
    );

    await act(async () => {
      actionsRef.current!.setName('Renamed');
    });
    expect(onStateChange).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true, name: 'Renamed' }));
    await act(async () => {
      await actionsRef.current!.publish();
    });
    expect(calls.some((c) => c.url.endsWith('/publish'))).toBe(true);
    expect(onPublished).toHaveBeenCalledWith(expect.objectContaining({ publishedVersionId: 'ver_1' }));
    expect(onStateChange).toHaveBeenLastCalledWith(expect.objectContaining({ published: true, dirty: false }));
  });

  it('opens on the Runs view with the given run selected', async () => {
    const { fetch, calls } = serviceFetch();
    render(
      <WorkflowEditor
        adapter={createKeyAdapter({ basePath: BASE, fetch })}
        workflowId={WORKFLOW.id}
        hideToolbar
        hideTabs
        initialView="runs"
        initialRunId={RUN.id}
      />,
    );
    expect(await screen.findByTestId('run-replay')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Editor' })).not.toBeInTheDocument();
    expect(calls.some((c) => c.url === `${BASE}/workflows/runs/${RUN.id}`)).toBe(true);
  });

  it('shows the host empty state in the list and hides its toolbar', async () => {
    const { fetch } = serviceFetch();
    const base = fetch;
    const empty = (async (i: RequestInfo | URL, init?: RequestInit) =>
      String(i).split('?')[0] === `${BASE}/workflows` && (init?.method ?? 'GET') === 'GET'
        ? new Response(JSON.stringify({ data: [], nextCursor: null }), { status: 200, headers: { 'Content-Type': 'application/json' } })
        : base(i, init)) as typeof globalThis.fetch;
    render(
      <WorkflowList
        adapter={createKeyAdapter({ basePath: BASE, fetch: empty })}
        onOpen={() => {}}
        hideToolbar
        emptyState={<p>Start with a template</p>}
      />,
    );
    expect(await screen.findByText('Start with a template')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New workflow' })).not.toBeInTheDocument();
    expect(screen.queryByText('No workflows yet.')).not.toBeInTheDocument();
  });
});
