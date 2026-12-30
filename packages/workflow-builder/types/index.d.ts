import type { ComponentType, ReactNode, Ref } from 'react';

/** A workflow as the shared service's public routes return it. */
export interface PackageWorkflow {
  id: string;
  name: string;
  description: string;
  isActive: boolean;
  publishedVersionId: string | null;
  triggerType: string | null;
  /** The workflow definition: `{ schemaVersion, nodes, edges }`. */
  draftDefinition: WorkflowDefinition;
  createdBy: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface WorkflowNode {
  id: string;
  kind: 'trigger' | 'action' | 'if';
  type: string;
  config: Record<string, unknown>;
  position: { x: number; y: number };
}

export interface WorkflowEdge {
  id: string;
  source: string;
  target: string;
  sourcePort?: string;
}

export interface WorkflowDefinition {
  schemaVersion: number;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
}

export interface WorkflowPage {
  data: PackageWorkflow[];
  nextCursor: string | null;
}

export interface WorkflowSaveInput {
  name?: string;
  description?: string;
  draftDefinition?: WorkflowDefinition;
  expectedUpdatedAt?: string;
}

export interface DefinitionIssue {
  code: string;
  message: string;
  nodeId: string | null;
  field: string | null;
}

/** The server's `GET /workflows/catalog` answer, as sent. */
export interface ServerCatalog {
  /** The key's own workspace; every node that has a workspace names it. */
  workspaceId: string;
  nodes: Array<Record<string, unknown>>;
  options: Record<string, Array<Record<string, unknown>>>;
}

/** The one object a host gives the builder. `createKeyAdapter` builds it for
 * a host that forwards the shared service's public routes. */
export interface WorkflowBuilderAdapter {
  workflows: {
    list(cursor?: string | null): Promise<WorkflowPage>;
    get(id: string): Promise<PackageWorkflow>;
    create(input: { name: string; description?: string; draftDefinition: WorkflowDefinition }): Promise<PackageWorkflow>;
    update(id: string, input: WorkflowSaveInput): Promise<PackageWorkflow>;
    archive(id: string): Promise<void>;
    validate(draftDefinition: WorkflowDefinition): Promise<{ valid: boolean; issues: DefinitionIssue[] }>;
    publish(id: string): Promise<PackageWorkflow>;
    unpublish(id: string): Promise<PackageWorkflow>;
    setActive(id: string, isActive: boolean): Promise<PackageWorkflow>;
    listRuns(workflowId: string, query: { page: number; pageSize: number; segment?: string }): Promise<{ data: unknown[]; total: number; page: number }>;
    getRun(runId: string): Promise<unknown | null>;
  };
  templates: {
    getTemplate(id: string): Promise<unknown | null>;
    listContexts(): Promise<unknown[]>;
    preview(doc: unknown, contextKey: string, subject: string): Promise<{ subject: string; html: string; text: string }>;
  };
  isModuleActive(moduleKey: string): boolean;
  formatDateTime(iso: string | null | undefined): string;
  catalog(): Promise<ServerCatalog>;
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
  /** Makes contact tags from the tag pickers; `createKeyAdapter` sets it. */
  tags?: ContactTagCreator;
  /** The Incoming webhook trigger's address and secret; `createKeyAdapter`
   * sets it. The host forwards both calls with its key. */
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

/** A stored secret header's reference; its value is never returned. */
export interface SavedWorkflowSecret {
  secretId: string;
  host: string;
}

export interface WorkflowSecrets {
  create(input: { value: string; host: string }): Promise<SavedWorkflowSecret>;
  replace(secretId: string, input: { value: string; host: string }): Promise<SavedWorkflowSecret>;
  /** The automations that still hold a token anyone can read. */
  readableTokens(): Promise<{ id: string; name: string }[]>;
}

/** A stored workflow file, as the upload answers it. */
export interface UploadedWorkflowFile {
  fileId: string;
  name: string;
  mimeType: string;
  sizeBytes: number;
  kind: 'IMAGE' | 'VIDEO' | 'AUDIO' | 'DOCUMENT';
}

export interface WorkflowFiles {
  upload(file: File): Promise<UploadedWorkflowFile>;
}

/** One person the host lets an automation assign a chat to. */
export interface ContactTagCreator {
  /** Makes the tag, or answers the one that already has this name. */
  create(name: string): Promise<{ id: string; name: string }>;
}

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

export interface KeyAdapterOptions {
  /** Where the host forwards the public routes, e.g. `/api/shared`. */
  basePath: string;
  /** Extra headers per call: the host's own session, never the workspace key. */
  headers?: HeadersInit | (() => HeadersInit | Promise<HeadersInit>);
  fetch?: typeof fetch;
  /** IANA time zone for displayed times; the browser's when omitted. */
  timeZone?: string;
  /** Module keys the host has installed; omitted means all are active. */
  activeModules?: readonly string[];
}

export function createKeyAdapter(options: KeyAdapterOptions): WorkflowBuilderAdapter;
export function mapCatalog(server: ServerCatalog): { entries: unknown[]; metadata: unknown; templateOptions: unknown[] };

export interface WorkflowBuilderProps {
  adapter: WorkflowBuilderAdapter;
  className?: string;
}
export interface WorkflowListProps extends WorkflowBuilderProps {
  onOpen: (workflowId: string | null) => void;
  /** Hides the built-in heading and New workflow button. */
  hideToolbar?: boolean;
  /** Shown in place of the built-in "No workflows yet." line. */
  emptyState?: ReactNode;
}

export interface WorkflowEditorState {
  workflowId: string | null;
  name: string;
  /** Unsaved changes to the name or the definition. */
  dirty: boolean;
  /** The last validation answer; `null` before one, and again after any edit. */
  valid: boolean | null;
  published: boolean;
  /** A save, validate, publish, unpublish or archive is in flight. */
  saving: boolean;
  /** The catalog and the workflow have loaded. */
  ready: boolean;
}

export interface WorkflowEditorActions {
  setName(name: string): void;
  save(): Promise<void>;
  validate(): Promise<void>;
  publish(): Promise<void>;
  unpublish(): Promise<void>;
  archive(): Promise<void>;
}

export interface WorkflowEditorControls {
  state: WorkflowEditorState | null;
  actions: WorkflowEditorActions;
  editorProps: {
    onStateChange: (state: WorkflowEditorState) => void;
    actionsRef: (actions: WorkflowEditorActions | null) => void;
  };
}
export interface WorkflowEditorProps extends WorkflowBuilderProps {
  workflowId: string | null;
  onSaved?: (workflowId: string) => void;
  onBack?: () => void;
  /** Hides the built-in header row; draw your own from `onStateChange` and `actionsRef`. */
  hideToolbar?: boolean;
  /** Hides the Editor and Runs switch. */
  hideTabs?: boolean;
  /** The view to open first; `runs` needs an existing workflow. */
  initialView?: 'editor' | 'runs';
  /** With `initialView="runs"`, the run to select instead of the newest. */
  initialRunId?: string;
  onStateChange?: (state: WorkflowEditorState) => void;
  actionsRef?: Ref<WorkflowEditorActions>;
  onPublished?: (workflow: PackageWorkflow) => void;
  onUnpublished?: (workflow: PackageWorkflow) => void;
  /** Called with the archived workflow's id, before `onBack`. */
  onArchived?: (workflowId: string) => void;
}

export const WorkflowBuilder: ComponentType<WorkflowBuilderProps>;
export const WorkflowList: ComponentType<WorkflowListProps>;
export const WorkflowEditor: ComponentType<WorkflowEditorProps>;

export function useWorkflowEditorControls(): WorkflowEditorControls;
