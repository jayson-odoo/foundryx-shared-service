# Hand test: AR-DOCS-FEED-SS

Crew only; the owner sees nothing new. Made-up figures; test copy and fake book only, never a live book.

## URL
crew test copy

## Setup
- One company on a database connection to the fake book, its CRM answering contract 2.26 with `ar_documents` listed.
- One invoice of 6,000.00 by salesperson AGENT1; its customer's default salesperson is AGENT2.
- One receipt of 10,000.00, of which 6,000.00 is matched to that invoice.

## Steps
1. Open the company and add the entity "AR documents".
2. Press Save on the Source tab.
3. Run the task as a dry run.
4. Open the receipt's staged record.
5. Set the CRM's contract to 2.25 and push.

## Expected
- Step 3: the run finishes with 0 failed.
- Step 4: `credit` 10000.00, `unapplied` 4000.00, one match, `cash` 6000.00, `discount` 0.00, `target_agent_code` AGENT1.
- Step 5: nothing is sent, the rows stay staged, and the message names contract 2.26.
