#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Does every way into FatFs and littlefs of a linked image go through the lock?

firmware/runtime/zeniba_fs_guard.c wraps the functions that MicroPython's VFS calls.
The linker does that by name (--wrap), so a function that the guard does not know, or a
library that comes with another vendor release, would be called without the lock and
without a message. This reads the linked image and not the build options.

The link map says which functions come from ff.c and lfs2.c. Outside these two files
only __wrap_X may refer to X:

  * no branch, call or linker veneer from anywhere else,
  * no pointer to one of them in the image, as a word or as a movw and movt pair. An
    instruction can have the bytes of such a word by chance. It is not a pointer, and
    the result names it.

The disk layer of FatFs (disk_read, disk_write, disk_ioctl) follows the same rule, and
only known code calls the block device below both, because the argument arrays there
are shared too. Link time optimization would remove the two files from the map, and
that fails as well.

usage: fs_guard.py <image.dis> <image.elf> <image.elf.map>
"""
import bisect
import re
import struct
import sys

LIBRARIES = ("ff.c", "lfs2.c")
DISK = ("disk_read", "disk_write", "disk_ioctl")
DEVICE = tuple("mp_vfs_blockdev_" + n for n in ("call_rw", "read", "read_ext", "write", "write_ext", "ioctl"))
# Who may call the block device layer. mp_vfs_mount() probes a device of its own.
DEVICE_CALLERS = DISK + DEVICE + ("mp_vfs_mount", "mp_vfs_autodetect", "mp_vfs_lfs2_init_config") + tuple(
    "mp_vfs_lfs2_dev_" + n for n in ("read", "prog", "erase", "sync", "ioctl")
)
# So that an empty result is not a pass.
EXPECTED = ("f_open", "f_read", "f_write", "f_stat", "f_readdir", "f_mount", "disk_ioctl",
            "lfs2_file_opencfg", "lfs2_file_read", "lfs2_file_write", "lfs2_stat", "lfs2_dir_read", "lfs2_mount")

LABEL = re.compile(r"^([0-9a-f]{8}) <(.+)>:$")
BRANCH = re.compile(r"\t(?:b[a-z.]*|cbn?z)\t(?:r\d+, )?([0-9a-f]{8}) <")
MOVE = re.compile(r"\t(movw|movt)\t(\w+), #(\d+)")
INSTRUCTION = re.compile(r"^([0-9a-f]{8}):\t([0-9a-f]{4})( [0-9a-f]{4})? *\t(?!\.)")
SECTION = re.compile(r"^ (\.text\S*)?\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S+)$")


def base(name):
    return name.split(".")[0]


def library_ranges(text):
    """{file: [(start, end)]} of the code that the map takes from LIBRARIES."""
    text = text[text.index("Linker script and memory map"):]
    found = {name: [] for name in LIBRARIES}
    section = None
    for line in text.split("\n"):
        if re.fullmatch(r" \.text\S*", line):
            section = line.strip()
            continue
        m = SECTION.match(line)
        name = m and (m.group(1) or section)
        section = None
        if not m or not name:
            continue
        for lib in LIBRARIES:
            if re.search(r"(^|/)" + re.escape(lib) + r"\.o(bj)?$", m.group(4)) and int(m.group(3), 16):
                start = int(m.group(2), 16)
                found[lib].append((start, start + int(m.group(3), 16)))
    return found


def loaded_words(blob):
    """(address, value, code) of every aligned word that the image loads. code: from a
    section of code that nothing writes, where the disassembly tells words from
    instructions."""
    shoff, = struct.unpack_from("<I", blob, 0x20)
    size, count = struct.unpack_from("<HH", blob, 0x2E)
    for i in range(count):
        _, kind, flags, addr, off, length = struct.unpack_from("<6I", blob, shoff + i * size)
        if kind in (1, 14, 15) and flags & 2:  # PROGBITS and the init arrays, SHF_ALLOC
            skip = -addr % 4
            for at in range(skip, length - 3, 4):
                yield addr + at, struct.unpack_from("<I", blob, off + at)[0], flags & 5 == 4


def check(dis, blob, link_map):
    """(problems, notes)"""
    problems = []
    ranges = library_ranges(link_map)
    for lib, found in ranges.items():
        if not found:
            problems.append(f"the link map has no code from {lib}")
    inside = sorted(r for found in ranges.values() for r in found)

    def in_library(addr):
        i = bisect.bisect_right(inside, (addr, 1 << 32)) - 1
        return i >= 0 and inside[i][0] <= addr < inside[i][1]

    functions = {}
    lines = dis.split("\n")
    for line in lines:
        m = LABEL.match(line)
        if m:
            functions[int(m.group(1), 16)] = m.group(2)
    guarded = {a: n for a, n in functions.items() if in_library(a) or n in DISK}
    disk = {n: a for a, n in functions.items() if n in DISK}
    device = {a: n for a, n in functions.items() if base(n) in DEVICE}
    for name in DISK:
        if name not in disk:
            problems.append(f"the image has no {name}")
    if not device:
        problems.append("the image has no block device layer")

    wrapped = set()
    here = None
    here_in = False
    moves = {}

    def refer(target, how):
        name = guarded.get(target)
        if name is None:
            if in_library(target) and not here_in:
                problems.append(f"{here} {how} the middle of a library function")
            return
        if here == "__wrap_" + name:
            wrapped.add(name)
        elif here_in and name != "disk_ioctl":
            pass
        elif here == name:
            pass
        else:
            problems.append(f"{here} {how} {name} past the lock")

    for line in lines:
        m = LABEL.match(line)
        if m:
            here, here_in, moves = m.group(2), in_library(int(m.group(1), 16)), {}
            continue
        m = BRANCH.search(line)
        if m:
            target = int(m.group(1), 16)
            refer(target, "calls")
            if target in device and base(here) not in DEVICE_CALLERS:
                problems.append(f"{here} calls {device[target]} past the libraries")
            continue
        m = MOVE.search(line)
        if m:
            part, reg, value = m.group(1), m.group(2), int(m.group(3))
            if part == "movw":
                moves[reg] = value
            elif reg in moves:
                target = value << 16 | moves[reg]
                if target & 1 and target & ~1 in guarded:
                    refer(target & ~1, "points to")
                if target & 1 and target & ~1 in device and base(here) not in DEVICE_CALLERS:
                    problems.append(f"{here} points to {device[target & ~1]} past the libraries")

    instructions = set()
    for line in lines:
        m = INSTRUCTION.match(line)
        if m:
            instructions.update(range(int(m.group(1), 16), int(m.group(1), 16) + (4 if m.group(3) else 2), 2))
    chance = []
    entries = {a | 1: n for a, n in list(guarded.items()) + list(device.items())}
    for addr, value, code in loaded_words(blob):
        if value in entries and not in_library(addr):
            if code and addr in instructions and addr + 2 in instructions:
                chance.append(f"{addr:08x} is an instruction with the bytes of a pointer to {entries[value]}")
                continue
            problems.append(f"a word at {addr:08x} points to {entries[value]}, past the lock")
    for name in EXPECTED:
        if name not in wrapped:
            problems.append(f"nothing takes the lock for {name}")
    notes = [f"{len(guarded)} functions of FatFs, littlefs and the disk layer, {len(wrapped)} entered, each through the lock:",
             " ".join(sorted(wrapped))] + chance
    return sorted(set(problems)), notes


def main(argv):
    if len(argv) != 4:
        raise SystemExit(__doc__)
    with open(argv[1]) as d, open(argv[2], "rb") as e, open(argv[3]) as m:
        problems, notes = check(d.read(), e.read(), m.read())
    for p in problems:
        print("FAIL  " + p)
    if problems:
        return 1
    print("ok    " + "\n      ".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
