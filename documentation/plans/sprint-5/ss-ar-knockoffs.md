# SS-AR-KNOCKOFFS - AutoCount knock-off feed (`ar_knockoffs`, contract beside 2.10)

Lane MOCHA-INC-S2-KNOCKOFF-SS. CRM plan: sorento-crm `documentation/plans/sales/PLAN-incentive-scheme-rules-05dec.md`
(Build slices, Slice 2) and its UAC (AC-3.F1..F4). Status: planning; the design follows below as it lands.

Read-only extractor over AutoCount `ARPaymentKnockOff` + `ARCNKnockOff` with the paying document's own date,
one record per knocked-off invoice or debit note, sent on change plus a one-off history backfill. AutoCount is
never written.
