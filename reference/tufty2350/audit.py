#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Audit the rebuilt Tufty 3.1.1 reference image against the published image
and the ZenibaOS LED build.

Each section writes a plain-text report to the output directory and raises on
any fact that differs from what docs/reference-build.md records. Change the
expectations here and in that document together.
"""

import argparse
import bisect
import difflib
import hashlib
import re
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROMFS = (0x10200000, 0x10300000)
FIRMWARE = (0x10000000, 0x10200000)
SRAM_END = 0x20082000  # 520 KiB including the two 4 KiB scratch banks

UF2_MAGIC = (0x0A324655, 0x9E5D5157, 0x0AB16F30)
# picotool adds one block for RP2350-E10 in the absolute family. It must match
# the published image byte for byte, header and payload.
SPECIAL_BLOCK = 0x10FFFF00
ABSOLUTE_FAMILY = 0xE48BFF57

# The reviewed payload differences between tufty2350-reference.uf2 and the
# published tufty-v3.1.1-micropython.uf2: the number of differing bytes, and
# the SHA-256 of their "address reference-byte published-byte" lines in address
# order (see diff_digest). Any other changed, missing or reverted byte fails.
# docs/reference-build.md explains every difference. Update both together.
EXPECTED_DIFF_BYTES = 25134
EXPECTED_DIFF_SHA256 = "a6320de23e9194025d82c914d03ccd4319c4f6ce650fa4241cd245e48ebc0805"
# Code bytes that may differ. Literal-pool words in the first three hold
# pointers to the same C strings at new .rodata addresses. The RV3028 bytes are
# the movw immediate that loads the BCD seconds and minutes of __TIME__.
EXPECTED_TEXT_DIFFS = {
    "lfs2_dir_find": 2,
    "lfs2_dir_read": 2,
    "_ZN8pimoroni6ST77894initEv": 2,
    "_ZN8pimoroni6RV302820set_to_compiler_timeEv": 3,
}


class AuditError(Exception):
    pass


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def fail(msg):
    raise AuditError(msg)


def expect(cond, msg):
    if not cond:
        fail(msg)


def info_fields(text):
    fields = {}
    for line in text.splitlines():
        m = re.match(r"^ (\S[^:]*):\s+(.*)$", line)
        if m:
            fields.setdefault(m.group(1).strip(), m.group(2).strip())
    return fields


def uf2_blocks(path):
    """Return the raw 512-byte UF2 blocks with their parsed header fields."""
    data = Path(path).read_bytes()
    expect(len(data) % 512 == 0, f"{path} is not a whole number of UF2 blocks")
    blocks = []
    for i in range(0, len(data), 512):
        raw = data[i : i + 512]
        m0, m1, flags, addr, size, _, _, family = struct.unpack("<8I", raw[:32])
        (m2,) = struct.unpack("<I", raw[508:])
        expect((m0, m1, m2) == UF2_MAGIC, f"bad UF2 magic in block {i // 512} of {path}")
        expect(size <= 476, f"oversized payload in block {i // 512} of {path}")
        blocks.append({"raw": raw, "flags": flags, "addr": addr, "size": size, "family": family})
    return blocks


def symbols(elf):
    table = {}
    for line in run("arm-none-eabi-nm", elf).splitlines():
        parts = line.split()
        if len(parts) == 3:
            table[parts[2]] = int(parts[0], 16)
    return table


def header_defines(path):
    defines = {}
    text = re.sub(r"/\*.*?\*/", "", Path(path).read_text(), flags=re.S)
    for line in text.splitlines():
        m = re.match(r"\s*#define\s+(\w+)\s+(.+?)\s*(//.*)?$", line)
        if m:
            defines.setdefault(m.group(1), m.group(2))
        m = re.match(r"\s*pico_board_cmake_set(?:_default)?\((\w+),\s*(.+)\)\s*$", line)
        if m:
            defines.setdefault(m.group(1), m.group(2))
    return defines


def as_int(value):
    value = value.strip("() u")
    m = re.fullmatch(r"(\d+)\s*\*\s*1024\s*\*\s*1024", value)
    if m:
        return int(m.group(1)) * 1024 * 1024
    return int(value, 0)


def identity(args, out):
    ref_elf = run("picotool", "info", "-a", args.reference / "tufty2350-reference.elf")
    ref_uf2 = run("picotool", "info", "-a", args.reference / "tufty2350-reference.uf2")
    release = run("picotool", "info", "-a", args.release)
    led = run("picotool", "info", "-a", args.led / "zenibaos.elf")
    for name, text in [("reference-elf", ref_elf), ("reference-uf2", ref_uf2), ("release-uf2", release), ("led-elf", led)]:
        (out / f"{name}.info").write_text(text)

    ref = info_fields(ref_uf2)
    expect(ref.get("name") == "MicroPython", "reference image name")
    expect(ref.get("target chip") == "RP2350", "reference target chip")
    expect(ref.get("image type") == "ARM Secure", "reference image type")
    expect(ref.get("pico_board") == "pimoroni_tufty2350", "reference board")
    expect(ref.get("sdk version") == "2.3.0", "reference SDK version")
    expect(ref.get("boot2_name") == "boot2_w25q080", "reference boot2")
    expect("0x10200000-0x10300000 (1024K): ROMFS" in ref_uf2, "ROMFS partition")
    expect("0x10300000-0x11000000 (13312K): MicroPython" in ref_uf2, "user partition")
    expect(info_fields(ref_elf).get("binary end") == ref.get("binary end"), "ELF and UF2 disagree")

    # Everything picotool reports, except the order of frozen module names,
    # matches the published image.
    def strip(text):
        text = text[text.index("Program Information") :]
        return re.sub(r" frozen modules:.*?\n(?! {10})", "", text, flags=re.S)

    if strip(ref_uf2) != strip(release):
        diff = difflib.unified_diff(strip(release).splitlines(True), strip(ref_uf2).splitlines(True), "release", "reference")
        fail("picotool info differs from the published v3.1.1 image\n" + "".join(diff))

    l = info_fields(led)
    expect(l.get("pico_board") == "zeniba_tufty2350", "LED board")
    expect(l.get("target chip") == ref["target chip"], "LED and reference target chips differ")
    expect(l.get("image type") == ref["image type"], "LED and reference image types differ")
    expect(l.get("boot2_name") == ref["boot2_name"], "LED and reference boot2 differ")
    return ref, l


def diff_digest(diffs):
    lines = "".join(f"{a:08x} {x:02x} {y:02x}\n" for a, x, y in diffs)
    return hashlib.sha256(lines.encode()).hexdigest()


def sections(elf):
    table = []
    for line in run("arm-none-eabi-readelf", "-SW", elf).splitlines():
        m = re.match(r"\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+([0-9a-f]{8})\s+[0-9a-f]+\s+([0-9a-f]+)\s+\S+\s+(\S*A\S*)", line)
        if m and int(m.group(2), 16):
            table.append((int(m.group(2), 16), int(m.group(3), 16), m.group(1)))
    return sorted(table)


def sized_symbols(elf):
    table = []
    for line in run("arm-none-eabi-nm", "-S", "-n", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            table.append((int(parts[0], 16), int(parts[1], 16), parts[3]))
    return sorted(table)


def locate(table, addr):
    i = bisect.bisect_right([t[0] for t in table], addr) - 1
    if i >= 0 and table[i][0] <= addr < table[i][0] + table[i][1]:
        return table[i][2]
    return None


def payload_diffs(ref_uf2, release_uf2):
    """Check block structure against the published image and return the
    differing payload bytes as (address, reference byte, published byte)."""
    ours, theirs = uf2_blocks(ref_uf2), uf2_blocks(release_uf2)
    expect(len(ours) == len(theirs), f"{len(ours)} UF2 blocks, the published image has {len(theirs)}")
    special = [i for i, b in enumerate(theirs) if b["addr"] == SPECIAL_BLOCK]
    expect(len(special) == 1 and theirs[special[0]]["family"] == ABSOLUTE_FAMILY, "published special block")
    diffs = []
    for i, (a, b) in enumerate(zip(ours, theirs)):
        where = f"block {i} at {b['addr']:#x}"
        if a["addr"] == SPECIAL_BLOCK or b["addr"] == SPECIAL_BLOCK:
            expect(a["raw"] == b["raw"], f"special block differs from the published image ({where})")
            continue
        # Header, padding and final magic must match. Only the payload may vary.
        end = 32 + b["size"]
        expect(a["raw"][:32] == b["raw"][:32], f"UF2 header differs ({where})")
        expect(a["raw"][end:] == b["raw"][end:], f"UF2 padding differs ({where})")
        expect(not b["flags"] & 1, f"published image has a not-main-flash block ({where})")
        if a["raw"][32:end] == b["raw"][32:end]:
            continue
        expect(FIRMWARE[0] <= b["addr"] and b["addr"] + b["size"] <= FIRMWARE[1],
               f"payload outside the firmware partition differs ({where})")
        diffs.extend(
            (b["addr"] + j, x, y) for j, (x, y) in enumerate(zip(a["raw"][32:end], b["raw"][32:end])) if x != y
        )
    return ours, theirs, diffs


def check_release(ref_uf2, release_uf2, elf):
    """Enforce the reviewed differences from the published image. Returns the
    report lines. Raises AuditError on any other difference."""
    ours, theirs, diffs = payload_diffs(ref_uf2, release_uf2)
    digest = diff_digest(diffs)
    secs, syms = sections(elf), sized_symbols(elf)
    by_section, text = {}, {}
    for addr, _, _ in diffs:
        sec = locate(secs, addr) or "outside any section"
        by_section[sec] = by_section.get(sec, 0) + 1
        if sec == ".text":
            name = locate(syms, addr) or f"{addr:#x}"
            text[name] = text.get(name, 0) + 1
    expect(text == EXPECTED_TEXT_DIFFS, f"changed code bytes {text}, reviewed {EXPECTED_TEXT_DIFFS}")
    expect(len(diffs) == EXPECTED_DIFF_BYTES and digest == EXPECTED_DIFF_SHA256,
           f"firmware payload differs from the reviewed set: {len(diffs)} bytes, sha256 {digest}; "
           f"reviewed {EXPECTED_DIFF_BYTES} bytes, sha256 {EXPECTED_DIFF_SHA256}")

    lines = [
        f"reference sha256: {hashlib.sha256(Path(ref_uf2).read_bytes()).hexdigest()}",
        f"published sha256: {hashlib.sha256(Path(release_uf2).read_bytes()).hexdigest()}",
        f"families: {' '.join(sorted({hex(b['family']) for b in ours + theirs}))}",
        f"blocks: {len(ours)}, headers, padding and magic identical",
        f"special block {SPECIAL_BLOCK:#x}: identical",
    ]
    changed = {b["addr"] for b, c in zip(ours, theirs) if b["raw"] != c["raw"]}
    for name, (lo, hi) in [("firmware", FIRMWARE), ("romfs", ROMFS)]:
        keys = [b["addr"] for b in ours if lo <= b["addr"] < hi]
        nbytes = sum(lo <= a < hi for a, _, _ in diffs)
        lines.append(f"{name}: {len(keys)} blocks, {len(changed & set(keys))} differ, {nbytes} bytes differ")
    lines.append(f"payload differences: {len(diffs)} bytes, sha256 {digest} (reviewed)")
    lines.extend(f"  {sec}: {n} bytes" for sec, n in sorted(by_section.items()))
    lines.append("code bytes that differ:")
    lines.extend(f"  {name}: {n} bytes" for name, n in sorted(text.items()))
    return lines


def compare_release(args, out):
    lines = check_release(args.reference / "tufty2350-reference.uf2", args.release, args.reference / "tufty2350-reference.elf")
    (out / "release-compare.txt").write_text("\n".join(lines) + "\n")


def mutate(src, dst, addr, change):
    """Copy a UF2 file and apply change(raw_block_bytearray, payload_offset)
    to the block whose payload holds addr."""
    data = bytearray(Path(src).read_bytes())
    for i in range(0, len(data), 512):
        base, size = struct.unpack("<II", data[i + 12 : i + 20])
        if base <= addr < base + size:
            block = data[i : i + 512]
            change(block, 32 + addr - base)
            data[i : i + 512] = block
            Path(dst).write_bytes(data)
            return
    fail(f"no block holds {addr:#x}")


def negative_tests(args, out):
    """Corrupt copies of the reference UF2 and confirm check_release rejects
    each one. Write which message rejected which corruption."""
    ref = args.reference / "tufty2350-reference.uf2"
    elf = args.reference / "tufty2350-reference.elf"
    _, theirs, diffs = payload_diffs(ref, args.release)
    stock = {}
    for b in theirs:
        stock.update({b["addr"] + j: v for j, v in enumerate(b["raw"][32 : 32 + b["size"]])})
    rv3028 = next(a for a, _, _ in diffs if locate(sized_symbols(elf), a) == "_ZN8pimoroni6RV302820set_to_compiler_timeEv")
    data_diff = next(a for a, _, _ in diffs if locate(sized_symbols(elf), a) == "mp_frozen_names")

    def flip(block, off):
        block[off] ^= 0xFF

    def revert(addr):
        return lambda block, off: block.__setitem__(off, stock[addr])

    def header_flags(block, off):
        block[8] ^= 0x01

    def padding(block, off):
        block[500] ^= 0xFF

    def special_tail(block, off):
        block[504] ^= 0x01

    cases = [
        ("firmware payload byte 0x10010000", 0x10010000, flip),
        ("special block payload byte 0x10ffff00", SPECIAL_BLOCK, flip),
        ("special block header flags", SPECIAL_BLOCK, header_flags),
        ("special block padding byte 500", SPECIAL_BLOCK, padding),
        ("special block byte 504", SPECIAL_BLOCK, special_tail),
        ("firmware block header flags at 0x10010000", 0x10010000, header_flags),
        ("firmware block padding at 0x10010000", 0x10010000, padding),
        ("ROMFS payload byte 0x10200000", ROMFS[0], flip),
        (f"RV3028 immediate byte {rv3028:#x} set to a third value", rv3028, flip),
        (f"RV3028 immediate byte {rv3028:#x} reverted to the published value", rv3028, revert(rv3028)),
        (f"mp_frozen_names byte {data_diff:#x} set to a third value", data_diff, flip),
    ]
    lines = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, addr, change in cases:
            bad = Path(tmp) / "mutated.uf2"
            mutate(ref, bad, addr, change)
            try:
                check_release(bad, args.release, elf)
            except AuditError as e:
                lines.append(f"rejected: {name}\n  {e}")
                continue
            fail(f"corrupted image accepted: {name}")
    (out / "negative-tests.txt").write_text("\n".join(lines) + "\n")


def abi(args, out):
    report = []
    attrs = {}
    for name, elf in [("reference", args.reference / "tufty2350-reference.elf"), ("led", args.led / "zenibaos.elf")]:
        header = run("arm-none-eabi-readelf", "-h", elf)
        tags = run("arm-none-eabi-readelf", "-A", elf)
        flags = re.search(r"Flags:\s+(.*)", header).group(1)
        parsed = dict(re.findall(r"^\s+(Tag_\w+): (.*)$", tags, flags=re.M))
        attrs[name] = (flags, parsed)
        report.append(f"[{name}] {elf.name}\nFlags: {flags}\n{tags.strip()}\n")
    (out / "abi.txt").write_text("\n".join(report))

    ref_flags, ref = attrs["reference"]
    led_flags, led = attrs["led"]
    for tag in ["Tag_CPU_arch", "Tag_CPU_arch_profile", "Tag_FP_arch", "Tag_ABI_enum_size", "Tag_ABI_PCS_wchar_t"]:
        expect(ref.get(tag) == led.get(tag), f"{tag} differs between reference and LED build")
    expect(ref["Tag_CPU_arch"] == "v8-M.mainline", "reference CPU architecture")
    # The stock image passes floating-point arguments in core registers. The
    # LED build and Rust's eabihf target pass them in VFP registers.
    expect("soft-float ABI" in ref_flags and "Tag_ABI_VFP_args" not in ref, "reference float ABI changed")
    expect("hard-float ABI" in led_flags and led.get("Tag_ABI_VFP_args") == "VFP registers", "LED float ABI changed")


def memory(args, out, ref_info, led_info):
    lines = []
    for name, elf, info in [
        ("reference", args.reference / "tufty2350-reference.elf", ref_info),
        ("led", args.led / "zenibaos.elf", led_info),
    ]:
        sym = symbols(elf)
        flash_end = int(info["binary end"], 16)
        static_end = sym["__bss_end__"]
        lines.append(f"[{name}]")
        lines.append(f"flash image: {flash_end - FIRMWARE[0]} bytes, ends {flash_end:#x}")
        lines.append(f"static SRAM: {static_end - 0x20000000} bytes, ends {static_end:#x}")
        for s in ["__data_start__", "__bss_end__", "__HeapLimit", "__StackLimit", "__GcHeapStart", "__GcHeapEnd",
                  "__StackBottom", "__StackOneTop", "__StackTop"]:
            if s in sym:
                lines.append(f"{s}: {sym[s]:#x}")
        sizes = run("arm-none-eabi-size", "-A", elf)
        lines.extend(l for l in sizes.splitlines() if l.startswith(".") and not l.startswith(".debug"))
        lines.append("")
        expect(flash_end <= FIRMWARE[1], f"{name} image overruns the 2 MiB firmware partition")
        expect(sym["__StackTop"] == SRAM_END, f"{name} stack top")

    ref = symbols(args.reference / "tufty2350-reference.elf")
    nm = run("arm-none-eabi-nm", "-S", "--size-sort", args.reference / "tufty2350-reference.elf")
    large = [
        l
        for l in nm.splitlines()
        if l.split()[0].startswith("200") and l.split()[2] in "bBdD" and int(l.split()[1], 16) >= 4096
    ]
    lines.append("[reference] SRAM objects of 4 KiB or more")
    lines.extend(large)
    (out / "memory.txt").write_text("\n".join(lines) + "\n")
    expect(any(l.endswith("_ZN8pimoroni11framebufferE") and int(l.split()[1], 16) == 320 * 240 * 4 for l in large),
           "320 x 240 RGBA8888 framebuffer")
    expect(ref["__flash_binary_end"] - FIRMWARE[0] > 0, "flash end symbol")


def peripherals(args, out):
    sym = symbols(args.reference / "tufty2350-reference.elf")
    needed = {
        "cyw43_spi_init": "CYW43 gSPI over PIO",
        "pio_claim_free_sm_and_add_program_for_gpio_range": "radio PIO claimed by GPIO range",
        "pio_claim_unused_sm": "display PIO state machine",
        "dma_claim_unused_channel": "dynamic DMA channels",
        "multicore_launch_core1_with_stack": "PicoVector core 1 worker",
        "mp_module_st7789_globals": "st7789 module",
        "btstack_run_loop_init": "BTstack",
        "cyw43_state": "CYW43 driver state",
        "cyw43_irq_init": "GPIO24 host-wake handler on IO_IRQ_BANK0",
        "cyw43_post_poll_hook": "re-enables the GPIO24 level-high interrupt after cyw43_poll",
        "gpio_add_raw_irq_handler_with_order_priority_masked64": "shared IO_IRQ_BANK0 handler registration",
    }
    lines = []
    for name, why in needed.items():
        expect(name in sym, f"missing symbol {name} ({why})")
        lines.append(f"{name}: {sym[name]:#x}  {why}")
    (out / "peripherals.txt").write_text("\n".join(lines) + "\n")


def pins(args, out):
    vendor = header_defines(args.vendor_header)
    led = header_defines(args.led_header)
    expect(as_int(led["PICO_FLASH_SIZE_BYTES"]) == as_int(vendor["PICO_FLASH_SIZE_BYTES"]), "flash size")
    expect(led["PICO_BOOT_STAGE2_CHOOSE_W25Q080"] == vendor["PICO_BOOT_STAGE2_CHOOSE_W25Q080"], "boot2 choice")
    expect(as_int(led["ZENIBA_REAR_LED_PIN"]) == as_int(vendor["BW_LED_0"]), "rear LED pin")
    expect(led["PICO_RP2350A"] == "0" and "PICO_RP2350A" not in vendor, "RP2350B package")
    cmake = Path(args.vendor_cmake).read_text()
    expect(re.search(r"set\(PICO_NUM_GPIOS 48\)", cmake), "vendor GPIO count")
    expect(as_int(vendor["SYS_CLK_HZ"]) == 250_000_000, "vendor system clock")
    expect(as_int(vendor["CYW43_DEFAULT_PIN_WL_HOST_WAKE"]) == 24, "radio host-wake GPIO")
    rows = [f"{k} = {v}" for k, v in vendor.items() if k.startswith(("BW_", "CYW43_", "PICO_PSRAM", "PICO_FLASH", "PICO_DEFAULT_I2C", "SYS_CLK", "PLL_SYS"))]
    rows += ["", "[led]"] + [f"{k} = {v}" for k, v in led.items()]
    (out / "pins.txt").write_text("[vendor]\n" + "\n".join(rows) + "\n")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--release", type=Path, required=True)
    p.add_argument("--led", type=Path, required=True)
    p.add_argument("--vendor-header", type=Path, required=True)
    p.add_argument("--vendor-cmake", type=Path, required=True)
    p.add_argument("--led-header", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    ref_info, led_info = identity(args, args.out)
    compare_release(args, args.out)
    negative_tests(args, args.out)
    abi(args, args.out)
    memory(args, args.out, ref_info, led_info)
    peripherals(args, args.out)
    pins(args, args.out)
    for f in sorted(args.out.iterdir()):
        print(f"== {f.name}")
        print(f.read_text())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except AuditError as e:
        sys.exit(f"audit: {e}")
