/**
 * The Branch step (ecohub-nextjs #1476): named paths with their own rules,
 * reordered and renamed without losing connections.
 */
import { useState } from 'react';
import { DndContext } from '@dnd-kit/core';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { catalogEntry } from '@/lib/workflow-catalog';
import { branchIssues, branchPorts, type BranchPath } from '@/lib/workflow-branch';
import { createNode, updateNodeConfig, validateDefinition } from '@/lib/workflow-doc';
import { TooltipsProvider } from '@/providers/tooltips-provider';
import type { WorkflowDefinition } from '@/types/workflows';
import { NodeConfigDrawer } from './node-config-drawer';
import { sourcePorts } from './workflow-node';

const rule = {
  kind: 'group' as const,
  combinator: 'and' as const,
  emptyAware: true,
  rules: [
    {
      kind: 'condition' as const,
      fact: 'trigger.actor.name',
      operator: 'exists' as const,
      valueKind: 'literal' as const,
      value: null,
    },
  ],
};

const START: WorkflowDefinition = {
  schemaVersion: 2,
  nodes: [
    { id: 't', kind: 'trigger', type: 'manual', config: {}, position: { x: 0, y: 0 } },
    {
      id: 'b',
      kind: 'action',
      type: 'logic.branch',
      config: {
        paths: [
          { id: 'p1', name: 'VIP', conditions: rule },
          { id: 'p2', name: 'New', conditions: rule },
        ],
      },
      position: { x: 0, y: 0 },
    },
    { id: 'n', kind: 'if', type: 'if', config: { conditions: null }, position: { x: 0, y: 0 } },
  ],
  edges: [
    { id: 'e1', source: 't', target: 'b', sourcePort: 'out' },
    { id: 'e2', source: 'b', target: 'n', sourcePort: 'p1' },
  ],
};

function Editable() {
  const [doc, setDoc] = useState(START);
  return (
    <TooltipsProvider>
      <DndContext>
        <NodeConfigDrawer
          node={doc.nodes[1]}
          doc={doc}
          editing
          templateOptions={[]}
          metadata={{ entities: [] }}
          onConfigChange={(id, patch) => setDoc((d) => updateNodeConfig(d, id, patch))}
          onDelete={vi.fn()}
        />
      </DndContext>
      <output data-testid="doc">{JSON.stringify(doc)}</output>
    </TooltipsProvider>
  );
}

const doc = () => JSON.parse(screen.getByTestId('doc').textContent ?? '{}') as WorkflowDefinition;
const paths = () => doc().nodes[1].config.paths as BranchPath[];
const ports = () => doc().edges.map((e) => e.sourcePort);

describe('Branch paths', () => {
  it('keeps the connections when a path is renamed and moved', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);

    const name = screen.getByLabelText('Path 1 name');
    await user.clear(name);
    await user.type(name, 'Big spender');
    await user.click(screen.getByLabelText('Move path 1 down'));

    expect(paths().map((p) => [p.id, p.name])).toEqual([
      ['p2', 'New'],
      ['p1', 'Big spender'],
    ]);
    expect(ports()).toEqual(['out', 'p1']);
  });

  it('asks before removing a connected path, then removes its connection', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);

    await user.click(screen.getByLabelText('Remove path 1'));
    const dialog = await screen.findByRole('alertdialog');
    expect(paths()).toHaveLength(2);
    await user.click(within(dialog).getByRole('button', { name: 'Remove path' }));

    expect(paths().map((p) => p.id)).toEqual(['p2']);
    expect(ports()).toEqual(['out']);
  });

  it('removes a path with no connection at once', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);

    await user.click(screen.getByLabelText('Remove path 2'));

    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(paths().map((p) => p.id)).toEqual(['p1']);
  });

  it('adds up to ten paths', async () => {
    const user = userEvent.setup();
    renderWithAdapter(<Editable />);

    for (let i = 0; i < 8; i += 1) {
      await user.click(screen.getByRole('button', { name: /add path/i }));
    }

    expect(paths()).toHaveLength(10);
    expect(screen.queryByRole('button', { name: /add path/i })).not.toBeInTheDocument();
  });
});

describe('Branch ports and checks', () => {
  it('has one port per path, then Else', () => {
    const node = START.nodes[1];
    expect(branchPorts(node.config)).toEqual(['p1', 'p2', 'else']);
    expect(sourcePorts(node.kind, catalogEntry(node.type), node.config)).toEqual([
      'p1',
      'p2',
      'else',
    ]);
  });

  it('names a path that has no rule', () => {
    const node = createNode('logic.branch', { x: 0, y: 0 });
    expect(node.kind).toBe('action');
    expect(branchIssues('Branch', node.config)).toEqual(['"Branch": path "Path 1" has no rule.']);
    const issues = validateDefinition({
      ...START,
      nodes: [START.nodes[0], { ...node, id: 'b' }],
      edges: [START.edges[0]],
    });
    expect(issues.map((i) => i.message)).toContain('"Branch": path "Path 1" has no rule.');
  });
});
