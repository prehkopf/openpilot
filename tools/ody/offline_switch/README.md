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

## Portable Git identity and LFS cache

The native model smoke bundles follow the release file inventory, which omits Git metadata. The stock updater reads branch, commit, origin and submodule state from Git. The portable source bench imports one exact revision per app and submodule into fresh shallow Git repositories and seeds local LFS objects from the verified source worktrees. A private network namespace limits the import to the local file transport. The runner closes all Git transports before relocating the metadata and reconstructing the files. It checks the objects with `git fsck`, verifies the initialized recursive pins and hydrated LFS bytes, then runs the same Git diff command as the stock updater. [Git shallow fetch flags](https://git-scm.com/docs/git-fetch)

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/portable_source_bench.py /path/to/three-worktree-parent
```

```mermaid
flowchart LR
  source["Verified local Git pins"] --> objects["Shallow Git objects and verified LFS cache"]
  objects --> restored["Relocated, hydrated source checkout"]
  restored --> verify["Recursive pin, Git diff and LFS checks"]
  verify --> runtime["Add and verify native PC artifacts"]
  runtime --> updater["Updater and native Params from the relocated checkout"]
  updater --> teardown["Unmount and reverify the source and runtime"]
```

All three relocated checkouts retained their published branch and origin, initialized all seven exact submodules, and rehydrated 295 LFS files each. The stock updater's Git diff was clean on all three. The same native updater fixture then mounted each recovered checkout, reported its exact commit and origin, and returned to idle after the blocked Git check. This runs the pinned native updater from the verified PC build against the relocated checkout. The direct updater regression retained its earlier checksum.

Kennesaw and Ideal each needed two checkout-local LFS attribute entries under `.git/info/attributes` for the large driving warps. Etowah needed none. The three source checkouts, including Git metadata and private LFS caches, used 5,981,937,664 allocated bytes on PC ext4. Git metadata outside the LFS stores used 71,225,344 bytes and the three independent caches used 2,825,445,376 bytes. A checksum inventory found 302 distinct LFS objects across the three pins, or 1,751,519,232 bytes of file blocks if stored once on the same filesystem, before directory overhead. That is a shared-cache estimate. The final ARM runtime still needs its prebuilt artifacts and measured allocation with the chosen layout. Report SHA-256 `1edd72bcb8aab55120044f40ab675f54ad514ab7031ea30430d69c64b0dc1bf8`. [Portable source and updater QA](portable-source-qa.json)

### Native updater from the relocated checkout

Run the same bench with `--native-runtime` to assemble the inventoried PC binaries and generated models inside the relocated checkout. It compares the staged files to the verified native worktree, checks where the updater and native Params loaded from, and verifies the artifact inventory and recursive Git state again after explicit OverlayFS unmount. The host Python environment still supplies Python packages. [Portable native runtime QA](portable-native-runtime-qa.json)

All three pins passed. A separate `sha256sum` pass over the original worktrees matched all 29 inventoried artifacts per build. The three combined PC checkouts used 6,752,313,344 allocated bytes with their individual Git and LFS caches, before active and recovery copies. The report records startup and the offline update check. The model execution and handoff matrix below used the separate sealed model smoke layout. Report SHA-256 `bc112db25a55c4f0819d905b76dc446056b1f61a5f08a3842a9b2f71c577c367`.

The stock updater creates an empty `.overlay_init` canary in the active app root at startup and removes it after the offline Git check fails. The overlay remains mounted even after the marker disappears and the updater exits. Keep the marker out of the sealed recovery copy and verify mount state directly before any exchange. [OverlayFS changes to underlying filesystems](https://docs.kernel.org/filesystems/overlayfs.html#changes-to-underlying-filesystems)

### Model and updater checks with one settings store

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/portable_source_bench.py /path/to/three-worktree-parent --shared-runtime
```

Each relocated PC app initializes its synthetic settings with its native Params library, runs driving and driver-monitoring model smoke tests, then starts its stock updater. The model receipt must identify the same settings directory that native Params opened. The updater must write the expected branch, idle state and blocked-check count into that directory. A new Params process then reapplies the pinned manager-start clears and reopens the same settings directory with its saved profile. Finally, the runner rechecks the relocated Git tree and runtime files. [Shared settings and runtime QA](portable-shared-runtime-qa.json)

All three PC checkouts passed both model smoke tests and the shared-settings checks. Their recorded updater receipts and all 29 runtime artifact hashes per build matched the preceding portable-native report. The model output counts matched the earlier exchange runs. The combined check uses one disposable startup per build. The handoff and power-cut matrices below cover application exchange and recovery. Report SHA-256 `06e5cf26368ec05dd99133d6a109945dd1077e1f2e376d00d80196550c532642`.

### Exchange the complete portable checkout

```bash
unshare --net --mount --propagation private -- env GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent --portable
```

The portable exchange seals the Git objects, hydrated LFS files, native PC runtime and every tracked symlink in one local bundle. Symlink targets come from the exact recursive Git trees. The verifier compares the literal targets, rejects links that escape the bundle or fail to resolve, and checks file hashes after copying. The copy preserves the link and syncs its containing directory. The active checkout then reports its branch, commit and fork origin before the model and settings checks. Unconfirmed trials must restore the specific reserved Kennesaw directory. [Directory sync semantics](https://man7.org/linux/man-pages/man2/fsync.2.html#DESCRIPTION)

```mermaid
flowchart LR
  pins["Exact Git trees and native PC files"] --> sealed["Seal files and tracked symlink targets"]
  sealed --> exchange["Sync the copy and exchange the active directory"]
  exchange --> trial{"Git identity, settings and models verified?"}
  trial -->|Confirmed| selected["Record selected build"]
  trial -->|Interrupted| reserve["Restore reserved Kennesaw directory"]
  reserve --> verified["Reverify links, settings and models"]
```

The full portable PC matrix passed nine selections across all six directions and two unconfirmed-trial recoveries to the reserved Kennesaw directory. Each bundle preserved all seven Git symlink targets and passed the model and settings checks. The report gives 6,754,578,432 allocated bytes across the three sealed bundles. One observed scratch footprint during staging was 13,511,409,664 bytes. Report SHA-256 `b47db62331f6b86d6ac36c300215a4bf3fb7fa298c7b153b8b6f7353c51b814c`. [Portable exchange QA](portable-exchange-qa.json)

The sampled ext4 guest includes both pinned symlinks in the AGNOS compatibility chain. All 28 power-cut cases passed link and file verification and the clean-unmount filesystem check. All 22 pending cases recovered Kennesaw, including the four low-space cases. An independent comparison matched the sampled symlinks to the pinned Git blobs and matched the earlier settings and recovery outcomes. Report SHA-256 `1a1e79e0644929ed35c8ffb925e4739cb9a408d6dd21a07e091ed5fad83b6212`. [Symlink power-cut QA](portable-link-powercut-qa.json)

### Shared files in the sealed build set

```bash
unshare --net --mount --propagation private -- env GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent --shared-sealed
```

The PC storage variant hardlinks matching verified regular files within one disposable sealed directory. Matching requires the same SHA-256, permissions, owner and group. LFS objects can share storage. Git refs, config and index files keep independent inodes. The runner rejects existing inode aliases before using the sealed set and mounts that directory read-only in its private mount namespace. The active app, reserve and staging copies use the existing copy and hash verification. Each active and reserved file must have a single link. [Linux read-only bind mounts](https://man7.org/linux/man-pages/man8/mount.8.html#DESCRIPTION)

The bench corrupts a file in the writable candidate after its isolated settings write, then withholds readiness. The fallback must restore the independent Kennesaw reserve, and all sealed digests must still match. Storage measurements count each sealed inode once. The capacity estimate includes independent active, reserve and staging copies. A real comma still needs measurements for its ARM package and free storage.

All nine selections and both deliberately corrupted candidate trials passed the expected recovery checks. The sealed set dropped from 6,754,590,720 to 2,574,331,904 allocated bytes. The PC planning figure with three writable copies was 9,371,623,424 bytes. The observed staging footprint was 9,372,815,360 bytes. Report SHA-256 `bdb438401fc1f853590514ce0e6c34b8fb94407f78ea504ab402dc7308cf3e0b`. [Shared sealed exchange QA](shared-sealed-qa.json)

While the exchange runs, its stderr gives the path of the read-only source set. In another isolated bench process, use that path to test packaging and extraction.

```bash
unshare --net --mount --propagation private -- env GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/sealed_storage.py /path/to/rp75-real-app-run/sealed
```

The audit creates its own temporary gzip tar archive and unpacks it at a fresh path. It verifies the same file hashes, symlink targets, modes and inode groups, then checks each restored Git branch, origin, initialized submodule and hydrated LFS file. The archive is a PC fixture and its bytes are transient. [Python tar link and extraction rules](https://docs.python.org/3.12/library/tarfile.html#tarfile.TarFile)

The transport audit unpacked a 2,043,997,933-byte archive into 2,574,434,304 allocated bytes and retained 4,043 shared inode groups. Kennesaw, Ideal and Etowah each retained their exact Git identity, seven initialized submodules and 295 hydrated LFS files. Report SHA-256 `5b628f9fa2975cdc34978bfcd1940b03ea87cbeb64b5820ba622eccef513ffd9`. [Sealed transport QA](sealed-transport-qa.json)

### Stock updater after each portable handoff

```bash
unshare --net --mount --propagation private -- env GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent --managed-updater
```

After the selected PC app passes its models and settings receipt, the bench enables the exact stock updater entry through the pinned manager process controls. The worker uses the confirmed active directory, the same native settings store and the same updater lock as the directory exchange. The exchange tries a different build while the updater holds the lock. After a simulated onroad transition reaps the updater, the exchange tries again while the overlay is still mounted. Both probes require the same confirmed journal. After unmount, the runner checks updater state in native Params and hashes the active bundle again. [Linux advisory locks](https://man7.org/linux/man-pages/man2/flock.2.html) · [OverlayFS lower filesystems](https://docs.kernel.org/filesystems/overlayfs.html#changes-to-underlying-filesystems)

```mermaid
sequenceDiagram
  participant E as Directory exchange
  participant M as Pinned manager controls
  participant U as Pinned updater
  E->>E: Verify the app, settings and updater destination
  E->>M: Admit the pinned updater target
  M->>U: Start the selected updater
  E->>E: Refuse a switch while the updater holds its lock
  U->>U: Check with Git transports disabled
  M->>U: Simulate onroad and reap the child
  E->>E: Refuse a switch while the overlay still exists
  M->>M: Unmount the scratch overlay
  E->>E: Reverify the active bundle before allowing another switch
```

The stock updater ran after all nine selections and after both protected Kennesaw recoveries. The handoff refused all 22 probes, one while the updater held the lock and one while its overlay remained mounted after exit at each boot. The confirmed journal and settings directory stayed intact, and the bundle verified again after unmount. The updater receipts, settings and model results matched the earlier separate benches apart from model timing. Report SHA-256 `c2426207f8d8df5873f4d712ab75ab79ab330d9d4567b7ea9c33589539fd428a`. [Managed exchange QA](managed-exchange-qa.json)

### Admit the selected updater destination

```bash
unshare --net --mount --propagation private -- env GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent --destination-faults
```

Before spawning the updater worker and again before its managed entry starts, the bench checks the selected Git branch and commit, the single configured origin, and the effective origin after Git URL rewrites. The selected Params directory must stay the same. A saved branch may be absent or match the selected branch. A saved remote may be absent, empty, or match the exact fork URL. A disabled updater stays stopped. An invalid or conflicting value leaves the confirmed journal and saved request intact. [Git effective remote URLs](https://git-scm.com/docs/git-remote)

The fault matrix uses each pinned build's native Params to save a conflicting branch, an alternate remote and the updates-disabled preference. The stock remote behavior is observed in an isolated scratch Git directory under disabled transports. The real managed entry must refuse each request before startup. The fixture restores the previously verified synthetic values and proceeds with the normal selection and recovery matrix.

All nine destination faults were refused before managed startup and left the saved request and journal intact. Stock Etowah applied the alternate origin in the scratch fixture. Kennesaw and Ideal retained the configured origin in that same fixture. After restoring each valid synthetic store, all nine normal selections, both protected Kennesaw recoveries and all 22 lock and mount refusals matched the earlier managed exchange results apart from model timing. Report SHA-256 `a9f419d0561c6fff6fbb491c7cd7ff17fc1bc400fcc486f3b60070168b28ab25`. [Updater destination QA](updater-destination-qa.json)

## Exact-source Panda comparison

All three firmware targets were built using their checkout's opendbc headers, Panda's standalone SCons build, Ubuntu Noble ARM GCC `13.2.1` and binutils `2.42`, and the repository's debug signing mode. They all identify as `DEV-9b969b15-DEBUG` and the binaries match byte for byte. The firmware on the comma and any production signing inputs are separate checks.

The source and application runners now verify the H7 signed length, version footer and full app signature against the pinned public trust keys. The application runner also compares its platform records with the copies at the active runtime paths. All three exact apps verified under the debug key only. The separately hashed bootstubs contained both pinned public trust records. The pinned Panda C verifier independently confirmed the signer and rejected an altered signature across all three builds. The bench verifier additionally rejected a changed payload, length, footer, trailing data and missing bootstub trust record. The source handoff report SHA-256 is `df28b316ce84da3dd1f3c5923188ab4b87b2126a488bc6f1a47c2ec8c10a5c02`. [Source handoff report](panda-firmware-qa.json)

The locally cached stock comma four staging package at `4cbaf87aa42dba546c8b9cc019bf1a6a6733d2e7` served as a release-signed control. Its app passed under the same pinned release key. The stock bootstub also embedded both public records. Actual boot policy depends on the bootstub code and build configuration. Stock app SHA-256 `05438547248ecc4d14fdec82f22f28704119d76b6dc3eac6768f5664a3d53b00`, stock bootstub SHA-256 `abe5fde542d4acac98677d00f78d8abf9776ad8f5f04fbd2f142b495b8766427`.

The bench extracted the two package archives into its own directory. The archive hashes matched the Ubuntu package index. GCC `15:13.2.rel1-2` was `519a5d0e5292a4b4861f69ae96e8918149bfd1646072ca53451ccfb8c5a91948`. Binutils `2.42-1ubuntu1+23` was `2aab2d6a7e4c21ce33462f8b52b972e2a8e4597e79b5add5502e2d1f3e543472`.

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

All 80 automated cases passed on PATGAMING WSL with networking disabled. They cover synthetic selector trials, real directory exchanges interrupted by child-process exits, loss of parked evidence, competing writers, baseline fallback, stale acknowledgements, precise source pins, LFS corruption, ELF validation and parked telemetry coverage. A separate source handoff bench used all three actual hydrated source trees and the matching firmware artifacts, including all six directed transitions and an unacknowledged trial on each candidate. Both failed trials returned to Kennesaw. The report hash is `a18fc67e5d344d47dcceab533dbaea49981227367bfd14baff0f908ea72abaac`.

```bash
unshare --net -- python -B tools/ody/offline_switch/run_source_bench.py /path/to/three-worktree-parent
```

The handoff acknowledgement comes from a repeat source inventory. It does not start the app or manager. The synthetic and source benches leave the production updater, AGNOS startup, hardware model inference and physical power-loss recovery for later gates. The three WSL source worktrees used about 2,950 MiB plus 246 MiB of shared Git objects. These numbers exclude an on-device ARM app build, maps, logs and reserved recovery space.

## Settings isolation

```bash
unshare --net -- python -B tools/ody/offline_switch/settings_preflight.py /path/to/three-worktree-parent
```

This runs the exact checked-in Python settings profiles with in-memory stores and models startup cleanup using the checked-in key definitions and manager source. In a shared-store sequence, Ideal drops Kennesaw's gentle set-speed override, Etowah drops Ideal's pass-hint override, and Kennesaw's return reapplies its v2 profile and resets the example timer to 60 minutes. Fresh Kennesaw and Ideal stores use 60 minutes and fresh Etowah uses 1,800. Six activations with separate stores preserved their synthetic overrides and kept unavailable keys out. A device implementation needs per-build settings isolation and a parked power-off check before approval.

The application exchange runner checks settings from the selected x86 payload under its runtime lease. The native settings child loads the active app's Params library. It checks startup clears, invokes the device migration on synthetic values, fills defaults, applies the exact profile and verifies typed overrides on reopen. Both unconfirmed candidate trials exercise a native timer write before the runner restores Kennesaw and checks its independent store.

With networking disabled, the exact three x86 payloads passed nine selections over all six directed switches. The bench verified three native settings initializations, six reopens, and both Kennesaw fallbacks. In the unconfirmed trials, Ideal wrote a synthetic timer of 121 minutes and Etowah wrote 46 minutes. Kennesaw reopened at its original 90-minute fixture on both fallbacks and passed the driving and monitoring smoke checks again. Report SHA-256 `79efa7a3550b2d08e69700c3d02f0ecadfefcec890b20ac2fd6fa5e40303c039`.

A repeat with the firmware gate enabled passed the nine selections and both settings and model fallbacks again. All 80 focused tests passed. Repeat report SHA-256 `7d907629f4e6a71a04bcd2d69e6a8f733b2e5d31f58759501422767984e58ace`. [Earlier application exchange report](https://github.com/prehkopf/openpilot/blob/801e5b23a75f6b2cc3087c640bc1d63cda872c9e/tools/ody/offline_switch/app-exchange-qa.json)

The settings and model children now share a per-build scratch `PARAMS_ROOT` and bench-specific prefix. The native settings child reports the directory it verified. Model readiness must resolve that same filesystem and inode before and after the smoke process. The controller rejects a different settings identity even if the app manifest and trial nonce match. Ambient Params variables are overridden in both children.

In the paired-settings regression, real Linux child processes and synthetic preference files covered all six switch directions. The test retargeted each candidate's settings symlink during the smoke process to a second directory with identical contents. Both attempts remained pending. A fresh controller then restored the Kennesaw app and its original settings directory. This regression uses simulated smoke output.

The full native x86 repeat at `5680262515eb2cf01bd01027a5391944b93ad716` passed nine selections across all six switch directions and both unconfirmed-trial fallbacks. The three settings initializations and six reopens passed with the model smoke process verifying the same directory. The two candidate timers changed to 121 and 46 minutes in their own test stores. Kennesaw reopened at 90 minutes and passed both model checks after each fallback. All six compiled driving and monitoring files matched the published PC hashes. The repeat with the Kennesaw reserve and capacity checks enabled passed the same nine selections and both fallbacks. All 95 focused tests passed offline on PATGAMING WSL, including the native Cap'n Proto cases and opt-in OverlayFS regression. Report SHA-256 `a412cfb17fbdf61de411d0ce5f24150a9a9fcd3c017e38a07ae576352945aee2`. [Current application exchange report](app-exchange-qa.json) · [Earlier pairing report](https://github.com/prehkopf/openpilot/blob/24b2053609e87fae12f80863513eaad807977575/tools/ody/offline_switch/app-exchange-qa.json)

The device launch still needs to bind the selected app and settings root through recovery, verify consumers of the fixed `/data/params/d` path, and account for shared model and map paths, device identity and updater state. Use explicit, typed fields for any approved migration. Kennesaw and Ideal's native flag-filtered key enumeration aliases entries, so this probe uses the unfiltered enumeration used by the manager. It uses generated settings and leaves any enrolled device data outside the test.

## Native PC models

All three release sources built with the native x86 WSL `scons --minimal` path under a disabled network namespace. The existing model smoke check independently exited 0 in each build, reporting 553 finite driver-monitoring values and 21 driving outputs with finite numeric values on synthetic images. The compiled models are specific to this PC build environment. The hashes record artifact identity for the smoke checks.

| Ref | Driving model SHA-256 | Monitoring model SHA-256 |
| --- | --- | --- |
| `ody-dev` | `3d11d087770083e04c8a0746bf9834771ce5ef8c4dfbf0c342cd61a0b35e7a25` | `d4f7cc08cc392d185c52fac859e5126a45b38d39ab2b9b1a11fda000ef7ec9e5` |
| `ody-test` | `237f4c19185b6a8f2a322d7af3979e87f9ba1d4b29677c84d21c12b6c2acb743` | `10f5ea686ae217251b4e4e939bd508fc09216a5d78fb1f5b61f037ac56afe739` |
| `ody-next` | `34e3df2bc122791235b8005ec839ef5c254f53c9e162f25b22ee52995e3a05ce` | `8492b237d59357c23d4bdd0ca6392f3cb940b50655a52525f4fd317a1e4e28a6` |

Pass `--models` to `run_source_bench.py` to require this smoke check from each selected build before the bench acknowledges its handoff. The isolated run passed all nine handoffs and both baseline fallbacks with the repeated model checks. Its report hash is `5b31167932f680c0a1c4f28e02722b24b92d3e0d162d62a70539ffa9b0786896`. The check uses an isolated Params prefix. Actual application launch on AGNOS remains a separate gate.

## Atomic application directory exchange

```bash
unshare --net -- python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent
```

The Linux bench copies each verified release file list and audited runtime outputs into a private scratch directory, then runs the existing x86 model smoke from the one active application path. It retains the original verified copies outside the exchanged directories. A journal records the trial before staging. The exchange keeps the active name present, and Linux directory sync covers both parents. [Linux rename and exchange](https://man7.org/linux/man-pages/man2/rename.2.html) · [Linux file and directory sync](https://man7.org/linux/man-pages/man2/fsync.2.html)

With networking disabled, all nine selections covered the six directed switches. The model smoke ran from the exchanged active path and passed for driving and monitoring before each acknowledgement. Both unconfirmed candidate trials returned to the protected Kennesaw copy and repeated both checks successfully. The report SHA-256 is `8bf44dd72f3d24df9ba5908668f932586bf2e1b9b7232590db237d31bbc99934`.

The three sealed x86 payloads total 3,814,738,072 bytes. Holding the largest active and staged copies alongside them plans for about 6.37 GB of file data, plus filesystem overhead, model caches and any interrupted staging directories. The manifest hashes cover sorted tuples of relative path, file mode, byte size and file SHA-256 encoded as compact JSON. Measure ARM bundles and actual free space separately before device work.

The later settings run measured 3,856,883,712 allocated bytes across the three sealed x86 payloads on WSL ext4. Adding two copies at the largest measured allocation gives 6,443,040,768 bytes for a sealed set, active app and staged app before caches, settings or interrupted staging. This is a PC storage estimate. Reserve headroom using the eventual ARM artifacts and the comma's measured free space.

### Kennesaw reserve and storage checks

The current PC controller pre-stages a separate verified Kennesaw directory on the same filesystem as the active path. This is an additional full copy beyond the allocation estimate above. Before a new candidate starts, the bench measures available blocks and inodes for staging, any Kennesaw reserve rearm, and a journal allowance. If a trial remains pending, the bench can exchange the reserved Kennesaw copy into the active path. If Kennesaw is already active after a previous exchange, the bench reuses it. A subsequent candidate requires a verified reserve again. The sealed baseline stays outside the scratch tree. [Linux filesystem capacity fields](https://man7.org/linux/man-pages/man3/statvfs.3.html) · [Linux atomic directory exchange](https://man7.org/linux/man-pages/man2/rename.2.html)

The capacity check includes at least 256 KiB and 16 inodes for the bench journal and rounds copied files to whole filesystem blocks with a metadata allowance. It leaves interrupted staging files in place and counts their effect through current free space. Journal exhaustion fails the gate. Device sizing must measure the real ARM copies, runtime and settings, logs and maps, and extra staging during rearm. Validate the same storage conditions with the eventual launcher before a parked trial.

The current native WSL run measured 3,856,896,000 allocated bytes for the three sealed x86 copies and 1,293,078,528 for the Kennesaw reserve. The sealed set, reserve and two maximum-size copies total 7,736,147,968 bytes before journal allowance, caches, settings or interrupted staging. These measurements are for the PC's ext4 filesystem.

| Build | Files | Bytes | Sealed manifest SHA-256 |
| --- | ---: | ---: | --- |
| `ody-dev` | 4,357 | 1,278,990,020 | `046dadbfcfccf0e421ec72fa3e5c827ac33629433de8e9a7fbb74679bd6d6730` |
| `ody-test` | 4,343 | 1,278,583,651 | `038f415cc18e27fac3ec33992f89a32faa05f0b07691e4926d894531600f4c08` |
| `ody-next` | 4,326 | 1,257,164,401 | `d4d659aff1da39065f29192f878ce21062e984301b21a1325523fbe7bce62162` |

The injected process exits cover both sides of the exchange. The next eligible operation restores the sealed baseline for an unconfirmed trial. Stale or missing parked evidence, a held updater lock, finalized staging, and a lost journal freeze handoffs. The gate and updater lock in this runner are bench fixtures. This tests process-crash recovery on WSL ext4. Physical storage power-loss recovery, production updater coordination, actual parked evidence and ARM app startup remain rehearsal gates.

The scratch handoff also refuses mounts at or beneath its root. A real OverlayFS regression keeps the old app mounted as the lower tree, leaves the updater lock free, and verifies a successful handoff only after clean unmount. The isolated bench has one relevant mount namespace. [Updater ownership and device gates](rehearsal.md#updater-ownership-during-a-handoff)

Run the opt-in mount regression on an off-device Linux bench with OverlayFS and mount privileges. The test requires a separate mount namespace and uses only its scratch paths.

```bash
unshare --net --mount --propagation private -- env RP75_TEST_OVERLAY=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -m pytest -q -p no:cacheprovider tools/ody/offline_switch/test_app_exchange.py
```

The mount checkpoint passed 86 tests with networking disabled on PATGAMING WSL, including the real mount and four synthetic regressions. Three existing parked telemetry cases were excluded from the repeat because this WSL environment lacked the native Cap’n Proto bindings.

## Guest ext4 power-cut bench

The headless QEMU bench reloads the sealed fallback from the same initramfs archive at each boot and uses a new, disposable ext4 data file for each fault case. The seal contains selected application files from the three recursively verified release pins, their native x86 Params libraries and their matching AGNOS manifests and signed Panda artifacts. The guest runs the selector with a synthetic parked gate and checks the app inventory and settings in place of full model and manager readiness. At a named fault boundary, the host forcibly stops the emulator. A fresh guest boots from a copy of the interrupted data file, observes ext4 journal replay, and checks the exact prior or candidate file hashes and modes required at that boundary. Each recovery also verifies the sealed files and runs a read-only consistency check after the guest unmounts the replay copy.

The guest bind-mounts the selected settings directory at its private `/data/params`. A fresh child loads the selected app's exact Params wrapper and native library and calls the exact read-only modem method on a synthetic timer. This verifies that both APIs see the same path and value. A candidate can write a distinct timer before its acknowledgement is interrupted. A new guest checks all three stored values independently and keeps the fixed path unavailable until a handoff passes the parked gate. [Linux bind mounts](https://man7.org/linux/man-pages/man8/mount.8.html#DESCRIPTION)

```bash
unshare --net -- python -B tools/ody/offline_switch/powercut_bench.py /path/to/three-worktree-parent /path/to/extracted-qemu-tools /path/to/local-x86-kernel --jobs 4
```

| Journal state after reboot | Expected result |
| --- | --- |
| Unattempted candidate selection | A fresh eligible attempt can select the verified candidate. |
| Pending trial or pending recovery | A fresh eligible attempt restores the independent Kennesaw payload. |
| Valid confirmation after readiness | The selected app must match the already-validated build. |
| Parked evidence missing | Keep the verified active files and journal unchanged. |

The unattempted selection and acknowledged selection use the same journal shape. The fixture records the fault phase externally, then grades the replay against that phase and the verified active app identity.

All 28 cases passed using QEMU 8.2.2 and Linux `6.18.33.2-microsoft-standard-WSL2`. The 24 standard cases covered nine fault boundaries for each candidate selected from Kennesaw, the other four directed switches at readiness, and a second cut during each candidate's recovery. All 18 standard pending journals recovered to Kennesaw. The six remaining standard cases followed the valid unattempted or already-confirmed candidate selection. Every replay verified all three settings stores, started with the fixed path closed, matched native Params to the fixed-path reader, and kept Kennesaw's test timer at 90 minutes. Each replay refused recovery with missing parked evidence, preserved the sealed payloads and passed `e2fsck -fn` after clean unmount.

Four added cases left 786,432 bytes available for the journal and 2,125,824 bytes free in total on the guest ext4 disk. The baseline native Params library alone was 4,211,536 bytes. Both candidates returned to the already-allocated Kennesaw directory, including a second cut during each recovery. The guest checked that the active directory reused the protected inode. Report SHA-256 `d2d7ac993be85c89a750f56d8b1a0c18910659ec5c5d96750f0ea5a2363c5eea`. [Current power-cut QA report](powercut-qa.json) · [Earlier fixed-path QA report](https://github.com/prehkopf/openpilot/blob/44d42c28264117a199a44e9e1f09564f1eb9ac3d/tools/ody/offline_switch/powercut-qa.json) · [QEMU and BusyBox package checksums](powercut-tool-packages.json)

The backing file uses QEMU `cache=none`. The fixture tests abrupt guest loss and ext4 reload on the PC. Physical storage failure, device startup and updater coordination still have separate acceptance gates. [QEMU drive cache modes](https://www.qemu.org/docs/master/system/invocation.html)

## Runtime lease and readiness receipt

The checked handoff holds its coordinating locks through the exchange, model child and acknowledgement. The model child inherits the runtime lock descriptor, so its lock remains held even if the supervisor dies. The test kills the supervisor, observes that another handoff is blocked while the child is alive, then observes its exit and verifies recovery to Kennesaw. [Linux flock lifetime](https://man7.org/linux/man-pages/man2/flock.2.html) · [Python descriptor inheritance](https://docs.python.org/3/library/subprocess.html#subprocess.Popen)

A private pipe carries a bounded receipt with the current trial token, active manifest digest, build, revision, resolved settings directory identity and both model smoke results. The receiver rejects a silent child after the deadline, malformed or incomplete receipts, mismatched identities, stale tokens and missing finite outputs. The directory comparison uses both filesystem device and inode number during the current attempt. The actual device manager and process tree, AGNOS startup and coordination with the production updater still need their own checks. [Linux inode metadata](https://man7.org/linux/man-pages/man7/inode.7.html)

With networking disabled, the leased runner passed all nine selected-directory smoke checks and both Kennesaw fallbacks. Each staged bundle added one manifest file to the earlier exchange payload. Report SHA-256 `82d4e9a13e682e523b99da70b9c05109850c6c955ae4c724e970838a24e29ffd`. The final focused tests also verify that duplicate receipt fields are rejected.

## Exact stock launcher and update staging

The launcher bench copies the three exact published launcher scripts into a disposable root for each build. Only the stock launcher and ordinary filesystem utilities run there. The launcher runs as an unprivileged child under a scratch `/data`, with a manager receipt fixture and no AGNOS or vehicle interfaces. The host starts the runner in a private network and mount namespace. [Linux chroot command](https://man7.org/linux/man-pages/man1/chroot.1.html)

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/launcher_bench.py /path/to/three-worktree-parent
```

All three stock launchers consumed a finalized fixture despite the default updater lock being held. Stopping the launcher process immediately after the first move left the active name missing, with the prior app and finalized update still present at their staging paths. The guarded bench launch checked both leases and fixed staging before starting the selected app. It refused either occupied lease, finalized staging and the interrupted restart. Clear staging reached the fixture manager with the expected revision and app path. The report includes the nine exact script checksums. Report SHA-256 `3538cba544263acb55b31320017db4be833e0c0ac9b39c4523e39a92f8ce2665`. [Launcher QA report](launcher-qa.json) · [Linux advisory locks](https://man7.org/linux/man-pages/man2/flock.2.html#NOTES)

This proves the stock launcher and proposed ownership checks in an app-only fixture. Production still needs one supervisor to own every relevant launcher and updater entry point, apply the same checks to their actual paths and mounts, and verify the selected manager and normal updater resume. [Rehearsal decision criteria](rehearsal.md#updater-ownership-during-a-handoff)

### Launcher lease after supervisor or manager exit

The same runner starts each exact launcher in a private process group with an inherited launcher lease. The scratch manager confirms the build, `/data/pythonpath` and its working directory. Linux PID file descriptors track the launcher and the manager fixture through the faults. Killing the owner frees its updater lease. The stock shell keeps the launcher lease and a competing launch is refused. Letting the manager fixture exit leaves the shell alive and the competing launch still blocked. After the group stops, a fresh guarded launch reaches the expected manager.

```mermaid
flowchart LR
  start["Guarded stock launch"] --> owner["Owner killed. Launcher lease stays held."]
  owner --> manager["Fixture manager exits. Stock shell stays alive."]
  owner --> refused["Competing guarded launch refused"]
  manager --> refused
  manager --> stop["Stop the owned fixture group"]
  stop --> retry["Fresh guarded launch passes"]
```

All three pins passed both refusals and the fresh launch. Two runs matched, including all nine independently verified script hashes and the original staging results. All 107 focused checks passed. The test uses the exact stock shell scripts, an inert manager fixture and scratch staging. The device gate covers the real manager, detached services and any other writer that can retain the prior app or settings directory. Report SHA-256 `b84527654818c5ee484fc0df44b12dd02fefc9c36dc95373b40c8b97b4cb23f2`. [Launcher ownership QA](launcher-ownership-qa.json) · [Rehearsal decision criteria](rehearsal.md#updater-ownership-during-a-handoff)

### Stock updater startup and clean unmount

The updater bench runs the exact `updated.py` from each verified native checkout with native Params. Each process uses a sparse scratch worktree with the exact published branch, commit and fork origin. A private mount namespace contains the real OverlayFS mount. The harness confines privileged mount operations to validated scratch paths and provisions a new empty staging root. A private network namespace and an empty Git protocol allowlist keep the check offline. [Git protocol allowlist](https://git-scm.com/docs/git#Documentation/git.txt-codeGITALLOWPROTOCOLcode)

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/updater_bench.py /path/to/three-worktree-parent
```

Each stock updater refused startup while the lock was held. A fresh process started after release, mounted the expected app, reported its exact revision and origin, and retained the lock while idle. A fixture-issued check was turned away by Git's disabled transport and returned to idle with one recorded failure. All three kept the active Git selection and left no finalized update. The overlay remained mounted after the updater exited, and the bench verified a clean unmount and lock release. The three updater source hashes independently matched the published Git objects. Report SHA-256 `281290cb2d77d6686c38d0e515d9491e70c25646eca04e04e0f6e24d1599be53`. [Updater QA report](updater-qa.json)

This evidence covers an owner starting the updater process in isolated Linux. The parked rehearsal still requires a supported manager-driven start, the real staging and Params paths, and a clean unmount in the actual runtime context.

### Manager scheduling and updater recovery

The managed updater bench runs each pin's exact `PythonProcess`, `ensure_running`, offroad predicate and updater. The fixture enables only the updater entry for the PC run and supplies the schedule. It uses the same isolated native settings and OverlayFS adapter as the direct updater bench. The full manager loop remains a device integration gate.

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/managed_updater_bench.py /path/to/three-worktree-parent
```

For each of the three pins, the exact process controls deferred the updater while excluded, and the offroad predicate kept it stopped in the simulated onroad state. A deliberate premature start produced a dead process handle that persisted after lock release. Applying the exclusion cleared the handle. With the lock released, the manager started a new updater child and verified the selected branch, commit and origin. The child reported the disabled-transport check and returned to idle. The simulated onroad transition stopped and reaped the child, followed by an explicit clean unmount of its surviving overlay. Nine source hashes independently matched the published Git objects. The repeat matched SHA-256 `39e71971bb5b25ade30a6f5dd5314ad50de60e564fa62567fda192dd9b3a3107`, and the direct updater report also matched its previous checksum. [Managed updater QA](managed-updater-qa.json)

### Detached settings writers during recovery

The detached writer bench uses each pinned `DaemonProcess` and the exact `manager_cleanup` from the selected PC app. It uses the Athena and Sunnylink process entries and substitutes their network payloads with local fixtures. Each fixture writes the daemon's ping key through that app's native Params library after manager cleanup and owner exit. The exchange owner tracks both known writers with PID file descriptors and supplies their liveness to the handoff gate.

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/daemon_writer_bench.py /path/to/three-worktree-parent
```

```mermaid
flowchart LR
  clean["Exact manager cleanup and owner exit"] --> both["Two detached writers survive"]
  both --> one["Athena fixture exits. Sunnylink fixture remains."]
  both --> refused["Selection and recovery refused. Journal stays intact."]
  one --> refused
  one --> drained["Both owned writer handles report exit"]
  drained --> fallback["Pending candidate returns to sealed Kennesaw reserve"]
```

The runner exercises the real directory handoff on the staged native x86 application and synthetic settings. It uses positive parked evidence from the harness. It stops the local writer payloads through the fixture and checks process exit independently. Device activation still requires ownership of every relevant writer and its mount namespace. [Rehearsal decision criteria](rehearsal.md#updater-ownership-during-a-handoff)

Both runs passed all 12 blocked transition and recovery probes. All six fixtures wrote after stock manager cleanup and owner exit. The repeat independently checked that every inactive settings store retained its daemon state before recovery. Ideal and Etowah each returned to the pre-staged Kennesaw copy with its original settings after both writers exited. All nine stock manager blob hashes matched the verified pins. All 107 focused offline tests passed. Report SHA-256 `4c0852d0e9eba1e4f92efc9c8c216258cfc0da537e06187b83268b0488e562f3`. [Detached settings writer QA](daemon-writer-qa.json)

### Manager preparation and offline registration

The runner starts each exact portable x86 manager with `PREPAREONLY=1`. It uses the selected app's native Params, exact Git metadata and settings profile. Each case has a fresh private settings directory and a synthetic persist path. The fixture substitutes modem and registration network calls, skips boot-log collection and uses an in-memory marker for available authentication material. Its network-denied path advances the retry clock without waiting on a real modem or endpoint.

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/manager_prepare_bench.py /path/to/three-worktree-parent
```

Verification compares the manager's completed identity with the expected local fixture and requires the selected revision, branch, origin and native settings profile. The fixture records state categories and whether the registration network path was entered. The actual device's persisted identity, authentication material, registration state and normal manager runtime remain separate rehearsal evidence. [Rehearsal decision criteria](rehearsal.md#app-and-settings-pairing)

```mermaid
flowchart LR
  trial["Selected portable trial app"] --> prepare["Exact manager preparation in private Params"]
  prepare --> check{"Expected local identity after preparation?"}
  check -->|Yes| eligible["Pass the bench identity check"]
  check -->|No| pending["Leave the trial unconfirmed"]
  pending --> restore["Restore protected Kennesaw and prepare again"]
```

For the handoff test, the writable app comes from the verified portable package and the selected manager inherits the runtime lease. The PC package includes a scratch prebuilt marker to keep preparation from refreshing its Git index. Startup and recovery use a fresh synthetic profile and the exact selected Git identity. The rejected trials leave their journals pending, and the fresh controller must acknowledge Kennesaw only after its reserved copy prepares with the expected local identity.

All 18 standalone preparations completed in both runs. Six matched the expected identity from the persisted or cached local record. A conflicting or unregistered cache took precedence over the persisted fixture identity. Missing authentication material yielded an unregistered state. Only the three missing-local-identity cases entered the simulated network retry path. In the directory handoff, Ideal's missing identity and Etowah's conflicting cache kept both trials unconfirmed. Both restored and prepared the reserved Kennesaw copy. All nine pinned source hashes matched, and all 107 focused tests passed. Report SHA-256 `003894a0a39aecf154be0e03af4b18959407f0a7eb1f5179bdb3a457782aacc0`. [Manager preparation and recovery QA](manager-prepare-qa.json)

### Parked evidence at transition boundaries

The parked interlock bench uses Kennesaw's native messaging stack in a private IPC prefix with synthetic publishers. It checks both message age and local receipt age, uses the fixture's BOOTTIME clock for Panda and MONOTONIC for the Python publishers, and rejects old, repeated, future and invalid frames. The fixture requires offroad status, Park, standstill with consistent speed, the parking brake, and fresh corroborating signals showing ignition off and controls inactive.

```bash
unshare --net --mount --propagation private -- env PYTHONPATH=/path/to/ody-dev:/path/to/ody-dev/msgq_repo:/path/to/ody-dev/opendbc_repo python -B tools/ody/offline_switch/parked_interlock_bench.py /path/to/three-worktree-parent
```

During the staged exchange test, a missing car stream closes the gate. The captured fault stays latched until that attempt ends, even when valid packets return before the exchange. A separate checked recovery can proceed with fresh evidence. The fixture's rates, age limits and speed tolerance apply to the bench. The device still needs a reviewed, trustworthy continuous parked source and independent runtime ownership. [Parked rehearsal evidence](rehearsal.md#evidence-before-activation)

Two isolated runs matched. The gate refused initial missing evidence and all 11 IPC faults for selection and boot. It refused confirmation and recovery for both pending candidates while the car stream was silent. Fresh evidence restored the reserved Kennesaw copy in both cases. The staged lapse preserved the active Kennesaw directory even after fresh packets returned. All 124 focused tests passed. Report SHA-256 `77a69bb38ae200a614b2da2ce46a807a4294c3e5947c7ac52b1d0e453a297ba4`. [Parked signal QA](parked-interlock-qa.json)

### Read-only parked system snapshot

The separately approved survey can stream a system snapshot into the existing Kennesaw session. The collector compares Git and settings identities locally, summarizes scope by namespace, and reports free space and inodes. The companion telemetry collector measures existing topic freshness. [Parked survey command and coverage](rehearsal.md#survey-tool-and-recorded-evidence)

All 12 new checks passed in both 119-test WSL runs. The checks used a live Linux child for process and namespace evidence, a real local Git rewrite, and fixtures for registration redaction, changed settings and malformed inputs. The live command refused the PC. Report SHA-256 `1bd43e97e1c45a09f85b861bbbeb2904cc607c4f7443a2413bc16809bb33008c`. [System snapshot QA](device-survey-qa.json)

### Platform evidence before selection and fallback

The platform admission bench runs the exact stock Panda startup functions with inert endpoints. It records which reset, flash, bootstub and DFU recovery calls stock would request, while using the signature from the verified signed bench application. The handoff fixture separately checks a fresh, boot-bound AGNOS and internal H7 observation against the verified bundle before selection, after staging, at confirmation and before recovery.

```bash
unshare --net --mount --propagation private -- python -B tools/ody/offline_switch/panda_admission_bench.py /path/to/three-worktree-parent
```

```mermaid
flowchart LR
  sample["Fresh observation from the current boot"] --> match{"AGNOS, internal H7 mode, full signature and bootstub match?"}
  match -->|No| freeze["Hold app and journal for review"]
  match -->|Yes| stage["Stage the verified app and recheck platform"]
  stage --> confirm["Confirm the trial only while evidence still matches"]
  freeze --> recovery["Restore protected Kennesaw after a fresh match"]
```

The exact stock wrapper requested an internal reset even with a matching application. A mismatched signature with the same log prefix still requested a flash, and a DFU fixture still requested recovery with a matching application. The platform witness alone therefore leaves the stock reset and firmware-writing paths unresolved. The rehearsal gate requires exclusive ownership and a verified launch path that keeps those operations outside the approved selector trial. [Platform and updater ownership gates](rehearsal.md#evidence-before-activation)

The guarded journal records its admission policy. A fresh controller that reopens a guarded journal without its platform observer refuses recovery. The fixture also leaves the trial pending after a late mismatch and checks the active Kennesaw directory before allowing recovery with fresh evidence.

The repeat matched across all three exact pins. The fixture refused 24 early changes and one after staging. Both candidate trials refused confirmation after a signature change and refused recovery after reopening without the guard or with a mismatched observation. Each restored the reserved Kennesaw copy once fresh evidence matched. The actual Panda endpoints were replaced by inert fixtures. All 124 focused tests passed. Report SHA-256 `4eedab5321d02bb9e94a6f3cc66d8ccba078cb83d6987d039b2f77dbb28b5a0e`. [Panda startup and admission QA](panda-admission-qa.json)

#### Platform admission after guest power loss

`--platform-guarded` runs the ext4 power-cut matrix with the guarded journal. The test persists the departing QEMU guest's Linux boot ID on its disposable disk. After replay, a fresh guest must reject that previous boot's observation even with a fresh timestamp. It also probes an omitted observer, missing or stale evidence, a different full signature and a missing bootstub digest. Each probe must preserve the replayed journal and active directory. A matching observation from the new boot then allows the recorded selection or protected Kennesaw recovery.

```bash
unshare --net -- python -B tools/ody/offline_switch/powercut_bench.py /path/to/three-worktree-parent /path/to/extracted-qemu-tools /path/to/local-x86-kernel --jobs 4 --platform-guarded
```

The boot identities, ext4 cuts and recovery are real guest observations. The platform data comes from a fixture backed by the signed bench bundles. The device gate still requires a trusted observer for the actual AGNOS and Panda state. [Device rehearsal criteria](rehearsal.md#evidence-before-activation)

All 28 guarded cases passed ext4 replay and clean filesystem checks. Six refusals per case preserved the journal and active directory. All 22 pending cases restored Kennesaw, including the four low-space cases and the cases with a second cut during recovery. At low space the guest reused the reserved Kennesaw inode and verified its native settings with 786,432 bytes available. All 28 cases in the standard control also passed. The outcomes in both matrices matched the earlier run when comparing app, journal, settings and filesystem results. The kernel, sampled payloads and tool packages independently verified, and all 124 focused tests passed. Report SHA-256 `0bedc51d39892fe6f697f4d8f5b9f904b5023f610ff099c1e3454cf4643cc7a2`. [Guarded power-cut QA](platform-powercut-qa.json)

### Guarded portable handoff matrix

The guarded PC run combines the complete portable build set, protected recovery copy, synthetic parked and platform observers, and the selected app's exact manager preparation. The manager, settings check, model process and resumed updater use the same build-specific native Params directory. The separate parked observer keeps polling throughout preparation and model execution, and the guarded journal requires platform evidence after reopening.

```bash
unshare --net --mount --propagation private -- env PYTHONPATH=/path/to/ody-dev:/path/to/ody-dev/msgq_repo:/path/to/ody-dev/opendbc_repo GIT_ALLOW_PROTOCOL= GIT_OPTIONAL_LOCKS=0 python -B tools/ody/offline_switch/run_app_exchange.py /path/to/three-worktree-parent --guarded-handoff
```

```mermaid
flowchart LR
  sealed["Verified portable build and protected Kennesaw reserve"] --> gate["Fresh parked and platform evidence"]
  gate --> prep["Exchange app and bind its native Params"]
  prep --> ready["Prepare exact manager and run both models"]
  ready --> confirm{"Evidence still matches?"}
  confirm -->|Yes| updater["Confirm journal and resume managed updater"]
  confirm -->|No| pending["Keep trial pending until fresh evidence"]
  pending --> sealed
```

Ideal's fault withdraws the car stream after the candidate's settings write. Etowah's fault changes the observed Panda signature. The same faulty evidence must refuse confirmation and reopening recovery. After the fixture restores matching evidence, check the pre-staged Kennesaw directory through the normal prepare, model and updater path. [Device gates](rehearsal.md#evidence-before-activation)

With networking disabled, nine selections covered all six switch directions, and both faulted trials restored the reserved Kennesaw directory. Each of the 11 successful handoffs completed exact manager `PREPAREONLY`, both native x86 model checks and stock updater resume against one build-specific native Params directory. The run refused all 22 transition probes while the updater held its lease or its overlay remained. The settings, models and updater receipts matched the earlier managed run apart from model timings. Both faults refused confirmation and then refused recovery after reopening with the fault still active. The recovery refusals preserved the pending journal and active app.

The sealed set plus three writable copies gives a PC planning estimate of 9,371,594,752 allocated bytes before settings and scratch. All 124 focused tests passed. The separate 18-case manager preparation run and its two identity-fault recoveries reproduced SHA-256 `003894a0a39aecf154be0e03af4b18959407f0a7eb1f5179bdb3a457782aacc0`. The bench supplied Park, installed platform identity, local registration and runtime ownership. The device still needs the parked survey, complete ARM bundles and AGNOS 19.9/Qualcomm startup, installed Panda identity, service ownership and measured headroom. Report SHA-256 `46cb815b70383ac0b8b66ac8de3a5a93ff3ec9d5cb17622bcc6f8ac7b53ce938`. [Guarded portable handoff QA](guarded-runtime-qa.json)

## Runtime artifacts

```bash
unshare --net -- python -B tools/ody/offline_switch/runtime_inventory.py /path/to/ody-dev ody-dev --architecture x86_64
```

The read-only inventory verifies the source pin, hashes the selected launch, model and platform files, and inspects native binaries with `readelf`. Its report records the interpreter, required libraries, search paths and symbol versions without loading the binaries. It checked 29 artifacts, including 17 ELF executables or libraries, on each exact x86 build. The reports found host-specific FFmpeg and generated locationd search paths. The same check with `--architecture aarch64` rejected the x86 `libparams_c.so` as intended. The official stock 0.11.2 `camerad` blob `1cb6f8210a7aa2b411dba21c9b1514f499229e0f` was a positive AArch64 metadata control with `/lib/ld-linux-aarch64.so.1`. It belongs to a different source build.

Architecture and static metadata are only part of the ARM gate. Check the target system's loader and dependencies, the exact Python imports and Qualcomm model artifacts on the approved platform. The AGNOS 19.9 system image from the checked-in manifest returned HTTP 200. The execution policy blocked the bench download command before it ran, so the root filesystem was unavailable for inspection.

### Declared ARM libraries and version nodes

`arm_loader_audit.py` checks a separately extracted filesystem against the archived ARM measurements or an exact runtime inventory. Supply the library directories as paths inside that filesystem. The audit resolves the AArch64 interpreter and transitive dependencies, and matches their SONAMEs and required version nodes. Absolute symlinks are resolved inside the image. It rejects ambiguous providers, incorrect machine types, missing libraries and version nodes, and embedded search paths that need target-loader verification.

```bash
unshare --net -- python -B tools/ody/offline_switch/arm_loader_audit.py /path/to/ubuntu-arm64-sysroot --library-dir /lib --bench-records
```

For target evidence, replace the Ubuntu control with the verified extracted AGNOS 19.9 root, pass its declared library directories and select `--runtime-inventory` with the full exact AArch64 report. Static version nodes are one prerequisite. Target-side symbol binding, loader search behavior, Python extension imports and Qualcomm execution still need their own checks. [ARM bundle readiness](rehearsal.md#evidence-before-activation)

The Ubuntu control resolved all 12 recorded requirements through five ARM provider binaries. Each provider's digest independently matched its file in the corresponding checksum-verified Ubuntu package. The rebuilt CPU, IPC and Params reports exactly reproduced their published digests. A compiled AArch64 fault fixture rejected a missing transitive library, an older version node under the same SONAME, and an x86 replacement. All 123 focused tests and Ruff passed. Report SHA-256 `b57902af089fdcfba0f64a74fa4cbaeb39c97cf623389b1a0d4dfa3c5ac2649d`. [ARM static dependency QA](arm-loader-qa.json)

## AArch64 CPU and Msgq bench

The bench extracted 22 Ubuntu Noble packages into an isolated toolchain after checking their SHA-256 hashes against the local APT index. The tested tools were GCC 13.3.0, QEMU user mode 8.2.2 and the Noble AArch64 glibc 2.39 runtime. The runner built the native Msgq implementation and its checked-in C++ tests from each exact, recursively verified checkout. It ran the executable under QEMU's Cortex-A57 CPU with networking disabled and a private shared-memory mount.

```bash
unshare --net -- python -B tools/ody/offline_switch/arm_cpu_bench.py /path/to/three-worktree-parent /path/to/extracted-toolchain-root
```

Kennesaw, Ideal and Etowah all pin Msgq `e7396e76dadbb49e374d4b664ff6bbb43a39bcb0` and passed 14 of 14 cases each. Their AArch64 executables matched byte for byte at SHA-256 `9796b611e66c0fd8b1e435eac97cbd192d73b73a413300997d06742c40408890`. The test loaded `/lib/ld-linux-aarch64.so.1` from the isolated Ubuntu runtime. ELF metadata recorded requirements up to `GLIBC_2.34` and `GLIBCXX_3.4.32` with no embedded library search path. A fresh repeat produced the same report SHA-256 `53da872a11457118d46420ebb95e438c188b18e3d44e3237af8c6a8dcc591d33`. [AArch64 QA report](arm-msgq-qa.json) · [Toolchain package manifest](arm-toolchain-packages.json)

The optional `--python-root` run uses an isolated AArch64 CPython 3.12.13 runtime. The archive SHA-256 `11e713ae1f969385907a76533cc554f6b2e3f1a84896009f91c3fc871034a170` matched the publisher's digest. Host Cython 3.3.0, pinned in the three lockfiles, generated the bindings. The bench built `ipc_pyx.so` and `visionipc_pyx.so` and verified their exported Python entry points and imports from the staged ARM library files. [CPython distribution and digest](https://github.com/astral-sh/python-build-standalone/releases/expanded_assets/20260807)

```bash
unshare --net -- python -B tools/ody/offline_switch/arm_cpu_bench.py /path/to/three-worktree-parent /path/to/extracted-toolchain-root --python-root /path/to/aarch64/python
```

All 29 pinned Python cases passed per build, covering Msgq messaging, pollers, fake events and CPU VisionIPC. In a separate-process check on each pin, the consumer verified the buffer dimensions, pixel pattern, frame ID and both timestamps. The guest used private `/dev/shm` and `/tmp`. A fresh repeat produced the same report SHA-256 `e322af66b4ac7f1f53c4edf3d7ac0cadb6654a1a9f45023d688d8aff89965f67`. This exercised the generic Linux CPU allocator. ION and Qualcomm camera and inference startup remain open. Etowah has its own tinygrad pin and big-model assets, so its Qualcomm startup needs an independent check. [AArch64 Python IPC QA](arm-python-ipc-qa.json)

### AArch64 native Params bench

The Params runner regenerates the C++ schemas from each exact checkout and its pinned opendbc submodule. It builds `libparams_c.so` from that checkout's native sources and verifies the three AArch64 Cap'n Proto, json11 and ZeroMQ wheels against the exact `uv.lock` checksums shared by the pins. The AArch64 CPython guest loads the checkout's actual ctypes wrapper and the newly built library. A scratch fixture and Python logging adapter allow the upstream tests to run without starting the manager. The C++ logging and native filesystem implementation remain active inside the isolated namespace.

```bash
unshare --net -- python -B tools/ody/offline_switch/arm_params_bench.py /path/to/three-worktree-parent /path/to/extracted-toolchain-root /path/to/aarch64/python /path/to/locked-arm-wheels
```

All 13 unchanged upstream Params cases passed per pin. One guest process applied each checkout's profile and saved a synthetic timer. A fresh guest reopened the build's isolated store, checked the saved timer and applied-version marker, and cleared the intended transient key. A repeat produced the same report SHA-256 `871f421b017883b4977f5e2a05bbf6cd22c013ee68ac02f2e879152a68c9b2aa`. This exercised the native settings stack under AArch64 Ubuntu userland. Exact AGNOS 19.9 loader closure and the device's app-to-settings-root handoff are still required. [AArch64 native Params QA and checksums](arm-params-qa.json)

## Remaining work before a parked rehearsal

1. Produce full ARM application bundles from the verified source trees. Hash native dependencies and models against an independently recorded build manifest. Include a known-good Kennesaw fallback.
2. Verify the intended device's Panda firmware against the exact signed artifacts and measure storage including logs, maps and rollback headroom. Verify per-build settings and failed boot recovery with real launch artifacts.
3. Verify actual startup and rollback in the approved parked environment and record a second clean boot back on Kennesaw. The Christmas software hold and separately named device approval apply. The existing RP-71 map approval has its own scope.

The LEGIONLAPTOP artifact check stopped on SSH host-key verification. This leaves its exact native artifacts unverified. See the [parked rehearsal gates](rehearsal.md), the [read-only survey tool and archived evidence](rehearsal.md#survey-tool-and-recorded-evidence), and the [source assessment](https://github.com/prehkopf/openpilot/blob/7ac1d7878f80a82801ea8eb256b5777f1dbcf09c/docs/rehkopfpilot/release-process.md#parked-offline-build-switching).
