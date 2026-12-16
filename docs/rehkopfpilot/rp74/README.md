# RehkopfPilot Dev Build 3

RP-74 completed its offline evaluation on December 15, 2026. The source is published on [`t/RP-74-dev-build-3`](https://github.com/prehkopf/openpilot/tree/t/RP-74-dev-build-3). The exact tested revision is `c6947a4e845e220baf75a6eff484016cecebf98f`. The review branch adds documentation over that revision. The Christmas software hold applies, and the full release gate is red.

The candidate brings in the comma four Home and offroad alert work and adds evaluation tooling. It keeps the existing Odyssey controller, DEC behavior, opendbc and runtime pins. The last verified van recording reported `ody-dev` at `a8522a146`, Kennesaw `2026.11.16.2`. See the [branch snapshot and release gates](../release-process.md).

## How the openpilot 1.0 comparison worked

```mermaid
flowchart LR
  input["Pinned public rlog and two road videos"]
  input --> fork["Fork model · two native runs"]
  input --> stock["Stock 1.0 model · two native runs"]
  fork --> match["Match 1,190 valid inputs by frame and timestamp"]
  stock --> match
  match --> ff["Fork planner + fork model"]
  match --> fs["Fork planner + stock model"]
  match --> sf["Stock planner + fork model"]
  match --> ss["Stock planner + stock model"]
  ff --> compare["Compare planner outputs after 5 s warm-up"]
  fs --> compare
  sf --> compare
  ss --> compare
```

| Check | Result |
| --- | --- |
| Model repeats | Both revisions replayed the same 1,199 decoded road-camera pairs twice. Measured output values matched within each revision. |
| Planner and model matrix | All four pairings produced valid plans on the same 1,190 frames, with 1,089 evaluated after warm-up. Native stock and fork requested acceleration differed by up to 1.58910 m/s². Planner stop intent matched across the tested comparisons. |
| Candidate versus the fork | 62,682 matched Honda process events under the harness's standard field exclusions and zero numeric tolerance. Another 2,299 matched Odyssey planner samples included an active DEC transition. Eight shared synthetic plant traces matched. |
| Full prepush | Six settings screens rendered, 1,367 pytest tests passed and 1,159 Honda safety tests passed. The full gate failed on spelling and type checks in the pinned opendbc and inherited Honda A/B differences against the pinned sunnypilot reference. |

The camera fixture is a disengaged Kia EV6 recording. The planner outputs describe the replayed inputs. Engaged driving, an Odyssey response to stock 1.0, cabin-camera inference and an AGNOS rollback remain outside this evidence. Release parity with openpilot 1.0 remains unverified.

## Evidence and open gates

- [Build and replay provenance](provenance.md) records exact inputs, revisions and artifacts.
- [Upstream change inventory](inventory.md) records what was evaluated and what is deferred.
- [AGNOS and application rollback gate](rollback-gate.md) records what a parked recovery rehearsal would need to prove.
- [Parked offline build switching](../release-process.md#parked-offline-build-switching) tracks a proposed way to select a pre-staged build when connectivity is unavailable.
- [RP-74 QA record](https://github.com/prehkopf/rehkopfops/blob/main/work/plans/2026-12-15-rp74-dev-build-3-qa.md) has the detailed logs, hashes and remaining approvals.
