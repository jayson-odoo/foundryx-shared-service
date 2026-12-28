/**
 * Assign to (ecohub-nextjs #1471): the step picks people from the host's own
 * staff list, and is offered only by a host that gives one.
 */
import { useState } from 'react';
import { DndContext } from '@dnd-kit/core';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import type {
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowNodeConfig,
} from '@/types/workflows';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import type { HostStaff } from './builder-adapter';
import { NodeConfigDrawer } from './node-config-drawer';
import { NodePalette } from './node-palette';

const METADATA: WorkflowMetadata = { entities: [] };
const STAFF: HostStaff = {
  list: async () => [
    { id: 'user_a', name: 'Aina' },
    { id: 'user_b', name: 'Ben' },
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
        metadata={METADATA}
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

const config = () =>
  JSON.parse(screen.getByTestId('config').textContent ?? '{}');

describe('Assign to - staff pickers', () => {
  it("stores the id of the host's person for A named person", async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable start={{ mode: 'user' }} />, { staff: STAFF });

    const field = screen.getByLabelText('Person');
    await waitFor(() => expect(field).toBeEnabled());
    expect(screen.queryByLabelText('People')).not.toBeInTheDocument();
    await user.click(field);
    await user.click(within(await screen.findByRole('listbox')).getByText('Ben'));

    expect(config().staffId).toBe('user_b');
  });

  it('stores a list of ids for Take turns', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable start={{ mode: 'round_robin' }} />, {
      staff: STAFF,
    });

    expect(screen.queryByLabelText('Person')).not.toBeInTheDocument();
    const field = await screen.findByRole('combobox', { name: 'People' });
    await waitFor(() => expect(field).toBeEnabled());
    await user.click(field);
    await user.click(await screen.findByRole('option', { name: /aina/i }));
    await user.click(screen.getByRole('option', { name: /ben/i }));

    expect(config().staffIds).toEqual(['user_a', 'user_b']);
  });

  it('asks for no person for Lead owner', () => {
    renderWithAdapter(<Editable start={{ mode: 'lead_owner' }} />, {
      staff: STAFF,
    });

    expect(screen.queryByLabelText('Person')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('People')).not.toBeInTheDocument();
  });

  it('keeps a stored person the host no longer lists visible', async () => {
    renderWithAdapter(
      <Editable start={{ mode: 'user', staffId: 'user_gone' }} />,
      { staff: STAFF },
    );

    await waitFor(() =>
      expect(screen.getByLabelText('Person')).toHaveTextContent(
        'No longer listed',
      ),
    );
  });

  it('says so when the staff list cannot be read', async () => {
    const notifyError = vi.fn();
    renderWithAdapter(<Editable start={{ mode: 'user' }} />, {
      staff: { list: async () => Promise.reject(new Error('down')) },
      notifyError,
    });

    await waitFor(() =>
      expect(notifyError).toHaveBeenCalledWith(
        'The staff list could not be loaded.',
      ),
    );
  });
});

describe('Assign to - palette', () => {
  const openActions = (staff?: HostStaff) => {
    renderWithAdapter(
      <DndContext onDragEnd={() => {}}>
        <NodePalette
          hasTrigger={false}
          disabled={false}
          onAdd={vi.fn()}
          registeredNodeTypes={[
            'omnichannel.assign_to',
            'omnichannel.add_comment',
          ]}
        />
      </DndContext>,
      { staff },
    );
    fireEvent.click(screen.getByTestId('palette-section-actions'));
  };

  it('offers Assign to when the host lists its staff', () => {
    openActions(STAFF);

    expect(
      screen.getByTestId('palette-omnichannel.assign_to'),
    ).toBeInTheDocument();
  });

  it('leaves it out when the host lists none', () => {
    openActions();

    expect(
      screen.queryByTestId('palette-omnichannel.assign_to'),
    ).not.toBeInTheDocument();
    expect(
      screen.getByTestId('palette-omnichannel.add_comment'),
    ).toBeInTheDocument();
  });
});

describe('Assign to - Replace list', () => {
  const replaceChoices = async (staff?: HostStaff) => {
    const user = userEvent.setup();
    const node = {
      id: 'n1',
      kind: 'action' as const,
      type: 'omnichannel.add_comment',
      config: {},
      position: { x: 0, y: 0 },
    };
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={{ schemaVersion: 2, nodes: [node], edges: [] }}
        editing
        templateOptions={[]}
        metadata={{
          entities: [],
          registeredNodeTypes: [
            'omnichannel.assign_to',
            'omnichannel.add_comment',
          ],
        }}
        onConfigChange={vi.fn()}
        onDelete={vi.fn()}
        onReplaceNode={vi.fn()}
      />,
      { staff },
    );
    await user.click(screen.getByLabelText('Node type'));
    return within(await screen.findByRole('listbox'));
  };

  it('offers Assign to only when the host lists its staff', async () => {
    const list = await replaceChoices(STAFF);
    expect(list.getByText('Assign to')).toBeInTheDocument();
  });

  it('leaves it out when the host lists none', async () => {
    const list = await replaceChoices();
    expect(list.queryByText('Assign to')).not.toBeInTheDocument();
    expect(list.getByText('Add comment')).toBeInTheDocument();
  });
});
