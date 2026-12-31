"""Parsing and classification helpers of the protocol layer."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
from custom_components.dahua_arc.protocol import cgi, files, inventory, util
from custom_components.dahua_arc.protocol.models import Zone
from custom_components.dahua_arc.protocol.snapshot import SnapshotClient

ROOT = Path(__file__).resolve().parents[1]


# -- file download payloads -----------------------------------------------


def test_split_json_prefix_handles_escaped_quotes_and_nesting() -> None:
    meta = {"a": 'x"}y', "n": {"deep": [1, {"b": "\\"}]}}
    payload = json.dumps(meta).encode() + b"\xff\xd8JPEG"
    obj, rest = files.split_json_prefix(payload)
    assert obj == meta
    assert rest == b"\xff\xd8JPEG"


@pytest.mark.parametrize(
    "payload", [b"\xff\xd8raw", b"{not json}", b'{"open": "string', b"[1, 2]"]
)
def test_split_json_prefix_leaves_non_json_untouched(payload: bytes) -> None:
    assert files.split_json_prefix(payload) == (None, payload)


def test_jpeg_helpers() -> None:
    assert files.is_jpeg(b"\xff\xd8\xff\xe0data")
    assert not files.is_jpeg(b"\\xff\\xd8")  # the old literal bug
    assert not files.is_jpeg(b"\xff\xd8")
    jpeg, info = files.extract_embedded_jpeg(b"hdr\xff\xd8\xff\xe0body\xff\xd9tail")
    assert jpeg == b"\xff\xd8\xff\xe0body\xff\xd9"
    assert info["prefix_bytes"] == 3
    assert info["suffix_bytes"] == 4
    assert files.extract_embedded_jpeg(b"\xff\xd8\xff no end")[0] is None


def test_extract_download_length_scans_known_shapes() -> None:
    assert files.extract_download_length({"params": {"fileSize": "2048"}}) == 2048
    assert files.extract_download_length({"length": 0, "result": {"size": 5}}) == 5
    assert files.extract_download_length({"params": {}}) is None


# -- CGI -------------------------------------------------------------------


def test_cgi_decodes_utf8_names_and_falls_back_to_latin1() -> None:
    greek = "table.Alarm[0].Name=Σαλόνι\n".encode()
    assert cgi.decode_cgi_text(greek).endswith("Σαλόνι\n")
    assert cgi.decode_cgi_text(b"Caf\xe9") == "Café"


def test_parse_alarm_config() -> None:
    text = (
        "table.Alarm[0].Name=Kitchen Window\n"
        "table.Alarm[0].SenseMethod=MultiIOTransmitterP\n"
        "table.Alarm[12].Name=Zone13\n"
        "unrelated=1\n"
    )
    records = cgi.parse_alarm_config(text)
    assert records == {
        0: {"Name": "Kitchen Window", "SenseMethod": "MultiIOTransmitterP"},
        12: {"Name": "Zone13"},
    }
    with pytest.raises(RuntimeError, match="Unexpected CGI response"):
        cgi.parse_alarm_config("Error 401")


# -- Alarm[] classification --------------------------------------------------


def _cfg(**fields: str) -> dict[str, str]:
    base = {"Enable": "true", "Level1": "1", "Level2": "0", "Slot": "0"}
    return {**base, **fields}


def test_record_classification() -> None:
    placeholder = _cfg(
        Name="Zone12", SenseMethod="Default", Level1="-1", Level2="-1", Slot="-1"
    )
    assert not inventory.record_is_physical(placeholder)
    assert inventory.classify_alarm_record(placeholder) == "placeholder"
    assert inventory.classify_alarm_record(_cfg(SenseMethod="PIRCam")) == "motion"
    # Issue #71: ARD2631E-W2 curtain PIR reports SenseMethod=Curtain.
    assert inventory.classify_alarm_record(_cfg(SenseMethod="Curtain")) == "motion"
    # Issue #78: ARD2231-W2 dual-tech detector reports SenseMethod=DoubleMethod.
    assert (
        inventory.classify_alarm_record(
            _cfg(SenseMethod="DoubleMethod", Name="bureau", Level1="1", Level2="0")
        )
        == "motion"
    )
    # Issue #84: ARD323-W2 door contact reports SenseMethod=DoorMagnetism. The
    # protocol field must win over words in the user-editable name.
    for name in ("Bedroom", "Fireplace window"):
        assert (
            inventory.classify_alarm_record(
                _cfg(SenseMethod="DoorMagnetism", Name=name)
            )
            == "contact"
        )
    assert (
        inventory.classify_alarm_record(
            _cfg(SenseMethod="MultiIOTransmitterP", Level2="3")
        )
        == "multiio_input"
    )
    assert inventory.classify_alarm_record(_cfg(SenseMethod="AlarmBell")) == "siren"


def test_peripheral_detection_ignores_user_editable_names() -> None:
    keyfob = _cfg(SenseMethod="RemoteControl", Name="Front Door")
    assert inventory.record_is_peripheral_or_placeholder(keyfob)
    # A contact sensor renamed to something without "contact" is still an input.
    renamed = _cfg(SenseMethod="MagneticContact", Name="Anna")
    assert not inventory.record_is_peripheral_or_placeholder(renamed)
    board = _cfg(SenseMethod="MultiIOTransmitterP", Level2="0")
    assert inventory.record_is_peripheral_or_placeholder(board)
    wired = _cfg(SenseMethod="MultiIOTransmitterP", Level2="2")
    assert not inventory.record_is_peripheral_or_placeholder(wired)


def test_redaction_covers_credentials_contacts_and_network() -> None:
    raw = {
        "Name": "Kitchen",
        "SerialNo": "S1",
        "SN": "S2",
        "WifiPassword": "p",
        "User": {"Name": "owner"},
        "UserName": "owner",
        "PhoneNumber": "+30000",
        "EmailAddress": "a@example.invalid",
        "IPAddress": "198.51.100.1",
        "Latitude": 1.0,
        "AccessToken": "t",
        "OperatorInfo": {"Nick": "n"},
        "keepAliveInterval": 60,
        "list": [{"MAC": "00:11"}],
    }
    redacted = inventory.redact_sensitive(raw)
    assert redacted["Name"] == "Kitchen"
    assert redacted["keepAliveInterval"] == 60
    text = json.dumps(redacted)
    for secret in ("S1", "S2", '"p"', "owner", "+30000", "example", "198.51", "00:11"):
        assert secret not in text
    assert redacted["OperatorInfo"] == {"Nick": inventory.REDACTED}


def test_redaction_covers_client_addresses_and_encoded_password() -> None:
    raw = {
        key: "private"
        for key in ("NetClientAddr", "clientAddress", "OperatorName", "pwd")
    }
    assert set(inventory.redact_sensitive(raw).values()) == {inventory.REDACTED}


@pytest.mark.parametrize(
    "code",
    [
        "AreaArmModeChange",
        "GlobalAreaArmModeChange",
        "ArmingFailure",
        "GlobalArmingFailure",
    ],
)
def test_event_catalog_hides_who_armed_but_keeps_zone_names(code: str) -> None:
    catalog = inventory.EventCatalog()
    zones = [{"Index": 7, "Name": "Kitchen Window"}]
    armed = {"Code": code, "Data": {"Name": "Alex-HA", "Abnormal": zones}}
    catalog.observe(armed)
    catalog.observe({"Code": "AlarmLocal", "Data": {"Name": "Garden PIR"}})
    text = json.dumps(catalog.summary())
    assert "Alex" not in text
    assert "Kitchen Window" in text
    assert "Garden PIR" in text
    assert armed["Data"]["Name"] == "Alex-HA"  # the live event is untouched


def test_extract_radio_devices_links_repeater_children() -> None:
    records = {
        1: _cfg(SenseMethod="ProRepeater", Name="Repeater", Level1="1"),
        2: _cfg(SenseMethod="PIRCam", Name="Garden PIR", Level1="2"),
    }
    inv = {
        "candidate_configs": {
            "_AirFlyDeviceMap_": {
                "ok": True,
                "response": {
                    "params": {
                        "table": {
                            "DeviceInfo": [
                                {"ShotAddr": 1, "State": 1, "SN": "REP"},
                                {
                                    "ShotAddr": 2,
                                    "State": 1,
                                    "SN": "PIR",
                                    "ParentNodeId": "REP",
                                    "ModelName": "ARD1731",
                                },
                            ]
                        }
                    }
                },
            }
        }
    }
    devices = inventory.extract_radio_devices(inv, records, {2: "Garden"})
    assert devices[2].parent_level1 == 1
    assert devices[2].model == "ARD1731"
    assert devices[2].area_hint == "Garden"
    assert devices[2].device_key.startswith("radio:")
    assert "PIR" not in devices[2].device_key


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("ARA24-W2", "keyfob"),
        ("ara13-w2", "siren"),
        (" ARA43-W2 ", "repeater"),
        ("ARD1731-W2", None),
        ("ARD1233-W2", None),
        ("ARM9A4-W2", None),
        ("", None),
        (None, None),
    ],
)
def test_classify_radio_model(model: str | None, expected: str | None) -> None:
    assert inventory.classify_radio_model(model) == expected


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("ARD324-W2", "contact"),
        (" ard324-w2(868s) ", "contact"),
        ("ARD2631E-W2", None),
        ("ARA24-W2", None),
        (None, None),
    ],
)
def test_classify_detector_model(model: str | None, expected: str | None) -> None:
    assert inventory.classify_detector_model(model) == expected


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("ARD323-W2", True),
        ("ARD324-W2", True),
        ("ARD1233-W2", True),
        ("ARD1731-W2", True),
        (" ard2231-w2 ", True),
        ("ARA12-W2", True),
        ("ARA13-W2", True),
        ("ARK30T-W2", True),
        # These report a constant 0.
        ("ARM9A4-W2", False),
        ("ARA24-W2", False),
        ("ARA43-W2", False),
        (None, False),
    ],
)
def test_reports_temperature(model: str | None, expected: bool) -> None:
    device = inventory.RadioDeviceInfo(1, 0, "Device", "", "", model=model)
    assert device.reports_temperature is expected


def test_extract_temperatures_matches_by_serial_and_model() -> None:
    def device(level1: int, model: str, serial: str | None):
        return inventory.RadioDeviceInfo(
            level1, level1 - 1, "Same name", "", "", model=model, serial=serial
        )

    devices = {
        1: device(1, "ARD2631E-W2", "PIR"),
        2: device(2, "ARD324-W2", "DOOR"),
        3: device(3, "ARD324-W2", "BAD"),
        4: device(4, "ARD324-W2", None),
    }
    statuses = [
        "junk",
        {"SN": "DOOR", "Name": "Same name", "AmbientTemperature": 19.0},
        {"SN": "PIR", "Name": "Same name", "AmbientTemperature": 18.0},
        {"SN": "BAD", "AmbientTemperature": "n/a"},
        {"AmbientTemperature": 5.0},
    ]
    assert inventory.extract_temperatures(statuses, devices) == {2: 19.0}


def test_extract_temperatures_falls_back_to_a_unique_name() -> None:
    """A device map without serials still yields readings (#92)."""

    def device(level1: int, name: str, model: str, serial: str | None = None):
        return inventory.RadioDeviceInfo(
            level1, level1 - 1, name, "", "", model=model, serial=serial
        )

    devices = {
        1: device(1, "Front door ", "ARD323-W2"),
        2: device(2, "Hall", "ARD1233-W2"),
        3: device(3, "Shared device", "ARD323-W2"),
        4: device(4, "Shared device", "ARA24-W2"),
        5: device(5, "Shared row", "ARD323-W2"),
        6: device(6, "", "ARD323-W2"),
        7: device(7, "Taken", "ARD323-W2"),
        8: device(8, "Renamed", "ARD324-W2", "KNOWN"),
        9: device(9, "Has serial", "ARD324-W2", "OTHER"),
        10: device(10, "Repeater", "ARA43-W2"),
    }
    statuses = [
        {"SN": "A", "Name": "Front door", "AmbientTemperature": 18},
        {"Name": "Hall", "AmbientTemperature": 21},
        {"Name": "Shared device", "AmbientTemperature": 1},
        {"Name": "Shared row", "AmbientTemperature": 2},
        {"Name": "Shared row"},
        {"Name": "", "AmbientTemperature": 3},
        # Belongs to device 8 by serial, whatever its name says.
        {"SN": "KNOWN", "Name": "Taken", "AmbientTemperature": 20},
        # A device with a serial is never matched by name.
        {"SN": "B", "Name": "Has serial", "AmbientTemperature": 4},
        {"Name": "Repeater", "AmbientTemperature": 0},
    ]
    assert inventory.extract_temperatures(statuses, devices) == {
        1: 18.0,
        2: 21.0,
        8: 20.0,
    }


def test_radio_model_overrides_a_stale_pircam_row() -> None:
    """A re-paired key fob whose row still says PIRCam is not a motion sensor."""
    records = {
        0: _cfg(SenseMethod="PIRCam", Name="Keyfob01", Level1="1"),
        5: _cfg(SenseMethod="PIRCam", Name="Stairs PIR Camera", Level1="2"),
    }
    inv = {
        "candidate_configs": {
            "_AirFlyDeviceMap_": {
                "ok": True,
                "response": {
                    "params": {
                        "table": {
                            "DeviceInfo": [
                                {
                                    "ShotAddr": 1,
                                    "State": 1,
                                    "SN": "FOB",
                                    "ModelName": "ARA24-W2",
                                },
                                {
                                    "ShotAddr": 2,
                                    "State": 1,
                                    "SN": "CAM",
                                    "ModelName": "ARD1731-W2",
                                },
                            ]
                        }
                    }
                },
            }
        }
    }
    devices = inventory.extract_radio_devices(inv, records)
    assert devices[1].classification == "keyfob"
    assert devices[2].classification == "motion"

    zones = {
        idx: Zone(
            index=idx,
            name=cfg["Name"],
            sense_method="PIRCam",
            classification="motion",
            level1=int(cfg["Level1"]),
            level2=0,
        )
        for idx, cfg in records.items()
    }
    assert inventory.apply_radio_model_classes(zones, devices) == {0: "motion"}
    assert zones[0].classification == "keyfob"
    assert zones[5].classification == "motion"
    # Applying again is a no-op.
    assert inventory.apply_radio_model_classes(zones, devices) == {}

    assert inventory.record_is_peripheral_or_placeholder(records[0], "ARA24-W2")
    assert not inventory.record_is_peripheral_or_placeholder(records[0])
    assert not inventory.record_is_peripheral_or_placeholder(records[5], "ARD1731-W2")
    # A wired MultiIO input never inherits its board's model.
    wired = _cfg(SenseMethod="MultiIOTransmitter", Level1="3", Level2="10")
    assert not inventory.record_is_peripheral_or_placeholder(wired, "ARA24-W2")


def test_snapshot_parse_states() -> None:
    states = SnapshotClient.parse_states(
        {
            "result": True,
            "params": {
                "States": [
                    {"Index": 8, "AlarmState": "Alarm", "OnlineState": 1},
                    {"Index": 0},
                    "garbage",
                    {
                        "Index": 9,
                        "AlarmState": "Normal",
                        "SensorState": {"Tamper": 1, "LowPowerState": 0},
                    },
                ]
            },
        }
    )
    assert [(s["array_pos"], s["alarm_state"]) for s in states] == [(7, 1), (8, 5)]
    assert states[1]["tamper"] == 1
    with pytest.raises(RuntimeError, match="no States"):
        SnapshotClient.parse_states({"result": True, "params": {"States": []}})


def test_timestamps_are_timezone_aware() -> None:
    parsed = util.parse_timestamp(util.timestamp())
    assert isinstance(parsed, datetime)
    assert parsed.tzinfo is not None
    assert util.parse_timestamp(None) is None
    assert util.parse_timestamp("not a time") is None


def test_protocol_layer_does_not_import_home_assistant() -> None:
    """The protocol package must stay extractable into a standalone library."""
    code = (
        "import sys, types\n"
        "sys.modules['homeassistant'] = None\n"
        "root = sys.argv[1]\n"
        "for name, path in (('custom_components', 'custom_components'),"
        " ('custom_components.dahua_arc', 'custom_components/dahua_arc')):\n"
        "    mod = types.ModuleType(name); mod.__path__ = [f'{root}/{path}']\n"
        "    sys.modules[name] = mod\n"
        "import custom_components.dahua_arc.protocol.realtime\n"
        "import custom_components.dahua_arc.protocol.cgi\n"
        "import custom_components.dahua_arc.protocol.control\n"
        "import custom_components.dahua_arc.research.wpan\n"
        "import custom_components.dahua_arc.research.pircam\n"
        "import custom_components.dahua_arc.research.detector_test\n"
    )
    subprocess.run([sys.executable, "-c", code, str(ROOT)], check=True)


def test_structure_of_keeps_names_types_and_counts_only() -> None:
    value = {
        "users": [
            {"Name": "Alice", "Code": "1234", "Id": 1, "Areas": [0, 1, 2]},
            {"Name": "Bob", "Id": 2, "Flag": False},
        ],
        "Total": 2,
        "John Smith": "secret",
    }
    shape = inventory.structure_of(value)
    assert shape == {
        "users": {
            "<list>": 2,
            "<item>": {
                "Name": "str",
                "Code": "str",
                "Id": "int",
                "Areas": {"<list>": 3, "<item>": "int"},
                "Flag": "bool",
            },
        },
        "Total": "int",
        "<non-identifier key>": "str",
    }
    dumped = repr(shape)
    for leaked in ("Alice", "Bob", "1234", "secret", "John"):
        assert leaked not in dumped


def test_structure_of_handles_empty_mixed_and_deep_values() -> None:
    assert inventory.structure_of([]) == {"<list>": 0, "<item>": None}
    assert inventory.structure_of(None) == "null"
    assert inventory.structure_of([1, "a"]) == {"<list>": 2, "<item>": ["int", "str"]}
    deep: object = "leaf"
    for _ in range(10):
        deep = {"k": deep}
    assert "<max depth>" in repr(inventory.structure_of(deep))
    wide = {f"k{i}": i for i in range(80)}
    shape = inventory.structure_of(wide)
    assert len(shape) == 51
    assert shape["<more keys>"] == 30
