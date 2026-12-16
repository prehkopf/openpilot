# Odyssey build: how it's tested

Everything here runs on a PC (Ubuntu 24.04, or WSL2 on Windows). Nothing in this folder runs on the comma.
The [release process](../../docs/rehkopfpilot/release-process.md) covers exact-revision review, the software hold and named approvals after offline QA. The [Dev Build 3 status](../../docs/rehkopfpilot/rp74/README.md) has the latest RP-74 results and open gates.

| Layer | Script | What it proves |
|---|---|---|
| 0. **Pre-push checklist** | `prepush.sh [--full]` | Full mode is required before a release push or promotion. It adds the exact pinned opendbc suite and Honda A/B process replay. |
| 1. opendbc suite | `opendbc_test.sh --gitlink <new-dir>` | Panda safety C tests, MISRA, lint, and every car test, including `test_odyssey_port.py`, on the openpilot checkout's committed gitlink. |
| 2. Full build | `build_pc.sh [branch]` | The whole tree compiles. Prints the Honda tuning it builds (delay, ki) |
| 3. A/B replay | `replay_ab.sh [base]` | Replays comma's Honda test routes on a sunnypilot base and on this build. Every difference must trace to a deliberate change |
| 4. Own-route replay | `replay_segments.py <segment>` | card and controlsd from this build run cleanly on my own Odyssey drives |
| 5. Van model + sims | `fit_plant.py`, opendbc `odyssey_load_sim.py` | Closed-loop check of gas changes against a van model fitted from real drives |
| 6. Freshness | `freshness.sh` | How far behind comma, sunnypilot, MVL and brikowski this build is |
| 7. Drive report | `drive_report/` | What actually happened on the road |

```mermaid
flowchart LR
  pc["PC (WSL)"] --> l1["1 opendbc suite"] --> l2["2 full build"] --> l3["3 A/B replay<br/>comma's Honda routes"]
  l3 --> l4["4 replay my drives<br/>card · controlsd · plannerd"] --> l5["5 van model + sims"]
  l5 --> gate{"Full prepush passes?"}
  gate -->|Yes| approve{"Hold cleared and test push approved?"}
  approve -->|Yes| test["ody-test"] --> van["Approved parked checks and road test"] --> l7["7 drive report"]
  l7 -->|lessons + new checks| l1
  gate -->|no| fix["fix"] --> l1
```

## 0. Pre-push checklist

```bash
tools/ody/prepush.sh            # ~2 min: build, models on PC, scans, tests, Honda car + safety, own-drive replay, pins, release bump
tools/ody/prepush.sh --full     # + opendbc's whole suite and the A/B replay
```

What it checks, and why:

- **models:** loads and runs the stock driving model and driver monitoring through their real entry points (`checks/model_e2e.py`). No unit test starts these processes. In October 2026 a tinygrad pin that didn't match comma's model code crashed driver monitoring on the device and blocked onboarding. With that pin put back, this check fails.
- **model_store:** the default model is compiled on the comma at install time, so it always matches the tinygrad pin; models picked in the model store are downloaded precompiled. Checks that the live catalog this build reads has bundles at this build's selector version and that a store artifact (TSFDOM, first 64 KB) is a plain artifact this build's loader reads. Network; warns when offline.
- **imports / params / services:** static scans (`checks/`) for imports of modules or names that no longer exist, params keys that aren't registered, and SubMaster/PubMaster services cereal doesn't know. Upstream merges break all three silently.
- **pytest:** openpilot + sunnypilot unit and UI tests. Three locationd/calibrationd scenario tests are deselected because they assert comma's thresholds, which MVL widened on purpose for mount tolerance.
- **locationd_gps:** sunnypilot's `test_params_gps` waits a fixed 5 s for a param, so it runs alone after the parallel step. Prepush first waits up to 60 s for the load average to drop, then retries with a pause. It passes 10/10 on a quiet machine but failed 3 back-to-back retries right after the parallel run.
- **settings_ui:** builds the comma four settings home and every settings group offscreen and renders each onto one wide canvas (`checks/settings_render.py`, PNGs in the prepush log dir). Unit tests never build these pages.
- **honda_car / honda_safety:** opendbc's Honda car tests (including `test_odyssey_port.py`) and panda safety tests.
- **honda_car_parallel:** the same car tests split across workers. The Odyssey `get_params` sets class-level `CarControllerParams` values, so a test can pass serially only because an earlier test built Odyssey params in the same process. A downhill test did exactly that from Atlanta through Buckhead.
- **replay:** card + controlsd + plannerd from this build on a recorded Odyssey segment (`--rlogs DIR`, default `Documents\openpilot\rlogs`). Fails if any of them crashes. (Before Fayette it printed CRASH and still passed.)
- **turn_lane_change:** replays this build's DesireHelper over the 3 newest long recorded drives (`checks/turn_lane_change.py`). Blinker episodes are labelled from what the van did (heading swing over 20 s). Fails if this build starts a lane change in more real turns than the build that drove them, or in fewer than 90% of the real lane changes. Recorded `navInstruction` is fed in when the drive was on a route.
- **pins (informational):** whether our tinygrad contains the pin comma master expects, and how msgq/rednose/panda compare.
- **release_audit:** compares with the published branch (`checks/release_audit.py`). Fails if a params key changed type, and lists every reader of that key. Fails on any commit authored as `root` in openpilot or in the opendbc pin range. Warns about params keys added or removed.
- **release bump (warning):** a push should carry the next codename in `BUILD_NAME` and today's date as the version.

