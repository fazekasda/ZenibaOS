#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the S03 host fixtures and their mutants on the pinned unix port.

  run.py --upy <micropython> --src <dir with the S03 and S02 boot modules>
         --fakes <dir with fake rp2.py, zeniba_p08.py and _zeniba_flash.py>
         [--only NAME ...]

Each fixture must print "<name>: ok". Each mutant removes one safeguard from
a copy of the modules and must make the named fixture fail; a mutant whose
pattern is not found exactly once is an error, so a refactor cannot silently
retire it. Exit status 0 only if every fixture passes and every mutant fails.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = ("public_mount", "selection_commit", "recovery_boot", "import_shadow")
# import_shadow.py needs the modules frozen into the port, as on the badge:
# each run builds the unix port with build_frozen.sh from its source copy.
FROZEN = ("import_shadow",)

# name, fixture that must fail, file, [(old, new), ...]
MUTANTS = (
    ("format without confirmation", "public_mount", "zeniba_volumes.py",
     [('    if confirm != CONFIRM:\n        raise ValueError("format_public needs %r" % CONFIRM)\n', "")]),
    ("no placeholder at /system", "public_mount", "zeniba_volumes.py",
     [("            vfs.mount(_PLACEHOLDER, PUBLIC_ROOT)\n            return\n", "            return\n")]),
    ("transitions unguarded when an exception leaves", "public_mount", "zeniba_volumes.py",
     [("        return fn(*args)\n    finally:\n        _guard()\n",
       "        result = fn(*args)\n        _guard()\n        return result\n    finally:\n        pass\n")]),
    ("boot skips the public guard after an interrupted private mount", "public_mount", "_boot_fat.py",
     [("    try:\n        zeniba_storage.mount_boot()\n    finally:\n", "    if True:\n        zeniba_storage.mount_boot()\n    if True:\n")]),
    ("root listed as text", "public_mount", "zeniba_volumes.py",
     [("        for entry in os.ilistdir(PUBLIC_ROOT.encode()):", "        for entry in os.ilistdir(PUBLIC_ROOT):"),
      ("            _sane(entry)\n", ""),
      ("            key = _fold(entry[0])\n", "            key = entry[0].lower().encode()\n")]),
    ("layout names matched literally", "public_mount", "zeniba_volumes.py",
     [("            key = _fold(entry[0])\n", "            key = entry[0]\n")]),
    ("DEL refused in long names", "public_mount", "zeniba_volumes.py",
     [("_FORBIDDEN = b'\"*/:<>?\\\\|'\n", "_FORBIDDEN = b'\"*/:<>?\\\\|\\x7f'\n")]),
    ("no cover before the private mount", "public_mount", "_boot_fat.py",
     [("    zeniba_volumes.cover()\n", "")]),
    ("boot transitions turn Ctrl-C back on", "public_mount", "_boot_fat.py",
     [("zeniba_volumes.boot_context(True)\n", "")]),
    ("root entries not checked", "public_mount", "zeniba_volumes.py",
     [("            _sane(entry)\n", "")]),
    ("no I/O retry", "public_mount", "zeniba_volumes.py",
     [("    for _ in range(max(1, attempts)):", "    for _ in range(1):")]),
    ("listing trusted without a lookup", "public_mount", "zeniba_volumes.py",
     [("            stored = listed.get(name.encode())\n            try:\n",
       "            stored = listed.get(name.encode())\n            if stored is None:\n                continue\n            try:\n")]),
    ("boot sector written first", "public_mount", "zeniba_volumes.py",
     [("        held = _BootSectorLast(bdev)\n        vfs.VfsFat.mkfs(held)\n        _check(held.commit())",
       "        vfs.VfsFat.mkfs(bdev)")]),
    ("corrupt public auto-formatted", "public_mount", "zeniba_volumes.py",
     [("    kind, e = last\n", "    kind, e = last\n    vfs.VfsFat.mkfs(_bdev())\n")]),
    ("private writes not guarded", "public_mount", "zeniba_volumes.py",
     [("def require_private():\n    if not private_available():\n        raise OSError(ENODEV)",
       "def require_private():\n    pass")]),
    ("malformed selection rewritten", "selection_commit", "zeniba_settings.py",
     [('            sel = _selection(None, None, DEFAULT, "selection malformed: " + why)',
       '            sel = _selection(None, None, DEFAULT, "selection malformed: " + why)\n'
       '            save(None, None)')]),
    ("selection read not retried", "selection_commit", "zeniba_settings.py",
     [("    for attempt in range(READ_ATTEMPTS):", "    for attempt in range(1):")]),
    ("recovery formats without the phrase", "recovery_boot", "zeniba_recovery.py",
     [("    if answer is None or answer.strip() != phrase:", "    if answer is None:")]),
    ("main.py runs apps with a broken public volume", "recovery_boot", "main.py",
     [("if zeniba_volumes.needs_recovery():", "if False:")]),
    ("boot keeps the default module search order", "import_shadow", "_boot_fat.py",
     [('sys.path[:] = [".frozen"] + [p for p in sys.path if p != ".frozen"]\n', "")]),
    ("extensible built-ins not kept in sys.modules", "import_shadow", "_boot_fat.py",
     [("        sys.modules[_name] = __import__(_name)", "        __import__(_name)")]),
)


