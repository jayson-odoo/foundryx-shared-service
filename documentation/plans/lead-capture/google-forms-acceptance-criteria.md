# Google Forms as a lead source: acceptance criteria

Wire contract: `documentation/lead-capture/consumer-integration-guide.md`, sections 2 to 7a and 9.
Tests: `service_backend/tests/test_lead_capture_google_forms.py` (GF),
`service_backend/tests/test_google_forms_connection.py` (GC),
`packages/lead-capture/src/hooks/use-lead-capture-wizard-google-forms.test.ts` (WZ),
`packages/lead-capture/src/lib/google-picker.test.ts` (PK).

| # | Criterion | Proof |
|---|---|---|
| 1 | Google Forms is offered only while the platform's own connection is saved and switched on; with none, every channel, body and code is as before | GF, GC |
| 1a | While it is switched off, a connected source says so and offers no action the server refuses | `packages/lead-capture/test/render.test.tsx`, GF |
| 2 | The page opens on the channel the host asked for and, with `stopAfter: "forms"`, ends once the form is chosen | GF, WZ |
| 3 | The person signs in, chooses one form in Google's picker, and the source is live at once | GF, WZ, PK |
| 4 | The app can read only the form chosen: scopes are `openid email drive.file`, and earlier grants are left out | GF, WZ, `google-oauth.test.ts` |
| 5 | The browser gets the short token and the picker key only when the picker opens, and keeps neither after | GF, WZ |
| 6 | Every answer is stored once: two runs at the same time, a run that dies before the cursor moves, a repeated window | GF |
| 7 | A reworded question keeps filling its field; a removed one sends one `questions_changed` over ten runs, and clears | GF |
| 8 | Google refusing the form moves the source to `NEEDS_RECONNECT`; reconnecting keeps the source and brings the answers sent meanwhile | GF |
| 9 | "Import earlier answers" brings the old answers once, marked `isBackfill` | GF |
| 10 | Another company sees 404 for the source, and never sees the platform's connection | GF, GC |
| 11 | No secret, token or answer in a log line, an error, an event or a response | GF, GC |
| 12 | Settings > Integrations shows the origin and the redirect address to copy; Test says in plain words what is wrong; History says who changed which field and never the value | GC, `connection-form-fields.test.tsx`, `connection-history.test.ts` |
| 13 | No setting name for Google Forms in code, compose, CI or `.env.example` | GC |
| 14 | The reading is on Lead Capture's Scheduled tasks list with its last run, last error and Run now, for the company's own forms only; the list is unchanged for a company without a form while the channel is off | GF, `run-task-action.test.ts` |
| 15 | An answer whose personal data was cleaned is not stored again by a run or an import | GF |
| 16 | The Sources page says once that Google Forms is new, only while it can be chosen and only to a person who may connect a source | `sources/page.test.tsx` |
