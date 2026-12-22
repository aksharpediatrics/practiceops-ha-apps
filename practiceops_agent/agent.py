"""PracticeOps office agent: a Home Assistant App on the office Raspberry Pi.

PracticeOps runs in Azure and can't reach the UniFi console on the office network, so this App does
the office side. It works in office hours only (Mon-Fri 7:45-17:15, Sat 7:45-12:15, New York time)
so the PracticeOps server can sleep at night; outside those hours it just waits.

  * UniFi Access: waits on PracticeOps for user and card requests (create the UniFi user, enroll a
    card at a reader, remove a card, deactivate, the daily check of removed staff) and does them with
    the Access API. A request starts within a couple of seconds of the click in PracticeOps.
  * Once a day, the UniFi -> PracticeOps user sync: the id and name of every active Access user, so
    badges made in UniFi are linked to employees by exact name (for the time clock).
  * UniFi Network: every minute the WAN rates for the live strip; every 5 minutes the reads the
    IT / Network dashboard needs (PracticeOps sends the list).
  * Every 5 minutes, every UniFi user's card IDs (the printed number, never the card's token), so the
    PracticeOps Employees list shows who really has a badge.
  * Vaccine fridge and freezer temperatures: every 5 minutes, 5-minute averages of each Home Assistant
    temperature sensor with "fridge" or "freezer" in its name, read from Home Assistant's history. The
    first run of the day also sends everything since the last one (overnight, the weekend). The alarms
    themselves run in Home Assistant, around the clock; this only feeds the PracticeOps display. With the
    temperatures_around_the_clock option (off by default) the temperatures and the check-in keep going day and
    night and at weekends, while everything else stays in office hours; the check-in tells PracticeOps which
    mode the agent is in, so its health check expects readings at all hours only then.
  * Gaps in those temperatures, only when an SD card address is set (blank by default): 5-minute stretches
    Home Assistant has no reading for are read from the temperature monitor's SD card (sd_log.py) and sent
    afterwards, in office hours. Nothing depends on the card: if it can't be read, the stretch stays empty.
  * Home Assistant, read-only: every 5 minutes its version and the state of its devices and sensors,
    each with its device, area, manufacturer and model (no people or places: person, device_tracker and
    zone are never sent; cameras send their state only, never a picture or a link to one).
  * Camera pictures: every 30 seconds in office hours the latest picture of each camera (640 pixels wide),
    and a picture whenever a camera's motion, doorbell or sound sensor goes off (checked every 5 seconds,
    at most one a minute per camera). Events outside office hours are kept on the Pi (up to 300) and
    sent when the office opens.
  * Fridge and freezer displays, around the clock and only inside the office: every minute the vaccine camera's
    full picture is read for the red temperature displays on the two units (display_reader.py), and Home
    Assistant gets "Fridge display temperature", "Freezer display temperature" and "Display check" (on when a
    display and its probe disagree by more than 3 °C for 15 minutes). Nothing about this leaves the office.

Door taps never come through here; the UniFi readers and console decide those on their own.

Before anything leaves the office, every "x_" field (UniFi's passphrases and keys) is dropped and every
MAC address is replaced with a stable token. Card tokens never leave the office; only a card's printed
ID does. Keys come from the App's Configuration tab (/data/options.json) and are never logged.

Standard library only, except Pillow for decoding camera pictures for the display reader.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import sd_log

VERSION = "2.10.0"
DATA = os.environ.get("AGENT_DATA", "/data")
OPTIONS_FILE = os.path.join(DATA, "options.json")
STATE_FILE = os.path.join(DATA, "state.json")
API_BASE = "https://api-ops.aksharpediatrics.care/api/v1"
HA_API = os.environ.get("HA_API", "http://supervisor/core/api")

OFFICE = ZoneInfo("America/New_York")
# (open, close) in minutes after midnight by weekday, Monday = 0; the same hours as PracticeOps.
OFFICE_HOURS = {0: (465, 1035), 1: (465, 1035), 2: (465, 1035), 3: (465, 1035), 4: (465, 1035), 5: (465, 735)}

POLL_WAIT_SECONDS = 25        # PracticeOps holds the poll open this long waiting for a request
LIST_EVERY_SECONDS = 300      # how often to send PracticeOps the readers and door policies
LIVE_EVERY_SECONDS = 60       # live throughput point
FULL_EVERY_SECONDS = 290      # full dashboard
ENROLL_WAIT_SECONDS = 90      # how long to wait for the card tap when enrolling
SYNC_RETRY_SECONDS = 600      # a failed daily user sync is tried again after this
TEMPS_EVERY_SECONDS = 300     # temperatures go to PracticeOps this often
DOOR_LOG_EVERY_SECONDS = 60   # badge taps: the console's door log is read this often
DOOR_LOG_PAGE = 100           # door-log entries per page
DOOR_LOG_MAX_PAGES = 30       # at most this many pages per read (the first read goes back two weeks)
DOOR_LOG_HINT = ("Badge taps need the UniFi Access API key to include 'View System Logs'. In UniFi Access > Settings > "
                 "General > Advanced > API Token, create a key with that permission (and the user and card ones) "
                 "and paste it in this App's Configuration tab.")
TEMP_BUCKET = timedelta(minutes=5)
TEMPS_FIRST_RUN = timedelta(hours=6)  # on the very first run, send this much history
TEMPS_MAX_GAP = timedelta(days=7)     # never more than this (Home Assistant keeps 10 days)
TEMP_WORDS = ("fridge", "freezer", "refrigerator")
SD_COLUMNS = {"fridge": "fridge_c", "freezer": "freezer_c"}  # unit -> its column in the SD card's files
# What the Home Assistant page in PracticeOps shows; anything else (people, places, cameras) stays here.
SNAPSHOT_DOMAINS = ("sensor", "binary_sensor", "switch", "light", "climate", "cover", "lock", "fan", "update",
                    "automation", "input_boolean", "alarm_control_panel", "siren", "humidifier", "water_heater",
                    "camera", "event", "weather")
SNAPSHOT_ATTRIBUTES = ("installed_version", "latest_version", "title", "release_url", "last_triggered", "current",
                       "current_temperature", "temperature", "hvac_action", "hvac_mode", "brightness",
                       "battery_level", "event_type", "current_humidity", "target_temp_low", "target_temp_high",
                       "fan_mode", "fan", "preset_mode", "equipment_running", "humidity", "wind_speed",
                       "wind_speed_unit", "temperature_unit", "min_temp", "max_temp")
CAMERA_EVERY_SECONDS = 30     # the latest picture of each camera, in office hours
EVENT_CHECK_SECONDS = 5       # how often the motion / doorbell / sound sensors are looked at
EVENT_COOLDOWN_SECONDS = 60   # at most one event picture a minute per camera
CAMERA_WIDTH = 640
QUEUE_MAX = 300               # event pictures kept on the Pi while the office is closed
QUEUE_DIR = os.path.join(DATA, "camera_queue")
DISPLAY_EVERY_SECONDS = 60    # the fridge and freezer displays are read this often, day and night
DISPLAY_STALE_SECONDS = 600   # a display that hasn't read cleanly for this long shows as unavailable
DISPLAY_MISMATCH_C = 3.0      # display and probe further apart than this...
DISPLAY_MISMATCH_SECONDS = 900  # ...for this long turns Display check on
DISPLAY_CAMERA = "camera.vaccine_clear"  # the vaccine camera's full-resolution stream
# Where each display sits in that camera's picture: (left, top, right, bottom) as fractions of the width and
# height, and the unit the controller shows. Measured from the camera's 3840 x 2160 picture on 2026-11-29.
DISPLAYS = {
    "fridge": {"name": "Fridge display temperature", "box": (0.6021, 0.7338, 0.6729, 0.7963), "unit": "C"},
    "freezer": {"name": "Freezer display temperature", "box": (0.6094, 0.1898, 0.6802, 0.2546), "unit": "F"},
}
OWN_PREFIX = "practiceops_"   # entities this App creates in Home Assistant (never sent as probe temperatures)
# Each entity's device, area, manufacturer and model (the REST API's states don't carry them).
DEVICES_TEMPLATE = (
    "[{% for s in states if s.domain in " + repr(list(SNAPSHOT_DOMAINS)) + " %}"
    "[{{ s.entity_id | tojson }},"
    "{{ (device_attr(s.entity_id, 'name_by_user') or device_attr(s.entity_id, 'name')) | tojson }},"
    "{{ area_name(s.entity_id) | tojson }},"
    "{{ device_attr(s.entity_id, 'manufacturer') | tojson }},"
    "{{ device_attr(s.entity_id, 'model') | tojson }}]{{ ',' if not loop.last }}{% endfor %}]")
MAC = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")

LOCAL_TLS = ssl.create_default_context()  # the console's own certificate is self-signed
LOCAL_TLS.check_hostname = False
LOCAL_TLS.verify_mode = ssl.CERT_NONE


def log(message: str) -> None:
    print(f"{datetime.now(OFFICE):%Y-%m-%d %H:%M:%S}  {message}", flush=True)


def in_office_hours(now: datetime | None = None) -> bool:
    local = (now or datetime.now(OFFICE)).astimezone(OFFICE)
    hours = OFFICE_HOURS.get(local.weekday())
    minute = local.hour * 60 + local.minute
    return bool(hours) and hours[0] <= minute < hours[1]


class Refused(Exception):
    """An answer that isn't worth retrying straight away (bad token, UniFi said no)."""


