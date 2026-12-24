# SPDX-License-Identifier: Apache-2.0
"""Plants one defect at a time in the modules of the live rounds.
test_live_rules.py must fail for each. Runs on CPython:

    python3 tests/ctf/test_live_rules_mutants.py
"""

import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
APP = HERE.parent.parent / "apps" / "ctf"
FILES = ("ranges.py", "relay.py", "zones.py", "rounds.py")
PAIRS = "30"

MUTANTS = (
    ("the edition never changes", "ranges.py", "            self._edition = 1\n", "            self._edition = 0\n"),
    ("If-Match is ignored", "ranges.py", "not names(condition, tag, False)", "False"),
    ("a weak tag passes If-Match", "ranges.py", "names(condition, tag, False)", "names(condition, tag, True)"),
    ("a part can be long", "ranges.py", "last = min(last, first + PART - 1)", "last = min(last, first + 2 * PART)"),
    ("some line keeps its mark", "ranges.py", "r.other(32, mark) for mark", "r.below(32) for mark"),
    ("the parts can arrive in order", "relay.py", "if firsts != sorted(firsts):", "order = base\n            if True:"),
    ("the last part can be missing", "relay.py", "2 + r.below(PARTS - 2)", "2 + r.below(PARTS - 1)"),
    ("AGAIN gives every part", "relay.py", "if n in self._order else", "if False else"),
    ("parts move far", "relay.py", "i + r.below(4) << 4", "i + r.below(9) << 4"),
    ("the higher priority gets the receipt", "zones.py", "(low, low + 5 * (1 + r.below(8)))", "(low + 45, low)"),
    ("a referral is authoritative", "zones.py", "additional=glue)\n    found", "additional=glue, aa=True)\n    found"),
    ("a pointer in the question is read as a label", "zones.py",
     "        if length > 63:\n            return None\n", ""),
    ("the question is lowercased", "zones.py", "question = data[12:end + 4]", "question = data[12:end + 4].lower()"),
)


def main():
    for label, file, old, new in MUTANTS:
        with tempfile.TemporaryDirectory() as directory:
            for name in FILES:
                # The source can be read only, as in the nix store.
                shutil.copyfile(APP / name, pathlib.Path(directory) / name)
            path = pathlib.Path(directory) / file
            source = path.read_text()
            assert source.count(old) == 1, label
            path.write_text(source.replace(old, new))
            run = subprocess.run(
                [sys.executable, str(HERE / "test_live_rules.py"), PAIRS, directory],
                capture_output=True, text=True, timeout=120,
            )
            assert run.returncode and "SyntaxError" not in run.stderr and "IndentationError" not in run.stderr, label
            print("caught:", label)


main()
