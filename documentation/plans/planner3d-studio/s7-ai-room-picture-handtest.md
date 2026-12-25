# Hand test: one AI room picture

Crew runs this on its own machine. The dev-only Gemini key never leaves it. The designer's own panel does not exist
yet, so a script presses the button through the real studio routes with a sample 3D view (`s7-handtest-view/`, neutral
sample models, no real product).

**Do not start step 6 before the key has credit.** Paid calls planned: 1, about US$ 0.06. Stop on a bad result. The
lane's limit is 5 in all without the owner's OK.

## URL
crew test copy

## Setup
- The branch checked out, `COPY_DATABASE_BASE`, `TEMPLATE_DB` and a throwaway `FERNET_KEY` set in the shell, as for
  every test copy. Start it with `scripts/test-copy.sh up picture`. It prints the slot number.
- A sign-in user: `up` seeds none. Seed `TEMPLATE_DB` first with `ENVIRONMENT=development SEED_DEMO_USERS=1`,
  `DATABASE_URL` of the template, any throwaway `JWT_SECRET`, `CREW_TEST_GUARD=1` and
  `python -m scripts.bootstrap_db`; it prints the password once.
- 3D Planner installed in the workspace.
- **Without the real key** (any placeholder key), do steps 1 to 3, 10 and 11 only: that is the whole pass for the
  screens. Steps 4 to 9 are crew's, on the machine that holds the dev-only key.
- In the same shell, with the slot number in place of `1`:

```bash
cd service_backend
picture() {
  env DATABASE_URL="$COPY_DATABASE_BASE/foundryx_service_t$SLOT" JWT_SECRET="$(openssl rand -hex 32)" \
    ENVIRONMENT=staging CREW_TEST_GUARD=1 EMAIL_DISPATCHER_ENABLED=false \
    .venv/bin/python -m scripts.planner3d_picture_handtest "$@"
}
SLOT=1
```

## Steps
1. Open Settings > Integrations. Add a Google Gemini connection with the dev-only key.
2. Open 3D Planner > Settings. Turn on "Designer for sales staff".
3. Choose the Gemini connection. Turn on "AI room pictures".
4. Free check, no payment: run `picture check-model`.
5. Stop here if step 4 did not name the model. Look at the credit on Google's billing page: the free check can pass on
   a key with no credit, so a 402 may first show in step 6.
6. One paid picture: run `picture one-picture --pay --out "$HOME/room-picture"`.
7. Open `3d-view.png`, `google-answer.png` and `picture.png` in `~/room-picture`, side by side.
8. Open 3D Planner > Settings again.
9. Open 3D Planner > Jobs.
10. Turn off "AI room pictures". Run `picture one-picture --pay` once more.
11. Remove the copy: `scripts/test-copy.sh down picture --drop-db` from the repository root.

## Expected
1. Saved, the key hidden. "Test connection" in its actions menu reads the same free list.
2. "Designer for sales staff is on." Four more rows appear below: Gemini connection, AI room
   pictures, AI pictures this month, AI picture cost this month (estimate), and one closable "New:" line above them.
3. "Gemini connection saved.", then "AI room pictures is on."
4. "gemini-nano-banana-3 is on the model list. Nothing was paid." If it is not on the list, the script names the
   picture models that are. Send those names to the lane: the model is one constant (`picture_service.MODEL`).
5. -
6. "Status: succeeded", a cost row of about US$ 0.05 to 0.06, "Products unchanged: yes". With no credit it says
   "HTTP 402" and makes no picture; Google is not paid, but the planned US$ 0.06 stays in the cost row,
   and the next try needs `--again`.
7. `google-answer.png` is what Google drew. `picture.png` is the same with the cabinet, mirror, toilet and shower tray
   put back exactly as in `3d-view.png`. This pair answers card question 2: do the products look cut out?
8. "AI pictures this month" shows 1, "AI picture cost this month (estimate)" shows its cost.
9. One row: Render, Succeeded, Gemini.
10. "Stopped: AI room pictures are off." No new cost. The settings page's gear menu > History has a row for each
    change of the switch and the connection, with who and when.
11. The copy is gone, and the connection with it.

The script refuses any database but the crew's test Postgres, a second paid call without `--again`, and a sixth paid
call at all. It never prints the key. Compare the cost row with the charge on Google's own billing page.

## Later, when the designer panel exists (studio fork)

Repeat with a signed-in salesperson: open a design from a lead, choose a style, press the button, see the picture
beside the 3D view, reload and find it again. While the switch is off there is no panel.
