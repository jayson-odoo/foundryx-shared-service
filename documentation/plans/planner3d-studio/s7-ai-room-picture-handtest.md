# Hand test: AI room picture (draft, before code)

## URL
crew test copy

## Setup
- A signed-in CRM salesperson, one retail lead, one design with a basin cabinet, a mirror, a toilet and a shower tray.
- A dev-only Gemini connection in Settings > Integrations. Renders per design 3, Renders per day 20.
- At most one paid picture in this test unless crew says otherwise.

## Steps
1. Open the design from the lead while the switch is off.
2. In 3D Planner settings, choose the Gemini connection and switch on "Room pictures in the designer".
3. Open the design again.
4. Choose the style "Daylight".
5. Press "Make picture".
6. Tap the finished picture.
7. Close it and reload the page.
8. Open 3D Planner settings.
9. Set Renders per design to 1.
10. Open the design again.

## Expected
1. No "Room picture" panel.
2. Both are saved; the page says "Room pictures in the designer is on."
3. The panel shows "No picture yet" and one main button.
4. The dropdown shows "Daylight".
5. "Making your picture...", then the picture beside the 3D view. The 4 products look exactly as in the 3D view.
6. The picture opens large, with Download.
7. The picture is still there, with one line: date and time, Daylight, the salesperson's name.
8. "Pictures this month" shows 1 picture and its cost, about US$ 0.06.
9. Saved.
10. "This design has reached its 1 picture." The button is off.
