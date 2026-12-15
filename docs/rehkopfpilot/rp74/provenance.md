# RP-74 baseline provenance

December 15, 2026. The pinned Git objects were inspected on PATGAMING. PC builds and replay results on LEGIONLAPTOP remain pending.

| Input | Git commit | Check |
| --- | --- | --- |
| RehkopfPilot source | `a8522a1463ddb8236a3ca867e056b7043fd79e31` | `origin/ody-dev` at inspection time also matches the December 15 rlog in RP-74 |
| Stock source | `8773a6b3f7a92479638e2e97829a10d067f61e27` | Version `1.0`, AGNOS target `20.8` |
| comma four staging package | `4cbaf87aa42dba546c8b9cc019bf1a6a6733d2e7` | Its `git_src_commit` exactly equals the stock source hash |
| comma four stable package | `f7db927c728bab57bb1263e05465766a8f28fc9d` | Version `0.11.2`, AGNOS target `19.9` |

The fork also targets AGNOS 19.9. PC builds use the pinned source trees. The staging package supplies provenance and contains device build outputs.

## Build inputs

The submodule commit IDs are root Git tree entries. The build script also verifies the recursive submodule checkouts.

| Path | Fork | Stock |
| --- | --- | --- |
| `msgq_repo` | `e7396e76dadbb49e374d4b664ff6bbb43a39bcb0` | `42554d0a6f1cb2e87238c994760078be36cfdb27` |
| `opendbc_repo` | `46fce3bb38e166dd6e2ff04877e0da089670350b` | `66b4002800e30b0ca28f91f73e7dd872da147c76` |
| `openpilot/sunnypilot/neural_network_data` | `03cac2d30e111e0689c0429cb8c1fe6cb5a905af` | Fork only |
| `panda` | `9b969b15bf3e822567eb266cfae679353e167088` | `2ac5253ddb7f7533b7f082796cb7016ef71fdd1e` |
| `rednose_repo` | `28d4a7f69e80e1c3e0d24ca0733d7daeaeade3d0` | `b0113ffe5e0cd161275c9216351c75ded5230cdc` |
| `teleoprtc_repo` | `1aa8fc433bef1519a95c0700c96258c3be6dfb34` | `f19ceb4553d1d9ccd46cc86f47483564814423ec` |
| `tinygrad_repo` | `92b742f711c7d216fd3ed7a46a30a959e3c43bd4` | `9ae5c0bd3d41b172e156ad3298b7be17d9321afe` |

Both model build recipes compile the following ONNX assets under `openpilot/selfdrive/modeld/models`. The hashes are the SHA-256 values in the Git LFS pointers. The preflight checks the working file contents against those pointers.

| Input | Fork SHA-256 | Stock SHA-256 |
| --- | --- | --- |
| `driving_supercombo.onnx` | `65a08adc31d5c456219687d99b7bf5e44d61dae2d49ea67850e76105c7248cce` | `962396e7909556af6a9c7bfb7ad6db01a8d2c8da0760379eb71efda004cb3548` |
| `dmonitoring_model.onnx` | `dee5a294e8afaacc9295ac5d100e00733ecac278e79264b96331e40a3ede1b04` | `107163fb8f7846310db4e4b1a2354dd9cd19ef707647463225c8049c3b5c2af0` |

## Stock source and staging package

The comparison uses path, mode, object type, and object ID from `git ls-tree -r`. It counts gitlinks as entries and treats generated vendored files as distinct paths.

| Status | Count | Classification |
| --- | ---: | --- |
| Same entry | 954 | Exact Git objects, including the existing release and launch files |
| Same path, different object | 240 | LFS materializations. Package bytes matched the source pointer's SHA-256 and size in all 240 cases |
| Package only | 2,173 | 2,109 vendored files under the six gitlink paths, 60 generated app files (including six model PKLs), and four root files (`compile_commands.json`, `git_src_commit`, `git_src_commit_date`, `prebuilt`) |
| Source only | 34 | Six gitlinks, ten tools, nine GitHub files, four root configuration files, and five model inputs or assets |

This records the tree comparison. It leaves build reproducibility and the equivalence of generated device executables unverified. To inspect the package marker and replay the raw comparisons, run these from a clone with both revisions.

```bash
git show 4cbaf87aa:git_src_commit
git diff --no-renames --name-status 8773a6b3f 4cbaf87aa
git ls-tree -r 8773a6b3f
git ls-tree -r 4cbaf87aa
```

## Run the PC baseline builds

Use two dedicated source checkouts on LEGIONLAPTOP with their pinned recursive submodules, hydrated ONNX inputs, and separate preinstalled `.venv` environments. The script accepts a new log directory outside both trees. Its preflight checks both checkouts before either build. SCons builds each tree, the script hashes the six compiled model files in each, and the fork's `model_e2e.py` exercises the driving and monitoring models. Each build has its own log and both logs are kept if one fails.

From the integration checkout, set the three paths to the prepared locations. Run the preflight first. Run the build in its own window using a different new log directory.

```bash
bash tools/ody/rp74/build_baselines.sh --check "$fork_checkout" "$stock_checkout" "$check_log_dir"
bash tools/ody/rp74/build_baselines.sh "$fork_checkout" "$stock_checkout" "$build_log_dir"
```
