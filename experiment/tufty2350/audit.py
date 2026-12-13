#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS P04 and P05 experiment images.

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
# HF15: CDC TX FIFO depth set in the board header, and tinyusb's default.
CDC_TX_FIFO = 2048
REF_CDC_TX_FIFO = 256
# ELF e_flags: EABI version 5 plus EF_ARM_ABI_FLOAT_SOFT, as in the reference.
SOFT_FLOAT_FLAGS = 0x5000200
EF_ARM_ABI_FLOAT_HARD = 0x400
ABSOLUTE_FAMILY = 0xE48BFF57
RUST_LIB = "share/zenibaos/libzenibaos-thumbv8m.main-none-eabi.a"
# The experiment module each image freezes.
FROZEN = {"p04": "zeniba_experiment", "p05": "zeniba_p05"}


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
    p.add_argument("--variant", default="p04", choices=sorted(FROZEN))
    a = p.parse_args()
    os.makedirs(a.out)
    stem = os.path.join(a.experiment, "zenibaos-%s-experiment" % a.variant)
    label = a.variant.upper()
    elf = stem + ".elf"
    uf2 = stem + ".uf2"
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
    expect("zenibaos-" + a.variant in info, "UF2 version string names the %s experiment" % label)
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
    expect(FROZEN[a.variant] in strings, "experiment module %s is frozen into the image" % FROZEN[a.variant])
    expect("ZenibaOS %s experiment" % label in strings, "board name identifies the experiment")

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
        ("mp_thread_create", "mpthreadport.c.o", {"modthread.c.o"}),
        ("mp_thread_deinit", "mpthreadport.c.o", {"main.c.o"}),
    )
    for name, home, callers in wraps:
        real_def, real_refs = xref(name)
        wrap_def, wrap_refs = xref("__wrap_" + name)
        sym.append("%s defined in %s, referenced by %s" % (name, real_def, real_refs))
        sym.append("__wrap_%s defined in %s, referenced by %s" % (name, wrap_def, wrap_refs))
        # The adapter reimplements the port's gc_collect and mp_thread_create,
        # so nothing calls them.
        allowed = [] if name in ("gc_collect", "mp_thread_create") else ["zeniba_runtime.c.o"]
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
    # P05: the board header makes zeniba_import the port's import handler.
    # The import statement (runtime.c) and builtins.__import__
    # (builtinimport.c) reach it, and only the loader falls back to the
    # default importer.
    d, refs = xref("zeniba_import")
    sym.append("zeniba_import defined in %s, referenced by %s" % (d, refs))
    expect(
        d == "zeniba_loader.c.o" and {"runtime.c.o", "builtinimport.c.o"} <= set(refs),
        "imports reach the per-instance loader (%s)" % refs,
    )
    d, refs = xref("mp_builtin___import___default")
    sym.append("mp_builtin___import___default defined in %s, referenced by %s" % (d, refs))
    expect(refs == ["zeniba_loader.c.o"], "only the loader calls the default importer (%s)" % refs)

    with open(stem + ".dis") as f:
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
        ("mp_thread_create", []),
        # Only the adapter's create starts core 1. Core 1 is reset there, by
        # the port's deinit after the retirement, and on a retirement timeout
        # after the watchdog is armed.
        ("multicore_launch_core1_with_stack", ["__wrap_mp_thread_create"]),
        ("multicore_reset_core1", ["__wrap_mp_thread_create", "core1_reboot", "mp_thread_deinit"]),
    ):
        found = callers_of(name)
        sym.append("direct branches to %s from %s" % (name, found))
        expect(found == expected, "the disassembly branches to %s only from %s (%s)" % (name, expected, found))
    found = callers_of("zeniba_import")
    sym.append("direct branches to zeniba_import from %s" % found)
    expect("mp_import_name" in found, "mp_import_name branches to zeniba_import (%s)" % found)
    found = callers_of("mp_builtin___import___default")
    sym.append("direct branches to mp_builtin___import___default from %s" % found)
    expect(found == ["zeniba_import"], "only zeniba_import branches to the default importer (%s)" % found)
    # HF14: a gc_info() walk takes about 45 ms on the 8 MB heap. Only init()
    # and run() take a heap sample; stats() returns the last one.
    walkers = callers_of("heap_walk")
    sym.append("direct branches to heap_walk from %s" % walkers)
    expect(walkers == ["zeniba_init", "zeniba_run"], "only init() and run() walk the heap (%s)" % walkers)
    found = callers_of("gc_info")
    sym.append("direct branches to gc_info from %s" % found)
    expect(found == ["gc_dump_info", "gc_mem_alloc", "gc_mem_free", "heap_walk"],
           "only heap_walk and the gc module call gc_info, so stats() does not (%s)" % found)
    for name in ("park_isr", "zeniba_park_isr_c", "zeniba_core1_entry", "gc_helper_get_regs_and_sp"):
        expect(name in exp, "%s is linked" % name)
    expect("mp_thread_create" not in bodies, "the port's mp_thread_create is not linked")
    # The park handler masks interrupts before it acknowledges, and the
    # collector masks its own around the mark and sweep.
    isr = "\n".join(bodies.get("zeniba_park_isr_c", []))
    expect(
        "cpsid\ti" in isr and isr.index("cpsid\ti") < isr.index("sev"),
        "the park handler masks interrupts before it acknowledges",
    )
    wrap = "\n".join(bodies.get("__wrap_gc_collect", []))
    expect("cpsid\ti" in wrap, "the collector masks its own interrupts")

    # Instructions of a function as (address, mnemonic, operands), and the
    # literal pool words it loads.
    addr_to_sym = {}
    for name, (addr, size, kind) in exp.items():
        if kind in "bBdD":
            addr_to_sym.setdefault(addr, name)

    def instructions(name):
        out, words = [], {}
        for line in bodies.get(name, []):
            m = re.match(r"^\s*([0-9a-f]+):\s+(?:[0-9a-f]{4}\s?){1,2}\s+(\S+)\s*(.*)$", line)
            if not m:
                continue
            addr, op, args = int(m.group(1), 16), m.group(2), m.group(3)
            if op == ".word":
                words[addr] = int(args.split()[0], 16)
            out.append((addr, op, args))
        return out, words

    def call_target(args):
        m = re.search(r"<(?:__)?([^>+]+?)(?:_veneer)?>$", args)
        return m.group(1) if m else None

    def shared_stores(name):
        """Events in address order: ("call", target), ("store", symbol),
        ("cpsid",), ("sev",). A store's symbol comes from the literal its
        base register was loaded from."""
        insns, words = instructions(name)
        regs, events = {}, []
        for addr, op, args in insns:
            if op in ("bl", "blx"):
                events.append(("call", call_target(args)))
                for r in ("r0", "r1", "r2", "r3", "r12", "ip", "lr"):
                    regs.pop(r, None)
                continue
            if op == "cpsid":
                events.append(("cpsid",))
                continue
            if op == "sev":
                events.append(("sev",))
                continue
            lit = re.match(r"(r\d+), \[pc, #\d+\]\s+@ \(([0-9a-f]+)", args)
            if op.startswith("ldr") and lit:
                value = words.get(int(lit.group(2), 16))
                regs[lit.group(1)] = addr_to_sym.get(value)
                continue
            st = re.match(r"(r\d+), \[(r\d+)(?:, #(\d+))?\]", args)
            if op.startswith("str") and st and st.group(2) in regs:
                events.append(("store", regs[st.group(2)], int(st.group(3) or 0)))
                continue
            dest = re.match(r"(r\d+)", args)
            if dest:
                regs.pop(dest.group(1), None)
        return events

    def first(events, event, after=0):
        for i in range(after, len(events)):
            if events[i][: len(event)] == event:
                return i
        return None

    # Core 1's departure (ZS_DEPART_* in zeniba_safepoint.h): take the GC
    # mutex, publish OFF, mask interrupts, release the mutex, and only then
    # clear core1_entry, the store that lets core 0 reset or reuse core 1.
    # Nothing after the masking runs from flash.
    entry = exp.get("zeniba_core1_entry", (0, 0, ""))[0]
    expect(SRAM_START <= entry < SRAM_END, "core 1's entry and departure run from SRAM (0x%08x)" % entry)
    ev = shared_stores("zeniba_core1_entry")
    sym.append("zeniba_core1_entry events: %r" % (ev,))
    running = first(ev, ("store", "core1_state"))
    thread = first(ev, ("call",), (running or 0) + 1)
    lock = first(ev, ("call", "recursive_mutex_nowait_enter_blocking"))
    off = first(ev, ("store", "core1_state"), (lock or 0) + 1)
    masked = first(ev, ("cpsid",), (off or 0) + 1)
    unlock = first(ev, ("call", "recursive_mutex_nowait_exit"), (masked or 0) + 1)
    cleared = first(ev, ("store", "core1_entry"), (unlock or 0) + 1)
    order = [running, thread, lock, off, masked, unlock, cleared]
    sym.append("departure order indices %r" % (order,))
    expect(
        None not in order and order == sorted(order) and first(ev, ("store", "core1_entry")) == cleared,
        "core 1 publishes RUNNING, runs the thread, locks, publishes OFF, masks, unlocks, then clears core1_entry",
    )
    late_calls = [e for e in ev[(masked or 0):] if e[0] == "call" and e[1] != "recursive_mutex_nowait_exit"]
    unlock_addr = exp.get("recursive_mutex_nowait_exit", (0, 0, ""))[0]
    expect(
        masked is not None and not late_calls and SRAM_START <= unlock_addr < SRAM_END,
        "after masking, core 1 calls only recursive_mutex_nowait_exit, in SRAM (%r, 0x%08x)" % (late_calls, unlock_addr),
    )

    # Control flow of a function: successors of each instruction index, with
    # None for leaving the function. Conditional instructions inside an IT
    # block may also fall through.
    cond = r"(?:eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)"

    def cfg(insns):
        index = {addr: i for i, (addr, _, _) in enumerate(insns)}
        succ, unknown, in_it = [], [], 0
        for i, (addr, op, args) in enumerate(insns):
            conditional = in_it > 0
            in_it = max(0, in_it - 1)
            nxt = [i + 1] if i + 1 < len(insns) else [None]
            jump = re.search(r"(?:^|, )([0-9a-f]+) <[^>]+>$", args)
            target = index.get(int(jump.group(1), 16)) if jump else None
            base = re.sub(r"\.[nw]$", "", op)
            if op in (".word", ".short", ".byte", "udf", "bkpt"):
                out = []
            elif re.match(r"^it[te]{0,3}$", op):
                in_it = len(op) - 1
                out = nxt
            elif base == "b":
                out = [target]  # None: a tail call leaves the function
            elif re.match(r"^b%s$" % cond, base) or base in ("cbz", "cbnz"):
                out = [target] + nxt
            elif base in ("tbb", "tbh", "mov") and args.startswith("pc") or base in ("tbb", "tbh"):
                # Computed jumps.
                unknown.append((addr, op, args))
                out = [None]
            elif base.startswith("bx") and args != "lr":
                unknown.append((addr, op, args))
                out = [None]
            elif base.startswith("bx"):
                out = [None]
            elif (base.startswith("pop") or base.startswith("ldm")) and re.search(r"\bpc\b", args):
                out = [None]
            elif base.startswith("ldr") and args.startswith("pc"):
                out = [None]
            else:
                out = nxt
            if conditional and out != nxt:
                out = out + [o for o in nxt if o not in out]
            succ.append(out)
        return succ, unknown

    def flow(insns, transfer, start, must):
        """Forward dataflow over a function's instructions. Returns the state
        entering each instruction (None if unreachable), the states leaving
        the function and any jump the audit cannot follow. `must` joins with
        all(), otherwise any()."""
        succ, unknown = cfg(insns)
        state_in = [None] * len(insns)
        exits = []
        work = [0] if insns else []
        state_in[0:1] = [start] if insns else []
        while work:
            i = work.pop()
            out = transfer(insns[i], state_in[i])
            for j in succ[i]:
                if j is None:
                    exits.append(out)
                    continue
                old = state_in[j]
                new = out if old is None else tuple((a and b) if must else (a or b) for a, b in zip(old, out))
                if new != old:
                    state_in[j] = new
                    work.append(j)
        return state_in, exits, unknown

    def is_call(insn, target=None):
        _, op, args = insn
        return op in ("bl", "blx") and (target is None or call_target(args) == target)

    def primask_write(insn):
        _, op, args = insn
        return op == "msr" and args.startswith("PRIMASK") or op == "cpsie"

    def mask_transfer(insn, state):
        if insn[1] == "cpsid":
            return (True,)
        if primask_write(insn):
            return (False,)
        return state

    # The collector keeps its interrupts masked for the whole park
    # transaction: from before park_peer() rings the peer, through a timeout
    # or the collection, until after release_peer(). A handler on the
    # collecting core could otherwise start a flash lockout against a parked
    # core. park_and_collect() is the only place that parks or releases.
    for name, expected in (
        ("park_peer", ["park_and_collect"]),
        ("release_peer", ["park_and_collect"]),
        ("park_and_collect", ["__wrap_gc_collect"]),
        ("collect_masked", ["__wrap_gc_collect", "park_and_collect"]),
    ):
        found = callers_of(name)
        sym.append("direct branches to %s from %s" % (name, found))
        expect(found == expected, "only %s call %s (%s)" % (expected, name, found))
    for name in ("park_peer", "release_peer", "collect_masked"):
        writes = [insn for insn in instructions(name)[0] if primask_write(insn) or insn[1] == "cpsid"]
        expect(name in bodies and not writes, "%s leaves PRIMASK alone (%r)" % (name, writes))
    # Must-analysis: masked on every path into each call.
    for name, targets in (
        ("park_and_collect", ("park_peer", "collect_masked", "release_peer")),
        ("__wrap_gc_collect", ("collect_masked",)),
    ):
        insns = instructions(name)[0]
        state_in, exits, unknown = flow(insns, mask_transfer, (False,), True)
        expect(not unknown, "%s has only branches the audit can follow (%r)" % (name, unknown))
        for target in targets:
            sites = [state_in[i] for i, insn in enumerate(insns) if is_call(insn, target)]
            expect(
                sites and all(s == (True,) for s in sites),
                "%s has its interrupts masked on every path into %s (%r)" % (name, target, sites),
            )
    # May-analysis: no path leaves park_and_collect masked, and none restores
    # PRIMASK or returns between the collection and the release.
    def collect_transfer(insn, state):
        masked, collected = state
        if insn[1] == "cpsid":
            masked = True
        elif primask_write(insn):
            masked = False
        if is_call(insn, "collect_masked"):
            collected = True
        elif is_call(insn, "release_peer"):
            collected = False
        return (masked, collected)

    def unmasks_after_release(insns):
        state_in, exits, unknown = flow(insns, collect_transfer, (False, False), False)
        early = [insn for i, insn in enumerate(insns) if primask_write(insn) and state_in[i] is not None and state_in[i][1]]
        return bool(exits) and not unknown and not any(m or c for m, c in exits) and not early, (sorted(set(exits)), early)

    def swapped(insns, a, b):
        """A copy with the instructions at indices a and b exchanged in
        place, branch targets unchanged."""
        out = list(insns)
        out[a], out[b] = (insns[a][0],) + insns[b][1:], (insns[b][0],) + insns[a][1:]
        return out

    insns = instructions("park_and_collect")[0]
    ok, detail = unmasks_after_release(insns)
    expect(ok, "park_and_collect unmasks only after release_peer and never returns masked %r" % (detail,))
    # The same check rejects the previous order, which restored PRIMASK
    # before the release.
    restore = [i for i, insn in enumerate(insns) if primask_write(insn)]
    release = [i for i, insn in enumerate(insns) if is_call(insn, "release_peer")]
    mutated = len(restore) == 1 and len(release) == 1 and not unmasks_after_release(swapped(insns, restore[0], release[0]))[0]
    expect(mutated, "the check fails for park_and_collect with the unmask before release_peer")

    # The soft reset retires core 1 before main() prints its banner, the
    # first guest-reachable output on that path (dupterm), with no call in
    # between and on every path into the banner.
    sections = []
    for line in run("arm-none-eabi-readelf", "-S", "-W", elf).splitlines():
        m = re.match(r"^\s*\[\s*\d+\]\s+(\S+)\s+PROGBITS\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)", line)
        if m:
            sections.append((int(m.group(2), 16), int(m.group(3), 16), int(m.group(4), 16)))
    with open(elf, "rb") as f:
        image = f.read()

    def cstring(addr):
        for start, off, size in sections:
            if start <= addr < start + size:
                at = off + addr - start
                return image[at : image.index(b"\0", at)]
        return None

    banner = b"MPY: soft reboot\n"

    def banner_calls(insns, words):
        loads, found = {}, []
        for i, (addr, op, args) in enumerate(insns):
            lit = re.match(r"(r\d+), \[pc, #\d+\]\s+@ \(([0-9a-f]+)", args)
            if op.startswith("ldr") and lit:
                loads[lit.group(1)] = words.get(int(lit.group(2), 16))
            elif op in ("bl", "blx"):
                if call_target(args) == "mp_printf" and loads.get("r1") is not None and cstring(loads["r1"]) == banner:
                    found.append(i)
                loads = {}
        return found

    def retire_transfer(insn, state):
        if is_call(insn, "zeniba_soft_reset_begin"):
            return (True,)
        if is_call(insn):
            return (False,)
        return state

    def retired_before_banner(insns, words):
        state_in, _, unknown = flow(insns, retire_transfer, (False,), True)
        retires = [i for i, insn in enumerate(insns) if is_call(insn, "zeniba_soft_reset_begin")]
        banners = banner_calls(insns, words)
        ok = not unknown and len(retires) == 1 and len(banners) == 1 and state_in[banners[0]] == (True,)
        return ok, retires, banners, unknown

    insns, words = instructions("main")
    ok, retires, banners, unknown = retired_before_banner(insns, words)
    sym.append("main: zeniba_soft_reset_begin at %r, banner at %r" % (
        [hex(insns[i][0]) for i in retires], [hex(insns[i][0]) for i in banners]))
    expect(not unknown, "main has only branches the audit can follow (%r)" % (unknown,))
    expect(ok, "main() calls zeniba_soft_reset_begin right before the soft reboot banner on every path")
    # The pinned order, with the retirement after the banner, fails.
    mutated = False
    if len(retires) == 1 and len(banners) == 1:
        after = banners[0] + 1
        mutated = is_call(insns[after]) and not retired_before_banner(swapped(insns, retires[0], after), words)[0]
    expect(mutated, "the check fails for main() with the retirement moved after the banner")

    # Launches stay closed from the first statement of a soft reset until
    # the next VM's mp_init() has returned (ZS_VM_* in zeniba_safepoint.h).
    # Old-VM Python runs during that whole interval: the banner's dupterm
    # write, callbacks dispatched by mp_usbd_deinit()'s 50 ms wait, and
    # finalisers in gc_sweep_all(). The gate is the adapter's vm_phase.
    # Only the two soft reset hooks close it, each with a constant
    # ZS_VM_TEARDOWN, and only zeniba_vm_ready() writes anything else.
    gate = exp.get("vm_phase", (None, 0, ""))[0]
    expect(gate is not None and SRAM_START <= gate < SRAM_END, "the launch gate vm_phase is a static in SRAM")
    ZS_VM_LIVE, ZS_VM_TEARDOWN = 1, 2

    def gate_access(name):
        """Loads of the gate's address, and the immediate of each store to
        it (None when the stored register does not hold a constant)."""
        insns, words = instructions(name)
        regs, consts, loads, stores = {}, {}, 0, []
        for addr, op, args in insns:
            if op in ("bl", "blx"):
                for r in ("r0", "r1", "r2", "r3", "r12", "ip", "lr"):
                    regs.pop(r, None)
                    consts.pop(r, None)
                continue
            lit = re.match(r"(r\d+), \[pc, #\d+\]\s+@ \(([0-9a-f]+)", args)
            if op.startswith("ldr") and lit:
                if words.get(int(lit.group(2), 16)) == gate:
                    regs[lit.group(1)] = True
                    loads += 1
                else:
                    regs.pop(lit.group(1), None)
                consts.pop(lit.group(1), None)
                continue
            st = re.match(r"(r\d+), \[(r\d+)(?:, #(\d+))?\]", args)
            if op.startswith("str") and st and regs.get(st.group(2)) and int(st.group(3) or 0) == 0:
                stores.append(consts.get(st.group(1)))
                continue
            mv = re.match(r"(r\d+), #(\d+)$", args)
            if re.match(r"^movs?(?:eq|ne)?(?:\.[nw])?$", op) and mv:
                if op.startswith("mov") and re.search(r"(eq|ne)", op[3:]):
                    consts.pop(mv.group(1), None)  # conditional: unknown
                else:
                    consts[mv.group(1)] = int(mv.group(2))
                regs.pop(mv.group(1), None)
                continue
            dest = re.match(r"(r\d+)", args)
            if dest:
                regs.pop(dest.group(1), None)
                consts.pop(dest.group(1), None)
        return loads, stores

    users, writers = {}, {}
    for name in bodies:
        if not bodies[name]:
            continue
        loads, stores = gate_access(name)
        if loads:
            users[name] = loads
        if stores:
            writers[name] = stores
    sym.append("vm_phase loaded by %r, stored by %r" % (sorted(users), writers))
    expect(
        set(users) == {"zeniba_soft_reset_begin", "__wrap_mp_thread_deinit", "zeniba_vm_ready", "__wrap_mp_thread_create"},
        "only the soft reset hooks, zeniba_vm_ready and the launch use the gate (%r)" % (sorted(users),),
    )
    expect(
        writers.get("zeniba_soft_reset_begin") == [ZS_VM_TEARDOWN]
        and writers.get("__wrap_mp_thread_deinit") == [ZS_VM_TEARDOWN]
        and set(writers) == {"zeniba_soft_reset_begin", "__wrap_mp_thread_deinit", "zeniba_vm_ready"},
        "the soft reset hooks store only ZS_VM_TEARDOWN and only zeniba_vm_ready opens (%r)" % (writers,),
    )
    ready = instructions("zeniba_vm_ready")[0]
    reusable = [i for i, insn in enumerate(ready) if is_call(insn, "core1_reusable")]
    store_at = [i for i, (_, op, args) in enumerate(ready) if op.startswith("str") and re.match(r"r\d+, \[r4", args)]
    expect(
        len(writers.get("zeniba_vm_ready", [])) == 1 and reusable and store_at and reusable[-1] < store_at[-1],
        "zeniba_vm_ready opens once, after it checks that core 1 is reusable",
    )
    # mp_init() keeps static scheduler nodes queued across a soft reset, so
    # the finaliser node may fire at the new VM's first pending check. Any
    # queue entry left from the old heap would name a freed address that the
    # new VM reuses. zeniba_vm_ready() empties the queue under the GC mutex
    # before it opens the gate, and main() calls it right after mp_init().
    def queue_cleared(ev):
        entered = first(ev, ("call", "recursive_mutex_nowait_enter_blocking"))
        cleared = first(ev, ("store", "fin_count", 0))
        left = first(ev, ("call", "recursive_mutex_nowait_exit"), cleared or 0)
        opened = first(ev, ("store", "vm_phase", 0))
        return None not in (entered, cleared, left, opened) and entered < cleared < left < opened

    ev = shared_stores("zeniba_vm_ready")
    sym.append("zeniba_vm_ready events: %r" % (ev,))
    expect(queue_cleared(ev), "zeniba_vm_ready empties the finaliser queue under the GC mutex before it opens the gate")
    expect(
        not queue_cleared([e for e in ev if e[:2] != ("store", "fin_count")]),
        "the check fails for zeniba_vm_ready without the fin_count store",
    )
    d, refs = xref("zeniba_vm_ready")
    expect(refs == ["main.c.o"] and callers_of("zeniba_vm_ready") == ["main"],
        "only main() calls zeniba_vm_ready (%s, %r)" % (refs, callers_of("zeniba_vm_ready")))

    # Every path through the linked main(), from cold boot round any number
    # of soft resets. State: (closed on every path, core 1 reset by
    # mp_thread_deinit since the reset began on every path, open on every
    # path). At cold boot vm_phase in BSS reads ZS_VM_BOOT (closed) and core
    # 1 has never run.
    teardown = ("wrap_mp_thread_deinit", "soft_timer_deinit", "mp_usbd_deinit", "gc_sweep_all", "mp_deinit", "mp_init")
    after_reset = ("mp_usbd_deinit", "gc_sweep_all", "mp_deinit", "mp_init")
    guest = ("pyexec_frozen_module", "pyexec_file_if_exists", "pyexec_raw_repl", "pyexec_friendly_repl", "mp_usbd_init")

    def gate_transfer(insn, state):
        closed, reset, opened = state
        if is_call(insn, "zeniba_soft_reset_begin"):
            return (True, False, False)
        if is_call(insn, "wrap_mp_thread_deinit"):
            return (closed, True, opened)
        if is_call(insn, "zeniba_vm_ready"):
            return (False, False, True)
        return state

    def gate_holds(insns, words):
        state_in, _, unknown = flow(insns, gate_transfer, (True, True, False), True)
        sites = lambda target: [state_in[i] for i, insn in enumerate(insns) if is_call(insn, target)]
        calls = [i for i, insn in enumerate(insns) if is_call(insn)]
        inits = [i for i in calls if is_call(insns[i], "mp_init")]
        readies = [i for i in calls if is_call(insns[i], "zeniba_vm_ready")]
        problems = []
        for target in teardown:
            s = sites(target)
            if not s or not all(x is not None and x[0] for x in s):
                problems.append(("open at", target, s))
        for target in after_reset:
            if not all(x is not None and x[1] for x in sites(target)):
                problems.append(("before mp_thread_deinit", target))
        for i in banner_calls(insns, words):
            if not state_in[i] or not state_in[i][0]:
                problems.append(("open at banner",))
        for target in guest:
            s = sites(target)
            if not s or not all(x is not None and x[2] for x in s):
                problems.append(("closed at", target, s))
        if len(inits) != 1 or len(readies) != 1 or calls[calls.index(inits[0]) + 1] != readies[0]:
            problems.append(("zeniba_vm_ready is not the call right after mp_init", inits, readies))
        return not unknown and not problems, problems, readies

    ok, problems, readies = gate_holds(insns, words)
    sym.append("main: launch gate problems %r" % (problems,))
    expect(
        ok,
        "main() keeps launches closed from the soft reset through mp_thread_deinit, mp_usbd_deinit, "
        "gc_sweep_all, mp_deinit and mp_init, and opens them right after mp_init for the new VM's Python %r" % (problems,),
    )
    # The same check fails with the reopen moved into the teardown, either
    # to where the previous image reopened (the end of mp_thread_deinit) or
    # to mp_usbd_deinit's place.
    for moved in ("soft_timer_deinit", "mp_usbd_deinit"):
        site = [i for i, insn in enumerate(insns) if is_call(insn, moved)]
        mutated = len(site) == 1 and len(readies) == 1 and not gate_holds(swapped(insns, readies[0], site[0]), words)[0]
        expect(mutated, "the check fails for main() with zeniba_vm_ready swapped with %s" % moved)

    # A retirement timeout masks this core's interrupts, arms the watchdog,
    # resets core 1, arms the watchdog again, and only then writes its
    # message to the USB CDC FIFO. It never enters MicroPython's console,
    # dupterm or scheduler.
    # The compiler may inline core1_retire_or_reboot() into the soft reset
    # hooks, so check every function that reaches core1_reboot().
    reboot_callers = callers_of("core1_reboot")
    sym.append("core1_reboot called from %r" % (reboot_callers,))
    hooks = {"core1_retire_or_reboot", "zeniba_soft_reset_begin", "__wrap_mp_thread_deinit"}
    expect(
        reboot_callers and set(reboot_callers) <= hooks,
        "only the soft reset's retirement reaches core1_reboot (%r)" % (reboot_callers,),
    )
    for name in reboot_callers:
        targets = [call_target(arg) for _, op, arg in instructions(name)[0] if op in ("bl", "blx", "b.w", "b") and call_target(arg)]
        upto = targets[: targets.index("core1_reboot")] if "core1_reboot" in targets else targets
        console = [t for t in upto if re.match(r"mp_|tud_|watchdog_", t)]
        expect(not console, "%s calls no console or watchdog code before core1_reboot (%r)" % (name, upto))
    ev = shared_stores("core1_reboot")
    calls = [e[1] for e in ev if e[0] == "call"]
    sym.append("core1_reboot events: %r" % (ev,))
    masked = first(ev, ("cpsid",))
    armed = first(ev, ("call", "watchdog_reboot"))
    cdc = {"tud_inited", "tud_cdc_n_connected", "tud_cdc_n_write", "tud_cdc_n_write_flush"}
    expect(
        masked is not None
        and armed is not None
        and masked < armed
        and calls[:3] == ["watchdog_reboot", "multicore_reset_core1", "watchdog_reboot"]
        and set(calls[3:]) <= cdc,
        "a retirement timeout masks, arms the watchdog, resets core 1 and rearms before any output (%r)" % (calls,),
    )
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
    # HF15: the CDC TX FIFO holds the whole boot log until the host opens
    # the console. tinyusb's _cdcd_itf holds that FIFO's buffer, so it grows
    # by exactly the added depth over the reference's 256-byte default.
    cdc_ref = ref.get("_cdcd_itf", (0, 0, ""))[1]
    cdc_exp = exp.get("_cdcd_itf", (0, 0, ""))[1]
    mem.append("tinyusb _cdcd_itf: reference %d bytes, experiment %d bytes" % (cdc_ref, cdc_exp))
    expect(
        cdc_ref > 0 and cdc_exp == cdc_ref + CDC_TX_FIFO - REF_CDC_TX_FIFO,
        "HF15: _cdcd_itf carries a %d-byte CDC TX FIFO, so the boot log survives until the host "
        "opens the console (reference %d bytes, experiment %d, expected %d)"
        % (CDC_TX_FIFO, cdc_ref, cdc_exp, cdc_ref + CDC_TX_FIFO - REF_CDC_TX_FIFO),
    )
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
