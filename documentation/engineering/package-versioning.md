# Package versioning

How `@foundryx/workflow-builder`, `@foundryx/lead-capture` and `@foundryx/shared-service-client` (the packages under `packages/`, see `module-packages.md`) are versioned, how a change is announced, and how a feature is retired. A host that pins one release address must be able to read what changed and what will break before it upgrades.

## Versions

All packages follow [Semantic Versioning](https://semver.org/): `MAJOR.MINOR.PATCH`.

- **Public API = the exported types.** What a host can compile against is the `index.d.ts` each package ships: `types/index.d.ts` (hand-written) for the two screen packages, and the build of `src/index.ts`, `src/schema.ts` and `src/transport.ts` for the client. A name, prop or field that appears there is public. Anything not exported is private and may change in any release. The colour variables on `.fx-wfb` and `.fx-lcp` (see `module-packages.md`) are public too.
- **Major (X.0.0): a breaking change.** A host's existing code stops compiling or behaves differently: a removed or renamed export, prop or field; a field that was optional becoming required; a narrower accepted value; a changed return shape; a removed colour variable.
- **Minor (0.X.0): a backward compatible addition.** A new export, an optional prop or field, a new colour variable, a new deprecation.
- **Patch (0.0.X): a fix** with no change to the exported types.
- **Before 1.0.0** a minor may carry a breaking change, but it must still be listed under "Changed" or "Removed" with the word "Breaking" at the start of the line.
- The version in `package.json` is the release: a push to `main` with a new version publishes it (`publish-packages.yml`). Bump it in the same pull request that moves the Unreleased lines of the CHANGELOG under the new version heading with its date.

## Changelog

Each package has a `CHANGELOG.md` in the [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) layout: an `Unreleased` section, then one section per release (newest first) with the date and the release tag (`foundryx-workflow-builder-v0.1.0`). Entries sit under Added, Changed, Deprecated, Removed, Fixed or Security, one line each, in plain words a host owner understands.

The GitHub release note carries the package, the version and a link to that package's CHANGELOG (`scripts/publish-packages.sh`).

## Deprecation

Nothing public is removed without one minor release of warning.

1. In the first minor, mark the export, prop or field with a `@deprecated` JSDoc tag that names the replacement (`@deprecated Use X instead. Removed in 2.0.0.`), keep it working, and add a line under "Deprecated" in the CHANGELOG.
2. In a later release that is at least one minor after the deprecation, and only in a major, remove it and add a line under "Removed".

A security fix may skip the warning; the CHANGELOG line says why.

## CI check

`scripts/check-package-changelog.mjs` runs as its own workflow, `.github/workflows/changelog-check.yml`, on every pull request that touches `packages/**`. It fails when the diff changes an exported type file of a package without also changing that package's `CHANGELOG.md`. The files that count are listed in `PACKAGES` at the top of the script (workflow builder: `types/index.d.ts`, `src/types.ts`, `src/index.ts`, `src/key-adapter.ts`; lead capture: the same and `src/messages.ts`; client: `src/schema.ts`, `src/transport.ts`, `src/index.ts`). A pull request that touches no package, or only tests, scripts or other source, is not affected.

Escape hatch for a change that is not public (a comment, a type moved with no change to what is exported): add the `skip-changelog` label to the pull request, or put a line that is exactly `[skip-changelog]` in its description. Say why in the description.

The script's own tests run first in the same step: `node --test scripts/check-package-changelog.test.mjs`.
