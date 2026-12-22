# PracticeOps Office Agent

PracticeOps runs in the cloud and can't reach the UniFi console on the office network. This App does the
office side:

- **UniFi users and cards.** Requests made on an employee's PracticeOps profile (create the UniFi user,
  enroll a card, remove a card, deactivate) start within a couple of seconds. Once a day it also checks
  that everyone removed from PracticeOps is deactivated in UniFi, and sends PracticeOps the names of
  active UniFi users so badges made in UniFi are linked to the right employee for the time clock.
- **IT / Network dashboard.** It reads the console every 5 minutes, and the live throughput every
  minute.
- **Badges.** Every 5 minutes it sends PracticeOps each UniFi user's card numbers (never the card's
  secret token), so the Employees list shows who has a badge.
- **Home Assistant page.** Every 5 minutes it sends PracticeOps Home Assistant's version and the state
  of its devices and sensors, shown read-only. People and places (person, device tracker, zone) are
  never sent.
- **Camera pictures.** Every 30 seconds in office hours, the latest picture of each camera in Home
  Assistant (Ring and others), and a picture whenever a camera's motion, doorbell or sound sensor goes
  off. Pictures taken while the office is closed wait on the Pi (up to 300) and go when it opens.
  PracticeOps keeps event pictures for 30 days, and only people who can see its Home Assistant page
  can see them.
- **Vaccine fridge and freezer temperatures.** Every 5 minutes it sends PracticeOps 5-minute averages of
  each Home Assistant temperature sensor with "fridge" or "freezer" in its name. Overnight and weekend
  readings go in one batch when the office opens. This only feeds the PracticeOps display and VFC log:
  the alarms run in Home Assistant itself, around the clock, whether or not this App is running.
- **Missed temperature readings (off by default).** If you enter the temperature monitor's address under
  **Temperature monitor SD card address** (Configuration tab), 5-minute stretches that Home Assistant has no
  reading for are read from the monitor's SD card and sent to PracticeOps later, in office hours. It must be
  an address on the office network (a private IP address or a `.local` name) with nothing after it. Only gaps
  noticed while the option is on are filled, up to 7 days back. Readings already sent are never changed, and
  filled readings never raise an alarm or an excursion. Leave it empty and nothing changes. If Home
  Assistant itself was off, its history can show the last value for that time instead of a gap; that is not
  corrected.
- **Fridge and freezer displays.** Every minute, day and night, it reads the red temperature displays on
  the two units from the vaccine camera's full picture and sets three entities in Home Assistant:
  `sensor.practiceops_fridge_display`, `sensor.practiceops_freezer_display` and
  `binary_sensor.practiceops_display_check` (on when a display and its probe disagree by more than 3 °C
  for 15 minutes). A display that can't be read cleanly shows as unavailable. This stays in the office
  and is a cross-check only: the probes remain the record. If the camera is moved, set the display
  positions in the Configuration tab (or ask for them to be measured again).

Door taps never go through this App. The readers and the console decide those on their own, so doors
keep working if the Pi, PracticeOps or the internet is down.

It works in office hours only (Mon–Fri 7:45–5:15, Sat 7:45–12:15) so PracticeOps can sleep at night.
Requests made at other times wait for the next morning. If you want PracticeOps to show fridge and freezer
temperatures overnight and at weekends too, turn on **Send temperatures around the clock** in the
Configuration tab: only the temperatures and the agent's check-in then run at all hours, and PracticeOps
expects a reading every 30 minutes day and night (otherwise only while the office is open). In PracticeOps, turn on **Watching** for
each fridge and freezer (Vaccines → Temperatures) after its first readings arrive.

## Setup

1. In PracticeOps, open **Admin → Network** and click **Create token**. Copy it.
2. Here, open the **Configuration** tab and paste:
   - **PracticeOps token**: the token you just copied.
   - **UniFi Access API key** and **UniFi Network API key**: the two keys you created in UniFi. The
     Access key needs permission to edit users and credentials (cards), to view devices and access
     policies, and to view system logs (that's how badge taps reach PracticeOps timekeeping).
3. Click **Save**, then go to the **Info** tab and click **Start**. Turn on **Start on boot** and
   **Watchdog**.
4. The **Log** tab should say `started`. Within a minute, PracticeOps → Admin → Network shows
   **Connected**.

## Privacy

Before anything leaves the office, Wi-Fi passwords and keys are removed and device hardware (MAC)
addresses are replaced with codes. A card's secret token never leaves the office, only its printed
ID. The keys stay on the Pi. They are included in Home Assistant backups, which are encrypted.
