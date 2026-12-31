"""Read-only Dahua ARC discovery and inventory helpers.

The production state path intentionally remains conservative.  This module is
used to learn the complete ARC object model without silently discarding
non-MultiIO devices.  It performs only read-only RPC calls and records all
realtime event codes observed by the integration.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import Counter, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from ..vendor.dahua import DHIPTransport
from .models import Zone
from .util import bool_value, safe_int, timestamp

_LOGGER = logging.getLogger(__name__)

CONFIG_MEMBER_METHOD = "configManager.getMemberNames"
CONFIG_GET_METHOD = "configManager.getConfig"
CHANNEL_STATE_METHOD = "AlarmRegion.getChannelsState"
SERVICE_LIST_METHOD = "system.listService"

# Research mode only: discover the local RPC surface used by Dahua
# AirShield PIR-cameras without executing any unknown methods. Public NetSDK
# structures show that a PIR-camera snapshot test is an accessory-control
# operation and that completion is reported through a ManualTest event. The
# exact DHIP/RPC2 method name is firmware-specific, so we enumerate method
# names/signatures read-only rather than guessing.
_METHOD_KEYWORDS = (
    "snap",
    "photo",
    "image",
    "picture",
    "capture",
    "pic",
    "media",
    "file",
    "accessory",
    "wpan",
    "wireless",
    "airfly",
    "rfhd",
    "manualtest",
    "lowrate",
    "visual",
    "verify",
)
# Tables the production path needs: the Alarm[] family, Dahua area
# (subsystem) assignments for smart area matching, and the AirFly device map
# that provides radio models, serials and repeater topology.
_PRODUCTION_CONFIG_NAMES = {
    "Alarm",
    "AlarmIn",
    "AlarmOut",
    "AlarmSubSystem",
    "_AirFlyDeviceMap_",
}
# Tables read only in research mode. Several can hold cloud, record or
# communication settings that normal users do not need in diagnostics.
_RESEARCH_CONFIG_NAMES = {
    "AirFly",
    "CommGlobal",
    "AlarmRecord",
    "ARCEventsRecord",
    "_TapedEventManager_",
    "_CameraDevList_",
    "MediaFileReaderGlobal",
    "ReadFileKeepAlive",
    "Record",
    "RecordEx",
    "UploadFileDCloud",
    "AreaArmMode",
    "DefenceStatus",
    "DefenceStatusOut",
}
# Read on every diagnostics download (not only in research mode) to locate a
# current arm-state source; see InventoryRpcClient.collect_arm_state_probe.
ARM_STATE_CONFIG_NAMES = ("AreaArmMode", "DefenceStatus", "DefenceStatusOut")
ARM_STATE_SERVICES = ("alarm", "alarmSubSystem", "alarmSubregion", "AlarmRegion")
# Methods of ARM_STATE_SERVICES whose name contains one of these get
# system.methodSignature / system.methodHelp requested (metadata only).
_ARM_METADATA_KEYWORDS = ("arm", "mode", "active", "defence", "cancel")
_ARM_METADATA_LIMIT = 60
# Services that may model users or keypads. Only their method names (and the
# signature/help metadata of those names) are requested: no method of these
# services is ever called, so no user data or codes are read.
_USER_SERVICES = ("AlarmUserManager", "AlarmKeyboard")
_USER_METADATA_LIMIT = 80
# The one user-data call the probe makes: its reply is reduced to key names,
# value types and counts by structure_of(); no value is ever kept.
_USER_INFO_METHOD = "AlarmUserManager.getUserInfoAll"
_STRUCTURE_MAX_DEPTH = 6
_STRUCTURE_MAX_KEYS = 50
_FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
# system.methodSignature / methodHelp reject {"method_name": ...} on at least
# the ARC3800H ("Request invalid param!"), so the probe tries each shape on one
# method and uses the first that works for the rest.
# Read-only getters tried with guessed parameter shapes, to learn how the ARC
# addresses areas, zones and users. Every method here must be a ``get*`` call;
# the probe records each outcome and never acts on a result. Area 0 / id 1 are
# the first area's zero-based index and one-based id.
_GETTER_PROBES: tuple[tuple[str, tuple[dict[str, Any], ...]], ...] = (
    (
        "AlarmRegion.getArmMode",
        (
            {},
            {"Areas": [0]},
            {"Areas": [1]},
            {"Area": 0},
            {"AreaIndex": 0},
            {"AreaID": 1},
            {"AreaId": 1},
            {"Index": 0},
            {"Indexes": [0]},
            {"Condition": {"Areas": [0]}},
        ),
    ),
    (
        "AlarmRegion.getZoneArmMode",
        (
            {},
            {"Areas": [0]},
            {"Area": 0},
            {"AreaIndex": 0},
            {"Index": 0},
            {"Zones": [0]},
            {"ZoneIndex": 0},
        ),
    ),
    (
        "AlarmRegion.getUserArmModeAuth",
        (
            {},
            {"UserID": 0},
            {"UserId": 0},
            {"UserIndex": 0},
            {"Index": 0},
            {"Areas": [0]},
        ),
    ),
)
_METADATA_PARAM_SHAPES: tuple[tuple[str, Callable[[str], Any]], ...] = (
    ("method_name", lambda name: {"method_name": name}),
    ("method", lambda name: {"method": name}),
    ("methodName", lambda name: {"methodName": name}),
    ("name", lambda name: {"name": name}),
    ("positional", lambda name: name),
    ("list", lambda name: [name]),
)

# Only read configuration families that can reasonably describe alarm hub
# devices.  We intentionally do not dump the entire configuration database.
_CONFIG_KEYWORDS = (
    "alarm",
    "siren",
    "wireless",
    "sensor",
    "detector",
    "zone",
    "panic",
    "remote",
    "keyfob",
    "smoke",
    "flood",
    "radar",
    "rf",
)

# Fields that can uniquely identify a real installation or its owner.
# Diagnostics keep topology/name information because it is needed for
# reverse engineering, but identifiers, credentials and contact details are
# redacted. Keys are compared after removing "_"/"-" and lower-casing.
_SENSITIVE_KEYS = {
    "sn",
    "uuid",
    "mac",
    "macaddress",
    "imei",
    "imsi",
    "iccid",
    "key",
    "psk",
    "ssid",
    "user",
    "username",
    "userid",
    "account",
    "accountid",
    "nickname",
    "parentnodeid",
    "nodeid",
    "airflyid",
    "ip",
    "ipaddr",
    "ipaddress",
    "ipv4",
    "ipv6",
    "host",
    "hostname",
    "gateway",
    "dns",
    "dns1",
    "dns2",
    "domain",
    "url",
    "latitude",
    "longitude",
    "lat",
    "lng",
    "lon",
    "gps",
}
# Any key containing one of these fragments is redacted as well, e.g.
# WifiPassword, SerialNo, AccessToken, PhoneNumber, EmailAddress.
_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "pwd",
    "operatorname",
    "clientaddr",
    "clientip",
    "remoteaddr",
    "remoteip",
    "secret",
    "token",
    "serial",
    "email",
    "phone",
    "mobile",
    "telephone",
    "cookie",
    "credential",
    "privatekey",
    "cloudid",
)
REDACTED = "**REDACTED**"

# On these events ``Data.Name`` is whoever armed or disarmed (for example a
# Home Assistant user's name), not a zone name.
_OPERATOR_NAME_EVENTS = {
    "AreaArmModeChange",
    "GlobalAreaArmModeChange",
    "ArmingFailure",
    "GlobalArmingFailure",
}


def _key_is_sensitive(key: str) -> bool:
    normalized = key.replace("_", "").replace("-", "").lower()
    return normalized in _SENSITIVE_KEYS or any(
        fragment in normalized for fragment in _SENSITIVE_KEY_FRAGMENTS
    )


def redact_sensitive(value: Any, key: str | None = None) -> Any:
    """Recursively redact hardware/account identifiers while preserving shape."""
    if key is not None and _key_is_sensitive(key):
        return REDACTED
    normalized_key = key.replace("_", "").lower() if key is not None else None
    # Event OperatorInfo can contain a phone number, nickname and cloud user id.
    # Keep the object shape but never include personal operator identity in
    # downloadable diagnostics.
    if normalized_key == "operatorinfo" and isinstance(value, dict):
        return {str(k): REDACTED for k in value}
    if isinstance(value, dict):
        redacted = {str(k): redact_sensitive(v, str(k)) for k, v in value.items()}
        if str(value.get("Code")) in _OPERATOR_NAME_EVENTS:
            for data_key in ("Data", "data"):
                data = redacted.get(data_key)
                if isinstance(data, dict) and "Name" in data:
                    data["Name"] = REDACTED
        return redacted
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    if isinstance(value, tuple):
        return [redact_sensitive(item) for item in value]
    return value


def record_is_physical(cfg: dict[str, str]) -> bool:
    """Return True for a real paired/configured ARC device or zone.

    ARC3800H exposes 256 Alarm[] rows. Unused rows are misleadingly marked
    Enable=true and named ZoneXX, but have SenseMethod/SensorType=Default and
    Level1/Level2/Slot=-1. A real device has a concrete SenseMethod and radio
    address/topology fields.
    """
    sense = str(cfg.get("SenseMethod", "")).strip()
    name = str(cfg.get("Name", "")).strip()
    level1 = safe_int(cfg.get("Level1"), -1)
    level2 = safe_int(cfg.get("Level2"), -1)
    slot = safe_int(cfg.get("Slot"), -1)
    topology_present = any(
        value is not None and value >= 0 for value in (level1, level2, slot)
    )

    if sense not in {"", "Default", "None", "Unknown"}:
        return topology_present

    # Some ARC variants may expose local/built-in inputs with SenseMethod=Default.
    # Accept them only when they have real topology and are not untouched ZoneXX
    # template rows. This remains conservative on the ARC3800H while allowing
    # other Dahua ARC families to surface legitimately configured local inputs.
    generic_name = bool(re.fullmatch(r"Zone\d+", name, flags=re.IGNORECASE))
    return (
        bool_value(cfg.get("Enable", False))
        and topology_present
        and bool(name)
        and not generic_name
    )


def classify_alarm_record(cfg: dict[str, str]) -> str:
    """Classify a physical ARC record using protocol fields before label text."""
    sense = str(cfg.get("SenseMethod", ""))
    level2 = safe_int(cfg.get("Level2"))
    text = " ".join(
        str(cfg.get(key, ""))
        for key in ("Name", "SenseMethod", "SensorType", "DefenceAreaType")
    ).casefold()

    if sense in ("MultiIOTransmitter", "MultiIOTransmitterP"):
        return "multiio_parent" if level2 == 0 else "multiio_input"
    if sense in {"PIRCam", "PassiveInfrared", "Curtain", "DoubleMethod"}:
        return "motion"
    if sense == "DoorMagnetism":
        return "contact"
    if sense == "ProRepeater":
        return "repeater"
    if sense == "AlarmBell":
        return "siren"
    if sense == "RemoteControl":
        return "keyfob"
    if sense == "LEDKeypad":
        return "keypad"
    if "smoke" in text or "fire" in text:
        return "smoke_or_fire"
    if "flood" in text or "water" in text or "leak" in text:
        return "flood_or_water"
    if "radar" in text:
        return "radar"
    if "pir" in text or "motion" in text:
        return "motion"
    if "magnetic" in text or "contact" in text:
        return "contact"
    if "glass" in text and "break" in text:
        return "glass_break"
    if "siren" in text or "bell" in text:
        return "siren"
    if "keyfob" in text or "remote" in text or "panic" in text:
        return "keyfob"
    if "keypad" in text:
        return "keypad"
    if "repeater" in text:
        return "repeater"
    return "unclassified_physical" if record_is_physical(cfg) else "placeholder"


PRIMARY_SENSOR_CLASSES = frozenset(
    {
        "multiio_input",
        "motion",
        "radar",
        "contact",
        "smoke_or_fire",
        "flood_or_water",
        "glass_break",
    }
)


# SenseMethods that identify peripherals (never primary alarm inputs) from
# protocol fields alone, independent of the user-editable Name.
PERIPHERAL_SENSE_METHODS = frozenset(
    {"ProRepeater", "AlarmBell", "RemoteControl", "LEDKeypad"}
)

# AirFly model families that are never alarm detectors. The model is reported
# by the radio itself, so it outranks the device's own Alarm[] row: after the
# peripherals are cleared and re-paired, that row can keep the SenseMethod of
# whatever used the slot before (a key fob left as "PIRCam" was observed).
PERIPHERAL_MODEL_CLASSES = (
    ("ARA24", "keyfob"),
    ("ARA13", "siren"),
    ("ARA43", "repeater"),
)


def classify_radio_model(model: str | None) -> str | None:
    """Return the peripheral class implied by an AirFly model name, if any."""
    text = (model or "").strip().upper()
    for prefix, classification in PERIPHERAL_MODEL_CLASSES:
        if text.startswith(prefix):
            return classification
    return None


# Detectors whose SenseMethod does not say what their primary input is. The
# ARD324 door detector reports "ShockSensor", yet its AlarmInputSourceSignal
# Start/Stop follows the magnetic contact (#76). Matched by model so another
# detector reporting the same SenseMethod is not mistaken for a contact.
DETECTOR_MODEL_CLASSES = (("ARD324", "contact"),)

# Models whose AmbientTemperature has been confirmed on hardware (#76, #90, #92).
# Every status row has the field: MultiIO modules, key fobs and repeaters report
# a constant 0, so a model is only listed once a real reading has been seen.
TEMPERATURE_MODELS = (
    "ARD323",
    "ARD324",
    "ARD1233",
    "ARD1731",
    "ARD2231",
    "ARA12",
    "ARA13",
    "ARK30T",
)

# Models whose ShockAlarm/TiltAlarm events have been confirmed on hardware (#76).
SHOCK_TILT_MODELS = ("ARD324",)


def classify_detector_model(model: str | None) -> str | None:
    """Return the sensor class implied by an AirFly detector model, if any."""
    text = (model or "").strip().upper()
    for prefix, classification in DETECTOR_MODEL_CLASSES:
        if text.startswith(prefix):
            return classification
    return None


def record_is_peripheral_or_placeholder(
    cfg: dict[str, str], model: str | None = None
) -> bool:
    """Return True when a record can never be a primary alarm input.

    Unlike :func:`classify_alarm_record`, this only uses protocol fields, so a
    user renaming a zone can never flip the answer. ``model`` is the AirFly
    model of the radio device that owns the row, when known.
    """
    if not record_is_physical(cfg):
        return True
    sense = str(cfg.get("SenseMethod", ""))
    if sense in PERIPHERAL_SENSE_METHODS:
        return True
    if safe_int(cfg.get("Level2")) == 0 and classify_radio_model(model):
        return True
    return (
        sense in ("MultiIOTransmitter", "MultiIOTransmitterP")
        and safe_int(cfg.get("Level2")) == 0
    )


def summarize_alarm_records(records: dict[int, dict[str, str]]) -> dict[str, Any]:
    physical = {idx: cfg for idx, cfg in records.items() if record_is_physical(cfg)}
    categories = Counter(classify_alarm_record(cfg) for cfg in physical.values())
    sense_methods = Counter(
        str(cfg.get("SenseMethod", "") or "<blank>") for cfg in physical.values()
    )
    sensor_types = Counter(
        str(cfg.get("SensorType", "") or "<blank>") for cfg in physical.values()
    )
    return {
        "alarm_table_records": len(records),
        "configured_alarm_records": len(physical),
        "placeholder_alarm_records": len(records) - len(physical),
        # Retain key for compatibility with v0.3 diagnostics/UI.
        "meaningful_alarm_records": len(physical),
        "categories": dict(sorted(categories.items())),
        "sense_methods": dict(sorted(sense_methods.items())),
        "sensor_types": dict(sorted(sensor_types.items())),
    }


def _extract_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _extract_strings(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _extract_strings(item)


def extract_config_member_names(response: dict[str, Any]) -> list[str]:
    """Best-effort member-name extraction across Dahua firmware variants."""
    params = response.get("params") or {}
    candidates: set[str] = set()
    for item in _extract_strings(params):
        text = item.strip()
        if not text or len(text) > 128 or any(ch.isspace() for ch in text):
            continue
        # Config member names are identifier-like. Avoid harvesting arbitrary
        # string values from nested metadata.
        if all(ch.isalnum() or ch in "_-." for ch in text):
            candidates.add(text)
    return sorted(candidates, key=str.casefold)


@dataclass(slots=True)
class RadioDeviceInfo:
    """One paired ARC radio/peripheral device, correlated to Alarm[] + AirFly."""

    level1: int
    alarm_index: int
    name: str
    sense_method: str
    classification: str
    model: str | None = None
    serial: str | None = None
    serial_hash: str | None = None
    parent_level1: int | None = None
    area_hint: str | None = None

    @property
    def is_multiio(self) -> bool:
        return self.classification == "multiio_parent"

    @property
    def reports_temperature(self) -> bool:
        return (self.model or "").strip().upper().startswith(TEMPERATURE_MODELS)

    @property
    def reports_shock_and_tilt(self) -> bool:
        return (self.model or "").strip().upper().startswith(SHOCK_TILT_MODELS)

    @property
    def device_key(self) -> str:
        """Stable HA device key, preserving the pre-public v0.1-v0.3 MultiIO IDs."""
        if self.is_multiio:
            return f"multiio:{self.level1}"
        return f"radio:{self.serial_hash or f'level1-{self.level1}'}"


def _candidate_table(inventory: dict[str, Any], name: str) -> Any:
    item = (inventory.get("candidate_configs") or {}).get(name) or {}
    if not item.get("ok"):
        return None
    return ((item.get("response") or {}).get("params") or {}).get("table")


def extract_zone_area_hints(inventory: dict[str, Any]) -> dict[int, str]:
    """Map Alarm[] config index -> configured Dahua subsystem/area name."""
    table = _candidate_table(inventory, "AlarmSubSystem")
    result: dict[int, str] = {}
    if not isinstance(table, list):
        return result
    for subsystem in table:
        if not isinstance(subsystem, dict) or not subsystem.get("Enable"):
            continue
        name = str(subsystem.get("Name") or "").strip()
        if not name:
            continue
        for idx in subsystem.get("Zone") or []:
            parsed = safe_int(idx)
            if parsed is not None and parsed >= 0:
                result.setdefault(parsed, name)
    return result


def extract_arm_areas(inventory: dict[str, Any]) -> dict[int, str]:
    """Map arm-event area index (``AreaId - 1``) -> enabled Dahua area name."""
    table = _candidate_table(inventory, "AlarmSubSystem")
    result: dict[int, str] = {}
    if not isinstance(table, list):
        return result
    for position, subsystem in enumerate(table):
        if not isinstance(subsystem, dict) or not subsystem.get("Enable"):
            continue
        area_id = safe_int(subsystem.get("AreaId"))
        index = area_id - 1 if area_id is not None and area_id > 0 else position
        name = str(subsystem.get("Name") or "").strip()
        result[index] = name or f"Area {index + 1}"
    return result


def extract_area_zones(inventory: dict[str, Any]) -> dict[int, list[int]]:
    """Map arm-event area index -> ``Alarm[]`` indexes of the area's zones.

    Uses the same area indexing as :func:`extract_arm_areas`; only enabled
    areas are included.
    """
    table = _candidate_table(inventory, "AlarmSubSystem")
    result: dict[int, list[int]] = {}
    if not isinstance(table, list):
        return result
    for position, subsystem in enumerate(table):
        if not isinstance(subsystem, dict) or not subsystem.get("Enable"):
            continue
        area_id = safe_int(subsystem.get("AreaId"))
        index = area_id - 1 if area_id is not None and area_id > 0 else position
        zones = {safe_int(idx) for idx in subsystem.get("Zone") or []}
        result[index] = sorted(z for z in zones if z is not None and z >= 0)
    return result


def extract_radio_devices(
    inventory: dict[str, Any],
    records: dict[int, dict[str, str]],
    area_hints: dict[int, str] | None = None,
) -> dict[int, RadioDeviceInfo]:
    """Correlate paired ARC devices using Level1 == AirFly short address.

    On ARC3800H the parent/peripheral Alarm[] records have Level2=0 and Level1
    1..N. _AirFlyDeviceMap_.DeviceInfo uses ShotAddr with the same values, and
    carries model, serial and repeater parent linkage.
    """
    area_hints = area_hints or {}
    parents: dict[int, tuple[int, dict[str, str]]] = {}
    for idx, cfg in records.items():
        if not record_is_physical(cfg):
            continue
        level1 = safe_int(cfg.get("Level1"))
        level2 = safe_int(cfg.get("Level2"))
        if level1 is not None and level1 > 0 and level2 == 0:
            parents[level1] = (idx, cfg)

    device_map = _candidate_table(inventory, "_AirFlyDeviceMap_")
    by_addr: dict[int, dict[str, Any]] = {}
    if isinstance(device_map, dict):
        for item in device_map.get("DeviceInfo") or []:
            if not isinstance(item, dict) or not item.get("State"):
                continue
            addr = safe_int(item.get("ShotAddr"))
            if addr is not None and addr > 0:
                by_addr[addr] = item

    serial_to_level: dict[str, int] = {}
    for level1, item in by_addr.items():
        serial = str(item.get("SN") or "").strip()
        if serial and serial != REDACTED:
            serial_to_level[serial] = level1

    result: dict[int, RadioDeviceInfo] = {}
    for level1, (alarm_index, cfg) in parents.items():
        meta = by_addr.get(level1, {})
        serial = str(meta.get("SN") or "").strip() or None
        if serial == REDACTED:
            serial = None
        serial_hash = (
            hashlib.sha256(serial.encode("utf-8")).hexdigest()[:16] if serial else None
        )
        parent_serial = str(meta.get("ParentNodeId") or "").strip()
        parent_level1 = serial_to_level.get(parent_serial) if parent_serial else None
        model = str(meta.get("ModelName") or "").strip() or None
        result[level1] = RadioDeviceInfo(
            level1=level1,
            alarm_index=alarm_index,
            name=str(cfg.get("Name") or f"ARC device {level1}"),
            sense_method=str(cfg.get("SenseMethod") or ""),
            classification=classify_radio_model(model)
            or classify_detector_model(model)
            or classify_alarm_record(cfg),
            model=model,
            serial=serial,
            serial_hash=serial_hash,
            parent_level1=parent_level1,
            area_hint=area_hints.get(alarm_index),
        )
    return result


def apply_radio_model_classes(
    zones: dict[int, Zone], radio_devices: dict[int, RadioDeviceInfo]
) -> dict[int, str]:
    """Reclassify a peripheral's own Alarm[] row from its radio model.

    A key fob, siren or repeater is never a primary input, whatever SenseMethod
    its row reports. Returns ``{alarm_index: old classification}`` for every
    row that changed, so the caller can log it.
    """
    changed: dict[int, str] = {}
    for device in radio_devices.values():
        peripheral = classify_radio_model(device.model)
        zone = zones.get(device.alarm_index)
        if peripheral is None or zone is None or zone.classification == peripheral:
            continue
        changed[device.alarm_index] = zone.classification
        zone.classification = peripheral
    return changed


def apply_detector_model_classes(
    zones: dict[int, Zone], radio_devices: dict[int, RadioDeviceInfo]
) -> None:
    """Classify a detector's own Alarm[] row from its radio model."""
    for device in radio_devices.values():
        detector = classify_detector_model(device.model)
        zone = zones.get(device.alarm_index)
        if detector is not None and zone is not None:
            zone.classification = detector


