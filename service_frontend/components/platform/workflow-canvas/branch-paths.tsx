'use client';

import { useState } from 'react';
import { ChevronDown, ChevronRight, ChevronUp, Plus, Trash2 } from 'lucide-react';
import {
  branchPaths,
  ELSE_LABEL,
  MAX_BRANCH_PATHS,
  MAX_PATH_NAME,
  type BranchPath,
} from '@/lib/workflow-branch';
import { newId } from '@/lib/workflow-doc';
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import type { RuleFact } from '@/types/rules';
import type {
  WorkflowDefinition,
  WorkflowMetadata,
  WorkflowNode,
} from '@/types/workflows';
import { ConditionRules } from './condition-rules';

function nextName(paths: BranchPath[]): string {
  const taken = new Set(paths.map((p) => p.name.trim().toLowerCase()));
  let n = paths.length + 1;
  while (taken.has(`path ${n}`)) n += 1;
  return `Path ${n}`;
}

/** The Branch step's paths, checked top to bottom (ecohub-nextjs #1476). */
export function BranchPaths({
  node,
  doc,
  metadata,
  runFacts,
  onChange,
  disabled,
}: {
  node: WorkflowNode;
  doc: WorkflowDefinition;
  metadata: WorkflowMetadata;
  runFacts: RuleFact[];
  onChange: (paths: BranchPath[]) => void;
  disabled: boolean;
}) {
  const paths = branchPaths(node.config);
  const [openId, setOpenId] = useState<string | null>(paths[0]?.id ?? null);
  const [removing, setRemoving] = useState<BranchPath | null>(null);

  const patch = (id: string, next: Partial<BranchPath>) =>
    onChange(paths.map((p) => (p.id === id ? { ...p, ...next } : p)));
  const move = (index: number, by: -1 | 1) => {
    const next = [...paths];
    const [path] = next.splice(index, 1);
    next.splice(index + by, 0, path);
    onChange(next);
  };
  const remove = (id: string) => {
    onChange(paths.filter((p) => p.id !== id));
    setRemoving(null);
  };
  const askRemove = (path: BranchPath) => {
    const connected = doc.edges.some(
      (e) => e.source === node.id && e.sourcePort === path.id,
    );
    if (connected) setRemoving(path);
    else remove(path.id);
  };
  const add = () => {
    const path = { id: newId('p'), name: nextName(paths), conditions: null };
    onChange([...paths, path]);
    setOpenId(path.id);
  };

  return (
    <div className="flex flex-col gap-2" data-testid="branch-paths">
      {paths.map((path, index) => {
        const open = openId === path.id;
        return (
          <div
            key={path.id}
            className="flex flex-col gap-2 rounded-lg border border-border p-2"
            data-testid="branch-path"
          >
            <div className="flex items-center gap-1">
              <Input
                value={path.name}
                maxLength={MAX_PATH_NAME}
                aria-label={`Path ${index + 1} name`}
                className="h-8 min-w-0"
                disabled={disabled}
                onChange={(e) => patch(path.id, { name: e.target.value })}
              />
              {!disabled && (
                <>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    mode="icon"
                    aria-label={`Move path ${index + 1} up`}
                    disabled={index === 0}
                    onClick={() => move(index, -1)}
                  >
                    <ChevronUp />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    mode="icon"
                    aria-label={`Move path ${index + 1} down`}
                    disabled={index === paths.length - 1}
                    onClick={() => move(index, 1)}
                  >
                    <ChevronDown />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    mode="icon"
                    aria-label={`Remove path ${index + 1}`}
                    disabled={paths.length === 1}
                    onClick={() => askRemove(path)}
                  >
                    <Trash2 />
                  </Button>
                </>
              )}
            </div>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="self-start text-muted-foreground"
              aria-expanded={open}
              aria-label={`Path ${index + 1} rules`}
              onClick={() => setOpenId(open ? null : path.id)}
            >
              {open ? <ChevronDown /> : <ChevronRight />} Rules
            </Button>
            {open && (
              <ConditionRules
                runFacts={runFacts}
                doc={doc}
                metadata={metadata}
                value={path.conditions}
                onChange={(conditions) => patch(path.id, { conditions })}
                disabled={disabled}
              />
            )}
          </div>
        );
      })}
      {!disabled && paths.length < MAX_BRANCH_PATHS && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          onClick={add}
        >
          <Plus /> Add path
        </Button>
      )}
      <div className="rounded-lg border border-dashed border-border px-3 py-2 text-sm text-muted-foreground">
        {ELSE_LABEL}
      </div>

      <AlertDialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Remove {removing?.name}?</AlertDialogTitle>
            <AlertDialogDescription>
              Its connection to the next step is removed too.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction onClick={() => removing && remove(removing.id)}>
              Remove path
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
