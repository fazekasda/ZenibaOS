#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Builds the 16 MiB flash file of an emulated Tufty 2350 (emulator task E04).

  mkflash.py --uf2 FILE [--apps DIR] [--layout HEADER] --out FILE

The file holds, at the offsets of firmware/storage/zeniba_layout.h:

  firmware, recovery  the blocks of the UF2
  public              a new FAT volume (label TUFTY) with apps/ and assets/,
                      and the contents of --apps copied into apps/
  private, reserved   blank; the firmware formats private on first boot

Everything else is erased flash (0xFF). The RP2350-E10 block that picotool
puts first in a UF2 is left out. A UF2 that writes into the public, private or
reserved partition is rejected, as are malformed or incomplete ones.

--apps names a folder of package folders, such as a folder holding copies of
apps/clock and apps/minutely. All of it is copied except __pycache__, and
symlinks are followed. Names must be ASCII, or the volume would change them.

The same input gives the same bytes. The output is written to a temporary file
and renamed, so a failed run leaves no file and keeps an older one.

Needs mkfs.fat (dosfstools), mmd and mcopy (mtools) on PATH. From Python:

  import mkflash
  mkflash.build("zenibaos.uf2", "flash.bin", apps="apps")  # raises FlashError
"""

import argparse
import contextlib
import importlib.util
import io
import os
import struct
import subprocess
import sys
import tempfile

REPOSITORY = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_LAYOUT = os.path.join(REPOSITORY, "firmware", "storage", "zeniba_layout.h")

# The repository's layout check already parses the header and names the UF2
# constants. Use it, so there is one parser.
_spec = importlib.util.spec_from_file_location(
    "zeniba_storage_layout", os.path.join(REPOSITORY, "experiment", "storage", "layout.py"))
storage_layout = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(storage_layout)

# UF2 families an RP2350 flash image for this badge can hold.
FAMILIES = ("rp2350-arm-s", "data", "absolute")

# mtools and FatFs do not accept these in a name. mtools also reads [ ] as a
# pattern.
BAD_NAME_CHARACTERS = '"*/:<>?\\|[]'
# mtools asks on the terminal what to do with these.
DEVICE_NAMES = {"con", "aux", "nul", "prn"} | {p + str(n) for p in ("com", "lpt") for n in range(1, 10)}

# Date of every file on the volume: 1 January 2026, UTC.
TIMESTAMP = 1767225600


class FlashError(Exception):
    pass


def read_layout(header):
    """Returns the partitions as (name, start, end) and all the #defines."""
    storage_layout.failures.clear()
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            parts, defs = storage_layout.read_layout(header)
        for name in ("ZF_SECTOR_BYTES", "ZF_PAGE_BYTES", "ZF_E10_BLOCK_OFFSET"):
            defs[name]
    except KeyError as e:
        raise FlashError("%s: no #define for %s" % (header, e.args[0])) from None
    if storage_layout.failures:
        raise FlashError("%s: %s" % (header, "; ".join(storage_layout.failures)))
    return parts, defs


