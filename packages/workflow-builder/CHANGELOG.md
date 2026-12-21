# Changelog

All notable changes to `@foundryx/workflow-builder` are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](../../documentation/engineering/package-versioning.md).

A pull request that changes an exported type file (`types/index.d.ts`, `src/types.ts`,
`src/index.ts`, `src/key-adapter.ts`) must add a line under Unreleased; CI checks it.

## [Unreleased]

## [0.3.0] - 2026-12-22

Release tag: `foundryx-workflow-builder-v0.3.0`.

### Added
- `WorkflowEditor` options `hideToolbar` (hides the built-in header row) and `hideTabs` (hides the Editor and Runs switch), so a host can draw its own header.
- `WorkflowEditor` state and actions for a host header: `onStateChange` (workflow id, name, `dirty`, `valid`, `published`, `saving`, `ready`) and `actionsRef` (`setName`, `save`, `validate`, `publish`, `unpublish`, `archive`), or the `useWorkflowEditorControls()` hook that wires both.
- `WorkflowEditor` events `onPublished`, `onUnpublished` and `onArchived`.
- `WorkflowEditor` options `initialView="runs"` and `initialRunId`, which open the editor on its Runs view with a given run selected, for a host's run history page.
- `WorkflowList` options `hideToolbar` and `emptyState` (replaces the built-in "No workflows yet." line).

## [0.1.0] - 2026-12-19

Release tag: `foundryx-workflow-builder-v0.1.0` (commit 2036b494).

### Added
- First release: the workflow canvas, node palette, node drawer, run list and run replay, with
  the `WorkflowBuilder` screen and the separate `WorkflowList` and `WorkflowEditor` screens.
- `createKeyAdapter({ basePath, headers?, fetch?, timeZone? })`, which builds the one
  `WorkflowBuilderAdapter` a host passes in, on top of the bundled shared service client.
- Node types read from the server catalog (`GET /workflows/catalog`), so a new server node type
  reaches a host with no package release.
- A stylesheet at `@foundryx/workflow-builder/styles.css`, scoped under the `.fx-wfb` root, with
  colour variables a host overrides from its own theme.
- Typed props published in `types/index.d.ts`.
