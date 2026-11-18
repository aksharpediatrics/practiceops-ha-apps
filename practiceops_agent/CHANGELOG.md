# Changelog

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
