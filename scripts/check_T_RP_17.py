"""Exercise the expanded settings renderer from a built Linux checkout."""
import os
import subprocess
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "tools/ody/checks/settings_render.py"
EXPECTED = set("""0_home 1_driving 2_software 3_screen___alerts 4_privacy 5_system 2_software_1_updates___branch 2_software_2_models
2_software_3_sunnylink 5_system_1_device 5_system_2_network 5_system_3_developer 5_system_4_firehose fork_select fork_branch""".split())


def run(out, crash_page=None):
  env = os.environ.copy()
  env["PYTHONPATH"] = str(ROOT)
  env.pop("SETTINGS_RENDER_SELFTEST_CRASH", None)
  if crash_page is not None:
    env["SETTINGS_RENDER_SELFTEST_CRASH"] = crash_page
  result = subprocess.run([sys.executable, str(RENDERER), str(out)], cwd=ROOT, env=env,
                          capture_output=True, encoding="utf-8", errors="replace", timeout=900)
  print(result.stdout)
  print(result.stderr, file=sys.stderr)
  return result


def main():
  with TemporaryDirectory(prefix="rp17-settings-") as scratch:
    ok = Path(scratch) / "ok"
    result = run(ok)
    if result.returncode != 0:
      sys.exit(f"FAIL: positive run exited {result.returncode}")
    missing = EXPECTED - {png.stem for png in ok.glob("*.png") if png.stat().st_size > 0}
    if missing:
      sys.exit(f"FAIL: missing PNGs: {sorted(missing)}")
    if not any(line.startswith("fork_branch:") and "ody-next" in line for line in result.stdout.splitlines()):
      sys.exit("FAIL: no 'fork_branch:' line containing ody-next")

    crash_page = "2_software_2_models"
    result = run(Path(scratch) / "crash", crash_page)
    if result.returncode == 0 or f"selftest crash in {crash_page}" not in result.stderr:
      sys.exit("FAIL: self-test crash did not fail the run")

  subprocess.run(["ruff", "check", "--no-cache", str(RENDERER), __file__], cwd=ROOT, check=True)
  print("OK")


if __name__ == "__main__":
  main()
