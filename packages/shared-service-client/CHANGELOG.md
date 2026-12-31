# Changelog

All notable changes to `@foundryx/shared-service-client` are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](../../documentation/engineering/package-versioning.md).

A pull request that changes an exported type file (`src/schema.ts`, `src/transport.ts`,
`src/index.ts`) must add a line under Unreleased; CI checks it. `src/schema.ts` is generated:
regenerate it, then describe what changed in the public routes.

## [Unreleased]

## [0.4.0] - 2026-12-26

Release tag: `foundryx-shared-service-client-v0.4.0`. 0.3.0 is the Google Forms release.

### Added
- `GET /api/v1/lead-capture/delivered-leads` and `POST /api/v1/lead-capture/delivered-leads/{lead_id}/send-again`, both with `sourceIds`.
- `RequestOptions.signal`: cancels a call.
- A request body that is `FormData` is sent as it is (a file upload).
- The workflow file upload route (`POST /workflows/files`).
- The secret header routes (`POST /workflows/secrets`, `PUT /workflows/secrets/{secret_id}`).

## [0.3.0] - 2026-12-22

Release tag: `foundryx-shared-service-client-v0.3.0`.

### Added
- `POST /api/v1/lead-capture/sources/{source_id}/import-existing`.
- A lead source's `accountEmail` and `problem`; a lead answer's `label`; `channel` and `stopAfter` on `POST /api/v1/lead-capture/connect-sessions`.

## [0.2.0] - 2026-12-22

Release tag: `foundryx-shared-service-client-v0.2.0`.

### Added
- Types of the lead capture routes (`/api/v1/lead-capture/*`), read by `@foundryx/lead-capture`.
- `scope` (`manage` or `leads`) on the lead capture gateway key routes.
- Routes under `/api/v1/omnichannel` for a workspace's workflow runs: `GET /workflows/runs` lists every run of the workflows it owns, newest first, and `GET` and `PUT /workflows/settings` read and set its run retention (`runRetentionDays`).

### Changed
- The catalog response type gained `workspaceId` (commit 2036b494, after tag `foundryx-shared-service-client-v0.1.0`; it shipped only inside `@foundryx/workflow-builder` 0.1.0, which bundles this client). The next release of this package carries it.

## [0.1.0] - 2026-12-19

Release tag: `foundryx-shared-service-client-v0.1.0` (commit 34253491).

### Added
- First release: types generated from the shared service OpenAPI document, limited to the
  workflow and business hours routes under `/api/v1/omnichannel`.
- `createTransport({ basePath, headers?, fetch? })`, a small fetch wrapper that sends JSON and
  throws `SharedServiceError` (status and body) on a non-2xx answer.
