## URL
crew test copy

## Setup
1. [mac-only] Install the built package in a host page that forwards `/delivered-leads` with a `leads` key, or open the consumer's Lead forms page once it mounts the screen.
2. [mac-only] In the test copy's database have one company with a Facebook and a Google Ads source, one receiver in use, and leads whose delivery is `SUCCESS`, `FAILED` and none.

## Steps
1. Open the Delivered leads list.
2. Open Filters, choose Channel, tick Google Ads, apply.
3. Clear it, choose Delivery, tick Failed, apply.
4. Clear it, choose Received, pick today for both days, apply.
5. Clear it and press the Received column title, then Asc.
6. Type an email in the search box, look at the page's address, clear the box. Press the Last sent column title, then Desc. Do the same with Reason, then reload the page, then leave it and open it again.
7. Right-click the failed lead (long-press on a phone), or press its "...", and press Send again.
8. Open the menu of the same lead again at once.
9. Look at the lead without a delivery.
10. Sign in as a person who may only view, and open the list.
11. Repeat steps 1, 3 and 7 at phone width.

## Expected
- Step 1: every lead of this company only, newest first, each with channel, source, form, name, email, phone, delivery and last sent.
- Step 2: the choices are Facebook, Google Ads and Google Forms; only Google Ads leads show.
- Step 3: only leads that say Failed.
- Step 4: only leads received today.
- Step 5: oldest first, also on page 2.
- Step 6: only that lead shows, and the address changes by nothing a person can read as the email. The list follows that column, leads with nothing in it come last, and the order is kept after the reload and on the new visit.
- Step 7: "Lead sent again.", and the lead says Sending or Delivered.
- Step 8: there is no Send again while it says Sending, and until a minute after it says Delivered.
- Step 9: it says Not sent, and it has no Send again.
- Step 10: the same list, and no row has a menu.
- Step 11: the same, with no sideways page scroll, and every button is easy to hit with a thumb.
