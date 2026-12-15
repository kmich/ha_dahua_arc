"""scripts/operator_probe.py against the in-process fake ARC."""

from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from tests.fake_arc import FakeArc

PASSWORD = "test-only-arc-password"
SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "operator_probe.py"

ALLOWED_READ_ONLY_CALLS = {
    "global.login",
    "AlarmUserManager.getUserInfoAll",
    "configManager.getConfig",
    "eventManager.attach",
    "global.keepAlive",
}


@pytest.fixture(scope="module")
def probe() -> ModuleType:
    spec = importlib.util.spec_from_file_location("operator_probe", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _arc_with_users() -> FakeArc:
    arc = FakeArc(
        password=PASSWORD,
        serial="ARC-SERIAL-999",
        inventory={
            "Alarm": [
                {
                    "Name": "Entrance Keypad",
                    "SenseMethod": "LEDKeypad",
                    "Level1": 1,
                    "Level2": 0,
                    "Slot": 0,
                }
            ],
            "AlarmSubSystem": [
                {
                    "Enable": True,
                    "AreaId": 1,
                    "Name": "Shop Floor",
                }
            ],
        },
    )
    arc.getters["AlarmUserManager.getUserInfoAll"] = lambda _params: {
        "Count": 3,
        "UserInfos": [
            {
                "Id": 2,
                "UserNumber": 1,
                "UserType": "Keypad",
                "Name": "Alice Staff",
                "Nickname": "Alice",
                "Password": "123456",
                "DuressPassword": "654321",
            },
            {
                "Id": 3,
                "UserNumber": 2,
                "UserType": "ICCard",
                "Name": "Bob Card",
                "Card": [{"Name": "Bob NFC", "CardNo": "AABBCCDD"}],
            },
            {
                "Id": 4,
                "UserNumber": 3,
                "UserType": "Mobile",
                "Name": "admin",
                "AssociatedUser": {
                    "Name": "+436641234567",
                    "Nickname": "Boss App",
                    "UserId": "99887766",
                },
            },
        ],
    }
    return arc


def _schedule_events(arc: FakeArc, events: list[dict[str, Any]]) -> None:
    def push_all() -> None:
        for ev in events:
            arc.push_event(ev)

    timer = threading.Timer(0.05, push_all)
    timer.daemon = True
    arc._timers.append(timer)
    timer.start()


def test_read_only_guards_reject_write_methods_and_unsafe_tables(
    probe: ModuleType,
) -> None:
    for method in (
        "AlarmRegion.setArmMode",
        "alarm.setArmMode",
        "configManager.setConfig",
        "LowRateWPAN.setAccessoryParam",
        "system.reboot",
    ):
        with pytest.raises(probe.ReadOnlyViolation, match="non-read-only"):
            probe.assert_read_only_call(method, {})

    with pytest.raises(probe.ReadOnlyViolation, match=r"configManager\.getConfig"):
        probe.assert_read_only_call("configManager.getConfig", {"name": "WiFi"})

    with pytest.raises(probe.ReadOnlyViolation, match="AlarmUserManager"):
        probe.assert_read_only_call("AlarmUserManager.getUserInfoAll", {"UserID": 1})

    with pytest.raises(probe.ReadOnlyViolation, match=r"eventManager\.attach"):
        probe.assert_read_only_call("eventManager.attach", {"codes": ["AlarmLocal"]})

    for bad_client in ("NetKeyboard", "Dahua3.0", "Other"):
        with pytest.raises(probe.ReadOnlyViolation):
            probe.check_client_type(bad_client)


def test_readonly_transport_rejects_write_table_before_network(
    probe: ModuleType,
) -> None:
    arc = _arc_with_users()
    transport = probe.ReadOnlyTransport("192.0.2.10", 5000)
    with arc.patch():
        with pytest.raises(probe.ReadOnlyViolation):
            transport.read_table("AlarmRegion.setArmMode", {"mode": "D"})
        with pytest.raises(probe.ReadOnlyViolation):
            transport.read_table("configManager.getConfig", {"name": "WiFi"})
        with pytest.raises(probe.ReadOnlyViolation):
            transport.login("admin", PASSWORD, "NetKeyboard")
    assert arc.calls == []
    assert arc.arm_requests == []


def test_probe_classifies_all_sources_without_leaking_pii(probe: ModuleType) -> None:
    arc = _arc_with_users()
    events = [
        {
            "Action": "Pulse",
            "Code": "AlarmInputSourceSignal",
            "Index": 5,
            "Data": {"Status": 1, "Name": "Front Door"},
        },
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "D",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "IsGlobal": False,
                "Name": "Entrance Keypad",
                "OperatorInfo": {"Name": "Alice Staff", "UserId": 2},
            },
        },
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "T",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "IsGlobal": False,
                "Name": "Entrance Keypad",
                "OperatorInfo": {"Name": "Bob NFC", "CardNo": "AABBCCDD"},
            },
        },
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "D",
                "Profile": "Auto",
                "TriggerMode": "Remote",
                "IsGlobal": False,
                "Name": "User01",
                "NetClientAddr": "127.0.0.1",
                "OperatorInfo": {
                    "Name": "+436641234567",
                    "Nickname": "Boss App",
                    "UserId": "99887766",
                },
            },
        },
        # Synthetic event carrying a secret equal to Password to prove Password is never indexed.
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "p1",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "IsGlobal": False,
                "Name": "Entrance Keypad",
                "OperatorInfo": {"Name": "123456"},
            },
        },
    ]
    args = probe.parse_args(
        [
            "--host",
            "192.0.2.10",
            "--user",
            "admin",
            "--listen",
            "3",
            "--max-events",
            "4",
        ]
    )
    lines: list[str] = []
    with arc.patch():
        try:
            _schedule_events(arc, events)
            report = probe.run_probe(args, PASSWORD, emit=lines.append)
        finally:
            arc.close_timers()

    assert report["read_only"] is True
    assert report["stopped_early"] is False
    assert set(arc.calls) <= ALLOWED_READ_ONLY_CALLS
    assert arc.arm_requests == []
    assert report["observed_event_codes"] == {
        "AlarmInputSourceSignal": 1,
        "AreaArmModeChange": 4,
    }
    assert report["reference_tables"]["alarm_users"]["ok"] is True
    assert report["reference_tables"]["alarm_users"]["count"] == 3
    assert report["reference_tables"]["alarm_devices"]["named_count"] == 1
    assert report["reference_tables"]["alarm_subsystems"]["named_count"] == 1

    rendered = json.dumps(report)
    for secret_or_pii in (
        "Alice Staff",
        "Alice",
        "Bob Card",
        "Bob NFC",
        "AABBCCDD",
        "Boss App",
        "+436641234567",
        "99887766",
        "Entrance Keypad",
        "Shop Floor",
        "Front Door",
        "123456",
        "654321",
        "127.0.0.1",
        "User01",
        PASSWORD,
        arc.serial,
    ):
        assert secret_or_pii not in rendered
        assert all(secret_or_pii not in line for line in lines)

    ev1, ev2, ev3, ev4 = report["arm_events"]

    assert ev1["trigger_mode"] == "Keypad"
    assert ev1["fields"]["Name"]["matches"] == ["Alarm[].Name(LEDKeypad)"]
    ev1_op = ev1["fields"]["OperatorInfo"]["keys"]
    assert ev1_op["Name"]["matches"] == ["AlarmUser[Keypad].Name"]
    assert "AlarmUser[Keypad].Id" in ev1_op["UserId"]["matches"]

    assert ev2["fields"]["Name"]["value_tag"] == ev1["fields"]["Name"]["value_tag"]
    ev2_op = ev2["fields"]["OperatorInfo"]["keys"]
    assert ev2_op["Name"]["matches"] == ["AlarmUser[ICCard].Card[].Name"]
    assert ev2_op["CardNo"]["shape"] == "hex_like"
    assert ev2_op["CardNo"]["matches"] == ["AlarmUser[ICCard].Card[].CardNo"]

    assert ev3["trigger_mode"] == "Remote"
    assert ev3["fields"]["NetClientAddr"]["shape"] == "ip_like"
    ev3_op = ev3["fields"]["OperatorInfo"]["keys"]
    assert ev3_op["Name"]["shape"] == "phone_like"
    assert ev3_op["Name"]["matches"] == ["AlarmUser[Mobile].AssociatedUser.Name"]
    assert ev3_op["Nickname"]["shape"] == "text"
    assert ev3_op["Nickname"]["matches"] == [
        "AlarmUser[Mobile].AssociatedUser.Nickname"
    ]
    assert ev3_op["UserId"]["matches"] == ["AlarmUser[Mobile].AssociatedUser.UserId"]

    assert ev4["fields"]["OperatorInfo"]["keys"]["Name"]["matches"] == []


