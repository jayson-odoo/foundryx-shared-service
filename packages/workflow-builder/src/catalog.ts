import { catalogEntry } from '@/lib/workflow-catalog';
import type {
  ActionCatalogEntry,
  NodeCatalogEntry,
  NodeFieldDef,
  WorkflowDefinition,
  WorkflowMetadata,
} from '@/types/workflows';
import type { MappedCatalog, ServerCatalog } from './types';

/** The one workspace a key reaches. The editor's workspace-scoped pickers read
 * the workspace a node names; a key has exactly one, so every node names this
 * stand-in while it is edited and the stand-in is dropped before a save. */
export const KEY_WORKSPACE_ID = 'key-workspace';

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
  for (const raw of server.nodes) {
    const type = str(raw.type);
    const kind = str(raw.kind);
    if (!type || (kind !== 'trigger' && kind !== 'action' && kind !== 'if')) continue;
    const known = catalogEntry(type);
    const fields = (Array.isArray(raw.fields) ? (raw.fields as Record<string, unknown>[]) : [])
      .filter((f) => !KEY_ONLY_FIELDS.has(str(f.key)))
      .map(mapField);
    const outputs = (Array.isArray(raw.outputs) ? (raw.outputs as { key: string; label: string }[]) : []).map(
      (o) => ({ key: o.key, label: o.label }),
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
    entities: [],
    omnichannelChannels: opt('channels') as { id: string; name: string }[],
    omnichannelWorkspaces: [
      {
        id: KEY_WORKSPACE_ID,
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
  return { entries, metadata, templateOptions: [] };
}

/** Names the key's one workspace on every node that has none, so the node
 * drawer's workspace-scoped pickers open on it. */
export function withKeyWorkspace(doc: WorkflowDefinition): WorkflowDefinition {
  return {
    ...doc,
    nodes: doc.nodes.map((n) =>
      n.kind === 'if' || n.config.workspaceId ? n : { ...n, config: { ...n.config, workspaceId: KEY_WORKSPACE_ID } },
    ),
  };
}

/** Drops the stand-in workspace; the server owns the workspace of every node. */
export function withoutKeyWorkspace(doc: WorkflowDefinition): WorkflowDefinition {
  return {
    ...doc,
    nodes: doc.nodes.map((n) => {
      if (n.config.workspaceId !== KEY_WORKSPACE_ID) return n;
      const { workspaceId: _drop, ...config } = n.config;
      return { ...n, config };
    }),
  };
}
