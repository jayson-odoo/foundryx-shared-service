'use client';

/**
 * Right-side node config drawer (plan sprint-2/08 D15, extended in 09). Renders
 * the selected node's fields from its catalog entry: mergeable text → the n8n
 * dynamic-content picker, `template`/`select` → a Select, `inputs` → the
 * manual-input editor, and the slice-09 field types - `entity`/`status`/`field`
 * pickers (resolved from the workflow metadata + the node's own `entityType`),
 * `cron` → the structured cron builder, `assignments` → the field-set editor.
 * IF nodes render a `<RuleBuilder>` over the upstream run-context facts.
 * Read-only unless the form's Edit toggle is on.
 */
import { useEffect, useId, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  Eye,
  Maximize2,
  Play,
  Plus,
  Trash2,
  TriangleAlert,
} from 'lucide-react';
import type { RuleFact, RuleFactType, RuleGroup } from '@/types/rules';
import { isCanvasDoc, type TemplateDocument } from '@/types/templates';
import type {
  NodeFieldDef,
  WorkflowAiOutputParam,
  WorkflowCodeInput,
  WorkflowDefinition,
  WorkflowEntityField,
  WorkflowFieldAssignment,
  WorkflowFormOption,
  WorkflowKeyValue,
  WorkflowManualInput,
  WorkflowMetadata,
  WorkflowNode,
  WorkflowNodeConfig,
  WorkflowOmnichannelWorkspace,
  WorkflowRunNode,
  WorkflowTriggerableEntity,
} from '@/types/workflows';
import { IncomingWebhookPanel } from '@/components/platform/workflow-canvas/incoming-webhook-panel';
import { CHANNEL_TYPES, channelCapabilities } from '@/lib/channel-capabilities';
import { cn } from '@/lib/utils';
import {
  actionCatalog,
  aiAgentChoices,
  catalogEntry,
  deniedNodePermissions,
  isNodeTypeRegistered,
  isPermissionDenied,
  needsHostStaff,
  REMOVE_STAGE,
  triggerCatalog,
} from '@/lib/workflow-catalog';
import {
  AI_OUTPUT_PARAM_KEY_RE,
  matchesShowWhen,
  nodeDisplayName,
  validAiOutputParams,
} from '@/lib/workflow-doc';
import {
  useBuilderAdapter,
  type HostAiAgents,
  type HostContactField,
  type HostContactFields,
  type HostStaff,
  type ContactTagCreator,
} from './builder-adapter';
import { BRANCH_TYPE, ownsPorts } from '@/lib/workflow-branch';
import { JUMP_TYPE } from '@/lib/workflow-jump';
import { BranchPaths } from './branch-paths';
import { JumpTo } from './jump-to';
import { ConditionRules } from './condition-rules';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogBody,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { MultiSelect } from '@/components/platform/multi-select';
import { SearchSelect } from '@/components/platform/search-select';
import { TemplateContentEditor } from '@/components/platform/template-preview/template-content-editor';
import { CodeCapabilities, CodeEditor } from './code-editor';
import { CodeInputsEditor } from './code-inputs-editor';
import { CronBuilder } from './cron-builder';
import { SendFileField } from './send-file-field';
import { ContactFieldValue, HostContactFieldValue } from './contact-field-value';
import { HttpHeadersEditor } from './http-headers-editor';
import {
  DynamicContentField,
  type DynamicContentGroup,
} from './dynamic-content-picker';

export interface TemplateOption {
  value: string;
  label: string;
}

export interface NodeConfigDrawerProps {
  node: WorkflowNode | null;
  doc: WorkflowDefinition;
  editing: boolean;
  templateOptions: TemplateOption[];
  /** Triggerable entities + their fields/statuses (D6). */
  metadata: WorkflowMetadata;
  onConfigChange: (nodeId: string, patch: WorkflowNodeConfig) => void;
  onDelete: (nodeId: string) => void;
  /** Quick-replace the node's catalog type (change trigger / replace action). */
  onReplaceNode?: (nodeId: string, newType: string) => void;
  /** Hide the delete control (e.g. the debug scratch editor). */
  allowDelete?: boolean;
  /** Debug: the selected node's captured run data (Logs → Debug in editor). */
  runData?: WorkflowRunNode | null;
  /** Debug: re-execute this node (staleness-aware). */
  onExecuteNode?: () => void;
  executeBusy?: boolean;
  canCode?: boolean;
  /** Gates the HTTP request node (`workflows.http`), same as `canCode`. */
  canHttp?: boolean;
  /** The workflow being edited - excluded from the `workflow.trigger` picker
   * (foolproof-UI: never offer an option the backend would refuse, plan 31
   * S3). Absent for a new/unsaved workflow (nothing to exclude yet). */
  currentWorkflowId?: string;
}

/** A trigger node's full output key list (static seed + entity record fields +
 * manual inputs) for the dynamic-content picker. */
export function triggerOutputItems(
  node: WorkflowNode,
  metadata: WorkflowMetadata,
): { key: string; label: string }[] {
  const entry = catalogEntry(node.type);
  const items = (entry?.outputs ?? []).map((o) => ({
    key: o.key,
    label: o.label,
  }));
  const entity = entityFor(node, metadata);
  if (entity) {
    for (const f of entity.fields) {
      items.push({
        key: `trigger.record.${f.key}`,
        label: `Record · ${f.label}`,
      });
    }
  }
  const form = formFor(node, metadata);
  if (form) {
    for (const f of form.fields) {
      items.push({
        key: `trigger.answers.${f.key}`,
        label: `Answer · ${f.label}`,
      });
    }
  }
  const inputs = node.config.inputs;
  if (Array.isArray(inputs)) {
    for (const input of inputs as WorkflowManualInput[]) {
      items.push({
        key: `trigger.input.${input.key}`,
        label: `Input · ${input.label || input.key}`,
      });
    }
  }
  return items;
}

/** "N node(s) back" - the n8n distance hint that tells two same-type nodes apart. */
function backHint(depth: number): string {
  return `${depth} node${depth === 1 ? '' : 's'} back`;
}

/** An `ai_agent.run` node's user-defined output params (plan sprint-4/17) -
 * they ARE its output schema, so the picker lists them as `nodes.<id>.<key>`. */
function aiOutputParams(node: WorkflowNode): WorkflowAiOutputParam[] {
  const params = node.config.outputParams;
  return validAiOutputParams(params);
}

function codeOutputParams(node: WorkflowNode): WorkflowAiOutputParam[] {
  return validAiOutputParams(node.config.outputs);
}

/** An `ai_agent.read_state` node's outputs are DYNAMIC: the accepted stateful
 * fields of the AI Agent it points at (so downstream reads them as
 * `nodes.<id>.<field>`), plus the reserved diagnostics. Read-only - it never
 * mutates state. */
export function readStateOutputParams(
  node: WorkflowNode,
  doc: WorkflowDefinition,
): WorkflowAiOutputParam[] {
  if (node.type !== 'ai_agent.read_state') return [];
  const targetId =
    typeof node.config.agentNodeId === 'string' ? node.config.agentNodeId : '';
  const target = targetId
    ? doc.nodes.find((n) => n.id === targetId)
    : undefined;
  const reserved: WorkflowAiOutputParam[] = [
    { key: 'stateRevision', type: 'number', description: 'State revision' },
    { key: 'pendingField', type: 'string', description: 'Pending field' },
    { key: 'exists', type: 'boolean', description: 'State exists' },
  ];
  const reservedKeys = new Set(reserved.map((p) => p.key));
  // Reserved diagnostics win over a same-named accepted field at runtime
  // (mirrors the backend's collision convention) - drop the duplicate here
  // so the picker never lists the same dotted key twice when a builder
  // names a stateful field `exists`, `stateRevision`, or `pendingField`.
  const fields = target
    ? aiOutputParams(target).filter(
        (p) => p.stateful === true && !reservedKeys.has(p.key),
      )
    : [];
  return [...fields, ...reserved];
}

function hasStatefulOutput(node: WorkflowNode): boolean {
  return aiOutputParams(node).some((param) => param.stateful === true);
}

function reachableAgentNodes(
  doc: WorkflowDefinition,
  nodeId: string,
): WorkflowNode[] {
  return ancestorsByDepth(doc, nodeId)
    .map(({ node }) => node)
    .filter(
      (candidate) =>
        candidate.type === 'ai_agent.run' && hasStatefulOutput(candidate),
    );
}

/** Ancestors of `nodeId` whose outputs are referenceable here (D7), closest
 * first, labelled by unique node name + distance. */
function upstreamGroups(
  doc: WorkflowDefinition,
  nodeId: string,
  metadata: WorkflowMetadata,
): DynamicContentGroup[] {
  const groups: DynamicContentGroup[] = [];
  for (const { node, depth } of ancestorsByDepth(doc, nodeId)) {
    const entry = catalogEntry(node.type);
    if (!entry) continue;
    const sourceLabel = nodeDisplayName(node, entry.label);
    if (node.kind === 'trigger') {
      groups.push({
        sourceLabel,
        hint: backHint(depth),
        items: triggerOutputItems(node, metadata),
      });
    } else if (node.kind === 'action') {
      const items = entry.outputs.map((o) => ({
        key: `nodes.${node.id}.${o.key}`,
        label: o.label,
      }));
      for (const p of aiOutputParams(node)) {
        items.push({
          key: `nodes.${node.id}.${p.key}`,
          label: p.description || p.key,
        });
      }
      for (const p of codeOutputParams(node)) {
        items.push({
          key: `nodes.${node.id}.${p.key}`,
          label: p.description || p.key,
        });
      }
      for (const p of readStateOutputParams(node, doc)) {
        items.push({
          key: `nodes.${node.id}.${p.key}`,
          label: p.description || p.key,
        });
      }
      groups.push({ sourceLabel, hint: backHint(depth), items });
    }
  }
  return groups;
}

/** Run-context facts for an IF node's rule builder - the same upstream outputs,
 * typed where the metadata knows the type (entity record fields), else string. */
