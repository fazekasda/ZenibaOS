#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Audit the board-services bench image.

Checks the facts docs/board-services.md states about the image: identity, ABI,
the vendor PIO program, which drivers are linked, and the SRAM budget. Writes
plain-text reports to --out and exits non-zero on any mismatch.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

SRAM_BASE = 0x20000000
SRAM_END = 0x20082000
# st7789_parallel.pio at tufty2350 v3.1.1, side-set 1:
#   out pins, 8  side 0  -> 0x6008
#   nop          side 1  -> 0xb042 (mov y, y with the side-set bit)
VENDOR_PIO = [0x6008, 0xB042]
FRAMEBUFFER_BYTES = 160 * 120 * 2
LINEBUF_BYTES = 2 * 480 * 2
# Static SRAM budget for the services plus SDK, USB stdio and the test app.
# The reference image uses 486,720 bytes, mostly a 300 KiB RGBA framebuffer.
STATIC_SRAM_LIMIT = 64 * 1024

REQUIRED_SYMBOLS = [
    # board services
    "zb_display_init", "zb_display_present", "display_dma_irq", "display_te_irq",
    "zb_display_sample", "zb_input_init", "zb_input_poll", "input_gpio_irq", "zb_debounce_edge",
    "zb_rtc_init", "zb_rtc_read", "zb_rtc_set", "zb_rtc_bus_set", "zb_stack_scan",
    "zb_diag_collect", "zb_diag_psram_test", "zb_clockface_render",
    # pinned vendor drivers
    "_ZN8pimoroni3I2C4initEv",
    "_ZN8pimoroni9PCF85063A4initEv",
    # SDK pieces the services depend on
    "runtime_init_setup_psram", "irq_add_shared_handler", "gpio_add_raw_irq_handler_masked",
]
# The vendor MicroPython display class must not be linked next to ours. The
# vendor RTC time calls use unbounded blocking I2C and drop errors.
FORBIDDEN_SYMBOL_PATTERNS = [
    r"_ZN8pimoroni6ST7789", r"mp_event_handle_nowait",
    r"_ZN8pimoroni9PCF85063A12set_datetime", r"_ZN8pimoroni9PCF85063A12get_datetime",
]


class AuditError(Exception):
    pass


def expect(cond, msg):
    if not cond:
        raise AuditError(msg)


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def info_fields(text):
    fields = {}
    for line in text.splitlines():
        m = re.match(r"^ (\S[^:]*):\s+(.*)$", line)
        if m:
            fields.setdefault(m.group(1).strip(), m.group(2).strip())
    return fields


