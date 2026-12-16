# RP-75 parked rehearsal gates

The three candidate revisions share AGNOS 19.9 and matching bench-signed Panda binaries. The intended device, its actual Panda signature and exact ARM application bundles still need verification. This gate covers a separate named parked rehearsal under the Christmas software hold.

```mermaid
flowchart TD
  baseline["Verified Kennesaw app, settings root and recovery copy"] --> ready{"Exact bundle, platform and parked evidence verified?"}
  ready -->|No| hold["Keep the current app and record the missing evidence"]
  ready -->|Yes| stage["Record the trial app and settings-root identities together"]
  stage --> safe{"Parked evidence fresh, writers excluded and staging unmounted?"}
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
| Platform and unchanged firmware | Verify `/VERSION` and the current boot slot. Compare the active internal H7's full application signature with the verified artifact expected by each build. Record installed bootstub identity and policy separately. Existing `pandad` connection logs expose an eight-byte prefix, and the usual Panda constructors set runtime or controller state. The full read needs a separately approved cooperative or isolated observation path. A mismatch or missing identity stops the rehearsal. |
| Firmware writer exclusion | Keep the stock Panda reset, flash, bootstub and DFU recovery entry points outside the selector's approved launch path. Verify the real owner can exclude them during selection, confirmation and fallback. Even a matching application reaches the stock reset and DFU logic. |
| Recovery baseline | Keep an independent sealed Kennesaw source and a verified, pre-staged recovery copy outside updater staging. Confirm both fit alongside the active app, trial, journal and any interrupted staging. Measure the real ARM payloads and reserve headroom for settings, maps, logs and rearming the fallback before another trial. |
| Update coordination | Establish exclusive control of the launcher, updater and other app-directory writers. Verify that any updater children have exited, the overlay is unmounted and there is no finalized update. Defer the normal offroad updater during the exchange, then verify its normal startup and readiness after the protected app is running. |
| Parked evidence | Use a physically isolated bench or a separately reviewed source of fresh, positive parked evidence for the entire operation. `not started` alone is insufficient. The manager runs `card` and `selfdrived` only onroad, so their signals may disappear when the van goes offroad. Missing or stale evidence disarms changes, including a pending fallback. |
| Settings and models | Keep the selected app and its settings root paired through startup, interruption and fallback. Verify both Params clients and consumers outside that namespace. The modem reads `/data/params/d` directly, the on-device model directory is shared, and the launcher maintains a global `/data/pythonpath`. Check the selected model, the intended power-off timer and offline maps. RP-71 covers its separately approved map work. |
| Offline device identity | Verify the selected settings store resolves to the approved local device identity. Verify locally available registration material and keep it outside the copied app bundles. A conflicting, missing or unregistered identity keeps the trial unconfirmed. |
| Trial and fallback | Tie a health acknowledgement to the exact bundle identity and trial nonce. Inspect the expected manager and required process health. The launcher can remain alive after the manager exits. Check return to Kennesaw and a second clean parked boot, including settings and absence of OS or firmware changes. |

The PC bench has verified artifact integrity, journaling, stale acknowledgements and fallback after process exits on either side of an atomic directory exchange. Its gate and updater lock are supplied by the test runner. The intended device's AGNOS and Panda state, actual parked signals, normal updater lifecycle and Qualcomm model startup need their own evidence. [Offline bench results](README.md)

Inspect the declared AArch64 libraries from a verified AGNOS 19.9 filesystem before accepting any ARM bundle. Compare interpreter and provider paths, required version nodes and the actual target loader results. The Ubuntu check measures the bench-compiled CPU components. Its `GLIBC_2.38` Params and `GLIBCXX_3.4.32` Msgq and IPC requirements are inputs to the target audit. AGNOS compatibility, device Python and Qualcomm startup remain open. [Static library audit](README.md#declared-arm-libraries-and-version-nodes)

### App and settings pairing

The PC readiness receipt checks that the model process resolves the same per-build settings directory reported by the native settings probe. A real child-process fixture rejects a retargeted settings symlink with identical contents and demonstrates return to the original Kennesaw settings directory. Production evidence still needs the same app and settings selection through a fresh launch and recovery, including fixed-path consumers such as the modem and bundled map helper. Observe those consumers from their actual process context. Derive a fresh filesystem identity after boot and use it only for that attempt. [Settings isolation bench](README.md#settings-isolation)

The PC power-cut guest tests a binding at its own `/data/params` using the exact native x86 Params library and the modem's read-only settings method. The handoff gets the selected store from the same trial as the verified app. The fixed path stays closed before recovery is eligible. For a device rehearsal, verify that authorized readers and writers see the expected store from their own process context before manager readiness. Verify the map helper separately and account for any service that can write or reopen the path outside the new runtime. [Guest settings and recovery bench](README.md#guest-ext4-power-cut-bench)

The guarded portable PC run pairs the exact manager preparation, native settings probe, both x86 model smoke checks and resumed updater with one build-specific Params directory. A separate observer checks synthetic Park evidence throughout the handoff. On the device, verify the same pairing with the actual launch and service owners. Require the intended updater branch and origin to match the selected runtime before that service resumes. [Guarded portable handoff matrix](README.md#guarded-portable-handoff-matrix)

For a full portable package, verify exact tracked symlink targets after the active-directory exchange and after recovery. The AGNOS compatibility paths include a chain of relative symlinks. Check that the resolved file stays in the selected package and matches its sealed AGNOS manifest. [Portable exchange bench](README.md#exchange-the-complete-portable-checkout)

Verify the approved local registration identity in the selected manager and Params context before confirmation. The pinned manager can complete preparation with an unregistered or stale cached identity, so use the effective identity and local registration evidence in the readiness check. The off-device test uses synthetic identity and no actual device authentication material. During the read-only survey, report the presence of local registration material and the registration identity as matched, absent, unregistered or conflicting. Exclude identifiers and key contents from the report. [Offline manager preparation bench](README.md#manager-preparation-and-offline-registration)

### Updater ownership during a handoff

All three pinned updaters hold the overlay lock across their normal loop, including the `idle` state. The launcher checks for a finalized overlay and can move the app directory without that lock. An overlay mount can also keep referencing a prior app directory after a pathname exchange. Parked evidence, updater exclusion, launcher exclusion and mount state are distinct checks.

An offline fixture used the exact updater lock-acquisition code and manager `PythonProcess.start()` with real Linux child processes and a scratch lock. On every pin the intended updater child exited when the lock was held. Releasing the lock and reusing the same manager handle left it stopped. A fresh handle acquired the released lock. With temporary exclusion through `ensure_running`, the fixture deferred the updater while holding the lock and started it successfully from the same manager state after release. A real rehearsal still needs a supported way to apply that lifecycle and verify normal updater service after readiness. The existing launcher, manual branch switch and Kennesaw restore also need exclusion during the transition.

The exact pins read the manager's `BLOCK` list once, at manager startup. The updater also reads `DisableUpdates` at startup and exits when the flag is set. Neither path provides a reversible pause in the same running manager. The launcher uses `/data/safe_staging` directly while the updater supports `UPDATER_STAGING_ROOT`. A private updater directory alone leaves the launcher's original staging check active.

The isolated stock launcher bench reproduced the two moves on all three exact pins under the default updater lock. Killing the launcher after its first move left `/data/openpilot` absent in the fixture. An owned bench launch rejected both occupied leases and unresolved fixed staging. It proceeded only after the staging paths were clear and the selected app was present. [Stock launcher QA](README.md#exact-stock-launcher-and-update-staging)

The follow-up test passed the launcher lease into the stock shell. On all three pins it blocked another guarded launch after the owner was killed and again after the fixture manager exited while the shell stayed alive. The updater lease was free for both probes. After stopping the fixture group, the guard accepted a fresh launch. [Launcher process lifetime QA](README.md#launcher-lease-after-supervisor-or-manager-exit)

Verify the real process tree before treating its lease as released. On all three pins the manager stdout helper forks a PTY, and `manage_athenad` and `manage_sunnylinkd` start as separate process groups through `DaemonProcess`. That process class leaves them running during ordinary manager cleanup. Athena can write Params, including its upload queue and ping time. The approved supervisor needs evidence of each relevant writer's exit or exclusion and must verify the selected store from the next process context. A launcher PID or its process group alone provides incomplete coverage. [Manager process controls](https://github.com/prehkopf/openpilot/blob/a8522a1463ddb8236a3ca867e056b7043fd79e31/openpilot/system/manager/process.py#L180) · [Manager stdout helper](https://github.com/prehkopf/openpilot/blob/a8522a1463ddb8236a3ca867e056b7043fd79e31/openpilot/system/manager/helpers.py#L16)

The PC detached-writer test exercises stock daemon start and manager cleanup with isolated Athena and Sunnylink payloads that write their usual ping keys. It checks selection and recovery while both writers are alive and again with only Sunnylink alive. The owner holds a process handle for each known writer and checks both for exit before recovery. In a parked rehearsal, track the actual service children and replacement workers from their owning supervisor. Missing or incomplete ownership evidence keeps the handoff and recovery closed. [Detached settings writer bench](README.md#detached-settings-writers-during-recovery)

The isolated updater bench ran each exact service with native Params and a real scratch overlay. The service rejected a held lock, started after release, verified the selected branch, commit and origin, and reported its disabled Git transport check without finalizing an update. The overlay outlived process exit in all three cases. Require a clean unmount and verify the resulting mount state from the owning namespace before any exchange. [Stock updater QA](README.md#stock-updater-startup-and-clean-unmount)

The pinned manager process controls also passed an isolated lifecycle run with the exact updater child. An explicit exclusion prevented startup during the handoff and cleared a failed child handle. Removing the exclusion after releasing the updater lock started a fresh child. A simulated onroad transition stopped and reaped it, followed by explicit unmount. The fixture supplies the exclusion on each scheduler call. An approved supervisor must own that decision in the full runtime because the stock manager reads `BLOCK` once at startup. [Manager scheduling bench](README.md#manager-scheduling-and-updater-recovery)

The portable PC matrix also probes the real directory exchange during the updater lifecycle. The updater starts after the selected app and its native settings have passed their checks. While the updater holds the shared lock, a new selection must leave the confirmed journal untouched. Repeat that check after the updater exits with an overlay still mounted. Allow another exchange only after checking mount state and the selected app again. The test uses one managed entry on a simulated onroad transition. Device launcher ownership and control across the actual service namespaces still gate the rehearsal. [Managed updater during a portable switch](README.md#stock-updater-after-each-portable-handoff)

| Observed launcher state | Parked rehearsal gate |
| --- | --- |
| Launcher or updater is active, or an updater overlay remains mounted | Defer until the exclusive owner can verify process exit and unmount. |
| An older service can still write to the app or settings, or ownership evidence is incomplete | Keep selection and recovery closed until every relevant writer is excluded. |
| Finalized marker or old backup remains | Preserve the staging and keep the selector closed. Identify the pending update and confirm the currently selected app. |
| Active path is missing | Keep the launcher closed. Use the separately approved recovery path after verifying the sealed baseline. |
| Selected app, ownership, storage and parked evidence all agree | Launch under the approved supervisor and verify the app, settings and manager before resuming the updater. |

Keep updater target selection out of any per-build settings migration. `UpdaterTargetRemote` persists across manager starts. Exact Etowah applies that value to its overlay's Git origin without the fork allowlist check present in Kennesaw and Ideal. Verify the selected build's expected origin and branch before resuming the updater, with an explicit policy for pending online update requests. Etowah remains pinned for RP-75. RP-67 tracks the allowlist change separately.

The PC admission check keeps the updater stopped when the saved branch, saved remote, effective Git origin or updates-disabled setting conflicts with the selected build. The current app and saved request remain in place. For a parked device rehearsal, verify these values in the actual service's Git and Params context while the authorized owner excludes other writers. [Updater destination bench](README.md#admit-the-selected-updater-destination)

The portable-source bench reconstructed each pinned source in a relocated checkout with its own Git objects and local LFS cache. The native PC variant loaded the updater module and native Params from that same app, then reverified the inventoried binaries and models after teardown. The updater created `.overlay_init` at startup and removed it after the Git transport failure. The overlay persisted. Verify process exit and mount state independently of the marker before moving the active directory. A device package must preserve Git identity when adding the ARM runtime and budget the Git and LFS caches alongside the active and reserved app copies. [Portable native runtime evidence](README.md#native-updater-from-the-relocated-checkout)

The scratch controller now checks its own process mount table before selecting or exchanging a build and before confirming readiness. The PC test leaves an actual updater-style OverlayFS mount present with an available lock and no finalized marker. The controller blocks while the mount exists and completes after clean unmount. A separate test inserts a mount record after staging and verifies protected Kennesaw recovery. On the device, the approved handoff still needs all writer processes accounted for and the mount state from their actual namespaces. A mount table shows only its process's namespace. [Linux mount table format](https://www.man7.org/linux/man-pages/man5/proc_pid_mountinfo.5.html) · [OverlayFS offline changes](https://docs.kernel.org/filesystems/overlayfs.html#changes-to-underlying-filesystems)

## Read-only parked survey

A separate approval can cover a read-only survey on the existing Kennesaw installation with the van parked and Patrick present. Record app and OS identity, boot slot, available disk space, updater and staged-overlay state, and firmware identity where existing telemetry exposes it. Observe whether the already-published gear, speed, engagement and ignition signals stay fresh through the ordinary awake-to-offroad transition. Record signal gaps and compare them with the independently observed Park and parking-brake state.

Record whether the saved updater branch matches the active build and whether updates are disabled. Report only match, absent or conflict for the stored remote.

Collect only observations from the existing services and published data. Use a physically isolated, approved bench for rehearsal if a dependable parked signal is unavailable through the handoff. A read-only survey has its own authorization, independent of an application rehearsal.

Record the launcher, manager, updater and any active persistent manager daemons by process name, parent, process group, session and mount namespace. Summarize whether they share the same app and settings locations. Collect process metadata without dumping environment values or full command lines.

### Survey tool and recorded evidence

`device_survey.py` collects the system snapshot in the approved Kennesaw session. Stream the reviewed file over SSH so it runs without staging files on the device. In PowerShell, replace `COMMA_HOST` with the approved SSH host.

```powershell
Get-Content -Raw .\tools\ody\offline_switch\device_survey.py | ssh COMMA_HOST 'python3 -B - --device-snapshot'
```

The snapshot reports the observed AGNOS version and boot slot, Kennesaw Git identity, available bytes and inodes, default staging markers and mounts, and classified updater and registration settings. Origin comparisons use repository configuration with global and system Git configuration excluded. Registration material is classified from file metadata. The report contains no device identifiers, key contents, raw remote strings, command lines or environment values. A changed settings directory makes its cached settings observations unavailable.

Identified services report the parent, process group, session and mount namespace. Their default app and Params roots are compared by filesystem identity, without reading service environment overrides. Mount observations are scoped to each readable namespace. A missing process label, unknown mount or missing settings comparison leaves ownership unverified. Pair the snapshot with the separately bounded telemetry observation and the physical Park check below.

`parked_survey.py` can audit a local full rlog offline or collect a bounded survey as a local subscriber. The live mode is for the approved parked window. It emits summary states, sample counts and time since the last valid receipt, without route identifiers or raw telemetry.

```bash
python -B tools/ody/offline_switch/parked_survey.py --observe-seconds 30
```

The archived mode reports each input independently. It keeps Panda sample order separate from Python timestamps because the publishers use different Linux clocks. The subscriber uses one local monotonic receipt clock and labels the results accordingly. Receipt timing measures what the observer received. The production interlock still needs evidence of valid source freshness.

The archive check selected the newest eight terminal full rlog segments from separate routes on PATGAMING. Three identified the Honda Odyssey 5G MMR. None reported the current clean Kennesaw commit. In the three Odyssey inputs, the last valid `carState` arrived 42.7, 72.5 and 84.5 ms after the reported offroad transition. Driving and engagement topics ended within 89.9 ms. There was no later valid `managerState` in those inputs. Panda followed the edge in one input by recorded order. All three recordings ended with a route-close sentinel. These results show where the archived coverage ends. The current Kennesaw survey is needed to evaluate continuous Park evidence.

The live collector also passed a synthetic local IPC run on PATGAMING with networking disabled. It observed a started-to-offroad edge, measured `carState` going stale while Panda samples continued, and reported a silent selfdrive topic as absent. The test used namespaced fixture publishers on the PC.

The off-device interlock tested a silent car stream while valid offroad and Panda messages continued. It verifies source clocks and freshness and holds a detected lapse through the pending staging attempt even after fresh packets return. For the real rehearsal, confirm which producer supplies each signal, its clock and continuous availability from the actual runtime. If positive parked evidence disappears when the normal publishers stop, use a separately approved physically isolated bench or an independently reviewed parked source. [Parked evidence admission QA](README.md#parked-evidence-at-transition-boundaries)

For firmware, the read-only survey is limited to telemetry already being produced. The existing `pandad.py` wrapper can flash the Panda automatically when the application signatures differ. The next evidence for full identity needs a reviewed path that coordinates with the running owner, or an approved isolated setup. [Bench signer and bootstub checks](README.md#exact-source-panda-comparison)

The offline admission fixture binds the platform observation to the current boot, compares the entire application signature and independently checks the bootstub digest. It withholds selection or confirmation when either identity is missing or differs. A guarded journal requires its observer on reopen. After a fault it keeps recovery closed until fresh evidence matches. Device activation needs equivalent trusted observation and an owned launch path that excludes the stock firmware writers. [Panda startup and handoff admission](README.md#platform-evidence-before-selection-and-fallback)

After a reboot, the observer must bind new evidence to that boot. Refreshing the timestamp on a prior observation leaves recovery closed. The power-cut guest exercises the guard with genuine boot IDs and synthetic firmware data. Record physical recovery separately in the approved parked environment. [Guest reboot and platform evidence](README.md#platform-admission-after-guest-power-loss)

The local archive search covered 2,734 full segments from 114 routes. Of those, 2,733 decompressed and had a valid initial metadata event. One compressed segment was corrupt. The readable segments contained no Panda connection signature marker and no initial commit matching the exact current Kennesaw pin. The current device survey still needs fresh evidence.

Comma's factory recovery erases software and data. The flasher reads the moving `release-mici` `all-partitions.json` manifest. In the locally cached stock 1.0 package at `4cbaf87aa`, the factory boot and system raw hashes match the historical AGNOS 19.4 updater. Stock 1.0's separate updater manifest targets AGNOS 20.8, and the three RP-75 pins use their own 19.9 updater manifest. Exact Kennesaw and AGNOS 19.9 recovery needs a separate verified path. [Factory recovery guidance](https://comma.ai/support/flash-your-comma) · [Flasher configuration](https://github.com/commaai/flash/blob/master/src/config.js) · [Historical 19.4 updater manifest](https://github.com/commaai/openpilot/blob/ed777cf5e2832962ee4787d69b1da4deaa15c128/openpilot/common/hardware/tici/agnos.json)
