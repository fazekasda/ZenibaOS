#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Audit the rebuilt Tufty 3.1.1 reference image against the published image
and the ZenibaOS LED build.

Each section writes a plain-text report to the output directory and raises on
any fact that differs from what docs/reference-build.md records. Change the
expectations here and in that document together.
"""

import argparse
import difflib
import re
import struct
import subprocess
import sys
from pathlib import Path

ROMFS = (0x10200000, 0x10300000)
FIRMWARE = (0x10000000, 0x10200000)
SRAM_END = 0x20082000  # 520 KiB including the two 4 KiB scratch banks


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def fail(msg):
    raise SystemExit(f"audit: {msg}")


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
    data = Path(path).read_bytes()
    blocks = {}
    for i in range(0, len(data), 512):
        _, _, flags, addr, size, _, _, family = struct.unpack("<8I", data[i : i + 32])
        if flags & 1:  # not main flash
            continue
        blocks[addr] = (family, data[i + 32 : i + 32 + size])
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


def compare_release(args, out):
    ours, theirs = uf2_blocks(args.reference / "tufty2350-reference.uf2"), uf2_blocks(args.release)
    expect(ours.keys() == theirs.keys(), "UF2 block addresses differ from the published image")
    families = sorted({f for f, _ in ours.values()} | {f for f, _ in theirs.values()})
    lines = [f"families: {' '.join(hex(f) for f in families)}"]
    for name, (lo, hi) in [("firmware", FIRMWARE), ("romfs", ROMFS)]:
        keys = [k for k in ours if lo <= k < hi]
        blocks = sum(ours[k] != theirs[k] for k in keys)
        nbytes = sum(a != b for k in keys for a, b in zip(ours[k][1], theirs[k][1]))
        lines.append(f"{name}: {len(keys)} blocks, {blocks} differ, {nbytes} bytes differ")
        if name == "romfs":
            expect(blocks == 0, "ROMFS differs from the published image")
    (out / "release-compare.txt").write_text("\n".join(lines) + "\n")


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
    abi(args, args.out)
    memory(args, args.out, ref_info, led_info)
    peripherals(args, args.out)
    pins(args, args.out)
    for f in sorted(args.out.iterdir()):
        print(f"== {f.name}")
        print(f.read_text())


if __name__ == "__main__":
    sys.exit(main())