def symbols(elf):
    table = {}
    for line in run("arm-none-eabi-nm", "-S", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            addr, size, kind, name = parts
            table[name] = (int(addr, 16), int(size, 16), kind)
        elif len(parts) == 3:
            addr, kind, name = parts
            table[name] = (int(addr, 16), 0, kind)
    return table


def identity(fw, out):
    report = []
    for name in ("zenibaos-boardtest.elf", "zenibaos-boardtest.uf2"):
        text = run("picotool", "info", "-a", fw / name)
        (out / f"{name}-info.txt").write_text(text)
        f = info_fields(text)
        expect(f.get("name") == "ZenibaOS board services test", f"{name}: name {f.get('name')}")
        expect(f.get("target chip") == "RP2350", f"{name}: target chip {f.get('target chip')}")
        expect(f.get("pico_board") == "pimoroni_tufty2350", f"{name}: board {f.get('pico_board')}")
        expect(f.get("sdk version") == "2.3.0", f"{name}: sdk {f.get('sdk version')}")
        expect(f.get("boot2_name") == "boot2_w25q080", f"{name}: boot2 {f.get('boot2_name')}")
        expect("USB stdin / stdout" in f.get("features", ""), f"{name}: no USB stdio")
        report.append(f"{name}: board={f['pico_board']} chip={f['target chip']} sdk={f['sdk version']} "
                      f"binary_end={f.get('binary end')}")
    return report


def abi(elf, out):
    header = run("arm-none-eabi-readelf", "-h", elf)
    attrs = run("arm-none-eabi-readelf", "-A", elf)
    (out / "abi.txt").write_text(header + attrs)
    flags = re.search(r"Flags:\s+(0x[0-9a-f]+)", header).group(1)
    # Same calling convention as the reference MicroPython image (soft-float
    # ABI with the FPU enabled), so the drivers link into it unchanged.
    expect(flags == "0x5000200", f"ELF flags {flags}, expected soft-float ABI 0x5000200")
    expect("Tag_ABI_VFP_args" not in attrs, "image uses the VFP calling convention")
    return [f"ELF flags {flags}: soft-float ABI, matches the reference image"]


def pio_program(elf, syms):
    addr, size, _ = syms["st7789_parallel_program_instructions"]
    expect(size == 2 * len(VENDOR_PIO), f"PIO program is {size} bytes")
    dump = run("arm-none-eabi-objdump", "-s", f"--start-address={addr:#x}",
               f"--stop-address={addr + size:#x}", elf)
    hexwords = re.findall(r"^\s*[0-9a-f]+ ([0-9a-f ]+?)\s{2}", dump, re.M)
    data = bytes.fromhex("".join(hexwords).replace(" ", ""))
    words = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
    expect(words == VENDOR_PIO, f"PIO program {[hex(w) for w in words]} differs from the vendor program")
    return [f"st7789_parallel PIO program: {' '.join(f'{w:#06x}' for w in words)} (vendor v3.1.1)"]


def linked(syms, out):
    missing = [s for s in REQUIRED_SYMBOLS if s not in syms]
    expect(not missing, f"missing symbols: {missing}")
    for pat in FORBIDDEN_SYMBOL_PATTERNS:
        hits = [s for s in syms if re.search(pat, s)]
        expect(not hits, f"forbidden symbols linked: {hits}")
    (out / "symbols.txt").write_text("\n".join(sorted(REQUIRED_SYMBOLS)) + "\n")
    return [f"{len(REQUIRED_SYMBOLS)} required symbols linked, vendor ST7789 class and RTC time calls absent"]


def memory(syms, out):
    bss_end = syms["__bss_end__"][0]
    stack_bottom = syms["__StackBottom"][0]
    stack_top = syms["__StackTop"][0]
    static = bss_end - SRAM_BASE
    fb = syms["framebuffer"][1]
    lb = syms["linebuf"][1]
    expect(fb == FRAMEBUFFER_BYTES, f"framebuffer is {fb} bytes")
    expect(lb == LINEBUF_BYTES, f"linebuf is {lb} bytes")
    expect(static <= STATIC_SRAM_LIMIT, f"static SRAM {static} exceeds {STATIC_SRAM_LIMIT}")
    expect(stack_top == SRAM_END, f"stack top {stack_top:#x}")

    big = sorted(((size, name, addr) for name, (addr, size, _) in syms.items()
                  if SRAM_BASE <= addr < SRAM_END and size >= 512), reverse=True)
    lines = [
        f"static SRAM (data+bss): {static} bytes, ends {bss_end:#010x}",
        f"framebuffer 160x120 RGB565: {fb} bytes; line buffers 2 x 960: {lb} bytes",
        f"core 0 stack: {stack_bottom:#010x}-{stack_top:#010x} ({stack_top - stack_bottom} bytes reserved)",
        "SRAM objects of 512 bytes or more:",
    ] + [f"  {size:7d} {addr:#010x} {name}" for size, name, addr in big]
    (out / "memory.txt").write_text("\n".join(lines) + "\n")
    return lines[:3]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--firmware", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    elf = args.firmware / "zenibaos-boardtest.elf"
    syms = symbols(elf)
    summary = []
    try:
        summary += identity(args.firmware, args.out)
        summary += abi(elf, args.out)
        summary += pio_program(elf, syms)
        summary += linked(syms, args.out)
        summary += memory(syms, args.out)
    except AuditError as e:
        print(f"board-services audit failed: {e}", file=sys.stderr)
        return 1
    (args.out / "summary.txt").write_text("\n".join(summary) + "\n")
    print("\n".join(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