def extract_temperatures(
    statuses: list[Any], radio_devices: dict[int, RadioDeviceInfo]
) -> dict[int, float]:
    """Map Level1 -> AmbientTemperature (C) from a getAccessoryStatus reply.

    Rows are matched by serial, never by list position. An ARC3000H was seen
    supplying no serials in its device map (#92), and status rows carry no short
    address, so a device without a serial is matched by name instead. That name
    must be unique among all devices and all rows; an ambiguous one is skipped.
    """
    levels = {
        device.serial: level1
        for level1, device in radio_devices.items()
        if device.serial and device.reports_temperature
    }
    known_serials = {device.serial for device in radio_devices.values()} - {None}
    device_names = Counter(device.name.strip() for device in radio_devices.values())
    row_names = Counter(
        str(item.get("Name") or "").strip()
        for item in statuses
        if isinstance(item, dict)
    )
    levels_by_name = {
        name: level1
        for level1, device in radio_devices.items()
        if not device.serial
        and device.reports_temperature
        and (name := device.name.strip())
        and device_names[name] == row_names[name] == 1
    }
    result: dict[int, float] = {}
    for item in statuses:
        if not isinstance(item, dict):
            continue
        serial = str(item.get("SN") or "").strip()
        level1 = levels.get(serial)
        if level1 is None and serial not in known_serials:
            level1 = levels_by_name.get(str(item.get("Name") or "").strip())
        value = item.get("AmbientTemperature")
        if (
            level1 is not None
            and isinstance(value, (int, float))
            and not isinstance(value, bool)
        ):
            result[level1] = float(value)
    return result


