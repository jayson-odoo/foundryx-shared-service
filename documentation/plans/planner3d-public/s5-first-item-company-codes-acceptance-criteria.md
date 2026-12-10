# UAC: Planner companies tab on the tenant record (PLANNER-3D-PUB-S5, first item)

Brief: the operator sets a tenant's public planner company code on a screen. Before this, only the API
`POST /planner3d/platform/tenants/{id}/companies` existed (`service_backend/modules/planner3d/routers/operator.py`).
Frontend only; existing components; permission `tenants.manage_modules`. Tags: `[FE]` frontend, `[E2E]` browser pass.

- **CC-AC-01 [FE]** On a platform operator's tenant record, a "Planner companies" tab shows when the operator
  has `tenants.manage_modules`, the tenant is not the platform tenant, and planner3d is active for that tenant.
  In every other case the tab is not there.
- **CC-AC-02 [FE]** The tab lists the tenant's company codes (code, display name, active) in the resource list.
- **CC-AC-03 [FE]** "New company code" opens a dialog with Code and Display name; Create stays off until the
  code is 1 to 32 letters, digits, `-` or `_`; a code already registered shows the server's plain message.
- **CC-AC-04 [FE]** Edit changes the display name; emptying it clears the name.
- **CC-AC-05 [FE]** Turn off / Turn on change `active`; only the action that applies to the row is offered.
- **CC-AC-06 [E2E]** Browser pass at 1280 and 375 px: add, edit, clear, turn off / on, tab hidden on the
  platform tenant and for a tenant without planner3d; no horizontal page scroll.
