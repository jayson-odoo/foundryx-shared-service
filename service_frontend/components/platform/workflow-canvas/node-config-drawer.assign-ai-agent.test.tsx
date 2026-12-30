/**
 * #549: Assign to can give a chat to an AI agent of the host app. The way is
 * offered only when the host gives the builder a list of agents.
 */
import { useState } from 'react';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type { WorkflowDefinition, WorkflowNodeConfig } from '@/types/workflows';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import type { HostAiAgents, HostStaff } from './builder-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const STAFF: HostStaff = { list: async () => [{ id: 'user_a', name: 'Aina' }] };
const AGENTS: HostAiAgents = {
  list: async () => [
    { id: 'agent_1', name: 'Sales helper' },
    { id: 'agent_2', name: 'Night helper' },
  ],
};

function Editable({ start }: { start: WorkflowNodeConfig }) {
  const [doc, setDoc] = useState<WorkflowDefinition>({
    schemaVersion: 2,
    nodes: [
      {
        id: 'n1',
        kind: 'action',
        type: 'omnichannel.assign_to',
        config: start,
        position: { x: 0, y: 0 },
      },
    ],
    edges: [],
  });
  const node = doc.nodes[0];
  return (
    <>
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={{ entities: [] }}
        onConfigChange={(id, patch) =>
          setDoc((d) => ({
            ...d,
            nodes: d.nodes.map((n) =>
              n.id === id ? { ...n, config: { ...n.config, ...patch } } : n,
            ),
          }))
        }
        onDelete={vi.fn()}
      />
      <output data-testid="config">{JSON.stringify(node.config)}</output>
    </>
  );
}

const config = () => JSON.parse(screen.getByTestId('config').textContent ?? '{}');
const SWITCH = 'Also when a person has this chat';

const openWays = async () => {
  await userEvent.click(screen.getByLabelText('Assign to'));
  return within(await screen.findByRole('listbox'));
};

describe('Assign to - An AI agent', () => {
  it('picks an agent by name, with the switch off', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable start={{ mode: 'user', staffId: 'user_a' }} />, {
      staff: STAFF,
      aiAgents: AGENTS,
    });
    expect(screen.queryByLabelText(SWITCH)).not.toBeInTheDocument();
    await user.click((await openWays()).getByText('An AI agent'));

    const field = await screen.findByLabelText('AI agent');
    await waitFor(() => expect(field).toBeEnabled());
    await user.click(field);
    await user.click(within(await screen.findByRole('listbox')).getByText('Night helper'));

    expect(config()).toMatchObject({ mode: 'ai_agent', agentId: 'agent_2', staffId: '' });
    expect(screen.queryByLabelText('Person')).not.toBeInTheDocument();
    expect(screen.getByLabelText(SWITCH)).not.toBeChecked();
    await user.click(screen.getByLabelText(SWITCH));
    expect(config().alsoFromPerson).toBe(true);
  });

  it('clears the agent and the switch when another way is chosen', async () => {
    renderWithAdapter(
      <Editable start={{ mode: 'ai_agent', agentId: 'agent_1', alsoFromPerson: true }} />,
      { staff: STAFF, aiAgents: AGENTS },
    );
    await userEvent.click((await openWays()).getByText('Lead owner'));
    expect(config().agentId).toBe('');
    expect(config().alsoFromPerson).not.toBe(true);
  });

  it('is not offered by a host that gives no agents', async () => {
    renderWithAdapter(<Editable start={{ mode: 'user' }} />, { staff: STAFF });
    const ways = await openWays();
    expect(ways.getByText('Lead owner')).toBeInTheDocument();
    expect(ways.queryByText('An AI agent')).not.toBeInTheDocument();
  });

  it('keeps showing the way of a saved step when the host gives no agents', async () => {
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_1' }} />, {
      staff: STAFF,
    });
    expect(screen.getByLabelText('Assign to')).toHaveTextContent('An AI agent');
  });

  it('does not call a saved agent gone when the host gives no agents', async () => {
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_1' }} />, {
      staff: STAFF,
    });
    await waitFor(() =>
      expect(screen.getByLabelText('AI agent')).toHaveTextContent('Name not loaded'),
    );
    expect(config().agentId).toBe('agent_1');
  });

  it("shows the host's line of help under the agents, tied to the field", async () => {
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_1' }} />, {
      staff: STAFF,
      aiAgents: { ...AGENTS, help: 'Only agents that are switched on.' },
    });
    const field = screen.getByLabelText('AI agent');
    await waitFor(() => expect(field).toBeEnabled());
    expect(screen.getByText('Only agents that are switched on.')).toBeInTheDocument();
    expect(field).toHaveAccessibleDescription('Only agents that are switched on.');
  });

  it.each([undefined, ' '])('adds no text when the host gives no help (%j)', async (help) => {
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_1' }} />, {
      staff: STAFF,
      aiAgents: { ...AGENTS, help },
    });
    const field = screen.getByLabelText('AI agent');
    await waitFor(() => expect(field).toBeEnabled());
    expect(field).not.toHaveAttribute('aria-describedby');
  });

  it('shows an agent the host no longer lists', async () => {
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_gone' }} />, {
      staff: STAFF,
      aiAgents: AGENTS,
    });
    await waitFor(() =>
      expect(screen.getByLabelText('AI agent')).toHaveTextContent('No longer listed'),
    );
    expect(config().agentId).toBe('agent_gone');
  });

  it('says so when the agents cannot be loaded, and does not call a saved one gone', async () => {
    const notifyError = vi.fn();
    renderWithAdapter(<Editable start={{ mode: 'ai_agent', agentId: 'agent_1' }} />, {
      staff: STAFF,
      aiAgents: { list: async () => Promise.reject(new Error('down')) },
      notifyError,
    });
    await waitFor(() =>
      expect(notifyError).toHaveBeenCalledWith('The AI agents could not be loaded.'),
    );
    expect(screen.getByLabelText('AI agent')).toHaveTextContent('Name not loaded');
    expect(config().agentId).toBe('agent_1');
  });
});
