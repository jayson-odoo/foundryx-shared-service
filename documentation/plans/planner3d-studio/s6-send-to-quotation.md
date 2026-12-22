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
- SS half: written on branch `crew/designer-3d-s4` (on top of #467). Red test commit first.
- CRM half: written on branch `crew/designer-3d-s4-quotation`.

## Left
1. Run both halves' tests green; migration checks (SS 0013, CRM `studio_q_0001_send`).
2. Contract: `documentation/planner3d/module-contract.md` 3.10 still says sync-quotation is always 409.
3. CRM: regenerate `config/permission-registry.generated.json` (`scripts/export_menu_gate_data.py`); planner-setup guide.
4. Reviewer and security review; pull requests.
5. Fork: show the number as a link and name skipped products. Needs a mock ask to crew first.
