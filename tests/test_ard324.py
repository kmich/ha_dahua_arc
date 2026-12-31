"""ARD324-W2 (#76) and ARD323-W2 (#90, #92) door detectors."""

from __future__ import annotations

from unittest.mock import patch

from custom_components.dahua_arc.hub import ArcHub
from tests.fake_arc import FakeArc
from tests.test_hub_end_to_end import _wait

DOOR = 2
STATUS_METHOD = "LowRateWPAN.getAccessoryStatus"
# Row as reported by an ARC3800H-FW2, reduced to the relevant fields.
RECORDS = {
    DOOR: {
        "Name": "Porta",
        "Enable": "true",
        "SenseMethod": "ShockSensor",
        "SensorType": "NO",
        "DefenceAreaType": "Intime",
        "Level1": "3",
        "Level2": "0",
        "Slot": "7",
    }
}


def _arc(model: str = "ARD324-W2", serial: str | None = "DOOR-SN") -> FakeArc:
    return FakeArc(
        snapshot=[
            {
                "Index": DOOR + 1,
                "AlarmState": "Normal",
                "OnlineState": 1,
                "SensorState": {"Tamper": 0, "LowPowerState": 0},
            }
        ],
        inventory={
            "_AirFlyDeviceMap_": {
                "DeviceInfo": [
                    {"ShotAddr": 3, "State": 1, "SN": serial, "ModelName": model}
                ]
            }
        },
    )


def _hub(resync: float = 3600) -> ArcHub:
    return ArcHub("192.0.2.10", 80, 5000, "admin", "test-only", resync)


def _cgi(records=RECORDS):
    return patch(
        "custom_components.dahua_arc.hub.fetch_alarm_config",
        return_value={idx: dict(cfg) for idx, cfg in records.items()},
    )


def test_contact_follows_events_and_temperature_is_refreshed() -> None:
    arc = _arc()
    reading = {"value": 19.0}
    arc.getters[STATUS_METHOD] = lambda params: {
        "Status": [{"SN": "DOOR-SN", "AmbientTemperature": reading["value"]}]
    }
    hub = _hub()
    with _cgi(), arc.patch():
        try:
            hub.start()
            assert set(hub.primary_zones) == {DOOR}
            assert hub.zones[DOOR].classification == "contact"
            assert hub.temperatures == {3: 19.0}

            for action, active in (("Start", True), ("Stop", False)):
                arc.push_event(
                    {
                        "Code": "AlarmInputSourceSignal",
                        "Index": DOOR,
                        "Action": action,
                        "Data": {"SenseMethod": "ShockSensor", "Model": "ARD324-W2"},
                    }
                )
                assert _wait(lambda want=active: hub.zones[DOOR].active is want)

            assert hub.radio_devices[3].reports_shock_and_tilt
            for code, flag in (("ShockAlarm", "shock"), ("TiltAlarm", "tilt")):
                for action in ("Start", "Stop"):
                    arc.push_event({"Code": code, "Index": DOOR, "Action": action})
                assert _wait(lambda flag=flag: getattr(hub.zones[DOOR], flag))
            assert hub.zones[DOOR].active is False

            sessions = hub.snapshot_client.connection_attempts
            reading["value"] = 21.5
            hub.refresh_temperatures()
            assert hub.temperatures == {3: 21.5}
            assert hub.diagnostics()["radio_devices"][3]["temperature"] == 21.5
            # A refused read clears the value and keeps the session open.
            del arc.getters[STATUS_METHOD]
            hub.refresh_temperatures()
            assert hub.temperatures == {}
            assert hub.snapshot_client.connection_attempts == sessions
        finally:
            hub.stop()


def test_periodic_resync_refreshes_temperature() -> None:
    arc = _arc()
    reading = {"value": 19.0}
    arc.getters[STATUS_METHOD] = lambda params: {
        "Status": [{"SN": "DOOR-SN", "AmbientTemperature": reading["value"]}]
    }
    hub = _hub(resync=0.05)
    with _cgi(), arc.patch():
        try:
            hub.start()
            reading["value"] = 20.0
            assert _wait(lambda: hub.temperatures == {3: 20.0})
        finally:
            hub.stop()


def test_ard323_contact_reports_temperature() -> None:
    arc = _arc(model="ARD323-W2")
    arc.getters[STATUS_METHOD] = lambda params: {
        "Status": [{"SN": "DOOR-SN", "AmbientTemperature": 27}]
    }
    hub = _hub()
    records = {DOOR: {**RECORDS[DOOR], "SenseMethod": "DoorMagnetism"}}
    with _cgi(records), arc.patch():
        try:
            hub.start()
            assert hub.zones[DOOR].classification == "contact"
            assert hub.temperatures == {3: 27.0}
            assert not hub.radio_devices[3].reports_shock_and_tilt
        finally:
            hub.stop()


def test_temperature_without_a_serial_in_the_device_map() -> None:
    """An ARC3000H may supply no serials; device identity must not change (#92)."""
    arc = _arc(model="ARD323-W2", serial=None)
    arc.getters[STATUS_METHOD] = lambda params: {
        "Status": [{"SN": "DOOR-SN", "Name": "Porta", "AmbientTemperature": 18}]
    }
    hub = _hub()
    with _cgi(), arc.patch():
        try:
            hub.start()
            assert hub.temperatures == {3: 18.0}
            assert hub.radio_devices[3].serial is None
            assert hub.radio_devices[3].device_key == "radio:level1-3"
        finally:
            hub.stop()


def test_other_shock_sensor_model_is_left_alone() -> None:
    arc = _arc(model="ARD999-W2")
    hub = _hub()
    with _cgi(), arc.patch():
        try:
            hub.start()
            assert hub.primary_zones == {}
            assert hub.temperatures == {}
            assert STATUS_METHOD not in arc.calls
            assert not hub.radio_devices[3].reports_shock_and_tilt
        finally:
            hub.stop()