function runContextFacts(
  doc: WorkflowDefinition,
  nodeId: string,
  metadata: WorkflowMetadata,
): RuleFact[] {
  const facts: RuleFact[] = [];
  const push = (
    key: string,
    label: string,
    type: RuleFactType,
    source: string,
    sourceLabel: string,
  ) => facts.push({ key, label, type, source, sourceLabel });

  for (const { node } of ancestorsByDepth(doc, nodeId)) {
    const entry = catalogEntry(node.type);
    const label = nodeDisplayName(node, entry?.label ?? node.type);
    if (node.kind === 'trigger') {
      push(
        'trigger.actor.name',
        'Actor name',
        'string',
        'trigger.actor',
        'Acting user',
      );
      push(
        'trigger.actor.email',
        'Actor email',
        'string',
        'trigger.actor',
        'Acting user',
      );
      const entity = entityFor(node, metadata);
      if (entity) {
        for (const f of entity.fields) {
          push(
            `trigger.record.${f.key}`,
            f.label,
            f.type,
            'trigger.record',
            `${entity.label} record`,
          );
        }
      }
      if (node.type === 'entity.status_changed') {
        push(
          'trigger.fromStatus',
          'From status',
          'string',
          'trigger',
          'Status change',
        );
        push(
          'trigger.toStatus',
          'To status',
          'string',
          'trigger',
          'Status change',
        );
      }
      const form = formFor(node, metadata);
      if (form) {
        for (const f of form.fields) {
          push(
            `trigger.answers.${f.key}`,
            f.label,
            'string',
            'trigger.answers',
            `${form.name} answers`,
          );
        }
      }
      const inputs = node.config.inputs;
      if (Array.isArray(inputs)) {
        for (const input of inputs as WorkflowManualInput[]) {
          push(
            `trigger.input.${input.key}`,
            input.label || input.key,
            'string',
            'trigger.input',
            'Run input',
          );
        }
      }
      // What the trigger itself says it sends (an omnichannel trigger's
      // contact, conversation and channel): without these a trigger with no
      // entity record offered only the two actor fields.
      const listed = new Set(facts.map((f) => f.key));
      for (const o of entry?.outputs ?? []) {
        if (listed.has(o.key)) continue;
        listed.add(o.key);
        push(o.key, o.label, o.type ?? 'string', 'trigger', label);
      }
    } else if (node.kind === 'action') {
      for (const o of entry?.outputs ?? []) {
        // An Ask a question answer has the type the step asks for.
        const numberAnswer =
          node.type === 'omnichannel.ask_question' &&
          o.key === 'answer' &&
          node.config.answerType === 'number';
        push(
          `nodes.${node.id}.${o.key}`,
          o.label,
          numberAnswer ? 'number' : (o.type ?? 'string'),
          `nodes.${node.id}`,
          label,
        );
      }
      for (const p of aiOutputParams(node)) {
        push(
          `nodes.${node.id}.${p.key}`,
          p.description || p.key,
          p.type === 'number'
            ? 'number'
            : p.type === 'boolean'
              ? 'boolean'
              : 'string',
          `nodes.${node.id}`,
          label,
        );
      }
      for (const p of codeOutputParams(node)) {
        push(
          `nodes.${node.id}.${p.key}`,
          p.description || p.key,
          p.type === 'number'
            ? 'number'
            : p.type === 'boolean'
              ? 'boolean'
              : 'string',
          `nodes.${node.id}`,
          label,
        );
      }
      for (const p of readStateOutputParams(node, doc)) {
        push(
          `nodes.${node.id}.${p.key}`,
          p.description || p.key,
          p.type === 'number'
            ? 'number'
            : p.type === 'boolean'
              ? 'boolean'
              : 'string',
          `nodes.${node.id}`,
          label,
        );
      }
    }
  }
  return facts;
}

/** Reverse-BFS ancestors of a node with their minimum distance (closest first
 * - n8n lists nearest nodes at the top). */
function ancestorsByDepth(
  doc: WorkflowDefinition,
  nodeId: string,
): { node: WorkflowNode; depth: number }[] {
  const parents = new Map<string, string[]>();
  for (const e of doc.edges)
    parents.set(e.target, [...(parents.get(e.target) ?? []), e.source]);
  const byId = new Map(doc.nodes.map((n) => [n.id, n]));
  const depthOf = new Map<string, number>();
  let frontier = parents.get(nodeId) ?? [];
  let depth = 1;
  while (frontier.length) {
    const next: string[] = [];
    for (const id of frontier) {
      if (depthOf.has(id)) continue;
      depthOf.set(id, depth);
      next.push(...(parents.get(id) ?? []));
    }
    frontier = next;
    depth++;
  }
  return Array.from(depthOf.entries())
    .map(([id, d]) => ({ node: byId.get(id)!, depth: d }))
    .filter((x) => x.node)
    .sort((a, b) => a.depth - b.depth);
}

/** The triggerable entity a node points at via `config.entityType`. */
function entityFor(
  node: WorkflowNode,
  metadata: WorkflowMetadata,
): WorkflowTriggerableEntity | undefined {
  const type = node.config.entityType;
  if (typeof type !== 'string' || !type) return undefined;
  return metadata.entities.find((e) => e.type === type);
}

/** The published form a `form.submitted` trigger points at via `config.formId`
 * - backs the dynamic `trigger.answers.<key>` outputs (slice 2). */
function formFor(
  node: WorkflowNode,
  metadata: WorkflowMetadata,
): WorkflowFormOption | undefined {
  const id = node.config.formId;
  if (typeof id !== 'string' || !id) return undefined;
  return (metadata.forms ?? []).find((f) => f.id === id);
}

/** The omnichannel workspace a node points at via `config.workspaceId` - backs
 * every workspace-scoped picker (tags/fields/stages/reasons/members, plan 31
 * §5.7). No workspace chosen ⇒ `undefined` ⇒ the dependent picker is disabled
 * with an empty option set (AC-WFP-03, foolproof-UI). */
function workspaceFor(
  node: WorkflowNode,
  metadata: WorkflowMetadata,
): WorkflowOmnichannelWorkspace | undefined {
  const id = node.config.workspaceId;
  if (typeof id !== 'string' || !id) return undefined;
  return (metadata.omnichannelWorkspaces ?? []).find((w) => w.id === id);
}

/** Every APPROVED WhatsApp template across every workspace - flattened
 * tenant-wide since `send_message`/`ask_question`'s `contactId` is a
 * merge-rendered run-context value with no workspace of its own to scope by
 * (plan 31 §5.3 - contract lists no `workspaceId` field for these actions). */
function approvedTemplateOptions(
  metadata: WorkflowMetadata,
): { value: string; label: string }[] {
  const seen = new Set<string>();
  const options: { value: string; label: string }[] = [];
  for (const workspace of metadata.omnichannelWorkspaces ?? []) {
    for (const template of workspace.templates ?? []) {
      if (template.status !== 'APPROVED' || seen.has(template.id)) continue;
      seen.add(template.id);
      options.push({ value: template.id, label: template.name });
    }
  }
  return options;
}

function ManualInputsEditor({
  inputs,
  editing,
  onChange,
}: {
  inputs: WorkflowManualInput[];
  editing: boolean;
  onChange: (next: WorkflowManualInput[]) => void;
}) {
  const update = (i: number, patch: Partial<WorkflowManualInput>) =>
    onChange(
      inputs.map((row, idx) => (idx === i ? { ...row, ...patch } : row)),
    );
  return (
    <div className="flex flex-col gap-2" data-testid="manual-inputs-editor">
      {inputs.map((row, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Input
            value={row.key}
            disabled={!editing}
            placeholder="key"
            aria-label={`Input ${i + 1} key`}
            onChange={(e) => update(i, { key: e.target.value })}
            className="flex-1"
          />
          <Input
            value={row.label}
            disabled={!editing}
            placeholder="label"
            aria-label={`Input ${i + 1} label`}
            onChange={(e) => update(i, { label: e.target.value })}
            className="flex-1"
          />
          {editing && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 shrink-0 text-destructive"
              aria-label={`Remove input ${i + 1}`}
              onClick={() => onChange(inputs.filter((_, idx) => idx !== i))}
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      ))}
      {editing && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-manual-input"
          onClick={() =>
            onChange([...inputs, { key: '', label: '', type: 'string' }])
          }
        >
          <Plus className="size-3.5" /> Add input
        </Button>
      )}
      {!inputs.length && !editing && (
        <p className="text-xs text-muted-foreground">No inputs.</p>
      )}
    </div>
  );
}

const SHORTCUT_VALUE_TYPES: { value: WorkflowManualInput['type']; label: string }[] = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'date', label: 'Date' },
  { value: 'boolean', label: 'Yes or no' },
  { value: 'list', label: 'List' },
];
const MAX_SHORTCUT_VALUES = 20;

/** The form a shortcut shows in a chat. A row's key is fixed when it is added,
 * so renaming it never breaks a step that already uses the value. */
function ShortcutFormEditor({
  inputs,
  editing,
  onChange,
}: {
  inputs: WorkflowManualInput[];
  editing: boolean;
  onChange: (next: WorkflowManualInput[]) => void;
}) {
  const update = (i: number, patch: Partial<WorkflowManualInput>) =>
    onChange(inputs.map((row, idx) => (idx === i ? { ...row, ...patch } : row)));
  const add = () => {
    let n = 1;
    while (inputs.some((row) => row.key === `field${n}`)) n += 1;
    onChange([...inputs, { key: `field${n}`, label: '', type: 'text', required: false }]);
  };
  return (
    <div className="flex flex-col gap-2" data-testid="shortcut-form-editor">
      {inputs.map((row, i) => (
        <div key={row.key} className="flex flex-col gap-2 rounded-md border border-border p-2">
          <div className="flex items-center gap-1.5">
            <Input
              value={row.label}
              disabled={!editing}
              placeholder="Name"
              aria-label={`Value ${i + 1} name`}
              onChange={(e) => update(i, { label: e.target.value })}
              className="flex-1"
            />
            {editing && (
              <Button
                type="button"
                variant="ghost"
                size="icon"
                className="size-8 shrink-0 text-destructive"
                aria-label={`Remove value ${i + 1}`}
                onClick={() => onChange(inputs.filter((_, idx) => idx !== i))}
              >
                <Trash2 className="size-3.5" />
              </Button>
            )}
          </div>
          <SearchSelect
            options={SHORTCUT_VALUE_TYPES}
            value={row.type === 'string' ? 'text' : row.type}
            onChange={(type) => update(i, { type: type as WorkflowManualInput['type'] })}
            ariaLabel={`Value ${i + 1} type`}
            disabled={!editing}
          />
          <label className="flex items-center gap-2 text-xs font-medium text-foreground">
            <input
              type="checkbox"
              checked={row.required === true}
              disabled={!editing}
              aria-label={`Value ${i + 1} required`}
              onChange={(e) => update(i, { required: e.target.checked })}
            />
            Required
          </label>
          {row.type === 'list' && (
            <ChoiceListEditor
              choices={row.options ?? []}
              editing={editing}
              onChange={(options) => update(i, { options })}
            />
          )}
        </div>
      ))}
      {editing && inputs.length < MAX_SHORTCUT_VALUES && (
        <Button type="button" variant="outline" size="sm" data-testid="add-shortcut-value" onClick={add}>
          <Plus className="size-3.5" /> Add value
        </Button>
      )}
      {!inputs.length && !editing && (
        <p className="text-xs text-muted-foreground">No values.</p>
      )}
    </div>
  );
}

