import { useState } from 'react';
import { WorkflowEditor } from './workflow-editor';
import { WorkflowList } from './workflow-list';
import type { WorkflowBuilderAdapter } from './types';

export interface WorkflowBuilderProps {
  adapter: WorkflowBuilderAdapter;
  className?: string;
}

/** The list and the editor in one component, switching between them itself.
 * A host that routes by address mounts `WorkflowList` and `WorkflowEditor`
 * on its own routes instead. */
export function WorkflowBuilder({ adapter, className }: WorkflowBuilderProps) {
  const [view, setView] = useState<{ id: string | null } | null>(null);
  return view ? (
    <WorkflowEditor
      adapter={adapter}
      className={className}
      workflowId={view.id}
      onSaved={(id) => setView({ id })}
      onBack={() => setView(null)}
    />
  ) : (
    <WorkflowList adapter={adapter} className={className} onOpen={(id) => setView({ id })} />
  );
}
