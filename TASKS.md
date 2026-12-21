# Tasks

## Medication Tracker (Open Items)
- [x] Decisions made: Home Assistant app, Nabu Casa for remote access, generic lock screen text
- [x] Home Assistant helpers and scripts created (3 switches, 2 scripts)
- [x] Add-on installed and running (version 0.1.1), Telegram chat id set, button listener connected
- [x] Version 0.1.2 installed in Home Assistant Nov 20, 2026 (copied over the Samba addons share, app started cleanly)
- [ ] Live test of 0.1.2: reminder to iPhone, iPad, and Telegram (new Telegram buttons), and adding a medication in the Mac app (crash check)
- [ ] Re-enter the first medication (the one being added when the Mac app crashed was not saved)
- [ ] Test reminder to iPhone, iPad, and Telegram (needs your OK before I send it)
- [ ] Renew Nabu Casa (subscription runs through Dec 13, 2026)
- [ ] Give me your real med list when you are ready (names, doses, times, groups, spacing rules)
- [ ] Decide: what should happen if you never take the anchor meds that day? (DESIGN.md, item 3)

- [x] Confirmation message in Telegram after tapping a button (0.1.4, staged; install pending). Posts a reply under the reminder, e.g. "Morning Meds marked as taken at 8:12 AM: 8 medications." No drug names unless alerts are set to full detail.

- [x] Version 0.1.5 built (Dec 20, 2026), install pending: "Taken at [scheduled time]" and "Taken at..." buttons on Today, Meds list shows Nickname in bold with Drug Name, strength, and form under it, fields renamed (Drug Name, Nickname), descriptions on every Configuration field (translations/en.yaml), Home Assistant blue color scheme. 35 tests pass. Previous files backed up in backups/0.1.4.
- [ ] Install 0.1.5: copy med-tracker (including the new translations folder) to the Samba addons share, Check for updates, update, confirm in the log
- [x] GitHub prep (Dec 20): notify service defaults emptied, repository.yaml, root README.md, root .gitignore (keeps TASKS.md, backups, DESIGN.md out of the repo)
- [ ] Publish to GitHub (account DuskDargent, repo ha-med-tracker): set git author to the GitHub noreply email, choose a license, add screenshots, publish as public, then test adding the repo URL in Home Assistant

## Medication Tracker: Bugs To Fix
- [ ] Telegram sends failing (inline keyboard button error, and the "target parameter is being removed" warning). Code fixed in 0.1.2 (chat_id, label and callback pairs). Needs a live test after install.
- [ ] Home Assistant Mac app crashes when setting a dose time by hand (scheduling section of the medication form). Works fine in the regular Safari web UI, so it only happens inside the Mac app.
  - Crash log from Nov 2 shows an unsupported picker (UIPickerView) opening inside a popover.
  - The 0.1.1 change to plain text time boxes did not fix it in the Mac app. Cause not confirmed yet.
  - Things to check when we pick this up: whether the Mac app was still showing a cached copy of the old page, and whether a dropdown menu (such as Group) is the real trigger.
  - Likely cause found: the form still had native dropdown menus (Group, Type, and so on), and on the Mac app those open the unsupported picker. 0.1.2 replaces every dropdown with a custom menu. Needs a test in the Mac app after install.
  - Workaround for now: add and edit medications in Safari, on the phone, or on the iPad.

## Medication Tracker: Upgrade Ideas (Not Started)
- [x] Dropdown for the time a medication is taken (0.1.2: 15 minute steps, plus "Other time..." for odd times; also used for the group default time)
- [x] Edit the medications inside a group: opening "Morning Meds" shows every medication with checkboxes for which ones are included (0.1.3, installed Nov 21)
- [x] Dropdown for "Form" (tablet, capsule, injection, and so on) (0.1.2)
- [ ] Easy setup for "I took my meds" actions: buttons, blueprints, or similar, so creating one for a group does not take manual work
