# 83 - GL journal lines feed carries debtor and salesperson (lane SALES-CN-AGENT-8DEC, shared-service half)

Status: Build. Follows plan 82 (contract 2.19 / 2.20); consumer = the CRM lane SALES-TALLY-8DEC
(`CONTRACT-gl-journal-lines-feed.md` revision 2, contract 2.21).

## Why

The CRM leaderboard credits a 520 Discount Allowed line to a salesperson. An A/R credit note (`RC`) has no agent of
its own: AutoCount ties it to what it was knocked off against. The feed therefore names each line's debtor and
salesperson (owner ruling, 8 Dec).

## Rules (owner ruling, 8 Dec)

- `RD` line (A/R debit note): agent = `ARDN.SalesAgent`; debtor = `ARDN.DebtorCode`.
- `RC` line (A/R credit note, `ARCN`): debtor = `ARCN.DebtorCode`. Agent from the note's knock-offs
  (`ARCNKnockOff`, `DocKey` = `ARCN.DocKey`): `KnockOffDocType` `RI` -> `ARInvoice` (`DocKey`) -> the sales document
  named by `ARInvoice.SourceType` (`IV` -> `IV.SalesAgent`, `CS` -> `CS.SalesAgent`, else `ARInvoice.SalesAgent`);
  `RD` -> `ARDN.SalesAgent`. A blank agent is NULL (trimmed).
- One distinct agent: one line, that agent, ref unchanged `{SourceKey}:{GLDtlKey}`.
- Two or more agents: one wire line per agent in agent-code order, amount = the GL line x (the agent's knock-off sum
  / the note's knock-off total), each part rounded to the cent, the remainder put on the largest share so the parts
  sum to the GL line exactly; refs `{SourceKey}:{GLDtlKey}:{n}`, n = 1...
- No knock-off: agent = the debtor's own `Debtor.SalesAgent` (`Debtor.AccNo` = `ARCN.DebtorCode`).
- `JE` line: no agent, no debtor (the keys are left off the wire).

## Design

1. **Line query, still one SELECT the engine pages.** A new `OUTER APPLY` per GL line returns one row per salesperson
   of the note's knock-offs (agent, that agent's knock-off sum, the note's total, a count). The query therefore
   answers one row per (GL line, salesperson); a line with no knock-off is one row from the debtor fallback. New
   columns: `DebtorCode`, `AgentCode`, `KoAmount`, `KoTotal`. The query's own `SUM` is confined to that apply (raw
   amounts elsewhere, as before).
2. **Split in Python, after fetch.** `CanonicalGlJournalLines` folds the rows that share a line ref (a `before`
   validator, ahead of the unique-ref check) into one `CanonicalGlJournalLine` carrying `agent_parts` (agent, exact
   part) when two or more salespeople appear. The staged record holds the folded line, so the wire decision is made
   at push time.
3. **Wire gate.** `debtor_code` / `agent_code` and the per-agent lines are sent only when the CRM advertises >= 2.21
   (`documents.GL_JOURNAL_AGENT_MIN_CONTRACT`, same gate shape as `branch_code` / e-invoice; the sink passes
   `advertised_contract` to the GL record). Below 2.21, or unknown, the payload is byte-identical to before and a
   split folds back to the one GL line. `ko_amount`, `ko_total`, `agent_parts` are never on the wire. A code over the
   contract cap (debtor 64, agent 100) goes out as absent, never a rejected month. A split whose knock-off total is
   not positive is a named error for that month.
4. **Fingerprint (AC-16).** A knock-off added to an old credit note moves no GL line and no `LastModified`, so the
   fingerprint query gains the month's `RC` knock-off count, amount sum and `KnockOffDocKey` sum
   (`FpKoCount`, `FpKoAmount`, `FpKoKeys`); a new or re-pointed knock-off re-sends that note's month. Every stored
   fingerprint changes once, so every month re-sends once after the deploy (idempotent at the CRM).
5. **Backfill.** Module 0.37.0 + Alembic 0066 (`backfill_gl_journal_agents`; `update_tenant` runs the same pass below
   0.37.0): the three stored queries are rewritten onto the new preset only when each equals the frozen 0.35.0 text or
   the live preset; a customised task keeps its queries with one WARNING. The four line rows (`DebtorCode`,
   `AgentCode`, `KoAmount`, `KoTotal`) are added to every task unless a row for that field exists.