## Setup (once)

```bash
# Windows: wsl --install -d Ubuntu-24.04
curl -LsSf https://astral.sh/uv/install.sh | sh
tools/ody/build_pc.sh ody-next          # clones to ~/odynext and builds (first run ~15 min, rebuilds ~2 min)
cd ~/odynext && source .venv/bin/activate
```

Logs come off the comma with `pull_comma_logs.ps1` on the laptop, which copies `rlog.zst` and `qlog.zst` for every segment into `Documents\openpilot\rlogs\<route>--<seg>\`. The stock uploader only sends qlogs, so full rlogs have to come this way. From WSL that folder is `/mnt/c/Users/<you>/Documents/openpilot/rlogs`.

## 1. opendbc suite

```bash
tools/ody/opendbc_test.sh --gitlink /path/to/new-opendbc-checkout
```

The full prepush wrapper uses this mode in a fresh clone inside its log directory and propagates the suite exit status. The exact pin must already be available in `opendbc_repo`. Use the branch form (`opendbc_test.sh ody-next <dir>`) for standalone branch checks. The safety tests need Linux and the compiled safety library. Two Odyssey-specific points:

- The MVL Honda controller imports `openpilot.common.params`. `opendbc_shim/` stands in for it so opendbc tests run standalone.
- **Mutation check.** After changing the Odyssey safety limits (`max_gas` 2000, `min_gas` -60, `STEER_MAX` 3840, delta 2), loosen one on purpose and confirm the safety tests fail. Then put it back. This proves the tests actually guard the limits.

## 2. Full build

`build_pc.sh` builds the whole tree (`scons`, about 80 s on a 20-thread laptop) and then runs `check_params.py`, which prints what this build hands the car:

```
HONDA_ODYSSEY_5G_MMR op long: delay 0.5 ...
```

`check_params.py <segment>` also prints what a recorded drive ran with: fork, branch and delay. This is how the delay mismatch was caught. brikowski's controller is tuned at 0.5 s, MVL sets 0.25 s for Bosch, and the Odyssey now stays at 0.5 s.

## 3. A/B process replay

```bash
tools/ody/replay_ab.sh                  # pinned sunnypilot reference (27c132984d)
```

The default run builds the pinned sunnypilot reference in a fresh scratch checkout and keeps reference and candidate outputs separate. A base ref and a base directory can be passed explicitly. The reference comparison and a direct fork-versus-candidate replay answer different questions about regressions. In an earlier `ody-next` check against sunnypilot PR #2047 (`18aa89b49`), differences traced to these changes:

- MVL Honda tuning: ki 0 on Nidec, Bosch delay 0.25.
- brikowski's `longControlState` ordering fix in controlsd.
- The Odyssey controller.

## 4. Replay on my own drives

```bash
python tools/ody/replay_segments.py ~/rlogs/00000008--83edc4fea4--10
```

This runs card, controlsd and plannerd from this build on a recorded segment. It checks for crashes, valid messages, the fingerprint, the safety param (`hondaBosch` 259), sendcan output, accel compared with what the car actually ran, and the planner's aTarget compared with the logged plan. It exits non-zero on any crash.

For a planner change, compare it with itself switched off on the same segments:

```bash
python tools/ody/drive_report/planner_ab.py ~/rlogs/<route>--60 ~/rlogs/<route>--61   # highway following on vs off
```

Both tools replay with Dynamic Experimental Control on when the recorded drive had it on (replays otherwise start from default params, with DEC off). The two replays share every input, so any difference is the change itself. Comparing one replay with the logged plan mixes in replay drift (around 0.06 m/s² mean even with unchanged code).

**Known quirk:** the replay harness drops a random number of card frames each run (3 to 725 seen, on any branch). Compare values, not message counts.

## 5. Van model and load sims

```bash
python tools/ody/fit_plant.py ~/rlogs/00000007--509a7563e5--* ~/rlogs/00000008--83edc4fea4--*
```

This fits the van's response to the gas command over engaged, pedal-free samples:

`aEgo(t+0.5) = 0.00111·gas + 0.183 − 0.000345·v² − 0.88·g·sin(pitch)`

The fit uses routes 7 and 8 (empty van, rmse 0.11 m/s²), and its best delay is 0.5 s.

On `ody-test`, `opendbc/car/honda/tests/odyssey_load_sim.py` runs the real Honda CarController in closed loop against this model. It covers each true load against each preset setting, over level pull-aways, 4% climbs and cruise. `--learner` (Kennesaw) runs today's controller and brikowski's learner side by side, with rms tracking error, on those plus a 3% climb, a 2% hold and a 4% descent.

To calibrate the load presets: run `fit_plant.py` on a loaded drive and compare `c_gas` and `b` with the empty fit. If needed, update `ODYSSEY_LOAD_FACTORS` and the sim's plant.

## 6. Freshness

```bash
tools/ody/freshness.sh
```

This shows how many upstream commits aren't in this build yet, and lists any MVL branches the fork is missing. The fork mirrors all MVL branches so the built-in branch switcher can reach them.

## 7. Drive report

```bash
python tools/ody/drive_report/extract.py ~/rlogs/00000008--83edc4fea4 /tmp/r8.json
python tools/ody/drive_report/engagements.py /tmp/r8.json   # engagements, why each one ended, events, errors
python tools/ody/drive_report/tracking.py /tmp/r8.json      # accel tracking by request band, gas overrides, lateral error by speed, saturation
python tools/ody/drive_report/uphill.py /tmp/r8.json [...]  # shortfall against grade (the known ~0.2 m/s² uphill gap)

