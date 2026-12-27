import { describe, expect, it } from 'vitest';
import {
  addEdge,
  addNode,
  autoConnectPort,
  createBlankDefinition,
  createNode,
  hasTrigger,
  newNodePosition,
  nodeDisplayName,
  removeEdge,
  removeEdges,
  removeNode,
  replaceNodeType,
  topoOrder,
  uniqueNodeName,
  updateNodeConfig,
  validateDefinition,
  wouldCreateCycle,
} from './workflow-doc';
import type { WorkflowDefinition } from '@/types/workflows';

/** A complete, publishable manual→email graph (required fields filled). */
function manualEmailDoc(): WorkflowDefinition {
  let doc = createBlankDefinition();
  const trigger = { ...createNode('manual', { x: 0, y: 0 }), id: 'trg' };
  const action = {
    ...createNode('email.send', { x: 0, y: 100 }),
    id: 'act',
    config: { templateId: 'tpl-welcome', to: '{{ trigger.input.email }}' },
  };
  doc = addNode(doc, trigger);
  doc = addNode(doc, action);
  doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
  return doc;
}

describe('createNode', () => {
  it('infers kind + default config from the catalog', () => {
    const trigger = createNode('manual', { x: 0, y: 0 });
    expect(trigger.kind).toBe('trigger');
    expect(trigger.config.inputs).toEqual([]);
    expect(createNode('email.send', { x: 0, y: 0 }).kind).toBe('action');
  });

  it('infers slice-09 node kinds + seeds their config', () => {
    const ifNode = createNode('if', { x: 0, y: 0 });
    expect(ifNode.kind).toBe('if');
    expect(ifNode.config.conditions).toBeNull();
    expect(ifNode.id.startsWith('if_')).toBe(true);

    const created = createNode('entity.created', { x: 0, y: 0 });
    expect(created.kind).toBe('trigger');
    expect(created.config.entityType).toBe('');

    const cron = createNode('schedule.cron', { x: 0, y: 0 });
    expect(cron.config.cron).toBe('0 9 * * *');

    const update = createNode('entity.update', { x: 0, y: 0 });
    expect(update.kind).toBe('action');
    expect(update.config.assignments).toEqual([]);

    const fieldChanged = createNode('entity.field_changed', { x: 0, y: 0 });
    expect(fieldChanged.config).toMatchObject({ entityType: '', field: '' });
  });
});

describe('node names (n8n disambiguation)', () => {
  it('falls back to the catalog label when unnamed, else the set name', () => {
    const node = createNode('email.send', { x: 0, y: 0 });
    expect(nodeDisplayName(node, 'Send email')).toBe('Send email');
    node.config.name = 'Notify customer';
    expect(nodeDisplayName(node, 'Send email')).toBe('Notify customer');
  });

  it('dedupes a default name against existing nodes', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 0 }), id: 'a', config: { name: 'Send email' } });
    expect(uniqueNodeName(doc, 'Send email')).toBe('Send email 2');
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 0 }), id: 'b', config: { name: 'Send email 2' } });
    expect(uniqueNodeName(doc, 'Send email')).toBe('Send email 3');
    expect(uniqueNodeName(doc, 'Store a file')).toBe('Store a file');
  });
});

describe('replaceNodeType', () => {
  it('swaps the catalog type in place, keeping id + name, resetting config', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, {
      ...createNode('entity.created', { x: 0, y: 0 }),
      id: 'trg',
      config: { entityType: 'user', name: 'My trigger' },
    });
    doc = replaceNodeType(doc, 'trg', 'schedule.cron');
    const n = doc.nodes.find((x) => x.id === 'trg')!;
    expect(n.type).toBe('schedule.cron');
    expect(n.kind).toBe('trigger');
    expect(n.config.name).toBe('My trigger'); // name preserved
    expect(n.config.cron).toBe('0 9 * * *'); // reset to new defaults
    expect(n.config.entityType).toBeUndefined();
  });

  it('gives a default name the new type’s name, without repeating another step’s', () => {
    const step = (id: string, type: string, name?: string) => ({
      ...createNode(type, { x: 0, y: 0 }),
      id,
      config: (name === undefined ? {} : { name }) as Record<string, string>,
    });
    const renamed = (name: string | undefined) => {
      let doc = createBlankDefinition();
      doc = addNode(doc, step('a', 'omnichannel.add_comment', name));
      doc = addNode(doc, step('b', 'omnichannel.send_message', 'Send Message'));
      doc = replaceNodeType(doc, 'a', 'omnichannel.send_message');
      return doc.nodes.find((n) => n.id === 'a')!.config.name;
    };
    expect(renamed('Add comment')).toBe('Send Message 2');
    expect(renamed('Add comment 3')).toBe('Send Message 2');
    expect(renamed('')).toBe('Send Message 2');
    expect(renamed(undefined)).toBe('Send Message 2');
    expect(renamed('Tell the team')).toBe('Tell the team');
    expect(renamed('Add comment about VIP')).toBe('Add comment about VIP');
  });

  it('renames a default trigger name', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, {
      ...createNode('omnichannel.conversation_opened', { x: 0, y: 0 }),
      id: 'trg',
      config: { name: 'Conversation opened' },
    });
    doc = replaceNodeType(doc, 'trg', 'omnichannel.message_received');
    expect(doc.nodes[0].config.name).toBe('Incoming omnichannel message');
  });
});

