"""Read-only system snapshot for a separately approved parked Kennesaw survey."""

import argparse
import json
import os
import re
import stat
import subprocess
from pathlib import Path


KENNESAW = b"a8522a1463ddb8236a3ca867e056b7043fd79e31"
EXPECTED_BRANCH = b"ody-dev"
ORIGIN = b"https://github.com/prehkopf/openpilot.git"
UNREGISTERED = b"UnregisteredDevice"
APP = Path("data/openpilot")
PARAMS = Path("data/params/d")
PERSIST = Path("persist/comma")
STAGING = Path("data/safe_staging")
ENV = {"LC_ALL": "C", "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null",
       "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
PROCESS_ROLES = {
  b"launch_openpilot.sh": "launcher", b"launch_chffrplus.sh": "launcher",
  b"manager.py": "manager", b"openpilot.system.manager.manager": "manager",
  b"updated": "updater", b"updated.py": "updater", b"openpilot.system.updated.updated": "updater",
  b"manage_athenad": "athena_manager", b"manage_athenad.py": "athena_manager", b"openpilot.system.athena.manage_athenad": "athena_manager",
  b"athenad": "athena", b"openpilot.system.athena.athenad": "athena",
  b"manage_sunnylinkd": "sunnylink_manager", b"manage_sunnylinkd.py": "sunnylink_manager",
  b"openpilot.sunnypilot.sunnylink.athena.manage_sunnylinkd": "sunnylink_manager",
  b"sunnylinkd": "sunnylink", b"openpilot.sunnypilot.sunnylink.athena.sunnylinkd": "sunnylink",
  b"pandad": "panda_service", b"pandad.py": "panda_service", b"openpilot.system.pandad.pandad": "panda_service",
}


def _read(path: Path, limit: int = 4096) -> bytes | None:
  try:
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
  except FileNotFoundError:
    return None
  with os.fdopen(handle, "rb") as stream:
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
      raise ValueError("unexpected file type or size")
    data = stream.read(limit + 1)
    if len(data) > limit:
      raise ValueError("oversize input")
    return data


def _checked_read(path: Path) -> tuple[bytes | None, bool]:
  try:
    return _read(path), True
  except (OSError, ValueError):
    return None, False


def _state(value: bytes | None, readable: bool, expected: bytes) -> str:
  if not readable:
    return "unavailable"
  if value is None:
    return "absent"
  return "match" if value == expected else "conflict"


def _saved_remote(path: Path) -> str:
  value, readable = _checked_read(path)
  return _state(value or None, readable, ORIGIN)


def _kind(path: Path) -> str:
  try:
    info = path.lstat()
  except FileNotFoundError:
    return "absent"
  except OSError:
    return "unavailable"
  if stat.S_ISREG(info.st_mode):
    return "nonempty_file" if info.st_size else "empty_file"
  return "directory" if stat.S_ISDIR(info.st_mode) else "other"


def _registration(params: Path, persist: Path) -> dict:
  cached, cached_readable = _checked_read(params / "DongleId")
  factory, factory_readable = _checked_read(persist / "dongle_id")
  if factory is not None:
    factory = factory.strip()
  if not cached_readable or not factory_readable:
    identity = "unavailable"
  elif cached == UNREGISTERED or cached is None and factory == UNREGISTERED:
    identity = "unregistered"
  elif cached is not None and factory is not None:
    identity = "match" if cached and cached == factory else "conflict"
  elif cached or factory:
    identity = "cached_only" if cached else "persisted_only"
  else:
    identity = "absent"

  # Inspect file metadata only. Never open credential files or report their paths.
  pairs = [(_kind(persist / stem), _kind(persist / f"{stem}.pub")) for stem in ("id_rsa", "id_ecdsa")]
  if ("nonempty_file", "nonempty_file") in pairs:
    material = "nonempty_pair_present"
  elif all(pair == ("absent", "absent") for pair in pairs):
    material = "absent"
  else:
    material = "incomplete_or_unverifiable"
  return {"cached_and_persisted_identity": identity, "registration_material_metadata": material}


def _command(*argv: str, cwd: Path | None = None) -> bytes | None:
  try:
    result = subprocess.run(argv, cwd=cwd, env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False, timeout=5)
  except (OSError, subprocess.TimeoutExpired):
    return None
  return result.stdout if result.returncode == 0 and len(result.stdout) <= 4096 else None


def _git_identity(app: Path) -> dict:
  def git(*args: str) -> bytes | None:
    return _command("git", "-c", "core.fsmonitor=false", *args, cwd=app)

  values = (
    ("kennesaw_commit", git("rev-parse", "HEAD"), KENNESAW + b"\n"),
    ("kennesaw_branch", git("symbolic-ref", "--quiet", "--short", "HEAD"), EXPECTED_BRANCH + b"\n"),
    ("configured_fork_origin", git("config", "--local", "--null", "--get-all", "remote.origin.url"), ORIGIN + b"\0"),
    ("effective_fork_origin_with_repo_config", git("remote", "get-url", "--all", "origin"), ORIGIN + b"\n"),
  )
  return {name: _state(value, value is not None, expected) for name, value, expected in values}


def _mount_state(table: Path) -> str:
  try:
    data = _read(table, limit=512 * 1024)
    if not data:
      return "unavailable"
    paths = []
    for row in data.splitlines():
      fields, separator, _ = row.partition(b" - ")
      columns = fields.split()
      if not separator or len(columns) < 6 or not columns[4].startswith(b"/"):
        return "unavailable"
      path = re.sub(rb"\\(011|012|040|134)", lambda match: bytes([int(match[1], 8)]), columns[4])
      paths.append(Path(os.fsdecode(path)))
    return "present" if any(path.is_relative_to(Path("/") / STAGING) for path in paths) else "absent_in_this_namespace"
  except (OSError, ValueError):
    return "unavailable"


def _directory_identity(path: Path) -> tuple[int, int] | None:
  try:
    info = path.stat()
  except OSError:
    return None
  return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None


def _comparison(expected: tuple[int, int] | None, current: tuple[int, int] | None) -> str:
  if expected is None or current is None:
    return "unavailable"
  return "match" if current == expected else "different"


def _proc_stat(path: Path) -> tuple[int, int, int, int] | None:
  raw = _read(path)
  if raw is None:
    return None
  fields = raw.rpartition(b") ")[2].split()
  if len(fields) < 20:
    raise ValueError("incomplete process stat")
  return int(fields[1]), int(fields[2]), int(fields[3]), int(fields[19])


INTERPRETER = rb"bash|sh|python(?:3(?:\.\d+)?)?"


def _role(path: Path) -> str | None:
  comm = (_read(path / "comm") or b"").strip()
  if comm in PROCESS_ROLES:
    return PROCESS_ROLES[comm]
  if not re.fullmatch(INTERPRETER, comm) and not comm.startswith((b"launch_", b"manage_sunnylin")):
    return None
  # Read a bounded argv prefix for interpreter processes. Discard trailing partial arguments.
  with os.fdopen(os.open(path / "cmdline", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0) as stream:
    words = stream.read(512).rpartition(b"\0")[0].split(b"\0")
  launch = words[0].rsplit(b"/", 1)[-1]
  if re.fullmatch(INTERPRETER, launch):
    launch = next((word.rsplit(b"/", 1)[-1] for word in words[1:5] if not word.startswith(b"-")), b"")
  return PROCESS_ROLES.get(launch)


def _namespace(path: Path) -> str | None:
  try:
    label = (path / "ns/mnt").readlink().as_posix()
  except OSError:
    return None
  return label if re.fullmatch(r"mnt:\[\d+\]", label) else None


def _processes(proc: Path, system_root: Path) -> dict:
  app = _directory_identity(system_root / APP)
  params = _directory_identity(system_root / PARAMS.parent)
  found = []
  skipped = 0
  for path in sorted((path for path in proc.iterdir() if path.name.isdecimal()), key=lambda path: int(path.name)):
    try:
      before = _proc_stat(path / "stat")
      if before is None:
        skipped += 1
        continue
      role = _role(path)
      if role is None:
        continue
      parent, group, session, _ = before
      namespace = _namespace(path)
      row = {"role": role, "pid": int(path.name), "parent": parent, "group": group, "session": session,
             "mount_namespace": namespace,
             "default_app_directory": _comparison(app, _directory_identity(path / "root" / APP)),
             "default_params_root": _comparison(params, _directory_identity(path / "root" / PARAMS.parent)),
             "default_staging_mount": _mount_state(path / "mountinfo")}
      if _proc_stat(path / "stat") != before:
        skipped += 1
        continue
      found.append(row)
    except (OSError, ValueError):
      skipped += 1
  return {"identified_services": found, "unreadable_or_changed_processes": skipped}


def snapshot(root: Path, proc: Path) -> dict:
  data = root / "data"
  params = root / PARAMS
  version, valid_version = _checked_read(root / "VERSION")
  version = version.strip() if version is not None else None
  capacity = os.statvfs(data)
  staging = root / STAGING
  slot = _command("abctl", "--boot_slot") if root == Path("/") else None
  params_directory = _directory_identity(params)
  disabled, readable_disabled = _checked_read(params / "DisableUpdates")
  registration = _registration(params, root / PERSIST)
  branch = _state(*_checked_read(params / "UpdaterTargetBranch"), EXPECTED_BRANCH)
  remote = _saved_remote(params / "UpdaterTargetRemote")
  stable_params = params_directory is not None and params_directory == _directory_identity(params)
  return {
    "scope": "read-only local system snapshot with observed process labels",
    "platform": {"agnos_19_9": _state(version, valid_version, b"19.9"),
                 "agnos_version": version.decode() if version is not None and re.fullmatch(rb"\d+\.\d+(?:\.\d+)?", version) else None,
                 "boot_slot": slot.strip().decode() if slot is not None and slot.strip() in (b"_a", b"_b") else None},
    "application": _git_identity(root / APP),
    "data_storage": {"available_bytes": capacity.f_bavail * (capacity.f_frsize or capacity.f_bsize),
                     "available_inodes": capacity.f_favail},
    "params_directory_preserved_during_reads": stable_params,
    "registration": registration if stable_params else {**registration, "cached_and_persisted_identity": "unavailable"},
    "updater": {
      "saved_branch": branch if stable_params else "unavailable",
      "saved_remote": remote if stable_params else "unavailable",
      "updates_disabled": {None: "absent", b"0": "false", b"1": "true"}.get(disabled, "unrecognized")
      if stable_params and readable_disabled else "unavailable",
      "overlay_canary": _kind(root / APP / ".overlay_init"),
      "finalized_marker": _kind(staging / "finalized/.overlay_consistent"), "old_app": _kind(staging / "old_openpilot"),
      "observer_staging_mount": _mount_state(proc / "self/mountinfo"),
    },
    "processes": _processes(proc, root),
  }


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__)
  parser.add_argument("--device-snapshot", action="store_true", required=True, help="collect the approved local AGNOS snapshot")
  parser.parse_args()
  if not Path("/AGNOS").is_file():
    parser.exit(1, "An approved AGNOS device is required for the live snapshot.\n")
  try:
    print(json.dumps(snapshot(Path("/"), Path("/proc")), indent=2, sort_keys=True))
  except (OSError, ValueError) as exc:
    parser.exit(1, f"Could not finish the local snapshot ({type(exc).__name__}).\n")


if __name__ == "__main__":
  main()
