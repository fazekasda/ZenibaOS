#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS S02 storage image.

Inspects the built ELF, UF2, link map and disassembly without running them,
compares them with the P08 image they extend, checks earlier documented
images against the V1 layout, and writes a report to --out. Any failed
expectation exits non-zero. docs/storage.md explains each check.
"""

import argparse
import hashlib
import importlib.util
import os
import re
import subprocess
import sys

SRAM_START, SRAM_END = 0x20000000, 0x20082000
FLASH_START = 0x10000000

# The masked section and everything that runs while the flash is out of XIP
# mode, on the writing core and on the parked one.
RAM_ROOTS = (
    "run_masked",
    "zf_trampoline",
    "zf_port_run_on_sram_stack",
    "zf_port_mask",
    "zf_port_unmask",
    "zf_port_dma_check",
    "zf_port_qmi_save",
    "zf_port_qmi_restore",
    "zf_port_hw_erase",
    "zf_port_hw_program",
    "zf_now_us",
    "multicore_lockout_handler",
)
# Reached only when the SDK's own parameter assertion fails, which the
# service's range checks rule out before the call: flash_range_erase() and
# flash_range_program() call hard_assert(flash_offs + count <=
# PICO_FLASH_SIZE_BYTES). The handler is in RAM; it then panics from flash.
FAILURE_ONLY = {"hard_assertion_failure"}

S02_SYMBOLS = (
    "zf_write", "zf_erase", "zf_program", "zf_read", "zf_resolve",
    "run_masked", "zf_trampoline", "zf_port_park_peer", "zf_port_release_peer",
    "zeniba_flash_user_cmodule", "staging", "zf_stack", "zf_write_ex", "zf_msc_write", "zf_msc_read",
)
EARLIER_SYMBOLS = (
    "zeniba_board_user_cmodule", "zb_display_init", "zeniba_sv_take_home", "zeniba_net_user_cmodule",
    "zeniba_import", "__wrap_gc_collect", "__wrap_mp_thread_create", "zeniba_vm_ready",
)
FROZEN = ("zeniba_s02.py", "zeniba_storage.py", "_boot_fat.py", "zeniba_p08.py", "boot.py", "main.py")
RUNTIME_OBJECTS = ("zeniba_runtime.c.o", "zeniba_relay.c.o", "zeniba_loader.c.o", "zeniba_ops.c.o")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---- disassembly ----

FUNC = re.compile(r"^([0-9a-f]{8}) <([^>]+)>:$")
INSN = re.compile(r"^ *([0-9a-f]+):\t[0-9a-f ]+\t(\S+)\s*(.*)$")
TARGET = re.compile(r"\b([0-9a-f]{8}) <([^>+]+)(\+0x[0-9a-f]+)?>")
BRANCH = re.compile(r"^(bl|blx|b|b\.w|b\.n|b(eq|ne|cs|cc|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)(\.w|\.n)?|cbz|cbnz)$")


def parse_dis(path):
    """name -> dict(addr, insns=[(addr, op, args)])"""
    funcs = {}
    cur = None
    with open(path) as f:
        for line in f:
            line = line.rstrip("\n")
            m = FUNC.match(line)
            if m:
                cur = {"addr": int(m.group(1), 16), "insns": []}
                funcs.setdefault(m.group(2), cur)
                continue
            if cur is None:
                continue
            m = INSN.match(line)
            if m:
                cur["insns"].append((int(m.group(1), 16), m.group(2), m.group(3)))
    return funcs


def by_addr(funcs):
    return {f["addr"]: n for n, f in funcs.items()}


def veneer_target(funcs, name):
    """A linker veneer `ldr.w pc, [pc]` followed by the target word."""
    for _a, op, args in funcs[name]["insns"]:
        if op == ".word":
            return int(args.split()[0], 0) & ~1
    return None


def resolve(funcs, addrs, name):
    """Follows veneers to the real function name and address."""
    seen = 0
    while name.endswith("_veneer") and seen < 4:
        t = veneer_target(funcs, name)
        if t is None or t not in addrs:
            return name, t
        name = addrs[t]
        seen += 1
    return name, funcs[name]["addr"] if name in funcs else None


def calls(funcs, addrs, name):
    """Direct branch targets outside the function, resolved through veneers,
    in address order, plus the number of register-indirect calls."""
    out = []
    indirect = 0
    literals = []
    for _a, op, args in funcs[name]["insns"]:
        if op in ("blx", "bx") and re.match(r"^r\d+$|^ip$|^lr$", args.split()[0] if args else ""):
            if args.split()[0] != "lr":
                indirect += 1
            continue
        if op == ".word":
            literals.append(int(args.split()[0], 0))
            continue
        if not BRANCH.match(op):
            continue
        m = TARGET.search(args)
        if not m:
            continue
        tname = m.group(2)
        if tname == name:
            continue
        out.append(resolve(funcs, addrs, tname))
    return out, indirect, literals


def ram_closure(funcs, addrs, roots, flash_end):
    """Every function reachable by direct branches from roots, with any that
    lie outside SRAM, and literal words that point into the flash image."""
    todo = [r for r in roots if r in funcs]
    seen = {}
    bad = []
    indirect = 0
    for r in roots:
        if r not in funcs:
            bad.append("%s: not linked" % r)
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen[n] = funcs[n]["addr"]
        targets, ind, lits = calls(funcs, addrs, n)
        indirect += ind
        for lit in lits:
            if FLASH_START <= lit < flash_end:
                bad.append("%s: literal 0x%08x points into the flash image" % (n, lit))
        for tname, taddr in targets:
            if tname in FAILURE_ONLY:
                continue
            if taddr is None or not (SRAM_START <= taddr < SRAM_END):
                bad.append("%s -> %s at %s" % (n, tname, "?" if taddr is None else "0x%08x" % taddr))
                continue
            if tname not in seen:
                todo.append(tname)
    return seen, bad, indirect


def call_sequence(funcs, addrs, name):
    return [t for t, _ in calls(funcs, addrs, name)[0]]


# ---- link map ----

def map_sections(path, objects):
    """(section name, object basename) -> size for input sections of objects."""
    sizes = {}
    pending = None
    rx = re.compile(r"^ (\.(?:text|time_critical|rodata|data|bss)[^ ]*)\s*$")
    rx_one = re.compile(r"^ (\.(?:text|time_critical|rodata|data|bss)\S*)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S+)$")
    rx_two = re.compile(r"^\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S+)$")
    with open(path) as f:
        for line in f:
            if line.startswith("Cross Reference Table"):
                break
            m = rx_one.match(line)
            if m:
                obj = os.path.basename(m.group(4))
                if obj in objects:
                    sizes[(m.group(1), obj)] = int(m.group(3), 16)
                pending = None
                continue
            m = rx.match(line)
            if m:
                pending = m.group(1)
                continue
            if pending:
                m = rx_two.match(line)
                if m:
                    obj = os.path.basename(m.group(3))
                    if obj in objects:
                        sizes[(pending, obj)] = int(m.group(2), 16)
                pending = None
    return sizes


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--p08", required=True)
    p.add_argument("--reference", required=True)
    p.add_argument("--layout", required=True, help="layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-s02-storage")
    p08 = os.path.join(a.p08, "zenibaos-p08-lifecycle")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf = base + ".elf"
    with open(base + ".uf2", "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()

    # ---- identity and embedded block devices ----
    info = run("picotool", "info", "-a", base + ".uf2")
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-s02" in info, "UF2 version string names the S02 image")
    expect(re.search(r"embedded drive:\s+0x10200000-0x10300000 \(1024K\): ROMFS", info) is not None,
           "picotool: ROMFS drive is the recovery partition 0x10200000-0x10300000")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, 0x10300000-0x10ffe000, reserved tail excluded")
    p08_info = run("picotool", "info", "-a", p08 + ".uf2")
    expect(re.search(r"embedded drive:\s+0x10300000-0x11000000", p08_info) is not None,
           "P08 rp2.Flash drive ran to the end of flash (comparison point)")

    # ---- layout of this and earlier images ----
    ref = a.reference
    specs = [
        "--elf", elf, "--uf2", base + ".uf2",
        "--elf", p08 + ".elf", "--uf2", p08 + ".uf2",
        "--elf", os.path.join(ref, "tufty2350-reference.elf"),
        "--uf2", os.path.join(ref, "tufty2350-reference-code.uf2"),
        "--uf2", os.path.join(ref, "tufty2350-reference.uf2") + ":firmware,recovery",
        "--uf2", os.path.join(ref, "tufty2350-reference-with-filesystem.uf2") + ":firmware,recovery,public",
    ]
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header] + specs,
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    print(lay.stdout)
    expect(lay.returncode == 0, "layout.py: S02, P08 and reference images fit the V1 layout "
           "(vendor ROMFS in recovery, vendor FAT image in public, E10 blocks in the reserved tail)")
    m = re.search(r"firmware use: (\d+) bytes \(([\d.]+)%", lay.stdout)
    expect(m is not None, "layout.py reports the S02 firmware use")
    # Negative control: the with-filesystem image is not a firmware-only image.
    neg = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header, "--uf2",
                          os.path.join(ref, "tufty2350-reference-with-filesystem.uf2")],
                         capture_output=True, text=True)
    expect(neg.returncode == 1 and "lands in recovery" in neg.stdout,
           "layout.py rejects blocks outside the allowed partitions (with-filesystem UF2 as firmware-only)")

    # ---- symbols, frozen modules, routing ----
    syms = aud.symbols(elf)
    for s in S02_SYMBOLS + EARLIER_SYMBOLS:
        expect(s in syms, "symbol %s is linked" % s)
    expect(syms.get("staging", (0, ""))[1] in "bB" and syms.get("zf_stack", (0, ""))[1] in "bB",
           "staging buffer and service stack are static SRAM (.bss)")
    for s in ("staging", "zf_stack", "unit"):
        if s in syms:
            expect(SRAM_START <= syms[s][0] < SRAM_END, "%s at 0x%08x is in SRAM" % (s, syms[s][0]))
    with open(elf, "rb") as f:
        blob = f.read()
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    expect(b"Pimoroni Tufty 2350 (ZenibaOS S02 storage)" in blob
           and b"Pimoroni Tufty 2350 (ZenibaOS P08 lifecycle)" not in blob,
           "board name identifies the S02 image")
    expect(b"PRIVATE_BYTES\0" in blob and b"_zeniba_flash\0" in blob,
           "the boot mount sizes the private littlefs from _zeniba_flash.PRIVATE_BYTES")
    # The frozen boot mount is the tested one: zeniba_storage's recovery
    # text and confirmation token, and the call from _boot_fat.py.
    expect(b"does not hold a volume this firmware can mount" in blob and b"ERASE PRIVATE" in blob
           and b"mount_boot\0" in blob and b"format_private\0" in blob,
           "the non-destructive boot mount (zeniba_storage) is frozen and called")
    expect(b"mkfs\0" in blob, "the boot mount can still format an erased partition")

    xr = aud.xrefs(base + ".elf.map")

    def users(sym):
        return sorted(os.path.basename(u) for u in xr.get(sym, [])[1:])

    with open(os.path.join(a.out, "xref.txt"), "w") as f:
        for sym in ("flash_range_erase", "flash_range_program", "__wrap_flash_range_erase",
                    "__wrap_flash_range_program", "zf_write", "zf_write_ex", "zf_msc_write", "zf_msc_read",
                    "zf_program", "zf_erase", "zf_read",
                    "zf_resolve", "multicore_lockout_start_timeout_us", "multicore_lockout_start_blocking",
                    "flash_do_cmd", "flash_start_xip"):
            f.write("%s: %s\n" % (sym, " ".join(users(sym)) or "-"))
    for sym in ("flash_range_erase", "flash_range_program"):
        expect(users(sym) == ["zeniba_flash_rp2.c.o"],
               "only the service port reaches the SDK %s (%s)" % (sym, users(sym)))
        # The guard that routes a stray caller through the service is linked
        # only when such a caller exists; the garbage collector drops it now.
        expect(not users("__wrap_" + sym) and "__wrap_" + sym not in syms,
               "nothing calls %s outside the service, so its __wrap_ guard is not even linked (%s)"
               % (sym, users("__wrap_" + sym)))
    expect(set(users("zf_write")) == {"rp2_flash.c.o"},
           "rp2.Flash writeblocks uses zf_write (%s)" % users("zf_write"))
    expect(users("zf_msc_write") == ["msc_disk.c.o"] and users("zf_msc_read") == ["msc_disk.c.o"]
           and users("zf_write_ex") == ["zeniba_blockdev.c.o"],
           "USB disk READ10/WRITE10 go through zeniba_blockdev.c and zf_write_ex (%s, %s)"
           % (users("zf_msc_write"), users("zf_write_ex")))
    # The WRITE10 busy-retry budget belongs to one command: msc_disk.c's
    # tud_msc_new_command_cb overrides the driver's weak default (the cross
    # reference names the defining file first; the weak definer is not
    # listed as a caller), and the patched driver calls it (checked in the
    # disassembly below).
    ncb = [os.path.basename(u) for u in xr.get("tud_msc_new_command_cb", [])]
    expect(ncb[:1] == ["msc_disk.c.o"] and users("zf_msc_new_command") == ["msc_disk.c.o"],
           "msc_disk.c's command-scope callback is the linked definition and calls zf_msc_new_command (%s)" % ncb)
    expect(set(users("zf_program")) >= {"rp2_flash.c.o"} and set(users("zf_erase")) >= {"rp2_flash.c.o"},
           "rp2.Flash program and ioctl erase use the service")
    expect("zeniba_blockdev.c.o" in users("zf_read"), "USB disk READ10 reads through zf_read")
    # pico_flash's flash.c references the lockout from flash_safe_execute(),
    # which nothing links.
    expect(set(users("multicore_lockout_start_timeout_us")) <= {"zeniba_flash_rp2.c.o", "flash.c.o"}
           and "flash_safe_execute" not in syms,
           "only the service starts a flash lockout with a timeout; flash_safe_execute is not linked (%s)"
           % users("multicore_lockout_start_timeout_us"))
    expect(set(users("multicore_lockout_start_blocking")) <= {"rp2_flash.c.o"},
           "the only other lockout is rp2_flash_set_timing_for_freq (machine.freq), which writes no flash")
    p08_xr = aud.xrefs(p08 + ".elf.map")
    expect(sorted(os.path.basename(u) for u in p08_xr.get("flash_range_erase", [])[1:])
           == ["msc_disk.c.o", "rp2_flash.c.o"],
           "P08 called the SDK erase from rp2_flash.c and msc_disk.c directly (comparison point)")

    # ---- the masked section runs from RAM, on both cores ----
    funcs = parse_dis(base + ".dis")
    addrs = by_addr(funcs)
    # The patched TinyUSB calls the command-scope callback on a bus reset
    # (mscd_reset), on a BOT reset (mscd_control_xfer_cb, with the static
    # proc_bot_reset inlined or not) and on each valid CBW (mscd_xfer_cb).
    scope_callers = sorted(n for n in funcs if "tud_msc_new_command_cb" in call_sequence(funcs, addrs, n))
    expect("mscd_reset" in scope_callers and "mscd_xfer_cb" in scope_callers
           and ("mscd_control_xfer_cb" in scope_callers or "proc_bot_reset" in scope_callers),
           "TinyUSB calls tud_msc_new_command_cb on bus reset, BOT reset and each CBW (%s)" % scope_callers)
    flash_end = syms["__flash_binary_end"][0]
    reached, bad, indirect = ram_closure(funcs, addrs, RAM_ROOTS, flash_end)
    with open(os.path.join(a.out, "ram-closure.txt"), "w") as f:
        for n in sorted(reached, key=reached.get):
            f.write("0x%08x %s\n" % (reached[n], n))
        for b in bad:
            f.write("BAD %s\n" % b)
    for b in bad[:10]:
        print("     " + b)
    expect(not bad, "%d functions reachable from the masked section and the lockout victim are all in SRAM, "
           "no literal points into flash (%d indirect calls: ROM table and SDK RAM callbacks)" % (len(reached), indirect))
    for must in ("flash_range_erase", "flash_range_program", "flash_save_hardware_state",
                 "flash_restore_hardware_state", "xip_cache_clean_all", "zf_port_qmi_restore"):
        expect(must in reached, "%s is in the RAM closure" % must)
    p08_funcs = parse_dis(p08 + ".dis")
    p08_syms = aud.symbols(p08 + ".elf")
    _r, p08_bad, _i = ram_closure(p08_funcs, by_addr(p08_funcs), ("multicore_lockout_handler",),
                                  p08_syms["__flash_binary_end"][0])
    expect(any("multicore_fifo_push_blocking_inline" in b for b in p08_bad),
           "P08's lockout victim called multicore_fifo_push_blocking_inline in flash after its echo "
           "(fixed here; %s)" % "; ".join(p08_bad))

    # Order around the masked section, in every function that enters it:
    # park, mask, switch stacks, unmask, release.
    entering = [n for n in funcs if "zf_port_run_on_sram_stack" in call_sequence(funcs, addrs, n)
                and n != "zf_port_run_on_sram_stack"]
    expect(len(entering) >= 1, "found the functions that enter the masked section (%s)" % entering)
    for n in entering:
        seq = [c for c in call_sequence(funcs, addrs, n)
               if c in ("zf_port_park_peer", "zf_port_mask", "zf_port_run_on_sram_stack",
                        "zf_port_unmask", "zf_port_release_peer")]
        ok = True
        for i, c in enumerate(seq):
            if c == "zf_port_run_on_sram_stack":
                ok &= i >= 1 and seq[i - 1] == "zf_port_mask"
                ok &= i + 1 < len(seq) and seq[i + 1] == "zf_port_unmask"
                ok &= "zf_port_park_peer" in seq[:i]
            if c == "zf_port_release_peer":
                ok &= i >= 1 and seq[i - 1] == "zf_port_unmask"
        expect(ok, "%s: park, mask, SRAM stack, unmask, release (%s)" % (n, " ".join(seq)))
    tramp = [op + " " + args for _a, op, args in funcs.get("zf_trampoline", {"insns": []})["insns"]]
    expect(any(t.startswith("msr") and "MSPLIM" in t.upper() for t in tramp)
           and any(t.startswith("mov") and t.split()[1].startswith("sp") for t in tramp),
           "the trampoline switches SP and clears MSPLIM (%s)" % "; ".join(tramp))
    victim = funcs.get("multicore_lockout_handler", {"insns": []})["insns"]
    expect(not any(op.startswith("bl") for _a, op, _x in victim),
           "the lockout victim handler makes no calls: the FIFO push is inline")

    # ---- the DMA ownership guard ----
    # zf_dma_guard_init() clears ACCESSCTRL_DMA.DMA before main(): it must be
    # in the constructor table runtime_init() walks, and the admission check
    # in RAM must read ACCESSCTRL (0x40060000 + 0x44) itself.
    ctor = syms.get("zf_dma_guard_init", (None, ""))[0]
    lo = syms.get("__init_array_start", (None, ""))[0]
    hi = syms.get("__init_array_end", (None, ""))[0]
    entries = []
    if lo is not None and hi is not None and hi > lo:
        dump = run("arm-none-eabi-objdump", "-s", "--start-address=0x%x" % lo, "--stop-address=0x%x" % hi, elf)
        for line in dump.splitlines():
            parts = line.split()
            if len(parts) >= 2 and re.fullmatch(r"[0-9a-f]{8}", parts[0]):
                for w in parts[1:5]:
                    if re.fullmatch(r"[0-9a-f]{8}", w):
                        entries.append(int.from_bytes(bytes.fromhex(w), "little"))
    expect(ctor is not None and (ctor | 1) in entries,
           "the DMA ownership guard constructor zf_dma_guard_init is in the constructor table (%d entries)"
           % len(entries))
    walker = [x for _a, op, x in funcs.get("runtime_init", {"insns": []})["insns"] if op == ".word"]
    expect(lo is not None and hi is not None and "0x%08x" % lo in walker and "0x%08x" % hi in walker,
           "runtime_init walks __init_array_start..__init_array_end")
    guard_body = funcs.get("zf_dma_guard_init", {"insns": []})["insns"]
    expect(any(op == "str" and "#68" in x for _a, op, x in guard_body)
           and any(op == ".word" and x == "0x40060000" for _a, op, x in guard_body),
           "zf_dma_guard_init writes ACCESSCTRL_DMA (0x40060044)")
    check_lits = [x for _a, op, x in funcs.get("zf_port_dma_check", {"insns": []})["insns"] if op == ".word"]
    expect("0x40060000" in check_lits, "the admission check in RAM reads ACCESSCTRL itself")

    # ---- the runtime is P08's ----
    mine = map_sections(base + ".elf.map", RUNTIME_OBJECTS)
    theirs = map_sections(p08 + ".elf.map", RUNTIME_OBJECTS)
    expect(len(theirs) > 40, "found %d runtime input sections in P08" % len(theirs))
    expect(mine == theirs, "runtime adapter, relay, loader and operation table sections have P08's sizes "
           "(differ: %s)" % sorted(k for k in set(mine) | set(theirs) if mine.get(k) != theirs.get(k))[:6])

    # ---- memory ----
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(p08 + ".elf")
    lines = ["image sha256 %s" % digest]
    for sec in (".text", ".rodata", ".data", ".bss", ".ram_vector_table", ".uninitialized_data"):
        m_ = mine_s.get(sec, (0, 0))[1]
        t_ = theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s p08=%8d s02=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_p08 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM (.data + .bss + .uninitialized_data): p08=%d s02=%d delta=%+d" % (
        static_p08, static, static - static_p08))
    lines.append("firmware partition use: %d of %d bytes" % (flash_end - FLASH_START, 0x200000))
    with open(os.path.join(a.out, "memory.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    # Staging (4 KiB), service stack (2 KiB), service state, and the code
    # that must run from SRAM (.data holds .time_critical): the masked
    # section, the DMA rule inlined into it, and the SDK lockout victim.
    expect(0 < static - static_p08 <= 10 * 1024, "S02 adds at most 10 KiB of static SRAM (%+d: .data %+d, .bss %+d)" % (
        static - static_p08, mine_s.get(".data", (0, 0))[1] - theirs_s.get(".data", (0, 0))[1],
        mine_s.get(".bss", (0, 0))[1] - theirs_s.get(".bss", (0, 0))[1]))

    with open(os.path.join(a.out, "report.txt"), "w") as f:
        f.write("\n".join(aud.report) + "\n")
    print("image sha256 %s" % digest)
    if aud.failures:
        print("%d check(s) failed" % len(aud.failures), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
