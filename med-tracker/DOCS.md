# Med Tracker

Open it from **Meds** in the Home Assistant sidebar. It runs behind your Home Assistant login, so it
has no separate password, and it works through Nabu Casa on phone and iPad.

## Settings

Each setting also has a description on the app's Configuration tab.

- **timezone**: schedule times follow this zone (for example `America/New_York`).
- **notify_detail**: `generic` shows "Time for your Morning Meds" on the lock screen. `full` shows drug names.
- **nag_minutes** and **nag_max**: reminder repeats (default every 30 minutes, two repeats).
- **low_stock_hour**: hour of day (0 to 23) for the daily "running low" nudge.
- **notify_services**: the `notify.mobile_app_*` services for each phone or tablet that should get reminders.
  Find the names in Developer Tools, Actions, by searching "notify.mobile_app".
- **telegram_chat_id** (optional): numeric ID of your private chat with your Telegram bot. Needs the Home
  Assistant Telegram bot integration. Leave blank to skip Telegram.

## Logging A Dose

On the Today screen, each medication or group has three ways to log a dose:

- **Taken** (or **Took all ...**): logs it as taken right now.
- **Taken at [scheduled time]**: logs it at the time it was scheduled. Shown once that time has arrived.
- **Taken at...**: opens a dialog to pick the time you actually took it (today only, not in the future).
  The time matters because spacing rules count from when you took the anchor meds.

## Names

Each medication has a **Drug Name** (as it appears on the bottle) and an optional **Nickname**. When a
nickname is set, the Meds list shows it in bold with the drug name, strength, and form underneath.

## Creams And Other Meds You Don't Count

In **Edit Medication**, set **Track Remaining Medication?** to **No** for anything without a countable dose.
Reminders and logging work the same, but there is no amount on hand, run-out date, or refill alert. If you
switch it back to **Yes**, tap **Count** to enter what you have.

## Pill Photos

Each medication can have one photo, so you can see which pill is which. Tap **Add photo** when adding or
editing a medication, then zoom and drag until the pill fills the square. A small picture shows next to the
medication on the **Today** and **Meds** screens. Tap it for a larger view with the date it was added.

Tip: one pill, imprint side up, on a plain background that contrasts with it.

A refill can come from a different maker and look different. When you record a refill for a medication with
a photo, the app asks whether the new pills still match. If they do not, check with your pharmacist before
taking them. The photo is a memory aid and does not identify a pill.

Photos are cropped and shrunk on your device before they are saved, which also removes location details. They
are stored with the rest of your data and included in backups.

## Backup And Restore

At the bottom of the **Meds** screen, **Download Backup** saves everything (medications, groups, spacing
rules, pill counts, and history) as one `.db` file. **Restore From Backup** replaces all current data with
a backup file. Before it does, the current data is copied to `meds.db.before-restore` inside the app's
storage as a safety net. Use this to move to a new install, or to keep your own copy. Home Assistant backups
also include the data, but they restore only into the same app.

Tip: use a desktop web browser for downloading and uploading backups. Some phone apps handle file
downloads poorly.

## Your data

One SQLite file in the add-on's private storage. Home Assistant backups include it (the add-on is
stopped for a moment while the backup runs, so the file is always consistent).
