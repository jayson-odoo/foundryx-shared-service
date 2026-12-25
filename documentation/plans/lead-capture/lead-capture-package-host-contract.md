# `@foundryx/lead-capture` host contract (draft 2, for 0.1.0)

The types below are what a host compiles against. A name marked "PR 3" arrives in 0.2.0 with Google Forms; everything else is in 0.1.0. A later change to this contract is posted here first.

## 0. What draft 2 changed

- `LeadConnectWizard` is not exported: a host never mounts it.
- `company` is optional; dates without a `language` are day/month/year (draft 1 said the browser's).
- `LeadSourcesProps` gains `allowDisconnect` (off by default) and `sourceHref`. Disconnect is a ten second countdown with a Cancel, no confirm dialog.
- With `hostKinds`, Create opens a small choice dialog, not a menu.
- `LeadCaptureAdapter`: no `channels()` (the hosted page reads the channels itself, so `GET /channels` needs no forwarding); `createConnectSession` answers `{url}`; new optional `countsLeads`. Its members are plain functions.
- `KeyAdapterOptions` gains `leadsUrl`, needed only by `LeadDelivery`.
- `useLeadConnect` takes an optional third argument, the text shown when the setup could not be opened.
- `messages` covers this package's words; the shared list's own (Filters, Columns, Rows per page) stay English.

The published `types/index.d.ts` and the README are the contract of record; the sections below are as first posted.

## 1. How it is published, versioned and installed (same as `@foundryx/workflow-builder` today)

- A push to `main` that touches `packages/**` runs `.github/workflows/publish-packages.yml`, which runs `scripts/publish-packages.sh`. For each package whose `version` has no release yet it packs the package and creates a GitHub release `<package>-v<version>` holding one `.tgz`. A version that already has a release is skipped. There is no npm registry.
- This package's first release is tagged `foundryx-lead-capture-v0.1.0`. A host installs it by the release file's address and pins it.
- Semver over the exported types (`documentation/engineering/package-versioning.md`). Before 1.0.0 a minor may break, and the changelog line then starts with "Breaking". `scripts/check-package-changelog.mjs` fails a pull request that changes exported types with no changelog line; this package is added to its list.
- `react` and `react-dom` 19 are peers. The shared service client is bundled in, so a host installs one file.
- Import `@foundryx/lead-capture/styles.css` once. Every rule sits below `.fx-lcp`, so the host page is not restyled.

## 2. What it exports

```ts
export const LeadSources: ComponentType<LeadSourcesProps>;     // source list, connect, reconnect, host's own kinds
export const LeadFields: ComponentType<LeadFieldsProps>;       // the lead fields and each form's matching
export const LeadDelivery: ComponentType<LeadCaptureProps>;    // push receivers or pull
export const LeadConnectWizard: ComponentType<LeadConnectWizardProps>; // the hosted popup page's content
export function createKeyAdapter(options: KeyAdapterOptions): LeadCaptureAdapter;
export function useLeadConnect(adapter: LeadCaptureAdapter, onFinished: (r: ConnectResult) => void):
  { open(input?: ConnectInput): Promise<void>; opening: boolean; error: string | null };
```

`LeadConnectWizard` is used by the shared service's own hosted page. A host does not mount it: Google and Facebook sign-in only return to the shared service's address. A host opens the hosted page with `LeadSources` or `useLeadConnect`.

## 3. Host options, the same on every screen

```ts
export interface LeadCaptureProps {
  adapter: LeadCaptureAdapter;
  company: { id: string; name: string };
  access: { view: boolean; manage: boolean };
  language?: string;                        // BCP 47, for dates and numbers; the browser's when omitted
  messages?: Partial<LeadCaptureMessages>;  // the host's own words; English for any key left out
  timeZone?: string;                        // IANA; the browser's when omitted
  className?: string;                       // "dark" turns dark mode on
  hideHeader?: boolean;                     // the host draws the page title
}
```

- **Theme.** CSS variables on `.fx-lcp`, with the variable names and defaults of the workflow builder README (`--background`, `--foreground`, `--primary`, `--border`, ...). Dark: `dark` on `className` or on any ancestor.
- **Company.** Changing `company.id` drops everything loaded and reads again. It is NOT sent to the server as proof of anything: the host's server picks the company's key from its own session.
- **Access.** `view: false` shows a no-access message; `manage: false` hides every create, connect, save and remove. This is display only. The host's server must check the same right on every write it forwards.
- **Language.** 0.1.0 ships English and the `messages` keys. `LeadCaptureMessages` is a flat map of string keys, exported as a type.

## 4. Calling the API through the host's own server

```ts
export interface KeyAdapterOptions {
  basePath: string;                         // the host's forwarding route, e.g. "/api/lead-capture"
  headers?: HeadersInit | (() => HeadersInit | Promise<HeadersInit>); // the host's own session, never the key
  fetch?: typeof fetch;
}
```

The host forwards `<basePath>/<path>` to `<shared service>/api/v1/lead-capture/<path>` and adds the company's key as the gateway asks. Status codes and the body `{"error": {"code", "message"}}` pass through unchanged. The key never reaches the browser.

Forward only these (an allowlist, not a wildcard):

| Method and path | Right | Screen |
| --- | --- | --- |
| `GET /channels` | view | Sources |
| `GET /sources` | view | Sources, Fields |
| `DELETE /sources/{id}` | manage | Sources |
| `POST /connect-sessions` | manage | Sources |
| `GET /sources/{id}/forms` | view | Fields |
| `GET /sources/{id}/forms/{formId}/questions` | view | Fields |
| `PUT /sources/{id}/field-map` | manage | Fields |
| `GET /fields` | view | Fields |
| `PUT /fields` | manage | Fields, unless `hideFieldList` |
| `GET`, `POST /webhooks`, `DELETE /webhooks/{id}`, `POST /webhooks/{id}/test` | manage | Delivery only |
| `POST /sources/{id}/import-existing` (PR 3) | manage | Sources |

Never forward `/keys`, `/settings`, `/facebook/*`, `/google/*` or `/leads` for this package. `POST /webhooks` answers a signing secret once: a host that manages its receiver on its own server should not mount `LeadDelivery` and should not forward `/webhooks`.

`LeadCaptureAdapter` is an exported interface, so a host may write its own instead of using `createKeyAdapter`:

```ts
export interface LeadCaptureAdapter {
  channels(): Promise<LeadChannel[]>;
  listSources(query: SourceQuery): Promise<{ data: LeadSource[]; total: number }>;
  allSources(): Promise<LeadSource[]>;
  disconnect(sourceId: string): Promise<void>;
  createConnectSession(input: ConnectInput & { returnOrigin: string }): Promise<{ url: string; expiresAt: string }>;
  listForms(sourceId: string): Promise<LeadFormList>;
  formQuestions(sourceId: string, formId: string): Promise<LeadFormQuestions>;
  saveFieldMap(sourceId: string, formId: string, map: Record<string, string | null>): Promise<LeadSource>;
  getFields(): Promise<{ data: LeadField[]; isDefault: boolean }>;
  saveFields(fields: LeadField[]): Promise<{ data: LeadField[]; isDefault: boolean }>;
  receivers?: LeadReceiverCalls;            // only for LeadDelivery
  importExisting?(sourceId: string): Promise<void>; // PR 3
}
```

`LeadSource` is the gateway's source item as the consumer guide lists it, plus `leads7d?: number`. The key-authed gateway has no 7-day count, so that column is hidden for a host using `createKeyAdapter`.

## 5. Connecting

```ts
export interface ConnectInput {
  sourceId?: string;                        // reconnect or map this source
  channel?: 'facebook' | 'google' | 'google_forms'; // PR 3
  stopAfter?: 'forms';                      // PR 3
}
export interface ConnectResult { sourceId: string | null; finished: boolean }
```

`open()` opens the popup inside the click, asks for a session with `returnOrigin` = the page's own origin, and points the popup at the answer's `url`. It accepts a message only from that popup AND from the origin of that `url`. `finished: true` is `lead-capture:done`; `false` is `lead-capture:closed`. The host's origin must be in the key's allowed origins, as the consumer guide says today.

## 6. Sources screen, and the slot for the host's own kind of source

```ts
export interface LeadSourcesProps extends LeadCaptureProps {
  hostKinds?: HostSourceKind[];
  onOpenSource?: (source: LeadSource) => void;
  onMapFields?: (sourceId: string) => void; // e.g. go to the host's page that mounts LeadFields
}
export interface HostSourceKind {
  key: string;                              // "host:" is added in front, so it can never clash with a platform
  label: string;                            // shown as the Channel, in the filter and in the Create menu
  icon?: ComponentType<{ className?: string }>;
  list(): Promise<HostSource[]>;            // read by the host from its own server
  create: { render(ctx: { done(): void; cancel(): void }): ReactNode } | { open(): void };
  onOpen?(id: string): void;
  actions?: Array<{ key: string; label: string; needsManage?: boolean; run(id: string): Promise<void> | void }>;
}
export interface HostSource {
  id: string; name: string; account?: string | null;
  status: 'LIVE' | 'WAITING_FOR_TEST' | 'NEEDS_RECONNECT' | 'DISCONNECTED';
  lastLeadAt?: string | null; createdAt: string;
}
```

- With `hostKinds`, Create becomes a menu: the shared service's channels, then each host kind. `create.render` is drawn in the package's dialog and calls `done()` to close and reload; `create.open` goes to the host's own page.
- Host rows sit in the same list, search, sort and filter as the others. A host kind whose `list()` fails shows its own message and never hides the other rows.
- The shared service never sees host sources or their leads. Their matching belongs to the host, so they do not appear in `LeadFields`.

## 7. Fields screen

```ts
export interface LeadFieldsProps extends LeadCaptureProps {
  hideFieldList?: boolean;   // the host publishes its fields from its own server (PUT /fields)
  initialSourceId?: string;  // opens on this source's forms
}
```

## 8. What the tests hold

The built package renders in a plain page with no provider from this app; the built files hold no import from `service_frontend` and no key, secret or server address; the typed props match what the components accept; a message from another origin or window is ignored; this app's own pages look and work the same before and after at 1280 and 375.