/** Named values picked out of an incoming webhook's JSON. A row's key is fixed
 * when it is added, so renaming it never breaks a step. */
function WebhookValuesEditor({
  inputs,
  editing,
  onChange,
}: {
  inputs: WorkflowManualInput[];
  editing: boolean;
  onChange: (next: WorkflowManualInput[]) => void;
}) {
  const update = (i: number, patch: Partial<WorkflowManualInput>) =>
    onChange(inputs.map((row, idx) => (idx === i ? { ...row, ...patch } : row)));
  const add = () => {
    let n = 1;
    while (inputs.some((row) => row.key === `field${n}`)) n += 1;
    onChange([...inputs, { key: `field${n}`, label: '', type: 'text', path: '' }]);
  };
  return (
    <div className="flex flex-col gap-2" data-testid="webhook-values-editor">
      {inputs.map((row, i) => (
        <div key={row.key} className="flex items-center gap-1.5">
          <Input
            value={row.label}
            disabled={!editing}
            placeholder="Name"
            aria-label={`Value ${i + 1} name`}
            onChange={(e) => update(i, { label: e.target.value })}
            className="min-w-0 flex-1"
          />
          <Input
            value={row.path ?? ''}
            disabled={!editing}
            placeholder="order.total"
            aria-label={`Value ${i + 1} field`}
            onChange={(e) => update(i, { path: e.target.value })}
            className="min-w-0 flex-1 font-mono text-xs"
          />
          {editing && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 shrink-0 text-destructive"
              aria-label={`Remove value ${i + 1}`}
              onClick={() => onChange(inputs.filter((_, idx) => idx !== i))}
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      ))}
      {editing && inputs.length < MAX_SHORTCUT_VALUES && (
        <Button type="button" variant="outline" size="sm" data-testid="add-webhook-value" onClick={add}>
          <Plus className="size-3.5" /> Add value
        </Button>
      )}
      {!inputs.length && !editing && (
        <p className="text-xs text-muted-foreground">No values.</p>
      )}
    </div>
  );
}

/** field ← value rows for the entity.update action (D8). */
function AssignmentsEditor({
  assignments,
  fields,
  groups,
  editing,
  onChange,
}: {
  assignments: WorkflowFieldAssignment[];
  fields: WorkflowEntityField[];
  groups: DynamicContentGroup[];
  editing: boolean;
  onChange: (next: WorkflowFieldAssignment[]) => void;
}) {
  const update = (i: number, patch: Partial<WorkflowFieldAssignment>) =>
    onChange(
      assignments.map((row, idx) => (idx === i ? { ...row, ...patch } : row)),
    );
  return (
    <div className="flex flex-col gap-2" data-testid="assignments-editor">
      {assignments.map((row, i) => (
        <div key={i} className="flex items-start gap-1.5">
          <div className="w-32 shrink-0">
            <SearchSelect
              options={fields.map((f) => ({ value: f.key, label: f.label }))}
              value={row.field || null}
              onChange={(field) => update(i, { field })}
              ariaLabel={`Field ${i + 1}`}
              placeholder="Field…"
              disabled={!editing}
            />
          </div>
          <div className="flex-1">
            <DynamicContentField
              value={row.value}
              onChange={(value) => update(i, { value })}
              groups={groups}
              placeholder="Value"
              disabled={!editing}
              aria-label={`Value ${i + 1}`}
            />
          </div>
          {editing && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 shrink-0 text-destructive"
              aria-label={`Remove assignment ${i + 1}`}
              onClick={() =>
                onChange(assignments.filter((_, idx) => idx !== i))
              }
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      ))}
      {editing && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-assignment"
          onClick={() => onChange([...assignments, { field: '', value: '' }])}
        >
          <Plus className="size-3.5" /> Add field
        </Button>
      )}
      {!assignments.length && !editing && (
        <p className="text-xs text-muted-foreground">No fields set.</p>
      )}
    </div>
  );
}

/** `key ← value` rows shared by the HTTP request node's headers and the
 * Send message / Ask a question template-variable editors (plan 31 §5.3) -
 * values are mergeable (dynamic-content picker); a header's VALUE is never
 * traced server-side, but the editor itself is generic (the tracing rule is a
 * backend concern, S5). */
function KeyValueRowsEditor({
  rows,
  editing,
  groups,
  keyPlaceholder,
  onChange,
}: {
  rows: WorkflowKeyValue[];
  editing: boolean;
  groups: DynamicContentGroup[];
  keyPlaceholder: string;
  onChange: (next: WorkflowKeyValue[]) => void;
}) {
  const update = (i: number, patch: Partial<WorkflowKeyValue>) =>
    onChange(rows.map((row, idx) => (idx === i ? { ...row, ...patch } : row)));
  return (
    <div className="flex flex-col gap-2" data-testid="key-value-editor">
      {rows.map((row, i) => (
        <div key={i} className="flex items-start gap-1.5">
          <Input
            value={row.key}
            disabled={!editing}
            placeholder={keyPlaceholder}
            aria-label={`Key ${i + 1}`}
            onChange={(e) => update(i, { key: e.target.value })}
            className="w-28 shrink-0"
          />
          <div className="flex-1">
            <DynamicContentField
              value={row.value}
              onChange={(value) => update(i, { value })}
              groups={groups}
              placeholder="Value"
              disabled={!editing}
              aria-label={`Value ${i + 1}`}
            />
          </div>
          {editing && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 shrink-0 text-destructive"
              aria-label={`Remove row ${i + 1}`}
              onClick={() => onChange(rows.filter((_, idx) => idx !== i))}
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      ))}
      {editing && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-key-value"
          onClick={() => onChange([...rows, { key: '', value: '' }])}
        >
          <Plus className="size-3.5" /> Add row
        </Button>
      )}
      {!rows.length && !editing && (
        <p className="text-xs text-muted-foreground">No entries.</p>
      )}
    </div>
  );
}

/** Ask a question's `choice` answer-type option list (D-A5-18, capped at 10 -
 * module constant, §5.3 "Caps"). */
const MAX_CHOICES = 10;

function ChoiceListEditor({
  choices,
  editing,
  onChange,
}: {
  choices: string[];
  editing: boolean;
  onChange: (next: string[]) => void;
}) {
  const update = (i: number, v: string) =>
    onChange(choices.map((c, idx) => (idx === i ? v : c)));
  return (
    <div className="flex flex-col gap-2" data-testid="choice-list-editor">
      {choices.map((c, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Input
            value={c}
            disabled={!editing}
            placeholder={`Choice ${i + 1}`}
            aria-label={`Choice ${i + 1}`}
            onChange={(e) => update(i, e.target.value)}
            className="flex-1"
          />
          {editing && (
            <Button
              type="button"
              variant="ghost"
              size="icon"
              className="size-8 shrink-0 text-destructive"
              aria-label={`Remove choice ${i + 1}`}
              onClick={() => onChange(choices.filter((_, idx) => idx !== i))}
            >
              <Trash2 className="size-3.5" />
            </Button>
          )}
        </div>
      ))}
      {editing && choices.length < MAX_CHOICES && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-choice"
          onClick={() => onChange([...choices, ''])}
        >
          <Plus className="size-3.5" /> Add choice
        </Button>
      )}
      {!choices.length && !editing && (
        <p className="text-xs text-muted-foreground">No choices.</p>
      )}
    </div>
  );
}

const AI_PARAM_TYPES: {
  value: WorkflowAiOutputParam['type'];
  label: string;
}[] = [
  { value: 'string', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'boolean', label: 'Boolean' },
  { value: 'enum', label: 'Enum' },
];

/** key · type · description · required rows for the AI Agent action's
 * structured-output schema (plan sprint-4/17). Invalid rows and duplicate
 * keys surface inline and block publish through the shared document validator. */
