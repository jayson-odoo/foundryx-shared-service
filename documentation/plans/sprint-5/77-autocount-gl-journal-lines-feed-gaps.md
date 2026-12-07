# 77 - GL journal lines feed: contract 2.19 gap close (lane SS-GL-JOURNALS-FEED)

Status: Build. Builds on plan 76 (lane SS-GL-JOURNALS, #402, merged), which already ships the preset, mapping
row, canonical record and the 2.19 gate. This lane closes what the contract asks and #402 does not:

1. The 5000-line cap per record (contract section 2): a month with more lines is refused (that record only,
   named mapping error), never split and never pushed.
2. The resend of Sep, Oct, Nov 2026 and Nov 2025 for both books (Sorento and Mocha): a documented, repeatable
   path (see the PR body and the runbook section below once written).
