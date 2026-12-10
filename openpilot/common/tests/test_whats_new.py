"""RehkopfPilot what's-new card: RELEASE_NOTES.md section for the installed codename, shown once after an update."""
import os
import re

import pytest

from openpilot.common.basedir import BASEDIR
from openpilot.common.build_name import get_build_name
from openpilot.common.whats_new import ALERT_KEY, RELEASE_NOTES_PATH, SEEN_KEY, release_notes, show_whats_new, whats_new_text

NOTES = """# notes
## Buckhead
- one
- two

## Atlanta
- old
"""


def test_section_parsing(tmp_path):
  p = tmp_path / "RELEASE_NOTES.md"
  p.write_text(NOTES)
  assert release_notes("Buckhead", str(p)) == ["one", "two"]
  assert release_notes("Atlanta", str(p)) == ["old"]
  assert release_notes("Nowhere", str(p)) == []
  assert whats_new_text("Buckhead", str(p)) == "Buckhead is installed. • one\n• two"
  assert whats_new_text("Nowhere", str(p)) == "Nowhere is installed."


def test_shown_once_per_codename(tmp_path):
  try:
    from openpilot.common.params import Params
    from openpilot.common.prefix import OpenpilotPrefix
  except (ImportError, OSError):
    pytest.skip("Params dependencies (zmq / libparams_c) not available on this machine")
  p = tmp_path / "RELEASE_NOTES.md"
  p.write_text(NOTES)
  calls = []
  with OpenpilotPrefix():
    params = Params()
    assert show_whats_new(params, lambda *a: calls.append(a), name="Buckhead", path=str(p))
    assert calls == [(ALERT_KEY, True, "Buckhead is installed. • one\n• two")]
    assert params.get(SEEN_KEY) == "Buckhead"
    assert not show_whats_new(params, lambda *a: calls.append(a), name="Buckhead", path=str(p))  # reboot: not again
    assert show_whats_new(params, lambda *a: calls.append(a), name="Chattahoochee", path=str(p))  # next release
    assert len(calls) == 2


def test_current_build_has_notes():
  # every release must ship notes for its own codename
  name = get_build_name()
  assert name and release_notes(name, RELEASE_NOTES_PATH), f"RELEASE_NOTES.md has no '## {name}' section"
  assert all(len(n) <= 30 for n in release_notes(name, RELEASE_NOTES_PATH)), "keep notes short so they fit the card"


def _read(*parts):
  with open(os.path.join(BASEDIR, *parts), encoding="utf-8") as f:
    return f.read()


def _sunnypilot_version():
  m = re.search(r'#define SUNNYPILOT_VERSION "([^"]+)"', _read("openpilot", "sunnypilot", "common", "version.h"))
  assert m is not None, "version.h has no '#define SUNNYPILOT_VERSION \"...\"' line"
  return m.group(1)


def _notes_sections():
  return re.findall(r"^## (.+?)\s*$", _read("RELEASE_NOTES.md"), re.M)


def _readme_newest_release():
  lines = _read("README.md").splitlines()
  assert "## Releases" in lines, "README.md has no '## Releases' section"
  for line in lines[lines.index("## Releases") + 1:]:
    if line.startswith("### "):
      return line[4:]
    if line.startswith("## "):
      return None
  return None


def test_readme_newest_release_matches_build():
  name = get_build_name()
  version = _sunnypilot_version()
  heading = _readme_newest_release()
  assert name, "BUILD_NAME is empty"
  assert heading is not None, "README '## Releases' has no '### ' heading before the next '## ' section"
  assert heading == name or heading.startswith(name + " "), \
    f"README '## Releases' newest heading {heading!r} should start with {name!r}"
  assert f"({version})" in heading, \
    f"README '## Releases' newest heading {heading!r} should contain '({version})' from version.h"


def test_newest_notes_section_is_current_build():
  sections = _notes_sections()
  assert sections, "RELEASE_NOTES.md has no '## ' sections"
  assert sections[0] == get_build_name(), \
    f"RELEASE_NOTES.md newest section {sections[0]!r} should be {get_build_name()!r} (BUILD_NAME)"
  n = len(release_notes(sections[0], RELEASE_NOTES_PATH))
  assert 1 <= n <= 4, f"RELEASE_NOTES.md section {sections[0]!r} has {n} bullets; see the '3-4 lines' rule on RELEASE_NOTES.md:3-4"


def test_notes_sections_unique_and_ordered():
  sections = _notes_sections()
  dupes = sorted({s for s in sections if sections.count(s) > 1})
  assert len(sections) == len(set(sections)), f"RELEASE_NOTES.md has duplicate sections: {dupes}"
  for a, b in zip(sections, sections[1:], strict=False):
    assert a[0].upper() >= b[0].upper(), \
      f"'{b}' comes after '{a}' but its letter is later (codenames go A to Z, newest first)"