# straight from rlogs, any number of routes (route prefix = rlogs/<route>, without the segment number)
python tools/ody/drive_report/steer_cap_report.py ~/rlogs/<route> [...]     # time at the 2560 steering limit / opened to 3840, by speed band
python tools/ody/drive_report/stop_launch_report.py ~/rlogs/<route> [...]  # Brake Hold, op-long stops and launches
python tools/ody/drive_report/launch_eval.py ~/rlogs/<route> [...]         # where the green-light launch fires and what is in front
python tools/ody/drive_report/route_overview.py ~/rlogs/<route> [...]      # one line per route: build, start time, miles, lat/long share, how each engagement ended, alerts
python tools/ody/drive_report/lane_change_check.py ~/rlogs/<route> [...]   # every lane change openpilot started: real lane change or a turn?
python tools/ody/drive_report/firm_stop_replay.py ~/rlogs/<route> [...]   # FirmStops (Jasper) over every op-long stop, open loop: model vs firm finish
python tools/ody/drive_report/learner_replay.py ~/rlogs/<route> <first> <last> [--load N]  # Kennesaw: today's controller vs brikowski's learner on a recorded drive, one continuous run from <first>
```

What to look at after a drive:

- **Long tracking rms.** brikowski ody-op routes ran 0.18 to 0.21.
- **Uphill shortfall.**
- **Steer saturation** and the share of time above 2560 steer counts. From Fayette the full 3840 is available at every speed, so time at 2560 should drop.
- **Lane changes started in turns** (`lane_change_check.py`).
- **Disengage causes.** Brake disengages should be driver choice.
- **Stops the driver finished.** A brake press below 3 mph at the end of an e2e stop is the creeping finish FirmStops is for (`firm_stop_replay.py`).
- **Steer faults** (`tracking.py`): runs that aren't driver overrides (EPS `NO_TORQUE_ALERT_1` at heavy driver torque) are the ones to look at.
- **Panda TX blocks.** They're benign when they happen only at engage and disengage edges.

## Updating from upstream

```mermaid
flowchart LR
  f["freshness.sh"] --> sp["1 sunnypilot sync<br/>(cherry-pick since 0.11.3)"] --> mvl["2 MVL dev"] --> c["3 comma master<br/>(cherry-pick)"] --> b["4 brikowski<br/>Odyssey commits"]
  b --> t["layers 1-4"] --> push["git push-code"]
