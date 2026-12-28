/**
 * The Jump to step (ecohub-nextjs #1484): pick an earlier step and the most
 * jumps; a loop still cannot be drawn.
 */
import { useState } from 'react';
import { DndContext } from '@dnd-kit/core';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { createNode, updateNodeConfig, validateDefinition, wouldCreateCycle } from '@/lib/workflow-doc';
import { earlierSteps, jumpIssues } from '@/lib/workflow-jump';
import type { WorkflowDefinition, WorkflowNode } from '@/types/workflows';
import { NodeConfigDrawer } from './node-config-drawer';

const at = { x: 0, y: 0 };
const step = (id: string, name: string): WorkflowNode => ({
  id,
  kind: 'if',
  type: 'if',
  config: { name, conditions: null },
  position: at,
});

const START: WorkflowDefinition = {
  schemaVersion: 2,
  nodes: [
    { id: 't', kind: 'trigger', type: 'manual', config: {}, position: at },
    step('menu', 'Menu'),
    { ...createNode('logic.jump', at), id: 'j' },
    step('after', 'After'),
  ],
  edges: [
    { id: 'e1', source: 't', target: 'menu' },
    { id: 'e2', source: 'menu', target: 'j', sourcePort: 'true' },
    { id: 'e3', source: 'j', target: 'after', sourcePort: 'limit' },
  ],
};

function Editable() {
  const [doc, setDoc] = useState(START);
  const node = doc.nodes[2];
  return (
    <DndContext>
      <NodeConfigDrawer
        node={node}
        doc={doc}
        editing
        templateOptions={[]}
        metadata={{ entities: [] }}
        onConfigChange={(id, patch) => setDoc((d) => updateNodeConfig(d, id, patch))}
        onDelete={vi.fn()}
      />
      <output data-testid="config">{JSON.stringify(node.config)}</output>
    </DndContext>
  );
}

const config = () => JSON.parse(screen.getByTestId('config').textContent ?? '{}');

describe('Jump to', () => {
  it('starts at three jumps and offers only earlier steps', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);
    expect(config().maxJumps).toBe(3);

    await user.click(screen.getByLabelText('Jump back to'));
    const list = within(await screen.findByRole('listbox'));
    expect(list.getAllByRole('option')).toHaveLength(1);
    await user.click(list.getByText('Menu'));

    expect(config().targetNodeId).toBe('menu');
  });

  it('allows one to ten jumps', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);

    await user.click(screen.getByLabelText('Most jumps'));
    const options = within(await screen.findByRole('listbox')).getAllByRole('option');

    expect(options).toHaveLength(10);
  });

  it('names a jump that cannot work', () => {
    const jump = (targetNodeId: string) => ({
      ...START.nodes[2],
      config: { targetNodeId, maxJumps: 3 },
    });
    expect(earlierSteps(START, 'j').map((n) => n.id)).toEqual(['menu']);
    for (const [target, words] of [
      ['', 'choose the step'],
      ['t', 'jump to the trigger'],
      ['j', 'jump to itself'],
      ['gone', 'removed'],
      ['after', 'earlier step'],
    ]) {
      expect(jumpIssues('Jump to', START, jump(target))[0]).toContain(words);
    }
    expect(jumpIssues('Jump to', START, jump('menu'))).toEqual([]);
    expect(validateDefinition(START).map((i) => i.message)).toContain(
      '"Jump to": choose the step to jump to.',
    );
  });

  it('still refuses a loop drawn by hand', () => {
    expect(wouldCreateCycle(START, 'j', 'menu')).toBe(true);
  });
});
