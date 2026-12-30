'use client';

import { createContext, useContext, type ReactNode } from 'react';
import type { ListQuery, ListResult } from '@/types/resource';
import type { Template, TemplateContext, TemplateDocument, TemplatePreview } from '@/types/templates';
import type {
  SavedWorkflowSecret,
  UploadedWorkflowFile,
  WorkflowRunDetail,
  WorkflowRunListItem,
} from '@/types/workflows';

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
  /** The host's own contact fields for the Update contact field step, listed
   * in place of the workspace's registered fields. Omitted: the workspace's
   * fields. */
  contactFields?: HostContactFields;
  /** The host's staff for the Assign to step. Omitted: the step is not
   * offered. */
  staff?: HostStaff;
  /** The host's AI agents for the Assign to step. Omitted: the step does not
   * offer "An AI agent". A host without agents omits it, because an empty
   * list still offers the way. */
  aiAgents?: HostAiAgents;
  /** Makes contact tags from the tag pickers. Omitted: only the listed tags. */
  tags?: ContactTagCreator;
  /** The Incoming webhook trigger's address and secret. Omitted: the panel is
   * not shown. */
  incomingWebhook?: IncomingWebhooks;
  /** Stores a file a Send message step sends. Omitted: the step takes a file
   * link only. */
  files?: WorkflowFiles;
  /** Secret headers of the HTTP request step. Omitted: headers cannot be
   * marked secret. */
  secrets?: WorkflowSecrets;
}

export interface IncomingWebhookSettings {
  url: string | null;
  secretSet: boolean;
  lastRequest: {
    receivedAt: string;
    outcome: string;
    body: Record<string, unknown> | null;
    runId: string | null;
  } | null;
}

export interface IncomingWebhooks {
  get(workflowId: string): Promise<IncomingWebhookSettings>;
  /** Makes or replaces the secret; the only time it is readable. */
  newSecret(workflowId: string): Promise<{ url: string; secret: string }>;
}

export interface ContactTagCreator {
  /** Makes the tag, or answers the one that already has this name. */
  create(name: string): Promise<{ id: string; name: string }>;
}

export interface WorkflowSecrets {
  create(input: { value: string; host: string }): Promise<SavedWorkflowSecret>;
  replace(secretId: string, input: { value: string; host: string }): Promise<SavedWorkflowSecret>;
  /** The automations that still hold a token anyone can read. */
  readableTokens(): Promise<{ id: string; name: string }[]>;
}

export interface WorkflowFiles {
  upload(file: File): Promise<UploadedWorkflowFile>;
}

/** One field a host lists for the Update contact field step. */
export interface HostContactField {
  /** Stored in the step's `fieldKey`. */
  key: string;
  label: string;
  /** The heading the field is listed under, such as Contact, Lead or Custom
   * fields. */
  group?: string;
  /** The value's kind; omitted: text. */
  type?: 'text' | 'number' | 'date' | 'boolean' | 'list';
  /** `list` only: the values that can be picked. */
  options?: { value: string; label: string }[];
}

export interface HostContactFields {
  /** Read each time the step's drawer opens, so a field made elsewhere shows. */
  list(): Promise<HostContactField[]>;
  /** Makes a custom field with the typed name and answers the new field;
   * when present, the field dropdown offers New custom field for a name it
   * does not list. */
  onAddField?(label: string): Promise<HostContactField>;
}

/** One person the host lets an automation assign a chat to. */
export interface HostStaffMember {
  /** Stored in the step's `staffId` or `staffIds`, and sent back to the host. */
  id: string;
  name: string;
}

export interface HostStaff {
  /** The active staff who may be assigned. Read each time the step's drawer
   * opens. */
  list(): Promise<HostStaffMember[]>;
}

/** One AI agent the host lets an automation give a chat to. */
export interface HostAiAgent {
  /** Stored in the step's `agentId`, and sent back to the host. */
  id: string;
  name: string;
}

export interface HostAiAgents {
  /** The agents that may be given a chat. Read each time the step's drawer
   * opens. */
  list(): Promise<HostAiAgent[]>;
  /** One line shown under the list of agents, in the host's own words.
   * Omitted: nothing is shown. */
  help?: string;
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
