# RP-74 upstream inventory

December 15, 2026. Inspected fork `a8522a146` and stock 1.0 source `8773a6b3f` against their merge base `4c362ca3272c7418a068d43c402c84bd0544f35a`. The fork is 1,256 commits ahead of the base and stock is 318 ahead. With rename detection Git reports 720 paths changed in the fork, 467 in stock, and 132 changed by both. Without rename detection the overlapping count is 133. The earlier merge trial reported 74 conflict messages. The numbers measure different things.

## Map of the stock delta

Counts are `git rev-list --count` filtered by the named paths. A commit can touch multiple groups, and unrelated tooling and docs are outside these groups. Check representative changes by content before adapting them.

| Group | Count | Expected work |
| --- | ---: | --- |
| `openpilot/selfdrive/controls` and `openpilot/selfdrive/car/cruise.py` | 26 | Compare speed and mode selection, longitudinal MPC and solver inputs with identical offline recordings. Retain fork DEC and its existing controller defaults. `c06483b96` changes cruise acceleration and `21f7747d3` adds upstream curve-speed behavior. |
| Car, pandad, `panda`, `opendbc_repo` | 23 | Separate review for Honda interfaces, the car schema and fault programming. `abb9f4851` moves both panda and opendbc. Check the Odyssey interface, safety flag, limits and tuning against the fork pin before considering device integration. |
| Modeld, cereal messaging, `tinygrad_repo`, `msgq_repo` | 31 | Use paired model/runtime hashes from [provenance](provenance.md). The fork and stock have different pinned ONNX inputs. Run model comparisons before considering a selectable stock asset and loader. |
| Driver monitoring, selfdrived, `soundd.py` | 21 | Evaluate `fa789752b` (always-on sleep policy) and `ad0171a72` (repeated-alert lockout) alongside the model and alert behavior. Treat the excessive-actuation change at `9ada6b94a` independently. |
| `log.capnp`, `services.py`, `params_keys.h` | 18 | Audit ordinal meaning, parameter type, mode interpretation and message coverage. An unchanged ordinal can carry a different meaning. |
| Selfdrive and system UI plus selfdrive assets | 139 | Work from the local Home animation and ignition patch. Prototype night mode and offroad alert styling with alert behavior preserved. Reconfirm upstream patch equivalence for touch fixes before porting any. |
| System hardware, common hardware, updated, and launch scripts | 28 | Check source/app packaging, updater, boot-stage compatibility and a rehearsal plan for restoring the previous AGNOS and app combination. `e3ede2a5b` pins 20.8 in the stock source. |
| `openpilot/selfdrive/navd`, `openpilot/system/navd`, `openpilot/sunnypilot/navd` | 0 | Preserve the fork's route path, Mapbox and local map handling. The checked path count does not cover indirect changes such as the location parameter. |

## Parameter and schema points

- Stock removed the persistent `ExperimentalMode` key. In `log.capnp`, `selfdriveState.experimentalMode @10` moved into its deprecated group. The fork's `LongitudinalPlannerSP.is_e2e` still uses that mode alongside DEC. The stock replay needs its own mode interpretation, including explicit logging of which parameters it used.
- `LastGPSPosition` changed from `STRING` to `BYTES` in stock. The pinned fork still declares `STRING`. Preserve the fork's representation for RP-71 and do not infer an existing port from a PR mention.
- Stock adds `InitialCruiseSpeedKph`, `AlwaysOnDMLock` and `ChestnutRetry`, and adds off-road clearing to readiness, firmware query, and OBD state keys. Keep lifecycle changes out of driving comparisons until there is a separately testable adaptation.
- Monitoring adds `sleepWarning @106`, `lockoutUntilRestart @16`, `sleepAlert1Count @17`, and an `alwaysOnSleep` policy state. Code comparing alert status needs to account for the renamed immediate system warning at ordinal 5 and the new immediate user warning at ordinal 11.
- Stock repurposes some panda fault ordinals for new checks. For example, `selfTestCpu @9` occupies the old `interruptRateSpiCs @9`. This affects historical log interpretation across the two trees. Keep firmware, host message schema, and tests bound to one revision during each replay.

## Already-present patch evidence

`git cherry a8522a146 8773a6b3f` gives 12 upstream patch equivalents. The hashes below are the upstream side. Patch equivalence confirms a historical content match. Inspect current tip behavior if later commits may have modified it.

| Area | Patch-equivalent upstream commits |
| --- | --- |
| GNSS | `4c5355776` cached AssistNow time and `6eb63e045` minimum elevation |
| Timing and monitoring | `fe7ccf958` Ratekeeper stall resync and `1e219d778` monitoring v3 |
| Touch and scrolling | `ef4b6cc78`, `9c6887c61`, `06ed8252d`, `d486c143a`, `815a90f60` |
| Calibration | `ef03ef80f`, `371e4ef88`, `8ba9f4bae` |

## Reproduce the inventory

Run from a clone with both pinned commits. Use the agreed exact refs even if a tracking branch has advanced.

```bash
fork=a8522a1463ddb8236a3ca867e056b7043fd79e31
stock=8773a6b3f7a92479638e2e97829a10d067f61e27
base=$(git merge-base "$fork" "$stock")
git rev-list --left-right --count "$fork...$stock"
git diff --find-renames --name-only "$base" "$fork" | wc -l
git diff --find-renames --name-only "$base" "$stock" | wc -l
comm -12 <(git diff --find-renames --name-only "$base" "$fork" | LC_ALL=C sort) \
         <(git diff --find-renames --name-only "$base" "$stock" | LC_ALL=C sort) | wc -l
git cherry "$fork" "$stock"
git log "$base..$stock" --oneline -- openpilot/selfdrive/controls openpilot/selfdrive/car/cruise.py
git diff "$base" "$stock" -- openpilot/common/params_keys.h openpilot/cereal/log.capnp openpilot/cereal/services.py
```

This inventory supports the offline packets. It records no PC build, replay, vehicle compatibility or rollback result.
