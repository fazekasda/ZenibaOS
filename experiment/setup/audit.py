#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS U03 settings image.

Inspects the built ELF and UF2 without running them and compares them with
the U01 launcher image they extend:

  * identity: board name and version string;
  * layout: the S02 layout tool on both images, firmware growth and the
    free space left (size_budget(), docs/size-budget.md);
  * the frozen code is the tested source: every string constant of this
    task's modules and of zeniba_shell.py is in the image, and the module
    names are frozen (the image build already fails unless the frozen
    zeniba_shell.py is U01's byte for byte);
  * no function changed size and none was added (empty allowlist), and
    static SRAM is U01's.

Writes report.txt, memory.txt, layout.txt and picotool.txt to --out. Any
failed check exits 1.
"""

import argparse
import hashlib
import importlib.util
import os
import re
import subprocess
import sys

FLASH_START = 0x10000000
FIRMWARE_END = 0x10200000
TAG = "u03"
NAME = "zenibaos-u03-settings"
BOARD = b"Pimoroni Tufty 2350 (ZenibaOS U03 settings)"
FROZEN = ("zeniba_wifi_page.py", "zeniba_keyboard.py", "zeniba_prefs.py", "zeniba_files.py", "zeniba_display.py",
          "zeniba_device.py", "zeniba_shell.py", "zeniba_ui.py", "zeniba_power_page.py", "zeniba_time_page.py",
          "zeniba_profile.py", "zeniba_system.py")
# Functions allowed to differ in size from U01. Must stay empty.
ALLOW = ()
# Firmware size budget (docs/size-budget.md): what this image may add over
# U01, and what its firmware partition must keep free.
GROWTH_MAX = 96 * 1024
FREE_MIN = 384 * 1024


def size_budget(grow, free):
    """The firmware size checks as (passed, message) pairs: grow is the
    firmware use this image adds over U01, free the bytes left in its
    firmware partition, both as layout.py measures them."""
    return [(0 < grow <= GROWTH_MAX, "frozen bytecode added: %+d bytes, at most %d" % (grow, GROWTH_MAX)),
            (free >= FREE_MIN, "firmware partition keeps %d bytes free, at least %d" % (free, FREE_MIN))]


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--u01", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--s05-audit", required=True)
    p.add_argument("--shell", required=True, help="experiment/launcher/zeniba_shell.py")
    p.add_argument("--modules", nargs="+", required=True, help="the sources this task freezes")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    s05a = load_module("s05_audit", a.s05_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, NAME)
    u01 = os.path.join(a.u01, "zenibaos-u01-launcher")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()
    with open(u01 + ".uf2", "rb") as f:
        u01_digest = hashlib.sha256(f.read()).hexdigest()

    # ---- identity and layout ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-" + TAG in info, "UF2 version string names the %s image" % TAG.upper())
    with open(elf, "rb") as f:
        blob = f.read()
    expect(BOARD in blob and b"(ZenibaOS U01 launcher)" not in blob, "board name identifies the image")
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", u01 + ".elf", "--uf2", u01 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: this image and U01 fit the V1 layout")
    fw = [(int(u), int(f)) for u, f in
          re.findall(r"firmware use: (\d+) bytes \(.*?\), (\d+) bytes \(\d+ KiB\) free", lay.stdout)]
    uses = [u for u, _ in fw]
    expect(len(uses) == 2, "layout.py reports both images' firmware use (%r)" % uses)

    # ---- frozen sources ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in list(a.modules) + [a.shell]:
        consts = s05a.string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))
    with open(a.shell, "rb") as f:
        shell_sha = hashlib.sha256(f.read()).hexdigest()

    # ---- nothing else changed ----
    mine = {n: v[1] for n, v in s05a.symbols(elf, run).items()}
    theirs = {n: v[1] for n, v in s05a.symbols(u01 + ".elf", run).items()}
    fset = set()
    for line in run("arm-none-eabi-nm", "-S", "--defined-only", elf).splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in "tTwW":
            fset.add(parts[3])
    common = sorted(set(mine) & set(theirs))
    fdiff = [n for n in common if mine[n] != theirs[n] and n in fset and n not in ALLOW]
    expect(len(common) > 1000 and not fdiff,
           "%d symbols in both images; no function changed size (%s)" % (len(common), fdiff[:6]))
    added = sorted(n for n in set(mine) - set(theirs) if n in fset)
    expect(not added, "no function added (%s)" % added[:6])
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(u01 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw)), "u01 image sha256 %s" % u01_digest,
             "zeniba_shell.py sha256 %s" % shell_sha]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s u01=%8d %s=%8d delta=%+d" % (sec, t_, TAG, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_u01 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: u01=%d %s=%d delta=%+d" % (static_u01, TAG, static, static - static_u01))
    if len(uses) == 2:
        lines.append("firmware partition use: %s=%d u01=%d delta=%+d, %d bytes free"
                     % (TAG, uses[0], uses[1], uses[0] - uses[1], fw[0][1]))
        expect(fw[0][1] == FIRMWARE_END - FLASH_START - uses[0],
               "layout.py's free bytes are what the 2 MiB firmware partition leaves (%d)" % fw[0][1])
        for ok, msg in size_budget(uses[0] - uses[1], fw[0][1]):
            expect(ok, msg)
    expect(static == static_u01, "static SRAM unchanged from U01 (%+d)" % (static - static_u01))
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(aud.report) + "\n" + "\n".join(lines) + "\n")
    if aud.failures:
        print("%d check(s) failed" % len(aud.failures), file=sys.stderr)
        sys.exit(1)
    print("audit: %d checks, ok" % len(aud.report))


if __name__ == "__main__":
    main()
