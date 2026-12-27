'use client';

import { catalogEntry } from '@/lib/workflow-catalog';
import { nodeDisplayName } from '@/lib/workflow-doc';
import { DEFAULT_JUMPS, earlierSteps, MAX_JUMPS } from '@/lib/workflow-jump';
import { Label } from '@/components/ui/label';
import { SearchSelect } from '@/components/platform/search-select';
import type {
  WorkflowDefinition,
  WorkflowNode,
  WorkflowNodeConfig,
} from '@/types/workflows';

const COUNTS = Array.from({ length: MAX_JUMPS }, (_, i) => ({
  value: String(i + 1),
  label: String(i + 1),
}));

/** Where the Jump to step goes back to, and how often (ecohub-nextjs #1484). */
export function JumpTo({
  node,
  doc,
  onChange,
  disabled,
}: {
  node: WorkflowNode;
  doc: WorkflowDefinition;
  onChange: (patch: WorkflowNodeConfig) => void;
  disabled: boolean;
}) {
  const steps = earlierSteps(doc, node.id).map((n) => ({
    value: n.id,
    label: nodeDisplayName(n, catalogEntry(n.type)?.label ?? n.type),
  }));
  const target = String(node.config.targetNodeId ?? '');

  return (
    <div className="flex flex-col gap-3.5" data-testid="jump-to">
      <div className="flex flex-col gap-1.5">
        <Label className="text-xs font-medium text-foreground">
          Jump back to
        </Label>
        <SearchSelect
          options={steps}
          value={steps.some((s) => s.value === target) ? target : null}
          onChange={(targetNodeId) => onChange({ targetNodeId })}
          ariaLabel="Jump back to"
          placeholder="Choose a step…"
          searchPlaceholder="Search steps…"
          emptyText="No earlier steps."
          disabled={disabled}
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <Label className="text-xs font-medium text-foreground">Most jumps</Label>
        <SearchSelect
          options={COUNTS}
          value={String(node.config.maxJumps ?? DEFAULT_JUMPS)}
          onChange={(maxJumps) => onChange({ maxJumps: Number(maxJumps) })}
          ariaLabel="Most jumps"
          searchPlaceholder="Search numbers…"
          disabled={disabled}
        />
      </div>
    </div>
  );
}
