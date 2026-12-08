import subprocess
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
wt = subprocess.run(["wsl.exe", "-e", "wslpath", "-a", str(root)], capture_output=True, text=True, check=True).stdout.strip()

EXPECTED = set("0_home 1_driving 2_software 3_screen___alerts 4_privacy 5_system 2_software_1_updates___branch 2_software_2_models "
               "2_software_3_sunnylink 5_system_1_device 5_system_2_network 5_system_3_developer 5_system_4_firehose "
               "fork_select fork_branch".split())


def run(out, extra_env=""):
  script = f"'{wt}/tools/ody/checks/settings_render.py'"
  cmd = f"rm -rf {out} && cd ~/odynext && source .venv/bin/activate && {extra_env} PYTHONPATH=$HOME/odynext python {script} {out}"
  r = subprocess.run(["wsl.exe", "-e", "bash", "-lc", cmd], capture_output=True, encoding="utf-8", errors="replace", timeout=900)
  print(r.stdout)
  print(r.stderr)
  return r


ok = "/tmp/t_rp_17_ok"
r = run(ok)
if r.returncode != 0:
  sys.exit(f"FAIL: positive run exited {r.returncode}")
found = subprocess.run(["wsl.exe", "-e", "find", ok, "-name", "*.png", "-size", "+0"], capture_output=True, encoding="utf-8", errors="replace").stdout
stems = {Path(line.strip()).stem for line in found.splitlines() if line.strip()}
missing = EXPECTED - stems
if missing:
  sys.exit(f"FAIL: missing PNGs: {sorted(missing)}")
if not any(line.startswith("fork_branch:") and "ody-next" in line for line in r.stdout.splitlines()):
  sys.exit("FAIL: no 'fork_branch:' line containing ody-next")

r = run("/tmp/t_rp_17_crash", "SETTINGS_RENDER_SELFTEST_CRASH=2_software_2_models")
if r.returncode == 0 or "selftest crash in 2_software_2_models" not in r.stdout + r.stderr:
  sys.exit("FAIL: self-test crash did not fail the run")

lint = ("cd ~/odynext && source .venv/bin/activate && ruff check --config pyproject.toml "
        f"'{wt}/tools/ody/checks/settings_render.py' '{wt}/scripts/check_T_RP_17.py'")
r = subprocess.run(["wsl.exe", "-e", "bash", "-lc", lint], capture_output=True, encoding="utf-8", errors="replace")
print(r.stdout, r.stderr)
if r.returncode != 0:
  sys.exit("FAIL: ruff")
print("OK")
