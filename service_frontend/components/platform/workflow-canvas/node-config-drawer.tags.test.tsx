/**
 * Tag pickers (ecohub-nextjs #1474): a host that can make tags offers to make
 * the typed one; without it the picker lists only the workspace's tags.
 */
import { useState } from 'react';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { needsHostStaff } from '@/lib/workflow-catalog';
import type {
  NodeCatalogEntry,
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowNodeConfig,
} from '@/types/workflows';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const METADATA: WorkflowMetadata = {
  entities: [],
  omnichannelWorkspaces: [
    {
      id: 'ws1',
      name: 'Workspace',
      channels: [],
      templates: [],
      contactTags: [{ id: 'tag_a', name: 'Cold' }],
    },
  ],
} as unknown as WorkflowMetadata;

function Editable({ start }: { start: WorkflowNodeConfig }) {
  const [doc, setDoc] = useState<WorkflowDefinition>({
    schemaVersion: 2,
    nodes: [
      {
        id: 'n1',
        kind: 'action',
        type: 'omnichannel.add_tag',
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

describe('Tag pickers', () => {
  it('makes the typed tag and picks it', async () => {
    const user = userEvent.setup();
    const create = vi.fn(async (name: string) => ({ id: 'tag_new', name }));
    renderWithAdapter(<Editable start={{ workspaceId: 'ws1' }} />, {
      tags: { create },
    });

    await user.click(screen.getByRole('combobox', { name: 'Tag' }));
    await user.type(screen.getByPlaceholderText('Search tags…'), 'VIP');
    await user.click(await screen.findByText('Create tag "VIP"'));

    await waitFor(() => expect(config().tagId).toBe('tag_new'));
    expect(create).toHaveBeenCalledWith('VIP');
    expect(screen.getByRole('combobox', { name: 'Tag' })).toHaveTextContent(
      'VIP',
    );
  });

  it('picks a listed tag without making one', async () => {
    const user = userEvent.setup();
    const create = vi.fn();
    renderWithAdapter(<Editable start={{ workspaceId: 'ws1' }} />, {
      tags: { create },
    });

    await user.click(screen.getByRole('combobox', { name: 'Tag' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByText('Cold'),
    );

    expect(config().tagId).toBe('tag_a');
    expect(create).not.toHaveBeenCalled();
  });

  it('offers no new tag without a host that makes them', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable start={{ workspaceId: 'ws1' }} />, {});

    await user.click(screen.getByRole('combobox', { name: 'Tag' }));
    await user.type(screen.getByPlaceholderText('Search tags…'), 'VIP');

    expect(screen.queryByText('Create tag "VIP"')).not.toBeInTheDocument();
  });
});

describe('Staff fields and the palette', () => {
  const entry = (required: boolean) =>
    ({
      type: 'omnichannel.conversation_assigned',
      fields: [{ key: 'assigneeStaffId', type: 'hostStaff', required }],
    }) as unknown as NodeCatalogEntry;

  it('needs a staff list only for a required staff field', () => {
    expect(needsHostStaff(entry(true))).toBe(true);
    expect(needsHostStaff(entry(false))).toBe(false);
  });
});
