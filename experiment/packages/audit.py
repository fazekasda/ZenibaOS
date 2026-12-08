#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS S04 packages image.

Inspects the built ELF, UF2 and link outputs without running them and
compares them with the S03 image they extend:

  * identity: board name, version string, embedded block devices;
  * layout: the S02 layout tool on both images, firmware growth;
  * the frozen module is the tested source: every string constant of
    zeniba_packages.py, and of the unchanged S03 _boot_fat.py and main.py,
    is in the image, and zeniba_packages.py is flashed in the firmware
    partition;
  * nothing else changed: no UF2 block writes the public or private
    partition, the flash-service and port symbols have S03's sizes, and
    .text, .data, .bss and static SRAM are S03's.

Writes report.txt, memory.txt, layout.txt and picotool.txt to --out. Any
failed check exits 1. docs/packages.md explains each check.
"""

import argparse
import ast
import hashlib
import importlib.util
import os
import re
import struct
import subprocess
import sys

FLASH_START = 0x10000000
FIRMWARE_END = 0x10200000
PUBLIC_START, PRIVATE_END = 0x10300000, 0x10FFE000
FROZEN = ("_boot_fat.py", "main.py", "zeniba_volumes.py", "zeniba_settings.py", "zeniba_recovery.py",
          "zeniba_storage.py", "zeniba_p08.py", "zeniba_packages.py")
C_PREFIXES = ("zf_", "rp2_flash_", "tud_msc_", "msc_", "run_masked", "multicore_lockout", "zl_", "zi_", "zo_")
GROWTH_MAX = 24 * 1024


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def string_constants(path):
    """String literals of a module, docstrings excluded: what mpy-cross
    keeps in the frozen bytecode."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            if len(node.value) >= 6:
                out.add(node.value)
    return sorted(out)


def uf2_image(path):
    blocks = {}
    with open(path, "rb") as f:
        data = f.read()
    for i in range(0, len(data), 512):
        blk = data[i:i + 512]
        m0, m1, flags, addr, size = struct.unpack_from("<IIIII", blk, 0)
        if m0 != 0x0A324655 or m1 != 0x9E5D5157 or flags & 1:
            continue
        blocks[addr] = blk[32:32 + size]
    return blocks


def sized_symbols(elf, run):
    out = {}
    for line in run("arm-none-eabi-nm", "-S", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            out[parts[3]] = int(parts[1], 16)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--s03", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--module", required=True, help="zeniba_packages.py as frozen")
    p.add_argument("--s03-modules", nargs="+", required=True, help="S03 boot files the image keeps")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-s04-packages")
    s03 = os.path.join(a.s03, "zenibaos-s03-volumes")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()

    # ---- identity ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-s04" in info, "UF2 version string names the S04 image")
    expect(re.search(r"embedded drive:\s+0x10200000-0x10300000 \(1024K\): ROMFS", info) is not None,
           "picotool: ROMFS drive is the recovery partition, as in S02 and S03")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, reserved tail excluded, as in S02 and S03")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(b"Pimoroni Tufty 2350 (ZenibaOS S04 packages)" in blob
           and b"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)" not in blob, "board name identifies the S04 image")

    # ---- layout ----
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", s03 + ".elf", "--uf2", s03 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: S04 and S03 images fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 2, "layout.py reports both images' firmware use (%r)" % uses)

    # ---- frozen modules ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in [a.module] + a.s03_modules:
        consts = string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))

    # ---- placement ----
    blocks = uf2_image(uf2)
    tail = [ad for ad in blocks if ad >= PRIVATE_END]
    expect(len(tail) == 1 and "E10" in lay.stdout,
           "one block in the reserved tail, the E10 block layout.py accepted (%s)" % ["0x%08x" % t for t in tail])
    for ad in tail:
        del blocks[ad]
    addrs = sorted(blocks)
    expect(addrs and all(FLASH_START <= ad and ad + len(blocks[ad]) <= FIRMWARE_END for ad in addrs),
           "every other UF2 block lies in the firmware partition (%d blocks)" % len(addrs))
    expect(not any(PUBLIC_START <= ad < PRIVATE_END for ad in addrs),
           "the image writes nothing into the public or private partition")
    image = bytearray(FIRMWARE_END - FLASH_START)
    for ad, payload in blocks.items():
        image[ad - FLASH_START:ad - FLASH_START + len(payload)] = payload
    for name in ("zeniba_packages.py", "zeniba_recovery.py", "_boot_fat.py"):
        at = bytes(image).find(name.encode() + b"\0")
        expect(at >= 0, "%s is in the flashed firmware partition" % name)

    # ---- nothing else changed ----
    mine, theirs = sized_symbols(elf, run), sized_symbols(s03 + ".elf", run)
    names = sorted(n for n in theirs if n.startswith(C_PREFIXES))
    differ = [n for n in names if mine.get(n) != theirs[n]]
    expect(len(names) > 40 and not differ,
           "%d flash-service, port, loader, IPC and operation symbols have S03's sizes (differ: %s)"
           % (len(names), differ[:6]))
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(s03 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw))]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s s03=%8d s04=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    for sec in (".text", ".data", ".bss"):
        expect(mine_s.get(sec, (0, 0))[1] == theirs_s.get(sec, (0, 0))[1], "%s unchanged from S03" % sec)
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_s03 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: s03=%d s04=%d delta=%+d" % (static_s03, static, static - static_s03))
    expect(static == static_s03, "static SRAM unchanged from S03 (%+d)" % (static - static_s03))
    if len(uses) == 2:
        lines.append("firmware partition use: s04=%d s03=%d delta=%+d, %d bytes free"
                     % (uses[0], uses[1], uses[0] - uses[1], FIRMWARE_END - FLASH_START - uses[0]))
        expect(0 < uses[0] - uses[1] <= GROWTH_MAX,
               "S04 adds frozen bytecode only: %+d bytes of firmware, at most %d" % (uses[0] - uses[1], GROWTH_MAX))
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))

    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(aud.report) + "\n" + "\n".join(lines) + "\n")
    if aud.failures:
        print("%d check(s) failed" % len(aud.failures), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
