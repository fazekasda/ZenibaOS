#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS U01 launcher image.

Inspects the built ELF, UF2 and disassembly without running them and
compares them with the S05 image they extend:

  * identity: board name and version string;
  * layout: the S02 layout tool on both images, firmware growth;
  * the frozen code is the tested source: every string constant of the
    U01 main.py and zeniba_shell.py, and of the S03-S06 modules the shell
    uses, is in the image, and the module names are frozen;
  * the shell and recovery are firmware-resident: every UF2 block except
    the E10 block lies in the firmware partition, none in the public or
    private partition, and the shell, recovery and boot modules are in the
    flashed bytes;
  * S05's gate is kept: rp2.Flash reads, writes and erases consult
    zd_firmware_access, the MSC callbacks ask zd_state, zd_export checks
    the boot kind, the FAT mount table, both supervisor slots and the radio;
  * S06's close fix is kept: file_obj_ioctl clears the file's FATFS
    pointer after a failed f_close(), which the S05 image's does not;
  * U01's runtime rule is linked: zeniba_register_package calls
    zeniba_sv_launch_pending and carries the system-code message;
  * the seam bindings are linked: _zeniba.owner(), queued() and resume()
    call zeniba_sv_owner, zeniba_sv_queued and zeniba_sv_resume_foreground,
    which the Rust library exports, and the shell's extension names are in
    the image;
  * no other function changed size, none was added, static SRAM is S05's;
  * no credentials: the synthetic fixture network is not in the image.

Writes report.txt, memory.txt, layout.txt, xref.txt and picotool.txt to
--out. Any failed check exits 1. docs/launcher.md explains each check.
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
          "zeniba_storage.py", "zeniba_net.py", "zeniba_disk.py", "zeniba_packages.py", "zeniba_wifi.py",
          "zeniba_shell.py", "zeniba_ui.py", "zeniba_icons.py")
FORBIDDEN = (b"lab-net", b"synthetic-key-1", b'{"v": 1, "selected"')


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def close_path(dis):
    """Instructions of file_obj_ioctl after its call to f_close."""
    with open(dis) as f:
        body = f.read()
    at = body.find("<file_obj_ioctl>:\n")
    if at < 0:
        return None
    fn = body[at:body.find("\n\n", at)]
    call = fn.find("<f_close>")
    return ([" ".join(l.split("\t")[2:]).strip() for l in fn[call:].splitlines()[1:9]]
            if call >= 0 else None)


def clears_fs(ins):
    zero = [re.match(r"movs\s+(r\d+), #0$", i) for i in ins]
    for n, m in enumerate(zero):
        if m and any(re.match(r"str\s+%s, \[r\d+, #4\]$" % m.group(1), j) for j in ins[n + 1:n + 3]):
            return True
    return False


