import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setNodeCatalog } from '@/lib/workflow-catalog';
import type { NodeCatalogEntry, WorkflowDefinition, WorkflowNode } from '@/types/workflows';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const entry = {
  kind: 'trigger',
  type: 'omnichannel.lifecycle_changed',
  label: 'Lifecycle updated',
  description: '',
  icon: 'Activity',
  category: 'Triggers',
  outputs: [],
  fields: [
    {
      key: 'toStageId',
      label: 'To stage',
      type: 'omnichannelLifecycleStages',
      options: [{ value: '__no_stage__', label: 'Stage cleared' }],
    },
  ],
} as NodeCatalogEntry;

describe('Lifecycle stages field', () => {
  afterEach(() => setNodeCatalog(null));

  it('reads a stored single id and adds Stage cleared beside it', async () => {
    setNodeCatalog([entry]);
    const node: WorkflowNode = {
      id: 't',
      kind: 'trigger',
      type: 'omnichannel.lifecycle_changed',
      config: { workspaceId: 'w1', toStageId: 's1' },
      position: { x: 0, y: 0 },
    };
    const onConfigChange = vi.fn();
    renderWithAdapter(
      <NodeConfigDrawer
        node={node}
        doc={{ schemaVersion: 1, nodes: [node], edges: [] } as WorkflowDefinition}
        editing
        templateOptions={[]}
        metadata={
          {
            entities: [],
            forms: [],
            omnichannelWorkspaces: [
              { id: 'w1', name: 'Main', lifecycleStages: [{ id: 's1', name: 'Won' }] },
            ],
          } as never
        }
        onConfigChange={onConfigChange}
        onDelete={() => {}}
        onReplaceNode={() => {}}
      />,
      {},
    );
    fireEvent.click(screen.getByRole('combobox', { name: 'To stage' }));
    fireEvent.click(await screen.findByText('Stage cleared'));
    expect(onConfigChange).toHaveBeenLastCalledWith('t', { toStageId: ['s1', '__no_stage__'] });
  });
});
