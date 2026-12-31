# SHARED-SERVICE-FOLLOW-UP: acceptance criteria

- AC-1 (F15) Every list downloaded in the browser writes text that starts with `=`, `+`, `-`, `@`, tab or return with an apostrophe in front; a plain negative number stays a number; no other file builds CSV.
- AC-2 (F172) With a CRM version that cannot be read, no customer that carries terms or a limit is posted or marked sent; the next run sends them. A CRM that answers an older version still gets them without the field.
- AC-2b (F1326) No record type behind a CRM version is marked sent by a run or an approval while the CRM does not answer or is too old. A new type is covered without a second list.
- AC-3 (F50) After housekeeping no link that is shown again is stored in plain text; every old link still opens and is still shown; the row's last change does not move; without the key nothing is touched.
- AC-4 (F348) The backend and the frontend get the visitor's address from Cloudflare only over a connection from Cloudflare, else the connection's own address. Sign-in passes it on. A header a visitor writes is never believed.
- AC-5 (F246) A refused image download stops the deploy before anything starts, with the reason; DEPLOY.md lists the steps to make the images private.
- AC-6 (F61, F305) At 375 px the Documents list shows each name and the Assigned Users list does not scroll sideways; at 1280 px both look as before.
- AC-7 (F267) The tenant page menu has every action the list has for that tenant, under the same permissions.
- AC-8 (F74) An embedded page sends no request for saved settings.
- AC-9 (F309) Sort, filters, search and page of a list that owns its page are in the address and survive a reload, in both looks. A list inside a record's tab does not touch the address.
- AC-10 (F331) A refused timed action shows its sentence without a status number.
- AC-11 (BD5, L23) Export on Shared links and Document types starts a job and opens My downloads, which hands over the file. The request writes no file; the queries per batch do not grow with the rows; a list over 50,000 rows is refused with the reason; a job that dies shows as failed.