def test_probe_tolerates_permission_denied_user_table(probe: ModuleType) -> None:
    arc = _arc_with_users()
    arc.getter_errors["AlarmUserManager.getUserInfoAll"] = lambda _params: 268894210
    args = probe.parse_args(
        [
            "--host",
            "192.0.2.10",
            "--user",
            "operator",
            "--listen",
            "2",
            "--max-events",
            "1",
        ]
    )
    events = [
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "D",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "IsGlobal": False,
                "OperatorInfo": {"Name": "Alice Staff"},
            },
        }
    ]
    with arc.patch():
        try:
            _schedule_events(arc, events)
            report = probe.run_probe(args, PASSWORD, emit=lambda _: None)
        finally:
            arc.close_timers()

    assert report["reference_tables"]["alarm_users"]["ok"] is False
    assert report["reference_tables"]["alarm_users"]["error_code"] == 268894210
    assert len(report["arm_events"]) == 1
    assert "Alice Staff" not in json.dumps(report)


def test_show_local_values_only_writes_to_local_emit(probe: ModuleType) -> None:
    arc = _arc_with_users()
    args = probe.parse_args(
        [
            "--host",
            "192.0.2.10",
            "--listen",
            "2",
            "--max-events",
            "1",
            "--show-local-values",
        ]
    )
    events = [
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "D",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "Name": "Entrance Keypad",
                "OperatorInfo": {"Name": "Alice Staff"},
            },
        }
    ]
    stdout_lines: list[str] = []
    local_lines: list[str] = []
    with arc.patch():
        try:
            _schedule_events(arc, events)
            report = probe.run_probe(
                args,
                PASSWORD,
                emit=stdout_lines.append,
                local_emit=local_lines.append,
            )
        finally:
            arc.close_timers()

    assert "Alice Staff" not in json.dumps(report)
    assert all("Alice Staff" not in line for line in stdout_lines)
    assert len(local_lines) == 1
    assert local_lines[0].startswith("[LOCAL ONLY - DO NOT POST]")
    assert "Alice Staff" in local_lines[0]


