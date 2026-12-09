#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS S05 USB disk image.

Inspects the built ELF, UF2, link map and disassembly without running them
and compares them with the S03 image they extend:

  * identity and layout, as for S03;
  * the frozen sources are the tested ones (string constants of main.py,
    zeniba_disk.py, _msc.py, zeniba_volumes.py and zeniba_recovery.py);
  * ownership in the linked code: every MSC callback and every rp2.Flash
    access consults zeniba_disk.c, the vendor ready flag is gone, and
    rp2.enable_msc() goes through the export checks;
  * the gestures as linked: the vendor double-tap constructor runs before
    main(), the disk-boot hook reads its flag, request() resets through
    powman_reset_into_msc(), the eject resets through the watchdog with the
    flag left clear, and nothing linked can change the boot ROM's BOOTSEL
    path (no OTP writes, no double-reset-to-BOOTSEL library);
  * the export checks read the supervisor's slots and the radio's poll
    pointer, and start USB;
  * the flash service is unchanged from S03.

Writes report.txt, memory.txt, layout.txt, xref.txt and picotool.txt to
--out. Any failed check exits 1. docs/usb-disk.md explains each check.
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
          "zeniba_storage.py", "zeniba_disk.py", "_msc.py")
SERVICE_PREFIXES = ("zf_", "run_masked", "multicore_lockout")

FUNC = re.compile(r"^([0-9a-f]{8}) <([^>]+)>:$")
INSN = re.compile(r"^ *([0-9a-f]+):\t[0-9a-f ]+\t(\S+)\s*(.*)$")
TARGET = re.compile(r"\b([0-9a-f]{8}) <([^>+]+)(\+0x[0-9a-f]+)?>")
BRANCH = re.compile(r"^(bl|blx|b|b\.w|b\.n|b(eq|ne|cs|cc|hs|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le)(\.w|\.n)?|cbz|cbnz)$")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def string_constants(path):
    with open(path) as f:
        tree = ast.parse(f.read())
    docs = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docs.add(id(first.value))
    return sorted({n.value for n in ast.walk(tree)
                   if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
                   and len(n.value) >= 6})


def parse_dis(path):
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
            if cur is not None:
                m = INSN.match(line)
                if m:
                    cur["insns"].append((int(m.group(1), 16), m.group(2), m.group(3)))
    return funcs


def veneer(funcs, name):
    for _a, op, args in funcs.get(name, {"insns": []})["insns"]:
        if op == ".word":
            return int(args.split()[0], 0) & ~1
    return None


def callees(funcs, addrs, name):
    """Direct branch targets (through veneers) and literal words."""
    out, lits = [], []
    for _a, op, args in funcs[name]["insns"]:
        if op == ".word":
            lits.append(int(args.split()[0], 0))
            continue
        if not BRANCH.match(op):
            continue
        m = TARGET.search(args)
        if not m or m.group(2) == name:
            continue
        t = m.group(2)
        hops = 0
        while t.endswith("_veneer") and hops < 4:
            ad = veneer(funcs, t)
            t = addrs.get(ad, t)
            hops += 1
        out.append(t)
    return out, lits


def reaches(funcs, addrs, root, target, depth=4):
    seen, todo = set(), [(root, 0)]
    while todo:
        n, d = todo.pop()
        if n == target:
            return True
        if n in seen or n not in funcs or d > depth:
            continue
        seen.add(n)
        for t in callees(funcs, addrs, n)[0]:
            todo.append((t, d + 1))
    return False