export function OutputParamsEditor({
  params,
  editing,
  onChange,
  allowStateful = true,
}: {
  params: WorkflowAiOutputParam[];
  editing: boolean;
  onChange: (next: WorkflowAiOutputParam[]) => void;
  allowStateful?: boolean;
}) {
  const update = (i: number, patch: Partial<WorkflowAiOutputParam>) =>
    onChange(
      params.map((row, idx) =>
        idx === i
          ? ({
              ...(row as unknown as Record<string, unknown>),
              ...patch,
            } as WorkflowAiOutputParam)
          : row,
      ),
    );
  const keyCounts = new Map<string, number>();
  for (const raw of params as unknown[]) {
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) continue;
    const key = (raw as Record<string, unknown>).key;
    if (typeof key === 'string' && key)
      keyCounts.set(key, (keyCounts.get(key) ?? 0) + 1);
  }
  return (
    <div className="flex flex-col gap-2" data-testid="output-params-editor">
      {params.map((raw, i) => {
        const row =
          typeof raw === 'object' && raw !== null && !Array.isArray(raw)
            ? (raw as unknown as Record<string, unknown>)
            : {};
        const key = typeof row.key === 'string' ? row.key : '';
        const type = typeof row.type === 'string' ? row.type : '';
        const description =
          typeof row.description === 'string' ? row.description : '';
        const required = row.required === true;
        const stateful = row.stateful === true;
        const enumValues = Array.isArray(row.enumValues)
          ? row.enumValues.filter(
              (value): value is string => typeof value === 'string',
            )
          : [];
        const duplicate = (keyCounts.get(key) ?? 0) > 1;
        const issue = !key.trim()
          ? 'Key is required.'
          : key !== key.trim()
            ? 'Key must be trimmed.'
            : !AI_OUTPUT_PARAM_KEY_RE.test(key)
              ? 'Key must start with a letter or underscore and use only letters, numbers, and underscores.'
              : duplicate
                ? 'Key must be unique.'
                : !['string', 'number', 'boolean', 'enum'].includes(type)
                  ? 'Type must be string, number, or boolean.'
                  : undefined;
        return (
          <div
            key={i}
            className="flex flex-col gap-1.5 rounded-lg border border-input p-2"
          >
            <div className="flex items-center gap-1.5">
              <Input
                value={key}
                disabled={!editing}
                placeholder="key"
                aria-label={`Parameter ${i + 1} key`}
                aria-invalid={Boolean(issue)}
                onChange={(e) => update(i, { key: e.target.value })}
                className={cn('flex-1', issue && 'border-destructive')}
              />
              <div className="w-28 shrink-0">
                <SearchSelect
                  options={AI_PARAM_TYPES}
                  value={type}
                  onChange={(v) => {
                    const nextType = (v ??
                      'string') as WorkflowAiOutputParam['type'];
                    update(i, {
                      type: nextType,
                      ...(nextType === 'enum'
                        ? {
                            enumValues: enumValues.length
                              ? enumValues
                              : ['', ''],
                          }
                        : { enumValues: undefined }),
                    });
                  }}
                  ariaLabel={`Parameter ${i + 1} type`}
                  placeholder="Type…"
                  disabled={!editing}
                />
              </div>
              {editing && (
                <div className="flex shrink-0 items-center gap-0.5">
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-8"
                    aria-label={`Move parameter ${i + 1} up`}
                    disabled={i === 0}
                    onClick={() => {
                      const next = [...params];
                      [next[i - 1], next[i]] = [next[i], next[i - 1]];
                      onChange(next);
                    }}
                  >
                    <ArrowUp className="size-3.5" />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-8"
                    aria-label={`Move parameter ${i + 1} down`}
                    disabled={i === params.length - 1}
                    onClick={() => {
                      const next = [...params];
                      [next[i], next[i + 1]] = [next[i + 1], next[i]];
                      onChange(next);
                    }}
                  >
                    <ArrowDown className="size-3.5" />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    className="size-8 text-destructive"
                    aria-label={`Remove parameter ${i + 1}`}
                    onClick={() =>
                      onChange(params.filter((_, idx) => idx !== i))
                    }
                  >
                    <Trash2 className="size-3.5" />
                  </Button>
                </div>
              )}
            </div>
            {issue && (
              <p className="text-xs text-destructive" role="alert">
                {issue}
              </p>
            )}
            <div className="flex items-center gap-1.5">
              <Input
                value={description}
                disabled={!editing}
                placeholder="Description"
                aria-label={`Parameter ${i + 1} description`}
                onChange={(e) => update(i, { description: e.target.value })}
                className="flex-1"
              />
              <label className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                <input
                  type="checkbox"
                  checked={required}
                  disabled={!editing}
                  aria-label={`Parameter ${i + 1} required`}
                  onChange={(e) => update(i, { required: e.target.checked })}
                />
                Required
              </label>
              {allowStateful && (
                <label className="flex shrink-0 items-center gap-1.5 text-xs text-muted-foreground">
                  <input
                    type="checkbox"
                    checked={stateful}
                    disabled={!editing}
                    aria-label={`Parameter ${i + 1} stateful`}
                    onChange={(e) => update(i, { stateful: e.target.checked })}
                  />
                  Stateful
                </label>
              )}
            </div>
            {type === 'enum' && (
              <div
                className="flex flex-col gap-1.5 rounded-md bg-muted/40 p-2"
                data-testid={`enum-values-${i + 1}`}
              >
                <div className="text-2xs font-medium text-muted-foreground">
                  Enum values
                </div>
                {enumValues.map((enumValue, enumIndex) => (
                  <div key={enumIndex} className="flex items-center gap-1.5">
                    <Input
                      value={enumValue}
                      disabled={!editing}
                      aria-label={`Parameter ${i + 1} enum value ${enumIndex + 1}`}
                      aria-invalid={
                        !enumValue.trim() ||
                        enumValues.filter((item) => item === enumValue).length >
                          1
                      }
                      onChange={(event) => {
                        const next = enumValues.map((item, itemIndex) =>
                          itemIndex === enumIndex ? event.target.value : item,
                        );
                        update(i, { enumValues: next });
                      }}
                    />
                    {editing && (
                      <div className="flex shrink-0 items-center gap-0.5">
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="size-8"
                          aria-label={`Move enum value ${enumIndex + 1} up`}
                          disabled={enumIndex === 0}
                          onClick={() => {
                            const next = [...enumValues];
                            [next[enumIndex - 1], next[enumIndex]] = [
                              next[enumIndex],
                              next[enumIndex - 1],
                            ];
                            update(i, { enumValues: next });
                          }}
                        >
                          <ArrowUp className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="size-8"
                          aria-label={`Move enum value ${enumIndex + 1} down`}
                          disabled={enumIndex === enumValues.length - 1}
                          onClick={() => {
                            const next = [...enumValues];
                            [next[enumIndex], next[enumIndex + 1]] = [
                              next[enumIndex + 1],
                              next[enumIndex],
                            ];
                            update(i, { enumValues: next });
                          }}
                        >
                          <ArrowDown className="size-3.5" />
                        </Button>
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          className="size-8 text-destructive"
                          aria-label={`Remove enum value ${enumIndex + 1}`}
                          onClick={() =>
                            update(i, {
                              enumValues: enumValues.filter(
                                (_, itemIndex) => itemIndex !== enumIndex,
                              ),
                            })
                          }
                        >
                          <Trash2 className="size-3.5" />
                        </Button>
                      </div>
                    )}
                  </div>
                ))}
                {editing && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={() =>
                      update(i, { enumValues: [...enumValues, ''] })
                    }
                  >
                    <Plus className="size-3.5" /> Add value
                  </Button>
                )}
                {enumValues.length < 2 && (
                  <p className="text-xs text-destructive">
                    Enum needs at least two values.
                  </p>
                )}
                {enumValues.some(
                  (item, itemIndex) =>
                    !item.trim() || enumValues.indexOf(item) !== itemIndex,
                ) && (
                  <p className="text-xs text-destructive">
                    Values must be nonblank and unique.
                  </p>
                )}
              </div>
            )}
          </div>
        );
      })}
      {editing && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          data-testid="add-output-param"
          onClick={() =>
            onChange([...params, { key: '', type: 'string', required: true }])
          }
        >
          <Plus className="size-3.5" /> Add parameter
        </Button>
      )}
      {!params.length && !editing && (
        <p className="text-xs text-muted-foreground">No output parameters.</p>
      )}
    </div>
  );
}

/** A tag picker that can also make the tag typed into its search. */
function TagSelect({
  creator,
  options,
  value,
  onChange,
  onCreated,
  onError,
  ariaLabel,
  placeholder,
  disabled,
}: {
  creator: ContactTagCreator;
  options: { value: string; label: string }[];
  value: string | null;
  onChange: (value: string) => void;
  onCreated: (tag: { value: string; label: string }) => void;
  onError: (message: string) => void;
  ariaLabel: string;
  placeholder: string;
  disabled: boolean;
}) {
  const [creating, setCreating] = useState(false);
  const pick = async (picked: string) => {
    if (options.some((o) => o.value === picked)) {
      onChange(picked);
      return;
    }
    const name = picked.trim();
    if (!name) return;
    setCreating(true);
    try {
      const tag = await creator.create(name);
      onCreated({ value: tag.id, label: tag.name });
      onChange(tag.id);
    } catch {
      onError(`Could not create the tag "${name}".`);
    } finally {
      setCreating(false);
    }
  };
  return (
    <SearchSelect
      options={options}
      value={value}
      onChange={pick}
      ariaLabel={ariaLabel}
      placeholder={placeholder}
      searchPlaceholder="Search tags…"
      emptyText="No tags match."
      allowCustom
      customLabel={(q) => `Create tag "${q}"`}
      disabled={disabled || creating}
    />
  );
}

/** The Update contact field dropdown over the host's own field list, read
 * when the drawer opens, with New custom field when the host can make one. */
/** The unset choice of an optional picker. */
const NONE = '__none__';

/** What leaving each of Ask a question's save pickers unset is called. */
const ASK_NONE_LABELS: Record<string, string> = {
  saveFieldKey: 'Do not save',
  saveTagId: 'No tag',
};

