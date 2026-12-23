"""Filling temperature gaps from the monitor's SD card: the file format, the address check, and that nothing changes
without an address. All readings are made up."""
import json
import sys
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402
import sd_log  # noqa: E402

UTC = timezone.utc
FRIDGE, FREEZER = "sensor.vaccine_temperatures_vaccine_fridge_temperature", "sensor.vaccine_temperatures_vaccine_freezer_temperature"
STATES = [{"entity_id": e, "state": "5", "attributes": {"device_class": "temperature", "unit_of_measurement": "°C",
                                                        "friendly_name": n}}
          for e, n in ((FRIDGE, "Vaccine fridge temperature"), (FREEZER, "Vaccine freezer temperature"))]
URL = "http://192.168.1.77"


# ---------------------------------------------------------------- the file

def test_parses_what_the_monitor_writes_on_the_day_the_clocks_change():
    got = sd_log.parse("local_time,utc_offset,fridge_c,freezer_c\n"
                       "2026-11-01 01:59:00,-04:00,4.12,-20.50\n"
                       "2026-11-01 01:00:00,-05:00,,-20.25\n"
                       "2026-11-01 01:01:00,-05:00,4.20,\n")
    t = [datetime(2026, 11, 1, 5, 59, tzinfo=UTC), datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
         datetime(2026, 11, 1, 6, 1, tzinfo=UTC)]
    assert got == {"fridge_c": [(t[0], 4.12), (t[1], None), (t[2], 4.2)],
                   "freezer_c": [(t[0], -20.5), (t[1], -20.25), (t[2], None)]}


def test_lines_cut_off_by_a_power_cut_are_skipped():
    head = "local_time,utc_offset,fridge_c,freezer_c\n"
    good = "2026-11-03 08:00:00,-05:00,4.00,-20.00\n"
    for bad in ("2026-11-03 08:01:00,-05:00,4.10,-18.52",       # no line end: may be cut
                "2026-11-03 08:01:00,-05:00,4.10,-1\n",         # "-18.52" cut short
                "2026-11-03 08:01:00,-05:00,4.1\n",
                "2026-11-03 08:01:00,-05:00,4.10,-18.52026-11-03 08:05:00,-05:00,4.00,-20.00\n",  # two run together
                "2026-13-03 08:01:00,-05:00,4.10,-18.52\n",
                "2026-11-03 08:01:00,-05:00,nan,inf\n"):
        assert len(sd_log.parse(head + good + bad)["freezer_c"]) == 1, bad
    for other in ("", "<html>login</html>\n", "a,b,c\n1,2,3\n"):
        with pytest.raises(ValueError):
            sd_log.parse(other)


def test_missing_minutes_are_not_filled_with_the_one_before():
    t0 = datetime(2026, 11, 3, 13, 0, tzinfo=UTC)
    rows = lambda *minutes: [(t0 + timedelta(minutes=m), 4.0 + m) for m in minutes]  # noqa: E731
    fill = lambda r: agent.averages(sd_log.as_points(r), t0, t0 + timedelta(minutes=5))  # noqa: E731
    assert fill(rows(0, 1, 4)) == [(t0 + timedelta(minutes=2.5), 5.67)]  # 3 of 5 minutes
    assert fill(rows(0, 1)) == [] == fill(rows(0, 4)) == fill([])        # 2 of 5: stays empty
    assert fill([(t, None) for t, _ in rows(0, 1, 2, 3, 4)]) == []       # the probe didn't answer


@pytest.mark.parametrize("base", [URL, URL + "/", "http://192.168.1.77:8080", "https://10.0.0.5", "http://vaccine-temps.local",
                                  " http://Vaccine-Temps.local/ "])
def test_an_office_address_is_accepted(base):
    url = sd_log.day_url(base, date(2026, 11, 3))
    assert url.endswith("/sdlog/2026-11-03.csv") and url.count("/sdlog") == 1


@pytest.mark.parametrize("base", ["http://8.8.8.8", "http://example.com", "http://user:pw@192.168.1.77", "http://192.168.1.77/x",
                                  "http://192.168.1.77?a=1", "http://192.168.1.77#x", "ftp://192.168.1.77", "192.168.1.77",
                                  "file:///etc/passwd", "http://192.168.1.77\\@example.com", "http://example.com\\.local",
                                  "http://192.168.1.77:99999", "http://", ""])