def symbols(elf, run):
    out = {}
    for line in run("arm-none-eabi-nm", "-S", elf).splitlines():
        parts = line.split()
        if len(parts) == 4:
            out[parts[3]] = (int(parts[0], 16), int(parts[1], 16), parts[2])
        elif len(parts) == 3:
            out.setdefault(parts[2], (int(parts[0], 16), 0, parts[1]))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--s03", required=True)
    p.add_argument("--layout", required=True)
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--modules", nargs="+", required=True)
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-s05-usbdisk")
    s03 = os.path.join(a.s03, "zenibaos-s03-volumes")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()

    # ---- identity and layout ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-s05" in info, "UF2 version string names the S05 image")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, as in S03")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(b"Pimoroni Tufty 2350 (ZenibaOS S05 USB disk)" in blob
           and b"(ZenibaOS S03 volumes)" not in blob, "board name identifies the S05 image")
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", s03 + ".elf", "--uf2", s03 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: S05 and S03 images fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 2, "layout.py reports both images' firmware use")

    # ---- frozen sources ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in a.modules:
        consts = string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))
    expect(b".fsbackup" not in blob, "the vendor _msc.py (FAT backup to /, inline export) is gone")

    # ---- linked code ----
    funcs = parse_dis(base + ".dis")
    addrs = {f["addr"]: n for n, f in funcs.items()}
    syms = symbols(elf, run)
    xref = []

    def calls_(name):
        c = callees(funcs, addrs, name)[0] if name in funcs else []
        xref.append("%s -> %s" % (name, ", ".join(sorted(set(c)))))
        return c

    def lits(name):
        return callees(funcs, addrs, name)[1] if name in funcs else []

    for cb in ("tud_msc_test_unit_ready_cb", "tud_msc_capacity_cb", "tud_msc_read10_cb", "tud_msc_write10_cb",
               "tud_msc_scsi_cb", "tud_msc_rdwr10_check_cb"):
        expect(cb in syms and syms[cb][2] == "T", "%s is the strong definition from msc_disk.c" % cb)
        calls_(cb)
        expect(reaches(funcs, addrs, cb, "zd_state", 2), "%s asks zeniba_disk.c who owns the disk" % cb)
    expect("zd_note_eject" in calls_("tud_msc_start_stop_cb"), "tud_msc_start_stop_cb ends disk mode on eject")
    expect("zf_msc_write" in calls_("tud_msc_write10_cb") and "zf_msc_read" in calls_("tud_msc_read10_cb"),
           "READ10/WRITE10 keep the S02 block rules and flash service")
    expect("tud_msc_rdwr10_check_cb" in calls_("mscd_xfer_cb"),
           "the TinyUSB driver checks the whole READ10/WRITE10 range before its data stage")
    expect("rp2_tud_set_msc_ready" not in syms, "the vendor ready flag (rp2_tud_set_msc_ready) is gone")
    for fn in ("rp2_flash_readblocks", "rp2_flash_writeblocks", "rp2_flash_ioctl"):
        expect("zd_firmware_access" in calls_(fn), "%s consults the ownership gate" % fn)
    expect("zeniba_disk_enable_msc" in calls_("rp2_enable_user_msc"), "rp2.enable_msc() goes through zeniba_disk")
    expect("zd_export" in calls_("zeniba_disk_enable_msc"), "zeniba_disk_enable_msc calls zd_export")
    exp = calls_("zd_export")
    for hook in ("zd_disk_boot", "zd_port_fat_mounted", "zd_port_guests_idle", "zd_port_radio_off",
                 "zd_port_usb_start"):
        expect(hook in exp, "zd_export checks %s" % hook)
    expect(calls_("zd_port_guests_idle").count("zeniba_sv_occupant") == 2,
           "guests idle: both supervisor slots are read")
    cyw = syms.get("cyw43_poll")
    expect(cyw is not None and cyw[0] in lits("zd_port_radio_off"), "radio off: reads cyw43_poll")
    expect("mp_usbd_init" in calls_("zd_port_usb_start"), "export starts USB (mp_usbd_init)")
    fat = syms.get("mp_fat_vfs_type")
    expect(fat is not None and fat[0] in lits("zd_port_fat_mounted"), "FAT check compares with mp_fat_vfs_type")

    # ---- gestures ----
    flag = syms.get("powman_wake_with_doubletap")
    expect(flag is not None and flag[0] in lits("zd_port_disk_boot"),
           "disk boot is powman's double-tap wake flag (0x%08x)" % (flag[0] if flag else 0))
    init_lo, init_hi = syms["__init_array_start"][0], syms["__init_array_end"][0]
    ps = syms.get("powman_startup")
    # The constructor table runtime_init() walks, as the disassembly lists it.
    words = [w & ~1 for w in lits("__init_array_start")]
    expect(ps is not None and ps[0] in words and init_hi > init_lo,
           "powman_startup (double-tap detection) is a constructor that runs before main()")
    expect(flag[0] in lits("powman_startup") if flag else False, "powman_startup sets the double-tap wake flag")
    expect(reaches(funcs, addrs, "zdm_request", "powman_reset_into_msc"),
           "request() resets through powman_reset_into_msc (flag set, watchdog reset)")
    expect("watchdog_reboot" in calls_("powman_reset_into_msc"), "powman_reset_into_msc resets via the watchdog")
    expect("watchdog_reboot" in calls_("zd_port_reboot"), "the eject resets via the watchdog")
    expect("powman_reset_into_msc" not in calls_("zd_port_reboot") and "powman_set_bits" not in calls_("zd_port_reboot"),
           "the eject reset leaves the double-tap flag clear: the next boot is normal")
    for bad in ("boot_double_tap_check", "rom_otp_access", "otp_access"):
        expect(bad not in syms, "%s is not linked" % bad)
    expect(not any(n.startswith("pico_bootsel_via_double_reset") for n in syms),
           "pico_bootsel_via_double_reset is not linked: double-tap stays disk mode, BOOTSEL stays in the boot ROM")
    otp = [n for n in syms if re.search(r"otp.*(write|access)|write.*otp", n, re.I)]
    expect(not otp, "no OTP write path is linked, so the boot ROM's BOOT+RESET path cannot be reconfigured (%r)"
           % otp[:4])

    with open(os.path.join(a.out, "xref.txt"), "w") as f:
        f.write("\n".join(xref) + "\n")

    # ---- recovery and UF2 placement ----
    blocks = {}
    for i in range(0, len(raw), 512):
        m0, m1, fl, ad, size = struct.unpack_from("<IIIII", raw, i)
        if m0 == 0x0A324655 and m1 == 0x9E5D5157 and not fl & 1:
            blocks[ad] = size
    inside = [ad for ad in blocks if ad < PRIVATE_END]
    expect(inside and all(FLASH_START <= ad < FIRMWARE_END for ad in inside)
           and not any(PUBLIC_START <= ad < PRIVATE_END for ad in blocks),
           "the image writes nothing into the public or private partition")

    # ---- flash service unchanged, memory ----
    mine = {n: v[1] for n, v in syms.items()}
    theirs = {n: v[1] for n, v in symbols(s03 + ".elf", run).items()}
    names = sorted(n for n in theirs if n.startswith(SERVICE_PREFIXES))
    differ = [n for n in names if mine.get(n) != theirs[n]]
    expect(len(names) > 20 and not differ, "%d flash-service symbols have S03's sizes (differ: %s)"
           % (len(names), differ[:6]))
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(s03 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw))]
    for sec in (".text", ".rodata", ".data", ".bss"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-10s s03=%8d s05=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_s03 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: s03=%d s05=%d delta=%+d" % (static_s03, static, static - static_s03))
    if len(uses) == 2:
        lines.append("firmware partition use: s05=%d s03=%d delta=%+d, %d bytes free"
                     % (uses[0], uses[1], uses[0] - uses[1], FIRMWARE_END - FLASH_START - uses[0]))
        expect(0 < uses[0] - uses[1] <= 32 * 1024, "S05 adds at most 32 KiB of firmware (%+d)" % (uses[0] - uses[1]))
    expect(0 <= static - static_s03 <= 256, "static SRAM grows by at most 256 bytes (%+d)" % (static - static_s03))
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
