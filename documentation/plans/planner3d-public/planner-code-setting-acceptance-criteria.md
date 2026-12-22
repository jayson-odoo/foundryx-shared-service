# Planner link code in 3D Planner settings - acceptance criteria

Lane PLANNER-CODE-SETTING. The tenant admin sets the code of the public planner page
(`/p/<code>/planner`) from 3D Planner > Settings, without a platform operator.
Reuses `company_service` (code rule, lookup form, uniqueness) - no second copy.

| ID | Tag | Given / When / Then |
|----|-----|---------------------|
| PCS-01 | [BE] | Given a tenant with no planner company, when the admin saves settings with `plannerCode="SRT"`, then one active company row `SRT` exists for that tenant and `GET /settings` returns `plannerCode="SRT"`. |
| PCS-02 | [BE] | Given another tenant owns `srt`, when the admin saves `plannerCode="SRT"`, then 409 `code` "This code is already registered." and nothing else in the save is written. |
| PCS-03 | [BE] | Given the tenant already has code `SRT`, when the admin saves `plannerCode="SRT2"`, then the same row is renamed (no second row); saving `srt` (case change only) succeeds and keeps one row. |
| PCS-04 | [BE] | Given an invalid code (space, 33 chars, symbol), when saved, then 422 `code` with the same message as the operator registry. |
| PCS-05 | [BE] | A tenant save never reads or changes another tenant's company row. |
| PCS-06 | [BE] | Given the public switch is on and the code is saved, then `GET /public/planner3d/<code>/config` is 200 (any case). |
| PCS-07 | [BE] | `plannerCode` absent = keep the stored code; a blank code with a stored code = 422 (the page switch turns the page off). |
| PCS-08 | [FE] | 3D Planner > Settings shows a "Planner link code" field next to the "Public bathroom planner" switch, using the existing form components; the 409/422 shows next to the field. |
| PCS-09 | [E2E] | Checked at 1280 and 375 px. |