function HostContactFieldSelect({
  host,
  value,
  onChange,
  onError,
  ariaLabel,
  disabled,
  noneLabel,
}: {
  host: HostContactFields;
  value: string | null;
  /** An optional field: the choice that leaves it unset. */
  noneLabel?: string;
  onChange: (key: string) => void;
  onError: (message: string) => void;
  ariaLabel: string;
  disabled: boolean;
}) {
  const [fields, setFields] = useState<HostContactField[] | null>(null);
  const [creating, setCreating] = useState(false);
  useEffect(() => {
    let current = true;
    host.list().then(
      (list) => {
        if (current) setFields(list);
      },
      () => {
        if (current) {
          setFields([]);
          onError('The contact fields could not be loaded.');
        }
      },
    );
    return () => {
      current = false;
    };
    // `onError` is a fresh function per render; the list is read once per host.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [host]);

  const list = fields ?? [];
  const groups: { label: string; options: { value: string; label: string }[] }[] = [];
  for (const f of list) {
    const label = f.group ?? 'Fields';
    const option = { value: f.key, label: f.label };
    const group = groups.find((g) => g.label === label);
    if (group) group.options.push(option);
    else groups.push({ label, options: [option] });
  }
  const create = host.onAddField;
  if (noneLabel) groups.unshift({ label: '', options: [{ value: NONE, label: noneLabel }] });

  const pick = (picked: string) => {
    if (picked === NONE) {
      onChange('');
      return;
    }
    if (list.some((f) => f.key === picked)) {
      onChange(picked);
      return;
    }
    // A value the list does not hold is the typed name of a new field.
    if (!create) return;
    setCreating(true);
    create(picked).then(
      (made) => {
        setFields((prev) => [...(prev ?? []), made]);
        onChange(made.key);
        setCreating(false);
      },
      (err: unknown) => {
        setCreating(false);
        onError(
          err instanceof Error && err.message
            ? err.message
            : `The field "${picked}" could not be made.`,
        );
      },
    );
  };

  const known = value ? list.find((f) => f.key === value) : undefined;
  return (
    <SearchSelect
      groups={groups}
      value={known ? known.key : null}
      onChange={pick}
      ariaLabel={ariaLabel}
      placeholder={
        fields === null
          ? 'Loading fields…'
          : value && !known
            ? value
            : 'Choose a field…'
      }
      searchPlaceholder="Search fields…"
      emptyText="No fields match."
      allowCustom={Boolean(create)}
      customLabel={(q) => `New custom field "${q}"`}
      disabled={disabled || fields === null || creating}
    />
  );
}

/** The list entry that clears an optional staff filter. */
const ANYONE = '__anyone__';

/** What the pickers over a host's own list say, per kind of list. */
const HOST_LISTS = {
  staff: {
    failed: 'The staff list could not be loaded.',
    loading: 'Loading staff…',
    choose: 'Choose a person…',
    search: 'Search staff…',
    empty: 'No staff match.',
    unnamed: 'No longer listed',
  },
  aiAgents: {
    failed: 'The AI agents could not be loaded.',
    loading: 'Loading AI agents…',
    choose: 'Choose an AI agent…',
    search: 'Search AI agents…',
    empty: 'No AI agents match.',
    unnamed: 'Name not loaded',
  },
};

/** The Assign to pickers over the host's own staff or AI agents, read when the
 * drawer opens. A stored one the host no longer lists stays visible, so it can
 * be taken out. */
function HostListPicker({
  kind,
  host,
  multiple,
  optional = false,
  value,
  onChange,
  onError,
  ariaLabel,
  help,
  disabled,
}: {
  kind: keyof typeof HOST_LISTS;
  host: HostStaff | HostAiAgents | undefined;
  multiple: boolean;
  optional?: boolean;
  value: unknown;
  onChange: (value: string | string[]) => void;
  onError: (message: string) => void;
  ariaLabel: string;
  help?: string;
  disabled: boolean;
}) {
  const words = HOST_LISTS[kind];
  const helpId = useId();
  const [listed, setListed] = useState<{ id: string; name: string }[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let current = true;
    (host ? host.list() : Promise.resolve([])).then(
      (list) => {
        if (current) setListed(list);
      },
      () => {
        if (current) {
          setListed([]);
          setFailed(true);
          onError(words.failed);
        }
      },
    );
    return () => {
      current = false;
    };
    // `onError` is a fresh function per render; the list is read once per host.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [host]);

  const picked = (Array.isArray(value) ? value : [value]).filter(
    (id): id is string => typeof id === 'string' && id !== '',
  );
  const options = (listed ?? []).map((s) => ({ value: s.id, label: s.name }));
  if (listed !== null) {
    for (const id of picked) {
      if (!options.some((o) => o.value === id)) {
        options.push({ value: id, label: failed || !host ? words.unnamed : 'No longer listed' });
      }
    }
  }
  const off = disabled || listed === null;

  if (multiple) {
    return (
      <MultiSelect
        named
        options={options}
        value={picked}
        onChange={onChange}
        ariaLabel={ariaLabel}
        placeholder={listed === null ? words.loading : 'Choose people…'}
        searchPlaceholder={words.search}
        emptyText={words.empty}
        disabled={off}
      />
    );
  }
  const select = (
    <SearchSelect
      options={optional ? [{ value: ANYONE, label: 'Anyone' }, ...options] : options}
      value={listed === null ? null : (picked[0] ?? null)}
      onChange={(v) => onChange(v === ANYONE ? '' : v)}
      ariaLabel={ariaLabel}
      ariaDescribedBy={help ? helpId : undefined}
      placeholder={listed === null ? words.loading : optional ? 'Anyone' : words.choose}
      searchPlaceholder={words.search}
      emptyText={words.empty}
      disabled={off}
    />
  );
  if (!help) return select;
  return (
    <>
      {select}
      <p id={helpId} className="text-2xs text-muted-foreground">
        {help}
      </p>
    </>
  );
}

/** Field types whose options come from the chosen workspace (plan 31 §5.7) -
 * changing the workspace invalidates any of them already selected
 * (AC-WFP-03: never leave a stale pick from the old workspace). Module-scope
 * (plan 31 S3 review nit) - a fresh `Set` per render bought nothing. */
const WORKSPACE_SCOPED_TYPES = new Set<NodeFieldDef['type']>([
  'omnichannelTag',
  'omnichannelTags',
  'omnichannelContactField',
  'omnichannelLifecycleStage',
  'omnichannelLifecycleStages',
  'omnichannelCloseReason',
  'omnichannelMember',
]);

export function NodeConfigDrawer({
  node,
  doc,
  editing: requestedEditing,
  templateOptions,
  metadata,
  onConfigChange,
  onDelete,
  onReplaceNode,
  allowDelete = true,
  runData,
  onExecuteNode,
  executeBusy,
  canCode = true,
  canHttp = true,
  currentWorkflowId,
}: NodeConfigDrawerProps) {
  const {
    templates: templateEngineService,
    contactFields: hostContactFields,
    staff: hostStaff,
    aiAgents: hostAiAgents,
    tags: tagCreator,
    files: workflowFiles,
    secrets: workflowSecrets,
    notifyError,
  } = useBuilderAdapter();
  // Tags made here are not in the loaded catalog yet.
  const [createdTags, setCreatedTags] = useState<{ value: string; label: string }[]>([]);
  const [emailDialogOpen, setEmailDialogOpen] = useState(false);
  const [templatePreviewOpen, setTemplatePreviewOpen] = useState(false);
  if (!node) {
    return (
      <div className="px-1 py-8 text-center text-xs text-muted-foreground">
        Select a node to configure it.
      </div>
    );
  }
  const denied = deniedNodePermissions({ code: canCode, http: canHttp });
  const editing = requestedEditing && !isPermissionDenied(catalogEntry(node.type), denied);
  const entry = catalogEntry(node.type);
  const groups = upstreamGroups(doc, node.id, metadata);
  const entity = entityFor(node, metadata);
  const displayName = nodeDisplayName(node, entry?.label ?? node.type);
  const requiresConnection =
    entry && entry.kind === 'action' ? entry.requiresConnection : undefined;
  const missingConnection =
    requiresConnection &&
    metadata.connections &&
    !metadata.connections[requiresConnection];
  const missingCodeRunner =
    node.type === 'code.run' && metadata.codeRunnerAvailable === false;
  const duplicateName =
    node.kind !== 'if' &&
    doc.nodes.some(
      (o) =>
        o.id !== node.id &&
        nodeDisplayName(o, catalogEntry(o.type)?.label ?? o.type) ===
          displayName,
    );
  // Quick-replace within the same kind (ports stay compatible).
  const replaceOptions = (
    node.kind === 'trigger' ? triggerCatalog() : actionCatalog()
  )
    .filter(
      (e) =>
        !isPermissionDenied(e, denied) &&
        isNodeTypeRegistered(e, metadata.registeredNodeTypes) &&
        (e.type === node.type || Boolean(hostStaff) || !needsHostStaff(e)) &&
        !ownsPorts(e.type),
    )
    .map((e) => ({ value: e.type, label: e.label }));

  /** Changing the entity invalidates its dependent pickers. */
  const changeEntity = (key: string, value: string) => {
    const patch: WorkflowNodeConfig = { [key]: value };
    for (const dep of ['fromStatus', 'toStatus', 'field'] as const) {
      if (dep in node.config) patch[dep] = '';
    }
    if ('assignments' in node.config) patch.assignments = [];
    onConfigChange(node.id, patch);
  };

  const changeWorkspace = (key: string, value: string) => {
    const patch: WorkflowNodeConfig = { [key]: value };
    for (const f of entry?.fields ?? []) {
      if (WORKSPACE_SCOPED_TYPES.has(f.type)) patch[f.key] = f.type === 'omnichannelTags' ? [] : '';
    }
    onConfigChange(node.id, patch);
  };

  /** AC-WFP-04: switching a controlling field (assign mode, ask answer type,
   * HTTP body mode, send-message message type) clears its now-hidden
   * dependents from `config` rather than leaving a stale, invisible value. */
  const clearHiddenOnChange = (
    changedKey: string,
    nextValue: string,
  ): WorkflowNodeConfig => {
    const patch: WorkflowNodeConfig = {};
    const probe = { ...node.config, [changedKey]: nextValue };
    for (const f of entry?.fields ?? []) {
      if (f.showWhen?.field !== changedKey) continue;
      if (matchesShowWhen(probe, f.showWhen, entry?.fields)) continue;
      const existing = node.config[f.key];
      patch[f.key] = Array.isArray(existing) ? [] : '';
    }
    return patch;
  };

  /** A picker's new value. Another contact field takes another kind of value,
   * so Update contact field's old one goes with it. */
  const pickPatch = (key: string, picked: string): WorkflowNodeConfig =>
    node.type === 'omnichannel.update_field' &&
    key === 'fieldKey' &&
    picked !== node.config.fieldKey &&
    node.config.value
      ? { [key]: picked, value: '' }
      : { [key]: picked };

  const renderField = (field: NodeFieldDef) => {
    const value = node.config[field.key];
    const labelEl = (
      <Label className="text-xs font-medium text-foreground">
        {field.label}
        {field.required && <span className="text-destructive"> *</span>}
      </Label>
    );
    const wrap = (children: React.ReactNode) => (
      <div key={field.key} className="flex flex-col gap-1.5">
        {labelEl}
        {children}
        {field.help && (
          <p className="text-2xs text-muted-foreground">{field.help}</p>
        )}
      </div>
    );

    if (field.type === 'inputs') {
      return wrap(
        <ManualInputsEditor
          inputs={Array.isArray(value) ? (value as WorkflowManualInput[]) : []}
          editing={editing}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'shortcutForm') {
      return wrap(
        <ShortcutFormEditor
          inputs={Array.isArray(value) ? (value as WorkflowManualInput[]) : []}
          editing={editing}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'webhookValues') {
      return wrap(
        <WebhookValuesEditor
          inputs={Array.isArray(value) ? (value as WorkflowManualInput[]) : []}
          editing={editing}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'incomingWebhook') {
      return wrap(
        <IncomingWebhookPanel workflowId={currentWorkflowId} config={node.config} editing={editing} />,
      );
    }

    if (field.type === 'entity') {
      const options = metadata.entities
        .filter((e) => {
          if (field.entityFilter === 'status') return e.hasStatus;
          if (field.entityFilter === 'shortcut') return e.supportsShortcut;
          return true;
        })
        .map((e) => ({ value: e.type, label: e.label }));
      return wrap(
        <SearchSelect
          options={options}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => changeEntity(field.key, v)}
          ariaLabel={field.label}
          placeholder="Choose an entity…"
          searchPlaceholder="Search entities…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'status') {
      const statuses = entity?.statuses ?? [];
      return wrap(
        <SearchSelect
          options={statuses}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder={
            entity
              ? field.required
                ? 'Choose a status…'
                : 'Any status'
              : 'Choose an entity first'
          }
          searchPlaceholder="Search statuses…"
          disabled={!editing || !entity}
        />,
      );
    }

    if (field.type === 'field') {
      const fieldOptions = (entity?.fields ?? []).map((f) => ({
        value: f.key,
        label: f.label,
      }));
      return wrap(
        <SearchSelect
          options={fieldOptions}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder={entity ? 'Choose a field…' : 'Choose an entity first'}
          searchPlaceholder="Search fields…"
          disabled={!editing || !entity}
        />,
      );
    }

    if (field.type === 'omnichannelChannel') {
      // Explicit "All channels" option first (foolproof-UI: the unset state is
      // a real, visible choice - not an empty picker).
      // Send message picks the one channel to send on; a trigger filters.
      const unset =
        node.type === 'omnichannel.send_message'
          ? 'Same channel as the customer'
          : 'All channels';
      const channelOptions = [
        { value: '__all__', label: unset },
        ...(metadata.omnichannelChannels ?? []).map((c) => ({
          value: c.id,
          label: c.name,
        })),
      ];
      const selected = typeof value === 'string' && value ? value : '__all__';
      return wrap(
        <SearchSelect
          options={channelOptions}
          value={selected}
          onChange={(v) =>
            onConfigChange(node.id, { [field.key]: v === '__all__' ? null : v })
          }
          ariaLabel={field.label}
          placeholder={unset}
          searchPlaceholder="Search channels…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'omnichannelFile') {
      const text = (key: string) =>
        typeof node.config[key] === 'string' ? (node.config[key] as string) : '';
      return wrap(
        <SendFileField
          key={node.id}
          files={workflowFiles}
          value={typeof value === 'string' ? value : ''}
          fileName={text('fileName')}
          fileKind={text('fileKind')}
          channelType={
            metadata.omnichannelChannels?.find((c) => c.id === node.config.channelId)
              ?.channelType
          }
          groups={groups}
          disabled={!editing}
          onChange={(patch) => onConfigChange(node.id, patch)}
          onError={notifyError}
        />,
      );
    }

    if (field.type === 'omnichannelChannelType') {
      // Plan 32 / A7a S6 (AC-CHN-58) - static vocabulary (no workflow-
      // metadata round trip needed), same "All types" unset-state pattern
      // as `omnichannelChannel` above.
      const typeOptions = [
        { value: '__all__', label: 'All types' },
        ...CHANNEL_TYPES.map((t) => ({ value: t, label: channelCapabilities(t).label })),
      ];
      const selectedType = typeof value === 'string' && value ? value : '__all__';
      return wrap(
        <SearchSelect
          options={typeOptions}
          value={selectedType}
          onChange={(v) =>
            onConfigChange(node.id, { [field.key]: v === '__all__' ? null : v })
          }
          ariaLabel={field.label}
          placeholder="All types"
          searchPlaceholder="Search channel types…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'aiAgent') {
      const agentOptions = (metadata.aiAgents ?? []).map((a) => ({
        value: a.id,
        label: a.model ? `${a.name} · ${a.model}` : a.name,
      }));
      return wrap(
        <SearchSelect
          options={agentOptions}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder="Choose an agent…"
          searchPlaceholder="Search agents…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'team') {
      const teamOptions = (metadata.teams ?? []).map((t) => ({ value: t.id, label: t.name }));
      return wrap(
        <SearchSelect
          options={teamOptions}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder="Choose a team…"
          searchPlaceholder="Search teams…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'outputSchema') {
      return wrap(
        <OutputParamsEditor
          params={
            Array.isArray(value) ? (value as WorkflowAiOutputParam[]) : []
          }
          editing={editing}
          allowStateful={node.type === 'ai_agent.run'}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'clarificationOutput') {
      const hasState = aiOutputParams(node).some((param) => param.stateful);
      if (!hasState) return null;
      const options = aiOutputParams(node)
        .filter((param) => param.type === 'string' && !param.stateful)
        .map((param) => ({
          value: param.key,
          label: param.description || param.key,
        }));
      return wrap(
        <SearchSelect
          options={options}
          value={typeof value === 'string' && value ? value : null}
          onChange={(selected) =>
            onConfigChange(node.id, { [field.key]: selected })
          }
          ariaLabel={field.label}
          placeholder="Choose a transient Text output…"
          searchPlaceholder="Search outputs…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'agentNode') {
      const options = reachableAgentNodes(doc, node.id).map((candidate) => ({
        value: candidate.id,
        label: nodeDisplayName(
          candidate,
          catalogEntry(candidate.type)?.label ?? candidate.type,
        ),
      }));
      return wrap(
        <>
          <SearchSelect
            options={options}
            value={typeof value === 'string' && value ? value : null}
            onChange={(selected) =>
              onConfigChange(node.id, { [field.key]: selected })
            }
            ariaLabel={field.label}
            placeholder="Choose an earlier AI Agent…"
            searchPlaceholder="Search agents…"
            disabled={!editing}
          />
          {options.length === 0 && (
            <div
              className="flex items-start gap-2 rounded-md border border-amber-400/50 bg-amber-50/60 p-2.5 text-xs text-amber-700 dark:bg-amber-950/20 dark:text-amber-400"
              data-testid="agent-node-warning"
            >
              <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
              <span>Add a stateful AI Agent upstream first.</span>
            </div>
          )}
        </>,
      );
    }

    if (field.type === 'code') {
      return wrap(
        <CodeEditor
          value={typeof value === 'string' ? value : ''}
          editing={editing}
          onChange={(source) =>
            onConfigChange(node.id, { [field.key]: source })
          }
        />,
      );
    }

    if (field.type === 'codeInputs') {
      return wrap(
        <CodeInputsEditor
          inputs={Array.isArray(value) ? (value as WorkflowCodeInput[]) : []}
          groups={groups}
          editing={editing}
          onChange={(inputs) =>
            onConfigChange(node.id, { [field.key]: inputs })
          }
        />,
      );
    }

    if (field.type === 'codeCapabilities') {
      return wrap(<CodeCapabilities items={metadata.codeCapabilities} />);
    }

    if (field.type === 'form') {
      const formOptions = (metadata.forms ?? []).map((f) => ({
        value: f.id,
        label: f.name,
      }));
      return wrap(
        <SearchSelect
          options={formOptions}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder="Choose a form…"
          searchPlaceholder="Search forms…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'cron') {
      return wrap(
        <CronBuilder
          key={node.id}
          cron={typeof value === 'string' ? value : ''}
          timezone={
            typeof node.config.timezone === 'string' ? node.config.timezone : ''
          }
          disabled={!editing}
          onChange={(cron, timezone) =>
            onConfigChange(node.id, { [field.key]: cron, timezone })
          }
        />,
      );
    }

    if (field.type === 'assignments') {
      // Only writable fields - the others fail at run time (server whitelist).
      const writable = new Set(entity?.writableFields ?? []);
      const writableFields = (entity?.fields ?? []).filter((f) =>
        writable.has(f.key),
      );
      return wrap(
        <AssignmentsEditor
          assignments={
            Array.isArray(value) ? (value as WorkflowFieldAssignment[]) : []
          }
          fields={writableFields}
          groups={groups}
          editing={editing}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'template') {
      const selected = typeof value === 'string' && value ? value : null;
      const copiedDoc = node.config.doc as TemplateDocument | undefined;
      return wrap(
        <div className="flex flex-col gap-1.5">
          <SearchSelect
            options={templateOptions}
            value={selected}
            onChange={(v) => {
              if (!v) {
                onConfigChange(node.id, { [field.key]: null, doc: null });
                return;
              }
              // Copy the template's block doc for per-use editing (branded).
              void templateEngineService.getTemplate(v).then((t) => {
                // Email picker lists only email templates - never a canvas doc.
                if (t && !isCanvasDoc(t.doc))
                  onConfigChange(node.id, {
                    [field.key]: v,
                    doc: t.doc,
                    subject: t.subject,
                    templateContext: t.context,
                  });
              });
            }}
            ariaLabel={field.label}
            placeholder="Choose a template…"
            searchPlaceholder="Search templates…"
            disabled={!editing}
          />
          {copiedDoc && (
            <>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 self-start"
                onClick={() => setTemplatePreviewOpen(true)}
              >
                <Eye className="size-3.5" /> Edit &amp; preview
              </Button>
              <TemplateContentEditor
                open={templatePreviewOpen}
                onOpenChange={setTemplatePreviewOpen}
                doc={copiedDoc}
                subject={
                  typeof node.config.subject === 'string'
                    ? node.config.subject
                    : ''
                }
                contextKey={
                  typeof node.config.templateContext === 'string'
                    ? node.config.templateContext
                    : 'status.notification'
                }
                onDocChange={(doc) => onConfigChange(node.id, { doc })}
                onSubjectChange={(subject) =>
                  onConfigChange(node.id, { subject })
                }
                title={displayName}
                disabled={!editing}
              />
            </>
          )}
        </div>,
      );
    }

    if (field.type === 'boolean') {
      const checked = value === true;
      return (
        <label
          key={field.key}
          className="flex items-center gap-2 text-xs font-medium text-foreground"
        >
          <input
            type="checkbox"
            checked={checked}
            disabled={!editing}
            aria-label={field.label}
            onChange={(e) => {
              const patch: WorkflowNodeConfig = { [field.key]: e.target.checked };
              Object.assign(
                patch,
                clearHiddenOnChange(field.key, e.target.checked ? 'true' : 'false'),
              );
              onConfigChange(node.id, patch);
            }}
          />
          {field.label}
        </label>
      );
    }

    if (field.type === 'dateTime') {
      const { startAt, endAt } = node.config;
      const backwards =
        field.key === 'endAt' &&
        Boolean(startAt) &&
        Boolean(endAt) &&
        String(endAt) < String(startAt);
      return wrap(
        <>
          <Input
            type="datetime-local"
            aria-label={field.label}
            aria-invalid={backwards || undefined}
            value={typeof value === 'string' ? value : ''}
            disabled={!editing}
            onChange={(e) =>
              onConfigChange(node.id, { [field.key]: e.target.value })
            }
          />
          {backwards && (
            <p className="text-2xs text-destructive">
              The end is before the start.
            </p>
          )}
        </>,
      );
    }

    if (field.type === 'omnichannelWorkspace') {
      const options = (metadata.omnichannelWorkspaces ?? []).map((w) => ({
        value: w.id,
        label: w.name,
      }));
      return wrap(
        <SearchSelect
          options={options}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => changeWorkspace(field.key, v ?? '')}
          ariaLabel={field.label}
          placeholder="Choose a workspace…"
          searchPlaceholder="Search workspaces…"
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'hostStaff' || field.type === 'hostStaffList') {
      return wrap(
        <HostListPicker
          // One picker per step: a list is never shown against another step's value.
          key={`${node.id}:${field.key}`}
          kind="staff"
          host={hostStaff}
          multiple={field.type === 'hostStaffList'}
          optional={!field.required}
          value={value}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          onError={notifyError}
          ariaLabel={field.label}
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'hostAiAgent') {
      return wrap(
        <HostListPicker
          key={`${node.id}:${field.key}`}
          kind="aiAgents"
          host={hostAiAgents}
          help={hostAiAgents?.help?.trim()}
          multiple={false}
          value={value}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          onError={notifyError}
          ariaLabel={field.label}
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'omnichannelTags') {
      const workspace = workspaceFor(node, metadata);
      const picked = Array.isArray(value) ? (value as string[]) : [];
      const other = node.config[field.key === 'addTagIds' ? 'removeTagIds' : 'addTagIds'];
      const taken = new Set(Array.isArray(other) ? (other as string[]) : []);
      const options = (workspace?.contactTags ?? [])
        .filter((t) => !taken.has(t.id))
        .map((t) => ({ value: t.id, label: t.name }));
      if (workspace) {
        for (const id of picked) {
          if (!options.some((o) => o.value === id)) {
            options.push({
              value: id,
              label: workspace.contactTags.find((t) => t.id === id)?.name ?? 'No longer listed',
            });
          }
        }
      }
      return wrap(
        <MultiSelect
          named
          options={options}
          value={picked}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
          ariaLabel={field.label}
          placeholder={workspace ? 'Choose tags…' : 'Choose a workspace first'}
          searchPlaceholder="Search tags…"
          emptyText="No tags match."
          disabled={!editing || !workspace}
        />,
      );
    }

    if (node.type === 'omnichannel.update_field' && field.key === 'value') {
      const fieldKey = typeof node.config.fieldKey === 'string' ? node.config.fieldKey : '';
      const shared = {
        key: `${node.id}:${fieldKey}`,
        value: typeof value === 'string' ? value : '',
        editing,
        groups,
        label: field.label,
        onChange: (next: string) => onConfigChange(node.id, { [field.key]: next }),
      };
      const own = workspaceFor(node, metadata)?.contactFields.find((f) => f.key === fieldKey);
      return wrap(
        hostContactFields ? (
          <HostContactFieldValue {...shared} key={shared.key} host={hostContactFields} fieldKey={fieldKey} />
        ) : (
          <ContactFieldValue
            {...shared}
            key={shared.key}
            field={
              own && {
                type: own.type,
                options: own.options?.map((o) => ({ value: o, label: o })),
              }
            }
          />
        ),
      );
    }

    if (field.type === 'omnichannelContactField' && hostContactFields) {
      return wrap(
        <HostContactFieldSelect
          host={hostContactFields}
          value={typeof value === 'string' && value ? value : null}
          noneLabel={ASK_NONE_LABELS[field.key]}
          onChange={(v) => onConfigChange(node.id, pickPatch(field.key, v))}
          onError={notifyError}
          ariaLabel={field.label}
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'omnichannelLifecycleStages') {
      const workspace = workspaceFor(node, metadata);
      // A published automation holds one stage id as text.
      const picked = Array.isArray(value)
        ? (value as string[])
        : typeof value === 'string' && value
          ? [value]
          : [];
      return wrap(
        <MultiSelect
          named
          options={[
            ...(field.options ?? []),
            ...(workspace?.lifecycleStages ?? []).map((s) => ({ value: s.id, label: s.name })),
          ]}
          value={picked}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
          ariaLabel={field.label}
          placeholder={workspace ? 'Any stage' : 'Choose a workspace first'}
          searchPlaceholder="Search stages…"
          disabled={!editing || !workspace}
        />,
      );
    }

    if (
      field.type === 'omnichannelTag' ||
      field.type === 'omnichannelContactField' ||
      field.type === 'omnichannelLifecycleStage' ||
      field.type === 'omnichannelCloseReason' ||
      field.type === 'omnichannelMember'
    ) {
      const workspace = workspaceFor(node, metadata);
      if (field.type === 'omnichannelTag' && tagCreator && workspace) {
        const listed = (workspace.contactTags ?? []).map((t) => ({ value: t.id, label: t.name }));
        return wrap(
          <TagSelect
            creator={tagCreator}
            options={[...listed, ...createdTags.filter((c) => !listed.some((t) => t.value === c.value))]}
            value={typeof value === 'string' && value ? value : null}
            onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
            onCreated={(tag) => setCreatedTags((prev) => [...prev, tag])}
            onError={notifyError}
            ariaLabel={field.label}
            placeholder={field.required ? 'Choose a tag…' : 'Any tag'}
            disabled={!editing}
          />,
        );
      }
      const options =
        field.type === 'omnichannelTag'
          ? (workspace?.contactTags ?? []).map((t) => ({ value: t.id, label: t.name }))
          : field.type === 'omnichannelContactField'
            ? (workspace?.contactFields ?? []).map((f) => ({ value: f.key, label: f.label }))
            : field.type === 'omnichannelLifecycleStage'
              ? (workspace?.lifecycleStages ?? []).map((s) => ({ value: s.id, label: s.name }))
              : field.type === 'omnichannelCloseReason'
                // The backend already filters to active reasons
                // (`_omnichannel_workspace_options` - plan 31 S3 review B-1);
                // the wire never carries `isActive` and never did, so a
                // client-side filter on it silently emptied this picker.
                ? (workspace?.closeReasons ?? []).map((r) => ({ value: r.id, label: r.name }))
                : (workspace?.members ?? []).map((m) => ({ value: m.id, label: m.name }));
      const noun =
        field.type === 'omnichannelTag'
          ? 'tag'
          : field.type === 'omnichannelContactField'
            ? 'field'
            : field.type === 'omnichannelLifecycleStage'
              ? 'stage'
              : field.type === 'omnichannelCloseReason'
                ? 'reason'
                : 'member';
      const noneLabel = ASK_NONE_LABELS[field.key];
      const removeStage =
        node.type === 'omnichannel.update_lifecycle' && field.key === 'toStageId' && workspace
          ? [{ value: REMOVE_STAGE, label: 'Remove stage' }]
          : [];
      return wrap(
        <SearchSelect
          options={
            noneLabel && workspace
              ? [{ value: NONE, label: noneLabel }, ...options]
              : [...removeStage, ...options]
          }
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, pickPatch(field.key, v === NONE ? '' : v))}
          ariaLabel={field.label}
          placeholder={
            !workspace
              ? 'Choose a workspace first'
              : field.required
                ? `Choose a ${noun}…`
                : `Any ${noun}`
          }
          searchPlaceholder={`Search ${noun}s…`}
          disabled={!editing || !workspace}
        />,
      );
    }

    if (field.type === 'whatsappTemplate') {
      return wrap(
        <SearchSelect
          options={approvedTemplateOptions(metadata)}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder="Choose a template…"
          searchPlaceholder="Search templates…"
          disabled={!editing}
        />,
      );
    }

    if (node.type === 'http.request' && field.key === 'headers') {
      return wrap(
        <HttpHeadersEditor
          key={node.id}
          rows={Array.isArray(value) ? (value as WorkflowKeyValue[]) : []}
          url={typeof node.config.url === 'string' ? node.config.url : ''}
          secrets={workflowSecrets}
          editing={editing}
          groups={groups}
          currentWorkflowId={currentWorkflowId}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
          onError={notifyError}
        />,
      );
    }

    if (field.type === 'templateParams' || field.type === 'keyValue') {
      return wrap(
        <KeyValueRowsEditor
          rows={Array.isArray(value) ? (value as WorkflowKeyValue[]) : []}
          editing={editing}
          groups={groups}
          keyPlaceholder={
            field.type === 'templateParams'
              ? 'placeholder'
              : field.key === 'headers'
                ? 'header'
                : 'name'
          }
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'choiceList') {
      return wrap(
        <ChoiceListEditor
          choices={Array.isArray(value) ? (value as string[]) : []}
          editing={editing}
          onChange={(next) => onConfigChange(node.id, { [field.key]: next })}
        />,
      );
    }

    if (field.type === 'workflowRef') {
      // Self-trigger exclusion (plan 31 S3, AC-WFP-33 parity): never offer
      // the workflow being edited - the backend `workflow_trigger` action
      // refuses it at run time ("A workflow cannot trigger itself.") and
      // foolproof-UI means the picker never lists a choice that would fail.
      const options = (metadata.workflows ?? [])
        .filter((w) => w.id !== currentWorkflowId)
        .map((w) => ({
          value: w.id,
          label: w.name,
        }));
      return wrap(
        <SearchSelect
          options={options}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          ariaLabel={field.label}
          placeholder={
            field.label === 'Automation'
              ? 'Choose an automation…'
              : 'Choose a workflow…'
          }
          searchPlaceholder={
            field.label === 'Automation'
              ? 'Search automations…'
              : 'Search workflows…'
          }
          disabled={!editing}
        />,
      );
    }

    if (field.type === 'select') {
      // A saved choice stays readable where the host gives no agents.
      const unavailable = hostAiAgents || !entry ? [] : aiAgentChoices(entry, field.key);
      return wrap(
        <SearchSelect
          options={(field.options ?? []).filter(
            (o) => o.value === value || !unavailable.includes(o.value),
          )}
          value={typeof value === 'string' && value ? value : null}
          onChange={(v) => {
            const resolved = v ?? '';
            const patch: WorkflowNodeConfig = { [field.key]: resolved };
            Object.assign(patch, clearHiddenOnChange(field.key, resolved));
            // Switching email.send away from a template → drop the copied doc
            // (the backend renders doc first, so a stale copy would override).
            // Only email.send copies a block doc - the omnichannel send/ask
            // template modes are a plain WhatsApp template reference, already
            // cleared generically by `clearHiddenOnChange` above.
            if (
              node.type === 'email.send' &&
              field.key === 'mode' &&
              resolved !== 'template'
            ) {
              patch.doc = null;
              patch.templateId = null;
            }
            onConfigChange(node.id, patch);
          }}
          ariaLabel={field.label}
          // An "any" choice is what an unset filter already means.
          placeholder={field.options?.find((o) => o.value === 'any')?.label ?? 'Select…'}
          searchPlaceholder="Search…"
          disabled={!editing}
        />,
      );
    }

    // text / textarea - mergeable → dynamic-content field.
    return wrap(
      field.mergeable ? (
        <DynamicContentField
          value={typeof value === 'string' ? value : ''}
          onChange={(v) => onConfigChange(node.id, { [field.key]: v })}
          groups={groups}
          multiline={field.type === 'textarea'}
          placeholder={field.placeholder}
          disabled={!editing}
          aria-label={field.label}
        />
      ) : (
        <Input
          value={typeof value === 'string' ? value : ''}
          disabled={!editing}
          placeholder={field.placeholder}
          aria-label={field.label}
          data-testid={`field-${field.key}`}
          onChange={(e) =>
            onConfigChange(node.id, { [field.key]: e.target.value })
          }
        />
      ),
    );
  };

  return (
    <div className="flex flex-col gap-4" data-testid="node-config-drawer">
      <div className="flex flex-col gap-1">
        <div className="text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
          {node.kind === 'trigger'
            ? 'Trigger'
            : node.kind === 'if'
              ? 'Condition'
              : 'Action'}
        </div>
        {editing ? (
          <Input
            // The typed text, not the trimmed display name: trimming the
            // value as it is typed swallowed every space at the end of the
            // name, so a second word could never be started.
            value={
              typeof node.config.name === 'string'
                ? node.config.name
                : displayName
            }
            placeholder={entry?.label ?? node.type}
            aria-label="Node name"
            data-testid="node-name"
            className={cn(
              'h-8 font-semibold',
              duplicateName && 'border-destructive',
            )}
            onChange={(e) => onConfigChange(node.id, { name: e.target.value })}
          />
        ) : (
          <div className="text-sm font-semibold text-foreground">
            {displayName}
          </div>
        )}
        {duplicateName && (
          <p
            className="text-2xs text-destructive"
            data-testid="node-name-error"
          >
            Another node already uses this name - names must be unique.
          </p>
        )}
        {editing &&
          onReplaceNode &&
          node.kind !== 'if' &&
          !ownsPorts(node.type) && (
          <div className="mt-1 flex flex-col gap-1">
            <Label className="text-2xs font-medium uppercase tracking-wide text-muted-foreground">
              {node.kind === 'trigger' ? 'Trigger type' : 'Action type'}
            </Label>
            <SearchSelect
              options={replaceOptions}
              value={node.type}
              onChange={(v) => v !== node.type && onReplaceNode(node.id, v)}
              ariaLabel="Node type"
              searchPlaceholder="Search types…"
            />
          </div>
        )}
        {entry?.description && (
          <p className="text-xs text-muted-foreground">{entry.description}</p>
        )}
      </div>

      {onExecuteNode && (
        <div
          className="flex flex-col gap-2 rounded-md border border-amber-400/40 bg-amber-50/50 p-2.5 dark:bg-amber-950/20"
          data-testid="node-run-data"
        >
          <div className="flex items-center justify-between">
            <span className="text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
              Run data
            </span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-7"
              disabled={executeBusy}
              onClick={onExecuteNode}
              data-testid="execute-node"
            >
              <Play className="size-3" /> Execute node
            </Button>
          </div>
          <div>
            <div className="mb-1 text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
              Output
            </div>
            <pre className="max-h-32 overflow-auto rounded bg-muted p-1.5 text-2xs text-foreground">
              {runData?.outputJson == null
                ? '-'
                : JSON.stringify(runData.outputJson, null, 2)}
            </pre>
          </div>
          {runData?.error && (
            <pre className="overflow-auto rounded bg-destructive/10 p-1.5 text-2xs text-destructive">
              {runData.error}
            </pre>
          )}
        </div>
      )}

      {missingConnection && (
        <div
          className="flex items-start gap-2 rounded-md border border-amber-400/50 bg-amber-50/60 p-2.5 text-xs text-amber-700 dark:bg-amber-950/20 dark:text-amber-400"
          data-testid="missing-connection-warning"
        >
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span>
            No {requiresConnection} connection is set up for this workspace.{' '}
            {requiresConnection === 'email'
              ? 'Outgoing mail won’t be delivered until one is connected.'
              : 'Files will fall back to local storage until one is connected.'}
          </span>
        </div>
      )}

      {missingCodeRunner && (
        <div
          className="flex items-start gap-2 rounded-md border border-amber-400/50 bg-amber-50/60 p-2.5 text-xs text-amber-700 dark:bg-amber-950/20 dark:text-amber-400"
          data-testid="code-runner-warning"
        >
          <TriangleAlert className="mt-0.5 size-3.5 shrink-0" />
          <span>
            Code runner is unavailable. Publishing and manual execution are
            blocked.
          </span>
        </div>
      )}

      {node.type === BRANCH_TYPE ? (
        <BranchPaths
          key={node.id}
          node={node}
          doc={doc}
          metadata={metadata}
          runFacts={runContextFacts(doc, node.id, metadata)}
          onChange={(paths) => onConfigChange(node.id, { paths })}
          disabled={!editing}
        />
      ) : node.type === JUMP_TYPE ? (
        <JumpTo
          node={node}
          doc={doc}
          onChange={(patch) => onConfigChange(node.id, patch)}
          disabled={!editing}
        />
      ) : node.kind === 'if' ? (
        <div className="flex flex-col gap-1.5" data-testid="if-conditions">
          <Label className="text-xs font-medium text-foreground">
            Conditions
          </Label>
          <ConditionRules
            key={node.id}
            runFacts={runContextFacts(doc, node.id, metadata)}
            doc={doc}
            metadata={metadata}
            value={(node.config.conditions as RuleGroup | null) ?? null}
            onChange={(group) => onConfigChange(node.id, { conditions: group })}
            disabled={!editing}
          />
        </div>
      ) : (
        <div className="flex flex-col gap-3.5">
          {node.type === 'email.send' && node.config.mode === 'custom' && (
            <div className="flex flex-col gap-1.5">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 self-end"
                onClick={() => setEmailDialogOpen(true)}
              >
                <Maximize2 className="size-3.5" /> Expand
              </Button>
              <Dialog open={emailDialogOpen} onOpenChange={setEmailDialogOpen}>
                <DialogContent className="max-w-4xl">
                  <DialogHeader>
                    <DialogTitle>{displayName}</DialogTitle>
                  </DialogHeader>
                  <DialogBody className="grid grid-cols-1 gap-5 lg:grid-cols-2">
                    <div className="flex flex-col gap-3">
                      <div className="flex flex-col gap-1.5">
                        <Label className="text-xs font-medium text-muted-foreground">
                          Subject
                        </Label>
                        <DynamicContentField
                          value={
                            typeof node.config.subject === 'string'
                              ? node.config.subject
                              : ''
                          }
                          onChange={(v) =>
                            onConfigChange(node.id, { subject: v })
                          }
                          groups={groups}
                          disabled={!editing}
                          aria-label="Subject"
                        />
                      </div>
                      <div className="flex flex-col gap-1.5">
                        <Label className="text-xs font-medium text-muted-foreground">
                          Body
                        </Label>
                        <DynamicContentField
                          value={
                            typeof node.config.body === 'string'
                              ? node.config.body
                              : ''
                          }
                          onChange={(v) => onConfigChange(node.id, { body: v })}
                          groups={groups}
                          multiline
                          rows={16}
                          disabled={!editing}
                          aria-label="Body"
                        />
                      </div>
                    </div>
                    <div className="flex flex-col gap-2">
                      <Label className="text-xs font-medium text-muted-foreground">
                        Preview · tokens resolve at run time
                      </Label>
                      <div className="flex min-h-9 items-center rounded-md border border-dashed border-input bg-muted/40 px-3 py-1.5 text-sm font-medium text-foreground">
                        {typeof node.config.subject === 'string' &&
                        node.config.subject ? (
                          node.config.subject
                        ) : (
                          <span className="font-normal text-muted-foreground">
                            (empty subject)
                          </span>
                        )}
                      </div>
                      <div className="min-h-40 flex-1 whitespace-pre-wrap rounded-md border border-dashed border-input bg-muted/40 px-3 py-2 text-sm text-foreground">
                        {typeof node.config.body === 'string' &&
                        node.config.body ? (
                          node.config.body
                        ) : (
                          <span className="text-muted-foreground">
                            (empty body)
                          </span>
                        )}
                      </div>
                    </div>
                  </DialogBody>
                </DialogContent>
              </Dialog>
            </div>
          )}
          {(entry?.fields ?? [])
            .filter((f) => matchesShowWhen(node.config, f.showWhen, entry?.fields))
            .map(renderField)}
        </div>
      )}

      {editing && allowDelete && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start text-destructive"
          data-testid="delete-node"
          onClick={() => onDelete(node.id)}
        >
          <Trash2 className="size-3.5" /> Delete node
        </Button>
      )}
    </div>
  );
}
