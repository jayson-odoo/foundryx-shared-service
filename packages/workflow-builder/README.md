# @foundryx/workflow-builder

The workflow canvas, node palette, node drawer, run list and run replay, with a workflow list and editor, for any host that reaches the shared service. Install, adapter and publishing: `documentation/engineering/module-packages.md`.

## Theming

The builder draws every colour from CSS variables. A host restyles it by pointing those variables at its own, with no copy of the values and no fork of the package.

### How it works

- Every rule of `styles.css` sits below the `.fx-wfb` root the builder renders; the host page is never restyled.
- Dropdowns, dialogs and tooltips render in a second `.fx-wfb` element the builder adds to the page body, so a host ancestor with a transform or `container-type` cannot shift them. A `dark` class or `data-fx*` switch the host sets on a wrapper around the builder is copied onto it; a host rule that styles `.fx-wfb` only inside its own wrapper does not reach it, so set variables on `.fx-wfb` itself.
- Every default variable is declared at zero specificity (`:where(...)`). Any host rule on `.fx-wfb` wins, whatever order the stylesheets load in.
- Set variables on `.fx-wfb` (light), `.dark .fx-wfb` or `.fx-wfb.dark` (dark). A variable the host leaves alone keeps its default.

### Example: fit a host's own theme

```css
/* host.css: point the builder at the host's own variables */
.fx-wfb {
  --background: var(--host-surface);
  --foreground: var(--host-text);
  --primary: var(--host-brand);
  --primary-foreground: var(--host-on-brand);
  --border: var(--host-divider);
  --fx-branch-true: var(--host-success);
  --fx-branch-false: var(--host-danger);
}
.dark .fx-wfb { --background: var(--host-surface-dark); --foreground: var(--host-text-dark); }
```

### Token map

Base colours (always on):

| Variable | Used for | Default |
| --- | --- | --- |
| `--background` / `--foreground` | Page surface and its text | white / grey 900 |
| `--card` / `--card-foreground` | Node cards, panels | white / grey 900 |
| `--popover` / `--popover-foreground` | Menus, dropdowns, dialogs | white / grey 900 |
| `--primary` / `--primary-foreground` | Main buttons, selection, focus accents | Foundryx orange / white |
| `--primary-active`, `--primary-accent`, `--primary-soft`, `--primary-transparent` | Pressed, darker, tinted and 20 % primary | Foundryx orange scale |
| `--secondary` / `--secondary-foreground` | Secondary buttons | grey 100 / grey 700 |
| `--muted` / `--muted-foreground` | Quiet backgrounds, helper text | grey 50 / grey 500 |
| `--accent` / `--accent-foreground` | Hovered rows and items | grey 100 / grey 700 |
| `--destructive` / `--destructive-foreground` | Delete, errors | Foundryx danger / white |
| `--success`, `--info`, `--warning` (each with `-foreground`, `-active`, `-accent`, `-soft`, `-transparent`) | Run status, notices | Foundryx success, info, warning scales |
| `--mono` / `--mono-foreground` | Dark chips and badges | grey 900 / grey 50 |
| `--border`, `--input`, `--ring` | Lines, field borders, focus ring | grey 200, grey 200, grey 400 |

Branch lines on the canvas (always on; the fallback is the colour they always had):

| Variable | Line | Default |
| --- | --- | --- |
| `--fx-branch-true` | IF: True | `#16a34a` |
| `--fx-branch-false` | IF: False | `#dc2626` |
| `--fx-branch-answer` | Ask a question: Answer | `#2563eb` |
| `--fx-branch-timeout` | Ask a question: Timeout | `#d97706` |
| `--fx-branch-inside` | Business hours: Inside hours | `#16a34a` |
| `--fx-branch-outside` | Business hours: Outside hours | `#64748b` |
| `--fx-branch-failed` | Send message, Ask a question, HTTP request: Failed | `#dc2626` |
| `--fx-branch-invalid` | Ask a question: Invalid | `#ea580c` |

Foundryx palette (only while the palette switch is on, see below):

