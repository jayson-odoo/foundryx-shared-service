import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setNodeCatalog } from '@/lib/workflow-catalog';
import type { NodeCatalogEntry, WorkflowDefinition, WorkflowNode } from '@/types/workflows';
import { renderWithAdapter } from '@/components/platform/workflow-canvas/test-adapter';
import { NodeConfigDrawer } from './node-config-drawer';

const entry = {
  kind: 'trigger',
  type: 'entity.shortcut',
  label: 'Shortcut',
  description: '',
  icon: 'Zap',
  category: 'Triggers',
  outputs: [],
  fields: [{ key: 'inputs', label: 'Ask before running', type: 'shortcutForm' }],
} as NodeCatalogEntry;

function show(config: WorkflowNode['config']) {
  const node: WorkflowNode = {
    id: 't',
    kind: 'trigger',
    type: 'entity.shortcut',
    config,
    position: { x: 0, y: 0 },
  };
  const onConfigChange = vi.fn();
  renderWithAdapter(
    <NodeConfigDrawer
      node={node}
      doc={{ schemaVersion: 1, nodes: [node], edges: [] } as WorkflowDefinition}
      editing
      templateOptions={[]}
      metadata={{ entities: [], forms: [] } as never}
      onConfigChange={onConfigChange}
      onDelete={() => {}}
      onReplaceNode={() => {}}
    />,
    {},
  );
  return onConfigChange;
}

describe('Shortcut form', () => {
  afterEach(() => setNodeCatalog(null));

  it('adds a value with a free key that never changes on rename', () => {
    setNodeCatalog([entry]);
    const changed = show({ inputs: [{ key: 'field1', label: 'Amount', type: 'number' }] });
    fireEvent.click(screen.getByTestId('add-shortcut-value'));
    expect(changed).toHaveBeenLastCalledWith('t', {
      inputs: [
        { key: 'field1', label: 'Amount', type: 'number' },
        { key: 'field2', label: '', type: 'text', required: false },
      ],
    });
    fireEvent.change(screen.getByLabelText('Value 1 name'), { target: { value: 'Total' } });
    expect(changed).toHaveBeenLastCalledWith('t', {
      inputs: [{ key: 'field1', label: 'Total', type: 'number' }],
    });
  });

  it('offers choices for a list only', () => {
    setNodeCatalog([entry]);
    show({ inputs: [{ key: 'field1', label: 'Branch', type: 'list', options: ['KL'] }] });
    expect(screen.getByLabelText('Choice 1')).toHaveValue('KL');
  });
});
