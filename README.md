# Med Tracker for Home Assistant

A Home Assistant app for keeping track of your medications: what you take, when you take it,
how many pills are left, and when you will run out. It can send reminders through any HA Companion
App (like on your phone or tablet) or optionally through Telegram if you have that integration setup.

As someone with ADHD, I had a really hard time not only tracking if and when I took my daily
medication, but how many pills I had left before I needed a refill. This is my attempt
to build something that fills all of those needs.

All data stays on your own Home Assistant. There is no cloud service, no account, and no API key.

> **Important:** Med Tracker is a personal organizing tool, not a medical device. It does not check for
> drug interactions and only enforces the spacing rules you enter yourself. Confirm schedules and spacing
> with your doctor or pharmacist. I'm not a doctor. I'm not even a programmer and fully admit that this is
100% cuckcoded using Claude. But it was helpful to me, and if it can be helpful for you, enjoy.

## What It Does

- **Medication list:** drug name, nickname, strength, form, what it is for, notes, one or more dose times
  per medication, and weekday pickers for meds you do not take every day.
- **Pill photos:** an optional small photo next to each medication, with a reminder to check it when a refill
  looks different.
- **Pills on hand:** a running count. Logging a dose subtracts, a refill adds, and Count corrects any drift.
- **Untracked meds:** set **Track Remaining Medication?** to **No** (for creams and the like) to skip counts,
  run-out dates, and refill alerts.
- **Run-out forecast:** walks through every future scheduled dose against your stock, so weekday-only
  meds and multi-pill doses are exact. Warns 7 days ahead by default (adjustable per medication) and
  turns urgent at 2 days.
- **Groups:** bundle meds into groups like "Morning Meds" and log the whole group with one button.
- **Spacing rules:** "Fiber at least 4 hours after Lisinopril." The earliest time is figured from when you
  actually took the first med, so a late morning moves the second reminder later.
- **Temporary meds:** Quick Add takes a name plus a number of days or pills. The course reminds you until
  it ends, then moves itself to Finished Courses, with no refill nags.
- **Flexible logging:** on the Today screen, tap **Taken**, **Taken at [scheduled time]**, or **Taken at...**
  to pick the time you actually took it.
- **Reminders:** a notification at the scheduled time, then repeats until you respond. Buttons on the
  notification let you mark it taken, snooze, or skip, without opening the app.
- **Backup and restore:** download your whole list, pill counts, and history as one file, and restore it on
  a new install or after a mistake.
- **Home Assistant sensors:** `sensor.meds_due_now`, `sensor.meds_lowest_days_left`, and
  `sensor.meds_low_stock`, for dashboards and automations.
- **Privacy-minded alerts:** by default, lock screen text is generic ("Time for your Morning Meds") and
  never shows drug names.

## Requirements

- Home Assistant OS or Home Assistant Supervised (anything that supports apps/add-ons).
- The Home Assistant Companion app on any phone or tablet that should get reminders.
- Optional: the Home Assistant Telegram bot integration, if you want Telegram reminders too.

## Installation

1. In Home Assistant, go to **Settings, Add-ons, Add-on Store**.
2. Open the three-dot menu (top right), choose **Repositories**, and add this URL:
   `https://github.com/DuskDargent/ha-med-tracker`
3. Find **Med Tracker** in the store, open it, and click **Install**. The first install builds the app on
   your Home Assistant, so it can take a few minutes.
4. Open the **Configuration** tab and fill in the settings (see below), then click **Save**.
5. Click **Start**, and turn on **Show in sidebar**.

## Configuration

Every option has a description on the Configuration tab. In short:

| Option | What It Does |
| --- | --- |
| Time zone | Your local time zone, for example `America/New_York`. Reminders use it. |
| Lock screen detail | `generic` hides drug names on the lock screen. `full` shows them. |
| Minutes between repeat reminders | How long to wait before repeating an unanswered reminder. |
| Number of repeat reminders | How many repeats to send after the first reminder. |
| Daily low-stock check hour | The hour of day for the "running low" refill nudge. |
| Phone and tablet notify services | The `notify.mobile_app_*` service for each device that should get reminders. |
| Telegram chat ID (optional) | Your private chat with your Telegram bot. Leave blank to skip Telegram. |

**Finding your notify service names:** in Home Assistant, open **Developer Tools, Actions**, and search for
`notify.mobile_app`. Each phone or tablet with the Companion app shows up as its own entry. Enter them in the
Configuration tab as, for example, `notify.mobile_app_my_phone`.

## Using It

- **Today:** what is due, with one-tap logging for each medication or group.
- **Meds:** your full list with pills on hand and run-out dates. Tap **+** to add a medication, a temporary
  medication, or a group.
- **History:** the last 14 days, with Undo.

## Your Data

Everything lives in one SQLite file in the app's private storage. Home Assistant backups include it.

## Status

Med Tracker is early software (version 0.1.x), built for one household and shared in case it helps others.
Expect rough edges. Telegram buttons in particular are newer and still being tested in real use.

Not built yet: non-daily schedules (every other day, monthly), "before a meal" style rules, travel mode,
a caregiver view, and drug interaction checking.

## Development

```
pip install pytest httpx fastapi uvicorn websockets
python3 -m pytest tests
```

The tests use a fake clock and a fake Home Assistant connection. To click around with made-up data:

```
MED_DB=data/demo.db python seed_demo.py
MED_DB=data/demo.db uvicorn app.main:app --port 8099
```

Both commands run from inside the `med-tracker` folder. A standalone Docker setup for people not using
Home Assistant OS is in `med-tracker/standalone`.

## License

MIT. See LICENSE.