describe('hasTrigger', () => {
  it('detects the single trigger', () => {
    expect(hasTrigger(createBlankDefinition())).toBe(false);
    expect(hasTrigger(manualEmailDoc())).toBe(true);
  });
});

describe('addEdge', () => {
  it('fans out - a second edge from the same source port is kept alongside the first', () => {
    let doc = manualEmailDoc();
    const other = { ...createNode('email.send', { x: 0, y: 200 }), id: 'act2' };
    doc = addNode(doc, other);
    doc = addEdge(doc, { source: 'trg', target: 'act2', sourcePort: 'out' });
    const fromTrigger = doc.edges.filter((e) => e.source === 'trg');
    expect(fromTrigger).toHaveLength(2);
    expect(fromTrigger.map((e) => e.target).sort()).toEqual(['act', 'act2']);
  });

  it('is idempotent for an exact duplicate connection (same source+port+target)', () => {
    let doc = manualEmailDoc();
    const before = doc.edges.length;
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
    expect(doc.edges).toHaveLength(before);
  });

  it('treats an omitted/undefined sourcePort as the same port as explicit \'out\' (normalization dedup)', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('manual', { x: 0, y: 0 }), id: 'trg' });
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 100 }), id: 'act' });
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: undefined });
    expect(doc.edges).toHaveLength(1);
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
    expect(doc.edges).toHaveLength(1);
  });

  it('fans out from an IF node port (e.g. two edges on the true port)', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('manual', { x: 0, y: 0 }), id: 'trg' });
    doc = addNode(doc, { ...createNode('if', { x: 0, y: 100 }), id: 'cond' });
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 200 }), id: 'yes1' });
    doc = addNode(doc, { ...createNode('email.send', { x: 200, y: 200 }), id: 'yes2' });
    doc = addEdge(doc, { source: 'trg', target: 'cond', sourcePort: 'out' });
    doc = addEdge(doc, { source: 'cond', target: 'yes1', sourcePort: 'true' });
    doc = addEdge(doc, { source: 'cond', target: 'yes2', sourcePort: 'true' });
    const truePort = doc.edges.filter(
      (e) => e.source === 'cond' && e.sourcePort === 'true',
    );
    expect(truePort).toHaveLength(2);
    expect(truePort.map((e) => e.target).sort()).toEqual(['yes1', 'yes2']);
  });
});

describe('removeEdges', () => {
  it('removes all listed edge ids in one pass and ignores unknown ids', () => {
    let doc = manualEmailDoc();
    const other = { ...createNode('email.send', { x: 0, y: 200 }), id: 'act2' };
    doc = addNode(doc, other);
    doc = addEdge(doc, { source: 'trg', target: 'act2', sourcePort: 'out' });
    expect(doc.edges).toHaveLength(2);
    const ids = doc.edges.map((e) => e.id);
    doc = removeEdges(doc, [...ids, 'nonexistent-id']);
    expect(doc.edges).toHaveLength(0);
  });
});

describe('removeEdge', () => {
  it('removes only the named edge, leaving the rest untouched', () => {
    let doc = manualEmailDoc();
    const other = { ...createNode('email.send', { x: 0, y: 200 }), id: 'act2' };
    doc = addNode(doc, other);
    doc = addEdge(doc, { source: 'trg', target: 'act2', sourcePort: 'out' });
    expect(doc.edges).toHaveLength(2);
    const [keep, drop] = doc.edges;
    doc = removeEdge(doc, drop.id);
    expect(doc.edges).toHaveLength(1);
    expect(doc.edges[0].id).toBe(keep.id);
  });
});

describe('removeNode', () => {
  it('drops the node and every edge touching it', () => {
    const doc = removeNode(manualEmailDoc(), 'act');
    expect(doc.nodes.map((n) => n.id)).toEqual(['trg']);
    expect(doc.edges).toHaveLength(0);
  });
});

describe('updateNodeConfig', () => {
  it('merges the config patch immutably', () => {
    const doc = updateNodeConfig(manualEmailDoc(), 'act', { cc: 'x@y.com' });
    const act = doc.nodes.find((n) => n.id === 'act');
    expect(act?.config.cc).toBe('x@y.com');
    expect(act?.config.templateId).toBe('tpl-welcome'); // existing keys preserved
  });
});

describe('wouldCreateCycle', () => {
  it('flags self-loops and back-edges', () => {
    const doc = manualEmailDoc();
    expect(wouldCreateCycle(doc, 'trg', 'trg')).toBe(true);
    // act -> trg would close a loop (trg -> act already exists).
    expect(wouldCreateCycle(doc, 'act', 'trg')).toBe(true);
    // trg -> act is forward, no cycle.
    expect(wouldCreateCycle(createBlankDefinition(), 'a', 'b')).toBe(false);
  });
});