def test_any_other_address_is_refused(base):
    with pytest.raises(ValueError):
        sd_log.day_url(base, date(2026, 11, 3))


@pytest.fixture
def server():
    answers, asked = {}, []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            status, body, headers = answers.get(self.path, (404, b"No readings for that day.", {}))
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", answers, asked
    httpd.shutdown()
    httpd.server_close()


def test_fetch_answers(server):
    base, answers, asked = server
    answers["/ok"] = (200, b"local_time\n", {})
    answers["/none"] = (503, b"No SD card in the vaccine temperature monitor.", {})
    answers["/away"] = (302, b"", {"Location": base + "/ok"})
    answers["/big"] = (200, b"x" * (sd_log.MAX_BYTES + 1), {})
    assert sd_log.fetch(base + "/ok") == "local_time\n"
    assert sd_log.fetch(base + "/missing") is None
    with pytest.raises(RuntimeError, match="no SD card"):
        sd_log.fetch(base + "/none")
    asked.clear()
    with pytest.raises(RuntimeError, match="302"):
        sd_log.fetch(base + "/away")
    assert asked == ["/away"]  # not followed
    with pytest.raises(RuntimeError, match="too large"):
        sd_log.fetch(base + "/big")


# ---------------------------------------------------------------- the agent

class HA:
    def __init__(self):
        self.points = {}

    def get(self, path):
        return STATES

    temperature_sensors = agent.HomeAssistant.temperature_sensors

    def history(self, entities, start, end):
        return {e: p for e, p in self.points.items() if e in entities}


class Ops:
    def __init__(self):
        self.batches, self.fail = [], False

    def call(self, path, body=None, timeout=120):
        if path == "/stock/temperatures/ingest":
            if self.fail and any("SD" in str(r) or r["value"] == 6.5 for r in body["readings"]):
                raise RuntimeError("PracticeOps answered 502")
            self.batches.append(body["readings"])
        return {}


NOW = datetime(2026, 11, 3, 15, 0, 20, tzinfo=UTC)  # Tuesday 10:00 in the office


@pytest.fixture
def make(monkeypatch, tmp_path):
    """An agent at NOW whose fridge probe was unavailable from 9:10 to 9:20; the freezer never was."""
    clock = {"now": NOW}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"].astimezone(tz)

    monkeypatch.setattr(agent, "datetime", Clock)
    monkeypatch.setattr(agent, "STATE_FILE", str(tmp_path / "state.json"))
    lines, fetched = [], []
    monkeypatch.setattr(agent, "log", lines.append)

    def build(options, until=NOW - timedelta(hours=1, seconds=20)):
        a = agent.Agent.__new__(agent.Agent)
        a.options, a.state = options, {"salt": "x", "temps_until": until.isoformat()}
        a.always, a.temps_always = False, bool(options.get("temperatures_around_the_clock"))
        a.ha, a.ops = HA(), Ops()
        start = until - timedelta(hours=1)
        a.ha.points = {FRIDGE: [(start, 5.0), (gap(10), None), (gap(20), 5.5)], FREEZER: [(start, -20.0)]}
        a.lines, a.clock, a.fetched = lines, clock, fetched
        return a

    def card(text):
        def fetch(url, timeout=30):
            fetched.append(url)
            if isinstance(text, Exception):
                raise text
            return text
        monkeypatch.setattr(sd_log, "fetch", fetch)

    build.card = card
    return build


def gap(minutes):
    return datetime(2026, 11, 3, 14, minutes, tzinfo=UTC)


def file(value="6.50", minutes=range(60)):
    return "local_time,utc_offset,fridge_c,freezer_c\n" + "".join(
        f"2026-11-03 09:{m:02d}:00,-05:00,{value},-20.00\n" for m in minutes)


def run(a):
    assert a.temperatures(STATES) == agent.TEMPS_EVERY_SECONDS
    return a


def test_without_an_address_nothing_changes(make):
    make.card(AssertionError("must not be called"))
    a = run(make({}))
    b = run(make({"sd_log_url": ""}))
    for x in (a, b):
        assert x.fetched == [] and set(x.state) == {"salt", "temps_until"} and len(x.ops.batches) == 1
        assert len(x.ops.batches[0]) == 22 and x.lines[-1].startswith("Temperatures: sent 22")  # 12 + 12 less the gap
        assert json.loads(Path(agent.STATE_FILE).read_text()) == x.state