_builds = [0]


def run(upy, src, fakes, name, mp=None):
    if name in FROZEN:
        if mp is None:
            return False, "%s needs --mp, the pinned MicroPython tree" % name
        _builds[0] += 1
        b = subprocess.run(["sh", os.path.join(HERE, "build_frozen.sh"), mp, src, fakes,
                            "frozen%d" % _builds[0]], capture_output=True, text=True, timeout=1800)
        if b.returncode != 0:
            return False, b.stdout + b.stderr
        upy = b.stdout.strip().splitlines()[-1]
        cmd = [upy, "-X", "heapsize=96M", os.path.join(HERE, name + ".py"), src]
    else:
        cmd = [upy, "-X", "heapsize=96M", os.path.join(HERE, name + ".py"), src, fakes]
    p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    return p.returncode == 0 and (name + ": ok") in out.splitlines(), out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--fakes", required=True)
    ap.add_argument("--mp", help="pinned MicroPython tree with the zeniba-storage variant and mpy-cross, "
                    "for the frozen-module fixture")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--log", help="directory for each run's output")
    a = ap.parse_args()
    # The fixtures run with the test directory as working directory.
    a.upy, a.src, a.fakes = (os.path.abspath(x) for x in (a.upy, a.src, a.fakes))
    if a.mp:
        a.mp = os.path.abspath(a.mp)
    if a.log:
        a.log = os.path.abspath(a.log)
    failed = []
    if a.log:
        os.makedirs(a.log, exist_ok=True)

    def save(name, out):
        if a.log:
            safe = "".join(c if c.isalnum() else "_" for c in name)
            with open(os.path.join(a.log, safe + ".log"), "w") as f:
                f.write(out)

    for name in FIXTURES:
        if a.only and name not in a.only:
            continue
        ok, out = run(a.upy, a.src, a.fakes, name, a.mp)
        save(name, out)
        print(out)
        print("%s fixture %s" % ("ok  " if ok else "FAIL", name))
        if not ok:
            failed.append(name)
    for label, fixture, fname, edits in MUTANTS:
        if a.only and fixture not in a.only:
            continue
        work = tempfile.mkdtemp(prefix="s03-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, fname)
            with open(path) as f:
                text = f.read()
            for old, new in edits:
                if text.count(old) != 1:
                    print("FAIL mutant %r: pattern found %d times: %r" % (label, text.count(old), old))
                    failed.append("mutant " + label)
                    break
                text = text.replace(old, new)
            else:
                with open(path, "w") as f:
                    f.write(text)
                ok, out = run(a.upy, msrc, a.fakes, fixture, a.mp)
                save("mutant " + label, out)
                fails = [l for l in out.splitlines() if l.startswith("FAIL ")]
                print("%s mutant %s: %s %s" % ("FAIL" if ok else "ok  ", label, fixture,
                                               "passed" if ok else "fails (%s)" % (fails[0] if fails else out.strip().splitlines()[-1:])))
                if ok:
                    failed.append("mutant " + label)
        finally:
            shutil.rmtree(work)
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("s03 host tests: ok")


main()
