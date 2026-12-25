# Lead capture package: plan

Moves the lead capture set-up screens to `packages/lead-capture/src`, used by the dashboard and published for other hosts. No redesign and no server change. How it works now: `documentation/engineering/module-packages.md`, "Lead capture".

## Order

1. Move the screens, their hooks, types and words; the dashboard gives them an adapter over its own services. Before and after screenshots at 1280 and 375.
2. The published build: stand-ins for the dashboard's session, router, preferences and grace window; the key adapter; types, tests in a plain page.
3. CI (typecheck, lint, tests, changelog check), the image's second build context, docs.

## Decisions

- The source lives in the package, the shared list, dialogs and tokens stay in the dashboard and are bundled at build.
- The hosted setup page stays on the shared service's address: Google and Facebook sign-in return only there. A host opens it in a window.
- The grace window of a destructive action runs in the browser for a host, on the server for the dashboard.
- The scoped stylesheet recipe moved from the workflow builder's build to `scripts/package-css.mjs`; that package's output is byte-identical.

## Transition

Nothing to migrate. The dashboard changes with its next deploy; `foundryx-lead-capture-v0.1.0` is published when this merges. Google Forms arrives in 0.2.0.

## Later slice

The list of leads with their delivery state, one lead, and Send again: `lead-delivery-list.md`. Not started; it follows the Google Forms pull request.