describe('topoOrder', () => {
  it('orders from the trigger downstream', () => {
    const ordered = topoOrder(manualEmailDoc()).map((n) => n.id);
    expect(ordered).toEqual(['trg', 'act']);
  });
});

describe('validateDefinition', () => {
  it('passes a valid manual→email graph', () => {
    expect(validateDefinition(manualEmailDoc()).filter((i) => i.level === 'error')).toHaveLength(0);
  });

  it('requires a trigger', () => {
    const issues = validateDefinition(createBlankDefinition());
    expect(issues.some((i) => i.message.includes('Add a trigger'))).toBe(true);
  });

  it('blocks orphan nodes', () => {
    let doc = manualEmailDoc();
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 300 }), id: 'orphan' });
    const issues = validateDefinition(doc);
    expect(issues.some((i) => i.nodeId === 'orphan' && i.level === 'error')).toBe(true);
  });

  it('flags missing required config (email recipient + template)', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('manual', { x: 0, y: 0 }), id: 'trg' });
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 100 }), id: 'act' });
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
    const issues = validateDefinition(doc); // act has no `to` / `templateId`
    expect(issues.some((i) => i.message.includes('To'))).toBe(true);
    expect(issues.some((i) => i.message.includes('Template'))).toBe(true);
  });

  it('rejects duplicate node names', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('manual', { x: 0, y: 0 }), id: 'trg', config: { inputs: [], name: 'Dup' } });
    doc = addNode(doc, {
      ...createNode('email.send', { x: 0, y: 100 }),
      id: 'act',
      config: { templateId: 't', to: 'a@b.com', name: 'Dup' },
    });
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
    expect(validateDefinition(doc).some((i) => i.message.includes('must be unique'))).toBe(true);
  });

  it('rejects more than one trigger', () => {
    let doc = manualEmailDoc();
    doc = addNode(doc, { ...createNode('manual', { x: 200, y: 0 }), id: 'trg2' });
    expect(validateDefinition(doc).some((i) => i.message.includes('only one trigger'))).toBe(true);
  });

  it('requires the entity on an entity trigger + field on field_changed', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('entity.field_changed', { x: 0, y: 0 }), id: 'trg' });
    doc = addNode(doc, {
      ...createNode('email.send', { x: 0, y: 100 }),
      id: 'act',
      config: { templateId: 'tpl', to: 'x@y.com' },
    });
    doc = addEdge(doc, { source: 'trg', target: 'act', sourcePort: 'out' });
    const issues = validateDefinition(doc);
    expect(issues.some((i) => i.message.includes('Entity'))).toBe(true);
    expect(issues.some((i) => i.message.includes('Field'))).toBe(true);
  });

  it('accepts an IF node reached and branching via true/false ports', () => {
    let doc = createBlankDefinition();
    doc = addNode(doc, { ...createNode('entity.created', { x: 0, y: 0 }), id: 'trg', config: { entityType: 'user' } });
    doc = addNode(doc, { ...createNode('if', { x: 0, y: 100 }), id: 'cond' });
    doc = addNode(doc, { ...createNode('email.send', { x: 0, y: 200 }), id: 'yes', config: { templateId: 't', to: 'a@b.com', name: 'Yes mail' } });
    doc = addNode(doc, { ...createNode('email.send', { x: 200, y: 200 }), id: 'no', config: { templateId: 't', to: 'c@d.com', name: 'No mail' } });
    doc = addEdge(doc, { source: 'trg', target: 'cond', sourcePort: 'out' });
    doc = addEdge(doc, { source: 'cond', target: 'yes', sourcePort: 'true' });
    doc = addEdge(doc, { source: 'cond', target: 'no', sourcePort: 'false' });
    expect(validateDefinition(doc).filter((i) => i.level === 'error')).toHaveLength(0);
  });
});

describe('a step added from the palette (ecohub-nextjs#1433)', () => {
  it('goes under the selected step, else under the lowest, never on top of one', () => {
    const doc = manualEmailDoc();
    const [trigger, action] = doc.nodes;
    expect(newNodePosition(createBlankDefinition(), null)).toEqual({ x: 80, y: 40 });
    expect(newNodePosition(doc, null)).toEqual({ x: 0, y: action.position.y + 170 });
    // Under the trigger sits the action, so it moves right of it.
    expect(newNodePosition(doc, { ...trigger, position: { x: 0, y: -70 } })).toEqual({ x: 260, y: 100 });
  });

  it('wires only from a port that is not a guess', () => {
    expect(autoConnectPort(['out'])).toBe('out');
    expect(autoConnectPort(['out', 'failed'])).toBe('out');
    expect(autoConnectPort(['true', 'false'])).toBeNull();
    expect(autoConnectPort(['answer', 'invalid', 'timeout', 'failed'])).toBeNull();
  });
});
