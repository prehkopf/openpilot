# RP-75 offline selector bench

The PC bench exercises local build selection, an acknowledged test boot, and a return to a verified baseline. It uses synthetic bundles in a temporary directory. The bench library has no comma launcher, updater hook, device commands or firmware writer.

## Source pins and artifact inventory

| Build | Exact openpilot commit | LFS files | LFS bytes |
| --- | --- | ---: | ---: |
| Baseline (`ody-dev`, Kennesaw) | `a8522a1463ddb8236a3ca867e056b7043fd79e31` | 295 | 945,829,543 |
| `ody-test` (Ideal) | `d25ed6c5947ab2881e14eede1e9e0228c7180124` | 295 | 945,829,543 |
| `ody-next` (Etowah) | `5fcbf52db3f4962ec7ae6a04702169a00d00692b` | 295 | 926,033,247 |

The published pins use AGNOS 19.9, manifest blob `96803bdb859c53b6ef3130c683f7730164c7daff` and panda gitlink `9b969b15bf3e822567eb266cfae679353e167088`. The opendbc gitlinks differ. With networking disabled, `source_inventory.py` verified all seven submodules and the hydrated bytes of all 295 LFS files per exact WSL worktree. The verifier checks each actual child checkout, including nested pins, and rejects hidden tracked changes and unhydrated or altered LFS files.

The regular sunnypilot LFS endpoint returned 404 for two `ody-next` objects. The matching raw Git blobs were recovered from local history and staged in the Git LFS cache. Kennesaw and Ideal declare the same two paths as unfiltered even though their commits contain LFS pointers. The isolated Git repository used a local `info/attributes` override scoped to those paths so checkout could hydrate them and still compare their committed pointer identities. The published refs and attributes stayed intact.

| Model asset suffix | Raw Git blob | Verified SHA-256 |
| --- | --- | --- |
| `1344x760_tinygrad.pkl` | `958626f1644c12b5af85a2323acfbc193c9c2511` | `17e31388ad4412fb9045ced9280fc471a9933be2a25689156652a613d753954c` |
| `1928x1208_tinygrad.pkl` | `eca75d5ca642bd22ff309271a68d916c4a863718` | `e761b629b569c7b08a8f0ca696bcf5143c055526e148395bdc189c6ba1a52fe1` |

## Exact-source Panda comparison

All three firmware targets were built using their checkout's opendbc headers, Panda's standalone SCons build, Ubuntu Noble ARM GCC `13.2.1` and binutils `2.42`, and the repository's debug signing mode. They all identify as `DEV-9b969b15-DEBUG` and the binaries match byte for byte. The firmware on the comma and any production signing inputs are separate checks.

| Artifact | Bytes | Common SHA-256 |
| --- | ---: | --- |
| `panda_h7.bin.signed` | 105,512 | `77300e8bbcfb9d2c043a88c27ed5bc0af8c9734761389d2e8546b3ee5aeb4ce8` |
| App signature (trailing bytes) | 128 | `53af68001a56869973010480715d282391b3494b32dff40aa3d6fb538844cc9a` |
| `bootstub.panda_h7.bin` | 18,932 | `6080d2165b23330aafd8a76f41e7bac808938e0fa70e31588b8d725d55ef0fd7` |
| AGNOS manifest | — | `c581f89ea1fa16814c4f1965cb2113d2e8c628dfa88d5f210bf2f0917cad6693` |

## Run the bench

From an isolated Linux or WSL checkout, with pytest available, run the test suite under a network namespace.

```bash
unshare --net -- env PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -m pytest -q -p no:cacheprovider tools/ody/offline_switch
```

All 26 automated cases passed on PATGAMING WSL with networking disabled. They cover synthetic selector trials, interruptions, baseline fallback, stale acknowledgements, precise source pins and LFS corruption. A separate source handoff bench used all three actual hydrated source trees and the matching firmware artifacts, including all six directed transitions and an unacknowledged trial on each candidate. Both failed trials returned to Kennesaw. The report hash is `a18fc67e5d344d47dcceab533dbaea49981227367bfd14baff0f908ea72abaac`.

```bash
unshare --net -- python -B tools/ody/offline_switch/run_source_bench.py /path/to/three-worktree-parent
```

The handoff acknowledgement comes from a repeat source inventory. It does not start the app or manager. The synthetic and source benches leave the production updater, AGNOS startup, hardware model inference and physical power-loss recovery for later gates. The three WSL source worktrees used about 2,950 MiB plus 246 MiB of shared Git objects. These numbers exclude an on-device ARM app build, maps, logs and reserved recovery space.

## Remaining work before a parked rehearsal

1. Produce full ARM application bundles from the verified source trees. Hash native dependencies and models against an independently recorded build manifest. Include a known-good Kennesaw fallback.
2. Verify the intended device's Panda firmware against the exact signed artifacts and measure storage including logs, maps and rollback headroom. Verify per-build settings and failed boot recovery with real launch artifacts.
3. Verify actual startup and rollback in the approved parked environment and record a second clean boot back on Kennesaw. The Christmas software hold and separately named device approval apply. The existing RP-71 map approval has its own scope.

The LEGIONLAPTOP artifact check stopped on SSH host-key verification. This leaves its exact native artifacts unverified. See the [source assessment and release gates](https://github.com/prehkopf/openpilot/blob/7ac1d7878f80a82801ea8eb256b5777f1dbcf09c/docs/rehkopfpilot/release-process.md#parked-offline-build-switching).
