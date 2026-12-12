#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS P08 lifecycle image.

Inspects the built ELF, UF2, link map and disassembly without running them,
compares them with the P07 image they extend, and writes a report to --out.
Any failed expectation exits non-zero. docs/lifecycle-gate.md explains each
check. The ELF helpers come from the P07 audit (--p07-audit).
"""

import argparse
import hashlib
import importlib.util
import os
import re
import sys

ROMFS_START = 0x10200000
FLASH_BASE = 0x10000000
UF2_MAGIC = (0x0A324655, 0x9E5D5157, 0x0AB16F30)
UF2_FLAG_FAMILY = 0x00002000
RP2350_ARM_S_FAMILY = 0xE48BFF59
E10_FAMILY = 0xE48BFF57
E10_ADDR = 0x10FFFF00
SOFT_FLOAT_FLAGS = 0x5000200
FRAMEBUFFER_BYTES = 160 * 120 * 2

P08_SYMBOLS = (
    # P02 board services and their binding
    "zeniba_board_user_cmodule",
    "zb_display_init",
    "zb_display_present",
    "display_dma_irq",
    "zb_input_init",
    "zb_input_poll",
    "input_gpio_irq",
    "zb_rtc_init",
    "zb_rtc_read",
    "zb_rtc_set",
    "zb_rtc_sync_clock",
    "zb_diag_collect",
    # Home through the supervisor
    "zeniba_sv_press_home",
    "zeniba_sv_take_home",
)
EARLIER_SYMBOLS = (
    "zeniba_net_user_cmodule",
    "zn_dns_start",
    "zeniba_import",
    "zo_signal",
    "zo_open",
    "__wrap_gc_collect",
    "__wrap_mp_thread_create",
    "zeniba_soft_reset_begin",
    "zeniba_vm_ready",
)
# S01: the guest IPC module and its table, in the shared runtime.
IPC_SYMBOLS = (
    "zeniba_ipc_module",
    "zi_deliver",
    "zi_poll",
    "zi_stop_slot",
    "zi_encode",
    "zi_decode",
    "zi_reserve",
    "zi_commit",
    "zi_take_request",
    "zi_reply",
    "zi_take_result",
)
# zeniba_ipc.h: ZI_RECORDS records of 36 header bytes and ZI_MSG_MAX payload
# bytes, and one 32-byte registration per slot.
IPC_RECORDS = 8
IPC_MSG_MAX = 512
IPC_RECORDS_BYTES = IPC_RECORDS * (36 + IPC_MSG_MAX)
FROZEN = (
    "zeniba_p08.py",
    "zeniba_p08_apps.py",
    "zeniba_p08_trace.py",
    "zeniba_p05.py",
    "zeniba_net.py",
    "zeniba_net_device.py",
    "boot.py",
    "main.py",
)
# The vendor display class and its MicroPython binding drive the same PIO,
# DMA and pins as the board services. Neither may be linked.
FORBIDDEN = (re.compile(r"_ZN8pimoroni6ST7789"), re.compile(r"^st7789_"), re.compile(r"ST7789_type"))
# The pio header generates this one, from the same pinned .pio file.
FORBIDDEN_ALLOWED = ("st7789_parallel_program", "st7789_parallel_program_get_default_config",
                     "st7789_parallel_program_instructions")


def load_p07(path):
    spec = importlib.util.spec_from_file_location("p07_audit", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def uf2_ranges(data, expect):
    ranges = []
    expect(len(data) % 512 == 0 and len(data) > 0, "UF2 is whole 512-byte blocks")
    for off in range(0, len(data) - 511, 512):
        m0, m1, flags, addr, size, _bn, _nb, family = (
            int.from_bytes(data[off + 4 * k : off + 4 * k + 4], "little") for k in range(8))
        mend = int.from_bytes(data[off + 508 : off + 512], "little")
        if (m0, m1, mend) != UF2_MAGIC or not flags & UF2_FLAG_FAMILY:
            expect(False, "UF2 block %d has magic and family" % (off // 512))
            return ranges
        if ranges and ranges[-1][0] == family and ranges[-1][2] == addr:
            ranges[-1][2] = addr + size
        else:
            ranges.append([family, addr, addr + size])
    return ranges


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--p07", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_p07(a.p07_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-p08-lifecycle")
    p07 = os.path.join(a.p07, "zenibaos-p07-experiment")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf = base + ".elf"

    with open(base + ".uf2", "rb") as f:
        uf2 = f.read()
    digest = hashlib.sha256(uf2).hexdigest()
    info = run("picotool", "info", "-a", base + ".uf2")
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-p08" in info, "UF2 version string names the P08 image")
    m = re.search(r"^ binary end:\s+(0x[0-9a-f]+)", info, re.M)
    expect(m is not None and int(m.group(1), 16) < ROMFS_START,
           "binary ends below the ROMFS partition (%s)" % (m and m.group(1)))
    ranges = uf2_ranges(uf2, expect)
    e10 = [r for r in ranges if r[0] == E10_FAMILY]
    code = [r for r in ranges if r[0] != E10_FAMILY]
    expect(e10 == [[E10_FAMILY, E10_ADDR, E10_ADDR + 256]], "only the RP2350-E10 block outside the firmware range")
    expect(len(code) == 1 and code[0][0] == RP2350_ARM_S_FAMILY and code[0][1] == FLASH_BASE
           and code[0][2] <= ROMFS_START,
           "one RP2350 ARM Secure range from 0x10000000 below ROMFS, so ROMFS, FAT and LittleFS stay (%s)"
           % ["%#x-%#x" % (r[1], r[2]) for r in code])
    with open(os.path.join(a.out, "uf2-layout.txt"), "w") as f:
        f.write("sha256 %s\n" % digest)
        for fam, start, end in ranges:
            f.write("family %#010x: %#010x-%#010x (%d bytes)\n" % (fam, start, end, end - start))

    expect(aud.elf_flags(elf) == SOFT_FLOAT_FLAGS == aud.elf_flags(p07 + ".elf"),
           "soft-float ELF flags 0x%x, as in P07" % (aud.elf_flags(elf) or 0))

    syms = aud.symbols(elf)
    for s in P08_SYMBOLS + EARLIER_SYMBOLS + IPC_SYMBOLS:
        expect(s in syms, "symbol %s is linked" % s)
    # The IPC records are static SRAM of the documented size.
    sized = {}
    for line in run("arm-none-eabi-nm", "-S", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            sized[parts[3]] = (int(parts[0], 16), int(parts[1], 16), parts[2])
    rec = sized.get("zi_records")
    expect(rec is not None and rec[2] in "bB" and 0x20000000 <= rec[0] < 0x20082000,
           "IPC records are static SRAM (.bss) (%s)" % (rec,))
    expect(rec is not None and rec[1] == IPC_RECORDS_BYTES,
           "IPC records are %d bytes, %d records of %d payload bytes (%s)" % (
               IPC_RECORDS_BYTES, IPC_RECORDS, IPC_MSG_MAX, rec and rec[1]))
    bad = sorted(s for s in syms if any(r.search(s) for r in FORBIDDEN) and s not in FORBIDDEN_ALLOWED)
    expect(not bad, "vendor st7789 driver and binding are not linked (%s)" % bad[:5])
    p07_syms = aud.symbols(p07 + ".elf")
    expect(any(r.search(s) for s in p07_syms for r in FORBIDDEN[:1]),
           "the P07 image still links the vendor st7789 driver (comparison point)")

    with open(elf, "rb") as f:
        blob = f.read()
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    expect(b"ZenibaOS P08 lifecycle" in blob, "board name identifies the P08 image")
    expect(b"ZenibaOS P07 experiment" not in blob, "no leftover P07 board name")
    expect(b"_zeniba_board\0" in blob, "module name _zeniba_board is in the image")
    expect(b"zeniba_ipc\0" in blob, "module name zeniba_ipc is in the image")

    xr = aud.xrefs(base + ".elf.map")
    for sym in ("zb_display_init", "zb_input_init", "zb_rtc_init", "zb_input_poll", "zb_display_present",
                "zb_power_usb", "zb_power_light", "zb_power_battery", "zb_lights_set", "zb_lights_reset"):
        users = [os.path.basename(u) for u in xr.get(sym, [])[1:]]
        expect(users and all(u == "modzeniba_board.c.o" for u in users),
               "only the binding calls %s (%s)" % (sym, ", ".join(users)))
    for sym in ("zi_poll", "zi_deliver", "zi_stop_slot", "zi_reset"):
        users = [os.path.basename(u) for u in xr.get(sym, [])[1:]]
        expect(users == ["zeniba_runtime.c.o"], "only the adapter calls %s (%s)" % (sym, ", ".join(users)))
    for sym in ("zeniba_sv_press_home", "zeniba_sv_take_home"):
        users = [os.path.basename(u) for u in xr.get(sym, [])[1:]]
        expect(users == ["zeniba_runtime.c.o"], "only the adapter calls %s (%s)" % (sym, ", ".join(users)))
    users = [os.path.basename(u) for u in xr.get("__wrap_gc_collect", [])[1:]]
    expect("gc.c.o" in users and "modgc.c.o" in users, "gc.c and modgc.c still reach __wrap_gc_collect")
    expect(not xr.get("gc_collect", [None])[1:], "nothing references the port's gc_collect")
    fb = syms.get("framebuffer")
    expect(fb is not None and fb[1] in "bB", "the display framebuffer is static SRAM (.bss)")

    # The runtime, the loader, the network module and main() are the P07
    # ones, instruction for instruction (addresses and qstr numbers aside).
    # P08's qstrs shift two loads whose encoding depends on the number:
    # MP_QSTR___path__ in zeniba_import (as in the P07 audit) and
    # MP_QSTR___del__ in finalise_pending, 874 (movw) in P07 and 876 (mov.w)
    # in P08. Both are compared by name, and each must occur in both images.
    aud.QSTR_LOADS = dict(aud.QSTR_LOADS, finalise_pending=("__del__", "mp_load_method_maybe"))
    names = {n for n, _ in aud.QSTR_LOADS.values()}
    my_q, their_q = aud.qstr_numbers(elf, names), aud.qstr_numbers(p07 + ".elf", names)
    for n in sorted(names):
        expect(n in my_q and n in their_q, "qstr %s found once in both images (P07 %s, P08 %s)" % (
            n, their_q.get(n), my_q.get(n)))
    my_loads, their_loads = {}, {}
    mine = aud.functions(base + ".dis", aud.P04_FUNCTION, my_q, my_loads)
    theirs = aud.functions(p07 + ".dis", aud.P04_FUNCTION, their_q, their_loads)
    for fn, (n, callee) in sorted(aud.QSTR_LOADS.items()):
        expect(my_loads.get(fn, 0) >= 1 and my_loads.get(fn) == their_loads.get(fn),
               "%s loads qstr %s for %s in both images, compared by name (P07 %s, P08 %s)" % (
                   fn, n, callee, their_loads.get(fn), my_loads.get(fn)))
    expect(len(theirs) >= 40, "found %d adapter functions to compare" % len(theirs))
    expect(sorted(mine) == sorted(theirs), "same adapter functions in P07 and P08 (missing %s, extra %s)" % (
        sorted(set(theirs) - set(mine)), sorted(set(mine) - set(theirs))))
    differ = [n for n in theirs if n in mine and mine[n] != theirs[n]]
    expect(not differ, "adapter functions and main() have identical normalized instructions (differ: %s)" % differ)

    # Memory: SRAM and flash compared with P07.
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(p07 + ".elf")
    lines = ["image sha256 %s" % digest]
    for sec in (".text", ".rodata", ".data", ".bss", ".ram_vector_table", ".uninitialized_data"):
        if sec in mine_s or sec in theirs_s:
            m_ = mine_s.get(sec, (0, 0))[1]
            t_ = theirs_s.get(sec, (0, 0))[1]
            lines.append("%-22s p07=%8d p08=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    # The vendor driver's framebuffer is in .uninitialized_data.
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_p07 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM (.data + .bss + .uninitialized_data): p07=%d p08=%d delta=%+d" % (
        static_p07, static, static - static_p07))
    lines.append("ipc records (.bss): %d bytes, %d records, %d-byte messages" % (
        rec[1] if rec else 0, IPC_RECORDS, IPC_MSG_MAX))
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    # The vendor driver's 300 KiB RGBA framebuffer goes, a 38,400-byte RGB565
    # one and two line buffers come.
    expect(static < static_p07 - 200 * 1024,
           "P08 frees the vendor framebuffer: static SRAM %d < P07 %d - 200 KiB" % (static, static_p07))

    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(aud.report) + "\n")
    print("image sha256 %s" % digest)
    if aud.failures:
        print("%d check(s) failed" % len(aud.failures), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
