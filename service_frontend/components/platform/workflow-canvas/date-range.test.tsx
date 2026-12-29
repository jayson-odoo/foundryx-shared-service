/**
 * The Date range step (ecohub-nextjs #1489): two date and times; an end before
 * the start is refused in the editor.
 */
import { useState } from 'react';
import { DndContext } from '@dnd-kit/core';
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { createNode, updateNodeConfig, validateDefinition } from '@/lib/workflow-doc';
import type { WorkflowDefinition } from '@/types/workflows';
import { NodeConfigDrawer } from './node-config-drawer';

const at = { x: 0, y: 0 };
const START: WorkflowDefinition = {
  schemaVersion: 2,
  nodes: [
    { id: 't', kind: 'trigger', type: 'manual', config: {}, position: at },
    { ...createNode('omnichannel.date_range', at), id: 'd' },
  ],
  edges: [{ id: 'e', source: 't', target: 'd' }],
};

let latest = START;
function Editable() {
  const [doc, setDoc] = useState(START);
  latest = doc;
  return (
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
  );
}

const messages = () => validateDefinition(latest).map((i) => i.message);

describe('Date range', () => {
  it('refuses an end before the start', () => {
    renderWithAdapter(<Editable />);

    fireEvent.change(screen.getByLabelText('Start'), { target: { value: '2026-12-24T18:00' } });
    fireEvent.change(screen.getByLabelText('End'), { target: { value: '2026-12-24T17:00' } });

    expect(screen.getByText('The end is before the start.')).toBeInTheDocument();
    expect(messages().some((m) => m.includes('the end is before the start'))).toBe(true);

    fireEvent.change(screen.getByLabelText('End'), { target: { value: '2026-12-26T09:00' } });

    expect(screen.queryByText('The end is before the start.')).not.toBeInTheDocument();
    expect(messages().some((m) => m.includes('before the start'))).toBe(false);
  });
});
