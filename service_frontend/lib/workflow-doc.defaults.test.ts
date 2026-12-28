import { afterEach, describe, expect, it } from 'vitest';
import { setNodeCatalog } from '@/lib/workflow-catalog';
import { createNode, replaceNodeType } from '@/lib/workflow-doc';
import type { NodeCatalogEntry } from '@/types/workflows';

const trigger = {
  kind: 'trigger',
  type: 'omnichannel.conversation_opened',
  label: 'Conversation opened',
  description: '',
  icon: 'Zap',
  category: 'Triggers',
  outputs: [],
  fields: [{ key: 'stopOnReply', label: 'Stop when a colleague replies', type: 'boolean', default: true }],
} as NodeCatalogEntry;

describe('catalog field defaults', () => {
  afterEach(() => setNodeCatalog(null));

  it('writes them into a new node and into a changed trigger', () => {
    setNodeCatalog([trigger]);
    const node = createNode(trigger.type, { x: 0, y: 0 });
    expect(node.config.stopOnReply).toBe(true);
    const doc = { schemaVersion: 1, nodes: [{ ...node, type: 'manual', config: {} }], edges: [] };
    const changed = replaceNodeType(doc as never, node.id, trigger.type);
    expect(changed.nodes[0].config.stopOnReply).toBe(true);
  });
});
