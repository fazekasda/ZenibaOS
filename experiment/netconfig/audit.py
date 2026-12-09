#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Artifact checks for the ZenibaOS S06 saved network configuration image.

Inspects the built ELF, UF2 and link outputs without running them and
compares them with the S03 image they extend:

  * identity: board name, version string, embedded block devices;
  * layout: the S02 layout tool on both images, firmware growth;
  * the frozen code is the tested source: every string constant of the S06
    main.py and zeniba_wifi.py, and of the unchanged S03 boot modules, is in
    the image, and the module names are frozen;
  * recovery and the boot reader stay available: every UF2 block except the
    E10 block lies in the firmware partition and none in the public or
    private partition;
  * no credentials: none of the synthetic test SSIDs or keys, and no Wi-Fi
    record, is in the image;
  * one C change, the S06 patch to the pinned vfs_fat_file.c: the image
    ships the patch it was built with, byte-identical to the repository's,
    and the patched source; file_obj_ioctl is the only function whose size
    changed, and its linked code clears the file's FATFS pointer on the
    branch where f_close() failed, which S03's does not; nothing else
    changed size, no function was added, and static SRAM is the same.

Writes report.txt, memory.txt, layout.txt and picotool.txt to --out. Any
failed check exits 1. docs/network-config.md explains each check.
"""

import argparse
import hashlib
import re as _re
import importlib.util
import os
import re
import subprocess
import sys

FLASH_START = 0x10000000
FIRMWARE_END = 0x10200000
PUBLIC_START, PRIVATE_END = 0x10300000, 0x10FFE000
FROZEN = ("_boot_fat.py", "main.py", "zeniba_volumes.py", "zeniba_settings.py", "zeniba_recovery.py",
          "zeniba_storage.py", "zeniba_p08.py", "zeniba_net.py", "zeniba_wifi.py")
# The synthetic identities of the host fixtures, and markers of a Wi-Fi
# record. None may be linked into an image.
FORBIDDEN = (b"zeniba-synthetic-", b"synthetic-passphrase", b"synthetic-wrong-key", b'{"v": 1, "selected"')


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--image", required=True)
    p.add_argument("--s03", required=True)
    p.add_argument("--layout", required=True, help="experiment/storage/layout.py")
    p.add_argument("--layout-header", required=True)
    p.add_argument("--p07-audit", required=True)
    p.add_argument("--s03-audit", required=True)
    p.add_argument("--patch", required=True, help="experiment/netconfig/c/vfs-fat-close-invalidates.patch")
    p.add_argument("--modules", nargs="+", required=True, help="the S06 sources frozen into the image")
    p.add_argument("--s03-modules", nargs="+", required=True, help="the S03 sources the image keeps")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    aud = load_module("p07_audit", a.p07_audit)
    s03a = load_module("s03_audit", a.s03_audit)
    expect, run = aud.expect, aud.run

    base = os.path.join(a.image, "zenibaos-s06-netconfig")
    s03 = os.path.join(a.s03, "zenibaos-s03-volumes")
    for ext in (".uf2", ".elf", ".elf.map", ".dis"):
        expect(os.path.isfile(base + ext), "image has %s" % ext)
    elf, uf2 = base + ".elf", base + ".uf2"
    with open(uf2, "rb") as f:
        raw = f.read()
    digest = hashlib.sha256(raw).hexdigest()
    with open(s03 + ".uf2", "rb") as f:
        s03_digest = hashlib.sha256(f.read()).hexdigest()

    # ---- identity ----
    info = run("picotool", "info", "-a", uf2)
    with open(os.path.join(a.out, "picotool.txt"), "w") as f:
        f.write(info)
    expect("zenibaos-s06" in info, "UF2 version string names the S06 image")
    expect(re.search(r"embedded drive:\s+0x10200000-0x10300000 \(1024K\): ROMFS", info) is not None,
           "picotool: ROMFS drive is the recovery partition, as in S03")
    expect(re.search(r"embedded drive:\s+0x10300000-0x10ffe000 \(13304K\): MicroPython", info) is not None,
           "picotool: rp2.Flash drive is public + private, reserved tail excluded, as in S03")
    with open(elf, "rb") as f:
        blob = f.read()
    expect(b"Pimoroni Tufty 2350 (ZenibaOS S06 netconfig)" in blob
           and b"Pimoroni Tufty 2350 (ZenibaOS S03 volumes)" not in blob, "board name identifies the S06 image")

    # ---- layout ----
    lay = subprocess.run([sys.executable, "-I", a.layout, "--layout", a.layout_header,
                          "--elf", elf, "--uf2", uf2, "--elf", s03 + ".elf", "--uf2", s03 + ".uf2"],
                         capture_output=True, text=True)
    with open(os.path.join(a.out, "layout.txt"), "w") as f:
        f.write(lay.stdout + lay.stderr)
    expect(lay.returncode == 0, "layout.py: S06 and S03 images fit the V1 layout")
    uses = [int(u) for u in re.findall(r"firmware use: (\d+) bytes", lay.stdout)]
    expect(len(uses) == 2, "layout.py reports both images' firmware use (%r)" % uses)

    # ---- frozen modules ----
    for name in FROZEN:
        expect(name.encode() + b"\0" in blob, "frozen module %s" % name)
    for path in a.modules + a.s03_modules:
        consts = s03a.string_constants(path)
        missing = [c for c in consts if c.encode() not in blob]
        expect(consts and not missing, "%s: all %d string constants are in the image (missing %r)"
               % (os.path.basename(path).split("-", 1)[-1], len(consts), missing[:3]))
    expect(b"boot_read\0" in blob and b"/wifi.new" in blob,
           "main.py calls the boot reader, and the save path's temporary name is linked")

    # ---- recovery and the boot reader stay available ----
    blocks = s03a.uf2_image(uf2)
    tail = [ad for ad in blocks if ad >= PRIVATE_END]
    expect(len(tail) == 1 and "E10" in lay.stdout,
           "one block in the reserved tail, the E10 block layout.py accepted (%s)" % ["0x%08x" % t for t in tail])
    for ad in tail:
        del blocks[ad]
    addrs = sorted(blocks)
    expect(addrs and all(FLASH_START <= ad and ad + len(blocks[ad]) <= FIRMWARE_END for ad in addrs),
           "every other UF2 block lies in the firmware partition (%d blocks, 0x%08x-0x%08x)"
           % (len(addrs), addrs[0], addrs[-1] + len(blocks[addrs[-1]])))
    expect(not any(PUBLIC_START <= ad < PRIVATE_END for ad in addrs),
           "the image writes nothing into the public or private partition, so it carries no wifi.json")
    image = bytearray(FIRMWARE_END - FLASH_START)
    for ad, payload in blocks.items():
        image[ad - FLASH_START:ad - FLASH_START + len(payload)] = payload
    for name in ("zeniba_wifi.py", "zeniba_recovery.py", "main.py", "_boot_fat.py"):
        at = bytes(image).find(name.encode() + b"\0")
        expect(at >= 0, "%s is in the flashed firmware partition at 0x%08x"
               % (name, FLASH_START + at if at >= 0 else 0))

    # ---- no credentials ----
    with open(base + ".elf.map", "rb") as f:
        linkmap = f.read()
    for marker in FORBIDDEN:
        expect(marker not in blob and marker not in raw and marker not in linkmap,
               "no %r in the ELF, UF2 or link map" % marker.decode())

    # ---- the one C change: provenance and linked code ----
    share = os.path.join(a.image, "share", "zenibaos")
    with open(a.patch, "rb") as f:
        patch = f.read()
    shipped = os.path.join(share, "vfs-fat-close-invalidates.patch")
    expect(os.path.isfile(shipped) and open(shipped, "rb").read() == patch,
           "the image ships the patch it was built with, identical to the repository's (sha256 %s)"
           % hashlib.sha256(patch).hexdigest())
    src = os.path.join(share, "vfs_fat_file.c")
    text = open(src).read() if os.path.isfile(src) else ""
    close = text[text.find("request == MP_STREAM_CLOSE"):][:900]
    expect("ZenibaOS S06: the file is closed even when f_close() fails." in close
           and close.count("self->fp.obj.fs = NULL;") == 1 and text.count("self->fp.obj.fs = NULL;") == 1,
           "the patched vfs_fat_file.c clears fp.obj.fs once, in the MP_STREAM_CLOSE error path")

    def close_path(dis):
        """Instructions of file_obj_ioctl after its call to f_close."""
        with open(dis) as f:
            body = f.read()
        at = body.find("<file_obj_ioctl>:\n")
        if at < 0:
            return None
        fn = body[at:body.find("\n\n", at)]
        call = fn.find("<f_close>")
        # objdump lines: "addr:<TAB>bytes<TAB>mnemonic<TAB>operands"
        return ([" ".join(l.split("\t")[2:]).strip() for l in fn[call:].splitlines()[1:9]]
                if call >= 0 else None)

    def clears_fs(ins):
        zero = [_re.match(r"movs\s+(r\d+), #0$", i) for i in ins]
        for n, m in enumerate(zero):
            if m and any(_re.match(r"str\s+%s, \[r\d+, #4\]$" % m.group(1), j) for j in ins[n + 1:n + 3]):
                return True
        return False

    mine_close, theirs_close = close_path(base + ".dis"), close_path(s03 + ".dis")
    expect(mine_close is not None and clears_fs(mine_close),
           "linked file_obj_ioctl stores 0 to the file's FATFS pointer after f_close() fails (%s)"
           % "; ".join(mine_close or []))
    expect(theirs_close is not None and not clears_fs(theirs_close),
           "S03's file_obj_ioctl does not: the store comes from the patch")

    mine, theirs = s03a.sized_symbols(elf, run), s03a.sized_symbols(s03 + ".elf", run)
    common = sorted(set(mine) & set(theirs))
    differ = [n for n in common if mine[n] != theirs[n]]
    # Frozen bytecode and qstr pools live in sized data symbols that grow
    # with the new module; every function but the patched one keeps S03's
    # size.
    funcs = set()
    for line in run("arm-none-eabi-nm", "-S", "--defined-only", elf).splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[2] in "tTwW":
            funcs.add(parts[3])
    fdiff = [n for n in differ if n in funcs]
    expect(len(common) > 1000 and fdiff == ["file_obj_ioctl"]
           and 0 < mine["file_obj_ioctl"] - theirs["file_obj_ioctl"] <= 16,
           "%d symbols in both images; only file_obj_ioctl changed size (%s: %+d bytes)"
           % (len(common), fdiff[:6], mine.get("file_obj_ioctl", 0) - theirs.get("file_obj_ioctl", 0)))
    added = sorted(n for n in set(mine) - set(theirs) if n in funcs)
    expect(not added, "no function added (%s)" % added[:6])
    mine_s, theirs_s = aud.section_sizes(elf), aud.section_sizes(s03 + ".elf")
    lines = ["image sha256 %s (%d bytes)" % (digest, len(raw)), "s03 image sha256 %s" % s03_digest]
    for sec in (".text", ".rodata", ".data", ".bss", ".uninitialized_data"):
        m_, t_ = mine_s.get(sec, (0, 0))[1], theirs_s.get(sec, (0, 0))[1]
        lines.append("%-22s s03=%8d s06=%8d delta=%+d" % (sec, t_, m_, m_ - t_))
    text_delta = mine_s.get(".text", (0, 0))[1] - theirs_s.get(".text", (0, 0))[1]
    expect(0 < text_delta <= 16, ".text grows only by the patched function (%+d bytes)" % text_delta)
    for sec in (".data", ".bss"):
        expect(mine_s.get(sec, (0, 0))[1] == theirs_s.get(sec, (0, 0))[1], "%s unchanged from S03" % sec)
    ram = (".data", ".bss", ".uninitialized_data")
    static = sum(mine_s.get(s, (0, 0))[1] for s in ram)
    static_s03 = sum(theirs_s.get(s, (0, 0))[1] for s in ram)
    lines.append("static SRAM: s03=%d s06=%d delta=%+d" % (static_s03, static, static - static_s03))
    if len(uses) == 2:
        lines.append("firmware partition use: s06=%d s03=%d delta=%+d, %d bytes free"
                     % (uses[0], uses[1], uses[0] - uses[1], FIRMWARE_END - FLASH_START - uses[0]))
        expect(0 < uses[0] - uses[1] <= 24 * 1024,
               "S06 adds frozen bytecode and the patched close: %+d bytes of firmware, at most 24 KiB"
               % (uses[0] - uses[1]))
    expect(static == static_s03, "static SRAM unchanged from S03 (%+d)" % (static - static_s03))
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
