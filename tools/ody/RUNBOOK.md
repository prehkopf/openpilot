# Odyssey fork: branches, pushes and CI (runbook)

For Patrick and for Claude chats. What each layer of testing proves is in [README.md](README.md); this file says
which branch gets what, how a change gets onto `ody-next`, and the traps. Written 2026-12-09 from the remote's
branches, `prepush.sh` and the local CI job files. If this file and the remote disagree, the remote wins.

Outside this repo (rehkopfops, Patrick's ops repo):

- Safety rules for this fork: `work/rehkopfpilot.md`. They come first.
- Project facts: `work/state/projects.toml`, entry `[rp]`. Live state: `opsctl.cmd state`.
- Local CI jobs for this fork and opendbc: `tools/localci/jobs/openpilot.toml`, `opendbc.toml`, and
  `tools/localci/ody-ci.md` (how the jobs work, how to run them, what is red).
- Why the CI jobs were red for weeks: `work/reviews/2026-12-09-ci-reds-fix-plan.md`.

## Branches

State on 2026-12-09 (`git log -1 origin/<branch>`, `git ls-tree origin/<branch> opendbc_repo`):

| Branch | What it is | Head | opendbc pin |
|---|---|---|---|
| `ody-next` | Daily driver and origin HEAD. Dispatcher tickets (`t/T-RP-*`) and chat fixes merge here | moves daily | moves with it |
| `ody-test` | Test-drive branch for the next release. Has not moved since **Ideal 2026.10.30** | `d25ed6c59` | `0005f6b5c` |
| `ody-qa` | **Jasper** release candidate (RP-4), last commit 2026-11-16 | `c8e2abd09` | `561e93788` (on opendbc `t/RP-4-jasper`) |
| `ody-dev` | **Kennesaw** release candidate (RP-5), Jasper plus 7 commits, last commit 2026-11-16 | `466a5032c` | `46fce3bb3` (on opendbc `t/RP-5-kennesaw`) |
| `ody-sg`, `ody-sg-old`, `ody-tw`, `odyssey-*`, `backup-*` | Old experiments and backups, untouched since early 2026 | | |
| `sp-honda-*`, `0111-*` and the rest | Unchanged mirrors of MVL's branches, so the on-device branch switcher can reach them | | |
| `t/<card>` | Work branches. Pushed for review only; never installed | | |

How they relate (merge bases checked 2026-12-09):

- `ody-next`, `ody-test`, `ody-qa` and `ody-dev` all split from **Etowah** (`9e23fd69b`, 2026-10-18). None of them
  contains another. `ody-next` has 61 commits the others lack (the dispatcher work since 12-01); `ody-test` has 53,
  `ody-qa` 63, `ody-dev` 66.
- `ody-dev` and `ody-qa` share Jasper (`0b7d800c9`, 2026-11-16). `ody-dev` adds Kennesaw on top.
- So there is no automatic flow between them today. A release reaches `ody-next` only by a deliberate promotion
  (the way Etowah was: `dbb1aa8dd` "Promote Etowah to ody-next"). Promoting Jasper or Kennesaw now means merging
  61 commits of `ody-next` work with them first.
- opendbc (`prehkopf/opendbc`) has `ody-next` and `ody-test`, but **no** `ody-dev` or `ody-qa`. Each openpilot
  branch pins an opendbc commit through the `opendbc_repo` submodule; the Jasper and Kennesaw pins live on opendbc's
  `t/RP-4-jasper` and `t/RP-5-kennesaw` branches.
- The root [README.md](../../README.md) still says `ody-test` is "the same as `ody-next`" (Etowah). That is no
  longer true; see the table.

Who may push where (`work/rehkopfpilot.md`):

- `t/*` branches: any chat, after the work's own tests.
- `ody-next` and `ody-test`: Patrick's go, after a green prepush on the exact commit being pushed (below). The
  dispatcher does not auto-merge this repo. Ready-to-merge requests are merged at the keyboard by a chat after the
  full Linux prepush.
- Promotions, codenames, MVL mirroring: Patrick's go.

## How a change gets onto ody-next

1. Work on `t/<card>` from fresh `origin/ody-next`, in a temp worktree (never in `D:\dev\openpilot`'s working
   tree, never in `/root/odynext`, which is Patrick's clone).
2. Make the candidate: `ody-next` plus the branch, merged. **Test that exact merge commit**, not the branch tip and
   not a merge you redo later. Write down its hash.
3. Run the prepush on it in Linux (WSL Ubuntu-24.04), the way the local CI job does: `prepush.sh` plus opendbc's
   whole suite at the pinned commit plus the A/B replay. On Windows only the tools/ody unit tests and ruff run.
4. Green: fast-forward `ody-next` to that hash (`git push origin <hash>:ody-next`) with Patrick's go, then move the
   card. Red: leave the request pending, put the failing step and log path on the card.

Baseline numbers for a green run on `ody-next` (2026-12-09, after RP-56, RP-63, RP-64): `PRE-PUSH: OK`,
pytest 1287 passed, honda_car 96, honda_safety 1159, opendbc suite OK, **294** A/B change lines. More or fewer
A/B lines means a behavior change that needs a reason.

## prepush.sh

`tools/ody/prepush.sh [--full] [--target ody-next|ody-test] [--rlogs DIR]`. The step list and why each step exists
are in [README.md, section 0](README.md#0-pre-push-checklist). Short version, in order:

| Step | What |
|---|---|
| `build` | `scons` (params keys are compiled in; a stale build gives false UnknownKeyName failures) |
| `models` | driving model and driver monitoring loaded and run on PC |
| `imports`, `params`, `services` | static scans for names an upstream merge removed |
| `lint` | `ruff check` over selfdrive, sunnypilot, system, common and `tools/ody` |
| `pytest`, `locationd_gps` | openpilot + sunnypilot unit and UI tests; the GPS test alone, retried |
| `settings_ui`, `pills_ui`, `label_fit` | settings pages and status pills rendered offscreen, label widths |
| `honda_car`, `honda_car_parallel`, `honda_safety` | opendbc's Honda car tests (serial and split) and panda safety |
| `ody_tests` | tests for `tools/ody` itself (`tools/ody/tests`) |
| `replay` | card, controlsd, plannerd on the newest own Odyssey segment with openpilot long |
| pins, `release_audit`, release bump | informational pin check; audit against `origin/<target>`; BUILD_NAME and date warnings |
| `--full`: `opendbc_suite`, `replay_ab` | opendbc's `test.sh` at `git rev-parse HEAD:opendbc_repo`; A/B replay against sunnypilot |

Notes:

- `--target` defaults to the upstream of the checked-out branch. In a detached worktree there is none, so pass it,
  or `release_audit` and the release-bump warnings are skipped.
- `pytest` is not in `uv.lock` (upstream removed it). After `uv sync --frozen` the venv has no pytest and five steps
  fail in 0 s with `No module named pytest`. Install it after every sync:
  `uv pip install pytest==9.2.0 pytest-xdist==3.8.0 pytest-timeout==2.4.0` (the versions the CI job uses).
- Run time: the README says ~90 s, the script header ~4 min; warm runs of the CI job take ~25 min including the
  opendbc suite and the A/B replay. A cold worktree adds 30-60 min (submodules, LFS, full scons build).
- Release-bump and "BUILD_NAME unchanged" warnings are normal for ticket merges; they matter for releases.

## Local CI for this repo

GitHub Actions is off. The jobs run on PATGAMING from rehkopfops `tools/localci/jobs/openpilot.toml`, weekly
(Sunday 03:00), in WSL as root:

| Job | Branch | Warm worktree in WSL |
|---|---|---|
| `prepush-ody-next` | `ody-next` (added 2026-12-09, RP-56) | `/root/localci/openpilot-ody-next` |
| `prepush-ody-qa` | `ody-qa` | `/root/localci/openpilot-ody-qa` |
| `prepush-ody-dev` | `ody-dev` | `/root/localci/openpilot-ody-dev` |

Each run: fetch in `/root/odynext` (fetch only; that clone stays on Patrick's branch), check the worktree out at
`origin/<branch>`, submodules, LFS, `uv sync`, pytest install, `prepush.sh --target <branch>`, a count of passed
tests per pytest step (zero means the job is broken), opendbc's `test.sh` at the pinned commit in
`/root/localci/opendbc-<branch>`, then `replay_ab.sh` up to 3 times while the watchdog kills stalled downloads.
Logs: `/root/localci/logs/<branch>-<yyyymmdd-hhmm>/` (`prepush.log`, `steps/`, `opendbc.log`, `replay_ab.log`).

How to run them, what is red and since when: rehkopfops `tools/localci/ody-ci.md`.

## Bumping the opendbc pin

1. Make the opendbc change on a `t/<card>` branch from opendbc `origin/ody-next`.
2. In WSL, in an opendbc clone of its own (not `/root/odynext/opendbc_repo`): `source ./setup.sh`, write the shim
   path (`tools/ody/opendbc_shim`) into the venv's `op_shim.pth`, then `./test.sh` (lint, MISRA, ~10,300 tests) and
   `./opendbc/safety/tests/test.sh` (safety build, tests and the 100% line coverage gate). Both must pass.
3. Push opendbc `ody-next` (Patrick's go). The pin must be a commit on the opendbc branch the openpilot branch
   follows, or the device's submodule fetch and the CI clones cannot find it.
4. In an openpilot temp worktree from `origin/ody-next`:
   `git -C opendbc_repo fetch origin ody-next`, `git -C opendbc_repo checkout --detach <sha>`, `git add opendbc_repo`,
   commit as `RP-xx: bump opendbc pin to <sha9> (<what changed>)` and name the opendbc range in the body
   (`git -C opendbc_repo log --oneline <old>..<new>`). Example: `5731f5ea6` (RP-63).
5. Prepush on that exact commit. The opendbc suite there runs at the new pin, and `release_audit` checks every
   commit in the pin range for a real author (no `root`, no empty email).
6. Fast-forward `ody-next` to it (Patrick's go).

A change to Odyssey safety limits also needs the mutation check in README section 1 (loosen a limit, see the
safety tests fail, put it back).

## Traps (learned 2026-12-09)

- **FETCH_HEAD is per worktree.** `git fetch` in `/root/odynext` writes FETCH_HEAD in odynext's own git dir; a
  linked worktree such as `/root/localci/openpilot-ody-next` keeps its own, older FETCH_HEAD. `checkout FETCH_HEAD`
  there silently tests the wrong commit. Fetch into a named ref (`git fetch origin t/X` updates `origin/t/X`), check
  out a hash, and print `git rev-parse HEAD` in the log. Push the hash you tested.
- **Test the merged commit, not the branch.** A `t/` branch that is green alone can be red after the merge (RP-64:
  an unused `noqa` from T-RP-28 only showed on `ody-next`). Make the merge, test it, push that same hash.
- **The CI jobs end with `wsl --terminate Ubuntu-24.04`.** That kills every process in the distro, including a
  prepush or opendbc suite another session is running by hand. Before a long WSL run, check nothing in
  `/root/localci/logs` is being written and no local CI run is going (rehkopfops `ops localci status`); never run
  two prepushes at once (they share `~/spbase`, `~/.comma` params and `/dev/shm` queues). Jobs never use
  `wsl --shutdown` (Docker Desktop's distro holds other services).
- **Windows paths in tests.** Dispatcher workers write and test on Windows; prepush runs on Linux. `pathlib.Path`
  on Linux does not split `\`, so `Path("a\\00000008--x--10\\rlog.zst").parent.name` is empty there. RP-31's
  `seg_number` test passed on Windows and fails on Linux (held 2026-12-09, logs
  `/root/localci/logs/ody-next-rp31-36-20261209-2221/steps`). Use `PureWindowsPath` or replace `\` with `/` when a
  function must accept both, and expect ruff rules (ISC002, RUF100, B905) the worker's Windows run did not apply.
- **`uv sync` removes pytest** (see prepush notes). A step that fails in 0 s with `No module named pytest` is the
  venv, not the code.
- **PowerShell adds CRLF** after a here-string piped to `wsl.exe ... bash -s`. The last line then ends in `\r`
  (`./test.sh\r: No such file or directory`, `exit: 1\r: numeric argument required`). Job scripts end with a
  commented line for that reason; keep the comment last.
- **`/root/odynext` is Patrick's clone** (on `t/RP-5-kennesaw` with local commits). Jobs and chats only fetch there.