def test_a_gap_is_filled_after_the_regular_readings(make):
    make.card(file())
    a = run(make({"sd_log_url": URL}))
    assert a.fetched == [URL + "/sdlog/2026-11-03.csv"] and len(a.ops.batches) == 2
    assert a.ops.batches[1] == [
        {"source_key": FRIDGE, "value": 6.5, "unit": "C", "name": "Vaccine fridge temperature",
         "at": (gap(m) + timedelta(minutes=2, seconds=30)).isoformat()} for m in (10, 15)]
    assert a.state["sd_gaps"] == {FRIDGE: []}
    sent = {r["at"] for r in a.ops.batches[0] if r["source_key"] == FRIDGE}
    assert not sent & {r["at"] for r in a.ops.batches[1]}  # only empty stretches
    a.clock["now"] = NOW + timedelta(minutes=5)
    run(a)
    assert len(a.fetched) == 1  # nothing left to fill


def test_a_gap_that_is_still_going_on_waits_for_a_good_reading(make):
    make.card(file(minutes=range(60)))
    a = make({"sd_log_url": URL})
    a.ha.points[FRIDGE] = [(gap(0) - timedelta(hours=1), 5.0), (gap(50), None)]
    run(a)
    assert a.fetched == [] and a.state["sd_gaps"] == {FRIDGE: [[gap(50).isoformat(), "2026-11-03T15:00:00+00:00"]]}
    a.clock["now"] = NOW + timedelta(minutes=5)   # still out: joined into one stretch
    run(a)
    assert a.fetched == [] and a.state["sd_gaps"][FRIDGE] == [[gap(50).isoformat(), "2026-11-03T15:05:00+00:00"]]
    a.ha.points[FRIDGE].append((NOW + timedelta(minutes=4), 5.1))
    a.clock["now"] = NOW + timedelta(minutes=11)
    run(a)
    assert [r["at"] for r in a.ops.batches[-1]] == [(gap(m) + timedelta(minutes=2.5)).isoformat() for m in (50, 55)]


def test_a_sensor_with_no_history_counts_as_missing(make):
    make.card(file())
    a = make({"sd_log_url": URL})
    del a.ha.points[FRIDGE]
    run(a)
    assert a.fetched == [] and a.state["sd_gaps"][FRIDGE] == [[gap(0).isoformat(), "2026-11-03T15:00:00+00:00"]]


def test_gaps_are_filled_in_office_hours_only(make):
    make.card(file())
    a = make({"sd_log_url": URL, "temperatures_around_the_clock": True})
    evening = datetime(2026, 11, 3, 23, 0, 20, tzinfo=UTC)
    a.clock["now"] = evening
    run(a)
    assert a.fetched == [] and a.state["sd_gaps"][FRIDGE] and len(a.ops.batches) == 1
    a.clock["now"] = datetime(2026, 11, 4, 13, 0, 20, tzinfo=UTC)
    run(a)
    assert len(a.fetched) == 1 and a.state["sd_gaps"][FRIDGE] == []


@pytest.mark.parametrize("answer", [RuntimeError("no SD card in the monitor"), TimeoutError("timed out"), "<html>\n",
                                    "local_time,utc_offset,other\n"])
def test_a_card_that_cant_be_read_changes_nothing_and_is_logged_once(make, answer):
    make.card(answer)
    a = run(make({"sd_log_url": URL}))
    kept = [[gap(10).isoformat(), gap(20).isoformat()]]
    assert a.state["sd_gaps"][FRIDGE] == kept and a.state["temps_until"] == "2026-11-03T15:00:00+00:00"
    assert len(a.ops.batches) == 1 and len(a.ops.batches[0]) == 22
    a.clock["now"] = NOW + timedelta(minutes=5)
    run(a)
    assert len(a.fetched) == 2 and a.state["sd_gaps"][FRIDGE] == kept and len(a.ops.batches) == 2
    assert sum("SD card" in x for x in a.lines) == 1


