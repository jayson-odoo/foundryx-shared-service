/**
 * The node drawer after the workflow builder feedback of 23 Dec 2026: a
 * condition lists every field its trigger sends, a node name takes spaces, and
 * Update contact field lists the host's own fields with New custom field.
 */
import { useState } from 'react';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type {
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowNode,
  WorkflowNodeConfig,
} from '@/types/workflows';
import { TooltipProvider } from '@/components/ui/tooltip';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import type { HostContactField } from './builder-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const WORKSPACE = 'ws-sales';
const METADATA: WorkflowMetadata = {
  entities: [],
  omnichannelWorkspaces: [
    {
      id: WORKSPACE,
      name: 'Sales',
      contactTags: [],
      contactFields: [
        { key: 'ss_only', label: 'Workspace field', type: 'text' as never },
      ],
      lifecycleStages: [],
      closeReasons: [],
      members: [],
      templates: [],
    },
  ],
};

const opened: WorkflowNode = {
  id: 'trg',
  kind: 'trigger',
  type: 'omnichannel.conversation_opened',
  config: { workspaceId: WORKSPACE },
  position: { x: 0, y: 0 },
};
const condition: WorkflowNode = {
  id: 'if1',
  kind: 'if',
  type: 'if',
  config: {},
  position: { x: 0, y: 160 },
};
const updateField: WorkflowNode = {
  id: 'upd',
  kind: 'action',
  type: 'omnichannel.update_field',
  config: { workspaceId: WORKSPACE, contactId: '{{ trigger.contact.id }}' },
  position: { x: 0, y: 320 },
};

/** The drawer over a doc it edits, as the canvas holds it. */
function Editable({
  start,
  nodeId,
}: {
  start: WorkflowDefinition;
  nodeId: string;
}) {
  const [doc, setDoc] = useState(start);
  const node = doc.nodes.find((n) => n.id === nodeId) ?? null;
  const onConfigChange = (id: string, patch: WorkflowNodeConfig) =>
    setDoc((d) => ({
      ...d,
      nodes: d.nodes.map((n) =>
        n.id === id ? { ...n, config: { ...n.config, ...patch } } : n,
      ),
    }));
  // The app shell provides the tooltip context the rule builder's buttons use.
  return (
    <TooltipProvider>
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        onConfigChange={onConfigChange}
        onDelete={vi.fn()}
      />
      <output data-testid="config">{JSON.stringify(node?.config ?? {})}</output>
    </TooltipProvider>
  );
}

const config = () =>
  JSON.parse(screen.getByTestId('config').textContent ?? '{}');

describe('NodeConfigDrawer - builder feedback', () => {
  it("lists the trigger's own fields in a condition, beside the acting user", async () => {
    const user = userEvent.setup();
    const doc: WorkflowDefinition = {
      schemaVersion: 2,
      nodes: [opened, condition],
      edges: [{ id: 'e1', source: 'trg', target: 'if1' }],
    };
    renderWithAdapter(<Editable start={doc} nodeId="if1" />);

    await user.click(screen.getByRole('button', { name: /add condition/i }));
    await user.click(screen.getByLabelText('Fact'));
    const list = await screen.findByRole('listbox');
    for (const label of [
      'Actor name',
      'Actor email',
      'Contact · name',
      'Contact · phone',
      'Conversation id',
      'Is reopen',
      'Channel id',
    ]) {
      expect(within(list).getByText(label)).toBeInTheDocument();
    }
  });

  it('keeps the spaces typed into a node name', async () => {
    const user = userEvent.setup();
    const doc: WorkflowDefinition = {
      schemaVersion: 2,
      nodes: [opened, condition],
      edges: [],
    };
    renderWithAdapter(<Editable start={doc} nodeId="if1" />);

    const name = screen.getByLabelText('Node name');
    await user.clear(name);
    await user.type(name, 'If got hi');

    expect(name).toHaveValue('If got hi');
    expect(config().name).toBe('If got hi');
  });

  it("lists the host's contact fields and makes a new custom field from the typed name", async () => {
    const user = userEvent.setup();
    const hostFields: HostContactField[] = [
      { key: 'ecohub:contact:full_name', label: 'Full name', group: 'Contact' },
      { key: 'ecohub:lead:budget_amount', label: 'Budget', group: 'Lead' },
      {
        key: 'ecohub:custom:41',
        label: 'Preferred colour',
        group: 'Custom fields',
      },
    ];
    const onAddField = vi.fn(async (label: string) => ({
      key: 'ecohub:custom:42',
      label,
      group: 'Custom fields',
    }));
    const doc: WorkflowDefinition = {
      schemaVersion: 2,
      nodes: [opened, updateField],
      edges: [],
    };
    renderWithAdapter(<Editable start={doc} nodeId="upd" />, {
      contactFields: { list: async () => hostFields, onAddField },
    });

    const field = screen.getByLabelText('Field');
    await waitFor(() => expect(field).toBeEnabled());
    await user.click(field);
    const list = await screen.findByRole('listbox');
    expect(within(list).getByText('Contact')).toBeInTheDocument();
    expect(within(list).getByText('Preferred colour')).toBeInTheDocument();
    expect(within(list).queryByText('Workspace field')).not.toBeInTheDocument();

    await user.click(within(list).getByText('Budget'));
    expect(config().fieldKey).toBe('ecohub:lead:budget_amount');

    await user.click(screen.getByLabelText('Field'));
    await user.type(
      screen.getByPlaceholderText('Search fields…'),
      'Move-in date',
    );
    await user.click(
      await screen.findByText('New custom field "Move-in date"'),
    );

    expect(onAddField).toHaveBeenCalledWith('Move-in date');
    await waitFor(() => expect(config().fieldKey).toBe('ecohub:custom:42'));
    expect(screen.getByLabelText('Field')).toHaveTextContent('Move-in date');
  });

  it("keeps the workspace's own fields when the host lists none", async () => {
    const user = userEvent.setup();
    const doc: WorkflowDefinition = {
      schemaVersion: 2,
      nodes: [opened, updateField],
      edges: [],
    };
    renderWithAdapter(<Editable start={doc} nodeId="upd" />);

    await user.click(screen.getByLabelText('Field'));
    expect(
      within(await screen.findByRole('listbox')).getByText('Workspace field'),
    ).toBeInTheDocument();
  });
});
