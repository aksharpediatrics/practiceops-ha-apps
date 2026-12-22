# Changelog

## 2.10.0

- New option "Temperature monitor SD card address" (blank, so off, unless filled in). With an address, 5-minute
  stretches Home Assistant has no fridge or freezer reading for are read from the monitor's SD card and sent to
  PracticeOps afterwards, in office hours, once Home Assistant reads that probe again. Only empty stretches are
  filled; a stretch the card has no readings for either stays empty. If the card or the monitor can't be read,
  that is logged once, tried again later, and nothing else changes. Turn it on only after PracticeOps itself has
  the update for late temperature readings.

## 2.9.0

- New option "Send temperatures around the clock" (off unless turned on): the fridge and freezer temperatures
  and the agent's check-in go to PracticeOps day and night, while everything else (badges, network, cameras,
  Home Assistant snapshot) stays in office hours. The check-in tells PracticeOps which mode the agent is in, so
  PracticeOps expects a reading every 30 minutes at all hours only when this is on; otherwise only while the
  office is open, after the morning catch-up.

## 2.8.0

- Safer network reads: the agent now makes only the UniFi Network calls on its allow-list (the reads behind the
  PracticeOps network page: device, client, health, Wi-Fi and network settings, reports and the system log).
  Anything else the server asks for, such as a change or a device restart, is refused, written to the log and
  reported to PracticeOps, which logs it as a warning.

## 2.7.0

- Reads the red temperature displays on the vaccine fridge and freezer from the vaccine camera every minute,
  day and night, all inside the office. Home Assistant gets "Fridge display temperature" and "Freezer display
  temperature", plus "Display check", which turns on when a display and its probe disagree by more than 3 °C
  for 15 minutes. A display that can't be read cleanly (someone in front of it, glare) shows as unavailable
  rather than a guess. These sensors are not sent to PracticeOps.

## 2.6.0

- Badge taps for PracticeOps timekeeping: the agent reads the UniFi Access door log every minute in office
  hours and sends new taps (overnight taps when the office opens). The first read goes back two weeks, so
  taps from before this update fill in too. Needs 'View System Logs' on the UniFi Access API key.

## 2.5.0

- Camera pictures for PracticeOps: the latest picture of each camera every 30 seconds in office hours,
  and a picture whenever a camera's motion, doorbell or sound sensor goes off (at most one a minute
  per camera). Events outside office hours are kept on the Pi and sent when the office opens.
- More thermostat (Ecobee) details and the weather for the Home Assistant page.

## 2.4.0

- The Home Assistant snapshot carries each device's name, area, manufacturer and model, so
  PracticeOps can show printers, cameras and room conditions in their own sections. Cameras send their
  state only (never a picture or a link to one).

## 2.3.0

- Sends every UniFi user's card IDs every 5 minutes, so the PracticeOps Employees list shows who really
  has a badge (badges can now be added, replaced and removed right from that list).
- Sends a read-only snapshot of Home Assistant (version, devices and sensors; never people or places)
  for the new Home Assistant page in PracticeOps.

## 2.2.0

- Sends the vaccine fridge and freezer temperatures from Home Assistant to PracticeOps (5-minute
  averages; overnight and weekends in one batch when the office opens). No new token needed.

## 2.1.0

- The daily UniFi to PracticeOps user sync (badges made in UniFi are linked to employees by exact
  name), replacing the Windows "PracticeOps UniFi User Sync" task.

## 2.0.0

- First Home Assistant version, replacing the Windows scheduled task.
- UniFi requests start within a couple of seconds, instead of up to a minute.
- A daily check that everyone removed from PracticeOps is deactivated in UniFi.
