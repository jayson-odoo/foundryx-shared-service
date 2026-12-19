'use client';

import { createContext, useContext, type ReactNode } from 'react';
import type { ListQuery, ListResult } from '@/types/resource';
import type { Template, TemplateContext, TemplateDocument, TemplatePreview } from '@/types/templates';
import type { WorkflowRunDetail, WorkflowRunListItem } from '@/types/workflows';

/**
 * Everything the workflow canvas, node drawer, palette and run screens ask of
 * the host they sit in. The shared service's own pages and the installable
 * `@foundryx/workflow-builder` package each supply one; the components import
 * no service, session or Next.js module themselves, so the same source builds
 * for both.
 */
export interface BuilderAdapter {
  /** Workflow calls the run list and replay make. */
  workflows: {
    listRuns(workflowId: string, query: ListQuery): Promise<ListResult<WorkflowRunListItem>>;
    getRun(runId: string): Promise<WorkflowRunDetail | null>;
  };
  /** Template calls the email node's picker and preview make. */
  templates: {
    getTemplate(id: string): Promise<Template | null>;
    listContexts(): Promise<TemplateContext[]>;
    preview(doc: TemplateDocument, contextKey: string, subject: string): Promise<TemplatePreview>;
  };
  /** Whether a module is installed and active for the host's organisation;
   * node types owned by an inactive module stay out of the palette. */
  isModuleActive(moduleKey: string): boolean;
  /** Tells the person editing why an action was refused (a loop, a second
   * trigger); the dashboard shows a toast, the package its own alert. */
  notifyError(message: string): void;
  /** Formats a backend timestamp in the viewer's time zone. */
  formatDateTime(iso: string | null | undefined): string;
}

const BuilderAdapterContext = createContext<BuilderAdapter | null>(null);

export function BuilderAdapterProvider({
  adapter,
  children,
}: {
  adapter: BuilderAdapter;
  children: ReactNode;
}) {
  return <BuilderAdapterContext.Provider value={adapter}>{children}</BuilderAdapterContext.Provider>;
}

export function useBuilderAdapter(): BuilderAdapter {
  const adapter = useContext(BuilderAdapterContext);
  if (!adapter) throw new Error('A workflow builder component needs a BuilderAdapterProvider above it.');
  return adapter;
}
