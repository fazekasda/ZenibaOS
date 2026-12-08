#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS S03 volumes image.

Inspects the built ELF, UF2 and link outputs without running them and
compares them with the S02 image they extend:

  * identity: board name, version string, embedded block devices;
  * layout: the S02 layout tool on both images, firmware growth;
  * the frozen boot path is the tested source: every string constant of
    _boot_fat.py, main.py and the S03 modules is in the image;
  * recovery availability: the frozen modules lie in the firmware
    partition, and no UF2 block writes the public or private partition,
    so formatting either volume cannot remove them;
  * no C change: every flash-service and port symbol has S02's size, and
    static SRAM is unchanged.

Writes report.txt and memory.txt to --out. Any failed check exits 1.
docs/volumes.md explains each check.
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
          "zeniba_storage.py", "zeniba_p08.py")
# Symbols whose size must equal S02's: the flash service, its port, the
# block-device bounds and the routed rp2 port files.
C_PREFIXES = ("zf_", "rp2_flash_", "tud_msc_", "msc_", "run_masked", "multicore_lockout")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def string_constants(path):
    """String literals of a module, docstrings excluded: what mpy-cross
    keeps in the frozen bytecode."""
    with open(path) as f:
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
    """Maps target address to payload for every block of a UF2."""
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
    p.add_argument("--s02", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--modules", nargs="+", required=True, help="the S03 sources frozen into the image")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-s03-volumes")
    s02 = os.path.join(a.s02, "zenibaos-s02-storage")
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
    expect("zenibaos-s03" in info, "UF2 version string names the S03 image")
    expect(re.search(r"embedded drive:\s+0x10200000-0x10300000 \(1024K\): ROMFS", info) is not None,
           "picotool: ROMFS drive is the recovery partition, as in S02")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, reserved tail excluded, as in S02")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(b"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)" in blob
           and b"Pimoroni Tufty 2350 (ZenibaOS S02 storage)" not in blob, "board name identifies the S03 image")

    # ---- layout ----
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", s02 + ".elf", "--uf2", s02 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: S03 and S02 images fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 2, "layout.py reports both images' firmware use (%r)" % uses)

    # ---- frozen modules ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in a.modules:
        consts = string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))
    # The S02 _boot_fat.py mounted the public FAT read-only; S03's does not.
    expect(b"zeniba_volumes\0" in blob and b"mount_boot\0" in blob and b"ERASE PUBLIC" in blob
           and b"ERASE PRIVATE" in blob, "the boot path calls zeniba_volumes and keeps the S02 private policy")

    # ---- recovery stays available ----
    blocks = uf2_image(uf2)
    # The RP2350-E10 block targets the reserved tail; layout.py identifies
    # it by picotool's rules and requires it there.
    tail = [ad for ad in blocks if ad >= PRIVATE_END]
    expect(len(tail) == 1 and "E10" in lay.stdout,
           "one block in the reserved tail, the E10 block layout.py accepted (%s)" % ["0x%08x" % t for t in tail])
    for ad in tail:
        del blocks[ad]
    addrs = sorted(blocks)
    expect(addrs and all(FLASH_START <= ad and ad + len(blocks[ad]) <= FIRMWARE_END for ad in addrs),
           "every other UF2 block lies in the firmware partition (%d blocks, 0x%08x-0x%08x)"
           % (len(addrs), addrs[0], addrs[-1] + len(blocks[addrs[-1]])))
    expect(not any(PUBLIC_START <= ad < PRIVATE_END for ad in addrs),
           "the image writes nothing into the public or private partition")
    image = bytearray(FIRMWARE_END - FLASH_START)
    for ad, payload in blocks.items():
        image[ad - FLASH_START:ad - FLASH_START + len(payload)] = payload
    for name in ("zeniba_recovery.py", "zeniba_volumes.py", "main.py", "_boot_fat.py"):
        at = bytes(image).find(name.encode() + b"\0")
        expect(at >= 0, "%s is in the flashed firmware partition at 0x%08x"
               % (name, FLASH_START + at if at >= 0 else 0))
    for marker in (b"ERASE PUBLIC", b"ZenibaOS storage recovery", b"recovery> "):
        expect(marker in image, "recovery text %r is flashed in the firmware partition" % marker.decode())

    # ---- no C change ----
    mine, theirs = sized_symbols(elf, run), sized_symbols(s02 + ".elf", run)
    names = sorted(n for n in theirs if n.startswith(C_PREFIXES))
    differ = [n for n in names if mine.get(n) != theirs[n]]
    expect(len(names) > 20 and not differ,
           "%d flash-service and port symbols have S02's sizes (differ: %s)" % (len(names), differ[:6]))
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(s02 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw))]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s s02=%8d s03=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_s02 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: s02=%d s03=%d delta=%+d" % (static_s02, static, static - static_s02))
    if len(uses) == 2:
        lines.append("firmware partition use: s03=%d s02=%d delta=%+d, %d bytes free"
                     % (uses[0], uses[1], uses[0] - uses[1], FIRMWARE_END - FLASH_START - uses[0]))
        expect(0 < uses[0] - uses[1] <= 32 * 1024,
               "S03 adds frozen bytecode only: %+d bytes of firmware, at most 32 KiB" % (uses[0] - uses[1]))
    expect(static == static_s02, "static SRAM unchanged from S02 (%+d)" % (static - static_s02))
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
