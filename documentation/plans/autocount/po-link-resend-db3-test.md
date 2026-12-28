# db3 test plan: a purchase order link sent again after a time-out

Status: not run. Crew runs it on db3 and reports. Not run on any other book.

This file is public. Report counts and yes or no only: no host, key, document number or name.

## Question

When a link save times out, the Shared Service reads the purchase order at once. If it reads unchanged, the
same PUT is sent again within seconds (`timeout_readback.send_settled`, owner ruling 18 Dec). If the first
save was only slow and lands late, does AutoCount add the link row twice?

Nothing in the code changes with this test. The owner decides on `AUTOCOUNT_WRITE_TIMEOUT_RETRIES` from the
answer.

## Rules

- db3 only. Check the book in the address before every write.
- Made-up documents only, made for this test. Never a document somebody else made.
- Reads and writes go one at a time, except the two PUTs of part 1.
- Send with a plain HTTP client. The Shared Service is not used, because its own retry would hide the answer.

## Part 1: the link sent twice

Run it twice: **A** links the whole row, **B** links a part of the row. The bodies differ, so the answers can.

### Prepare

1. Create one sales order with one row: item `ITEM-TEST-1`, quantity 10. Use a test item that db3 has.
2. Create one purchase order with the same item and unit, quantity 10. Add about 200 plain rows of the same
   test item, quantity 1 each. They only make the save slow.
3. Read both by number. Keep the purchase order as `before.json`. Note the number of rows, the key of the
   10-piece row, and the sales order's row key.
4. Build ONE link body and keep it as `link.json`. Do not write it by hand: call `payloads.build_link_doc` on
   `before.json` with `"_dbLegacy": true` added to it (without it the function refuses rows that were read
   without their notes; the mark is never sent). A hand-written row is no good: AutoCount can answer 200 to a row
   with too few fields and drop it. Send it to the
   path that function returns. Check that the body holds:
   - the header as the Shared Service sends it
   - **A**: the full 10-piece row marked `FullTransferOption` `"D"`, plus one full new row with `DtlKey` 0,
     quantity 10 and `FromDocType` `SO`, `FromDocNo`, `FromDocDtlKey` of the sales order row
   - **B**: the 10-piece row with quantity 6, plus one new row with `DtlKey` 0, quantity 4 and the same three fields
   - the plain rows are not listed, as the Shared Service does not list them

### Force the slow first save

5. Send `link.json` with a client time limit much shorter than the save takes, so the client gives up while
   AutoCount is still saving. Start with 1 second. Write down the time.
6. Read the purchase order at once.
   - Unchanged: go on to step 7. This is the case we ask about.
   - Already linked: the save was too fast, or the read waited for it. The try does not count. Start again
     with new documents and more plain rows, or a shorter limit.
7. Send the same `link.json` again at once, with a 90 second limit. Write down the status and the answer.
8. Wait 7 minutes, so that both saves are over.

If ten tries never give "unchanged" in step 6, stop and report that. Do not lock the database or slow the
server to force it.

Also check that the first save did land. In a third run, do steps 1 to 6 and **do not** send again. After
7 minutes the link must be there. If it is not, AutoCount drops a save when the client leaves, and no late
save is possible this way.

### Look at after

| Check | One link (good) | Added twice (bad) |
|---|---|---|
| Rows on the purchase order tied to the sales order row (`FromSODtlKey` = its row key) | 1 | 2 |
| **A**: total quantity of the test item, without the plain rows | 10 | 20 |
| **B**: the same total | 10 (6 + 4) | 14 (6 + 4 + 4) |
| Number of rows compared with `before.json` | A: same, B: one more | A: one more, B: two more |
| Quantity of the sales order row taken by purchase orders | A: 10, B: 4 | A: 20, B: 8 |
| Plain rows | all there, unchanged | all there, unchanged |

Read the purchase order by number. Then open it in AutoCount itself and check that the screen shows the same.

### Expected answer

Not known. That is why it is tested. What we think will happen:

- **A**: the second PUT names a row that the first one deleted, so AutoCount should refuse it. One link.
- **B**: the 10-piece row still exists, so nothing in the body stops a second new row. Two links are possible.
  If they appear, the sales order row (10) is not over-taken by 4 + 4, so AutoCount may not object.

### What the answer means

- One link in A and B: the re-send is safe for this case. Nothing to do.
- Two links in A or B: report it to the owner before the next deploy. The owner chooses, for example
  `AUTOCOUNT_WRITE_TIMEOUT_RETRIES=0`.

## Part 2: does AutoCount give back remark1

This decides whether a later small change may recognise our own document by its remark. A read-only check on
the test book found the field on sales orders but always empty, and found no quotations.

Do this once for a **quotation** and once for a **sales order**:

1. Create a made-up document with `Remark1` = `SS-REMARK-TEST-1`.
2. Read it with the "by last modified" list for today.
3. Read it by number.
4. Compare both values with what was sent, letter by letter.

| Kind | List gives it unchanged | Read by number gives it unchanged |
|---|---|---|
| Quotation | | |
| Sales order | | |

Only four times "yes" allows that change, as its own pull request.

## Clean up

Cancel every document made for this test, purchase orders first. Read each one again to check it is cancelled.

## Report

- A: rows tied to the sales order row, total quantity, status of the second PUT
- B: the same three
- Third run: did the first save land without a second send (yes or no)
- Tries that did not count
- Part 2 table
