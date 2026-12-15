"""Strictly read-only passive DHIP event probe for arm/disarm operator fields.

NOT part of the integration package (``scripts/check_package.py`` asserts it is
never shipped). Connects to a Dahua ARC over DHIP, reads user/device names
into memory for symbolic field matching, attaches to ``eventManager.attach``
with keepalives, and emits a pre-redacted JSON report describing the shape and
origin of ``AreaArmModeChange`` and ``ArmingFailure`` fields without writing
any personal data, card numbers, phone numbers, serials, or passwords.

Usage from a repository checkout (or Home Assistant ``/config``):

    python scripts/operator_probe.py --host 192.0.2.10 --user admin --out operator_report.json
"""

from __future__ import annotations

import argparse
import contextlib
import getpass
import json
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _candidate in (
    ROOT / "custom_components" / "dahua_arc" / "vendor",
    Path.cwd() / "custom_components" / "dahua_arc" / "vendor",
    Path("/config/custom_components/dahua_arc/vendor"),
):
    if (_candidate / "dahua").is_dir():
        sys.path.insert(0, str(_candidate))
        break

from dahua import DHIPError, DHIPTransport, LoginError, const  # noqa: E402

READ_ONLY_METHODS = frozenset(
    {
        const.LOGIN,
        const.KEEPALIVE,
        const.EVENT_ATTACH,
        "AlarmUserManager.getUserInfoAll",
        "configManager.getConfig",
    }
)
READ_ONLY_CONFIG_NAMES = frozenset({"Alarm", "AlarmSubSystem"})
ALLOWED_CLIENT_TYPES = ("Web3.0", "Local")
FORBIDDEN_CLIENT_TYPE_PREFIXES = ("netkeyboard", "dahua3.0")

ARM_EVENT_CODES = frozenset(
    {
        "AreaArmModeChange",
        "GlobalAreaArmModeChange",
        "ArmingFailure",
        "GlobalArmingFailure",
    }
)
SKIP_DATA_FIELD_KEYS = frozenset(
    {
        "Mode",
        "Profile",
        "TriggerMode",
        "IsGlobal",
        "ParentEvent",
        "EventOptions",
        "AreaInfo",
        "Abnormal",
        "UTC",
        "RealUTC",
        "LocaleTime",
    }
)

FIELD_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,39}$")
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
IP_LIKE_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
PHONE_LIKE_RE = re.compile(r"^\+\d[\d\s()-]{5,}$")
HEX_CHARS = frozenset("0123456789abcdefABCDEF")

SECRET_KEY_FRAGMENTS = ("password", "passwd", "pin", "secret", "token", "duress")
ALLOWED_ACTIONS = frozenset({"Pulse", "Start", "Stop", "Confirm", ""})

_STRUCTURE_MAX_DEPTH = 6
_STRUCTURE_MAX_KEYS = 50
_CLASSIFY_MAX_DEPTH = 4
_CLASSIFY_MAX_LIST_ITEMS = 10


class ReadOnlyViolation(Exception):
    """Raised before any non-read-only DHIP call or unsafe clientType."""


def now() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


def check_client_type(client_type: str) -> None:
    """Reject clientType values known to trigger IPS blocks or disallowed modes."""
    if client_type.casefold().startswith(FORBIDDEN_CLIENT_TYPE_PREFIXES):
        raise ReadOnlyViolation(
            f"client type {client_type!r} is refused: network IPS flags it as a "
            "Dahua exploit and blocks traffic (use Web3.0 or Local)"
        )
    if client_type not in ALLOWED_CLIENT_TYPES:
        raise ReadOnlyViolation(
            f"client type {client_type!r} is not allowed; use one of {ALLOWED_CLIENT_TYPES}"
        )


def assert_read_only_call(method: str, params: Any = None) -> None:
    """Enforce the strict read-only DHIP method and parameter allowlist."""
    if method not in READ_ONLY_METHODS:
        raise ReadOnlyViolation(f"refusing non-read-only DHIP method {method!r}")
    if method == "configManager.getConfig":
        if (
            not isinstance(params, dict)
            or set(params.keys()) != {"name"}
            or params.get("name") not in READ_ONLY_CONFIG_NAMES
        ):
            raise ReadOnlyViolation(
                f"refusing configManager.getConfig with params {params!r}; "
                f"only {sorted(READ_ONLY_CONFIG_NAMES)} allowed"
            )
    elif method == "AlarmUserManager.getUserInfoAll":
        if params not in (None, {}):
            raise ReadOnlyViolation(
                "refusing AlarmUserManager.getUserInfoAll with non-empty params"
            )
    elif method == const.EVENT_ATTACH and params != {"codes": ["All"]}:
        raise ReadOnlyViolation("refusing eventManager.attach with unexpected params")