# ------------------------------------------------------------------ sanitizing

class Sanitizer:
    def __init__(self, salt: str):
        self.salt = salt

    def mac_token(self, mac: str) -> str:
        digest = hashlib.sha256((self.salt + mac.lower().replace("-", ":")).encode()).hexdigest()
        return "mac-" + digest[:12]

    def clean(self, value):
        """Drop "x_" fields (passphrases, keys) and replace MAC addresses, at any depth."""
        if isinstance(value, dict):
            return {k: self.clean(v) for k, v in value.items() if not str(k).startswith("x_")}
        if isinstance(value, list):
            return [self.clean(v) for v in value]
        if isinstance(value, str) and MAC.match(value):
            return self.mac_token(value)
        return value


# ------------------------------------------------------------------ HTTP

def _http(method: str, url: str, headers: dict, body=None, timeout: float = 30, tls=None):
    """(status, parsed JSON or None). HTTP errors still return their body, since UniFi explains in it."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={**headers, "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if data is not None else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=tls) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        return status, (json.loads(raw) if raw else None)
    except ValueError:
        return status, None


class PracticeOps:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, path: str, body=None, timeout: float = 120):
        status, out = _http("POST", self.base + path, {"X-Ingest-Token": self.token}, body or {}, timeout)
        if status == 401:
            raise Refused("PracticeOps didn't accept the token. Create a new one in PracticeOps "
                          "(Admin > Network) and paste it in this App's Configuration tab.")
        if status >= 400 or not isinstance(out, dict):
            raise RuntimeError(f"PracticeOps answered {status}")
        return out.get("data")


class Access:
    def __init__(self, base: str, key: str):
        self.base, self.key = base.rstrip("/") + "/api/v1/developer", key
        self._readers_logged: list | None = None

    def call(self, method: str, path: str, body=None, allow_failure: bool = False):
        status, out = _http(method, self.base + path, {"Authorization": f"Bearer {self.key}"}, body,
                            tls=LOCAL_TLS)
        if isinstance(out, dict) and out.get("code") == "SUCCESS":
            return out.get("data")
        if allow_failure:
            return None
        if status == 401:
            raise Refused("UniFi Access didn't accept the API key")
        msg = (out or {}).get("msg") if isinstance(out, dict) else None
        code = (out or {}).get("code") if isinstance(out, dict) else None
        raise Refused(f"UniFi Access said: {msg or 'no answer'} ({code or status})")

    def door_log(self, since: int, until: int, page: int) -> list[dict]:
        """One page of door openings (badge taps) between two unix times, as the console logged them."""
        data = self.call("POST", f"/system/logs?page_size={DOOR_LOG_PAGE}&page_num={page}",
                         {"topic": "door_openings", "since": since, "until": until})
        hits = data.get("hits") if isinstance(data, dict) else None
        return [h for h in hits or [] if isinstance(h, dict)]

    def readers(self) -> list[dict]:
        """The devices a card can be tapped on. UniFi labels them differently by model and firmware, so a
        device counts unless it plainly can't read cards (a hub or a door lock with no NFC); if that leaves
        none, every device is offered rather than none."""
        devices = []
        for group in self.call("GET", "/devices?refresh=true") or []:
            for d in group if isinstance(group, list) else [group]:
                if isinstance(d, dict) and d.get("id"):
                    devices.append(d)
        def can_read(d: dict) -> bool:
            caps = " ".join(str(c) for c in d.get("capabilities") or []).lower()
            kind = str(d.get("type") or "").upper()
            if caps:
                return "nfc" in caps or "card" in caps
            return not (kind.startswith("UAH") or kind.startswith("UA-HUB") or "LOCK" in kind)
        picked = [d for d in devices if can_read(d)] or devices
        out = [{"id": d["id"], "name": d.get("alias") or d.get("name") or d.get("type"), "type": d.get("type")}
               for d in picked]
        if out != self._readers_logged:
            log(f"Access: {len(devices)} device(s) in UniFi; card readers offered in PracticeOps: "
                f"{', '.join(str(r['name']) + ' (' + str(r['type']) + ')' for r in out) or 'none'}")
            self._readers_logged = out
        return out

    def policies(self) -> list[dict]:
        return [{"id": p.get("id"), "name": p.get("name")} for p in self.call("GET", "/access_policies") or []
                if isinstance(p, dict)]

    def cards(self, user_id: str) -> list[str]:
        user = self.call("GET", f"/users/{user_id}") or {}
        return [str(c["id"]) for c in user.get("nfc_cards") or [] if c.get("id")]

    def users(self):
        """Every Access user, page by page."""
        for page in range(1, 51):
            data = self.call("GET", f"/users?page_num={page}&page_size=100") or []
            items = (data.get("items") if isinstance(data, dict) else data) or []
            yield from (u for u in items if isinstance(u, dict))
            if len(items) < 100:
                return

    def find_user(self, first: str, last: str):
        first, last = (first or "").strip().lower(), (last or "").strip().lower()
        return next((u for u in self.users() if str(u.get("first_name") or "").strip().lower() == first
                     and str(u.get("last_name") or "").strip().lower() == last and u.get("status") != "DELETED"),
                    None)

    def all_cards(self) -> dict[str, list[str]]:
        """UniFi user id -> the printed IDs of their cards (tokens never leave the office)."""
        return {str(u["id"]): [str(c["id"]) for c in u.get("nfc_cards") or [] if isinstance(c, dict) and c.get("id")]
                for u in self.users() if u.get("id") and u.get("nfc_cards")}

    def active_users(self) -> list[dict]:
        """Only what the user sync needs: id and name of each active user (no cards, email or PINs)."""
        out = []
        for u in self.users():
            first, last = str(u.get("first_name") or "").strip(), str(u.get("last_name") or "").strip()
            if u.get("status") == "ACTIVE" and u.get("id") and first and last:
                out.append({"id": str(u["id"]), "first_name": first, "last_name": last, "status": "ACTIVE"})
        return out

    def do(self, req: dict) -> dict:
        action, uid = req.get("action"), req.get("unifi_user_id")
        if action == "CREATE_USER":
            existing = self.find_user(req.get("first_name"), req.get("last_name"))
            if existing:
                uid = existing["id"]
                if existing.get("status") == "DEACTIVATED":
                    self.call("PUT", f"/users/{uid}", {"status": "ACTIVE"})
            else:
                uid = (self.call("POST", "/users", {"first_name": req.get("first_name"),
                                                    "last_name": req.get("last_name")}) or {}).get("id")
                if not uid:
                    raise Refused("UniFi Access didn't return the new user")
            if req.get("policy_ids"):
                self.call("PUT", f"/users/{uid}/access_policies", {"access_policy_ids": req["policy_ids"]})
            return {"unifi_user_id": uid, "linked_existing": bool(existing), "cards": self.cards(uid)}
        if action == "ENROLL_CARD":
            session = self.call("POST", "/credentials/nfc_cards/sessions",
                                {"device_id": req.get("reader_id"), "reset_ua_card": False}) or {}
            sid = session.get("session_id")
            card = None
            try:
                until = time.monotonic() + ENROLL_WAIT_SECONDS
                while time.monotonic() < until:
                    time.sleep(1)
                    s = self.call("GET", f"/credentials/nfc_cards/sessions/{sid}", allow_failure=True)
                    if s and s.get("token"):
                        card = s
                        break
            finally:
                try:
                    self.call("DELETE", f"/credentials/nfc_cards/sessions/{sid}", allow_failure=True)
                except OSError:
                    pass  # the session expires on its own
            if not card:
                raise Refused(f"No card was tapped on the reader within {ENROLL_WAIT_SECONDS} seconds. Try again.")
            self.call("PUT", f"/users/{uid}/nfc_cards", {"token": card["token"], "force_add": False})
            return {"card_id": str(card.get("card_id") or ""), "cards": self.cards(uid)}
        if action == "REMOVE_CARD":
            user = self.call("GET", f"/users/{uid}") or {}
            match = next((c for c in user.get("nfc_cards") or [] if str(c.get("id")) == str(req.get("card_id"))), None)
            if match:
                self.call("PUT", f"/users/{uid}/nfc_cards/delete", {"token": match["token"]})
            return {"cards": self.cards(uid)}
        if action == "DEACTIVATE_USER":
            self.call("PUT", f"/users/{uid}", {"status": "DEACTIVATED"})
            return {"cards": []}
        if action == "REFRESH":
            return {"cards": self.cards(uid)}
        if action == "CHECK_REMOVED":
            turned_off = 0
            for removed in req.get("user_ids") or []:
                user = self.call("GET", f"/users/{removed}", allow_failure=True)
                if user and user.get("status") not in ("DEACTIVATED", "DELETED"):
                    self.call("PUT", f"/users/{removed}", {"status": "DEACTIVATED"})
                    turned_off += 1
            if turned_off:
                log(f"Access: daily check turned off {turned_off} removed staff member(s) still active in UniFi")
            return {"deactivated": turned_off}
        raise Refused(f"Unknown request {action}")


# The only UniFi Network calls PracticeOps may ask for (its dashboard plan): method and path prefix, all reads
# (the POSTs are report queries). Anything else is refused and reported back, so a compromised or buggy server
# can't make the agent change or restart anything on the office network.
NETWORK_ALLOWED = (
    ("GET", "/proxy/network/api/s/default/stat/"),
    ("GET", "/proxy/network/api/s/default/rest/networkconf"),
    ("GET", "/proxy/network/api/s/default/rest/wlanconf"),
    ("GET", "/proxy/network/v2/api/site/default/clients/"),
    ("GET", "/proxy/network/v2/api/site/default/wan/enriched-configuration"),
    ("POST", "/proxy/network/api/s/default/stat/report/"),
    ("POST", "/proxy/network/api/s/default/stat/rogueap"),
    ("POST", "/proxy/network/v2/api/site/default/system-log/"),
)


def network_call_allowed(method, path) -> bool:
    if not isinstance(method, str) or not isinstance(path, str) or not path.startswith("/"):
        return False
    bare = path.split("?", 1)[0]
    if ".." in bare or "//" in bare or "\\" in bare or "%" in bare:
        return False
    return any(method.upper() == m and bare.startswith(prefix) for m, prefix in NETWORK_ALLOWED)


class Network:
    def __init__(self, base: str, key: str, sanitizer: Sanitizer):
        self.base, self.key, self.sanitizer = base.rstrip("/"), key, sanitizer

    def call(self, method: str, path: str, body=None):
        status, out = _http(method, self.base + path, {"X-API-KEY": self.key}, body, timeout=60, tls=LOCAL_TLS)
        if status == 401:
            raise Refused("UniFi Network didn't accept the API key")
        if status >= 400 or out is None:
            raise RuntimeError(f"UniFi Network answered {status} for {path}")
        return self.sanitizer.clean(out)


class HomeAssistant:
    """Home Assistant's own API, through the Supervisor (the App's config asks for homeassistant_api)."""

    def __init__(self, token: str):
        self.token = token

    def get(self, path: str):
        status, out = _http("GET", HA_API + path, {"Authorization": f"Bearer {self.token}"}, timeout=60)
        if status >= 400 or out is None:
            raise RuntimeError(f"Home Assistant answered {status}")
        return out

    def devices(self) -> dict[str, list]:
        """entity_id -> [device, area, manufacturer, model]; empty if Home Assistant won't render it."""
        status, out = _http("POST", HA_API + "/template", {"Authorization": f"Bearer {self.token}"},
                            {"template": DEVICES_TEMPLATE}, timeout=60)
        if status >= 400 or not isinstance(out, list):
            return {}
        return {row[0]: row[1:] for row in out if isinstance(row, list) and len(row) == 5}

    def picture(self, entity_id: str, width: int | None = CAMERA_WIDTH) -> bytes | None:
        """The camera's current picture, made `width` pixels wide by Home Assistant (None: full size), or None."""
        query = f"?width={width}" if width else ""
        req = urllib.request.Request(f"{HA_API}/camera_proxy/{entity_id}{query}",
                                     headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                kind, data = resp.headers.get("Content-Type", ""), resp.read()
        except (urllib.error.URLError, OSError):
            return None
        return data if kind.startswith("image/jpeg") and data else None

    def set_state(self, entity_id: str, state, attributes: dict) -> None:
        """Creates or updates an entity of this App's own (kept until Home Assistant restarts; set again each
        minute)."""
        status, _ = _http("POST", f"{HA_API}/states/{entity_id}", {"Authorization": f"Bearer {self.token}"},
                          {"state": str(state), "attributes": attributes}, timeout=20)
        if status >= 400:
            raise RuntimeError(f"Home Assistant answered {status} for {entity_id}")

    def temperature_sensors(self, states: list) -> dict[str, dict]:
        """entity_id -> {name, unit} for each temperature sensor with fridge or freezer in its name."""
        out = {}
        for s in states:
            entity, attrs = s.get("entity_id") or "", s.get("attributes") or {}
            name = str(attrs.get("friendly_name") or entity)
            if (entity.startswith("sensor.") and attrs.get("device_class") == "temperature"
                    and not entity.startswith("sensor." + OWN_PREFIX)
                    and any(w in (entity + " " + name).lower() for w in TEMP_WORDS)):
                unit = "F" if "F" in str(attrs.get("unit_of_measurement") or "") else "C"
                out[entity] = {"name": name[:120], "unit": unit}
        return out

    def history(self, entities: list[str], start: datetime, end: datetime) -> dict[str, list]:
        """entity_id -> [(time, value or None)], including the value at start."""
        query = urllib.parse.urlencode({"filter_entity_id": ",".join(entities), "end_time": end.isoformat(),
                                        "minimal_response": "", "no_attributes": ""})
        rows = self.get(f"/history/period/{urllib.parse.quote(start.isoformat())}?{query}")
        out = {}
        for series in rows or []:
            if not series:
                continue
            entity = series[0].get("entity_id")
            points = []
            for p in series:
                try:
                    value = float(p.get("state"))
                except (TypeError, ValueError):
                    value = None  # unavailable / unknown: a gap
                points.append((datetime.fromisoformat(p["last_changed"]), value))
            out[entity] = points
        return out


def ha_snapshot(states: list, config: dict, devices: dict | None = None) -> dict:
    """What PracticeOps shows of Home Assistant: its version and the state of devices and sensors."""
    entities = []
    devices = devices or {}
    for s in states:
        entity, attrs = str(s.get("entity_id") or ""), s.get("attributes") or {}
        if entity.split(".", 1)[0] not in SNAPSHOT_DOMAINS:
            continue
        entities.append({"entity_id": entity, "name": attrs.get("friendly_name") or entity, "state": s.get("state"),
                         "unit": attrs.get("unit_of_measurement"), "device_class": attrs.get("device_class"),
                         "last_changed": s.get("last_changed"),
                         **dict(zip(("device", "area", "manufacturer", "model"), devices.get(entity) or [])),
                         "attributes": {k: attrs[k] for k in SNAPSHOT_ATTRIBUTES if k in attrs}})
    return {"config": {"version": config.get("version"), "location_name": config.get("location_name")},
            "entities": entities[:3000]}


def camera_triggers(states: list, devices: dict) -> tuple[dict[str, str], dict[str, list[tuple[str, str]]]]:
    """The cameras ({entity_id: name}) and, for each, its motion / doorbell / sound sensors
    ([(entity_id, "motion" | "ding" | "sound")]): the sensors on the same device, or named like the camera."""
    names = {s.get("entity_id"): (s.get("attributes") or {}).get("friendly_name") or s.get("entity_id")
             for s in states}
    cameras = {e: n for e, n in names.items() if str(e).startswith("camera.")}
    triggers: dict[str, list[tuple[str, str]]] = {c: [] for c in cameras}
    for s in states:
        entity, attrs = str(s.get("entity_id") or ""), s.get("attributes") or {}
        domain, label = entity.split(".", 1)[0], f"{entity} {attrs.get('friendly_name') or ''}".lower()
        cls = attrs.get("device_class") or ""
        if domain == "binary_sensor" and cls in ("motion", "occupancy", "presence") or "motion" in label:
            kind = "motion"
        elif "ding" in label or "doorbell" in label or cls == "doorbell":
            kind = "ding"
        elif cls == "sound" or "sound" in label or "audio" in label:
            kind = "sound"
        else:
            continue
        if domain not in ("binary_sensor", "event"):
            continue
        device = (devices.get(entity) or [None])[0]
        for camera, name in cameras.items():
            same_device = device and (devices.get(camera) or [None])[0] == device
            if same_device or (not device and str(name).lower() in label):
                triggers[camera].append((entity, kind))
                break
    return cameras, triggers


def went_off(state: dict) -> bool:
    """A sensor turned on, or an event fired (an event's state is the time it last fired)."""
    value = state.get("state")
    if str(state.get("entity_id", "")).startswith("event."):
        return value not in (None, "unknown", "unavailable")
    return value == "on"


def averages(points: list, start: datetime, end: datetime) -> list[tuple[datetime, float]]:
    """Time-weighted 5-minute averages from Home Assistant's change history. A value holds until the next
    change; buckets with less than half their time covered by a reading are skipped."""
    out = []
    bucket = start
    while bucket < end:
        stop = bucket + TEMP_BUCKET
        total = covered = 0.0
        for i, (at, value) in enumerate(points):
            until = points[i + 1][0] if i + 1 < len(points) else end
            lo, hi = max(at, bucket), min(until, stop)
            if value is not None and hi > lo:
                seconds = (hi - lo).total_seconds()
                total += value * seconds
                covered += seconds
        if covered >= TEMP_BUCKET.total_seconds() / 2:
            out.append((bucket + TEMP_BUCKET / 2, round(total / covered, 2)))
        bucket = stop
    return out


# ------------------------------------------------------------------ fridge and freezer displays

def parse_box(text) -> tuple[float, float, float, float] | None:
    """"left,top,right,bottom" as fractions of the picture (from the Configuration tab), or None if it's not."""
    try:
        box = tuple(float(v) for v in str(text).split(","))
    except ValueError:
        return None
    if len(box) != 4 or not all(0 <= v <= 1 for v in box) or box[0] >= box[2] or box[1] >= box[3]:
        return None
    return box


def display_settings(options: dict) -> tuple[str, dict]:
    """The camera and the displays to read, with any boxes or units changed in the Configuration tab."""
    displays = {k: dict(v) for k, v in DISPLAYS.items()}
    for key, d in displays.items():
        box = parse_box(options.get(f"{key}_display_box") or "")
        if box:
            d["box"] = box
        if options.get(f"{key}_display_unit") in ("C", "F"):
            d["unit"] = options[f"{key}_display_unit"]
    return (options.get("display_camera") or DISPLAY_CAMERA), displays


def empty_stretches(start: datetime, end: datetime, found: list[tuple[datetime, float]]) -> list[list[datetime]]:
    """The 5-minute buckets between start and end that averages() returned nothing for, joined into [start, end)
    stretches that each lie within one practice day (one file on the SD card)."""
    have = {at - TEMP_BUCKET / 2 for at, _ in found}
    out: list[list[datetime]] = []
    bucket = start
    while bucket < end:
        if bucket not in have:
            if out and joins(out[-1], bucket):
                out[-1][1] = bucket + TEMP_BUCKET
            else:
                out.append([bucket, bucket + TEMP_BUCKET])
        bucket += TEMP_BUCKET
    return out


def joins(stretch: list[datetime], start: datetime) -> bool:
    """`start` continues the stretch, on the same practice day."""
    return stretch[1] == start and stretch[0].astimezone(OFFICE).date() == start.astimezone(OFFICE).date()


def to_c(value: float, unit: str) -> float:
    return (value - 32) * 5 / 9 if unit == "F" else value


def probe_for(key: str, sensors: dict[str, dict]) -> str | None:
    """The probe sensor of the same unit: "freezer" in its name, or "fridge"/"refrigerator" without "freezer"."""
    for entity, info in sorted(sensors.items()):
        text = (entity + " " + info.get("name", "")).lower()
        if key == "freezer" and "freezer" in text:
            return entity
        if key == "fridge" and "freezer" not in text and ("fridge" in text or "refrigerator" in text):
            return entity
    return None


class DisplayTracker:
    """Turns single reads into steady values: a new number is only taken once two reads in a row agree, a display
    that hasn't read cleanly for DISPLAY_STALE_SECONDS is unavailable, and a display/probe difference has to last
    DISPLAY_MISMATCH_SECONDS before it counts."""

    def __init__(self):
        self.last_read: dict[str, float | None] = {}
        self.value: dict[str, float | None] = {}
        self.good_at: dict[str, float] = {}
        self.apart_since: dict[str, float | None] = {}

    def update(self, key: str, read: float | None, now: float) -> float | None:
        if read is not None and (read == self.last_read.get(key) or read == self.value.get(key)):
            self.value[key], self.good_at[key] = read, now
        self.last_read[key] = read
        if now - self.good_at.get(key, -1e18) > DISPLAY_STALE_SECONDS:
            self.value[key] = None
        return self.value.get(key)

    def mismatch(self, key: str, difference_c: float | None, now: float) -> bool:
        if difference_c is None or abs(difference_c) <= DISPLAY_MISMATCH_C:
            self.apart_since[key] = None
            return False
        since = self.apart_since.get(key)
        if since is None:
            self.apart_since[key] = since = now
        return now - since >= DISPLAY_MISMATCH_SECONDS


# ------------------------------------------------------------------ the loops

class Agent:
    def __init__(self, options: dict, state: dict):
        self.options, self.state = options, state
        host = options.get("console_host") or "192.168.1.1"
        self.ops = PracticeOps(options.get("api_base") or API_BASE, options["practiceops_token"])
        self.always = bool(options.get("ignore_office_hours"))
        self.temps_always = bool(options.get("temperatures_around_the_clock"))
        sanitizer = Sanitizer(state["salt"])
        akey, nkey = options.get("unifi_access_key"), options.get("unifi_network_key")
        self.access = Access(options.get("access_url") or f"https://{host}:12445", akey) if akey else None
        self.network = Network(options.get("network_url") or f"https://{host}", nkey, sanitizer) if nkey else None
        ha_token = os.environ.get("SUPERVISOR_TOKEN")
        self.ha = HomeAssistant(ha_token) if ha_token else None
        self.stop = threading.Event()

    def working(self) -> bool:
        return self.always or in_office_hours()

    def working_for(self, name: str) -> bool:
        """Only the Temperatures loop (temperatures and the check-in) may run outside office hours, and only with
        temperatures_around_the_clock on."""
        return (name == "Temperatures" and self.temps_always) or self.working()

    def temperature_mode(self) -> str:
        return "around_the_clock" if self.temps_always else "office_hours"

    def check_in(self) -> None:
        """Tell PracticeOps the agent is alive and which temperature mode it is in. A server too old for this call
        answers 404; that is logged once and the temperatures still go."""
        try:
            self.ops.call("/office-agent/check-in", {"version": VERSION, "temperatures_mode": self.temperature_mode()})
        except Refused:
            raise
        except Exception as exc:
            if not self.state.get("_check_in_logged"):
                log(f"Check-in: PracticeOps didn't take it ({exc}); temperatures are still sent")
                self.state["_check_in_logged"] = True

    def wait_for_hours(self, name: str) -> None:
        if self.working_for(name):
            return
        log(f"{name}: outside office hours, waiting")
        while not self.working_for(name) and not self.stop.wait(30):
            pass
        if not self.stop.is_set():
            log(f"{name}: office hours, working")

    def run_loop(self, name: str, step) -> None:
        """Run step() forever in office hours; errors are logged and retried with a growing pause."""
        backoff = 5
        while not self.stop.is_set():
            self.wait_for_hours(name)
            try:
                pause = step()
                backoff = 5
            except Refused as exc:
                log(f"{name}: {exc}")
                pause = 300 if "token" in str(exc) or "key" in str(exc) else 30
            except Exception as exc:  # network trouble, server waking up: try again soon
                log(f"{name}: {type(exc).__name__}: {exc}")
                pause, backoff = backoff, min(backoff * 2, 120)
            if pause:
                self.stop.wait(pause)

    def sync_users(self) -> None:
        """Once a day: the active UniFi users go to PracticeOps, which links exact names to employees
        and marks staff no longer active in UniFi as inactive (it skips that if the list looks cut off)."""
        today = datetime.now(OFFICE).date().isoformat()
        if self.state.get("_synced_on") == today or time.monotonic() < self.state.get("_sync_retry", 0):
            return
        try:
            users = self.access.active_users()
            out = self.ops.call("/office-agent/unifi/users", {"users": users, "complete": True}) or {}
        except Exception as exc:
            self.state["_sync_retry"] = time.monotonic() + SYNC_RETRY_SECONDS
            log(f"Access: daily user sync failed, trying again in 10 minutes: {exc}")
            return
        self.state["_synced_on"] = today
        log(f"Access: daily user sync: {len(users)} active UniFi users; {out.get('mapped', 0)} newly linked, "
            f"{out.get('reviews', 0)} to review, {out.get('deactivated', 0)} marked inactive")

    # UniFi Access: wait on PracticeOps; do each request as soon as it arrives.
    def access_step(self):
        self.sync_users()
        body: dict = {"version": VERSION, "wait_seconds": POLL_WAIT_SECONDS}
        if time.monotonic() - self.state.get("_listed", -1e9) >= LIST_EVERY_SECONDS:
            try:
                body["readers"], body["policies"] = self.access.readers(), self.access.policies()
                body["cards"] = self.access.all_cards()
            except Exception as exc:
                log(f"Access: couldn't list readers, door policies and cards: {exc}")
            self.state["_listed"] = time.monotonic()
        asked = time.monotonic()
        todo = self.ops.call("/office-agent/unifi/poll", body) or []
        for req in todo:
            if not req.get("id"):
                continue
            log(f"Access: {req.get('action')} started")
            try:
                result = self.access.do(req)
                self.ops.call(f"/office-agent/unifi/requests/{req['id']}", {"ok": True, "result": result})
                log(f"Access: {req.get('action')} done")
            except Exception as exc:
                msg = str(exc) if isinstance(exc, Refused) else f"The office agent couldn't reach UniFi: {exc}"
                self.ops.call(f"/office-agent/unifi/requests/{req['id']}", {"ok": False, "error": msg[:900]})
                log(f"Access: {req.get('action')} failed: {msg}")
        # PracticeOps normally holds the poll open; if it answered at once with nothing, don't spin.
        return 0 if todo or time.monotonic() - asked > 5 else 5

    # Badge taps: the console's door log, read every minute in office hours (overnight taps at opening).
    def door_log_step(self):
        """Ask PracticeOps where to start (just before the newest tap it has, or two weeks back the first time),
        read the console's door log up to now, and send it page by page. PracticeOps skips taps it already has."""
        start = int((self.ops.call("/office-agent/unifi/door-log", {"hits": []}) or {}).get("since") or 0)
        until = int(time.time())
        start = start or until - 14 * 86400
        new = punches = 0
        for page in range(1, DOOR_LOG_MAX_PAGES + 1):
            try:
                hits = self.access.door_log(start, until, page)
            except Refused as exc:
                raise Refused(f"{exc}. {DOOR_LOG_HINT}" if "UNAUTHORIZED" in str(exc).upper()
                              or "FORBIDDEN" in str(exc).upper() or "403" in str(exc) else str(exc)) from None
            if hits:
                out = self.ops.call("/office-agent/unifi/door-log", {"hits": hits}) or {}
                new, punches = new + int(out.get("new") or 0), punches + int(out.get("punches") or 0)
            if len(hits) < DOOR_LOG_PAGE:
                break
        if new:
            log(f"Door log: {new} new tap(s) sent, {punches} became punches")
        return DOOR_LOG_EVERY_SECONDS

    # UniFi Network: the live point each minute and the full dashboard every 5 minutes.
    def network_step(self):
        started = time.monotonic()
        health = self.network.call("GET", "/proxy/network/api/s/default/stat/health")
        self.ops.call("/office-agent/network/live", {"health": list((health or {}).get("data") or [])})
        if time.monotonic() - self.state.get("_full", -1e9) >= FULL_EVERY_SECONDS:
            self.state["_full"] = time.monotonic()
            plan = self.ops.call("/office-agent/network/plan") or {}
            results, refused = [], []
            for call in plan.get("calls") or []:
                if not network_call_allowed(call.get("method"), call.get("path")):
                    refused.append(f"{call.get('method')} {call.get('path')}"[:300])
                    log(f"Network: refused {call.get('method')} {call.get('path')} (not on the allow-list)")
                    continue
                try:
                    results.append({"key": call["key"], "data": self.network.call(call["method"], call["path"],
                                                                                  call.get("body"))})
                except Exception as exc:
                    log(f"Network: {call.get('path')} failed: {exc}")
            self.ops.call("/office-agent/network/collect", {"now_ms": plan.get("now_ms"), "results": results,
                                                            "refused": refused})
            log(f"Network: dashboard updated ({len(results)} of {len(plan.get('calls') or [])} reads)")
        return max(LIVE_EVERY_SECONDS - (time.monotonic() - started), 1)

    # Home Assistant: the read-only snapshot, then the temperatures.
    def home_assistant_step(self):
        states = self.ha.get("/states")
        try:
            self.ops.call("/office-agent/home-assistant",
                          ha_snapshot(states, self.ha.get("/config") or {}, self.ha.devices()))
        except Refused:
            raise
        except Exception as exc:
            log(f"Home Assistant: couldn't send the snapshot: {exc}")
        if self.temps_always:
            return TEMPS_EVERY_SECONDS  # the Temperatures loop sends them, around the clock
        self.check_in()
        return self.temperatures(states)

    # Temperatures around the clock (option on): the check-in, then the temperatures, day and night.
    def temperatures_step(self):
        self.check_in()
        return self.temperatures(self.ha.get("/states"))

    # Temperatures: 5-minute averages since the last send (overnight and weekends included).
    def temperatures(self, states: list):
        sensors = self.ha.temperature_sensors(states)
        if not sensors:
            if not self.state.get("_no_sensors_logged"):
                log("Temperatures: no Home Assistant temperature sensor with fridge or freezer in its name yet")
                self.state["_no_sensors_logged"] = True
            return TEMPS_EVERY_SECONDS
        now = datetime.now(timezone.utc)
        end = now - timedelta(seconds=now.timestamp() % TEMP_BUCKET.total_seconds())
        try:
            start = datetime.fromisoformat(self.state["temps_until"])
        except (KeyError, TypeError, ValueError):
            start = end - TEMPS_FIRST_RUN
        start = max(start, end - TEMPS_MAX_GAP)
        if start >= end:
            return TEMPS_EVERY_SECONDS
        readings = []
        history = self.ha.history(sorted(sensors), start, end)
        for entity, points in history.items():
            info = sensors.get(entity)
            if info:
                readings += [{"source_key": entity, "value": v, "unit": info["unit"], "name": info["name"],
                              "at": at.isoformat()} for at, v in averages(points, start, end)]
        for i in range(0, len(readings), 500):
            self.ops.call("/stock/temperatures/ingest", {"readings": readings[i:i + 500]})
        self.state["temps_until"] = end.isoformat()
        try:
            latest_good = self.note_gaps(sensors, history, start, end)
        except Exception as exc:  # never holds back the temperatures
            log(f"SD card: couldn't note the missed readings ({type(exc).__name__}: {exc})")
            self.state.pop("sd_gaps", None)
            latest_good = {}
        save_state(self.state)
        if end - start > TEMP_BUCKET * 2:
            log(f"Temperatures: sent {len(readings)} readings for {len(sensors)} sensor(s) since "
                f"{start.astimezone(OFFICE):%a %H:%M}")
        self.fill_gaps(sensors, latest_good)
        return TEMPS_EVERY_SECONDS

    # Gaps in the temperatures, from the monitor's SD card (only when sd_log_url is set).
    def sd_probes(self, sensors: dict) -> dict[str, str]:
        """{probe sensor: SD card column}. A unit with two matching sensors is left out: the card's column belongs
        to one of them, and guessing could fill one fridge's log with another's temperatures."""
        out = {}
        for key, column in SD_COLUMNS.items():
            entity = probe_for(key, sensors)
            if entity is None:
                continue
            if probe_for(key, {e: i for e, i in sensors.items() if e != entity}):
                if self.state.get(f"_sd_two_{key}") is None:
                    log(f"SD card: more than one {key} temperature sensor in Home Assistant, so {key} gaps stay empty")
                    self.state[f"_sd_two_{key}"] = True
                continue
            out[entity] = column
        return out

    def note_gaps(self, sensors: dict, history: dict, start: datetime, end: datetime) -> dict[str, datetime]:
        """Remember the stretches Home Assistant had no reading for (state "sd_gaps"). Returns each probe's latest
        5 minutes with a good reading. Does nothing without an SD card address."""
        if not self.options.get("sd_log_url"):
            self.state.pop("sd_gaps", None)
            return {}
        oldest, latest_good, gaps = end - TEMPS_MAX_GAP, {}, {}
        known = self.state.get("sd_gaps") if isinstance(self.state.get("sd_gaps"), dict) else {}
        for entity in self.sd_probes(sensors):
            found = averages(history.get(entity) or [], start, end)
            if found:
                latest_good[entity] = found[-1][0] - TEMP_BUCKET / 2
            stretches = [[datetime.fromisoformat(a), datetime.fromisoformat(b)] for a, b in known.get(entity) or []]
            for a, b in empty_stretches(start, end, found):
                if stretches and joins(stretches[-1], a):
                    stretches[-1][1] = b
                else:
                    stretches.append([a, b])
            stretches = [[max(a, oldest), b] for a, b in stretches if b > oldest]
            if stretches:
                gaps[entity] = [[a.isoformat(), b.isoformat()] for a, b in stretches]
        self.state["sd_gaps"] = gaps
        return latest_good

    def fill_gaps(self, sensors: dict, latest_good: dict[str, datetime]) -> None:
        """Send what the SD card has for the remembered stretches, once Home Assistant reads that probe again. In
        office hours only, after the regular temperatures. A failure is logged once and tried again next time; it
        never holds back or changes the temperatures themselves."""
        gaps = self.state.get("sd_gaps")
        if not self.options.get("sd_log_url") or not gaps or not latest_good or not self.working():
            return
        try:
            files: dict = {}
            unreadable = None
            for entity, column in self.sd_probes(sensors).items():
                for stretch in list(gaps.get(entity) or []):
                    start, end = (datetime.fromisoformat(t) for t in stretch)
                    if entity not in latest_good or end > latest_good[entity]:
                        continue  # still going on
                    day = start.astimezone(OFFICE).date()
                    if day not in files:
                        text = sd_log.fetch(sd_log.day_url(self.options["sd_log_url"], day))
                        try:
                            files[day] = sd_log.parse(text) if text is not None else {}
                        except Exception as exc:  # a damaged file: only its own day stays empty
                            files[day], unreadable = None, f"{day}: {type(exc).__name__}: {exc}"
                    if files[day] is None:
                        continue
                    if files[day] and column not in files[day]:
                        unreadable = f"{day}: no {column} column in the file"
                        continue
                    # Only the minutes around the stretch, so a day's file isn't walked for every 5 minutes.
                    rows = [p for p in files[day].get(column, []) if start - TEMP_BUCKET < p[0] < end]
                    found = averages(sd_log.as_points(rows), start, end)
                    readings = [{"source_key": entity, "value": v, "unit": "C", "name": sensors[entity]["name"],
                                 "at": at.isoformat()} for at, v in found]
                    for i in range(0, len(readings), 500):
                        self.ops.call("/stock/temperatures/ingest", {"readings": readings[i:i + 500]})
                    gaps[entity].remove(stretch)
                    save_state(self.state)
                    log(f"SD card: {len(readings)} missed reading(s) sent for {sensors[entity]['name']}, "
                        f"{start.astimezone(OFFICE):%a %b %d %H:%M} to {end.astimezone(OFFICE):%H:%M}"
                        + ("" if files[day] else " (no file on the card for that day)"))
            if unreadable:
                raise ValueError(unreadable)
            self.state.pop("_sd_log_error", None)
        except Exception as exc:  # no card, no answer, a file that can't be read, PracticeOps not answering
            message = f"{type(exc).__name__}: {exc}"
            if self.state.get("_sd_log_error") != message:
                log(f"SD card: couldn't fill the missed readings, trying again later ({message})")
                self.state["_sd_log_error"] = message

    # Cameras: a picture every 30 seconds in office hours, and one on each motion / ring / sound.
    def camera_loop(self) -> None:
        cameras: dict[str, str] = {}
        triggers: dict[str, list[tuple[str, str]]] = {}
        seen: dict[str, tuple] = {}
        last_event: dict[str, float] = {}
        refresh_at = latest_at = 0.0
        quiet_until = 0.0
        while not self.stop.is_set():
            try:
                now = time.monotonic()
                if now >= refresh_at:  # which cameras there are, and their sensors
                    cameras, triggers = camera_triggers(self.ha.get("/states"), self.ha.devices())
                    refresh_at = now + 300
                    if cameras and not self.state.get("_cameras_logged"):
                        log(f"Cameras: {len(cameras)} camera(s), "
                            f"{sum(len(t) for t in triggers.values())} motion / doorbell / sound sensor(s)")
                        self.state["_cameras_logged"] = True
                for camera, sensors in triggers.items():
                    for entity, kind in sensors:
                        st = self.ha.get(f"/states/{entity}") or {}
                        key = (st.get("state"), st.get("last_changed"))
                        before, seen[entity] = seen.get(entity), key
                        if before is None or before == key or not went_off(st):
                            continue
                        if time.monotonic() - last_event.get(camera, -1e9) < EVENT_COOLDOWN_SECONDS:
                            continue
                        last_event[camera] = time.monotonic()
                        self.camera_picture(camera, cameras[camera], "EVENT", kind)
                if self.working() and time.monotonic() >= quiet_until:
                    self.send_queued()
                    if time.monotonic() >= latest_at:
                        for camera, name in cameras.items():
                            self.camera_picture(camera, name, "LATEST", None)
                        latest_at = time.monotonic() + CAMERA_EVERY_SECONDS
            except Refused as exc:
                log(f"Cameras: {exc}")
                quiet_until = time.monotonic() + 300
            except Exception as exc:  # Home Assistant restarting, the internet down: try again shortly
                if time.monotonic() >= quiet_until:
                    log(f"Cameras: {type(exc).__name__}: {exc}")
                quiet_until = time.monotonic() + 60
            self.stop.wait(EVENT_CHECK_SECONDS)

    def camera_picture(self, camera: str, name: str, kind: str, event: str | None) -> None:
        image = self.ha.picture(camera)
        if image is None:
            return
        body = {"entity_id": camera, "name": name, "kind": kind, "event": event,
                "taken_at": datetime.now(timezone.utc).isoformat(), "content_type": "image/jpeg",
                "image_b64": base64.b64encode(image).decode()}
        if kind == "EVENT":
            log(f"Cameras: {event} at {name}")
        if not self.working():
            if kind == "EVENT":
                self.queue(body)
            return
        try:
            self.ops.call("/office-agent/cameras/snapshots", body)
        except Refused:
            raise
        except Exception:
            if kind == "EVENT":
                self.queue(body)  # sent with the next batch
            raise

    def queue(self, body: dict) -> None:
        os.makedirs(QUEUE_DIR, exist_ok=True)
        files = sorted(os.listdir(QUEUE_DIR))
        for old in files[:max(0, len(files) - QUEUE_MAX + 1)]:  # keep the newest QUEUE_MAX
            os.remove(os.path.join(QUEUE_DIR, old))
        name = f"{time.time_ns()}.json"
        with open(os.path.join(QUEUE_DIR, name + ".tmp"), "w", encoding="utf-8") as f:
            json.dump(body, f)
        os.replace(os.path.join(QUEUE_DIR, name + ".tmp"), os.path.join(QUEUE_DIR, name))

    def send_queued(self) -> None:
        """Event pictures from while the office was closed, oldest first."""
        if not os.path.isdir(QUEUE_DIR):
            return
        files = sorted(f for f in os.listdir(QUEUE_DIR) if f.endswith(".json"))
        for name in files:
            path = os.path.join(QUEUE_DIR, name)
            with open(path, encoding="utf-8") as f:
                body = json.load(f)
            self.ops.call("/office-agent/cameras/snapshots", body)
            os.remove(path)
        if files:
            log(f"Cameras: sent {len(files)} event picture(s) from while the office was closed")

    # Fridge and freezer displays: every minute, day and night, all inside the office.
    def display_step(self, camera: str, displays: dict, tracker: DisplayTracker, probes: dict, now: float) -> dict:
        """Reads the displays once and updates this App's sensors in Home Assistant. Returns {key: value}."""
        import display_reader
        jpeg = self.ha.picture(camera, width=None)
        reads = (display_reader.read_picture(jpeg, {k: d["box"] for k, d in displays.items()}) if jpeg
                 else {k: None for k in displays})
        values, problems = {}, {}
        for key, d in displays.items():
            value = values[key] = tracker.update(key, reads.get(key), now)
            probe_c = difference = None
            if probes.get(key):
                st = self.ha.get(f"/states/{probes[key]}") or {}
                unit = "F" if "F" in str((st.get("attributes") or {}).get("unit_of_measurement") or "") else "C"
                try:
                    probe_c = to_c(float(st.get("state")), unit)
                except (TypeError, ValueError):
                    probe_c = None
            if value is not None and probe_c is not None:
                difference = round(to_c(value, d["unit"]) - probe_c, 1)
            if tracker.mismatch(key, difference, now):
                problems[key] = difference
            self.ha.set_state(f"sensor.{OWN_PREFIX}{key}_display", "unavailable" if value is None else value, {
                "friendly_name": d["name"], "unit_of_measurement": "°" + d["unit"], "device_class": "temperature",
                "state_class": "measurement", "icon": "mdi:thermometer", "source": f"Read from {camera}",
                "probe": probes.get(key), "probe_difference_c": difference})
        self.ha.set_state(f"binary_sensor.{OWN_PREFIX}display_check", "on" if problems else "off", {
            "friendly_name": "Display check", "device_class": "problem", "icon": "mdi:thermometer-alert",
            "units": sorted(problems), "differences_c": problems, "limit_c": DISPLAY_MISMATCH_C})
        values["_problems"] = problems
        return values

    def display_loop(self) -> None:
        camera, displays = display_settings(self.options)
        tracker, probes, probes_at, shown = DisplayTracker(), {}, -1e9, {}
        log(f"Displays: reading the {' and '.join(displays)} displays from {camera} every minute")
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                if started - probes_at > 1800:  # which probe sensor belongs to which unit
                    sensors = self.ha.temperature_sensors(self.ha.get("/states"))
                    probes, probes_at = {k: probe_for(k, sensors) for k in displays}, started
                values = self.display_step(camera, displays, tracker, probes, started)
                for key, d in displays.items():  # log only changes between readable and not
                    value = values[key]
                    if shown.get(key) != (value is None):
                        log(f"Displays: {key} " + ("unavailable (not reading cleanly)" if value is None
                                                   else f"reads {value:g} °{d['unit']}"))
                        shown[key] = value is None
                if bool(values["_problems"]) != shown.get("_check", False):
                    log("Displays: " + (f"display and probe disagree (°C): {values['_problems']}"
                                        if values["_problems"] else "displays and probes agree again"))
                    shown["_check"] = bool(values["_problems"])
                shown.pop("_error", None)
            except Exception as exc:  # the camera or Home Assistant restarting: try again next minute
                if shown.get("_error") != str(exc):
                    log(f"Displays: {type(exc).__name__}: {exc}")
                    shown["_error"] = str(exc)
            self.stop.wait(max(5.0, DISPLAY_EVERY_SECONDS - (time.monotonic() - started)))

    def start(self) -> list[threading.Thread]:
        threads = []
        if self.access:
            threads.append(threading.Thread(target=self.run_loop, args=("Access", self.access_step), daemon=True))
            threads.append(threading.Thread(target=self.run_loop, args=("Door log", self.door_log_step),
                                            daemon=True))
        if self.network:
            threads.append(threading.Thread(target=self.run_loop, args=("Network", self.network_step), daemon=True))
        if self.ha:
            threads.append(threading.Thread(target=self.run_loop, args=("Home Assistant", self.home_assistant_step),
                                            daemon=True))
            if self.temps_always:
                threads.append(threading.Thread(target=self.run_loop, args=("Temperatures", self.temperatures_step),
                                                daemon=True))
            threads.append(threading.Thread(target=self.camera_loop, daemon=True))
            if self.options.get("display_reader", True):
                try:
                    import PIL  # noqa: F401 - Pillow decodes the camera pictures
                    threads.append(threading.Thread(target=self.display_loop, daemon=True))
                except ImportError:
                    log("Displays: Pillow isn't installed, so the fridge and freezer displays won't be read")
        for t in threads:
            t.start()
        return threads


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        state = {}
    if not state.get("salt"):  # keeps device tokens the same across restarts
        state["salt"] = secrets.token_hex(16)
        save_state(state)
    return state


def save_state(state: dict) -> None:
    """Only what must survive a restart: the MAC salt, how far temperatures have been sent, and the stretches still
    to be filled from the SD card (only when that is on)."""
    keep = {k: state[k] for k in ("salt", "temps_until", "sd_gaps") if k in state}
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep, f)
    os.replace(tmp, STATE_FILE)


