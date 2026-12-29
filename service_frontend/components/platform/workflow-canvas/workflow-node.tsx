'use client';

/**
 * Typed workflow node for the React Flow canvas (plan sprint-2/08 D15). Unlike
 * the status node (simple labeled box, bidirectional), a workflow node is
 * directed: a target handle on top (except triggers) and source handle(s) on
 * the bottom. IF nodes (slice 09) render two labeled source ports.
 *
 * In the read-only run replay the node is tinted by its execution status (D16).
 */
import { useEffect } from 'react';
import {
  Handle,
  Position,
  useUpdateNodeInternals,
  type NodeProps,
} from '@xyflow/react';
import { Zap } from 'lucide-react';
import { cn } from '@/lib/utils';
import { describeCron } from '@/lib/cron';
import {
  BRANCH_TYPE,
  branchPortLabel,
  branchPorts,
} from '@/lib/workflow-branch';
import { DEFAULT_JUMPS, JUMP_TYPE } from '@/lib/workflow-jump';
import { nodeDisplayName } from '@/lib/workflow-doc';
import type { NodeCatalogEntry, WorkflowNode, WorkflowNodeRunStatus } from '@/types/workflows';
import { WORKFLOW_NODE_ICONS } from './workflow-icons';

const ICONS = WORKFLOW_NODE_ICONS;

export interface WorkflowNodeData {
  node: WorkflowNode;
  catalog?: NodeCatalogEntry;
  /** Run-replay tint (D16) - omitted in the editor. */
  runStatus?: WorkflowNodeRunStatus;
  /** A Jump to step's target, by name. */
  jumpTarget?: string;
  [key: string]: unknown;
}

/** Handle color per named port (D-A5-14 - generalizes the IF node's
 * true/green false/red convention to any branching action). An unlisted port
 * falls back to the plain `out` color. */
const PORT_COLOR: Record<string, string> = {
  true: '!bg-green-500',
  false: '!bg-destructive',
  answer: '!bg-blue-500',
  invalid: '!bg-orange-600',
  timeout: '!bg-amber-500',
  inside: '!bg-green-500',
  outside: '!bg-slate-400',
  limit: '!bg-amber-500',
  failed: '!bg-destructive',
};

/** What a port is called on a card with a Failed port beside its `out` one. */
const PORT_TITLE: Record<string, string> = {
  out: 'Next',
  failed: 'Failed',
  answer: 'Answer',
  invalid: 'Invalid',
  timeout: 'Timeout',
};

/** Evenly-spaced left offsets for N source ports - 2 ports keep the IF node's
 * exact 30% / 70% split; N > 2 spreads evenly. */
function portLeft(index: number, total: number): string {
  if (total <= 1) return '50%';
  if (total === 2) return index === 0 ? '30%' : '70%';
  return `${Math.round((100 / (total + 1)) * (index + 1))}%`;
}

/** A node's source ports, left to right as its card draws them. IF's
 * true/false are built-in ports; a branching action (Ask a question, Business
 * hours - D-A5-14) declares `ports` the same way; anything else has `out`. */
export function sourcePorts(
  kind: WorkflowNode['kind'],
  catalog: NodeCatalogEntry | undefined,
  config: WorkflowNode['config'] = {},
): readonly string[] {
  if (kind === 'if') return ['true', 'false'];
  // Branch's ports are its own paths, then Else.
  if (catalog?.type === BRANCH_TYPE) return branchPorts(config);
  if (catalog?.kind === 'action' && catalog.ports?.length) return catalog.ports;
  return ['out'];
}

const RUN_RING: Record<WorkflowNodeRunStatus, string> = {
  success: 'ring-2 ring-green-500',
  failed: 'ring-2 ring-destructive',
  running: 'ring-2 ring-amber-500 animate-pulse',
  skipped: 'ring-1 ring-muted-foreground/40 opacity-60',
  pending: 'ring-1 ring-muted-foreground/30',
  waiting: 'ring-2 ring-sky-500',
};