def extract_service_names(response: dict[str, Any]) -> list[str]:
    """Extract service names from system.listService."""
    params = response.get("params") or {}
    raw = params.get("service") if isinstance(params, dict) else None
    if not isinstance(raw, list):
        return []
    return sorted(
        {str(item).strip() for item in raw if str(item).strip()},
        key=str.casefold,
    )


def extract_method_names(response: dict[str, Any], service: str) -> list[str]:
    """Extract fully-qualified method names from <service>.listMethod."""
    params = response.get("params") or {}
    raw = params.get("method") if isinstance(params, dict) else None
    if not isinstance(raw, list):
        return []
    result: set[str] = set()
    for item in raw:
        name = str(item).strip()
        if not name:
            continue
        result.add(name if "." in name else f"{service}.{name}")
    return sorted(result, key=str.casefold)


def structure_of(value: Any, depth: int = 0) -> Any:
    """Describe ``value`` by key names, value types and counts only.

    Every scalar becomes its type name, a list becomes its length plus the
    merged structure of its items, and a dict becomes its (identifier-like) key
    names mapped to their structures. No string, number or other value is ever
    returned, so user names, codes and passwords cannot leak through it.
    """
    if depth >= _STRUCTURE_MAX_DEPTH:
        return "<max depth>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, child) in enumerate(value.items()):
            if index >= _STRUCTURE_MAX_KEYS:
                out["<more keys>"] = len(value) - _STRUCTURE_MAX_KEYS
                break
            name = key if _FIELD_NAME_RE.match(str(key)) else "<non-identifier key>"
            out[name] = structure_of(child, depth + 1)
        return out
    if isinstance(value, list):
        merged: dict[str, Any] = {}
        other: set[str] = set()
        for item in value:
            shape = structure_of(item, depth + 1)
            if isinstance(shape, dict):
                for key, child in shape.items():
                    merged.setdefault(key, child)
            else:
                other.add(str(shape))
        item_shape: Any = merged or (
            sorted(other)[0] if len(other) == 1 else sorted(other)
        )
        return {"<list>": len(value), "<item>": item_shape if value else None}
    if value is None:
        return "null"
    return type(value).__name__


