# Changelog

All notable user-visible changes to Dahua ARC will be documented in this file.

The project uses semantic versioning for release tags where practical.

## [1.6.0] - 2026-12-31

### Added

- **More temperature sensors (#92)**: the ARD2231-W2 and ARD1731-W2 motion detectors, the ARA12-W2 and ARA13-W2 sirens and the ARK30T-W2 keypad now have a **Temperature** sensor, read at startup and on every periodic resync. The readings were confirmed on hardware.

## [1.5.0] - 2026-12-31

### Added

- **ARD1233-W2 temperature (#92)**: the wireless PIR detector now has a **Temperature** sensor, read at startup and on every periodic resync.

### Fixed

- **Temperature sensors stuck on Unknown (#92)**: some ARCs, such as an ARC3000H-W2, don't supply the serial numbers used to match readings to detectors. Those readings are now matched by device name. If two devices share a name, their temperature stays unknown. Not yet confirmed on hardware.

## [1.4.0] - 2026-12-29

### Added

- **ARD323-W2 temperature (#90)**: the door/window contact now has a **Temperature** sensor, read at startup and on every periodic resync. Confirmed on hardware.

### Changed

- **ARD324-W2 shock and tilt (#76)**: a shock or tilt in an armed area now counts as an alarm. It turns on the **Alarm** sensors and sets the alarm panels to `triggered` until the area is disarmed or the ARC clears the alarm, so **automations that react to an alarm will now run for shock and tilt too**. The ARC was confirmed on hardware to raise these alarms while armed Away. Shock and tilt never count as alarms in a disarmed area.

## [1.3.2] - 2026-12-23

### Security

- **Alarm code lockout**: wrong codes sent in parallel could bypass the lockout. Codes are now checked one at a time, and all panels of an ARC share one lockout.
- **Diagnostics**: client addresses, encoded passwords and the name of whoever armed or disarmed are now redacted. Check diagnostics files you shared from earlier versions.

## [1.3.1] - 2026-12-22

### Fixed

- **ARD323-W2 door/window contacts (#84)**: detectors reporting `SenseMethod=DoorMagnetism` are now classified as contacts instead of unclassified devices, so each gets an open/closed binary sensor, updated live. Confirmed on hardware while disarmed; not yet tested while armed.

## [1.3.0] - 2026-12-21

### Added

- **ARD324-W2 shock and tilt (#76)**: the detector now has **Shock** and **Tilt** binary sensors, driven live by the ARC's `ShockAlarm` and `TiltAlarm` events. The ARC sends these as very short pulses, so each sensor stays on for 5 seconds. Confirmed on hardware while armed Away; none were seen in tests while disarmed. They don't turn on the **Alarm** sensors.

### Changed

- **ARD324-W2 contact (#76)**: now also confirmed on hardware while armed.

## [1.2.0] - 2026-12-19

### Added

- **ARD324-W2 door detector (#76)**: the magnetic contact now appears as an open/closed binary sensor, updated live (confirmed on hardware while disarmed), and the detector's ambient temperature as a **Temperature** sensor. The temperature is read at startup and on every periodic resync (every 5 minutes by default). Shock and tilt are not exposed: their ARC signals have not been identified yet.

## [1.1.6] - 2026-12-18

### Fixed

- **ARD2231-W2 dual-tech detector (#78)**: detectors reporting `SenseMethod=DoubleMethod` are now classified as motion sensors instead of unclassified devices, so they get a motion entity and the "no primary alarm inputs" repair no longer appears. Unconfirmed on hardware; reports welcome on #78.

## [1.1.5] - 2026-12-18

### Changed

- **Research mode (#76)**: the LowRateWPAN poller now also samples paired wireless detectors when the system has no wireless motion sensor (for example a door contact such as the ARD324-W2), so its accessory status is recorded in diagnostics.

## [1.1.4] - 2026-12-16

### Fixed

- **Wireless detector tamper (#71)**: The radio **Tamper** sensor now turns on while the ARC reports a `SensorAbnormal` event for that detector, such as an opened cover, instead of relying only on the periodic status snapshot.

## [1.1.3] - 2026-12-15

### Fixed

- **ARD2631E-W2 curtain PIR detectors (#71)**: Wireless detectors reporting `SenseMethod: Curtain` are now classified as motion inputs and exposed as primary alarm inputs, instead of `unclassified_physical` with the "exposed no primary alarm inputs" repair. Realtime motion event mapping for these detectors is not included yet; it needs a captured event payload.

## [1.1.2] - 2026-12-05

### Fixed

- **Operator attribution in ARC & DMSS logs**: `AlarmRegion.setArmMode` now always includes `detail.armOptions` (`profile: "Auto"` on normal arm/disarm, `profile: "Force"` when force-arming) with `name` set to `<User>-HA` for Home Assistant user contexts (falling back to `"Home Assistant"` for system or headless triggers, capped to 31 UTF-8 bytes), and updates the alarm panel's `changed_by` attribute to match. This prevents `#user1#` placeholders and shifted open-zone names in DMSS logs while keeping user display names out of diagnostics and logs.
- **Live ARC3800H force-arm verification**: Confirmed on ARC3800H hardware that `detail.armOptions.profile = "Force"` arms past open zones and `detail.armOptions.name` populates DMSS operator logs.

## [1.1.1] - 2026-11-24

### Fixed

- **PIRCam event-loop blocking**: `DahuaArcPirCamera.extra_state_attributes` now reads `has_snapshot` from `PirCamMedia`'s in-memory cache (`has_cached_image`) instead of calling `fetch_pircam_image` on the Home Assistant event loop, keeping DHIP/HTTP fetches and disk caching strictly inside the executor job used by `async_camera_image`.
- **Arm code handling**: Kept the optional 4 to 8 digit Home Assistant arm/disarm code strictly inside Home Assistant as documented (`arm_code.py` and the options form) and removed code pass-through from `ArmCommand`, so `AlarmRegion.setArmMode` always authenticates with the stored ARC device password instead of failing when a user configures a Home Assistant code.

## [1.1.0] - 2026-11-23

### Added

- **Force-arming past open zones**: `AlarmRegion.setArmMode` now sends `detail.armOptions` (`profile: "Force"`) when force-arming is requested, matching Dahua's 2026 NetSDK (`dhnetsdk.dll`) wire format (live ARC3800H confirmation pending).
- **Force-arm option (`force_arm`)**: Opt-in checkbox under **Configure → Arm and disarm control** (off by default) lets standard **Arm home** and **Arm away** actions force-arm past open doors/windows until disarmed.
- **`dahua_arc.arm` entity action**: Arm any Dahua ARC panel entity with explicit `mode` (`home` / `away`), `force` (`true` / `false`), and optional `code`.

### Changed

- **Documentation & Marketplace readiness**: Added the one-click Home Assistant Marketplace badge and `dahua_arc.arm` action example in the README, updated supported release docs to `1.1.x`, and updated the arm-control protocol documentation for `AlarmRegion.setArmMode` and NetSDK-traced force-arming.

### Fixed

- **Open-zone refusal error formatting**: Parse `ZoneAbnormal` and `DeviceFault` from `AlarmRegion.setArmMode` refusal replies and resolve numeric `AlarmSource` IDs to zone names instead of raising `TypeError` when joining integer zone IDs.

## [1.0.7] - 2026-11-05

### Changed

- Tests run on the official `pytest-homeassistant` plugin, because `pytest-homeassistant-custom-component` is superseded and stops at Home Assistant 2026.10.
- Manifest declares the integration category (`security_safety.alarm_systems`) used by the Home Assistant Marketplace in 2026.11.
- README describes installing from the Marketplace on Home Assistant 2026.11 and newer.

## [1.0.6] - 2026-11-04

### Added

- **Fault sensor on wired inputs**: each MultiIO input with its own device gets a diagnostic `Fault` problem sensor, driven live by the ARC's `SensorAbnormal` events, with the raw status (for example `Break`) as an attribute. These events were previously only recorded in the diagnostics catalog, so a line fault that the ARC logs as "Lid was opened" was invisible in Home Assistant. Events are the only source: a fault already active when Home Assistant connects isn't visible, and a fault active across a reconnect reads unknown until its next event. It doesn't change the zone's alarm state or `alarm_triggered`.

## [1.0.5] - 2026-11-03

### Fixed

- **Key fob shown as a PIR camera**: after the ARC's peripherals are cleared and re-paired, a device's own `Alarm[]` row can keep the `SenseMethod` of whatever used that slot before. A key fob left as `PIRCam` was exposed as a motion sensor with a snapshot camera. The paired radio's AirFly model now wins for peripherals that are never detectors (key fobs `ARA24`, sirens `ARA13`, repeaters `ARA43`). Those rows are no longer primary zones and get no camera. Setup removes the zone and snapshot entities an earlier build created for them, and logs a warning naming the row.

## [1.0.4] - 2026-11-03

### Fixed

- MultiIO child devices are now found through Home Assistant's child-device registry lookup, so a moved input's existing device is detected.

## [1.0.3] - 2026-11-03

### Fixed

- Device registry lookups use the config-entry-scoped API where Home Assistant provides it, avoiding deprecation warnings.

## [1.0.2] - 2026-11-03

### Fixed

- A MultiIO input that moved to a different board no longer stops setup with `DeviceInfoError`. Home Assistant can't reparent a child device, so it is recreated under the new board.

## [1.0.1] - 2026-11-03

### Added

- Boards that report `MultiIOTransmitter`, as well as `MultiIOTransmitterP`, are discovered.
- Inputs named as radars get the motion device class.

## [1.0.0] - 2026-11-02

### Added

- **Native Hardware Arm & Disarm (`AlarmRegion.setArmMode`)**: Verified on Dahua ARC3800H hardware. Disassembled `dhnetsdk.dll` and reversed the operational RPC used by physical keypads and DMSS (`AlarmRegion.setArmMode`), completely resolving the `error 289407505: System Arming` configuration-table lock.
- **Physical Keypad Emulation**: Whole-system arm away, arm home, and disarm across all areas simultaneously with zero zone selection required.
- **Base64 User PIN Authentication**: Securely encodes the keypad PIN (`pwd: base64(pin)`) matching the ARC's internal `AlarmUserManager` database and authenticating physical keypad events.
- **1-Based Subsystem Addressing**: Correctly maps 0-based area indexes to Dahua's native 1-based area identifiers (`areas: [1..32]`).
- **Strict Home Assistant PIN Gating**: Cryptographic PBKDF2/SHA-256 code hashing and verification in Home Assistant with attempt rate-limiting and lockout. Disarm and arm actions strictly require PIN authentication when configured.
- **Per-Area Control Panels**: Individual area alarm control panel entities and dashboard tiles for granular control of zones/areas alongside the master whole-system panel.
- **Open-Zone Readiness & Fault Reporting**: Detailed open-zone discovery and refusal mapping when arming is blocked by unready detectors.
- **Wireless PIR & PIRCam Observability**: Real-time armed motion tracking (`AlarmLocal`), 5-second pulse hold timers, intrusion snapshot/video memory caching, and sensor diagnostics.
- **PIRCam Camera Platform & Persistent Snapshots**: PIR camera entities (`camera.*_latest_snapshot`) are universally available without requiring research mode. Generates a clean placeholder JPEG when awaiting initial events (preventing 0-byte downloads and "unsupported file format" viewer errors) and implements persistent disk caching across Home Assistant restarts.

### Fixed

- Eliminated `error 289407505: System Arming` caused by attempting to write to the installer configuration table `AreaArmMode` while the system was armed.
- Fixed `AlarmRegion.setArmMode` parameter rejection by supplying `pwd` and 1-based area indexes.
- Fixed PIR camera image download serving empty 0-byte payloads in Lovelace when research mode was disabled.
- **Dedicated Zone Sensor Naming**: Primary zone binary sensors that sit on their own dedicated device (a MultiIO child device or a radio device carrying only that single zone) now use the device's name (`_attr_name = None`), eliminating duplicate entity names in Home Assistant. Zones falling back to the root panel or sharing a multi-input radio device retain their specific zone names.
- **Readable Root Panel Device Name**: Root panel device uses the readable config entry title or `"Alarm Panel"` rather than the raw model string (`hub.device_type`), keeping the hardware model in the device `model` attribute and creating clean entity IDs.

## [0.6.0] - 2026-11-01

### Added

- Native panel DHIP arm/disarm command (`configManager.setConfig` targeting `AreaArmMode` table) verified on ARC3800H hardware.
- Native panel password/PIN arming: `AlarmControlPanel` forwards the keypad code or configured PIN directly to `ArmCommand(code=...)`. Bad device credentials or user codes trigger an explicit `arm_bad_device_password` error with codes scrubbed from logs and transcripts.
- Supervised arm probe tool (`scripts/arm_probe.py`): upgraded with `--instance` lifecycle management (`<service>.factory.instance` -> `object_id` -> `<service>.destroy`), `--sweep-instances` to probe candidate alarm services, and support for integer enum `0` and `"DisArm"` shapes.
- Wireless PIR observability: extended motion detection and 5-second pulse hold timer to standard wireless PIR detectors (`PassiveInfrared` / ARD1233) and PIRCam (`ARD1731-W2`).
- PIRCam media rescue: `PirCamMedia` downloads and caches intrusion video and snapshots (`last_alarm_temp_path` and `last_alarm_file_path`) in memory to preserve recordings before the ARC clears `/var/tmp`.
- PIRCam camera attributes: exposed `last_alarm_time`, `media_type`, and `file_path` on the camera entity.

### Removed

- Completely removed the relay-driven keyfob hardware workaround from configuration flows, hub, protocol models, repairs, options, translations, and documentation in favor of native panel password/PIN arming.

## [0.5.0] - 2026-10-22

### Added

- **Experimental:** optional arming through a relay-driven keyfob (removed in 0.6.0). The ARC's own arm command is not available to Home Assistant, but the ARC accepts arm and disarm from a paired keyfob, so with arm control on a new option **How commands are sent** can be set to *Paired keyfob pressed by relays*: choose the Home Assistant `button`, `switch` or `script` entities that press a spare keyfob's Home, Away and (opt-in) Disarm buttons. A whole-system alarm panel then presses them, with the result confirmed from the ARC's own events. One press per command and never a retry; a press with no confirmation fails as unconfirmed and says it may still have worked. Disarm is off by default and keeps the code check, SOS cannot be mapped, an unavailable relay is never pressed, a missing relay entity raises a repair, and diagnostics list the mapped modes without entity ids. The default setting is unchanged: arm control stays off and the integration read-only.
- Internal: the arm controller can issue a command through a sender instead of an RPC, and a new `KeyfobSender` presses one of three mapped buttons once.

### Changed

- Documentation: `docs/arm-control/02-protocol.md` records the arm-command search (every disarm-only trial, the key sweep, login client types, capabilities and user fields), the design note for keyfob arming was added, and the README explains why the integration cannot arm directly.
- `scripts/arm_probe.py` (developer tool, never shipped): supervised single-call trials with a hidden alarm-user code, disarm-only guards, `Zones`-based shapes, a read-only key sweep and a client-type probe limited to `Web3.0` and `Local` (a `NetKeyboard` login matches a Dahua-exploit IPS signature).

### Known limitations

- Keyfob arming is **not verified on hardware**. Which areas a keyfob controls, what it does with an open zone and whether there is an exit delay are open questions; follow the acceptance checklist before relying on it.
- The ARC's own arm and disarm command could not be found (see `docs/arm-control/02-protocol.md`), so the default remains read-only and arming through the integration needs a keyfob and relays.
- Home Assistant presses only the buttons you map. It cannot press SOS, and in this mode it has only the whole-system panel, not one per area.

## [0.4.5] - 2026-10-22

### Added

- Diagnostics now include the structure of `AlarmUserManager.getUserInfoAll` (`arm_state_probe.user_info_structure`): only key names, value types and counts, to see which fields an ARC user has. Every value is dropped, so no user names, codes or passwords are recorded.

## [0.4.4] - 2026-10-22

### Added

- Diagnostics now include `AlarmRegion.getCaps` and the method names (plus signature/help metadata) of the `AlarmUserManager` and `AlarmKeyboard` services (`arm_state_probe.alarm_region_caps`, `user_service_methods`, `user_service_metadata`), to find out how the ARC models arming users. Only `listMethod` and metadata calls are made for those services; no user data or codes are read.
- `scripts/arm_probe.py`: a standalone, never-shipped script for supervised single-call arm/disarm trials against a real ARC (developer tool; not part of the integration).

## [0.4.3] - 2026-10-21

### Added

- Diagnostics now include a read-only getter probe (`arm_state_probe.getter_probe`): `AlarmRegion.getArmMode`, `getZoneArmMode` and `getUserArmModeAuth` are called with several guessed parameter shapes and every result is recorded, to learn how the ARC addresses areas and zones. Only `get*` methods are called; nothing is changed on the ARC.

## [0.4.2] - 2026-10-21

### Fixed

- The arm-method metadata probe added in 0.4.1 was rejected by the ARC (`Request invalid param!`). It now tries several parameter shapes on one method, records every result under `arm_state_probe.method_metadata_probe`, and uses the first shape that works for the rest. Metadata only; no discovered method is called.

## [0.4.1] - 2026-10-21

### Added

- Groundwork for opt-in arm/disarm control (design in `docs/arm-control/`): a new **Allow Home Assistant to arm and disarm the ARC** option (off by default), an optional Home Assistant code stored only as a salted hash, standard alarm control panels, and a repair when arm control is on without a code.
- Diagnostics now include `system.methodSignature` and `system.methodHelp` results for the arm-related methods of the `alarm`, `alarmSubSystem`, `alarmSubregion` and `AlarmRegion` services (`arm_state_probe.method_metadata`), to help identify the ARC's arm command. Metadata only; no discovered method is called.

### Known limitations

- No arm or disarm command exists yet. The ARC's arm RPC has not been verified on hardware, so turning the option on only raises a repair saying arm control is not yet supported; no panels are created and nothing is sent to the ARC. The integration stays read-only.

## [0.4.0] - 2026-10-09

### Added

- Read-only alarm state from the ARC's `AlarmLocal` events: a system **Alarm** binary sensor and an **alarm** binary sensor per enabled Dahua area. An alarm stays on until the area is disarmed or the ARC sends `AlarmClear`, and its attributes list the zones that triggered it. Diagnostics include the alarm tracker.
- README section with example automations for arm-state and alarm alerts.

### Known limitations

- Alarms are verified on hardware only for an instant zone while armed Home. Entry-delay zones, 24-hour zones and PIR-camera alarms are expected to behave the same but are not yet verified.
- An alarm that starts while Home Assistant is disconnected from the ARC is not reported.

## [0.3.1] - 2026-09-29

### Fixed

- Arm state is now known at startup and after a reconnect instead of staying unknown until the next arm or disarm. It is read from the ARC's `AreaArmMode` table on every connect and periodic resync, which also corrects a missed arm event. A table read never overrides a newer event.

### Changed

- Away (`T`) is now verified on hardware.

## [0.3.0] - 2026-09-29

### Added

- Read-only arm state from the ARC's arm/disarm events: a system **Arm state** sensor, an **arm state** sensor per enabled Dahua area (with forced-arm and bypassed-zone attributes), and a **Last arming failure** sensor listing the open zones that refused an arm. States are unknown until the first arm or disarm after startup or a reconnect, because the ARC reports changes only.
- Diagnostics always include the arm-state tracker and a fresh read of the candidate arm-state tables and arm-related RPC method names.

## [0.2.0] - 2026-09-25

### Fixed

- A silently dead realtime connection (ARC power loss, pulled cable) is now detected within about two keepalive intervals. Inputs become unavailable and the integration reconnects, instead of showing stale state as live for up to an hour.
- Credentials rejected while running now start a reauthentication flow, and all background logins stop so the ARC account is not locked by repeated retries.
- A different ARC answering at the configured address now raises a repair issue instead of an endless reauthentication loop.
- Startup cleanup of pre-public v0.3 phantom entities no longer deletes a real input's entity when that input is briefly missing from the snapshot or was renamed.
- Zone names with non-Latin characters (for example Greek) are now decoded as UTF-8 instead of being garbled.
- Research mode: the PIRCam HTTP image fallback never succeeded, and JSON metadata containing escaped quotes broke file downloads.
- The device's "Visit" link now includes a non-default HTTP port.
- Running area matching from the options while the ARC was offline no longer wipes stored decisions.

### Changed

- Password fields are masked. The reconfigure form no longer sends the stored password to the browser; leave it empty to keep it.
- Diagnostics redact more personal data (user names, contact details, network addresses, locations, tokens). Research-only configuration tables are read only in research mode.
- Research mode offers detector-test buttons for every paired PIR camera, not just one hard-coded camera. Existing button entities keep their IDs.
- The docs now say that research mode's detector-test buttons write to the ARC.
- Area matching recognises possessive labels generically ("Annas Window" → "Anna Office"). The household-specific names are gone and the default confidence is 90% everywhere.
- The options flow keeps existing area decisions unless "Re-evaluate zones that already have a decision" is ticked.
- A zone event now redraws only the entities it affects. Diagnostic counters refresh every 30 seconds, and volatile attributes are no longer written to the recorder.
- Research-oriented diagnostic sensors are disabled by default for new installations. The last-event and last-frame sensors are proper timestamps. "Last realtime error" and "DHIP reconnects" stay available while offline.
- Stale devices that are no longer paired with the ARC can be deleted from the device page.
- Internal restructuring: the HA-independent `protocol/` and opt-in `research/` packages replace `api.py`, and the vendored DHIP transport gained public request helpers.
- CI runs one test suite, with end-to-end tests against an in-process fake ARC and a coverage floor. The release workflow reuses the validation workflow.

## [0.1.0] - 2026-09-21

### Added

- Local-only, read-only Home Assistant integration for Dahua ARC3800H alarm-input state.
- CGI discovery of the configured `Alarm[]` table.
- DHIP TCP/5000 authoritative snapshots and realtime `AlarmInputSourceSignal` processing.
- Wired MultiIO input support and verified primary wireless sensor inputs.
- Startup reconciliation, fragmented snapshot handling, duplicate-event handling, keepalive, reconnect, and stale-state rejection.
- Home Assistant config flow and reauthentication.
- Diagnostics with sensitive-data redaction.
- Repairs support.
- Smart Home Assistant area matching with persisted per-zone decisions and protection for manual user area assignments.
- Logical child-device handling for MultiIO inputs on Home Assistant 2026.9+.
- Experimental PIRCam / LowRateWPAN research tooling behind an explicit opt-in feature flag.
- Python 3.14 / Home Assistant 2026.9 runtime tests, protocol tests, Ruff checks, security lint, package validation, Hassfest, and HACS validation.
- Contributor guide with protocol-evidence, privacy, compatibility, and testing requirements.
- Structured GitHub issue forms for bugs, feature requests, and new device/protocol observations.
- Pull request checklist.
- Release automation with tag/manifest validation, dynamic package naming, preflight validation, changelog notes, and GitHub Release creation/update.

### Known limitations

- No alarm-control-panel entity is exposed because partition arm/disarm state and control are not yet verified.
- Wireless PIR motion is not claimed as a production-supported path.
- Research-mode PIRCam / LowRateWPAN behavior does not feed production wired-zone state.
- Live hardware restart/outage and upgrade behavior should still be validated on each relevant ARC/firmware combination before relying on the integration for alarm-dependent automations.

[Unreleased]: https://github.com/kmich/ha_dahua_arc/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.5...v0.5.0
[0.4.5]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.4...v0.4.5
[0.4.4]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.3...v0.4.4
[0.4.3]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.2...v0.4.3
[0.4.2]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/kmich/ha_dahua_arc/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/kmich/ha_dahua_arc/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/kmich/ha_dahua_arc/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/kmich/ha_dahua_arc/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kmich/ha_dahua_arc/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kmich/ha_dahua_arc/releases/tag/v0.1.0
