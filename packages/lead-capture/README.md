# @foundryx/lead-capture

The screens that set up lead capture, for any host that reaches the shared service: the sources (Facebook, Google Ads) with connect, reconnect and disconnect, the lead fields with each form's matching, the delivery of leads, and the leads already sent. The shared service's own app uses the same source, so there is one copy.

## Install

1. `npm install <release file address>` (the `.tgz` of `foundryx-lead-capture-v<version>` on the shared service's GitHub releases page). `react` and `react-dom` 19 are peers.
2. On the host's server, forward `<basePath>/<path>` to `<shared service>/api/v1/lead-capture/<path>` with the organisation's key as `Authorization: Bearer <key>`, after checking the host's own right. Pass the status and body through unchanged. Forward only the routes below. The key never reaches the browser.
3. Allow the host's origin on the key, so the setup window can report back.
4. Mount a screen:

```tsx
import { LeadSources, createKeyAdapter } from '@foundryx/lead-capture';
import '@foundryx/lead-capture/styles.css';

const adapter = createKeyAdapter({ basePath: '/api/lead-capture' });

export default function Page() {
  return <LeadSources adapter={adapter} company={{ id, name }} access={{ view: true, manage: isAdmin }} />;
}
```

Create the adapter once (module level or `useMemo`): a new adapter object reads everything again.

| Method and path | Right | Screen |
| --- | --- | --- |
| `GET /sources` | view | Sources, Fields, Delivered leads |
| `DELETE /sources/{id}` | manage | Sources, with `allowDisconnect` |
| `POST /connect-sessions` | manage | Sources |
| `GET /channels` | view | Sources, with a Google Form |
| `POST /sources/{id}/import-existing` | manage | Sources, with a Google Form |
| `GET /sources/{id}/forms` | view | Fields |
| `GET /sources/{id}/forms/{formId}/questions` | view | Fields |
| `PUT /sources/{id}/field-map` | manage | Fields |
| `GET /fields` | view | Fields |
| `PUT /fields` | manage | Fields, unless `hideFieldList` |
| `GET /delivered-leads` | view | Delivered leads |
| `POST /delivered-leads/{id}/send-again` | manage | Delivered leads |
| `GET`, `POST /webhooks`, `DELETE /webhooks/{id}`, `POST /webhooks/{id}/test` | manage | Delivery only |

Never forward `/keys`, `/settings`, `/facebook/*`, `/google/*` or `/leads` for this package. `POST /webhooks` answers a signing secret once: a host that manages its receiver on its own server mounts no `LeadDelivery` and forwards no `/webhooks`.

## Host options

On every screen:

| Option | What it does |
| --- | --- |
| `adapter` | How the screens reach the service. `createKeyAdapter`, or the host's own object of plain functions. |
| `access` | `view: false` shows a no-access line; `manage: false` hides every create, connect, save and remove. Display only: the host's server checks the same right. |
| `company` | A new `id` drops everything loaded and reads again. It is never sent to the server. |
| `language`, `timeZone` | Dates. Without a language: day/month/year. Without a time zone: the browser's. |
| `messages` | The host's own words by key (`LeadCaptureMessages`); English for the rest. The words of the shared list and its menus (Filters, Columns, Rows per page) stay English. |
| `className`, `hideHeader` | `dark` for dark mode; the host draws the title. |

`LeadSources` also takes `onOpenSource` or `sourceHref`, `onMapFields` (where "Map fields" goes), `allowDisconnect` and `hostKinds`. Disconnect counts down ten seconds with a Cancel; leaving the page before that stops it. `LeadFields` takes `hideFieldList` and `initialSourceId`. Column choices are kept in the viewer's browser.

`LeadDeliveries` takes only the options above. It shows names, emails and phones, so give `view` to people who may see leads. "Send again" is on a row only while the service would send something (a delivered, retrying or failed lead); the service records it under the key's name, so the host's server records which person asked. A search is often an email or a phone and travels in the address: the screen never writes it to the page's address, but it is in the request to your server: keep the value of `search` out of the host's own request log. It also reads `GET /sources`, for the filter.

A host whose companies share one key sets `sourceIds` itself, on its server, on both routes: the ids the person's company owns, in place of (or cut down to) what the browser sent. A source that moved between companies carries the time it moved, `<id>~2026-12-26T02:15:00Z`: older leads are then left out, and cannot be sent again. A company with no source sends an empty `sourceIds`, which matches nothing; leaving it out means every source of the key.

### The host's own kind of source

```tsx
const kinds: HostSourceKind[] = [
  {
    key: 'own_form',
    label: 'Own form',
    list: () => myServer.listForms(),
    create: { render: ({ done, cancel }) => <MyFormDialog onSaved={done} onClose={cancel} /> },
  },
];
<LeadSources hostKinds={kinds} {...rest} />;
```

Its rows sit in the same list, search, sort and filter; Create then asks which kind. Use `create: { open: () => ... }` to go to the host's own page instead. When its `list()` fails, the other rows stay and a line says so. The shared service never sees these sources or their leads.

### The host's own Connect button

`useLeadConnect(adapter, onFinished)` gives `open`, `opening` and `error`. Call `open()` inside the click, so the browser allows the window.

## Theming

Every rule of `styles.css` sits below the `.fx-lcp` root the screens render, and dialogs and menus render inside it. Every default variable has zero specificity, so any host rule on `.fx-lcp` wins:

```css
.fx-lcp { --primary: var(--host-brand); --background: var(--host-surface); --border: var(--host-divider); }
.dark .fx-lcp { --background: var(--host-surface-dark); }
```

The base colour names and defaults are those of `@foundryx/workflow-builder` (its README, "Token map"). Dark mode: `dark` on `className` or on any ancestor.

## Versioning and changes

Semver, with the exported types as the public API: [CHANGELOG.md](./CHANGELOG.md) and `documentation/engineering/package-versioning.md`.
