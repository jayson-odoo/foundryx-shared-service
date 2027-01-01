# Hand test - further description on PO lines (PO-FURTHER-DESC)

## URL
crew test copy

## Setup
- Shared Service test copy, signed in as a user who may manage integrations.
- One Sorento connection under Settings > Integrations that has never had "Send line notes" saved. In the cloud its address may be any https address; it is not contacted.
- For the [mac-only] steps: a purchase order task on the AutoCount test book (db3), a CRM test copy as the target of that Sorento connection, and one test PO in db3 with two lines, the first with a further description "Colour: white".

## Steps
1. Open Settings, then Integrations, and open the Sorento connection.
2. Press Edit, set "Send line notes" to On and save.
3. Reload the page.
4. Press Edit, set "Send line notes" to Off, save and reload.
5. Repeat steps 1 to 4 on a phone width (375).
6. [mac-only] Set "Send line notes" to On and save. Open AutoCount, the test company, Purchase orders, and press Run now.
7. [mac-only] In the CRM open that PO.
8. [mac-only] In AutoCount change the first line's further description to "Colour: black" and save. Change nothing else.
9. [mac-only] In the Shared Service press Run now on Purchase orders again, then reload the PO in the CRM.
10. [mac-only] Set "Send line notes" to Off and save. Change the note to "Colour: green" in AutoCount, press Run now, then reload the PO in the CRM.

## Expected
1. "Send line notes" shows Off. The other fields are as before.
2. The connection saves with no error. The choices are Off and On only.
3. "Send line notes" shows On.
4. "Send line notes" shows Off.
5. The same, with nothing cut off and no sideways scroll.
6. The run finishes with no error.
7. The first line shows the note "Colour: white". The second line shows no note.
8. AutoCount saves the PO.
9. The first line now shows "Colour: black". Quantities and prices are unchanged.
10. The first line still shows "Colour: black": the CRM keeps the note it has. No deploy or restart was needed.
