# Med Tracker: Design Notes, Missed Asks, and Access Needed

## The Architecture I Picked, And Why

Home Assistant (HA) is great at notifications, buttons, voice, and dashboards. It is poor at holding
structured records that change shape, like "add a 10-day antibiotic with two doses a day." Doing that
purely with HA helpers would mean editing YAML every time you add or remove a medication, which breaks
your quick-add requirement.

So the draft splits the job:

- The Med Tracker app (Python, one SQLite file) owns the data, the stock math, the grouping, the spacing
  rules, and the decision of when to remind.
- Home Assistant delivers. It shows the app in a dashboard, exposes sensors, gives you one-tap scripts
  for "Took Morning Meds," and sends the phone and iPad notifications (with Taken and Snooze buttons).
- Google Sheets: dropped, by your decision.

## How Each Of Your Six Asks Maps To The Draft

1. List of meds: name, common name, strength, form, purpose, notes, one or more dose times each, weekday pickers.
2. Pills remaining: a ledger. Refill adds, each logged dose subtracts, Count corrects. One tap for +30 or +90.
3. Run-out date: simulates every future dose against stock, so weekday-only meds and 2-pill doses are exact.
   Warns at 7 days by default (adjustable per med), with an urgent state at 2 days.
4. Groups: "Took all Morning Meds" logs everything in the group at once, from the app or from HA.
5. Relative timing: "at least N hours after these meds." Based on when you actually took them, so a late
   morning slides the fiber reminder later. Held items show "Waiting on..." or "OK at 12:05 PM."
6. Temporary meds: Quick Add with days or pill count. Finishes itself, moves to Finished Courses, no refill nags.

## Asks You Did Not Make But Probably Want

Each line says what the draft does today.

1. Reminder behavior. Draft: reminder at due time, two repeats 30 minutes apart, then it stops. Delivered to iPhone
   and iPad, Telegram (private chat), or both, with on/off switches in HA. Telegram can be set to start at the second
   reminder, so it works as the "you really forgot" escalation. Meds are never sent to the shared Announcements channel.
   Every alert has buttons: Taken now, Took it at <due time> (shown once you are 10+ minutes late, and it backdates the
   log so spacing rules stay correct), Snooze 15 min, and Skip.
2. Lock screen privacy. Draft: notifications say "Time for your Morning Meds," not drug names (switchable to full).
3. Late or missed doses. Draft: Skip button, and early or late takes are timestamped. Fiber spacing follows the real
   time. Needs a decision: what should happen if you never take the anchor meds that day?
4. Refill lead time. Mail order or specialty pharmacies need more warning than a corner pharmacy. Draft: one
   threshold per med. Possible add: "refill requested" status, refills left on the prescription, prescription
   expiry so you know when a doctor visit is needed.
5. Pill count drift. Real life never matches the math exactly. Draft: Count button resets to the true number.
6. Non-daily schedules: every other day, every 3 weeks, monthly. Draft: weekday selection only.
7. As-needed meds. Draft: supported, forecast uses the last 30 days of actual use.
8. Dose changes over time (the doctor goes from 10 mg to 20 mg). Draft: edit in place. Possible add: dose history.
9. More rule types: take with food, take before a meal, never within N hours of something (calcium and thyroid
   meds are the classic). Draft: only "at least N hours after."
10. Travel. Times follow one time zone. Possible add: a travel mode that shifts the schedule.
11. Reports for appointments: adherence history and a med list you can hand a doctor. Draft: 14 day history and
    a CSV export of the med list.
12. Physical and voice triggers. Since you like Zigbee: a button by the coffee maker can run
    script.took_morning_meds. Same script works from Assist.
13. Sharing: a spouse or caregiver view, or pets' meds. Draft: single user.
14. Safety framing. The app only enforces rules you enter. Worth confirming spacing rules with your pharmacist,
    and it does not check interactions.

## Decisions (Made Nov 1, 2026)

- Runs as a Home Assistant app (add-on) on the Pi 4, so it does not depend on the Mac Mini being on.
- Remote access through Nabu Casa. The app uses Home Assistant ingress, so Nabu Casa supplies https and the
  Home Assistant login protects it. No separate password, API key, or webhook secret.
- Lock screen text is generic ("Time for your Morning Meds").

## Access

The Home Assistant MCP connection (ha-mcp app) is working. It is used to create helpers and scripts and to read
logs after install. The app itself talks to Home Assistant through the Supervisor proxy to send alerts, listen for
button taps, and publish its three sensors.

## Open Question

What should happen if you never take the anchor meds that day? Today the held item (fiber) stays held.

## Telegram Notes

Update (Nov 20, 2026, version 0.1.2): send_message now uses chat_id (not target), and each inline button is a (label, callback) pair. Still needs a live test.

The app calls `telegram_bot.send_message` with your private chat id (an app option) and inline buttons, and listens for the
`telegram_callback` event. The button format and the step that removes buttons after a tap still need a live test.

## Not In This Draft

A service worker for offline use, an app icon, multi-user, dose history, interaction checking, and any
testing against a live Home Assistant. The logic and the Home Assistant bridge have automated tests (26 passing, fake clock
and a fake Home Assistant websocket). The Docker image build and the real Telegram and iPhone buttons are untested until install.

## Known Platform Issue: Home Assistant Mac App Crashes On Time Entry (Found Nov 2, 2026, Fix In 0.1.2, Needs Test)

The Home Assistant Mac app (Mac Catalyst) crashed with an unsupported-picker exception (UIPickerView in a popover) while
setting a dose time. Version 0.1.1 replaced the native time fields with plain text boxes, but the Mac app still crashes when a
time is set by hand. The same page works in Safari. Cause not confirmed: possibilities are a cached copy of the old page or
a dropdown menu being the real trigger. Until fixed, use Safari, the phone, or the iPad to edit medications.

Update (Nov 20, 2026): the form still had native dropdown menus (Group, Type, Times per day, spacing rule), and a native
dropdown is what opens a UIPickerView popover in the Mac app, so those were the likely real trigger. Version 0.1.2 replaces
every dropdown with a custom menu (button plus list, no native picker). Needs a test inside the Mac app.