| Variable | Used for | Default (Slate) |
| --- | --- | --- |
| `--fx-bg`, `--fx-surface`, `--fx-surface-2` | Page, card and raised surfaces | `oklch(0.97 0.006 255)`, `oklch(1 0 0)`, `oklch(0.985 0.004 255)` |
| `--fx-line`, `--fx-line-2` | Hairlines, stronger borders | `oklch(0.92 0.008 255)`, `oklch(0.86 0.012 255)` |
| `--fx-ink`, `--fx-ink-2`, `--fx-ink-3` | Text, secondary text, quiet text | `oklch(0.28 0.03 260)`, `oklch(0.45 0.03 260)`, `oklch(0.54 0.025 260)` |
| `--fx-link`, `--fx-link-bg` | Links and link buttons | `oklch(0.5 0.17 262)`, `oklch(0.95 0.03 262)` |
| `--fx-act`, `--fx-act-ink`, `--fx-act-rgb` | Main action button, its text, its RGB for shadows | `#cc3333`, `#ffffff`, `204, 51, 51` |
| `--fx-ok`, `--fx-ok-bg`, `--fx-ok-ink` | Done / success | green set |
| `--fx-warn`, `--fx-warn-bg`, `--fx-warn-ink` | Warnings | amber set |
| `--fx-info-bg`, `--fx-info-ink` | Information | blue set |
| `--fx-chip`, `--fx-chip-ink` | Status chips | `oklch(0.95 0.025 262)`, `oklch(0.42 0.09 262)` |
| `--fx-toast-bg`, `--fx-toast-ink`, `--fx-toast-link` | Notices | dark slate, near white, light blue |
| `--fx-shade-rgb`, `--fx-shade`, `--fx-lift`, `--fx-scrim` | Shadows and overlays | slate at 6 %, 30 %, 45 % |
| `--fx-r-s`, `--fx-r-m`, `--fx-r-l`, `--fx-r-pill` | Corner radii | `6px`, `10px`, `14px`, `999px` |
| `--fx-t-press`, `--fx-t-hover`, `--fx-t-open`, `--fx-t-layout`, `--fx-t-toggle`, `--fx-t-close`, `--fx-t-pulse` | Motion timings | `0.15s` to `1.8s` (`1ms` under reduced motion) |
| `--fx-ease-out`, `--fx-ease-in-out`, `--fx-ease-spring` | Motion curves | cubic-beziers |
| `--fx-font` | Font stack | Geist, system fallbacks |

### Dark mode

Add `dark` to the builder root's class (`<WorkflowBuilder className="dark" ... />`) or to any ancestor, such as the host's `<html>`. Dark defaults use the same zero specificity, so `.dark .fx-wfb { ... }` overrides them.

### Foundryx palette switch

`data-fx="on"` on the builder root or on any ancestor turns the Foundryx palette on. Choose a light palette with `data-fx-pal` (`slate` default, `sand`, `mint`) and a dark one with `data-fx-dpal` (`midnight` default, `graphite`, `forest`), on the same element. The `--fx-*` palette variables above are still overridable on `.fx-wfb`.

```html
<div data-fx="on" data-fx-pal="sand">
  <!-- the builder renders its .fx-wfb root in here -->
</div>
```

## Host options

A host that draws its own header mounts `WorkflowEditor` with `hideToolbar` and feeds the header from the editor's state and actions:

```tsx
const { state, actions, editorProps } = useWorkflowEditorControls();
// state: { workflowId, name, dirty, valid, published, saving, ready } | null
// actions: setName, save, validate, publish, unpublish, archive
<MyHeader state={state} onPublish={actions.publish} />
<WorkflowEditor adapter={adapter} workflowId={id} hideToolbar hideTabs {...editorProps}
  onPublished={...} onUnpublished={...} onArchived={...} />
```

`initialView="runs"` with `initialRunId` opens the Runs view on a given run. `WorkflowList` takes `hideToolbar` and `emptyState`. Every option is optional; without them nothing changes.

## Versioning and changes

This package follows semver, with the exported types as the public API. What changed in each release is in [CHANGELOG.md](./CHANGELOG.md); what counts as a breaking change and how a feature is deprecated is in `documentation/engineering/package-versioning.md`.
