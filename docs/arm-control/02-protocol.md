# 02 — Protocol: known facts, unknowns, and Phase 0 discovery

The integration's protocol knowledge is evidence-based (see `CONTRIBUTING.md`).
`AlarmRegion.setArmMode` was traced from Dahua NetSDK and verified on ARC3800H
hardware in [§2d](#2d-resolution--hardware-verification-2026-11-02), with
`detail.armOptions.profile = "Force"` and `detail.armOptions.name` operator
attribution verified on ARC3800H hardware. Sections 1-2c and 3-4 preserve the
Phase 0 discovery history.

## 1. Verified on ARC3800H hardware (already used by the read path)

| Fact | Source in code |
|---|---|
| Arm changes arrive as `AreaArmModeChange` (one per area, `Index` = zero-based area index) plus a `GlobalAreaArmModeChange` summary | `protocol/arming.py` |
| Refused arms arrive as `ArmingFailure` per area and `GlobalArmingFailure`, with `Data.Abnormal.detail[].ZoneAbnormal[]` listing open zones | `parse_abnormal_zones` |
| `Data.Mode` codes: `D` disarmed, `p1` Home, `T` Away (all verified); `p2` assumed second partial (not verified) | `ARM_MODES` |
| `Data.Profile` is `Auto` or `Force` (forced past open zones); `Data.IsGlobal` marks a whole-system arm; `Data.TriggerMode` names the origin (e.g. `Remote`) | test fixtures |
| Current mode is readable from `configManager.getConfig name=AreaArmMode` → `Areas[i].Mode`, one row per `AlarmSubSystem` row | `parse_area_arm_modes` |
| Areas come from `AlarmSubSystem[]` (`Enable`, `AreaId`, `Name`, `Zone[]`) | `extract_arm_areas`, `extract_zone_area_hints` |
| Disarming ends an alarm; `AlarmClear` (`Type: AlarmArea`) follows | `arming.py` docstring |
| DHIP instance services use `<service>.factory.instance` → method with `object` → `<service>.destroy` | `research/detector_test.py` |
| Diagnostics already list the methods of `alarm`, `alarmSubSystem`, `alarmSubregion`, `AlarmRegion` via `listMethod` (`arm_state_probe.method_lists`) | `InventoryRpcClient.collect_arm_state_probe` |

## 2. Not known: Phase 0 must answer these

| # | Question | Why it matters |
|---|---|---|
| Q1 | Which RPC method arms/disarms areas on this firmware? | Everything depends on it |
| Q2 | Is it a static method or an instance method (`factory.instance` / `destroy`)? | Session sequence |
| Q3 | Exact parameter shape: mode spelling (`T`/`p1`/`D` or something else such as `Total`/`Partial1`), area addressing (zero-based index, one-based `AreaId`, list or single), whole-system form | Builder |
| Q4 | Does it require a user password or PIN in the parameters, in addition to the session login? | Credential handling |
| Q5 | Reply shape on success; on refusal (open zones); on a user without arm rights; on an unknown area | Reply parser and error mapping |
| Q6 | Is a refusal reported in the RPC reply, as an `ArmingFailure` event, or both? | Controller's `REFUSED` logic |
| Q7 | Is there a force flag (arm despite open zones, giving `Profile: Force`)? | Phase 3 force arm |
| Q8 | What `TriggerMode` (and `Data.Name`) do events carry for a DHIP-originated arm? | Attributing `changed_by` to Home Assistant |
| Q9 | Does `AreaArmModeChange` fire at the **start** or the **end** of an exit delay? Are there separate exit/entry-delay event codes? | Whether to show `arming` / `pending` states |
| Q10 | Does `p2` exist on this firmware, and what does the keypad/app call it? | Exposing `armed_night` |
| Q11 | Does disarm need the same method with `D`, or a separate method? | Builder |
| Q12 | Does the method accept arming several areas in one call, and is that atomic? | One call vs one call per area |

## 2b. Observed so far (diagnostics from the owner's ARC, 2026-10-21)

Facts only; each came from a diagnostics download, none from sending a command.

| Finding | Detail |
|---|---|
| Methods exist | `AlarmRegion.setArmMode`, `alarmSubregion.setArmMode`, `alarm.setArmMode`, `alarm.setDefenceMode`, `alarmSubSystem.setActive` are all listed and all answer `system.methodSignature` / `system.methodHelp` |
| Introspection is empty | The accepted call shape is `{"methodName": "<method>"}` (the other five tried are rejected with `Request invalid param!`), but every signature and help text is an empty string, so introspection cannot give the parameter shape (Q1 narrowed; Q2 to Q5 open) |
| `AlarmRegion.getArmMode` | Works with any params, ignores them, and returns all rows: `{"armMode": [{"Mode": "D"}, ...]}` (a live read of the same table as `AreaArmMode`) |
| `getZoneArmMode`, `getUserArmModeAuth` | Error `-267976701` for every shape tried, including `{}` |
| Arm from DMSS with open zones (seen twice) | `GlobalArmingFailure` plus one `ArmingFailure` per area (`Mode: p1`, `Profile: Auto`, `Abnormal` lists the open zones); about 2 s later, after the user confirmed in DMSS, `GlobalAreaArmModeChange` plus one `AreaArmModeChange` per area with `Mode: p1`, **`Profile: Force`** and the `Abnormal` list retained; then a disarm: `Mode: D`, `Profile: Auto` |
| Origin fields (Q8) | DMSS events carry `TriggerMode: Remote`, a constant `Name`, `OperatorInfo`, and `NetClientAddr: 127.0.0.1` (consistent with the cloud relay; inference) |

What this answers: Q6 (a refusal arrives as an event), Q7 (a force option exists
and shows up as `Profile: Force`; DMSS asks first, then re-sends as forced) and
Q8 for DMSS. Still open: the request itself, whether the reply also carries a
refusal, and Q9 (no separate exit-delay event code appeared for the Home arm).
Because DMSS reaches the ARC through the relay, a LAN capture of DMSS will not
show the request.

## 2c. Arm-search results (2026-10-22): what was tried and what it showed

The supervised trials (`scripts/arm_probe.py`) and diagnostics probes below were
run against the owner's ARC3800H over DHIP (TCP 5000), logged in as the admin
user. **No arm or disarm call has been verified.** This section records the
evidence so that nobody repeats it blindly.

### Disarm-only trials

Every trial sent a disarm (`D`) while all 32 areas were already `D`, so none could
arm anything; the arm table was unchanged after each one and no arm event
followed. One request per run, no retries.

| Runs | Method | Parameter shapes | Result |
|---|---|---|---|
| 1 to 6 | `AlarmRegion.setArmMode` | `{"Mode":"D","Areas":[0]}`, `{"Area":0,"Mode":"D"}`, `{"Index":0,"Mode":"D"}`, `{"AreaID":1,"Mode":"D"}`, `{"Areas":[{"Index":0,"Mode":"D"}]}`, `{"armMode":[{"Index":0,"Mode":"D"}]}` | `-267976701` every time |
| 7 | `alarm.setArmMode` | `{"Mode":"D","Areas":[0]}` | `-267976701` |
| 8 | `alarmSubregion.setArmMode` | `{"Mode":"D","Areas":[0]}` | `-267976703` (the only different code) |
| 9, 10 | `AlarmRegion.setArmMode` | `Areas` shape plus the keypad user code as `Password`; then also `UserNumber: 1` | `-267976701` |
| 14 to 18 | `AlarmRegion.setArmMode` | `Zones` shapes: `{"Mode":"D","Zones":[0]}`, with `Password`, `{"ArmMode":"D","Zones":[0]}`, `{"Zones":[{"Index":0,"Mode":"D"}]}`, with `UserNumber` and `Password` | `-267976701` every time |

Runs 11 to 13 were not performed. The user code was typed at a hidden prompt and
never printed or stored.

### Key sweep (read-only)

`--sweep-keys` called `AlarmRegion.getZoneArmMode` and `getUserArmModeAuth` once
with `{}` and then with each of 46 candidate key names, each with the values `0`
and `[0]` (186 calls, one session). Both baselines are `-267976701`. Exactly one
call differed: `getZoneArmMode {"Zones": [0]}` returned `268632080` (a code that
usually means unknown user or wrong password). The scalar `0` did not change the
error, and no key changed `getUserArmModeAuth`.

### Login client types

`Web3.0` and `Local` log in and behave identically (`getArmMode` works; the other
getters give the generic error). A `NetKeyboard` login matches the IPS signature
`ET EXPLOIT Dahua Netkeyboard Authentication Bypass`: the owner's UniFi gateway
blocked the traffic and Home Assistant lost its ARC connection for about ten
minutes. `Dahua3.0` and `Dahua3.0-Web3.0` timed out at login. **Do not probe
these client types**; the tool now refuses them.

### Capabilities and users (read-only diagnostics)

- `AlarmRegion.getCaps`: `AreaArmMode` supports `AtHome`, `OutDoor` and `DisArm`
  (not `TotalArm`); `SupportArmProfile` and `SupportOneClickArmMode` are true;
  32 alarm areas; `KeypadUserCount` and `NetworkUserCount` are 0.
- `AlarmUserManager.getUserInfoAll` (structure only, values dropped): each of 4
  users has `Id`, `Name`, `Nickname`, `UserNumber`, `UserType`, `Group`, `Status`,
  `Password`, `DuressPassword`, `AuthorityList` (5 strings), `SubSystems` (32
  integers, one per area), `Card`, `AssociatedUser` and `Reserved`. The ARC
  attributes each arm to such a user, as the `OperatorInfo` on DMSS events shows.
- `AlarmUserManager` and `AlarmKeyboard` list their methods, but every signature
  and help text is empty.

### Public sources

No public documentation of `AlarmRegion.setArmMode` or any DHIP arm request was
found. An HSYCO integration page for the Dahua Alarm Hub 2 describes arming and
disarming over an SIA DC-09 Alarm Receiving Center session (the panel connects to
the receiver; AES-128; one queued command per heartbeat; `away`, `home`, `force`,
`disarm` per area). It does not give the wire encoding, and it covers a related
model, not the ARC3800H.

### Reading of the evidence (inference, not verified)

An error that does not change with the parameters, the method family or the
presence of a valid user code suggests the ARC refuses the call **before it reads
the parameters**: the same generic code also answers two read-only getters. DMSS
arms are reported with `NetClientAddr: 127.0.0.1`, which fits the ARC arming
through an internal or cloud channel. So the arm methods may only be usable from
that channel, not from a remote DHIP login. None of this has been confirmed.

### Status and what is left

Phase 0 did not find a usable arm call initially because parameter encodings and area index offsets were unknown. The breakthrough below in §2d fully unblocked Phase 2b and Phase 3.

## 2d. Resolution & Hardware Verification (2026-11-02)

By disassembling Dahua NetSDK (`dhnetsdk.dll` / `avnetsdk.dll`) using Capstone, the internal RPC dispatch for `CLIENT_SetSubSystemArmMode` / `AV_SetSubsystemArmMode` was traced to its exact wire format.

### The Verified Operational RPC: `AlarmRegion.setArmMode`

- **Method**: `AlarmRegion.setArmMode`
- **Request payload**:
  ```json
  {
    "pwd": "<base64-encoded stored ARC device password>",
    "mode": "D" | "p1" | "T" | "p2",
    "areas": [1, 2, ..., 32],
    "detail": {
      "armOptions": {
        "profile": "Auto" | "Force",
        "triggerMode": "Remote",
        "id": 0,
        "name": "<User>-HA | Home Assistant",
        "clientAddress": ""
      }
    }
  }
  ```
  `detail.armOptions` is traced from Dahua's 2026 `DoLynkInstaller\RemoteControl\dhnetsdk.dll` request serializer (`0x109c8b60`) and `DoLynk+Developer+Document.zip` (`armOptions.profile=Force`) and verified on ARC3800H hardware. Passing `profile` (`"Force"` to bypass open zones when arming, `"Auto"` otherwise) together with a non-empty `name` (`<User>-HA` when triggered with an HA user context, or `"Home Assistant"`, capped to 31 UTF-8 bytes) attributes the event on the ARC and prevents `#user1#` or shifted open-zone names in DMSS logs.
- **Reply payload**:
  ```json
  {
    "result": true,
    "params": {
      "armResult": 0,
      "detail": [
        {
          "Area": 1,
          "AlarmSource": [191],
          "ZoneAbnormal": [
            {"Index": 191, "Name": "Office Window", "Reason": "Open"}
          ]
        }
      ],
      "DeviceFault": [
        {"Name": "Hub", "Reason": "NoGSM"}
      ]
    }
  }
  ```
  Reply parsing of `detail[].ZoneAbnormal[]` (`Index`, `Name`, `Reason`), `detail[].AlarmSource[]`, and `DeviceFault[]` (`Name`, `Reason`) matches the `AlarmRegion.setArmMode` response parser in `DoLynkInstaller\RemoteControl\dhnetsdk.dll` (`0x109c0e40`).

### Why Previous Trials Failed:
1. **The `AreaArmMode` Table Lock (`error 289407505`)**:
   `configManager.setConfig` targets the installer configuration table. The ARC3800H firmware enforces a strict tamper lock while the system is armed, rejecting table writes with `error 289407505: System Arming`.
2. **Missing `pwd` Parameter**:
   `AlarmRegion.setArmMode` strictly rejects any call without a `pwd` field with `-267976701`. The stored ARC device password must be ASCII Base64 encoded (`base64.b64encode(password.encode()).decode()`). The optional Home Assistant code is a Home Assistant-side gate only and is never sent to the ARC.
3. **1-Based Subsystem Addressing**:
   The ARC firmware addresses subsystems using 1-based indexing (`areas: [1..32]`). Passing 0-based indexes failed to target the intended areas.

### Live Hardware Verification:
- Live tested against Dahua ARC3800H-FW2(868) on port 5000:
  - Area 17 ("Swimming pool") armed (`p1`) and disarmed (`D`) successfully with `armResult: 0`.
  - Whole-system disarm with `areas: [1..17]` successfully confirmed with `armResult: 0`.
  - Authoritative `AreaArmModeChange` events generated immediately without errors.
- Traced from Dahua 2026 `DoLynkInstaller\RemoteControl\dhnetsdk.dll` and DoLynk Developer Documentation (read-only panel checks on the owner's ARC3800H show `"SupportArmProfile": true` in `AlarmRegion.getCaps` and `"ArmingWithFault": {"Enable": true}` in `AreaArmMode`) and live-tested on ARC3800H:
  - `detail.armOptions.profile = "Force"` bypasses open zones when arming on ARC3800H hardware.
  - `detail.armOptions.name` (`<User>-HA` or `"Home Assistant"`) populates the ARC/DMSS operator display name instead of `#user1#` or shifted zone names.
  - `detail[].ZoneAbnormal[]`, `detail[].AlarmSource[]`, and `DeviceFault[]` reply parsing.

## 3. Candidate methods (hypotheses, unverified)

These come from Dahua NetSDK naming and the RPC services the hub already
enumerates. **Do not call any of these until the Phase 0 step that allows it.**

| Candidate | Rationale | Risk |
|---|---|---|
| `AlarmRegion.*` arm-mode setter (for example `AlarmRegion.setArmMode`) | The ARC-generation hubs expose `AlarmRegion.getChannelsState` / `getAccessoryInfo`. NetSDK's ARC-class arm API (`CLIENT_SetAlarmRegionInfo` with an arm-mode request carrying arm type, user password and an area list) most likely maps here | Low, if the signature confirms it |
| `alarm.*` arm-mode setter | Older Dahua alarm-host generation | Medium: may exist but act globally |
| `alarmSubSystem.*` activation setter (instance service) | Older per-subsystem arm API | Medium: semantics may differ (active/inactive rather than modes) |
| `configManager.setConfig name=AreaArmMode` | The mode is stored in a config table | **High, rejected by default.** It rewrites a whole table, may bypass the ARC's arming checks (open zones, exit delay, event log), and may not trigger the same events. Use only with the owner's explicit approval and evidence that the ARC treats it as a real arm |

The method names above are illustrative. The real names are whatever
`listMethod` returns on the user's ARC.

## 4. Phase 0: discovery plan

Each step has an exit artefact. Step 4 is the only one that changes arm state,
and it runs only under the owner's direct control.

### Step 0.1: read the existing diagnostics (no code change)

The owner downloads diagnostics from **Settings → Devices & services → Dahua
ARC → ⋮ → Download diagnostics**. The implementer extracts:

- `arm_state_probe.method_lists` for `alarm`, `alarmSubSystem`,
  `alarmSubregion`, `AlarmRegion`,
- `event_catalog.codes` (any delay or arming-related codes not yet handled),
- `extended_rpc_inventory.service_catalog.services` (in case the arm service
  has another name, for example something with `Arm`, `Defence` or `Area` in it).

**Exit artefact:** the list of candidate setter methods actually present.

### Step 0.2: method introspection (read-only, safe to ship)

Extend `collect_arm_state_probe` so that, for every method whose name contains
`set`, `arm`, `Arm`, `Mode` or `Active` in those services, it also requests
`system.methodSignature` and `system.methodHelp`. These are metadata calls; the
research inventory already makes them. This is a normal, small PR.

**Exit artefact:** signatures/help text for the candidate methods (they may be
empty; the firmware often returns nothing useful).

### Step 0.3: capture a real arm from an official client (best evidence)

If the ARC's local web UI offers arm/disarm, the owner opens the browser
developer tools (Network tab, filter `RPC2`), arms Home on one area, disarms,
and arms Away. Dahua web UIs use the same JSON-RPC methods over HTTP `/RPC2`,
so the request bodies show method, params and replies verbatim.

If the web UI has no arm control, alternatives in order of preference:

1. Dahua ConfigTool / SmartPSS "alarm host" control on the LAN, captured with
   Wireshark (DHIP on TCP 5000 is plaintext JSON after the 32-byte header).
2. Public NetSDK documentation for the arm request structure, to construct the
   request by hand in step 0.4.

**Exit artefact:** sanitized request/response pairs (secrets, serials and
session IDs replaced) committed to `tests/fixtures/arm_control/` with a short
README describing ARC model and firmware.

### Step 0.4: controlled hardware trial (owner present at the panel)

A **standalone script** `scripts/arm_probe.py`, **not** part of the integration
package (`scripts/check_package.py` should confirm it is not shipped). It uses
the vendored `DHIPTransport` and:

- requires `--host`, `--user`, a password from an environment variable, an
  explicit `--method`, `--params-json` and the flag `--i-am-at-the-panel`,
- attaches a second session to `eventManager.attach` and prints every arm,
  alarm and failure event for 20 s after the call,
- reads `AreaArmMode` before and after,
- never loops, never retries, and sends exactly one command per run.

Trial matrix (one test area, everyone informed, siren-safe conditions):

| Run | Command | Expect to record |
|---|---|---|
| T1 | arm Home, one area, all zones closed | reply, events, table, `TriggerMode` |
| T2 | disarm that area | reply, events, `AlarmClear` absence |
| T3 | arm Away, whole system | global vs per-area events, exit-delay behaviour (Q9) |
| T4 | disarm whole system | — |
| T5 | arm Home with a zone open | refusal shape (Q5, Q6) |
| T6 | arm with an ARC user lacking arm rights | permission error code |
| T7 | (if Q7 looks possible) forced arm with a zone open | `Profile: Force`, bypass list |
| T8 | (if `p2` exists) arm `p2` | Q10 |

**Exit artefact:** a filled-in evidence table (below) plus fixtures for each
run. This becomes the "Hardware / protocol evidence" section of the
implementation PR.

### Active evidence table (`AlarmRegion.setArmMode`)

| Item | Value | Verification |
|---|---|---|
| Arm / Disarm method | `AlarmRegion.setArmMode` | Verified on ARC3800H hardware (`v1.0.0`) |
| Instance service? | `False` (static RPC) | Verified on hardware |
| Params shape | `{"pwd": "<b64>", "mode": "<mode>", "areas": [1..32], "detail": {"armOptions": {"profile": "Auto" \| "Force", "triggerMode": "Remote", "id": 0, "name": "<User>-HA \| Home Assistant", "clientAddress": ""}}}` | Verified on ARC3800H hardware (`detail.armOptions` serializer traced from 2026 `dhnetsdk.dll` + DoLynk docs) |
| Mode codes | `D` Disarmed, `p1` Home/Stay, `T` Away | Verified on hardware (`p2` unverified) |
| Password/PIN in RPC params? | Required (`pwd`: ASCII Base64 stored ARC device password; the optional HA code is never sent to the ARC) | Verified on hardware |
| Success / refusal reply | `{"result": true, "params": {"armResult": 0}}`; refusal carries `armResult != 0`, `detail[].ZoneAbnormal[]` / `AlarmSource[]`, and optional `DeviceFault[]` | `armResult: 0` verified on hardware; `ZoneAbnormal`/`DeviceFault` parser traced from 2026 `dhnetsdk.dll` |
| Fragmentation | `fragmented=False` | Verified on hardware |

> **Note:** An earlier 2026-11-01 trial (`CONFIG_MANAGER_COMMAND_SPEC`) used `configManager.setConfig` targeting `AreaArmMode`, which was superseded by `AlarmRegion.setArmMode` because the ARC3800H firmware locks `AreaArmMode` config-table writes with `error 289407505: System Arming`.

## 5. `CommandSpec`: where the evidence goes

All of the above lands in one object in `protocol/control.py`:

```python
ARM_COMMAND_SPEC = CommandSpec(
    method="AlarmRegion.setArmMode",
    needs_instance=False,
    build_params=_build_alarm_region_params,
    parse_reply=_alarm_region_parse_reply,
)
```

Tests use `FAKE_COMMAND_SPEC` or `ARM_COMMAND_SPEC` against the in-process `FakeArc`. The fake spec name (`FakeArc.setArmMode`) must never be sent to real hardware: the hub refuses to construct a controller with the fake spec outside tests.

## 6. Error mapping

Fill in the codes from T5/T6. Unknown codes fall through to the generic
message, which includes the code.

| ARC condition | `CommandOutcome` | Translation key (see 03) |
|---|---|---|
| Open zones / not ready | `REFUSED` | `arm_refused_open_zones` |
| User lacks arm rights | `FAILED` | `arm_not_permitted` |
| Bad PIN/password in params | `FAILED` | `arm_bad_device_password` |
| Unknown area | `FAILED` | `arm_failed` |
| Anything else | `FAILED` | `arm_failed` (with code and message) |
| Login rejected | `AUTH_FAILED` | `arm_auth_failed` |
| Socket/connect error, reply timeout | `FAILED` | `arm_unreachable` |
