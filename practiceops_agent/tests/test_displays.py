"""The fridge and freezer display loop: settings, steadying the reads and the sensors it sets in Home Assistant."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"


def test_boxes_and_units_can_be_changed_in_the_configuration_tab():
    camera, displays = agent.display_settings({})
    assert camera == "camera.vaccine_clear" and displays["fridge"]["unit"] == "C" and displays["freezer"]["unit"] == "F"
    camera, displays = agent.display_settings({"display_camera": "camera.other", "fridge_display_box": "0.1,0.2,0.3,0.4",
                                               "freezer_display_box": "nonsense", "freezer_display_unit": "C"})
    assert camera == "camera.other" and displays["fridge"]["box"] == (0.1, 0.2, 0.3, 0.4)
    assert displays["freezer"]["box"] == agent.DISPLAYS["freezer"]["box"] and displays["freezer"]["unit"] == "C"
    assert agent.parse_box("0.5,0.5,0.4,0.6") is None and agent.parse_box("0,0,1,1") == (0, 0, 1, 1)


def test_each_display_finds_its_own_probe():
    sensors = {"sensor.vaccine_temps_vaccine_fridge_temperature": {"name": "Vaccine fridge temperature"},
               "sensor.vaccine_temps_vaccine_freezer_temperature": {"name": "Vaccine freezer temperature"}}
    assert agent.probe_for("fridge", sensors) == "sensor.vaccine_temps_vaccine_fridge_temperature"
    assert agent.probe_for("freezer", sensors) == "sensor.vaccine_temps_vaccine_freezer_temperature"
    assert agent.probe_for("fridge", {}) is None


def test_own_sensors_are_never_sent_to_practiceops_as_probes():
    ha = agent.HomeAssistant("t")
    states = [{"entity_id": "sensor.practiceops_fridge_display",
               "attributes": {"device_class": "temperature", "friendly_name": "Fridge display temperature"}},
              {"entity_id": "sensor.vaccine_fridge", "attributes": {"device_class": "temperature",
                                                                     "unit_of_measurement": "°F"}}]
    assert list(ha.temperature_sensors(states)) == ["sensor.vaccine_fridge"]


def test_a_new_number_needs_two_reads_and_a_blocked_view_goes_unavailable():
    t = agent.DisplayTracker()
    assert t.update("fridge", 5.0, 0) is None  # one read isn't enough
    assert t.update("fridge", 5.0, 60) == 5.0
    assert t.update("fridge", 9.0, 120) == 5.0  # a stray read doesn't change it
    assert t.update("fridge", None, 180) == 5.0  # someone in front of the fridge: keep the last value a while
    assert t.update("fridge", 6.0, 240) == 5.0
    assert t.update("fridge", 6.0, 300) == 6.0
    assert t.update("fridge", None, 300 + agent.DISPLAY_STALE_SECONDS + 1) is None


def test_display_check_needs_a_lasting_difference():
    t = agent.DisplayTracker()
    assert not t.mismatch("fridge", 3.5, 0)
    assert not t.mismatch("fridge", 3.5, agent.DISPLAY_MISMATCH_SECONDS - 1)
    assert t.mismatch("fridge", -3.5, agent.DISPLAY_MISMATCH_SECONDS)
    assert not t.mismatch("fridge", 1.0, agent.DISPLAY_MISMATCH_SECONDS + 60)  # back together: clear at once
    assert not t.mismatch("fridge", None, 0)


class FakeHA(agent.HomeAssistant):
    def __init__(self, picture: bytes | None, probes: dict):
        super().__init__("t")
        self._picture, self._probes, self.states = picture, probes, {}

    def picture(self, entity_id, width=agent.CAMERA_WIDTH):
        assert width is None  # the displays need the full-size picture
        return self._picture

    def get(self, path):
        entity = path.rsplit("/", 1)[1]
        value, unit = self._probes[entity]
        return {"state": str(value), "attributes": {"unit_of_measurement": unit}}

    def set_state(self, entity_id, state, attributes):
        self.states[entity_id] = (state, attributes)


def _agent(ha):
    a = agent.Agent.__new__(agent.Agent)
    a.ha, a.options = ha, {}
    return a


def test_display_step_sets_the_sensors_and_the_check():
    pytest.importorskip("PIL")
    from io import BytesIO

    from PIL import Image

    # A picture with the real freezer display where the freezer box is and the fridge display in the fridge box.
    big = Image.new("RGB", (3840, 2160))
    for key, name in (("freezer", "freezer_display.jpg"), ("fridge", "fridge_display.jpg")):
        part = Image.open(FIXTURES / name)
        l, t, r, b = [int(v * s) for v, s in zip(agent.DISPLAYS[key]["box"], (3840, 2160) * 2)]
        big.paste(part.resize((r - l, b - t)), (l, t))
    buf = BytesIO()
    big.save(buf, "JPEG", quality=92)
    probes = {"sensor.fridge_probe": (41.0, "°F"), "sensor.freezer_probe": (-22.0, "°C")}
    ha = FakeHA(buf.getvalue(), probes)
    a, tracker = _agent(ha), agent.DisplayTracker()
    links = {"fridge": "sensor.fridge_probe", "freezer": "sensor.freezer_probe"}
    camera, displays = agent.display_settings({})
    a.display_step(camera, displays, tracker, links, 0)
    assert ha.states["sensor.practiceops_fridge_display"][0] == "unavailable"  # the first read only
    values = a.display_step(camera, displays, tracker, links, 60)
    assert values["fridge"] == 8.0 and values["freezer"] == -9.0
    state, attrs = ha.states["sensor.practiceops_fridge_display"]
    assert state == 8.0 and attrs["unit_of_measurement"] == "°C" and attrs["device_class"] == "temperature"
    assert attrs["probe"] == "sensor.fridge_probe" and attrs["probe_difference_c"] == 3.0  # 8 °C vs 41 °F (5 °C)
    assert ha.states["sensor.practiceops_freezer_display"][1]["probe_difference_c"] == -0.8  # -9 °F vs -22 °C
    assert ha.states["binary_sensor.practiceops_display_check"][0] == "off"  # 3.0 is not more than 3


def test_no_picture_means_unavailable_not_a_guess():
    ha = FakeHA(None, {})
    values = _agent(ha).display_step("camera.x", agent.display_settings({})[1], agent.DisplayTracker(), {}, 0)
    assert values["fridge"] is None and ha.states["sensor.practiceops_fridge_display"][0] == "unavailable"
