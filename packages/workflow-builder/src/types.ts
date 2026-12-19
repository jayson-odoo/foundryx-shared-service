import type { BuilderAdapter } from '@/components/platform/workflow-canvas/builder-adapter';
import type { WorkflowDefinition, WorkflowMetadata, NodeCatalogEntry } from '@/types/workflows';

/** A workflow as the shared service's public routes return it. */
export interface PackageWorkflow {
  id: string;
  name: string;
  description: string;
  isActive: boolean;
  publishedVersionId: string | null;
  triggerType: string | null;
  draftDefinition: WorkflowDefinition;
  createdBy: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface WorkflowPage {
  data: PackageWorkflow[];
  nextCursor: string | null;
}

export interface WorkflowSaveInput {
  name?: string;
  description?: string;
  draftDefinition?: WorkflowDefinition;
  /** The `updatedAt` read with the workflow; a newer save answers 409. */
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

/** What the builder needs from its host: the four component seams plus the
 * workflow calls the list and editor screens make. */
export interface WorkflowBuilderAdapter extends Omit<BuilderAdapter, 'notifyError' | 'workflows'> {
  workflows: BuilderAdapter['workflows'] & {
    list(cursor?: string | null): Promise<WorkflowPage>;
    get(id: string): Promise<PackageWorkflow>;
    create(input: { name: string; description?: string; draftDefinition: WorkflowDefinition }): Promise<PackageWorkflow>;
    update(id: string, input: WorkflowSaveInput): Promise<PackageWorkflow>;
    archive(id: string): Promise<void>;
    validate(draftDefinition: WorkflowDefinition): Promise<{ valid: boolean; issues: DefinitionIssue[] }>;
    publish(id: string): Promise<PackageWorkflow>;
    unpublish(id: string): Promise<PackageWorkflow>;
    setActive(id: string, isActive: boolean): Promise<PackageWorkflow>;
  };
  /** Reads the server's node catalog; the builder renders only what it lists. */
  catalog(): Promise<ServerCatalog>;
}

export interface MappedCatalog {
  entries: NodeCatalogEntry[];
  metadata: WorkflowMetadata;
  /** The key's workspace, and the node types whose config must name it. */
  workspaceId: string;
  workspaceNodeTypes: ReadonlySet<string>;
  templateOptions: { value: string; label: string }[];
}
