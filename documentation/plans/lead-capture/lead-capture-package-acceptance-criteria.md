# Lead capture package: acceptance criteria

Lane SS-LEAD-GOOGLE-FORMS, second of three pull requests. The host contract is `lead-capture-package-host-contract.md`.

- **AC-LCP-1** The sources, fields and delivery screens and the connect wizard exist once, in `packages/lead-capture/src`. The dashboard's pages mount that source.
- **AC-LCP-2** The dashboard's lead capture pages look the same before and after at 1280 and 375: list, menus, fields, add form, delivery, add receiver, wizard.
- **AC-LCP-3** The published package renders each screen in a plain page with no provider, session or router from the dashboard.
- **AC-LCP-4** The built files import nothing from Next.js, next-auth or the dashboard, and hold no key, environment value or server address.
- **AC-LCP-5** Every call goes to the host's `basePath`, with no `Authorization` header from the browser.
- **AC-LCP-6** `access` hides what a person may not do; without `view` nothing is requested.
- **AC-LCP-7** Dates follow `language` and `timeZone`; `messages` replaces the package's words; a new `company.id` reads again.
- **AC-LCP-8** A host's own kind of source is listed, searched, sorted, filtered and created beside the others; when it cannot load, the other rows stay and a line says so.
- **AC-LCP-9** Disconnect happens after a ten second countdown and never after Cancel.
- **AC-LCP-10** The host page is not restyled, and dialogs, menus and notices render inside the package's root.
- **AC-LCP-11** Published, versioned and changelog-checked like `@foundryx/workflow-builder`.
- **AC-LCP-12** The frontend image builds with the package source from its second build context.
