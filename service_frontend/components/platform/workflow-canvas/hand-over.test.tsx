/**
 * Trigger another automation (ecohub-nextjs #1482): the picker never offers the
 * automation being edited, values are named rows, and the started automation
 * can pick them up.
 */
import { useState } from 'react';
import { DndContext } from '@dnd-kit/core';
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { createNode, updateNodeConfig } from '@/lib/workflow-doc';
import type {
  WorkflowDefinition,
  WorkflowManualInput,
  WorkflowMetadata,
} from '@/types/workflows';
import { NodeConfigDrawer, triggerOutputItems } from './node-config-drawer';

const at = { x: 0, y: 0 };
const METADATA: WorkflowMetadata = {
  entities: [],
  workflows: [
    { id: 'me', name: 'This one' },
    { id: 'prices', name: 'Send the price list' },
  ],
};
const START: WorkflowDefinition = {
  schemaVersion: 2,
  nodes: [
    { ...createNode('omnichannel.automation_started', at), id: 't' },
    { ...createNode('workflow.trigger', at), id: 's' },
  ],
  edges: [{ id: 'e', source: 't', target: 's' }],
};

let latest = START;
function Editable({ nodeIndex }: { nodeIndex: number }) {
  const [doc, setDoc] = useState(START);
  latest = doc;
  return (
    <DndContext>
      <NodeConfigDrawer
        node={doc.nodes[nodeIndex]}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={METADATA}
        currentWorkflowId="me"
        onConfigChange={(id, patch) => setDoc((d) => updateNodeConfig(d, id, patch))}
        onDelete={vi.fn()}
      />
    </DndContext>
  );
}

describe('Trigger another automation', () => {
  it('offers the other automations only', () => {
    renderWithAdapter(<Editable nodeIndex={1} />);

    fireEvent.click(screen.getByRole('combobox', { name: 'Workflow' }));

    expect(screen.getByText('Send the price list')).toBeInTheDocument();
    expect(screen.queryByText('This one')).not.toBeInTheDocument();
  });

  it('passes named values', () => {
    renderWithAdapter(<Editable nodeIndex={1} />);

    fireEvent.click(screen.getByRole('button', { name: /add/i }));
    fireEvent.change(screen.getByPlaceholderText('name'), { target: { value: 'reason' } });

    expect(latest.nodes[1].config.values).toEqual([expect.objectContaining({ key: 'reason' })]);
  });

  it('offers the received values to the later steps', () => {
    const inputs: WorkflowManualInput[] = [
      { key: 'reason', label: 'Reason', type: 'string' },
    ];
    const trigger = updateNodeConfig(START, 't', { inputs }).nodes[0];

    expect(triggerOutputItems(trigger, METADATA)).toContainEqual({
      key: 'trigger.input.reason',
      label: 'Input · Reason',
    });
  });
});
