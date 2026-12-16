# How a RehkopfPilot release is made

## Where the code comes from

```mermaid
flowchart BT
  comma["comma.ai openpilot<br/>(+ opendbc, panda)"]
  sp["sunnypilot<br/>MADS, DEC, settings, model store"]
  mvl["MVL sp-honda-dev<br/>Honda tuning, buttons, torque maps"]
  bri["brikowski ody-op<br/>Odyssey gas/brake/coast + steering"]
  star["StarPilot · FrogPilot · dragonpilot<br/>(ideas, ported by hand)"]
  rp(["RehkopfPilot<br/>ody-test → ody-next"])
  comma --> sp --> mvl --> rp
  comma -.->|cherry-picks| rp
  bri --> rp
  star -.->|ideas| rp
```

Merge order when updating: sunnypilot sync, then MVL dev, then comma master, then brikowski's Odyssey commits (`tools/ody/README.md`, "Updating from upstream"). Since comma 0.11.3 made Auto-speed permanent and sunnypilot removed Dynamic Experimental Control, upstream changes come in as **cherry-picks**, not whole merges.

## From idea to the van

```mermaid
flowchart LR
  code["Candidate on a work branch"] --> replay["Focused tests and exact-revision replay"]
  replay -.-> review["Source review and evidence"]
  replay --> prepush{"Full prepush passes?"}
  prepush -->|No| fix["Record failures and resolve release blockers"] --> code
  prepush -->|Yes| release{"Hold cleared and test push approved?"}
  release -->|Yes| test["Publish to ody-test"]
  test --> parked["Approved parked installation and checks"]
  parked --> drive["Approved road test"]
  drive --> report["Drive report and acceptance review"]
  report -->|Named promotion approval| next["Promote to ody-next"]
```

Control changes also need independent Opus review of the exact revision. Source review can proceed with a red gate, as in [Dev Build 3](rp74/README.md). A test push, device installation, road test and daily-driver promotion each require the applicable named approval.

Record useful QA findings in the [test guide](../../tools/ody/README.md#lessons-learned) and add a check where possible. Verify that a new check catches the failure it is meant to detect.

## Branches

Branch snapshot for 2026-12-15.

| Ref | Revision | Role |
| --- | --- | --- |
| `ody-dev` | `a8522a146` | Kennesaw `2026.11.16.2`, last verified on the van from a Dec 15 recording. |
| `ody-test` | `d25ed6c59` | Ideal, published test track. |
| `ody-next` | `5fcbf52db` | Etowah, published daily-driver release track. |
| `t/RP-74-dev-build-3` | Tested at `c6947a4e` | Source review branch with documentation above the tested revision. |

The car code lives in [prehkopf/opendbc](https://github.com/prehkopf/opendbc), pinned by `opendbc_repo` in each revision.

## Parked offline build switching

The current branch picker checks remote Git refs and uses the updater to fetch the selected build. The updater has one staging slot, and Restore Previous uses one application backup that can disappear after boot. A three-build offline selector is a proposal.

The pre-Christmas source assessment used `ody-dev`, `ody-test` and `ody-next` at the pins above. All three expect AGNOS 19.9 with the same manifest and panda gitlink `9b969b15`. Their opendbc pins differ, with matching firmware-facing source. The signing mode and build environment can affect the expected image. Compare the actual signed H7 images and their expected signatures before treating the set as firmware-compatible. Dev Build 3 shares the Kennesaw platform pins and has its own red release gate.

```mermaid
flowchart LR
  refs["Three exact application revisions"] --> compatibility{"Common AGNOS and verified firmware compatibility?"}
  compatibility -->|Yes| bundles["Complete local bundles and a known-good fallback"]
  compatibility -->|Open| blocked["Resolve compatibility and recovery evidence"]
  bundles --> bench["Bench test with network disabled"]
  bench -->|Dry run passes| approve{"Hold cleared and parked rehearsal approved?"}
  approve -->|Yes| parked["Parked boot and rollback rehearsal"]
```

The three revisions declare about 2.82 GB of Git LFS payloads across three independent copies, before recursive submodules, native build output, models generated at build time, fallback space, maps and logs. The bench gate covers those exact dependencies, disk headroom, and recovery after an interrupted switch or failed boot. Persisted settings also need testing. For example, `ody-dev` defines `FirmStops` and `OdyGentleSetSpeed`, which `ody-next` lacks. First verify a baseline-to-candidate-to-baseline cycle with networking disabled. A later parked rehearsal would check the active revision, firmware, settings and maps after a clean reboot. Only one build would run at a time.

Stock openpilot 1.0 expects AGNOS 20.8 and has a separate [platform rollback gate](rp74/rollback-gate.md). The Christmas software hold and named device approval apply to the parked rehearsal.

## Names and versions

Releases are named after places in Georgia, A to Z, and versioned by release date (`YYYY.MM.DD`, `.2`, `.3` for later releases the same day). A follow-up keeps the codename with a suffix: **SP** (service pack) adds features or upstream changes, **HF** (hotfix) only fixes a bug in that release, with nothing new to feel in the van.

```mermaid
timeline
  title RehkopfPilot releases, October 2026
  10-17 : Atlanta : status pills, DEC toggle, branding
  10-18 : Buckhead : turn vs lane change, wheel bookmark, settings profile
        : Chattahoochee : settings in 5 groups, van load first
        : Dahlonega : green-light launch, MADS brake-pause fix
        : Etowah : navigation without prime, offline map
  10-24 : Fayette : full-range steering, nav-aware turns, StarPilot gap, sleep after 1 h
        : Fayette SP1 : sunnypilot's new model loader, model store works again
```

A release touches four places:

| File | What |
|---|---|
| `BUILD_NAME` | the codename, shown on the home screen and startup banner |
| `openpilot/sunnypilot/common/version.h` | the release-date version |
| `RELEASE_NOTES.md` | 3-4 lines of at most 30 characters for the comma's "what's new" card |
| `README.md` | the full release notes and the roadmap |

## The prepush checklist

```mermaid
flowchart TB
  b["build (scons)"] --> g["locationd GPS test<br/>(timing-sensitive: alone, on a quiet PC)"]
  g --> par
  subgraph par["side by side, each with its own message queues and params"]
    direction LR
    m["models: driving +<br/>driver monitoring on PC"]
    s["scans: imports, params,<br/>services, lint, LFS host"]
    ui["settings pages<br/>rendered offscreen"]
    h["Honda car +<br/>safety tests"]
    r["my drives: replay,<br/>turns vs lane changes,<br/>factory mode, calm DEC"]
    a["release audit vs<br/>the published branch"]
  end
  par --> t["pytest: openpilot +<br/>sunnypilot + UI (all cores)"]
  t --> hp["Honda car tests<br/>across workers"]
  hp --> ok(["PRE-PUSH: OK"])
```

`tools/ody/prepush.sh` runs all of this in about two minutes (the independent checks run in parallel; the steps that already use every core run alone); `--full` adds opendbc's whole suite and an A/B process replay against a sunnypilot base. Details and the reason for each step are in [`tools/ody/README.md`](../../tools/ody/README.md).
