import { useCallback, useMemo, useRef, useState } from 'react';
import type { WorkflowEditorActions, WorkflowEditorState } from './workflow-editor';

export interface WorkflowEditorControls {
  /** The editor's current state; `null` until it has mounted. */
  state: WorkflowEditorState | null;
  /** Safe to call from a host button; a no-op until the editor mounts. */
  actions: WorkflowEditorActions;
  /** Spread onto `WorkflowEditor`. */
  editorProps: {
    onStateChange: (state: WorkflowEditorState) => void;
    actionsRef: (actions: WorkflowEditorActions | null) => void;
  };
}

/** For a host that draws its own header above a `WorkflowEditor` with
 * `hideToolbar`: `<WorkflowEditor {...editorProps} />` feeds `state` and
 * `actions`. */
export function useWorkflowEditorControls(): WorkflowEditorControls {
  const [state, setState] = useState<WorkflowEditorState | null>(null);
  const live = useRef<WorkflowEditorActions | null>(null);
  const actionsRef = useCallback((a: WorkflowEditorActions | null) => {
    live.current = a;
  }, []);
  const actions = useMemo<WorkflowEditorActions>(
    () => ({
      setName: (n) => live.current?.setName(n),
      save: async () => live.current?.save(),
      validate: async () => live.current?.validate(),
      publish: async () => live.current?.publish(),
      unpublish: async () => live.current?.unpublish(),
      archive: async () => live.current?.archive(),
    }),
    [],
  );
  return useMemo(
    () => ({ state, actions, editorProps: { onStateChange: setState, actionsRef } }),
    [state, actions, actionsRef],
  );
}
