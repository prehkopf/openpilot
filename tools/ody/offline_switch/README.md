# RP-75 offline selector bench

The PC bench exercises local build selection, an acknowledged test boot, and a return to a verified baseline. It uses synthetic bundles in a temporary directory. The bench library has no comma launcher, updater hook, device commands or firmware writer.

## Source pins and artifact inventory

| Build | Exact openpilot commit | LFS files | LFS bytes |
| --- | --- | ---: | ---: |
| Baseline (`ody-dev`, Kennesaw) | `a8522a1463ddb8236a3ca867e056b7043fd79e31` | 295 | 945,829,543 |
| `ody-test` (Ideal) | `d25ed6c5947ab2881e14eede1e9e0228c7180124` | 295 | 945,829,543 |
| `ody-next` (Etowah) | `5fcbf52db3f4962ec7ae6a04702169a00d00692b` | 295 | 926,033,247 |

The published pins use AGNOS 19.9, manifest blob `96803bdb859c53b6ef3130c683f7730164c7daff` and panda gitlink `9b969b15bf3e822567eb266cfae679353e167088`. The opendbc gitlinks differ and the firmware-facing source matches. This says which source to build. Signed H7 application and bootstub artifacts must still be compared for the actual exact builds.

The regular sunnypilot LFS endpoint returned 404 for two `ody-next` objects. The matching raw Git blobs were recovered from local history and staged in the Git LFS cache. All 295 LFS entries per ref are now present and hash-verified in the PATGAMING cache. This is the source cache inventory. Full worktree hydration and native build artifacts are still open.

| Model asset suffix | Raw Git blob | Verified SHA-256 |
| --- | --- | --- |
| `1344x760_tinygrad.pkl` | `958626f1644c12b5af85a2323acfbc193c9c2511` | `17e31388ad4412fb9045ced9280fc471a9933be2a25689156652a613d753954c` |
| `1928x1208_tinygrad.pkl` | `eca75d5ca642bd22ff309271a68d916c4a863718` | `e761b629b569c7b08a8f0ca696bcf5143c055526e148395bdc189c6ba1a52fe1` |

## Run the bench

From an isolated Linux or WSL checkout, with pytest available, run the test suite under a network namespace.

```bash
unshare --net -- env PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -m pytest -q -p no:cacheprovider tools/ody/offline_switch/test_bench.py
```

All 14 cases passed on PATGAMING WSL with networking disabled. The cases cover successful trials and baseline return for both candidates, stale and incorrect boot acknowledgements, altered and missing data, platform mismatch, corrupt state, invalid baseline and interruptions before and after atomic state replacement. The platform and boot inputs in these tests are synthetic. The single-writer model does not exercise the production updater, comma runtime, native model inference, firmware signing, real power loss or on-device settings.

## Remaining work before a parked rehearsal

1. Produce full local bundles from the exact recursive source trees. Hash the native ARM dependencies, models and firmware artifacts against an independently recorded build manifest. Include a known-good Kennesaw fallback.
2. Compare exact signed H7 images and bootstubs. Record firmware provenance and compiler/signing configuration. Check measured storage including logs, maps and rollback headroom. Exercise per-build settings and failed boot recovery with real artifacts.
3. Verify actual startup and rollback in the approved parked environment and record a second clean boot back on Kennesaw. The Christmas software hold and separately named device approval apply. The existing RP-71 map approval has its own scope.

The LEGIONLAPTOP artifact check stopped on SSH host-key verification. This leaves its exact native artifacts unverified. See the [source assessment and release gates](https://github.com/prehkopf/openpilot/blob/7ac1d7878f80a82801ea8eb256b5777f1dbcf09c/docs/rehkopfpilot/release-process.md#parked-offline-build-switching).
