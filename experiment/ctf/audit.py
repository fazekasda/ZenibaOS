#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS CTF badge image (CTF05, CTF06).

Inspects the built ELF and UF2 without running them and compares them with
the V1 candidate they extend:

  * V1 is unchanged: the candidate's UF2 has the sha256 that the current
    build table of docs/v1-qualification.md records, and this image's UF2
    is a different file with its own board name and version string;
  * layout: the S02 layout tool on this image, the candidate and U01, and
    the candidate audit's floor of free space. The growth over U01 is a
    figure in the report and has no limit here (docs/size-budget.md);
  * the frozen code is the tested source: every string constant of
    zeniba_ctfstore.py, zeniba_mailbox.py and zeniba_shell.py is in the
    image, and the frozen modules of ours are the candidate's and these two
    (the image build already fails unless the shell is U01's but for the
    names it adds to EXTENSIONS);
  * no function changed size and none was added (empty allowlist), and
    static SRAM is the candidate's.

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
NAME = "zenibaos-ctf-badge"
BOARD = b"Pimoroni Tufty 2350 (ZenibaOS CTF badge)"
MODULES = {"zeniba_ctfstore.py", "zeniba_mailbox.py"}
RAM = (".data", ".bss", ".uninitialized_data")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(path):
    with open(path, "rb") as f:
        return f.read()


def frozen(blob):
    """The names of our frozen modules."""
    return {m.decode() for m in re.findall(rb"zeniba_[a-z0-9_]+\.py(?=\0)", blob)}


def size_budget(grow, free, floor):
    """The size checks as (passed, message) pairs: grow is the firmware use
    over U01, free the bytes left in the firmware partition, both as
    layout.py measures them."""
    return [(grow > 0, "frozen bytecode added: %+d bytes over U01, no limit for this image" % grow),
            (free >= floor, "firmware partition keeps %d bytes free, at least %d" % (free, floor))]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--image", required=True)
    p.add_argument("--v1", required=True, help="the V1 candidate image")
    p.add_argument("--u01", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--s05-audit", required=True)
    p.add_argument("--candidate-audit", required=True)
    p.add_argument("--qualification", required=True, help="docs/v1-qualification.md")
    p.add_argument("--module", required=True, action="append", help="each of the image's own frozen modules")
    p.add_argument("--shell", required=True, help="experiment/launcher/zeniba_shell.py")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    s05a = load_module("s05_audit", a.s05_audit)
    canda = load_module("candidate_audit", a.candidate_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, NAME)
    v1 = os.path.join(a.v1, "zenibaos-v1-candidate")
    u01 = os.path.join(a.u01, "zenibaos-u01-launcher")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)

    # ---- identity ----
    raw = read(base + ".uf2")
    digest, v1_digest = (hashlib.sha256(d).hexdigest() for d in (raw, read(v1 + ".uf2")))
    with open(a.qualification) as f:
        current = re.search(r"^### Current build$(.*?)^### ", f.read(), re.M | re.S)
    recorded = re.findall(r"^\| UF2 sha256 \| `([0-9a-f]{64})` \|$", current.group(1) if current else "", re.M)
    expect(recorded == [v1_digest], "the V1 candidate's UF2 is the one docs/v1-qualification.md records (%s)" % v1_digest)
    expect(digest != v1_digest, "this image's UF2 is its own (%s)" % digest)
    info = run("picotool", "info", "-a", base + ".uf2")
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect(NAME in info, "UF2 version string names the CTF badge image")
    blob, v1_blob = read(base + ".elf"), read(v1 + ".elf")
    expect(BOARD in blob and b"(ZenibaOS V1 candidate)" not in blob, "board name identifies the image")

    # ---- layout and size ----
    cmd = [sys.executable, "-I", a.layout, "--layout", a.layout_header]
    for b in (base, v1, u01):
        cmd += ["--elf", b + ".elf", "--uf2", b + ".uf2"]
    lay = subprocess.run(cmd, capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: this image, the candidate and U01 fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 3, "layout.py reports the three images' firmware use (%r)" % uses)

    # ---- frozen sources ----
    expect(frozen(blob) - frozen(v1_blob) == MODULES and not frozen(v1_blob) - frozen(blob),
           "the frozen modules are the candidate's and %s" % " and ".join(sorted(MODULES)))
    source = {os.path.basename(p).split("-", 1)[-1]: p for p in a.module}
    expect(set(source) == MODULES, "the source of each is checked")
    for path in a.module + [a.shell]:
        consts = s05a.string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))

    # ---- nothing else changed ----
    mine = {n: v[1] for n, v in s05a.symbols(base + ".elf", run).items()}
    theirs = {n: v[1] for n, v in s05a.symbols(v1 + ".elf", run).items()}
    funcs = set()
    for line in run("arm-none-eabi-nm", "-S", "--defined-only", base + ".elf").splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in "tTwW":
            funcs.add(parts[3])
    common = set(mine) & set(theirs)
    changed = sorted(n for n in common if mine[n] != theirs[n] and n in funcs)
    expect(len(common) > 1000 and not changed,
           "%d symbols in both images; no function changed size (%s)" % (len(common), changed[:6]))
    added = sorted(n for n in set(mine) - set(theirs) if n in funcs)
    expect(not added, "no function added (%s)" % added[:6])
    sizes, v1_sizes = aud.section_sizes(base + ".elf"), aud.section_sizes(v1 + ".elf")
    static, v1_static = (sum(s.get(n, (0, 0))[1] for n in RAM) for s in (sizes, v1_sizes))
    expect(static == v1_static, "static SRAM is the candidate's (%+d)" % (static - v1_static))
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw)), "V1 candidate sha256 %s" % v1_digest,
             "static SRAM: v1=%d ctf=%d delta=%+d" % (v1_static, static, static - v1_static)]
    lines[2:2] = ["%s sha256 %s (%d bytes)" % (n, hashlib.sha256(read(p)).hexdigest(), len(read(p)))
                  for n, p in sorted(source.items())]
    if len(uses) == 3:
        free = FIRMWARE_END - FLASH_START - uses[0]
        grow = uses[0] - uses[2]
        lines.append("firmware partition use: v1=%d ctf=%d delta=%+d, %+d over U01, %d bytes free"
                     % (uses[1], uses[0], uses[0] - uses[1], grow, free))
        lines.append("left for later tasks: %d bytes above the free minimum" % (free - canda.FREE_MIN))
        expect(uses[0] > uses[1], "the image grew over the candidate (%+d)" % (uses[0] - uses[1]))
        for ok, msg in size_budget(grow, free, canda.FREE_MIN):
            expect(ok, msg)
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