def main() -> int:
    try:
        with open(OPTIONS_FILE, encoding="utf-8") as f:
            options = json.load(f)
    except (OSError, ValueError):
        log("Can't read the App's Configuration. Open the Configuration tab, fill it in and save.")
        return 1
    if not (options.get("practiceops_token") or "").strip():
        log("No PracticeOps token yet. Create one in PracticeOps (Admin > Network), paste it in the "
            "Configuration tab, save and restart the App.")
        return 1
    agent = Agent(options, load_state())
    log(f"PracticeOps office agent {VERSION} started. UniFi Access key: "
        f"{'set' if agent.access else 'missing (user and card requests will wait)'}. UniFi Network key: "
        f"{'set' if agent.network else 'missing (the network dashboard will not update)'}. Home Assistant and temperatures: "
        f"{'on' if agent.ha else 'off (not running inside Home Assistant)'}."
        + f" Temperatures and check-in: {'around the clock' if agent.temps_always else 'office hours'}."
        + (" Ignoring office hours (testing)." if agent.always else ""))
    threads = agent.start()
    if not threads:
        log("There is nothing to do: add the UniFi keys in the Configuration tab.")
        return 1
    while all(t.is_alive() for t in threads):
        time.sleep(5)
    log("A worker stopped unexpectedly; exiting so Home Assistant restarts the App.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