def test_keyboard_interrupt_stops_cleanly_and_keeps_events(
    probe: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    arc = _arc_with_users()
    args = probe.parse_args(["--host", "192.0.2.10", "--listen", "30"])

    orig_recv = probe.ReadOnlyTransport.recv_frame
    calls = 0

    def interrupted_recv(self: Any):
        nonlocal calls
        calls += 1
        if calls == 1:
            return orig_recv(self)
        raise KeyboardInterrupt

    monkeypatch.setattr(probe.ReadOnlyTransport, "recv_frame", interrupted_recv)
    events = [
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "T",
                "Profile": "Auto",
                "TriggerMode": "Keypad",
                "OperatorInfo": {"Name": "Alice Staff"},
            },
        }
    ]
    with arc.patch():
        try:
            _schedule_events(arc, events)
            report = probe.run_probe(args, PASSWORD, emit=lambda _: None)
        finally:
            arc.close_timers()

    assert report["stopped_early"] is True
    assert len(report["arm_events"]) == 1
    assert "Alice Staff" not in json.dumps(report)


def test_main_requires_password_and_writes_redacted_out(
    probe: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ARC_PASSWORD", raising=False)
    monkeypatch.setattr(probe.sys.stdin, "isatty", lambda: False)
    assert probe.main(["--host", "192.0.2.10"]) == 2
    assert "ARC_PASSWORD" in capsys.readouterr().out

    arc = _arc_with_users()
    out_file = tmp_path / "operator_report.json"
    monkeypatch.setenv("ARC_PASSWORD", PASSWORD)
    events = [
        {
            "Action": "Pulse",
            "Code": "AreaArmModeChange",
            "Index": 0,
            "Data": {
                "Mode": "D",
                "Profile": "Auto",
                "TriggerMode": "Remote",
                "OperatorInfo": {"Nickname": "Boss App", "UserId": "99887766"},
            },
        }
    ]
    with arc.patch():
        try:
            _schedule_events(arc, events)
            rc = probe.main(
                [
                    "--host",
                    "192.0.2.10",
                    "--listen",
                    "3",
                    "--max-events",
                    "1",
                    "--out",
                    str(out_file),
                ]
            )
        finally:
            arc.close_timers()

    assert rc == 0
    written = out_file.read_text(encoding="utf-8")
    assert "Boss App" not in written
    assert "99887766" not in written
    parsed = json.loads(written)
    assert parsed["read_only"] is True
    assert len(parsed["arm_events"]) == 1


def test_capture_other_events_records_redacted_motion_shape(
    probe: ModuleType,
) -> None:
    arc = _arc_with_users()
    events = [
        {
            "Action": "Start",
            "Code": "WPANMotionDetect",
            "Index": 7,
            "Data": {
                "Zone": 2,
                "Active": True,
                "Name": "Alice Staff",
                "SerialNo": "SN123456789012345",
                "Big": 1234567,
            },
        },
    ]
    args = probe.parse_args(
        ["--host", "192.0.2.10", "--listen", "2", "--capture-other-events"]
    )
    with arc.patch():
        try:
            _schedule_events(arc, events)
            report = probe.run_probe(args, PASSWORD, emit=lambda _: None)
        finally:
            arc.close_timers()

    assert set(arc.calls) <= ALLOWED_READ_ONLY_CALLS
    assert arc.arm_requests == []
    (event,) = report["other_events"]
    assert event["code"] == "WPANMotionDetect"
    assert event["action"] == "Start"
    assert event["index"] == 7
    assert event["small_values"] == {"Active": True, "Zone": 2}
    rendered = json.dumps(report)
    for pii in ("Alice Staff", "SN123456789012345", "1234567"):
        assert pii not in rendered


def test_other_events_absent_without_flag(probe: ModuleType) -> None:
    arc = _arc_with_users()
    args = probe.parse_args(["--host", "192.0.2.10", "--listen", "1"])
    with arc.patch():
        try:
            report = probe.run_probe(args, PASSWORD, emit=lambda _: None)
        finally:
            arc.close_timers()
    assert "other_events" not in report