class ReadOnlyTransport:
    """Strict read-only facade over DHIPTransport using public methods only."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        timeout: float = 12.0,
        factory: Callable[..., DHIPTransport] = DHIPTransport,
    ) -> None:
        self._inner = factory(host, port, timeout=timeout)

    def connect(self) -> None:
        self._inner.connect()

    def close(self) -> None:
        self._inner.close()

    def set_timeout(self, timeout: float | None) -> None:
        self._inner.set_timeout(timeout)

    def login(
        self, user: str, password: str, client_type: str = "Web3.0"
    ) -> dict[str, Any]:
        check_client_type(client_type)
        assert_read_only_call(const.LOGIN)
        return self._inner.login(user, password, client_type)

    def read_table(
        self, method: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        assert_read_only_call(method, params)
        payload = {} if params is None else params
        return self._inner.call(method, payload, fragmented=True, max_fragments=128)

    def attach_all_events(self) -> dict[str, Any]:
        params = {"codes": ["All"]}
        assert_read_only_call(const.EVENT_ATTACH, params)
        resp, _ = self._inner.request(const.EVENT_ATTACH, params)
        if not resp.get("result"):
            raise DHIPError(f"eventManager.attach failed: {resp}")
        return resp

    def send_keepalive(self, timeout_seconds: int) -> int:
        assert_read_only_call(const.KEEPALIVE)
        return self._inner.send_request(
            const.KEEPALIVE, {"timeout": timeout_seconds, "active": True}
        )

    def recv_frame(self) -> tuple[dict[str, Any], bytes, dict[str, Any]]:
        return self._inner.recv_frame()


def structure_of(value: Any, depth: int = 0) -> Any:
    """Return key names, value types, and list lengths only (never scalar values)."""
    if depth >= _STRUCTURE_MAX_DEPTH:
        return "<max depth>"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, child) in enumerate(value.items()):
            if index >= _STRUCTURE_MAX_KEYS:
                out["<more keys>"] = len(value) - _STRUCTURE_MAX_KEYS
                break
            name = key if FIELD_NAME_RE.match(str(key)) else "<non-identifier key>"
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


class ReferenceMatcher:
    """In-memory index of ARC user and device names for symbolic field matching.

    Values remain strictly in memory and are never written to logs or output.
    """

    def __init__(self) -> None:
        self._by_value: dict[str, set[str]] = {}

    def _add(self, value: str, label: str) -> None:
        if value:
            self._by_value.setdefault(value, set()).add(label)

    def _walk_user(self, value: Any, prefix: str, depth: int = 0) -> None:
        if depth > 4:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                key_str = str(key)
                if any(frag in key_str.casefold() for frag in SECRET_KEY_FRAGMENTS):
                    continue
                safe_key = key_str if FIELD_NAME_RE.match(key_str) else "<field>"
                self._walk_user(child, f"{prefix}.{safe_key}", depth + 1)
        elif isinstance(value, list):
            for item in value:
                self._walk_user(item, f"{prefix}[]", depth + 1)
        elif isinstance(value, bool):
            return
        elif isinstance(value, int):
            self._add(str(value), prefix)
        elif isinstance(value, str):
            trimmed = value.strip()
            if trimmed:
                self._add(trimmed, prefix)

    def load_alarm_users(self, params: Any) -> int:
        users: Any = None
        if isinstance(params, dict):
            users = params.get("UserInfos")
            if users is None:
                users = params.get("Users")
            if users is None:
                users = params.get("table")
        elif isinstance(params, list):
            users = params
        if not isinstance(users, list):
            return 0
        count = 0
        for user in users:
            if not isinstance(user, dict):
                continue
            count += 1
            raw_ut = str(user.get("UserType") or "unknown").strip()
            user_type = raw_ut if SAFE_TOKEN_RE.match(raw_ut) else "other"
            self._walk_user(user, f"AlarmUser[{user_type}]", depth=0)
        return count

    def load_alarm_config(self, table: Any) -> int:
        rows: list[Any] = []
        if isinstance(table, list):
            rows = table
        elif isinstance(table, dict):
            rows = [v for v in table.values() if isinstance(v, dict)]
        count = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("Name") or "").strip()
            if not name:
                continue
            count += 1
            raw_sm = str(row.get("SenseMethod") or "unknown").strip()
            sense = raw_sm if SAFE_TOKEN_RE.match(raw_sm) else "other"
            self._add(name, f"Alarm[].Name({sense})")
        return count

    def load_subsystems(self, table: Any) -> int:
        if not isinstance(table, list):
            return 0
        count = 0
        for row in table:
            if not isinstance(row, dict):
                continue
            name = str(row.get("Name") or "").strip()
            if not name:
                continue
            count += 1
            self._add(name, "AlarmSubSystem[].Name")
        return count

    def lookup(self, text: str) -> list[str]:
        return sorted(self._by_value.get(text, ()))


def _length_bucket(length: int) -> str:
    if length == 0:
        return "0"
    if length <= 3:
        return "1-3"
    if length <= 6:
        return "4-6"
    if length <= 15:
        return "7-15"
    return "16+"


def _string_shape(trimmed: str) -> str:
    if not trimmed:
        return "empty"
    if IP_LIKE_RE.match(trimmed):
        return "ip_like"
    if "@" in trimmed and not any(ch.isspace() for ch in trimmed):
        return "email_like"
    if PHONE_LIKE_RE.match(trimmed):
        return "phone_like"
    if trimmed.isdigit():
        return "digits"
    if len(trimmed) >= 6 and all(ch in HEX_CHARS for ch in trimmed):
        return "hex_like"
    return "text"


class ValueClassifier:
    """Classify field values by shape, length bucket, reference match, and run tag.

    Sequential tags (v1, v2, ...) show equality within a single run without
    exposing raw values or hashes that could be brute-forced offline.
    """

    def __init__(self, matcher: ReferenceMatcher) -> None:
        self._matcher = matcher
        self._tags: dict[str, str] = {}

    def _tag(self, text: str) -> str:
        tag = self._tags.get(text)
        if tag is None:
            tag = f"v{len(self._tags) + 1}"
            self._tags[text] = tag
        return tag

    def classify(self, value: Any, depth: int = 0) -> dict[str, Any]:
        if depth >= _CLASSIFY_MAX_DEPTH:
            return {"type": "<max_depth>"}
        if value is None:
            return {"type": "null"}
        if isinstance(value, bool):
            return {"type": "bool", "value": value}
        if isinstance(value, int):
            text = str(value)
            return {
                "type": "int",
                "length_bucket": _length_bucket(len(str(abs(value)))),
                "value_tag": self._tag(text),
                "matches": self._matcher.lookup(text),
            }
        if isinstance(value, float):
            return {"type": "float"}
        if isinstance(value, str):
            trimmed = value.strip()
            if not trimmed:
                return {
                    "type": "str",
                    "shape": "empty",
                    "length_bucket": "0",
                    "matches": [],
                }
            return {
                "type": "str",
                "shape": _string_shape(trimmed),
                "length_bucket": _length_bucket(len(trimmed)),
                "value_tag": self._tag(trimmed),
                "matches": self._matcher.lookup(trimmed),
            }
        if isinstance(value, dict):
            return {
                "type": "dict",
                "keys": {
                    (
                        str(k) if FIELD_NAME_RE.match(str(k)) else "<non_id_key>"
                    ): self.classify(v, depth + 1)
                    for k, v in sorted(value.items(), key=lambda item: str(item[0]))
                },
            }
        if isinstance(value, list):
            return {
                "type": "list",
                "count": len(value),
                "items": [
                    self.classify(item, depth + 1)
                    for item in value[:_CLASSIFY_MAX_LIST_ITEMS]
                ],
            }
        return {"type": type(value).__name__}


def _safe_token(value: Any) -> str | None:
    if isinstance(value, str) and SAFE_TOKEN_RE.match(value):
        return value
    return None


def summarize_arm_event(
    event: dict[str, Any], classifier: ValueClassifier
) -> dict[str, Any]:
    """Summarize one arm/disarm/failure event without retaining any PII."""
    code = str(event.get("Code") or "")
    raw_action = str(event.get("Action") or "")
    action = raw_action if raw_action in ALLOWED_ACTIONS else "<other>"
    raw_index = event.get("Index")
    index = (
        raw_index
        if isinstance(raw_index, int) and not isinstance(raw_index, bool)
        else None
    )
    raw_data = event.get("Data")
    data = raw_data if isinstance(raw_data, dict) else {}

    is_global_raw = data.get("IsGlobal")
    is_global = is_global_raw if isinstance(is_global_raw, bool) else None

    data_keys = sorted(
        {str(k) if FIELD_NAME_RE.match(str(k)) else "<non_id_key>" for k in data}
    )
    fields = {
        (
            str(k) if FIELD_NAME_RE.match(str(k)) else "<non_id_key>"
        ): classifier.classify(v)
        for k, v in sorted(data.items(), key=lambda item: str(item[0]))
        if str(k) not in SKIP_DATA_FIELD_KEYS
    }
    return {
        "code": code,
        "action": action,
        "index": index,
        "mode": _safe_token(data.get("Mode")),
        "profile": _safe_token(data.get("Profile")),
        "trigger_mode": _safe_token(data.get("TriggerMode")),
        "is_global": is_global,
        "parent_event": _safe_token(data.get("ParentEvent")),
        "has_abnormal": bool(data.get("Abnormal")),
        "data_keys": data_keys,
        "fields": fields,
    }


MAX_OTHER_EVENTS = 500
_SMALL_INT_MAX = 99


def summarize_other_event(
    event: dict[str, Any], classifier: ValueClassifier, elapsed: float, seq: int
) -> dict[str, Any]:
    """Summarize a non-arm event (e.g. a detector's motion) without retaining PII.

    Keeps the code, action, event index, the redacted shape of ``Data`` and the
    raw value of small non-negative integers and booleans in top-level ``Data``
    fields (zone / detector indexes), but never strings or large numbers.
    """
    raw_action = str(event.get("Action") or "")
    raw_index = event.get("Index")
    raw_data = event.get("Data")
    data = raw_data if isinstance(raw_data, dict) else {}
    small: dict[str, Any] = {}
    for key, value in data.items():
        name = str(key) if FIELD_NAME_RE.match(str(key)) else "<non_id_key>"
        if isinstance(value, bool):
            small[name] = value
        elif isinstance(value, int) and 0 <= value <= _SMALL_INT_MAX:
            small[name] = value
    return {
        "seq": seq,
        "t_plus_s": round(elapsed, 1),
        "code": str(event.get("Code") or "")
        if SAFE_TOKEN_RE.match(str(event.get("Code") or ""))
        else "<other>",
        "action": raw_action if raw_action in ALLOWED_ACTIONS else "<other>",
        "index": raw_index
        if isinstance(raw_index, int) and not isinstance(raw_index, bool)
        else None,
        "data_structure": structure_of(raw_data),
        "small_values": dict(sorted(small.items())),
        "fields": {
            (
                str(k) if FIELD_NAME_RE.match(str(k)) else "<non_id_key>"
            ): classifier.classify(v)
            for k, v in sorted(data.items(), key=lambda item: str(item[0]))
        },
    }


def _read_reference_tables(
    transport: ReadOnlyTransport, matcher: ReferenceMatcher
) -> dict[str, Any]:
    """Read user, alarm device, and subsystem tables best-effort into RAM."""
    summary: dict[str, Any] = {}

    # 1. Alarm users (may be denied for non-admin users; never fail the probe)
    try:
        resp = transport.read_table("AlarmUserManager.getUserInfoAll")
        if resp.get("result"):
            params = resp.get("params")
            loaded = matcher.load_alarm_users(params)
            summary["alarm_users"] = {
                "ok": True,
                "error_code": None,
                "count": loaded,
                "structure": structure_of(params),
            }
        else:
            summary["alarm_users"] = {
                "ok": False,
                "error_code": (resp.get("error") or {}).get("code"),
                "count": 0,
                "structure": None,
            }
    except (DHIPError, OSError, TimeoutError) as exc:
        summary["alarm_users"] = {
            "ok": False,
            "error_code": getattr(exc, "code", None),
            "error": type(exc).__name__,
            "count": 0,
            "structure": None,
        }

    # 2. Alarm[] devices (keypads, keyfobs, zones)
    try:
        resp = transport.read_table("configManager.getConfig", {"name": "Alarm"})
        if resp.get("result"):
            table = (resp.get("params") or {}).get("table")
            loaded = matcher.load_alarm_config(table)
            summary["alarm_devices"] = {
                "ok": True,
                "error_code": None,
                "named_count": loaded,
            }
        else:
            summary["alarm_devices"] = {
                "ok": False,
                "error_code": (resp.get("error") or {}).get("code"),
                "named_count": 0,
            }
    except (DHIPError, OSError, TimeoutError) as exc:
        summary["alarm_devices"] = {
            "ok": False,
            "error_code": getattr(exc, "code", None),
            "error": type(exc).__name__,
            "named_count": 0,
        }

    # 3. AlarmSubSystem[] area names
    try:
        resp = transport.read_table(
            "configManager.getConfig", {"name": "AlarmSubSystem"}
        )
        if resp.get("result"):
            table = (resp.get("params") or {}).get("table")
            loaded = matcher.load_subsystems(table)
            summary["alarm_subsystems"] = {
                "ok": True,
                "error_code": None,
                "named_count": loaded,
            }
        else:
            summary["alarm_subsystems"] = {
                "ok": False,
                "error_code": (resp.get("error") or {}).get("code"),
                "named_count": 0,
            }
    except (DHIPError, OSError, TimeoutError) as exc:
        summary["alarm_subsystems"] = {
            "ok": False,
            "error_code": getattr(exc, "code", None),
            "error": type(exc).__name__,
            "named_count": 0,
        }

    return summary


def _format_local_preview(event: dict[str, Any]) -> str:
    data = event.get("Data") if isinstance(event.get("Data"), dict) else {}
    return (
        "[LOCAL ONLY - DO NOT POST] "
        f"code={event.get('Code')} "
        f"trigger={data.get('TriggerMode')!r} "
        f"data_name={data.get('Name')!r} "
        f"operator_info={json.dumps(data.get('OperatorInfo'), ensure_ascii=False)}"
    )


def run_probe(
    args: argparse.Namespace,
    password: str,
    *,
    emit: Callable[[str], None] = print,
    local_emit: Callable[[str], None] | None = None,
    factory: Callable[..., DHIPTransport] = DHIPTransport,
) -> dict[str, Any]:
    """Run one strictly read-only passive event-listening session."""
    check_client_type(args.client_type)
    if local_emit is None:
        local_emit = lambda line: print(line, file=sys.stderr)  # noqa: E731

    started_at = now()
    matcher = ReferenceMatcher()
    classifier = ValueClassifier(matcher)
    observed_codes: Counter[str] = Counter()
    arm_events: list[dict[str, Any]] = []
    other_events: list[dict[str, Any]] = []
    capture_other = bool(getattr(args, "capture_other_events", False))
    listen_started = time.monotonic()
    stopped_early = False

    transport = ReadOnlyTransport(args.host, args.port, timeout=12.0, factory=factory)
    try:
        transport.connect()
        login_resp = transport.login(args.user, password, args.client_type)
        params = login_resp.get("params") or {}
        keepalive_interval = max(15, int(params.get("keepAliveInterval", 60) or 60))

        reference_tables = _read_reference_tables(transport, matcher)
        transport.attach_all_events()

        emit(
            f"Listening read-only for up to {args.listen:.0f}s "
            "(arm/disarm via keypad PIN, NFC card, DMSS; press Ctrl+C to finish early)..."
        )
        deadline = time.monotonic() + max(0.0, float(args.listen))
        keepalive_period = max(15.0, keepalive_interval * 0.5)
        last_keepalive = time.monotonic()
        keepalive_req_id: int | None = None

        try:
            while True:
                if args.max_events > 0 and len(arm_events) >= args.max_events:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                now_mono = time.monotonic()
                if now_mono - last_keepalive >= keepalive_period:
                    keepalive_req_id = transport.send_keepalive(keepalive_interval)
                    last_keepalive = now_mono

                transport.set_timeout(min(1.0, remaining))
                try:
                    frame, _, _ = transport.recv_frame()
                except TimeoutError:
                    continue

                if (
                    keepalive_req_id is not None
                    and frame.get("id") == keepalive_req_id
                    and "result" in frame
                ):
                    continue

                frame_params = frame.get("params") or {}
                events = frame_params.get("eventList")
                if events is None:
                    events = [frame_params] if frame_params else []
                for event in events:
                    if not isinstance(event, dict) or not event:
                        continue
                    raw_code = str(event.get("Code") or "")
                    safe_code = raw_code if SAFE_TOKEN_RE.match(raw_code) else "<other>"
                    observed_codes[safe_code] += 1
                    if raw_code not in ARM_EVENT_CODES:
                        if capture_other and len(other_events) < MAX_OTHER_EVENTS:
                            other_events.append(
                                summarize_other_event(
                                    event,
                                    classifier,
                                    time.monotonic() - listen_started,
                                    len(other_events) + 1,
                                )
                            )
                        continue
                    summary = summarize_arm_event(event, classifier)
                    arm_events.append(summary)
                    op_field = summary["fields"].get("OperatorInfo") or {}
                    op_keys = sorted((op_field.get("keys") or {}).keys())
                    emit(
                        f"  captured {summary['code']} index={summary['index']} "
                        f"mode={summary['mode']} trigger={summary['trigger_mode']} "
                        f"operator_keys={op_keys}"
                    )
                    if getattr(args, "show_local_values", False):
                        local_emit(_format_local_preview(event))
                    if args.max_events > 0 and len(arm_events) >= args.max_events:
                        break
        except KeyboardInterrupt:
            stopped_early = True
            emit("Stopped early by user; writing collected summary.")
    finally:
        with contextlib.suppress(Exception):
            transport.close()

    return {
        "probe": "dahua_arc_operator_probe",
        "read_only": True,
        "started_at": started_at,
        "finished_at": now(),
        "stopped_early": stopped_early,
        "reference_tables": reference_tables,
        "observed_event_codes": dict(sorted(observed_codes.items())),
        "arm_events": arm_events,
        **({"other_events": other_events} if capture_other else {}),
    }


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--host", required=True, help="ARC IP address or hostname")
    parser.add_argument(
        "--port", type=int, default=const.DEFAULT_PORT, help="DHIP port (default 5000)"
    )
    parser.add_argument("--user", default="admin", help="ARC username (default admin)")
    parser.add_argument(
        "--client-type",
        default="Web3.0",
        choices=ALLOWED_CLIENT_TYPES,
        help="DHIP login clientType (default Web3.0)",
    )
    parser.add_argument(
        "--listen",
        type=float,
        default=180.0,
        help="seconds to listen for events (default 180; Ctrl+C stops early and saves)",
    )
    parser.add_argument(
        "--max-events",
        type=int,
        default=0,
        help="stop automatically after N arm/disarm/failure events (default 0 = wait for --listen)",
    )
    parser.add_argument(
        "--capture-other-events",
        action="store_true",
        help=(
            "also record a redacted summary of every non-arm event (for example a "
            "detector's motion event: code, action, index, Data shape, small "
            "integers/booleans only; strings are never written). Still read-only."
        ),
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="write pre-redacted JSON report to this path (otherwise prints JSON to stdout)",
    )
    parser.add_argument(
        "--show-local-values",
        action="store_true",
        help="print raw Data.Name and OperatorInfo to stderr only for local verification (never saved to --out)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    password = os.environ.get("ARC_PASSWORD") or (
        getpass.getpass("ARC password: ") if sys.stdin.isatty() else ""
    )
    if not password:
        print(
            "Set ARC_PASSWORD or run interactively for a password prompt "
            "(the password is never taken from the command line)."
        )
        return 2
    try:
        report = run_probe(args, password)
    except ReadOnlyViolation as exc:
        print(f"Refused: {exc}")
        return 2
    except (LoginError, DHIPError, OSError) as exc:
        print(f"Failed: {type(exc).__name__}: {exc}")
        return 1

    rendered = json.dumps(report, indent=2)
    if args.out:
        args.out.write_text(rendered, encoding="utf-8")
        print(f"Pre-redacted report written to {args.out}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
