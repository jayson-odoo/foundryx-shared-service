/**
 * Condition reads the customer's current data (ecohub-nextjs #1475): the
 * Contact group joins the facts of a Condition step, with the host's own people
 * and fields when the host can be asked for them.
 */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { TooltipsProvider } from '@/providers/tooltips-provider';
import type { RuleGroup } from '@/types/rules';
import type {
  WorkflowContactFact,
  WorkflowDefinition,
  WorkflowMetadata,
} from '@/types/workflows';
import type { BuilderAdapter } from './builder-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const SS_FACTS: WorkflowContactFact[] = [
  {
    key: 'contact.tags',
    label: 'Tags',
    type: 'list',
    options: [{ value: 'tg1', label: 'VIP' }],
  },
  { key: 'contact.lastMessageAt', label: "Customer's last message", type: 'date' },
  { key: 'contact.field.budget', label: 'Workspace budget', type: 'number' },
];
const HOST_FACTS: WorkflowContactFact[] = [
  ...SS_FACTS,
  { key: 'contact.assigned', label: 'Assigned', type: 'boolean' },
  { key: 'contact.assigneeStaffId', label: 'Assignee', type: 'enum' },
];

const HOST: Partial<BuilderAdapter> = {
  contactFields: {
    list: async () => [
      { key: 'ecohub:contact.city', label: 'City', group: 'Contact' },
      {
        key: 'ecohub:lead.budget',
        label: 'Budget',
        group: 'Lead',
        type: 'number',
      },
    ],
  },
  staff: { list: async () => [{ id: 'user_a', name: 'Aina' }] },
};

function drawer(
  contactFacts: WorkflowContactFact[],
  {
    trigger = 'omnichannel.message_received',
    conditions,
    overrides,
    connected = true,
  }: {
    trigger?: string;
    conditions?: RuleGroup;
    overrides?: Partial<BuilderAdapter>;
    connected?: boolean;
  } = {},
) {
  const doc: WorkflowDefinition = {
    schemaVersion: 2,
    nodes: [
      { id: 't', kind: 'trigger', type: trigger, config: {}, position: { x: 0, y: 0 } },
      {
        id: 'if1',
        kind: 'if',
        type: 'if',
        config: conditions ? { conditions } : {},
        position: { x: 0, y: 0 },
      },
    ],
    edges: connected ? [{ id: 'e', source: 't', target: 'if1' }] : [],
  };
  const metadata: WorkflowMetadata = { entities: [], contactFacts };
  return renderWithAdapter(
    <TooltipsProvider>
      <NodeConfigDrawer
        node={doc.nodes[1]}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={metadata}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
      />
    </TooltipsProvider>,
    overrides,
  );
}

async function factList() {
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: /add condition/i }));
  await user.click(screen.getByLabelText('Fact'));
  return within(await screen.findByRole('listbox'));
}

describe('Condition - the Contact group', () => {
  it("lists this service's values, the host's fields and the assignee", async () => {
    drawer(HOST_FACTS, { overrides: HOST });
    const list = await factList();

    for (const label of ['Tags', "Customer's last message", 'Assigned', 'Assignee', 'City', 'Budget']) {
      expect(list.getByText(label)).toBeInTheDocument();
    }
    expect(list.getByText('Lead')).toBeInTheDocument();
    // The host's field list stands in place of the workspace's.
    expect(list.queryByText('Workspace budget')).not.toBeInTheDocument();
  });

  it('offers no assignee or host field when the host cannot be asked', async () => {
    const fields = vi.fn(async () => []);
    drawer(SS_FACTS, { overrides: { ...HOST, contactFields: { list: fields } } });
    const list = await factList();

    expect(list.getByText('Tags')).toBeInTheDocument();
    expect(list.queryByText('Assigned')).not.toBeInTheDocument();
    expect(fields).not.toHaveBeenCalled();
  });

  it('shows a saved rule on a host value once the lists have loaded', async () => {
    drawer(HOST_FACTS, {
      overrides: HOST,
      conditions: {
        kind: 'group',
        combinator: 'and',
        rules: [
          {
            kind: 'condition',
            fact: 'contact.assigneeStaffId',
            operator: 'eq',
            valueKind: 'literal',
            value: 'user_a',
          },
        ],
      },
    });

    await waitFor(() => expect(screen.getByLabelText('Value')).toHaveTextContent('Aina'));
    expect(screen.queryByText(/Unknown field/)).not.toBeInTheDocument();
  });

  it('says why nothing can be added while there is nothing to compare', async () => {
    drawer([], { connected: false });

    expect(
      await screen.findByText('Connect this step to the trigger first.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /add condition/i })).toBeDisabled();
  });

  it('has no Contact group after a finished broadcast', async () => {
    drawer(HOST_FACTS, { overrides: HOST, trigger: 'omnichannel.broadcast_completed' });
    const list = await factList();

    expect(list.queryByText('Tags')).not.toBeInTheDocument();
  });
});