def apply_uf2(image, path, parts, defs):
    """Writes the blocks of the UF2 at `path` into `image`."""
    with open(path, "rb") as f:
        data = f.read()
    if not data or len(data) % 512:
        raise FlashError("%s: truncated or not a UF2: %d bytes is not a whole number of 512-byte blocks"
                         % (path, len(data)))
    xip = storage_layout.XIP_BASE
    page = defs["ZF_PAGE_BYTES"]
    written = {}
    number = total = 0  # position in the current run of numbered blocks
    for i in range(len(data) // 512):
        block = data[i * 512:(i + 1) * 512]
        magic0, magic1, flags, address, size, blockno, nblocks, family = struct.unpack_from("<8I", block)
        where = "%s: block %d" % (path, i)
        if (magic0, magic1, struct.unpack_from("<I", block, 508)[0]) != (
                storage_layout.UF2_MAGIC0, storage_layout.UF2_MAGIC1, storage_layout.UF2_MAGIC_END):
            raise FlashError("%s: bad magic number" % where)
        if (family == storage_layout.ABSOLUTE_FAMILY and flags & storage_layout.UF2_FLAG_FAMILY
                and address == xip + defs["ZF_E10_BLOCK_OFFSET"]):
            continue  # RP2350-E10 workaround, numbered apart from the image
        if number == total:
            number, total = 0, nblocks
        if blockno != number or nblocks != total or not total:
            raise FlashError("%s: is numbered %d of %d where %d of %d belongs; the file is incomplete"
                             % (where, blockno, nblocks, number, total))
        number += 1
        if flags & storage_layout.UF2_FLAG_NOT_MAIN_FLASH:
            continue
        if not flags & storage_layout.UF2_FLAG_FAMILY or storage_layout.FAMILIES.get(family) not in FAMILIES:
            raise FlashError("%s: unknown family 0x%08x, expected one of %s" % (where, family, ", ".join(FAMILIES)))
        if size != page:
            raise FlashError("%s: block size %d, expected %d" % (where, size, page))
        start = address - xip
        if start < 0 or start + size > len(image):
            raise FlashError("%s: 0x%08x+%d is outside flash" % (where, address, size))
        if start % page:
            raise FlashError("%s: address 0x%08x is not a multiple of %d" % (where, address, page))
        for name, first, end in parts:
            if name in ("public", "private", "reserved") and start < end and start + size > first:
                raise FlashError("%s: 0x%08x writes into the %s partition" % (where, address, name))
        payload = block[32:32 + size]
        if written.setdefault(start, payload) != payload:
            raise FlashError("%s: a second block has different data for 0x%08x" % (where, address))
        image[start:start + size] = payload
    if number != total:
        raise FlashError("%s: truncated: ends after block %d of %d" % (path, number, total))
    if not written:
        raise FlashError("%s: no blocks to write" % path)


def _run(command, env):
    try:
        # A new session has no terminal, so mtools can never stop to ask.
        p = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", start_new_session=True)
    except FileNotFoundError:
        raise FlashError("%s is not on PATH" % command[0]) from None
    if p.returncode:
        message = (p.stderr + p.stdout).strip()
        if "Disk full" in message or "No free cluster" in message:
            raise FlashError("the apps folder does not fit in the public volume")
        raise FlashError("%s failed: %s" % (command[0], message))


def _walk(source, target):
    """Yields (volume folder, subfolder names, file paths) in a fixed order."""
    folders, files, seen = [], [], {}
    for name in sorted(os.listdir(source)):
        path = os.path.join(source, name)
        if name == "__pycache__":
            continue
        if (any(c in BAD_NAME_CHARACTERS or ord(c) < 0x20 for c in name) or name.endswith((".", " "))):
            raise FlashError("%r: a FAT volume cannot hold this name" % path)
        if not name.isascii():
            raise FlashError("%r: the name is not ASCII" % path)
        if name.lower() in DEVICE_NAMES:
            raise FlashError("%r: a DOS device name cannot be used" % path)
        if seen.setdefault(name.casefold(), name) != name:
            raise FlashError("%r: differs only in case from %r, which FAT cannot hold" % (path, seen[name.casefold()]))
        if os.path.isdir(path):
            folders.append(name)
        elif os.path.isfile(path):
            files.append(path)
        else:
            raise FlashError("%r: not a file or folder" % path)
    yield target, folders, files
    for name in folders:
        yield from _walk(os.path.join(source, name), target + "/" + name)


def public_volume(defs, apps, work):
    """Returns the bytes of a new public volume, built in the folder `work`."""
    volume = os.path.join(work, "public.fat")
    with open(volume, "wb") as f:
        f.truncate(defs["ZF_PUBLIC_BYTES"])
    # A fixed environment: no user mtools configuration, fixed dates.
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": work, "LC_ALL": "C.UTF-8",
           "TZ": "UTC", "SOURCE_DATE_EPOCH": str(TIMESTAMP), "MTOOLS_SKIP_CHECK": "1"}
    _run(["mkfs.fat", "--invariant", "-F", "12", "-S", str(defs["ZF_SECTOR_BYTES"]), "-s", "1",
          "-f", "1", "-r", "512", "-n", "TUFTY", volume], env)
    # The boot creates these two if they are missing (docs/volumes.md).
    _run(["mmd", "-i", volume, "::apps", "::assets"], env)
    if apps is not None:
        if not os.path.isdir(apps):
            raise FlashError("%s: not a folder" % apps)
        for target, folders, files in _walk(os.path.abspath(apps), "::apps"):
            if folders:
                _run(["mmd", "-i", volume] + [target + "/" + name for name in folders], env)
            if files:
                _run(["mcopy", "-i", volume] + files + [target + "/"], env)
    with open(volume, "rb") as f:
        data = f.read()
    if len(data) != defs["ZF_PUBLIC_BYTES"]:
        raise FlashError("the public volume came out as %d bytes" % len(data))
    return data


def write_atomic(path, data):
    """Writes `data` to a temporary file and renames it to `path`. A symlink at
    `path` is replaced, never written through."""
    handle, temporary = tempfile.mkstemp(prefix=".mkflash-", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(handle, "wb") as f:
            # mkstemp makes the file private; give it the usual permissions.
            mask = os.umask(0)
            os.umask(mask)
            os.fchmod(f.fileno(), 0o666 & ~mask)
            f.write(data)
            # On disk before the rename: a crash must not leave an empty file.
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)


def replace_firmware(uf2, flash, layout=DEFAULT_LAYOUT):
    """Returns the bytes `flash` of a flash file with the firmware and recovery
    partitions erased and written from the UF2. The volumes are unchanged."""
    parts, defs = read_layout(layout)
    if len(flash) != defs["ZF_FLASH_BYTES"]:
        raise FlashError("the flash file has %d bytes, not %d" % (len(flash), defs["ZF_FLASH_BYTES"]))
    image = bytearray(flash)
    end = defs["ZF_PUBLIC_OFFSET"]  # apply_uf2 refuses blocks from here on
    image[:end] = b"\xff" * end
    apply_uf2(image, uf2, parts, defs)
    return bytes(image)


def build(uf2, out, apps=None, layout=DEFAULT_LAYOUT):
    """Writes the flash file `out`. Raises FlashError or OSError."""
    parts, defs = read_layout(layout)
    image = bytearray(b"\xff") * defs["ZF_FLASH_BYTES"]
    apply_uf2(image, uf2, parts, defs)
    with tempfile.TemporaryDirectory(prefix="mkflash-") as work:
        offset = defs["ZF_PUBLIC_OFFSET"]
        image[offset:offset + defs["ZF_PUBLIC_BYTES"]] = public_volume(defs, apps, work)
    write_atomic(out, image)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--uf2", required=True, metavar="FILE", help="firmware image")
    p.add_argument("--apps", metavar="DIR", help="folder to copy to apps/ on the public volume")
    p.add_argument("--layout", default=DEFAULT_LAYOUT, metavar="HEADER",
                   help="zeniba_layout.h (default: the one in this repository)")
    p.add_argument("--out", required=True, metavar="FILE", help="flash file to write")
    a = p.parse_args(argv)
    try:
        build(a.uf2, a.out, apps=a.apps, layout=a.layout)
    except (FlashError, OSError) as e:
        print("mkflash: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