def test_a_wrong_address_is_never_called(make):
    make.card(file())
    a = run(make({"sd_log_url": "http://example.com"}))
    assert a.fetched == [] and len(a.ops.batches) == 1 and "office network" in a.lines[-1]


def test_a_failed_send_keeps_the_gap(make):
    make.card(file())
    a = make({"sd_log_url": URL})
    a.ops.fail = True
    run(a)
    assert len(a.state["sd_gaps"][FRIDGE]) == 1 and a.state["temps_until"] == "2026-11-03T15:00:00+00:00"
    a.ops.fail = False
    a.clock["now"] = NOW + timedelta(minutes=5)
    run(a)
    assert a.state["sd_gaps"][FRIDGE] == [] and [r["value"] for r in a.ops.batches[-1]] == [6.5, 6.5]


def test_a_day_the_card_has_no_file_for_is_dropped_and_blank_minutes_stay_blank(make):
    make.card(None)
    a = run(make({"sd_log_url": URL}))
    assert a.state["sd_gaps"][FRIDGE] == [] and len(a.ops.batches) == 1
    make.card(file(value=""))
    b = run(make({"sd_log_url": URL}))
    assert b.state["sd_gaps"][FRIDGE] == [] and len(b.ops.batches) == 1


def test_gaps_older_than_seven_days_are_dropped_and_the_rest_survive_a_restart(make):
    make.card(RuntimeError("no SD card in the monitor"))
    a = make({"sd_log_url": URL})
    old = NOW - timedelta(days=7, hours=1, seconds=20)
    a.state["sd_gaps"] = {FRIDGE: [[old.isoformat(), (old + timedelta(minutes=30)).isoformat()]]}
    run(a)
    kept = {FRIDGE: [[gap(10).isoformat(), gap(20).isoformat()]]}
    assert a.state["sd_gaps"] == kept and agent.load_state()["sd_gaps"] == kept
    assert not any(k.startswith("_") for k in agent.load_state())


def test_a_gap_over_midnight_reads_both_days(make):
    a = make({"sd_log_url": URL})
    asked = []
    make.card(None)
    day_url = sd_log.day_url
    a.clock["now"] = datetime(2026, 11, 4, 13, 0, 20, tzinfo=UTC)
    midnight = datetime(2026, 11, 4, 5, 0, tzinfo=UTC)
    a.ha.points[FRIDGE] = [(gap(0), 5.0), (midnight - timedelta(minutes=10), None), (midnight + timedelta(minutes=10), 5.0)]
    run(a)
    asked = a.fetched
    assert asked == [day_url(URL, date(2026, 11, 3)), day_url(URL, date(2026, 11, 4))]


def test_two_fridge_sensors_are_never_guessed_between(make):
    make.card(file())
    a = make({"sd_log_url": URL})
    other = {"entity_id": "sensor.break_room_fridge", "state": "5",
             "attributes": {"device_class": "temperature", "friendly_name": "Break room fridge"}}
    a.temperatures([*STATES, other])
    assert a.fetched == [] and a.state["sd_gaps"] == {} and any("more than one fridge" in x for x in a.lines)


def test_a_damaged_state_never_holds_back_the_temperatures(make):
    make.card(file())
    a = make({"sd_log_url": URL})
    a.state["sd_gaps"] = {FRIDGE: [["nonsense"]]}
    run(a)
    assert a.state["temps_until"] == "2026-11-03T15:00:00+00:00" and "sd_gaps" not in a.state


def test_a_damaged_day_file_only_leaves_its_own_day_empty(make, monkeypatch):
    make.card(file())
    a = make({"sd_log_url": URL})
    bad = [gap(0) - timedelta(days=1), gap(10) - timedelta(days=1)]
    a.state["sd_gaps"] = {FRIDGE: [[t.isoformat() for t in bad]]}
    monkeypatch.setattr(sd_log, "fetch", lambda url, timeout=30: "" if "2026-11-02" in url else file())
    run(a)
    assert len(a.ops.batches) == 2 and a.ops.batches[1][0]["at"].startswith("2026-11-03")
    assert a.state["sd_gaps"][FRIDGE] == [[t.isoformat() for t in bad]]  # kept, and the reason is logged once
    run(a)
    assert sum("2026-11-02" in line for line in a.lines) == 1