def uf2_blocks(raw):
    blocks = {}
    for i in range(0, len(raw), 512):
        m0, m1, fl, ad, size = struct.unpack_from("<IIIII", raw, i)
        if m0 == 0x0A324655 and m1 == 0x9E5D5157 and not fl & 1:
            blocks[ad] = raw[i + 32:i + 32 + size]
    return blocks


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--s05", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--s05-audit", required=True)
    p.add_argument("--modules", nargs="+", required=True, help="every source the U01 image freezes and the shell uses")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    s05a = load_module("s05_audit", a.s05_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-u01-launcher")
    s05 = os.path.join(a.s05, "zenibaos-s05-usbdisk")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()
    with open(s05 + ".uf2", "rb") as f:
        s05_digest = hashlib.sha256(f.read()).hexdigest()

    # ---- identity and layout ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-u01" in info, "UF2 version string names the U01 image")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, as in S03")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(b"Pimoroni Tufty 2350 (ZenibaOS U01 launcher)" in blob
           and b"(ZenibaOS S05 USB disk)" not in blob and b"(ZenibaOS S03 volumes)" not in blob,
           "board name identifies the U01 image")
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", s05 + ".elf", "--uf2", s05 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: U01 and S05 images fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 2, "layout.py reports both images' firmware use (%r)" % uses)

    # ---- frozen sources ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in a.modules:
        consts = s05a.string_constants(path)
        if path.endswith("-main.py") and not consts:
            # U01's main.py only imports and calls the shell.
            expect(b"zeniba_shell\0" in blob and b"ZenibaOS: boot selection foreground" not in blob,
                   "main.py: the shell's qstr is linked and the S05 main.py's boot line is gone")
            continue
        if path.endswith("-zeniba_ui.py") and not consts:
            # UI01's drawing module has no string long enough to look for.
            # The names of its functions are qstrs of the image instead.
            with open(path) as f:
                names = [n.name for n in ast.parse(f.read()).body if isinstance(n, ast.FunctionDef)]
            missing = [n for n in names if n.encode() + b"\0" not in blob]
            expect(names and not missing, "zeniba_ui.py: all %d function names are in the image (missing %r)"
                   % (len(names), missing[:3]))
            continue
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))

    # ---- firmware-resident shell and recovery ----
    blocks = uf2_blocks(raw)
    tail = [ad for ad in blocks if ad >= PRIVATE_END]
    expect(len(tail) == 1 and "E10" in lay.stdout,
           "one block in the reserved tail, the E10 block layout.py accepted (%s)" % ["0x%08x" % t for t in tail])
    for ad in tail:
        del blocks[ad]
    addrs = sorted(blocks)
    expect(addrs and all(FLASH_START <= ad and ad + len(blocks[ad]) <= FIRMWARE_END for ad in addrs),
           "every other UF2 block lies in the firmware partition (%d blocks)" % len(addrs))
    expect(not any(PUBLIC_START <= ad < PRIVATE_END for ad in addrs),
           "the image writes nothing into the public or private partition")
    image = bytearray(FIRMWARE_END - FLASH_START)
    for ad, payload in blocks.items():
        image[ad - FLASH_START:ad - FLASH_START + len(payload)] = payload
    for name in ("zeniba_shell.py", "zeniba_ui.py", "zeniba_icons.py", "zeniba_recovery.py", "zeniba_disk.py", "main.py", "_boot_fat.py"):
        at = bytes(image).find(name.encode() + b"\0")
        expect(at >= 0, "%s is in the flashed firmware partition" % name)

    # ---- linked code: S05 gate, S06 fix, U01 rule ----
    funcs = s05a.parse_dis(base + ".dis")
    faddrs = {f["addr"]: n for n, f in funcs.items()}
    xref = []

    def calls_(name):
        c = s05a.callees(funcs, faddrs, name)[0] if name in funcs else []
        xref.append("%s -> %s" % (name, ", ".join(sorted(set(c)))))
        return c

    for fn in ("rp2_flash_readblocks", "rp2_flash_writeblocks", "rp2_flash_ioctl"):
        expect("zd_firmware_access" in calls_(fn), "S05: %s consults the ownership gate" % fn)
    for cb in ("tud_msc_test_unit_ready_cb", "tud_msc_read10_cb", "tud_msc_write10_cb", "tud_msc_rdwr10_check_cb"):
        expect(s05a.reaches(funcs, faddrs, cb, "zd_state", 2), "S05: %s asks who owns the disk" % cb)
    exp = calls_("zd_export")
    for hook in ("zd_disk_boot", "zd_port_fat_mounted", "zd_port_guests_idle", "zd_port_radio_off"):
        expect(hook in exp, "S05: zd_export checks %s" % hook)
    expect(calls_("zd_port_guests_idle").count("zeniba_sv_occupant") == 2, "S05: both supervisor slots are read")
    mine_close, theirs_close = close_path(base + ".dis"), close_path(s05 + ".dis")
    expect(mine_close is not None and clears_fs(mine_close),
           "S06: file_obj_ioctl stores 0 to the file's FATFS pointer after f_close() fails")
    expect(theirs_close is not None and not clears_fs(theirs_close),
           "S05's file_obj_ioctl does not: the store comes from the S06 patch")
    reg = calls_("zeniba_register_package")
    expect("zeniba_sv_launch_pending" in reg and "mp_raise_OSError" in reg,
           "U01: zeniba_register_package asks the supervisor for a pending launch and raises OSError")
    expect(b"register after run(): system code only" in blob, "U01: the system-code refusal is linked")
    expect("zeniba_sv_launch_pending" in funcs, "U01: zeniba_sv_launch_pending is exported by the Rust library")
    # The U01 shell seams: three _zeniba bindings over the supervisor's
    # instance data and its Home hold. They are in firmware/runtime, so the
    # S05 image has them too and the size comparison below is unchanged.
    for binding, export in (("zeniba_owner", "zeniba_sv_owner"), ("zeniba_queued", "zeniba_sv_queued"),
                            ("zeniba_resume", "zeniba_sv_resume_foreground")):
        expect(export in funcs, "seams: %s is exported by the Rust library" % export)
        expect(export in calls_(binding), "seams: %s calls %s" % (binding, export))
    for qstr in (b"owner\0", b"queued\0", b"resume\0", b"zeniba_procman\0", b"zeniba_power\0"):
        expect(qstr in blob, "seams: the name %r is linked" % qstr[:-1].decode())
    with open(os.path.join(a.out, "xref.txt"), "w") as f:
        f.write("\n".join(xref) + "\n")

    # ---- no credentials ----
    with open(base + ".elf.map", "rb") as f:
        linkmap = f.read()
    for marker in FORBIDDEN:
        expect(marker not in blob and marker not in raw and marker not in linkmap,
               "no %r in the ELF, UF2 or link map" % marker.decode())

    # ---- nothing else changed ----
    mine = {n: v[1] for n, v in s05a.symbols(elf, run).items()}
    theirs = {n: v[1] for n, v in s05a.symbols(s05 + ".elf", run).items()}
    fset = set()
    for line in run("arm-none-eabi-nm", "-S", "--defined-only", elf).splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in "tTwW":
            fset.add(parts[3])
    common = sorted(set(mine) & set(theirs))
    fdiff = [n for n in common if mine[n] != theirs[n] and n in fset]
    expect(len(common) > 1000 and fdiff == ["file_obj_ioctl"],
           "%d symbols in both images; only file_obj_ioctl (S06) changed size (%s)" % (len(common), fdiff[:6]))
    added = sorted(n for n in set(mine) - set(theirs) if n in fset)
    expect(not added, "no function added (%s)" % added[:6])
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(s05 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw)), "s05 image sha256 %s" % s05_digest]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s s05=%8d u01=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_s05 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: s05=%d u01=%d delta=%+d" % (static_s05, static, static - static_s05))
    if len(uses) == 2:
        lines.append("firmware partition use: u01=%d s05=%d delta=%+d, %d bytes free"
                     % (uses[0], uses[1], uses[0] - uses[1], FIRMWARE_END - FLASH_START - uses[0]))
        expect(0 < uses[0] - uses[1] <= 96 * 1024,
               "U01 adds frozen bytecode (shell, S04, S06): %+d bytes, at most 96 KiB" % (uses[0] - uses[1]))
    expect(static == static_s05, "static SRAM unchanged from S05 (%+d)" % (static - static_s05))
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
