#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS P04 experiment image.

Inspects the built ELF, UF2, link map and Rust object without running them,
compares them with the Tufty 3.1.1 reference ELF, and writes a report to
--out. Any failed expectation exits non-zero. docs/threaded-vm.md explains
each check.
"""

import argparse
import os
import re
import struct
import subprocess
import sys

# Firmware must end before the vendor ROMFS partition at 0x10200000.
ROMFS_START = 0x10200000
SRAM_START = 0x20000000
SRAM_END = 0x20082000
# ELF e_flags: EABI version 5 plus EF_ARM_ABI_FLOAT_SOFT, as in the reference.
SOFT_FLOAT_FLAGS = 0x5000200
EF_ARM_ABI_FLOAT_HARD = 0x400
ABSOLUTE_FAMILY = 0xE48BFF57
RUST_LIB = "share/zenibaos/libzenibaos-thumbv8m.main-none-eabi.a"


def run(*cmd):
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


failures = []


def expect(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


def symbols(elf):
    table = {}
    for line in run("arm-none-eabi-nm", "-S", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            table[parts[3]] = (int(parts[0], 16), int(parts[1], 16), parts[2])
        elif len(parts) == 3:
            table[parts[2]] = (int(parts[0], 16), 0, parts[1])
    return table


def has_symbol(table, fragment):
    return any(fragment in name for name in table)


def elf_flags(path):
    text = run("arm-none-eabi-readelf", "-h", path)
    return [int(m, 16) for m in re.findall(r"Flags:\s+(0x[0-9a-f]+)", text)]


def attributes(path):
    return run("arm-none-eabi-readelf", "-A", path)


def uf2_addresses(path):
    with open(path, "rb") as f:
        data = f.read()
    addrs, e10 = [], []
    for off in range(0, len(data), 512):
        magic0, magic1, flags, addr = struct.unpack_from("<IIII", data, off)
        family = struct.unpack_from("<I", data, off + 28)[0]
        # Flag 1 marks a block the device must not write.
        if magic0 != 0x0A324655 or magic1 != 0x9E5D5157 or flags & 1:
            continue
        if family == ABSOLUTE_FAMILY:
            # picotool's RP2350-E10 workaround block, also block 0 of the
            # vendor release image (docs/reference-build.md).
            e10.append(addr)
        else:
            addrs.append(addr)
    return addrs, e10


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--experiment", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out)
    elf = os.path.join(a.experiment, "zenibaos-p04-experiment.elf")
    uf2 = os.path.join(a.experiment, "zenibaos-p04-experiment.uf2")
    lib = os.path.join(a.experiment, RUST_LIB)
    ref_elf = os.path.join(a.reference, "tufty2350-reference.elf")
    report = {}

    # Image identity and layout.
    info = run("picotool", "info", "-a", uf2)
    report["picotool.txt"] = info
    expect(re.search(r"^ target chip:\s+RP2350$", info, re.M) is not None, "UF2 targets RP2350")
    expect(
        re.search(r"^ pico_board:\s+pimoroni_tufty2350$", info, re.M) is not None,
        "UF2 uses the vendor board",
    )
    expect("zenibaos-p04" in info, "UF2 version string names the P04 experiment")
    m = re.search(r"^ binary end:\s+(0x[0-9a-f]+)", info, re.M)
    end = int(m.group(1), 16) if m else None
    expect(
        end is not None and end < ROMFS_START,
        "binary ends below the ROMFS partition (%s)" % (m and m.group(1)),
    )
    addrs, e10 = uf2_addresses(uf2)
    expect(e10 == [0x10FFFF00], "only the vendor's E10 workaround block uses the absolute family")
    expect(
        len(addrs) > 0 and max(addrs) < ROMFS_START,
        "UF2 writes only below 0x%08x, so ROMFS and user files stay (%d blocks, last 0x%08x)"
        % (ROMFS_START, len(addrs), max(addrs) if addrs else 0),
    )

    # Float ABI. The reference is soft-float. The Rust object must carry no
    # VFP-register calling convention and no float ABI flag of its own.
    abi = []
    ref_flags = elf_flags(ref_elf)
    exp_flags = elf_flags(elf)
    abi.append("reference ELF flags %s" % [hex(f) for f in ref_flags])
    abi.append("experiment ELF flags %s" % [hex(f) for f in exp_flags])
    expect(ref_flags == [SOFT_FLOAT_FLAGS], "reference ELF is soft-float ABI")
    expect(exp_flags == [SOFT_FLOAT_FLAGS], "experiment ELF is soft-float ABI like the reference")
    exp_attr = attributes(elf)
    abi.append(exp_attr)
    expect(
        "Tag_ABI_VFP_args: VFP registers" not in exp_attr,
        "experiment ELF passes floats in core registers",
    )
    expect("Tag_FP_arch" in exp_attr, "experiment ELF still uses the FPU")
    lib_flags = elf_flags(lib)
    abi.append("Rust object flags %s" % sorted({hex(f) for f in lib_flags}))
    expect(len(lib_flags) == 1, "Rust supervisor is one partially linked object")
    expect(
        all(f & EF_ARM_ABI_FLOAT_HARD == 0 for f in lib_flags),
        "Rust object does not use the hard-float ABI",
    )
    lib_attr = attributes(lib)
    abi.append(lib_attr)
    expect("VFP registers" not in lib_attr, "Rust object passes no floats in VFP registers")
    expect("Tag_CPU_arch: v8-M.mainline" in lib_attr, "Rust object targets v8-M mainline")
    report["abi.txt"] = "\n".join(abi)

    # The Rust object exports only the supervisor's C functions and leaves
    # nothing for the C libraries to resolve.
    exports = sorted(
        line.split()[-1]
        for line in run("arm-none-eabi-nm", "-g", "--defined-only", lib).splitlines()
        if line and not line.endswith(":")
    )
    undefined = [line.split()[-1] for line in run("arm-none-eabi-nm", "-u", lib).splitlines() if line.strip() and not line.endswith(":")]
    expect(
        exports and all(name.startswith("zeniba_sv_") for name in exports),
        "Rust object exports only zeniba_sv_* (%d symbols)" % len(exports),
    )
    expect(not undefined, "Rust object has no undefined symbols %s" % undefined)

    # Threading on, core 1 rendering off, adapter and supervisor linked.
    exp = symbols(elf)
    ref = symbols(ref_elf)
    sym = ["Rust exports: " + " ".join(exports)]
    for name, in_ref, in_exp in (
        ("pv_core1_entry", True, False),
        ("pv_core1_stack", True, False),
        ("mp_thread_create", False, True),
        ("mp_module_thread", False, True),
        ("zeniba_module", False, True),
        ("zeniba_sv_acknowledge", False, True),
        ("zeniba_sv_next_command", False, True),
        ("zeniba_sv_take_notice", False, True),
        ("zeniba_sv_reset", False, True),
    ):
        r, e = has_symbol(ref, name), has_symbol(exp, name)
        sym.append("%-26s reference=%s experiment=%s" % (name, r, e))
        expect(r == in_ref, "%s %s in the reference" % (name, "present" if in_ref else "absent"))
        expect(e == in_exp, "%s %s in the experiment" % (name, "present" if in_exp else "absent"))
    expect("zeniba_main" not in exp, "LED entry point is not linked into the experiment")
    strings = run("arm-none-eabi-strings", "-a", elf)
    expect("zeniba_experiment" in strings, "experiment module is frozen into the image")
    expect("ZenibaOS P04 experiment" in strings, "board name identifies the experiment")

    # Every archive member taken from the Rust library was pulled in by the
    # adapter for a zeniba_sv_* function, and memcpy comes from the C library.
    with open(elf + ".map") as f:
        linkmap = f.read()
    pulls = re.findall(r"^\S*libzenibaos\.a\((\S+)\)\n\s+(\S+) \((\S+)\)$", linkmap, re.M)
    sym.append("Rust members pulled: %r" % (pulls,))
    expect(
        pulls and all(s.startswith("zeniba_sv_") and "zeniba_runtime" in by for _, by, s in pulls),
        "only the adapter pulls from the Rust library (%d members)" % len(pulls),
    )
    m = re.search(r"^(\S+)\n\s+\S+ \(memcpy\)$", linkmap, re.M)
    provider = m.group(1) if m else "not found"
    sym.append("memcpy provided by %s" % provider)
    expect(
        m is not None and "libzenibaos" not in provider,
        "memcpy comes from the C library (%s)" % os.path.basename(provider),
    )

    # Stop-the-world collection and the core 1 life cycle. The link map's
    # cross-reference table lists the defining object first, then each
    # referencing object. Every caller of a wrapped function must reach the
    # adapter's __wrap_ version, and only the adapter may call the original.
    def xref(name):
        m = re.search(r"^%s\s+(\S+)\n((?:\s{20,}\S+\n)*)" % re.escape(name), linkmap, re.M)
        if not m:
            return None, []
        return os.path.basename(m.group(1)), [os.path.basename(line.strip()) for line in m.group(2).splitlines()]

    wraps = (
        # name, object defining the original, objects that must reach the wrapper
        ("gc_collect", "main.c.o", {"gc.c.o", "modgc.c.o"}),
        ("gc_free", "gc.c.o", {"malloc.c.o"}),
        ("gc_realloc", "gc.c.o", {"malloc.c.o"}),
        ("multicore_launch_core1_with_stack", "multicore.c.o", {"mpthreadport.c.o"}),
        ("mp_thread_deinit", "mpthreadport.c.o", {"main.c.o"}),
    )
    for name, home, callers in wraps:
        real_def, real_refs = xref(name)
        wrap_def, wrap_refs = xref("__wrap_" + name)
        sym.append("%s defined in %s, referenced by %s" % (name, real_def, real_refs))
        sym.append("__wrap_%s defined in %s, referenced by %s" % (name, wrap_def, wrap_refs))
        # The adapter reimplements the port's gc_collect, so nothing calls it.
        allowed = [] if name == "gc_collect" else ["zeniba_runtime.c.o"]
        expect(
            real_def == home and real_refs == allowed,
            "only the adapter calls the original %s (%s)" % (name, real_refs),
        )
        expect(
            wrap_def == "zeniba_runtime.c.o" and callers <= set(wrap_refs),
            "%s reach __wrap_%s (%s)" % (" and ".join(sorted(callers)), name, wrap_refs),
        )
    # No other code starts core 1, so every core 1 thread begins parkable.
    for name in ("multicore_launch_core1", "multicore_launch_core1_raw"):
        d, refs = xref(name)
        sym.append("%s defined in %s, referenced by %s" % (name, d, refs))
        expect(refs == [], "nothing calls %s (%s)" % (name, refs))
    d, refs = xref("multicore_doorbell_claim_unused")
    expect(refs == ["zeniba_runtime.c.o"], "only the adapter claims an SIO doorbell (%s)" % refs)
    d, refs = xref("zeniba_soft_reset_begin")
    expect(refs == ["main.c.o"], "the soft reset calls zeniba_soft_reset_begin (%s)" % refs)

    with open(os.path.join(a.experiment, "zenibaos-p04-experiment.dis")) as f:
        dis = f.read()
    bodies = {}
    function = None
    branches = []
    for line in dis.splitlines():
        head = re.match(r"^[0-9a-f]+ <([^>]+)>:$", line)
        if head:
            function = head.group(1)
            bodies.setdefault(function, [])
            continue
        if function is not None:
            bodies[function].append(line)
        b = re.search(r"\s(bl|blx|b\.w|b)\s+[0-9a-f]+ <([^>]+)>$", line)
        if b:
            branches.append((function, b.group(2)))

    def callers_of(target):
        return sorted({f for f, t in branches if t == target or t == "__%s_veneer" % target})

    for name, expected in (
        ("gc_collect", []),
        ("gc_free", ["__wrap_gc_free", "gc_realloc"]),
        ("gc_realloc", ["__wrap_gc_realloc"]),
        ("mp_thread_deinit", ["__wrap_mp_thread_deinit"]),
        ("multicore_launch_core1_with_stack", ["__wrap_multicore_launch_core1_with_stack"]),
    ):
        found = callers_of(name)
        sym.append("direct branches to %s from %s" % (name, found))
        expect(found == expected, "the disassembly branches to %s only from %s (%s)" % (name, expected, found))
    for name in ("park_isr", "zeniba_park_isr_c", "zeniba_core1_entry", "gc_helper_get_regs_and_sp"):
        expect(name in exp, "%s is linked" % name)
    # The park handler masks interrupts before it acknowledges, and the
    # collector masks its own around the mark and sweep.
    isr = "\n".join(bodies.get("zeniba_park_isr_c", []))
    expect(
        "cpsid\ti" in isr and isr.index("cpsid\ti") < isr.index("sev"),
        "the park handler masks interrupts before it acknowledges",
    )
    wrap = "\n".join(bodies.get("__wrap_gc_collect", []))
    expect("cpsid\ti" in wrap, "the collector masks its own interrupts")
    report["symbols.txt"] = "\n".join(sym)

    # SRAM layout compared with the reference.
    mem = []
    for label, table in (("reference", ref), ("experiment", exp)):
        bss_end = table["__bss_end__"][0]
        stack_bottom = table["__StackBottom"][0]
        stack_top = table["__StackTop"][0]
        mem.append(
            "%-10s static SRAM %d bytes (ends 0x%08x), core 0 stack 0x%08x-0x%08x (%d bytes)"
            % (label, bss_end - SRAM_START, bss_end, stack_bottom, stack_top, stack_top - stack_bottom)
        )
    expect(exp["__StackTop"][0] == SRAM_END, "core 0 stack ends at the top of SRAM")
    expect(
        exp["__StackTop"][0] - exp["__StackBottom"][0]
        == ref["__StackTop"][0] - ref["__StackBottom"][0],
        "core 0 stack size unchanged from the reference",
    )
    expect(exp["__bss_end__"][0] <= exp["__StackBottom"][0], "static SRAM ends below the core 0 stack")
    big = sorted(
        (
            (size, name)
            for name, (addr, size, kind) in exp.items()
            if SRAM_START <= addr < SRAM_END and size >= 4096 and kind in "bBdD"
        ),
        reverse=True,
    )
    mem.append("experiment SRAM objects of 4 KiB or more:")
    mem.extend("  %7d %s" % item for item in big)
    # The adapter's SRAM, from the link map's input sections: statics of the
    # two adapter objects and the Rust object, and adapter code placed in
    # SRAM (the park handler). Root pointers live in mp_state_ctx.
    ours = []
    for m in re.finditer(
        r"^ (\.(?:bss|data|time_critical)\.?\S*)\s+(0x[0-9a-f]+)\s+(0x[0-9a-f]+) (\S+)",
        linkmap.replace("\n                ", " "),
        re.M,
    ):
        section, addr, size, obj = m.group(1), int(m.group(2), 16), int(m.group(3), 16), m.group(4)
        base = os.path.basename(obj)
        mine = base in ("zeniba_runtime.c.o", "zeniba_relay.c.o") or "libzenibaos" in obj
        if mine and size and SRAM_START <= addr < SRAM_END:
            ours.append((addr, size, section))
    ours.sort()
    mem.append("adapter and supervisor SRAM (statics and SRAM code):")
    mem.extend("  0x%08x %5d %s" % item for item in ours)
    mem.append("  total %d bytes" % sum(size for _, size, _ in ours))
    report["memory.txt"] = "\n".join(mem)

    for name, text in report.items():
        with open(os.path.join(a.out, name), "w") as f:
            f.write(text + "\n")
    with open(os.path.join(a.out, "summary.txt"), "w") as f:
        f.write("failures: %d\n" % len(failures))
        f.writelines(msg + "\n" for msg in failures)
    if failures:
        sys.exit("%d experiment checks failed" % len(failures))


if __name__ == "__main__":
    main()
