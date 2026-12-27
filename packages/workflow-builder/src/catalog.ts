import { catalogEntry } from '@/lib/workflow-catalog';
import type {
  ActionCatalogEntry,
  NodeCatalogEntry,
  NodeFieldDef,
  NodeOutputDef,
  WorkflowContactFact,
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowTriggerableEntity,
} from '@/types/workflows';
import type { MappedCatalog, ServerCatalog } from './types';

/** A key reaches one workspace, so the builder never offers a workspace picker:
 * it names that workspace on the nodes that need one (see `withWorkspace`). */
const KEY_ONLY_FIELDS = new Set(['workspaceId']);

function categoryOf(type: string, kind: string): string {
  if (kind === 'trigger') return 'Triggers';
  if (kind === 'if') return 'Logic';
  const head = type.split('.')[0];
  return head ? head.charAt(0).toUpperCase() + head.slice(1) : 'Actions';
}

function str(v: unknown, fallback = ''): string {
  return typeof v === 'string' ? v : fallback;
}

function mapField(raw: Record<string, unknown>): NodeFieldDef {
  const options = Array.isArray(raw.options)
    ? (raw.options as { value: string; label: string }[])
    : undefined;
  const showWhen = raw.showWhen && typeof raw.showWhen === 'object' ? (raw.showWhen as NodeFieldDef['showWhen']) : undefined;
  return {
    key: str(raw.key),
    label: str(raw.label, str(raw.key)),
    type: str(raw.type, 'text') as NodeFieldDef['type'],
    required: raw.required === true ? true : undefined,
    placeholder: typeof raw.placeholder === 'string' ? raw.placeholder : undefined,
    help: typeof raw.help === 'string' ? raw.help : undefined,
    mergeable: raw.mergeable === true ? true : undefined,
    options,
    showWhen,
    default:
      typeof raw.default === 'boolean' || typeof raw.default === 'string' ? raw.default : undefined,
  };
}

/**
 * Turns the server's catalog into the editor's catalog. What the server sends
 * (type, label, description, fields, outputs) is the truth; a type the server
 * adds later appears with no package release. The server sends no icon,
 * palette section or branch ports, so those come from the bundled entry of the
 * same type when there is one, else from the type's own prefix.
 */
export function mapCatalog(server: ServerCatalog): MappedCatalog {
  const entries: NodeCatalogEntry[] = [];
  const workspaceNodeTypes = new Set<string>();
  const entities = new Map<string, WorkflowTriggerableEntity>();
  for (const raw of server.nodes) {
    const type = str(raw.type);
    const kind = str(raw.kind);
    if (!type || (kind !== 'trigger' && kind !== 'action' && kind !== 'if')) continue;
    const known = catalogEntry(type);
    const rawFields = Array.isArray(raw.fields) ? (raw.fields as Record<string, unknown>[]) : [];
    if (rawFields.some((f) => KEY_ONLY_FIELDS.has(str(f.key)))) workspaceNodeTypes.add(type);
    for (const f of rawFields) {
      if (f.type !== 'entity' || !Array.isArray(f.options)) continue;
      for (const o of f.options as { value: string; label: string }[]) {
        entities.set(o.value, {
          type: o.value,
          label: o.label,
          fields: [],
          writableFields: [],
          hasStatus: false,
          statuses: [],
          supportsShortcut: true,
        });
      }
    }
    const fields = rawFields
      .filter((f) => !KEY_ONLY_FIELDS.has(str(f.key)))
      .map(mapField);
    const outputs = (Array.isArray(raw.outputs) ? (raw.outputs as NodeOutputDef[]) : []).map(
      (o) => ({ key: o.key, label: o.label, type: o.type }),
    );
    const base = {
      type,
      label: str(raw.label, type),
      description: str(raw.description),
      icon: known?.icon ?? 'Zap',
      category: known?.category ?? categoryOf(type, kind),
      fields,
      outputs,
    };
    if (kind === 'trigger') entries.push({ kind: 'trigger', ...base });
    else if (kind === 'if') entries.push({ kind: 'if', ...base });
    else {
      const knownAction = known?.kind === 'action' ? (known as ActionCatalogEntry) : undefined;
      const action: ActionCatalogEntry = { kind: 'action', ...base };
      if (knownAction?.ports) action.ports = knownAction.ports;
      if (knownAction?.replacedBy) action.replacedBy = knownAction.replacedBy;
      if (knownAction?.destructive) action.destructive = true;
      if (knownAction?.destructiveWhen) action.destructiveWhen = knownAction.destructiveWhen;
      if (knownAction?.requiresSerialized) action.requiresSerialized = true;
      entries.push(action);
    }
  }

  const opt = (key: string) => server.options?.[key] ?? [];
  const members = new Map<string, { id: string; name: string }>();
  for (const n of server.nodes) {
    for (const f of (Array.isArray(n.fields) ? n.fields : []) as Record<string, unknown>[]) {
      if (f.type === 'omnichannelMember' && Array.isArray(f.options)) {
        for (const o of f.options as { value: string; label: string }[]) members.set(o.value, { id: o.value, name: o.label });
      }
    }
  }
  const metadata: WorkflowMetadata = {
    entities: Array.from(entities.values()),
    contactFacts: opt('conditionFacts') as unknown as WorkflowContactFact[],
    workflows: opt('automations') as { id: string; name: string }[],
    omnichannelChannels: opt('channels') as { id: string; name: string; channelType?: string }[],
    omnichannelWorkspaces: [
      {
        id: server.workspaceId,
        name: 'This workspace',
        contactTags: opt('contactTags') as { id: string; name: string }[],
        contactFields: opt('contactFields') as { key: string; label: string; type: never }[],
        lifecycleStages: opt('lifecycleStages') as { id: string; name: string }[],
        closeReasons: opt('closeReasons') as { id: string; name: string }[],
        members: Array.from(members.values()),
        templates: opt('templates') as { id: string; name: string; status: string }[],
      },
    ],
    registeredNodeTypes: entries.map((e) => e.type),
    codeRunnerAvailable: false,
  };
  return { entries, metadata, workspaceId: server.workspaceId, workspaceNodeTypes, templateOptions: [] };
}

/** Names the key's workspace on every node whose type has a workspace field
 * and does not name one yet. The field is hidden, so a node added from the
 * palette would otherwise fail validation on a value its user cannot enter;
 * the server stamps only triggers on save, never actions. */
export function withWorkspace(doc: WorkflowDefinition, catalog: MappedCatalog): WorkflowDefinition {
  let changed = false;
  const nodes = doc.nodes.map((n) => {
    if (!catalog.workspaceNodeTypes.has(n.type) || n.config.workspaceId) return n;
    changed = true;
    return { ...n, config: { ...n.config, workspaceId: catalog.workspaceId } };
  });
  return changed ? { ...doc, nodes } : doc;
}
