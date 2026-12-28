# Studio slice 6: Send to lead quotation (DESIGNER-3D-FINISH S4)

Card and rulings: sorento_crm `documentation/plans/planner/CARD-studio-send-to-quotation.md`. Crew ruling 22 Dec:
a hand-changed or sent quotation is left alone and named; an untouched draft is updated.

## Design
- Studio `POST /v1/studio/designs/{id}/sync-quotation` -> SS `studio_adapter/quotations.py` -> CRM
  `POST /api/v1/external/planner/quotations` over the tenant's `planner_catalogue` connection.
- The call carries the saved version's lines, so it does not wait for the `design.saved` push.
- The CRM checks the person (`userId` from the launch ticket), the lead edit rule, the company and the quotation right.
- The key needs its own ticked right, `integration.planner.quotations`: a key that only reads the catalogue must not
  write. Go-live step: an admin ticks it on the planner integration's role. Until then Send answers a plain 503.
- `quotation_documents.design_lines_fingerprint` (CRM) tells an untouched draft from a hand-changed one.
- `p3_studio_design.quotation_json` (SS, migration 0013) keeps the number for `GET .../quotation`.

## Status at the 22 Dec checkpoint
- SS half: branch `crew/designer-3d-s4` (on top of #467); 221 studio and public planner tests pass.
- CRM half: written on branch `crew/designer-3d-s4-quotation`.

## Left
1. CRM tests on the crew servers (`crew node run`, priority 2); CRM migration check.
2. Reviewer and security review; pull requests.
3. Fork: the number as a link and the left-out products (crew ruling s8: one line in the message place, no mock needed);
   branch `crew/designer-3d-s4-message`.
