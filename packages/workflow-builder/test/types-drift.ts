// Typecheck-only: the published `types/index.d.ts` is written by hand, so this
// file fails `tsc` when it and the source types stop describing the same keys,
// or when what the code produces no longer fits what hosts compile against.
import type * as Pub from '../types/index';
import type * as Src from '../src/types';
import type * as Src2 from '../src/index';
import type { KeyAdapterOptions as SrcKeyOptions } from '../src/key-adapter';

type SameKeys<A, B> = [keyof A] extends [keyof B] ? ([keyof B] extends [keyof A] ? true : never) : never;
type Fits<From, To> = [From] extends [To] ? true : never;

const keys: [
  SameKeys<Src.PackageWorkflow, Pub.PackageWorkflow>,
  SameKeys<Src.WorkflowPage, Pub.WorkflowPage>,
  SameKeys<Src.WorkflowSaveInput, Pub.WorkflowSaveInput>,
  SameKeys<Src.DefinitionIssue, Pub.DefinitionIssue>,
  SameKeys<Src.ServerCatalog, Pub.ServerCatalog>,
  SameKeys<Src.WorkflowBuilderAdapter, Pub.WorkflowBuilderAdapter>,
  SameKeys<Src.WorkflowBuilderAdapter['workflows'], Pub.WorkflowBuilderAdapter['workflows']>,
  SameKeys<Src.WorkflowBuilderAdapter['templates'], Pub.WorkflowBuilderAdapter['templates']>,
  SameKeys<SrcKeyOptions, Pub.KeyAdapterOptions>,
  SameKeys<Src2.WorkflowEditorState, Pub.WorkflowEditorState>,
  SameKeys<Src2.WorkflowEditorActions, Pub.WorkflowEditorActions>,
  SameKeys<Src2.WorkflowEditorProps, Pub.WorkflowEditorProps>,
  SameKeys<Src2.WorkflowListProps, Pub.WorkflowListProps>,
  SameKeys<Src2.HostContactField, Pub.HostContactField>,
  SameKeys<Src2.HostContactFields, Pub.HostContactFields>,
  SameKeys<Src2.HostAiAgent, Pub.HostAiAgent>,
  SameKeys<Src2.HostAiAgents, Pub.HostAiAgents>,
] = [true, true, true, true, true, true, true, true, true, true, true, true, true, true, true, true, true];

// What the key adapter returns is what the published types promise.
const fits: [
  Fits<Src.PackageWorkflow, Pub.PackageWorkflow>,
  Fits<Src.ServerCatalog, Pub.ServerCatalog>,
  Fits<Pub.ServerCatalog, Src.ServerCatalog>,
  Fits<Src.WorkflowBuilderAdapter, Pub.WorkflowBuilderAdapter>,
  Fits<Pub.KeyAdapterOptions, SrcKeyOptions>,
  Fits<Pub.HostContactFields, Src2.HostContactFields>,
  Fits<Pub.HostAiAgents, Src2.HostAiAgents>,
] = [true, true, true, true, true, true, true];

export { keys, fits };
