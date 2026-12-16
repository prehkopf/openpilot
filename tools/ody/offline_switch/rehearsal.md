# RP-75 parked rehearsal gates

The three candidate revisions share AGNOS 19.9 and matching bench-signed Panda binaries. The intended device, its actual Panda signature and exact ARM application bundles still need verification. This gate covers a separate named parked rehearsal under the Christmas software hold.

```mermaid
flowchart TD
  baseline["Verified Kennesaw app, settings root and recovery copy"] --> ready{"Exact bundle, platform and parked evidence verified?"}
  ready -->|No| hold["Keep the current app and record the missing evidence"]
  ready -->|Yes| stage["Record the trial app and settings-root identities together"]
  stage --> safe{"Parked evidence still valid and updater idle?"}
  safe -->|No| freeze["Freeze transitions and stop the trial"]
  safe -->|Yes| boot["One supervised application launch"]
  boot --> healthy{"Current trial identity and health confirmed?"}
  healthy -->|Yes| check["Verify settings, models and another clean boot"]
  healthy -->|No| recover{"Safe parked evidence still valid?"}
  recover -->|Yes| baseline
  recover -->|No| freeze
```

## Evidence before activation

| Gate | Required observation |
| --- | --- |
| Exact application bundle | ARM64 prebuilt app and native libraries, hydrated LFS and model files, exact runtime dependency provenance, matching commit metadata. Verify loader and import closure against the intended AGNOS 19.9 system and Python environment. The six generated model outputs need the Qualcomm target and the exact tinygrad and runner pins. |
| Platform and unchanged firmware | Verify `/VERSION`, current boot slot and the actual Panda signature. Compare it to the expected signed H7 image for each trial build. Existing `pandad` connection logs record a 16-hex-character signature prefix. Full signature verification needs separate evidence. If the signatures differ, stop and review the proposed firmware action separately. |
| Recovery baseline | Keep a verified Kennesaw copy outside the updater's staging area and confirm it works with the present platform. Reserve separate space for the trial, that fallback, offline maps, logs and the existing system's needs. |
| Update coordination | The existing launcher can consume `/data/safe_staging/finalized`, and the offroad updater can fetch moving refs and replace staging. Require an idle updater and absent pending overlay while selecting and booting. Preserve normal update readiness and engagement checks. |
| Parked evidence | Use a physically isolated bench or a separately reviewed source of fresh, positive parked evidence for the entire operation. `not started` alone is insufficient. The manager runs `card` and `selfdrived` only onroad, so their signals may disappear when the van goes offroad. Missing or stale evidence disarms changes, including a pending fallback. |
| Settings and models | Keep the selected app and its settings root paired through startup, interruption and fallback. Verify both Params clients and consumers outside that namespace. The modem reads `/data/params/d` directly, the on-device model directory is shared, and the launcher maintains a global `/data/pythonpath`. Check the selected model, the intended power-off timer and offline maps. RP-71 covers its separately approved map work. |
| Trial and fallback | Tie a health acknowledgement to the exact bundle identity and trial nonce. Inspect the expected manager and required process health. The launcher can remain alive after the manager exits. Check return to Kennesaw and a second clean parked boot, including settings and absence of OS or firmware changes. |

The PC bench has verified artifact integrity, journaling, stale acknowledgements and fallback after process exits on either side of an atomic directory exchange. Its gate and updater lock are supplied by the test runner. The intended device's AGNOS and Panda state, actual parked signals, normal updater lifecycle and Qualcomm model startup need their own evidence. [Offline bench results](README.md)

## Read-only parked survey

A separate approval can cover a read-only survey on the existing Kennesaw installation with the van parked and Patrick present. Record app and OS identity, boot slot, available disk space, updater and staged-overlay state, and firmware identity where existing telemetry exposes it. Observe whether the already-published gear, speed, engagement and ignition signals stay fresh through the ordinary awake-to-offroad transition. Record signal gaps and compare them with the independently observed Park and parking-brake state.

Collect only observations from the existing services and published data. Use a physically isolated, approved bench for rehearsal if a dependable parked signal is unavailable through the handoff. A read-only survey has its own authorization, independent of an application rehearsal.

### Survey tool and recorded evidence

`parked_survey.py` can audit a local full rlog offline or collect a bounded survey as a local subscriber. The live mode is for the approved parked window. It emits summary states, sample counts and time since the last valid receipt, without route identifiers or raw telemetry.

```bash
python -B tools/ody/offline_switch/parked_survey.py --observe-seconds 30
```

The archived mode reports each input independently. It keeps Panda sample order separate from Python timestamps because the publishers use different Linux clocks. The subscriber uses one local monotonic receipt clock and labels the results accordingly. Receipt timing measures what the observer received. The production interlock still needs evidence of valid source freshness.

The archive check selected the newest eight terminal full rlog segments from separate routes on PATGAMING. Three identified the Honda Odyssey 5G MMR. None reported the current clean Kennesaw commit. In the three Odyssey inputs, the last valid `carState` arrived 42.7, 72.5 and 84.5 ms after the reported offroad transition. Driving and engagement topics ended within 89.9 ms. There was no later valid `managerState` in those inputs. Panda followed the edge in one input by recorded order. All three recordings ended with a route-close sentinel. These results show where the archived coverage ends. The current Kennesaw survey is needed to evaluate continuous Park evidence.

The live collector also passed a synthetic local IPC run on PATGAMING with networking disabled. It observed a started-to-offroad edge, measured `carState` going stale while Panda samples continued, and reported a silent selfdrive topic as absent. The test used namespaced fixture publishers on the PC.

Comma's factory recovery erases the device. The flasher follows the published comma four release track, which was observed at `4cbaf87aa` on AGNOS 20.8 on December 15. Exact Kennesaw and AGNOS 19.9 recovery needs a separate verified path. [Factory recovery guidance](https://comma.ai/support/flash-your-comma) · [Flasher configuration](https://github.com/commaai/flash/blob/master/src/config.js)
