#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Checks images against the ZenibaOS V1 flash layout (task S02).

Reads the partition table from firmware/storage/zeniba_layout.h, then for
each image:

  --elf PATH        the linked image ends inside the firmware partition
  --uf2 PATH[:ALLOWED]
                    every UF2 block lands inside one partition listed in
                    ALLOWED (comma separated, default "firmware"). The
                    RP2350-E10 block picotool prepends is recognised by the
                    same rules as picotool's check_abs_block() and must
                    target the reserved tail. Any other block outside
                    ALLOWED, a block straddling two partitions, a block in
                    the reserved tail, or a malformed block fails.

Prints one line per check and a summary per image. Exits 1 on any failure.
The S02 image build runs it on its own ELF and UF2, so a layout violation
fails `nix build`; the S02 flake check also runs it on earlier images.
"""

import argparse
import re
import struct
import sys

XIP_BASE = 0x10000000
UF2_MAGIC0, UF2_MAGIC1, UF2_MAGIC_END = 0x0A324655, 0x9E5D5157, 0x0AB16F30
UF2_FLAG_NOT_MAIN_FLASH = 0x00000001
UF2_FLAG_FAMILY = 0x00002000
UF2_FLAG_EXTENSION = 0x00008000
UF2_EXT_RP2_IGNORE_BLOCK = 0x9957E304
ABSOLUTE_FAMILY = 0xE48BFF57
FAMILIES = {
    0xE48BFF56: "rp2040",
    0xE48BFF57: "absolute",
    0xE48BFF58: "data",
    0xE48BFF59: "rp2350-arm-s",
    0xE48BFF5A: "rp2350-riscv",
    0xE48BFF5B: "rp2350-arm-ns",
}
PARTITIONS = ("FIRMWARE", "RECOVERY", "PUBLIC", "PRIVATE", "RESERVED")

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)
    return cond


def read_layout(header):
    defs = {}
    with open(header) as f:
        for line in f:
            m = re.match(r"#define (ZF_[A-Z0-9_]+) (0x[0-9A-Fa-f]+|\d+)u?\s*$", line)
            if m:
                defs[m.group(1)] = int(m.group(2), 0)
    parts = []
    for name in PARTITIONS:
        off, size = defs["ZF_%s_OFFSET" % name], defs["ZF_%s_BYTES" % name]
        parts.append((name.lower(), off, off + size))
    flash = defs["ZF_FLASH_BYTES"]
    end = 0
    for name, start, stop in parts:
        check(start == end, "layout: %s starts at 0x%06x where the previous one ends" % (name, start))
        end = stop
    check(end == flash, "layout: partitions cover the %d MiB flash" % (flash >> 20))
    return parts, defs


def partition_of(parts, start, stop):
    for name, a, b in parts:
        if a <= start < b:
            return name if stop <= b else None
    return None


def elf_symbols(path, wanted):
    with open(path, "rb") as f:
        data = f.read()
    if data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        raise ValueError("%s is not a little-endian ELF32 file" % path)
    shoff, = struct.unpack_from("<I", data, 0x20)
    shentsize, shnum = struct.unpack_from("<HH", data, 0x2E)
    sections = [struct.unpack_from("<IIIIIIIIII", data, shoff + i * shentsize) for i in range(shnum)]
    found = {}
    for sh in sections:
        if sh[1] != 2:  # SHT_SYMTAB
            continue
        strtab = sections[sh[6]]
        for i in range(sh[5] // 16):
            name_off, value, _size, _info, _other, _shndx = struct.unpack_from("<IIIBBH", data, sh[4] + i * 16)
            start = strtab[4] + name_off
            name = data[start:data.index(b"\0", start)].decode()
            if name in wanted:
                found[name] = value
    return found


def check_elf(path, parts):
    syms = elf_symbols(path, {"__flash_binary_start", "__flash_binary_end", "__logical_binary_start"})
    check("__flash_binary_end" in syms and "__logical_binary_start" in syms, "%s: flash extent symbols present" % path)
    start = syms.get("__logical_binary_start", 0) - XIP_BASE
    end = syms.get("__flash_binary_end", 0) - XIP_BASE
    fw = parts[0]
    check(start == fw[1], "%s: image starts at the firmware partition (0x%06x)" % (path, start))
    check(start < end <= fw[2], "%s: image ends at 0x%06x, inside the firmware partition (ends 0x%06x)"
          % (path, end, fw[2]))
    size, room = end - start, fw[2] - end
    print("     firmware use: %d bytes (%.1f%% of %d KiB), %d bytes (%d KiB) free"
          % (size, 100.0 * size / (fw[2] - fw[1]), (fw[2] - fw[1]) // 1024, room, room // 1024))
    return size


def is_e10_block(blk, flags, payload, nblocks, blockno, family):
    data = blk[32:32 + 476]
    return (all(b == 0xEF for b in data[:256])
            and (flags & ~UF2_FLAG_EXTENSION) == UF2_FLAG_FAMILY
            and payload == 256 and nblocks == 2 and family == ABSOLUTE_FAMILY and blockno == 0
            and (not flags & UF2_FLAG_EXTENSION
                 or struct.unpack_from("<I", data, 256)[0] == UF2_EXT_RP2_IGNORE_BLOCK))


def check_uf2(spec, parts):
    path, _, allowed = spec.partition(":")
    allowed = set((allowed or "firmware").split(","))
    with open(path, "rb") as f:
        data = f.read()
    ok = check(len(data) > 0 and len(data) % 512 == 0, "%s: whole 512-byte UF2 blocks" % path)
    if not ok:
        return
    used = {}
    e10 = 0
    bad = []
    families = set()
    for i in range(len(data) // 512):
        blk = data[i * 512:(i + 1) * 512]
        m0, m1, flags, addr, payload, blockno, nblocks, family = struct.unpack_from("<8I", blk, 0)
        mend, = struct.unpack_from("<I", blk, 508)
        if (m0, m1, mend) != (UF2_MAGIC0, UF2_MAGIC1, UF2_MAGIC_END) or not flags & UF2_FLAG_FAMILY:
            bad.append("block %d: bad magic or no family" % i)
            continue
        if flags & UF2_FLAG_NOT_MAIN_FLASH:
            continue
        if is_e10_block(blk, flags, payload, nblocks, blockno, family):
            name = partition_of(parts, addr - XIP_BASE, addr - XIP_BASE + payload)
            e10 += 1
            if name != "reserved":
                bad.append("block %d: RP2350-E10 block at 0x%08x outside the reserved tail" % (i, addr))
            continue
        families.add(FAMILIES.get(family, hex(family)))
        if payload == 0 or payload > 476 or addr < XIP_BASE:
            bad.append("block %d: payload %d at 0x%08x" % (i, payload, addr))
            continue
        name = partition_of(parts, addr - XIP_BASE, addr - XIP_BASE + payload)
        if name is None:
            bad.append("block %d: 0x%08x+%d straddles partitions or leaves flash" % (i, addr, payload))
        elif name not in allowed:
            bad.append("block %d: 0x%08x+%d lands in %s" % (i, addr, payload, name))
        else:
            lo, hi = used.get(name, (addr, addr + payload))
            used[name] = (min(lo, addr), max(hi, addr + payload))
    for b in bad[:8]:
        print("     " + b)
    check(not bad, "%s: %d blocks, each inside {%s} (%d violations)" % (
        path, len(data) // 512, ",".join(sorted(allowed)), len(bad)))
    for name in sorted(used):
        lo, hi = used[name]
        print("     %-9s 0x%08x-0x%08x (%d bytes) families %s" % (name, lo, hi, hi - lo, ",".join(sorted(families))))
    print("     RP2350-E10 blocks: %d (in the reserved tail)" % e10)
    return used


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--layout", required=True, help="zeniba_layout.h")
    p.add_argument("--elf", action="append", default=[])
    p.add_argument("--uf2", action="append", default=[])
    a = p.parse_args()
    parts, _ = read_layout(a.layout)
    for e in a.elf:
        check_elf(e, parts)
    for u in a.uf2:
        check_uf2(u, parts)
    if failures:
        print("%d layout check(s) failed" % len(failures), file=sys.stderr)
        sys.exit(1)
    print("layout: ok")


if __name__ == "__main__":
    main()
