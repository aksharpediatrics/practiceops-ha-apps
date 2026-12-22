# PracticeOps Home Assistant Apps

Home Assistant Apps (add-ons) for Akshar Pediatrics' PracticeOps.

| App | What it does |
|---|---|
| [PracticeOps Office Agent](practiceops_agent/DOCS.md) | Carries out PracticeOps UniFi user and card requests, sends the IT / Network dashboard and the vaccine fridge and freezer temperatures, in office hours |

## Install

In Home Assistant: **Settings → Apps → App store → ⋮ → Repositories**, add
`https://github.com/aksharpediatrics/practiceops-ha-apps`, then install **PracticeOps Office Agent** and
follow its Documentation tab.

This repository holds code only. Tokens and keys are entered in Home Assistant and never stored here.

## Vaccine fridge and freezer monitor (ESPHome)

[`esphome/vaccine-temps.yaml`](esphome/vaccine-temps.yaml) is an ESP32 with two FS200-SHT10 probes, a
microSD card and a DS3231 clock. ESPHome has no SHT10 support built in, so
[`components/sht1x`](components/sht1x) adds it, and [`components/sd_logger`](components/sd_logger) keeps a
backup record on the card: a CSV line every minute, one file per day (`/YYYY/MM/DD.CSV`), listed at
`http://vaccine-temps.local/sdlog`. The clock keeps those times right through Wi-Fi and power outages.
The device file loads both from a fixed tag (`sd-logger-1.0.0`; the probes alone were `sht1x-1.0.0`), so
later changes here never reach the device by surprise. Alarms run in Home Assistant, not in PracticeOps,
and the card is a backup record, not the certified VFC data logger. The Office Agent can fill gaps in the
PracticeOps temperature log from the card (option `sd_log_url`, blank = off).

## Development

`practiceops_agent/agent.py` uses only the Python standard library. Run the tests with
`python -m pytest practiceops_agent/tests`. When you change the agent, bump `version` in
`practiceops_agent/config.yaml` and add a line to `practiceops_agent/CHANGELOG.md`: Home Assistant
only offers an update when the version changes.