export function WorkflowFlowNode({ data, selected }: NodeProps & { data: WorkflowNodeData }) {
  const { node, catalog, runStatus } = data;
  const isBranch = node.type === BRANCH_TYPE;
  // React Flow measures handles once; a path added or moved needs a re-read.
  const updateNodeInternals = useUpdateNodeInternals();
  const branchKey = isBranch ? branchPorts(node.config).join('|') : '';
  useEffect(() => {
    if (branchKey) updateNodeInternals(node.id);
  }, [branchKey, node.id, updateNodeInternals]);
  const Icon = ICONS[catalog?.icon ?? ''] ?? Zap;
  const isTrigger = node.kind === 'trigger';
  const isIf = node.kind === 'if';
  const typeLabel = catalog?.label ?? node.type;
  const label = nodeDisplayName(node, typeLabel);
  const baseSummary = nodeSummary(node, data.jumpTarget);
  // When the node carries a CUSTOM name (≠ its type label), surface the actual
  // type in the subtitle so a name like "Record created" can never masquerade
  // as a different trigger type (foolproof-UI - the card states what it IS).
  const summary =
    label !== typeLabel
      ? [typeLabel, baseSummary].filter(Boolean).join(' · ')
      : baseSummary;

  return (
    <div
      data-testid={`workflow-node-${node.id}`}
      data-node-type={node.type}
      className={cn(
        'min-w-52 rounded-xl border bg-card px-3.5 py-3 shadow-sm transition-colors',
        selected ? 'border-primary ring-1 ring-primary' : 'border-border',
        runStatus && RUN_RING[runStatus],
      )}
    >
      {!isTrigger && (
        <Handle
          type="target"
          position={Position.Top}
          data-testid="target-handle"
          className="!size-2.5 !bg-muted-foreground"
        />
      )}
      <div className="flex items-center gap-2.5">
        <span
          className={cn(
            'flex size-8 shrink-0 items-center justify-center rounded-lg',
            isTrigger ? 'bg-primary/10 text-primary' : isIf ? 'bg-amber-500/10 text-amber-600' : 'bg-muted text-foreground',
          )}
        >
          <Icon className="size-4" />
        </span>
        <div className="min-w-0">
          <div className="flex items-center gap-1.5">
            <span className="text-2xs font-semibold uppercase tracking-wide text-muted-foreground">
              {isTrigger ? 'Trigger' : isIf ? 'Condition' : 'Action'}
            </span>
          </div>
          <div className="truncate text-sm font-medium text-foreground">{label}</div>
          {summary && <div className="truncate text-xs text-muted-foreground">{summary}</div>}
        </div>
      </div>

      {isBranch && (
        <ul className="-mx-3.5 mt-2 border-t border-border">
          {branchPorts(node.config).map((port) => (
            <li
              key={port}
              className="relative flex justify-end px-3.5 py-1 text-xs text-foreground"
            >
              <span className="max-w-56 break-words text-end">
                {branchPortLabel(node.config, port)}
              </span>
              <Handle
                id={port}
                type="source"
                data-testid={`source-handle-${port}`}
                position={Position.Right}
                className="!size-2.5 !bg-primary"
              />
            </li>
          ))}
        </ul>
      )}

      {(() => {
        if (isBranch) return null;
        const ports = sourcePorts(node.kind, catalog);
        if (ports.length === 1 && ports[0] === 'out') {
          return (
            <Handle
              id="out"
              type="source"
              position={Position.Bottom}
              data-testid="source-handle"
              className="!size-2.5 !bg-primary"
            />
          );
        }
        return (
          <>
            {ports.map((port, i) => (
              <Handle
                key={port}
                id={port}
                type="source"
                data-testid={`source-handle-${port}`}
                title={PORT_TITLE[port]}
                position={Position.Bottom}
                style={{ left: portLeft(i, ports.length) }}
                className={cn('!size-2.5', PORT_COLOR[port] ?? '!bg-primary')}
              />
            ))}
          </>
        );
      })()}
    </div>
  );
}

/** A one-line gist of the node's config for the card. */
function nodeSummary(node: WorkflowNode, jumpTarget?: string): string {
  const str = (k: string): string => {
    const v = node.config[k];
    return typeof v === 'string' ? v : '';
  };
  switch (node.type) {
    case 'email.send':
      return str('to') ? `to ${str('to')}` : 'no recipient set';
    case 'manual': {
      const inputs = node.config.inputs;
      const count = Array.isArray(inputs) ? inputs.length : 0;
      return count ? `${count} input${count === 1 ? '' : 's'}` : 'no inputs';
    }
    case 'schedule.cron':
      return str('cron') ? describeCron(str('cron')) : 'no schedule';
    case 'entity.field_changed':
      return str('entityType') ? `${str('entityType')} · ${str('field') || 'field'}` : 'pick an entity';
    case 'entity.status_changed':
      return str('entityType') ? `${str('entityType')} status` : 'pick an entity';
    case 'entity.transition_status':
      return str('entityType') ? `${str('entityType')} → ${str('toStatus') || 'status'}` : 'pick an entity';
    case 'entity.update': {
      const a = node.config.assignments;
      const count = Array.isArray(a) ? a.length : 0;
      return str('entityType') ? `${str('entityType')} · ${count} field${count === 1 ? '' : 's'}` : 'pick an entity';
    }
    case 'storage.put':
    case 'storage.get':
    case 'storage.delete':
      return str('key') || 'no key set';
    case 'if':
      return node.config.conditions ? 'conditional' : 'always true';
    case 'omnichannel.date_range': {
      const [start, end] = [str('startAt'), str('endAt')].map((v) =>
        v.replace('T', ' '),
      );
      return start && end ? `${start} to ${end}` : 'no dates set';
    }
    case JUMP_TYPE: {
      const times = Number(node.config.maxJumps ?? DEFAULT_JUMPS);
      return jumpTarget
        ? `back to ${jumpTarget} · up to ${times}`
        : 'no step chosen';
    }
    case 'ai_agent.run': {
      const outputs = node.config.outputParams;
      const count = Array.isArray(outputs) ? outputs.length : 0;
      return count ? `${count} output${count === 1 ? '' : 's'}` : 'no outputs';
    }
    case 'ai_agent.clear_state':
      return 'retained values';
    case 'redis.command':
      return `${str('operation') || 'get'}${str('key') ? ` · ${str('key')}` : ''}`;
    case 'code.run': {
      const outputs = node.config.outputs;
      const count = Array.isArray(outputs) ? outputs.length : 0;
      return `${str('language') || 'python'} · ${count} output${count === 1 ? '' : 's'}`;
    }
    default:
      return node.type.startsWith('entity.') ? str('entityType') || 'pick an entity' : '';
  }
}
