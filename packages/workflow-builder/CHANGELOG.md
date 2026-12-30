# Changelog

All notable changes to `@foundryx/workflow-builder` are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](../../documentation/engineering/package-versioning.md).

A pull request that changes an exported type file (`types/index.d.ts`, `src/types.ts`,
`src/index.ts`, `src/key-adapter.ts`) must add a line under Unreleased; CI checks it.

## [Unreleased]

## [0.7.0] - 2026-12-30

Release tag: `foundryx-workflow-builder-v0.7.0`.

### Added
- Adapter option `aiAgents` (`list()`), with the `HostAiAgent` and `HostAiAgents` types: Assign to then offers "An AI agent" with a list of your agents and the switch "Also when a person has this chat", once your host declares `assign_ai_agent` with the input `alsoFromPerson`. Without the option the step stays as it was. A host without agents omits it. Catalog field type `hostAiAgent`. Install this version before your host declares the input: an older builder shows the agent as a text field.
- `aiAgents.help`: an optional line in your own words, shown under the list of agents and read with the field by a screen reader. Without it nothing is shown.

## [0.6.1] - 2026-12-28

Release tag: `foundryx-workflow-builder-v0.6.1`.

### Fixed
- A dropdown's search box no longer has a ring round its text; the search row shows keyboard focus with its bottom line.
- The search row is about as tall as an option on a computer, and 44 px high with 16 px text on touch.
- A long search placeholder ends with an ellipsis.

## [0.6.0] - 2026-12-28

Release tag: `foundryx-workflow-builder-v0.6.0`.

### Added
- Source filter on Conversation opened and closed; Lifecycle updated takes several stages and Stage cleared (catalog field type `omnichannelLifecycleStages`).
- Run history shows each run's customer, channel, who started it and why it was stopped, and numbers a step that ran again.
- Incoming webhook trigger: named values from the posted JSON, and a panel with the address, the secret (shown once), a copyable example request and the last request. Catalog field types `webhookValues` and `incomingWebhook`, adapter `incomingWebhook`; `createKeyAdapter` calls `<basePath>/workflows/{id}/incoming-webhook`, which the host forwards. A catalog field's `default` may be a string.
- Shortcut trigger: icon, description and the values it asks for (field type `shortcutForm`); run history shows who started a run.
- Stop when: the server's triggers carry three switches, ticked on a new node (catalog field `default`).
- "Create tag" in the tag pickers, with the `ContactTagCreator` type; `createKeyAdapter` makes tags through `POST <basePath>/contact-tags`.
- Trigger another automation step with a picker of the workspace's automations and named values to pass, and the Started by another automation trigger.
- Date range step: Inside between two date and times (both minutes included), else Outside, in the Business hours time zone. New field type `dateTime`.
- Jump to step: go back to an earlier step, 1 to 10 times (default 3), then continue on Limit reached.
- Branch step: up to 10 named paths, each with its own rules, checked top to bottom, plus Else. Renaming or moving a path keeps its connections; removing a connected path asks first.
- Condition has a Contact group, read when the step runs: tags, lifecycle stage, open or closed, channel, last message times, custom fields, and, when your host answers `read_contact`, assigned, assignee and your own fields. `contactFields.list()` items may carry `type` and `options` so Condition offers the right comparisons.
- Condition offers the operators of each value's type, plus exists, does not exist, does not contain and "more than / less than … ago"; a negative operator is true for an empty value in a condition saved by this release.
- Send message, Ask a question and HTTP request have a Failed path, with the reason for later steps.
- Send message can send a file (uploaded, or a link from an earlier step) and can name the channel. `createKeyAdapter` supplies the new adapter option `files`; the host's relay must forward `POST workflows/files`.
- Ask a question has an Invalid path, can save a valid answer to a contact field and add a tag, takes date, link, rating and location answers, a lowest and highest number, and a timeout in seconds (at least 30).
- HTTP request headers can be secret (stored once, never shown, replaceable; new adapter option `secrets`, supplied by `createKeyAdapter`; the host's relay must forward `POST workflows/secrets` and `PUT workflows/secrets/<id>` and must not log their bodies). Form encoded and XML bodies, and HEAD.
- One Update tags step adds and removes several tags (Add tag and Remove tag are no longer offered where the server has it; existing ones keep working). Update lifecycle offers Remove stage. Update contact field picks list and yes/no values and has number and date inputs; `contactFields.list()` items take optional `type` and `options`.
- Changing a step's type renames it unless its name was typed by hand. The incoming message trigger names every channel.
- A condition cannot be added before the step has fields. A step clicked in the palette goes under the selected step, is connected to it (never from a True or False branch) and is panned into view.

### Changed
- An optional staff field (Conversation assigned, "Assignee") offers Anyone, and no longer makes a node need `staff`.

## [0.5.0] - 2026-12-27

Not released on its own: these changes ship in the 0.6.0 release.

### Added
- Adapter option `staff` (`list()`), with the `HostStaff` and `HostStaffMember` types: the Assign to step is then offered and picks one or several of the host's staff. Without it the step is not offered.

## [0.4.0] - 2026-12-24

Release tag: `foundryx-workflow-builder-v0.4.0`.

### Added
- Adapter option `contactFields` (`list()` and an optional `onAddField(label)`), with the `HostContactField` and `HostContactFields` types: Update contact field then lists the host's own fields, grouped by `group`, and offers New custom field for a name the list lacks.
- Wait offers Seconds as a duration unit (read from the server catalog, so it shows once the server has it).

### Fixed
- A condition's field picker lists what the trigger sends (contact, conversation, channel and the like), not only the acting user's name and email.
- Node names keep the spaces typed into them.
- Tidy keeps a condition's True branch on the left and False on the right, so its lines no longer cross.
- Adding a condition no longer fails when the host mounts no tooltip provider.

### Changed
- Dropdowns, dialogs and tooltips render in a `.fx-wfb` element on the page body, so a host ancestor that is a containing block (a transform, or `container-type` in Safari) no longer shifts them away from their field (the Runs tab's All runs list and a condition's hints included). The builder copies a `dark` class and `data-fx*` switches from its host wrapper onto that element; a host rule that styles `.fx-wfb` only inside its own wrapper does not reach it.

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
