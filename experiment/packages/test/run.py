#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Runs the S04 host fixture and its mutants on the pinned unix port.

  run.py --upy <micropython> --src <dir with the S03 boot modules,
         zeniba_storage and zeniba_packages> --fakes <dir with fake rp2.py,
         zeniba_p08.py, shadowlog.py and _zeniba_flash.py>
         --harness <experiment/volumes/test> [--log DIR]

<micropython> is the zeniba-packages variant: the FAT and littlefs drivers
with every import routed through the P05 loader and its _zltest bindings.
The fixture must print "discovery: ok". Each mutant removes one safeguard
from a copy of zeniba_packages.py and must make the fixture fail; a mutant
whose pattern is not found exactly once is an error, so a refactor cannot
silently retire it. Exit status 0 only if the fixture passes and every
mutant fails.
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = "discovery"
MODULE = "zeniba_packages.py"

# label, [(old, new), ...]
MUTANTS = (
    ("apps folder listed as text",
     [("        for entry in os.ilistdir(APPS_DIR.encode()):\n            cat.entries += 1\n",
       "        for entry in os.ilistdir(APPS_DIR):\n            cat.entries += 1\n")]),
    ("a listing error aborts the scan",
     [("    except Exception as e:  # noqa: BLE001\n        err = e\n",
       "    except OSError as e:\n        raise\n")]),
    ("the package limit counts every entry",
     [("            cat.entries += 1\n",
       "            cat.entries += 1\n            if cat.entries > PACKAGES_MAX + 1:\n                break\n")]),
    ("a case twin past the limit ignored",
     [("            first = seen.get(key)\n", "            first = seen.get(key) if len(cat.packages) < PACKAGES_MAX else None\n")]),
    ("a bad package escapes isolation",
     [("    except Exception as e:  # noqa: BLE001\n        p = _io(e)\n        pkg.problem = (p.kind, p.reason)\n        pkg.foreground",
       "    except _Problem as e:\n        p = _io(e)\n        pkg.problem = (p.kind, p.reason)\n        pkg.foreground")]),
    ("entry paths not validated",
     [('        raise _invalid("%s must be a file name or null" % field)\n',
       '        raise _invalid("%s must be a file name or null" % field)\n    return value\n')]),
    ("size not checked before reading",
     [("    if st[6] > limit:\n        raise OSError(EFBIG)\n", "")]),
    ("asset paths not checked",
     [('    for part in rel.split("/"):\n        if part in ("", ".", "..") or "\\\\" in part or "\\0" in part:\n'
       '            raise ValueError("not a relative asset path: %r" % (rel,))\n', "")]),
    ("folder name length not checked",
     [("    if len(name) > NAME_MAX:\n", "    if False:\n")]),
    ("entry size not checked",
     [("    if st[6] > FILE_MAX:\n", "    if False:\n")]),
    ("display requirements ignored",
     [("                and not _display_ok(pkg.display, display):", "                and False:")]),
    ("unknown fields accepted",
     [("        if k not in _FIELDS:\n", "        if False:\n")]),
    ("service name not validated",
     [("        if not valid_service(svc):\n", "        if False:\n")]),
    ("find() matches case literally",
     [("            if _fold(entry[0]) == key:", "            if entry[0] == key:")]),
    ("find() decides from the listing",
     [('        if _stat(APPS_DIR + "/" + name) is None:\n', "        if not _matches(_fold(raw))[0]:\n")]),
    ("find() treats impossible FAT spellings as lookups",
     [("        why = _fat_name(name)\n", "        why = None\n")]),
    ("a short-name alias reported as a read error",
     [('            if err is None and "~" in name:\n', "            if False:\n")]),
    ("read_into not bounded by 64 KiB",
     [("    cap = min(len(mv), ASSET_MAX)\n", "    cap = len(mv)\n")]),
    ("read_into end check skipped",
     [("        if f.read(1):\n            raise OSError(EFBIG)\n", "")]),
    ("short reads not continued",
     [("            got += k\n", "            got += k\n            break\n")]),
    ("buffer type not checked",
     [("    if mv.itemsize != 1:\n", "    if False:\n")]),
)


def run(upy, src, fakes, harness):
    cmd = [upy, "-X", "heapsize=96M", os.path.join(HERE, FIXTURE + ".py"), src, fakes, harness]
    p = subprocess.run(cmd, cwd=HERE, capture_output=True, text=True, timeout=1800)
    out = p.stdout + p.stderr
    return p.returncode == 0 and (FIXTURE + ": ok") in out.splitlines(), out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--upy", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--fakes", required=True)
    ap.add_argument("--harness", required=True)
    ap.add_argument("--log", help="directory for each run's output")
    a = ap.parse_args()
    a.upy, a.src, a.fakes, a.harness = (os.path.abspath(x) for x in (a.upy, a.src, a.fakes, a.harness))
    if a.log:
        a.log = os.path.abspath(a.log)
        os.makedirs(a.log, exist_ok=True)
    failed = []

    def save(name, out):
        if a.log:
            safe = "".join(c if c.isalnum() else "_" for c in name)
            with open(os.path.join(a.log, safe + ".log"), "w") as f:
                f.write(out)

    ok, out = run(a.upy, a.src, a.fakes, a.harness)
    save(FIXTURE, out)
    print(out)
    print("%s fixture %s" % ("ok  " if ok else "FAIL", FIXTURE))
    if not ok:
        failed.append(FIXTURE)
    for label, edits in MUTANTS:
        work = tempfile.mkdtemp(prefix="s04-mutant-")
        try:
            msrc = os.path.join(work, "src")
            shutil.copytree(a.src, msrc)
            path = os.path.join(msrc, MODULE)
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
                ok, out = run(a.upy, msrc, a.fakes, a.harness)
                save("mutant " + label, out)
                fails = [line for line in out.splitlines() if line.startswith("FAIL ")]
                print("%s mutant %s: %s" % ("FAIL" if ok else "ok  ", label,
                                            "passed" if ok else "fails (%s)" % (fails[0] if fails else out.strip().splitlines()[-1:])))
                if ok:
                    failed.append("mutant " + label)
        finally:
            shutil.rmtree(work)
    print("mutants: %d" % len(MUTANTS))
    if failed:
        print("FAILED: " + ", ".join(failed))
        sys.exit(1)
    print("s04 host tests: ok")


main()
