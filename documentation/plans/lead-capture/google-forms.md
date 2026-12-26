# Google Forms as a lead source

Extends `modules/lead_capture`; no second pipeline.

| Need | Reused | New |
|---|---|---|
| The Google app's keys | `connections` (platform tenant's row), provider registry, Settings > Integrations | provider `google_forms` (`google_forms_app.py`), `platform_only`, `copy_values`, `connection_events` + History tab |
| Sign-in | connect session, OAuth popup and `/wa-callback` relay, token call shared with Google Ads (`google_oauth.py`) | Forms client (`google_forms.py`), Google's picker (`google-picker.ts`) |
| Reading | backfill claim, cursor and overlap; `leadgen_service.store_for_sources`; unique (source, platform lead id) | `google_forms_service.py`, beat tick every 5 minutes |
| Health and pushes | `mark_needs_reconnect`, `source.updated` | `problem` (`questions_changed` / `problem_cleared`) |
| Screens | hosted wizard, Sources list in `packages/lead-capture` | one step ("Which Google Form?"), "Import earlier answers" |

Decisions:

- **Switch**: On, Off, or Practice (sample forms, refused outside development, test and staging). Practice lets a test copy
  run the whole flow without Google.
- **Changing the Client ID** to another app stops every sign-in made with the old one; each source asks to reconnect at its next read. A Client ID Google does not know asks nobody: it is a setting to correct.
- **A lead id longer than 64 characters** is stored as its SHA-256.
- **Reading**: one run per source, 200 seconds, commit per answer, the cursor moves last.
- Shared drives are not listed in the picker in this version.

Transition: additive only. Migration `0008_lc_google_forms` (nullable columns, one boolean default false) and core
`connection_events` (new, empty). Nothing is offered until the platform's connection is saved and on; switching it off
hides the channel again, stops reading and keeps every lead and source.

Not verified against Google itself: the sandbox has no Google app. The first real sign-in, picker and Test button are
hand-test steps.
