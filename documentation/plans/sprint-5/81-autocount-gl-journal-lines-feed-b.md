# 81 - GL journal lines feed, part B (lane SS-GL-JOURNALS-FEED)

Status: Plan. Follows plan 80 (part A, #408, merged): the 5000-line cap and the four-month, both-books resend
runbook. Part B's scope is being confirmed with crew on the PR before any code is written.

Candidate left over from part A: the contract (sorento-crm `CONTRACT-gl-journal-lines-feed.md` section 2) asks for
the sales and return account prefixes (default 500, 510) to be "a mapping row in the shared service". Today they
live in the text of the three preset queries (`_GL_ACCOUNTS`, `presets.py`), editable on the task's SQL only.
