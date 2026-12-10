# SPDX-License-Identifier: Apache-2.0
"""USB device discovery and file transfer for the hwbench bench tools.

Finds a Pimoroni Tufty 2350 badge's USB devices on a Linux host (serial
port, RP2350 boot drive, public FAT volume) and moves files to and from
its USB drives via udisksctl.

Every function that runs a command takes an optional ``run`` argument
(default ``subprocess.run``) so tests can pass a fake; tests never run
real ``lsblk`` or ``udisksctl``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import time

LSBLK_FIELDS = "NAME,PATH,LABEL,FSTYPE,MOUNTPOINTS,SERIAL,VENDOR,MODEL,TRAN,SIZE,RM,TYPE"

_SERIAL_RE = re.compile(r"usb-.*_([^_]+)-if\d+$")


def usb_serial(path):
    """Return the serial number encoded in a /dev/serial/by-id name.

    Accepts a full path or a bare name like
    ``usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_49a88fae7ca2f00b-if00``
    and returns the text between the last ``_`` and the ``-if`` suffix.
    Returns None if the name does not match ``usb-.*_([^_]+)-if\\d+$``.
    """
    name = path.rsplit("/", 1)[-1]
    m = _SERIAL_RE.search(name)
    return m.group(1) if m else None


def serial_glob(serial, byid_dir="/dev/serial/by-id"):
    """A glob for the badge's CDC port under any image: the serial number
    matched without regard to case."""
    cls = "".join("[%s%s]" % (c.lower(), c.upper()) if c.isalpha() else c for c in serial)
    return "%s/usb-*_%s-if00" % (byid_dir, cls)


def find_serial_ports(byid_dir="/dev/serial/by-id", serial=None):
    """Sorted list of full paths in ``byid_dir`` whose names end with
    ``-if00``, filtered by ``serial`` when given. Missing directory -> []."""
    try:
        names = os.listdir(byid_dir)
    except OSError:
        return []
    out = []
    for name in names:
        if not name.endswith("-if00"):
            continue
        if serial is not None and (usb_serial(name) or "").lower() != serial.lower():
            continue
        out.append(os.path.join(byid_dir, name))
    return sorted(out)


def lsblk(run=subprocess.run):
    """Return the ``blockdevices`` list from ``lsblk -J -b``."""
    argv = ["lsblk", "-J", "-b", "-o", LSBLK_FIELDS]
    proc = run(argv, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)["blockdevices"]


def iter_devices(tree):
    """Yield every device dict in ``tree``, depth first, disks before
    their children. Each yielded dict gets a ``"parent"`` key holding
    the parent disk dict, or None for a disk."""
    for dev in tree:
        dev.setdefault("parent", None)
        yield dev
        children = dev.get("children") or []
        if children:
            yield from _iter_children(children, dev)


def _iter_children(children, parent):
    for child in children:
        child["parent"] = parent
        yield child
        grandchildren = child.get("children") or []
        if grandchildren:
            yield from _iter_children(grandchildren, parent)


class AmbiguousDevice(ValueError):
    """More than one device could be the badge. Never guess."""


def find_boot_drive(tree):
    """The one USB device with ``label == "RP2350"`` and ``fstype ==
    "vfat"``, else None. Raises AmbiguousDevice when there are several:
    any RP2350 board in its boot ROM looks the same."""
    found = []
    for dev in iter_devices(tree):
        if dev.get("label") != "RP2350" or dev.get("fstype") != "vfat":
            continue
        if _disk_of(dev).get("tran") != "usb":
            continue
        found.append(dev)
    if len(found) > 1:
        raise AmbiguousDevice("several RP2350 boot drives: %s" % ", ".join(d.get("path", "?") for d in found))
    return found[0] if found else None


def _disk_of(dev):
    """The disk of a device: itself, or its parent for a partition."""
    return dev if dev.get("parent") is None else dev["parent"]


def find_volume(tree, serial=None):
    """The badge's public FAT volume, or None.

    Candidates: devices with ``fstype == "vfat"``, label not ``"RP2350"``,
    ``size`` > 0, whose disk (the device itself if a disk, else its
    parent) has ``tran == "usb"``. When ``serial`` is given, the disk's
    ``serial`` must equal it. Raises AmbiguousDevice naming candidate paths
    when there is more than one candidate.
    """
    candidates = []
    for dev in iter_devices(tree):
        if dev.get("fstype") != "vfat":
            continue
        if dev.get("label") == "RP2350":
            continue
        if not dev.get("size"):
            continue
        disk = _disk_of(dev)
        if disk.get("tran") != "usb":
            continue
        # Images differ in the case of the same serial: stock MicroPython
        # reports 49a88fae..., the pico-sdk board test 49A88FAE....
        if serial is not None and (disk.get("serial") or "").lower() != serial.lower():
            continue
        candidates.append(dev)
    if not candidates:
        return None
    if len(candidates) > 1:
        paths = ", ".join(c.get("path", c.get("name", "?")) for c in candidates)
        raise AmbiguousDevice(f"multiple candidate volumes: {paths}")
    return candidates[0]


def mountpoint(dev):
    """The first non-null entry of ``dev.get("mountpoints") or []``."""
    for mp in dev.get("mountpoints") or []:
        if mp:
            return mp
    return None


def mount(path, run=subprocess.run):
    """Mount ``path`` via udisksctl and return its mountpoint.

    An ``AlreadyMounted`` failure falls back to the mountpoint reported
    by lsblk. Any other failure raises RuntimeError with stderr.
    """
    argv = ["udisksctl", "mount", "-b", path, "--no-user-interaction"]
    try:
        proc = run(argv, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        output = (exc.stdout or "") + (exc.stderr or "")
        if "AlreadyMounted" in output:
            for dev in lsblk(run):
                for d in iter_devices([dev]):
                    if d.get("path") == path:
                        return mountpoint(d)
            raise RuntimeError(output.strip()) from exc
        raise RuntimeError((exc.stderr or "").strip()) from exc
    m = re.search(r" at (\S+?)(?:\.)?\s*$", proc.stdout.strip())
    if not m:
        raise RuntimeError(f"could not parse mountpoint from: {proc.stdout!r}")
    return m.group(1)


def unmount(path, run=subprocess.run):
    """Unmount ``path`` via udisksctl. Ignores a NotMounted failure."""
    argv = ["udisksctl", "unmount", "-b", path, "--no-user-interaction"]
    try:
        run(argv, capture_output=True, text=True, check=True)
    except subprocess.CalledProcessError as exc:
        output = (exc.stdout or "") + (exc.stderr or "")
        if "NotMounted" in output:
            return
        raise RuntimeError((exc.stderr or "").strip()) from exc


def drive_object(path, run=subprocess.run):
    """Run ``udisksctl info -b <path>`` and return the quoted object path
    from the ``Drive:`` line, or None."""
    argv = ["udisksctl", "info", "-b", path]
    proc = run(argv, capture_output=True, text=True, check=True)
    m = re.search(r"^\s*Drive:\s+'([^']+)'", proc.stdout, re.MULTILINE)
    return m.group(1) if m else None


def eject(path, run=subprocess.run):
    """Eject the disk owning ``path``. Returns ``"eject"``, ``"power-off"``
    or ``"gone"`` (the device already disappeared, e.g. after a reset on
    eject). Raises RuntimeError if both methods failed and the device is
    still present.
    """
    disk = re.sub(r"\d+$", "", path)
    try:
        obj = drive_object(disk, run)
        if obj:
            gdbus = [
                "gdbus", "call", "--system",
                "--dest", "org.freedesktop.UDisks2",
                "--object-path", obj,
                "--method", "org.freedesktop.UDisks2.Drive.Eject",
                "{}",
            ]
            run(gdbus, capture_output=True, text=True, check=True)
            return "eject"
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    try:
        run(
            ["udisksctl", "power-off", "-b", disk, "--no-user-interaction"],
            capture_output=True, text=True, check=True,
        )
        return "power-off"
    except (subprocess.CalledProcessError, FileNotFoundError):
        if not os.path.exists(disk) or not medium_present(disk):
            # The badge reset itself or dropped its medium on the eject;
            # its USB disk node stays, with size 0.
            return "gone"
        raise RuntimeError(f"eject failed for {disk}: device still present")


def medium_present(disk):
    """True while the block device reports a non-zero size."""
    name = os.path.basename(disk)
    try:
        with open("/sys/block/%s/size" % name) as f:
            return int(f.read().strip() or "0") > 0
    except (OSError, ValueError):
        return False


def wait_for(fn, timeout, interval=0.2):
    """Call ``fn()`` until it returns a truthy value or ``timeout`` seconds
    pass. Returns the value, or None. Exceptions from ``fn`` count as falsy,
    except AmbiguousDevice, which waiting does not resolve.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = fn()
            if value:
                return value
        except AmbiguousDevice:
            raise
        except Exception:
            pass
        if time.monotonic() >= deadline:
            return None
        time.sleep(min(interval, max(0.0, deadline - time.monotonic())))


