# Changelog

All notable changes to `@foundryx/lead-capture` are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](../../documentation/engineering/package-versioning.md).

A pull request that changes an exported type file (`types/index.d.ts`, `src/types.ts`,
`src/index.ts`, `src/key-adapter.ts`, `src/messages.ts`) must add a line under Unreleased; CI
checks it.

## [Unreleased]

## [0.3.0] - 2026-12-26

Release tag: `foundryx-lead-capture-v0.3.0`. 0.2.0 is the Google Forms release.

### Added
- `LeadDeliveries`: the leads the service sent, by channel, source, delivery state, test lead and received time, with "Send again" on a row.
- `LeadCaptureAdapter.deliveredLeads` (optional; `createKeyAdapter` has it): `GET /delivered-leads` and `POST /delivered-leads/{id}/send-again`, two more routes for the host to forward.
- Types `DeliveredLead`, `DeliveredLeadCalls`, `DeliveredLeadQuery`, `DeliveredLeadStatus`, and the messages of the screen.
- `DeliveredLeadCalls.list` gets an `AbortSignal` as its second value: pass it to your request to cancel one nobody waits for. An adapter may ignore it.
- What a person searches in `LeadDeliveries` is never written to the page's address, so it is gone after a reload.

### Fixed
- A text too long for its column no longer breaks the page on a host without its own tooltip provider (every screen, since 0.1.0).
- Date columns in the source and receiver lists show the whole date and time, also on a phone.
- The "..." menu of each source stays at the right edge of the list on a narrow screen.

## [0.2.0] - 2026-12-22

Release tag: `foundryx-lead-capture-v0.2.0`.

### Added
- Google Forms as a channel: its name in the list and filter, `Reconnect`, who signed in, and a mark while a mapped question is gone from the form.
- `ConnectInput.channel` and `ConnectInput.stopAfter`: `useLeadConnect` can open on one channel's sign-in and end once the Page, account or form is chosen.
- `LeadSource.accountEmail` and `LeadSource.problem` (both optional).
- `LeadCaptureAdapter.importExisting` (optional; `createKeyAdapter` has it): "Import earlier answers" on a live Google Form.
- `LeadCaptureAdapter.channels` (optional; `createKeyAdapter` reads `GET /channels`): while Google Forms is switched off its sources say so and offer no action the service refuses.
- Messages `importExisting`, `importStarted`, `questionRemoved` and `readingOff`.

## [0.1.0] - 2026-12-22

Release tag: `foundryx-lead-capture-v0.1.0`.

### Added
- First release: the lead capture set-up screens `LeadSources`, `LeadFields` and `LeadDelivery`, moved out of the shared service's own app.
- `createKeyAdapter({ basePath, headers?, fetch?, leadsUrl? })`, which reads and writes through the host's own server.
- `useLeadConnect(adapter, onFinished)`, which opens the hosted setup page from a host's own button.
- `LeadSources` option `hostKinds`: the host's own kinds of source, in the same list.