```

1. Run `freshness.sh` to see what's new.
2. Merge, in this order: sunnypilot sync, then MVL dev, then comma master, then brikowski's Odyssey commits.
3. Run layers 1 through 4.
4. Push code only: `GIT_LFS_SKIP_PUSH=1 git push origin <branch>`. In my clone this is the `git push-code` alias. Models come from sunnypilot's Hugging Face store, so they never need to go to GitHub.

## Lessons learned

Add one line each time Q/A finds something new. Turn it into a prepush check when you can.

- **Check submodule pins when taking comma code.** A tinygrad pin that didn't match comma's model code crashed driver monitoring on the device. Covered by `models` and `pins`.
- **Run the processes no unit test starts.** Covered by `models`.
- **After switching branches, run a full `scons`.** Params keys are compiled into `libparams_c.so`, so a stale build fails with UnknownKeyName. Covered by `build`.
- **Run opendbc tests with `PYTHONPATH=$ROOT/opendbc_repo:$ROOT`.** Without it, the venv's installed opendbc is imported and the results mean nothing. Prepush already does this; it matters for hand runs.
- **Tests ported from brikowski can read the wrong constant.** In his tree `CarControllerParams` class values are comma's (gas map floor -0.2). Here they are MVL's (0.0) until the Odyssey `get_params` overwrites them. Ported tests should use the Odyssey constants (`ODYSSEY_GAS_MAP_FLOOR`). Covered by `honda_car_parallel`.
- **Cherry-picks can change a param's type under sunnypilot.** comma #39079 made `LastGPSPosition` binary, and sunnypilot's mapd and map Smart Cruise Control read it as JSON. It was left out of Buckhead SP1. Covered by `release_audit`.
- **Set the git identity in every repo you commit in, including `opendbc_repo`.** Otherwise WSL commits as `root`. Covered by `release_audit`.
- **Timing tests fail under load.** Run them alone after the parallel step, wait for the load to drop, and retry with a pause (`locationd_gps`). Before calling something a regression, alternate 10 runs on old and new commits.
- **Merging comma past sunnypilot's sync can add LFS objects that sunnypilot's store doesn't have.** The 10-12 comma merge brought comma's warp kernels (`big_driving_warp_*_tinygrad.pkl`), and the device installer failed with a 404 on checkout. Those two files are now stored in git. Covered by `lfs_host`.
- **Throwaway worktrees need `GIT_LFS_SKIP_SMUDGE=1`.** Otherwise checkout and cherry-pick fail on LFS files from sunnypilot's Hugging Face store.
- **When upstream changes direction, cherry-pick instead of merging.** comma 0.11.3 makes Auto-speed permanent and sunnypilot removed DEC, so the October 16 sync is not merged whole. Before a pick, read its `params_keys.h` and cereal changes.
- **Settings pages only exist once the UI builds them.** Unit tests didn't catch a crash on first render (a `ui_state` attribute that the UI main loop sets at startup). Covered by `settings_ui`. To review a layout, open the PNGs it writes; scrolled screenshots cut cards in half.
- **Settings card labels fit about 9 characters per line next to the icon.** Longer first lines run into the icon; longer second lines get cut to "...". Check the `settings_ui` renders after renaming anything.
- **The `replay` step re-runs card and controlsd, not the planner.** A planner change (like Dahlonega's green-light launch) gets no replay coverage; run it over recorded drives offline (`drive_report/launch_eval.py`) to see where it fires and what is in front.
- **A turn taken on the gas can start a lane change.** Buckhead's rule needs braking; 4 of 34 lane changes on the 2026-10-23 drives started in a real turn at 45-67 mph with no brake. Fayette adds the navigation check; without a route it is still possible. Covered by `turn_lane_change`.
- **`carState.vCruise` is km/h, not m/s.** A report multiplied it by the m/s-to-mph factor and showed a 74 mph set speed as 268.
- **This openpilot has no `laneChangeFinishing`.** A lane change goes `laneChangeStarting` -> `off` when the model says it is done. Don't count "finished" by that state.
- **The default model can't tell you the store models work.** It's compiled on the device with whatever tinygrad is pinned. The 10-16 tinygrad fix broke every precompiled v23 store model (TSFDOM stuck at 0% calibration, found by dilbertson) and no check noticed for a week. Covered by `model_store`.
- **Pin the A/B replay base.** `replay_ab.sh` used to fetch sunnypilot `master`. Once that carried comma 0.11.3 (no DEC, a new card API), its own replay crashed and the worker pool hung for 15 minutes. The default base is now pinned (`SP_BASE`, sunnypilot master 2026-10-16); move it deliberately when a sync is taken.
- **Replays start from default params.** DEC is off there, so a planner replay ran plain Experimental mode, where the cruise ceiling doesn't exist, and a catch-up change looked like it did nothing. `recorded_params()` in the replay tools sets what the drive ran.
- **With openpilot longitudinal the Odyssey has no radar leads.** The stock radar is silenced, so every `radarState` lead is vision-only (`radar=False`). Logic gated on `lead.radar` never runs on this van.
- **A replay step that prints CRASH must also exit non-zero.** `replay_segments.py` didn't, so the prepush replay could never fail. Check that a new check can fail: break the thing on purpose once (the turn check fails with the brake rule switched off).
- **Check upstream fixes against your own drives before porting.** Dahlonega dropped two of three candidates that way (stops were already gentle; Brake Hold never turned on). `drive_report/stop_launch_report.py` does that check.
- **A custom sound must be mono, 16-bit, 48 kHz and outside LFS.** `soundd` asserts the format and crashes on anything else, and a `.wav` matches the LFS rule by default, which points at sunnypilot's read-only store. Covered by `test_factory_mode.py::test_voice_clip_format`.
- **Passive mode is a stock car only if card never calls `CI.init`.** That call silences the radar. `factory_mode` replays card on a real drive and fails on any CAN sent in factory mode.
- **From Git Bash, `wsl bash -c '...$VAR...'` loses the variables.** They get expanded to empty before bash sees them. Pipe a heredoc into `wsl ... bash -s` instead.
- **A process replay of card never applies set-speed button presses.** Its set speed stays where it started, so a replay check of the buttons can't fail. Feed recorded carState and carControl.enabled through `VCruiseHelper` the way `card.state_update` does.
- **"-" on the gas pins the set speed at the current speed (stock comma, kept on purpose).** Honda's "-" is also SET, and SET while the gas is pressed clips to vEgo, so repeated "-" on the gas looks broken (routes 22/23, 2026-10-24). `gasPressed` with long control `off` and the van speeding up means the driver's foot. Check that before the button code.
- **A pull cut off mid-transfer can leave a full-size but corrupt rlog.** The pull script compares sizes only, so it never re-fetched route 21 segment 16, and `turn_lane_change` crashed on it a day later. Test with Python `zstandard` (there is no `zstd` CLI in WSL, so `zstd -t` reports every file bad) and re-fetch the bad segment.
- **Mutation checks can run stale bytecode.** A same-length edit restored within the same second leaves a `.pyc` whose mtime and size still match, so Python keeps running the mutated code. Run mutation checks with `PYTHONDONTWRITEBYTECODE=1`.
- **The plannerd process replay doesn't output `longitudinalPlanSP`.** Count DEC's mode switches with `drive_report/dec_replay.py`, which replays DEC itself and matches the van's recording 100%.
- **A per-segment planner replay starts DEC fresh at every segment.** Old-vs-new differences in a segment's first seconds are artifacts; check them against the route-continuous `dec_replay.py` before calling them regressions.
- **ffmpeg run from a script reads stdin for key commands** and can swallow the rest of a piped script (and quit on a `q`). Pass `-nostdin`. Windows programs also can't follow WSL symlinks on `/mnt/c`; copy instead.
- **The low-res road video (`qcamera.ts`) can't tell yellow paint from white beyond ~10 m.** A line there is 1-2 px wide with half-resolution color, and in shade a yellow median edge read as dashed white on 5 of 24 frames. Check anything that reads paint or color against `fcamera.hevc` (full resolution, what the comma itself sees); pull it while the comma is on, since its 90%-full storage recycles old video within days.
- **A new process sees messages before the first model frame.** On the van passd got calibration and a camera frame before `modelV2`, whose `laneLines` was still empty, and threw `IndexError` at every drive start (caught, so harmless). Synthetic tests always build a full message; add a test that starts from an empty one (`test_start_of_drive_before_the_first_model_frame`), and grep the first drive's `logMessage` for the new daemon's exceptions.
- **A test that reads the constant can't catch a change to it.** Assert the design value as a literal (a mutated `HELD_FOR` passed a test that compared against `pa.HELD_FOR`). And make sure a test fails for the reason it names: the nav-exit test passed with the exit rule removed because the time-gain rule also blocked the hint, so it now checks the blocker.
- **A replay of the drive as driven can't judge an alert the driver reacts to.** After a lead departure chime you were usually moving within ~1 s, which stands the helper down, so the as-driven replay said a stricter chime "missed" 13 of 14 real departures. Freeze the van at the stop and move the lead by its real position (recorded distance plus how far the van rolled): `drive_report/lead_depart_replay.py`.
- **sunnypilot's lead departure chime disarms once the lead is past 8 m.** Raising the trigger from 1 m to 3 m silently stopped it chiming from any stop more than ~4.5 m back; only a stop-gap x lead-speed grid test showed it. Check every gate a threshold change interacts with, not just the threshold.
- **The vision lead distance jumps ~1 m at a stop by itself** (12 -> 16 ft at dusk with nobody moving on the video). Don't act on a single step of a few feet in `radarState.leadOne.dRel`.
- **`steerFaultTemporary` on the Odyssey is almost always the driver, not a fault.** The van is `BOSCH_ALT_RADAR`, so opendbc counts every non-NORMAL EPS `STEER_STATUS` as a temporary fault, and the EPS reports `NO_TORQUE_ALERT_1` whenever its driver torque sensor passes ~2,900 (median 2,964 at onset, none below 2,500 in 4,800 frames on 00000086--791f5e1d12; `NO_TORQUE_ALERT_2` from ~3,750). That's sharp turns at 5-33 mph, with openpilot off too; in 328 of 380 cases with lateral on, openpilot was already steering the same way, often at its 3,840 limit. selfdrived raises no alert for it (steering pressed at the rising edge). `drive_report/tracking.py` now counts these runs as driver overrides and lists only the rest. Decode `STEER_STATUS` (0x18F, bus 1 on this van) before calling one a fault.
- **opendbc's structs break on Python 3.14** (deferred annotations; `get_params_sp` fails with `object |= int`, 420 Honda tests). WSL Ubuntu 26.04 ships 3.14: run the suites on 3.12 (`uv venv -p 3.12`).
- **An empty fingerprint misses the van's detected flags.** `BOSCH_EXT_HUD` comes from 0x33DA in the fingerprint, so a test built on `gen_empty_fingerprint()` sends a different LKAS_HUD than the van (flags 519). Add 0x33DA when a test is about the HUD (`test_odyssey_rdm_off.py`).
- **The model's planned stop point at walking pace sits short of a clean stop** (3.45 m ahead at 2.5 m/s on 00000006--387f6e3153--22; the van stopped at 4.13 m without help), and on a creeping finish it recedes as the van rolls. Anything that aims at it needs that bias (FirmStops aims 0.7 m past it). `drive_report/firm_stop_replay.py` shows it per stop.
- **A controller replay must start where the drive started.** The Odyssey gas feedback integrates from the first engaged second, so replaying from the middle of a route gives different gas than the van sent (00000086 segments 72-74: median 44 counts off with fresh state). `learner_replay.py` runs from the first segment you give it; start at 0 to check fidelity. Also call `CarInterface.get_params` before building the interface from a logged CarParams: it sets the Odyssey's class-level gas map.