## Acceptance (tests, red first)

`tests/test_autocount_gl_journal_lines_agents.py`:

- AC-14 one agent: one line, ref unchanged; 70 / 30 split of -100.00 and -351.00 exact (-70.00 / -30.00,
  -245.70 / -105.30), refs `:1` `:2` in agent order, a three-way -10.00 split sums to -10.00 with the cent on the first
  largest share; every GL line of a note splits on its own.
- AC-15 an unapplied note line takes the agent the query gave it, `RD` its own, `JE` neither key; blank agent or
  debtor is left off.
- AC-16 the fingerprint query carries the knock-off columns.
- AC-17 below 2.21 / unknown the wire is the old one and the split folds back; at 2.21 the sink sends the fields.
- Backfill: stock task moves, customised task untouched with one WARNING, rows never duplicated, idempotent, scoped
  to a tenant, no commit; module 0066 chains onto 0065; manifest 0.37.0.

## Live validation (read-only AutoCount, 8 Dec; counts and RM only)

Line query run per month through the real mapping engine; "wire" = the 520 + journal lines the CRM would receive.

| Book | Month | GL sum of kept accounts | Wire total at 2.21 | Wire total below 2.21 | Wire lines 2.21 / old |
|------|-------|------------------------|--------------------|-----------------------|-----------------------|
| Sorento | Sep | -760,316.76 | -760,316.76 | -760,316.76 | 420 / 420 |
| Sorento | Oct | -341,160.35 | -341,160.35 | -341,160.35 | 393 / 391 (2 lines split in 2) |
| Sorento | Nov | -658,472.85 | -658,472.85 | -658,472.85 | 369 / 369 |
| Sorento | Dec 1-8 | -12,850.18 | -12,850.18 | -12,850.18 | 32 / 32 |
| Mocha | Sep | -161,145.32 | -161,145.32 | -161,145.32 | 392 / 392 |
| Mocha | Oct | -93,958.17 | -93,958.17 | -93,958.17 | 334 / 334 |
| Mocha | Nov | -137,538.98 | -137,538.98 | -137,538.98 | 362 / 362 |
| Mocha | Dec 1-8 | -22,417.45 | -22,417.45 | -22,417.45 | 76 / 76 |

520 note lines by agent source (Sep 1 - Dec 8):

| Book | Group | GL lines | RM | Lines without agent |
|------|-------|----------|----|---------------------|
| Sorento | RC knocked off, one agent | 1,182 | -1,091,467.92 | 0 |
| Sorento | RC split across two agents (-676.35 total, parts sum exactly) | 2 | -676.35 | 0 |
| Sorento | RC unapplied (debtor agent) | 6 | -1,460.85 | 0 |
| Sorento | RD own agent | 10 | +1,094.78 | 0 |
| Mocha | RC knocked off, one agent | 1,156 | -415,059.92 | 0 |

Sorento Nov 520: RC one agent 361 lines -351,804.18 + RD 4 lines +124.73 = -351,679.45, equal to the earlier gap.
The fingerprint and header queries also ran clean live (fingerprint: 4 months, e.g. 420-645 knock-offs per month).

## Deploy order

CRM at 2.21 first, then this module. If deployed earlier, run the GL task repush from 2025-11-01 after the CRM
advertises 2.21 (`POST /companies/{id}/entities/gl_journal_lines/etl-task/repush`), since a month pushed below 2.21
carries no agents. A split's `:n` follows agent-code order, and the CRM replaces the whole month on each push, so a
changed split never leaves stale lines.

## Risks (accepted)

- The line query runs the apply for every `RC` GL line of the month (debtor control and tax rows too, dropped by the
  Python filter): Nov Sorento read 1,614 rows in under a second.
- Raw rows now multiply by salesperson count (rare); far below the 50,000 raw ceiling.
- A knock-off whose sales document has a blank agent is its own NULL "agent" share, so its part goes out without an
  `agent_code` (the CRM keeps it unattributed).
- The fingerprint does not see a salesperson changed on an old invoice (no knock-off row moves); the daily reconcile
  or the next edit of the note covers it.
