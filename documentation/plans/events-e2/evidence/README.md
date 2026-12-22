# EVENTS-E2-SS - browser evidence

Run on 4 Dec 2026 against a local stack in the lane's container:
- backend on :8001 on a fresh Postgres 16 bootstrapped with `scripts.bootstrap_db` (migration chain up to `0004_hc_events`), Redis, demo login;
- frontend production build on :3001;
- a local fake CRM on 127.0.0.1:8099 answering R1 / R2 with invented data.

The hub receiver URL is a `.test` address, so hub deliveries show "Receiver could not be reached" by design. Clicks were driven headless by the container's preinstalled Playwright from a scratch script (agent-browser is not installed here); nothing was added to the repo.

| Step | 1280px | 375px | Result |
|---|---|---|---|
| Hub details show **Send events** and **Send winners** (read view) | `1280-01-details.png` | `375-01-details.png` | PASS |
| Edit: switch both on, Save ("Hub saved.") | `1280-02-edit-switches-on.png` | - | PASS (history records both) |
| Winners tab lists the hub's winners (order, event, product, price, result, sent to CRM); no name or phone anywhere on the page | `1280-03-winners-tab.png` | `375-03-winners-tab.png` | PASS (page text checked for the invented name and phone: absent) |
| Select two winners, Actions > Send now: real backend to the fake CRM, toast "2 sent to the CRM.", rows turn **Sent** | `1280-04-two-selected.png`, `1280-05-after-send-now.png` | - | PASS |
| A signed CRM signal with Send events on: 200 `queued: 2`; the event change shows on Deliveries ("Event change", EV-0001) | `1280-06-deliveries-event-change.png` | `375-06-deliveries-event-change.png` | PASS |

API checks in the same run (scratch script, signed with the local secret):
- Signal with Send events off: 503 `relay_switched_off`.
- Signed standing read: 200 with aggregates only.
- Hub-key wins push: 6 accepted.