def method_is_research_candidate(method: str) -> bool:
    lower = method.casefold()
    return any(keyword in lower for keyword in _METHOD_KEYWORDS)


@dataclass(slots=True)
class EventCodeInfo:
    count: int = 0
    actions: set[str] = field(default_factory=set)
    indexes: set[int] = field(default_factory=set)
    data_keys: set[str] = field(default_factory=set)
    last_seen: str | None = None
    sample: dict[str, Any] | None = None


class EventCatalog:
    """Thread-safe catalogue of every event emitted by eventManager.attach(All)."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.codes: dict[str, EventCodeInfo] = {}
        self.total_events = 0
        self.created_at = timestamp()
        # Keep complete event ordering around Snapshot Test. Per-code samples
        # alone are not enough because a PIR-camera transfer may emit several
        # related events using the same code.
        self.recent_events: deque[dict[str, Any]] = deque(maxlen=1000)

    def observe(self, event: dict[str, Any]) -> None:
        code = str(event.get("Code") or "<no-code>")
        action = str(event.get("Action") or "")
        index = safe_int(event.get("Index"))
        data = event.get("Data") or event.get("data") or {}
        with self.lock:
            info = self.codes.setdefault(code, EventCodeInfo())
            self.total_events += 1
            info.count += 1
            if action:
                info.actions.add(action)
            if index is not None:
                info.indexes.add(index)
            if isinstance(data, dict):
                info.data_keys.update(str(key) for key in data)
            observed_at = timestamp()
            info.last_seen = observed_at
            redacted = redact_sensitive(event)
            info.sample = redacted
            self.recent_events.append(
                {
                    "observed_at": observed_at,
                    "event": redacted,
                }
            )

    def counts(self) -> tuple[int, int]:
        """Return ``(distinct_codes, total_events)`` without building a summary."""
        with self.lock:
            return len(self.codes), self.total_events

    def summary(self) -> dict[str, Any]:
        with self.lock:
            pircam_trace: list[dict[str, Any]] = []
            for item in self.recent_events:
                event = item.get("event") or {}
                data = event.get("Data") or event.get("data") or {}
                if not isinstance(data, dict):
                    data = {}
                dev_type = str(data.get("DevType") or "")
                sense_method = str(data.get("SenseMethod") or "")
                name = str(data.get("Name") or "")
                if (
                    dev_type in ("PIRCam", "PassiveInfrared")
                    or sense_method in ("PIRCam", "PassiveInfrared")
                    or "PIRCamera" in name
                ):
                    pircam_trace.append(item)

            return {
                "catalog_started_at": self.created_at,
                "total_events": self.total_events,
                "event_codes_observed": len(self.codes),
                "recent_events": list(self.recent_events),
                "pircam_trace": pircam_trace[-250:],
                "codes": {
                    code: {
                        "count": info.count,
                        "actions": sorted(info.actions),
                        "indexes": sorted(info.indexes),
                        "data_keys": sorted(info.data_keys),
                        "last_seen": info.last_seen,
                        "sample": info.sample,
                    }
                    for code, info in sorted(self.codes.items())
                },
            }


class InventoryRpcClient:
    """Short-lived, read-only DHIP client for capability/config discovery."""

    def __init__(self, host: str, port: int, username: str, password: str):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.transport: DHIPTransport | None = None

    def connect(self) -> None:
        transport = DHIPTransport(self.host, self.port, timeout=12)
        try:
            transport.connect()
            transport.login(self.username, self.password)
        except Exception:
            transport.close()
            raise
        self.transport = transport

    def close(self) -> None:
        if self.transport is not None:
            try:
                self.transport.close()
            finally:
                self.transport = None

    def request(self, method: str, params: Any = None) -> dict[str, Any]:
        transport = self.transport
        if transport is None:
            raise RuntimeError("Inventory DHIP transport unavailable")
        return transport.call(method, params or {}, fragmented=True, max_fragments=128)

    def safe_request(self, method: str, params: Any = None) -> dict[str, Any]:
        try:
            response = self.request(method, params)
            return {"ok": bool(response.get("result")), "response": response}
        except Exception as exc:  # Discovery should never break the core integration.
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def collect(
        self,
        include_method_catalog: bool = True,
        include_research_tables: bool | None = None,
    ) -> dict[str, Any]:
        """Collect read-only inventory.

        ``include_method_catalog`` enumerates every RPC service/method and is
        expensive. ``include_research_tables`` additionally reads config tables
        that are only useful for reverse engineering; it defaults to the value
        of ``include_method_catalog``.
        """
        if include_research_tables is None:
            include_research_tables = include_method_catalog
        if self.transport is None:
            self.connect()

        result: dict[str, Any] = {
            "collected_at": timestamp(),
            "system": {},
            "alarm_rpc": {},
            "config_members": [],
            "candidate_configs": {},
            "service_catalog": {
                "services": [],
                "method_lists": {},
                "interesting_methods": [],
                "method_signatures": {},
                "method_help": {},
            },
        }

        for method in (
            "magicBox.getSystemInfo",
            "magicBox.getDeviceType",
            "magicBox.getSoftwareVersion",
            "magicBox.getHardwareVersion",
            "magicBox.getSerialNo",
        ):
            result["system"][method] = self.safe_request(method)

        # Read-only RPC introspection. This is intentionally exhaustive in the
        # research build so we can find the firmware's local equivalent of the
        # NetSDK low-rate WPAN accessory operations. We never call any discovered
        # write/control method here.
        #
        # ARC3800H exposes LowRateWPAN and RemoteLowRateWPAN late in the service
        # list (beyond the original 180-service research cap), so explicitly
        # prioritize them.
        priority_services = ("LowRateWPAN", "RemoteLowRateWPAN")
        result["service_catalog"]["priority_services"] = list(priority_services)
        result["service_catalog"]["priority_method_metadata"] = {}
        service_result = self.safe_request(SERVICE_LIST_METHOD)
        result["service_catalog"]["list_service"] = service_result
        services: list[str] = []
        if service_result.get("ok"):
            services = extract_service_names(service_result["response"])
            result["service_catalog"]["services"] = services

        if include_method_catalog:
            interesting: set[str] = set()
            services_to_scan = list(services[:180])
            for priority_service in priority_services:
                if (
                    priority_service in services
                    and priority_service not in services_to_scan
                ):
                    services_to_scan.append(priority_service)

            priority_methods: list[str] = []
            for service in services_to_scan:
                listing = self.safe_request(f"{service}.listMethod")
                if listing.get("ok"):
                    methods = extract_method_names(listing["response"], service)
                    result["service_catalog"]["method_lists"][service] = methods
                    if service in priority_services:
                        priority_methods.extend(methods)
                        interesting.update(methods)
                    else:
                        interesting.update(
                            method
                            for method in methods
                            if method_is_research_candidate(method)
                        )

            interesting_list = sorted(interesting, key=str.casefold)
            result["service_catalog"]["interesting_methods"] = interesting_list

            # Ask the hub itself for signatures/help. These are metadata calls
            # only and do not execute the candidate methods. Probe the wireless
            # accessory services first and retain failures too.
            metadata_order: list[str] = []
            for method in priority_methods + interesting_list:
                if method not in metadata_order:
                    metadata_order.append(method)

            for method in metadata_order[:180]:
                sig = self.safe_request(
                    "system.methodSignature", {"method_name": method}
                )
                help_info = self.safe_request(
                    "system.methodHelp", {"method_name": method}
                )
                if method in priority_methods:
                    result["service_catalog"]["priority_method_metadata"][method] = {
                        "signature": sig,
                        "help": help_info,
                    }
                if sig.get("ok"):
                    result["service_catalog"]["method_signatures"][method] = sig
                if help_info.get("ok"):
                    result["service_catalog"]["method_help"][method] = help_info

        for method, params in (
            ("alarm.getInSlots", {}),
            ("alarm.getOutSlots", {}),
            ("alarm.getOutState", {}),
            ("alarm.getAlarmCaps", {}),
            ("AlarmRegion.getAccessoryInfo", {}),
            (CHANNEL_STATE_METHOD, {"Condition": {"Type": "AlarmOut"}}),
        ):
            result["alarm_rpc"][method] = self.safe_request(method, params)

        member_response = self.safe_request(CONFIG_MEMBER_METHOD, {"name": ""})
        result["config_member_response"] = member_response
        if member_response.get("ok"):
            members = extract_config_member_names(member_response["response"])
            result["config_members"] = members
        else:
            members = []

        # Production tables are always requested. In research mode the
        # explicit research tables come next, then bounded keyword-based
        # discovery, so a large config namespace can never crowd out the
        # PIR-camera/event/media tables we specifically need.
        explicit = set(_PRODUCTION_CONFIG_NAMES)
        keyword_selected: set[str] = set()
        if include_research_tables:
            explicit |= _RESEARCH_CONFIG_NAMES
            for name in members:
                lower = name.casefold()
                if any(keyword in lower for keyword in _CONFIG_KEYWORDS):
                    keyword_selected.add(name)

        ordered = sorted(explicit, key=str.casefold)
        ordered += [
            name
            for name in sorted(keyword_selected, key=str.casefold)
            if name not in explicit
        ][:40]
        for name in ordered:
            result["candidate_configs"][name] = self.safe_request(
                CONFIG_GET_METHOD, {"name": name}
            )

        return result

    def collect_arm_state_probe(self) -> dict[str, Any]:
        """Read the candidate arm-state tables and arm-service method names.

        Used by diagnostics to find a current-state source for arm/disarm,
        which the realtime events only report as changes. ``listMethod``,
        ``methodSignature`` and ``methodHelp`` are introspection only; no
        discovered method is ever called.
        """
        if self.transport is None:
            self.connect()
        result: dict[str, Any] = {
            "collected_at": timestamp(),
            "configs": {},
            "method_lists": {},
            "method_metadata": {},
            "method_metadata_probe": None,
            "getter_probe": {},
            "alarm_region_caps": None,
            "user_service_methods": {},
            "user_service_metadata": {},
            "user_info_structure": None,
        }
        for name in ARM_STATE_CONFIG_NAMES:
            result["configs"][name] = self.safe_request(
                CONFIG_GET_METHOD, {"name": name}
            )
        for service in ARM_STATE_SERVICES:
            listing = self.safe_request(f"{service}.listMethod")
            result["method_lists"][service] = (
                extract_method_names(listing["response"], service)
                if listing.get("ok")
                else listing
            )
        candidates = [
            method
            for methods in result["method_lists"].values()
            if isinstance(methods, list)
            for method in methods
            if any(
                keyword in method.rpartition(".")[2].casefold()
                for keyword in _ARM_METADATA_KEYWORDS
            )
        ]
        candidates = candidates[:_ARM_METADATA_LIMIT]
        build: Callable[[str], Any] | None = None
        if candidates:
            probe_method = next(
                (m for m in candidates if m.endswith(".setArmMode")), candidates[0]
            )
            result["method_metadata_probe"] = {"method": probe_method, "shapes": {}}
            shape_name: str | None = None
            for name, builder in _METADATA_PARAM_SHAPES:
                attempt = {
                    "signature": self.safe_request(
                        "system.methodSignature", builder(probe_method)
                    ),
                    "help": self.safe_request(
                        "system.methodHelp", builder(probe_method)
                    ),
                }
                result["method_metadata_probe"]["shapes"][name] = attempt
                if shape_name is None and (
                    attempt["signature"].get("ok") or attempt["help"].get("ok")
                ):
                    shape_name, build = name, builder
            result["method_metadata_probe"]["working_shape"] = shape_name
            if build is not None:
                for method in candidates:
                    result["method_metadata"][method] = {
                        "signature": self.safe_request(
                            "system.methodSignature", build(method)
                        ),
                        "help": self.safe_request("system.methodHelp", build(method)),
                    }
        for method, shapes in _GETTER_PROBES:
            result["getter_probe"][method] = {
                json.dumps(params, sort_keys=True): self.safe_request(method, params)
                for params in shapes
            }
        result["alarm_region_caps"] = self.safe_request("AlarmRegion.getCaps")
        user_methods: list[str] = []
        for service in _USER_SERVICES:
            listing = self.safe_request(f"{service}.listMethod")
            names = (
                extract_method_names(listing["response"], service)
                if listing.get("ok")
                else listing
            )
            result["user_service_methods"][service] = names
            if isinstance(names, list):
                user_methods.extend(names)
        info = self.safe_request(_USER_INFO_METHOD)
        result["user_info_structure"] = {
            "ok": info.get("ok", False),
            "error_code": (info.get("response") or {}).get("error", {}).get("code")
            if not info.get("ok")
            else None,
            "structure": structure_of((info.get("response") or {}).get("params"))
            if info.get("ok")
            else None,
        }
        if build is not None:
            for method in user_methods[:_USER_METADATA_LIMIT]:
                result["user_service_metadata"][method] = {
                    "signature": self.safe_request(
                        "system.methodSignature", build(method)
                    ),
                    "help": self.safe_request("system.methodHelp", build(method)),
                }
        return result


def _first_int_payload(item: dict[str, Any]) -> int | None:
    if not item.get("ok"):
        return None
    response = item.get("response") or {}
    result = response.get("result")
    if isinstance(result, int) and not isinstance(result, bool):
        return result
    params = response.get("params")

    def walk(value: Any) -> int | None:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, dict):
            for child in value.values():
                found = walk(child)
                if found is not None:
                    return found
        if isinstance(value, list):
            for child in value:
                found = walk(child)
                if found is not None:
                    return found
        return None

    return walk(params)


def _state_record_count(item: dict[str, Any]) -> int | None:
    if not item.get("ok"):
        return None
    response = item.get("response") or {}
    params = response.get("params") or {}
    if isinstance(params, dict):
        states = params.get("States")
        if isinstance(states, list):
            return len(states)
    return None


def summarize_rpc_inventory(inventory: dict[str, Any]) -> dict[str, Any]:
    candidate_configs = inventory.get("candidate_configs") or {}
    successful_configs = sum(
        1 for response in candidate_configs.values() if response.get("ok")
    )
    alarm_rpc = inventory.get("alarm_rpc") or {}
    alarm_out_snapshot = alarm_rpc.get(CHANNEL_STATE_METHOD) or {}
    service_catalog = inventory.get("service_catalog") or {}
    return {
        "config_namespaces": len(inventory.get("config_members") or []),
        "candidate_configs_requested": len(candidate_configs),
        "candidate_configs_successful": successful_configs,
        "rpc_services": len(service_catalog.get("services") or []),
        "rpc_services_with_method_lists": len(
            service_catalog.get("method_lists") or {}
        ),
        "pircam_candidate_methods": len(
            service_catalog.get("interesting_methods") or []
        ),
        "alarm_rpc_successes": sum(1 for item in alarm_rpc.values() if item.get("ok")),
        "alarm_input_slots": _first_int_payload(
            alarm_rpc.get("alarm.getInSlots") or {}
        ),
        "alarm_output_slots": _first_int_payload(
            alarm_rpc.get("alarm.getOutSlots") or {}
        ),
        "alarm_output_state_records": _state_record_count(alarm_out_snapshot),
        "alarm_out_state_supported": bool(
            (alarm_rpc.get("alarm.getOutState") or {}).get("ok")
        ),
        "alarm_related_config_names": sorted(
            name for name, item in candidate_configs.items() if item.get("ok")
        ),
    }
