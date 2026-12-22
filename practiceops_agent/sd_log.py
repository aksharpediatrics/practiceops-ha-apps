"""Reads the vaccine temperature monitor's SD card files over the office network (components/sd_logger).

The monitor (ESP32) writes one CSV line a minute, one file per day, and serves them at /sdlog/YYYY-MM-DD.csv. The
agent uses them only to fill 5-minute stretches Home Assistant missed, and only when an address is set in the
App's Configuration tab. The path is fixed, the request is a GET, redirects are refused and only an address on the
office network is accepted.

Standard library only; doesn't import agent.
"""
from __future__ import annotations

import csv
import ipaddress
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

MAX_BYTES = 2 * 1024 * 1024   # a day is about 65 KB
LINE_COVERS = timedelta(seconds=60)  # the monitor writes a line a minute; a value stands for its own minute only
LOCAL_NAME = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)*\.local$")
NUMBER = re.compile(r"^-?\d+\.\d\d$")  # always two decimals: a value cut short by a power cut doesn't match
STAMP = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$")
OFFSET = re.compile(r"^[+-]\d\d:\d\d$")


def day_url(base: str, day: date) -> str:
    """The address of one day's file. ValueError unless `base` is a plain http(s) address on the office network."""
    parts = urllib.parse.urlsplit(str(base).strip())
    host = (parts.hostname or "").lower()
    try:
        ours = ipaddress.ip_address(host).is_private
    except ValueError:
        ours = bool(LOCAL_NAME.match(host))
    parts.port  # noqa: B018 - raises ValueError when it isn't a number
    if (parts.scheme not in ("http", "https") or not ours or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or parts.path not in ("", "/")):
        raise ValueError("the SD card address must be the monitor's own address on the office network, "
                         "with nothing after it")
    return f"{parts.scheme}://{parts.netloc}/sdlog/{day:%Y-%m-%d}.csv"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises the 3xx answer as an error


_opener = urllib.request.build_opener(_NoRedirects, urllib.request.ProxyHandler({}))


def fetch(url: str, timeout: float = 30) -> str | None:
    """The file's text, or None when the card has no file for that day (404). Anything else that isn't a complete
    answer in time raises (503: no card in the monitor)."""
    started = time.monotonic()
    try:
        with _opener.open(urllib.request.Request(url, method="GET"), timeout=timeout) as resp:
            raw = b""
            while chunk := resp.read1(65536):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    raise RuntimeError("the file is too large")
                if time.monotonic() - started > timeout:
                    raise TimeoutError("timed out")
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 404:
                return None
        raise RuntimeError("no SD card in the monitor" if exc.code == 503 else f"answered {exc.code}") from None
    return raw.decode("ascii", errors="replace")


def parse(text: str) -> dict[str, list[tuple[datetime, float | None]]]:
    """{column: [(time in UTC, value or None)]}. A blank value is None. A line that isn't exactly what the monitor
    writes (cut off, two run together) is skipped. ValueError when it isn't one of the monitor's files."""
    lines = text.split("\n")[:-1]  # the last line counts only once its end is written
    rows = csv.reader(line.rstrip("\r") for line in lines)
    header = next(rows, [])
    if header[:2] != ["local_time", "utc_offset"] or len(header) < 3:
        raise ValueError("not a temperature file")
    out: dict[str, list] = {name: [] for name in header[2:]}
    for row in rows:
        if len(row) != len(header) or not STAMP.match(row[0]) or not OFFSET.match(row[1]):
            continue
        if any(v and not NUMBER.match(v) for v in row[2:]):
            continue
        try:
            at = datetime.fromisoformat(row[0] + row[1]).astimezone(timezone.utc)
        except ValueError:
            continue
        for name, value in zip(header[2:], row[2:]):
            out[name].append((at, float(value) if value else None))
    for points in out.values():
        points.sort(key=lambda p: p[0])
    return out


def as_points(rows: list[tuple[datetime, float | None]]) -> list[tuple[datetime, float | None]]:
    """For agent.averages(), where a value holds until the next point: end each value after its own minute when
    the next line comes later than that, so a missing minute is never filled with the one before it."""
    out = []
    for i, (at, value) in enumerate(rows):
        out.append((at, value))
        if i + 1 == len(rows) or rows[i + 1][0] - at > LINE_COVERS:
            out.append((at + LINE_COVERS, None))
    return out