def sha256_file(path):
    """Hex digest of a file's contents."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


_SKIP_DIRS = {"System Volume Information"}


def _skip_file(name):
    return name.startswith("._")


def _iter_files(root):
    """Yield (abs_path, rel_posix_path) for every regular file under root,
    walking sorted, skipping ``System Volume Information`` directories and
    ``._*`` files."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for name in sorted(filenames):
            if _skip_file(name):
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            yield full, rel


def tree_digests(root):
    """Dict of relative POSIX path -> sha256 for every regular file under
    ``root``, applying the skip rules."""
    return {rel: sha256_file(full) for full, rel in _iter_files(root)}


def copy_file(src, dst):
    """Copy bytes from ``src`` to ``dst`` (creating parent directories),
    flush and fsync the file, fsync the destination directory, and return
    the sha256 hex of the bytes written."""
    dst_dir = os.path.dirname(dst) or "."
    os.makedirs(dst_dir, exist_ok=True)
    h = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        for chunk in iter(lambda: fin.read(65536), b""):
            h.update(chunk)
            fout.write(chunk)
        fout.flush()
        os.fsync(fout.fileno())
    dirfd = os.open(dst_dir, os.O_RDONLY)
    try:
        os.fsync(dirfd)
    finally:
        os.close(dirfd)
    return h.hexdigest()


def copy_tree(src, dst):
    """Copy every regular file of ``src`` (same skip rules as
    ``tree_digests``) to the same relative path under ``dst`` with
    ``copy_file``. Returns the dict of relative path -> sha256."""
    result = {}
    for full, rel in _iter_files(src):
        result[rel] = copy_file(full, os.path.join(dst, rel))
    return result