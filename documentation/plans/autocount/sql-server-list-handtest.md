# Hand test: AutoCount servers inside our network

## URL
crew test copy

## Setup
1. Sign in as a platform operator (workspace `platform`).
2. A company workspace with AutoCount installed and one SQL Database connection used by a company, saved with the host `10.20.30.40`, port `1433`.
3. The admin login of that company workspace.

## Steps
1. As the operator open Settings, Integrations and open "AutoCount servers inside our network".
2. Open the "Not on the list" tab.
3. Press Edit, set "Refuse servers that are not on the list" to On, press Save.
4. Press Cancel. In the "Not on the list" tab press Allow on the row of `10.20.30.40:1433`.
5. Open the Configuration tab.
6. Press Edit, set the switch to On, press Save.
7. As the company admin open Settings, Integrations, open the SQL Database connection, change the host to `10.20.30.41`, press Save.
8. As the company admin look for "AutoCount servers inside our network" in the list and in Connect integration.
9. As the operator open the History tab.
10. As the operator open the "..." menu and choose Disconnect.
11. Press Edit, set the switch to Off, press Save. Repeat step 7.
12. Repeat steps 1, 2 and 5 at phone width.

## Expected
- Step 1: the switch reads Off.
- Step 2: one row: `10.20.30.40:1433`, the company, the connection name, In use Yes, and an Allow button.
- Step 3: not saved. The message names the connection.
- Step 4: the row goes away.
- Step 5: `10.20.30.40:1433` is on the list, under `host.docker.internal`.
- Step 6: saved, the switch reads On.
- Step 7 (first time): refused with "The database host points at a private or internal address."
- Step 8: not in the list, not offered.
- Step 9: rows with your name and "Changed ...", no server in them.
- Step 10: refused, the switch must be off first.
- Step 11: the switch is off at once and the company admin can save `10.20.30.41`.
- Steps 2 and 12: the whole server text stays in view beside Allow, also when the list is scrolled sideways. A long one takes a second line.
- Step 12: the company is a small line under the server, and scrolling inside the table shows Connection and In use between the server and Allow. Nothing is cut off and the page does not scroll sideways.
