# WFB-THEME-S1 hand test: workflow builder theming

## URL
crew test copy

## Setup
1. On the crew test copy, open a page that mounts `@foundryx/workflow-builder` 0.2.0 with its `styles.css`.
2. Use a workflow with an IF (Condition) node that has a True line and a False line.

## Steps
1. Open the workflow in the editor at 1280 px wide.
2. Look at the True line and the False line.
3. In devtools, add a rule `.fx-wfb { --fx-branch-true: #7c3aed; --fx-branch-false: #0891b2; --primary: #7c3aed; }`.
4. Look at the lines, the arrowheads and the Publish button again.
5. Remove the rule. Add `data-fx="on"` to the element that wraps the builder.
6. In devtools, read the computed `--fx-ink` on the `.fx-wfb` element.
7. Repeat steps 1 to 4 at 375 px wide.

## Expected
- Step 2: True is green `#16a34a` and False is red `#dc2626`, the same as before the change.
- Step 4: the True line and its arrowhead are purple `#7c3aed`, the False line and its arrowhead are teal `#0891b2`, and Publish is purple.
- Step 6: `--fx-ink` is `oklch(0.28 0.03 260)`.
- Step 7: the same results at 375 px, with no sideways page scroll.
