# Hand test - further description on PO lines (PO-FURTHER-DESC)

## URL
crew test copy

## Setup
- Shared Service test copy with a purchase order task on the AutoCount test book (db3).
- A CRM test copy as its target. In the Shared Service, Settings > Integrations, its Sorento connection has "Send line notes" set to On (it starts Off).
- One test PO in db3 with two lines, the first with a further description "Colour: white".

## Steps
1. [mac-only] In the Shared Service open AutoCount, the test company, Purchase orders, and press Run now.
2. [mac-only] In the CRM open that PO.
3. [mac-only] In AutoCount change the first line's further description to "Colour: black" and save. Change nothing else.
4. [mac-only] In the Shared Service press Run now on Purchase orders again, then reload the PO in the CRM.

## Expected
1. The run finishes with no error.
2. The first line shows the note "Colour: white". The second line shows no note.
3. AutoCount saves the PO.
4. The first line now shows "Colour: black". Quantities and prices are unchanged.
