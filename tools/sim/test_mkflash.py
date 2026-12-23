# SPDX-License-Identifier: Apache-2.0
"""Tests of mkflash.py with small synthetic UF2 files. Needs mkfs.fat,
fsck.fat and mtools on PATH."""

import os
import re
import struct
import subprocess
import tempfile
import unittest
from unittest import mock

import mkflash

parts, defs = mkflash.read_layout(mkflash.DEFAULT_LAYOUT)
layout = mkflash.storage_layout
XIP = layout.XIP_BASE
FLASH = defs["ZF_FLASH_BYTES"]
PUBLIC = defs["ZF_PUBLIC_OFFSET"]
PUBLIC_END = PUBLIC + defs["ZF_PUBLIC_BYTES"]
PAGE = defs["ZF_PAGE_BYTES"]
ARM_S, DATA, RP2040 = 0xE48BFF59, 0xE48BFF58, 0xE48BFF56
APPS = os.path.join(mkflash.REPOSITORY, "apps")


def block(offset, data, number=0, total=1, family=ARM_S, flags=None, size=None):
    flags = layout.UF2_FLAG_FAMILY if flags is None else flags
    size = len(data) if size is None else size
    head = struct.pack("<8I", layout.UF2_MAGIC0, layout.UF2_MAGIC1, flags, XIP + offset, size,
                       number, total, family)
    return head + data.ljust(476, b"\0") + struct.pack("<I", layout.UF2_MAGIC_END)


def uf2(*pages, **kwargs):
    """A UF2 of (offset, fill byte) pages."""
    return b"".join(block(o, bytes([fill]) * PAGE, i, len(pages), **kwargs) for i, (o, fill) in enumerate(pages))


def e10():
    return block(defs["ZF_E10_BLOCK_OFFSET"], b"\xef" * PAGE, 0, 2, layout.ABSOLUTE_FAMILY)


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def write(self, name, data):
        path = os.path.join(self.dir, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def build(self, data, name="flash.bin", **kwargs):
        out = os.path.join(self.dir, name)
        mkflash.build(self.write("image.uf2", data), out, **kwargs)
        return out

    def tool(self, *command):
        return subprocess.run(command, check=True, capture_output=True,
                              env=dict(os.environ, MTOOLS_SKIP_CHECK="1", LC_ALL="C.UTF-8")).stdout

    def volume_file(self, flash, path, offset=PUBLIC):
        return self.tool("mtype", "-i", "%s@@%d" % (flash, offset), "::" + path)

    def rejects(self, data, message, **kwargs):
        with self.assertRaisesRegex(mkflash.FlashError, message):
            self.build(data, **kwargs)
        self.assertFalse(os.path.exists(os.path.join(self.dir, kwargs.get("name", "flash.bin"))))
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".mkflash-")], [])


class Layout(Case):
    def test_partitions(self):
        recovery = defs["ZF_RECOVERY_OFFSET"]
        image = self.read(self.build(e10() + uf2((0, 0x11), (PAGE, 0x22))
                                     + uf2((recovery, 0x33), family=DATA)))
        self.assertEqual(len(image), FLASH)
        self.assertEqual(image[:2 * PAGE], b"\x11" * PAGE + b"\x22" * PAGE)
        self.assertEqual(image[2 * PAGE:recovery], b"\xff" * (recovery - 2 * PAGE))
        self.assertEqual(image[recovery:recovery + PAGE], b"\x33" * PAGE)
        self.assertEqual(image[recovery + PAGE:PUBLIC], b"\xff" * (PUBLIC - recovery - PAGE))
        self.assertEqual(image[PUBLIC_END:], b"\xff" * (FLASH - PUBLIC_END))

    def test_public_volume(self):
        flash = self.build(uf2((0, 1)))
        volume = self.write("public.fat", self.read(flash)[PUBLIC:PUBLIC_END])
        boot = self.read(volume)[:512]
        # BPB: bytes per sector, per cluster, reserved, FATs, root entries, sectors.
        sector, cluster, _, fats, root, sectors = struct.unpack_from("<HBHBHH", boot, 11)
        self.assertEqual((sector, cluster, fats, root), (defs["ZF_SECTOR_BYTES"], 1, 1, 512))
        self.assertEqual(sectors * sector, defs["ZF_PUBLIC_BYTES"])
        self.assertEqual(boot[43:62], b"TUFTY      FAT12   ")
        self.tool("fsck.fat", "-n", volume)
        listing = self.tool("mdir", "-b", "-i", volume, "::").split()
        self.assertEqual(sorted(listing), [b"::/apps/", b"::/assets/"])

    def test_skips_e10_block(self):
        image = self.read(self.build(e10() + uf2((0, 1))))
        at = defs["ZF_E10_BLOCK_OFFSET"]
        self.assertEqual(image[at:at + PAGE], b"\xff" * PAGE)

    def test_numbers_come_from_the_header(self):
        # Move the recovery and public boundary down and the private partition up.
        with open(mkflash.DEFAULT_LAYOUT) as f:
            header = f.read()
        changes = {"ZF_RECOVERY_BYTES": defs["ZF_RECOVERY_BYTES"] // 2,
                   "ZF_PUBLIC_OFFSET": PUBLIC - defs["ZF_RECOVERY_BYTES"] // 2,
                   "ZF_PUBLIC_BYTES": defs["ZF_PUBLIC_BYTES"] // 2,
                   "ZF_PRIVATE_OFFSET": PUBLIC - defs["ZF_RECOVERY_BYTES"] // 2 + defs["ZF_PUBLIC_BYTES"] // 2}
        changes["ZF_PRIVATE_BYTES"] = defs["ZF_RESERVED_OFFSET"] - changes["ZF_PRIVATE_OFFSET"]
        for name, value in changes.items():
            header, n = re.subn(r"(#define %s )\S+" % name, r"\g<1>0x%Xu" % value, header)
            self.assertEqual(n, 1)
        changed = self.write("layout.h", header.encode())
        flash = self.build(uf2((0, 1)), layout=changed, apps=self.apps({"a/main.py": b"x = 1\n"}))
        self.assertEqual(self.volume_file(flash, "apps/a/main.py", changes["ZF_PUBLIC_OFFSET"]), b"x = 1\n")
        image = self.read(flash)
        end = changes["ZF_PUBLIC_OFFSET"] + changes["ZF_PUBLIC_BYTES"]
        self.assertEqual(image[end:], b"\xff" * (FLASH - end))
        # The old public offset is inside the new public volume.
        self.rejects(uf2((changes["ZF_PUBLIC_OFFSET"], 1)), "public partition", layout=changed, name="other.bin")

    def apps(self, files):
        for name, data in files.items():
            self.write(os.path.join("apps", name), data)
        return os.path.join(self.dir, "apps")

    def test_incomplete_header(self):
        header = self.write("layout.h", b"#define ZF_FLASH_BYTES 0x01000000u\n")
        self.rejects(uf2((0, 1)), "no #define for ZF_", layout=header)


class Apps(Case):
    def apps(self):
        apps = os.path.join(self.dir, "apps")
        for app in ("clock", "minutely"):
            for folder, _, names in os.walk(os.path.join(APPS, app)):
                for name in names:
                    path = os.path.join(folder, name)
                    self.write(os.path.join("apps", os.path.relpath(path, APPS)), self.read(path))
        self.write("apps/clock/__pycache__/main.pyc", b"no")
        return apps

    def test_read_back(self):
        flash = self.build(uf2((0, 1)), apps=self.apps())
        for name in ("clock/main.py", "clock/assets/icon.bin", "minutely/app.json", "minutely/worker.py",
                     "minutely/assets/icon.bin"):
            self.assertEqual(self.volume_file(flash, "apps/" + name), self.read(os.path.join(APPS, name)), name)
        listing = self.tool("mdir", "-/", "-b", "-i", "%s@@%d" % (flash, PUBLIC), "::")
        self.assertNotIn(b"__pycache__", listing)

    def test_identical_bytes(self):
        apps = self.apps()
        first = self.read(self.build(uf2((0, 1)), name="a.bin", apps=apps))
        for folder, folders, names in os.walk(apps):
            for name in folders + names:
                os.utime(os.path.join(folder, name), (0, 0))
        # Another clock and time zone must not show.
        with mock.patch.dict(os.environ, {"TZ": "Pacific/Auckland", "SOURCE_DATE_EPOCH": "1"}):
            second = self.read(self.build(uf2((0, 1)), name="b.bin", apps=apps))
        self.assertEqual(first, second)

    def test_dates(self):
        flash = self.build(uf2((0, 1)), apps=self.apps())
        listing = self.tool("mdir", "-/", "-i", "%s@@%d" % (flash, PUBLIC), "::").decode()
        entries = [line for line in listing.splitlines() if re.search(r"\d{4}-\d\d-\d\d", line)]
        self.assertTrue(any("<DIR>" in line for line in entries))
        self.assertTrue(any("<DIR>" not in line for line in entries))
        for line in entries:
            self.assertRegex(line, r" 2026-01-01 +0:00 ")

    def test_tool_environment(self):
        # The dates above cannot show a missing TZ on a machine set to UTC.
        with mock.patch("subprocess.run", wraps=subprocess.run) as run:
            mkflash.build(self.write("image.uf2", uf2((0, 1))), os.path.join(self.dir, "flash.bin"),
                          apps=self.apps())
        self.assertTrue(run.call_args_list)
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"]["TZ"], "UTC")
            self.assertTrue(call.kwargs["start_new_session"])

    def test_listing_order(self):
        apps = self.apps()
        first = self.read(self.build(uf2((0, 1)), name="a.bin", apps=apps))
        listdir = os.listdir
        with mock.patch("os.listdir", lambda path: sorted(listdir(path), reverse=True)):
            second = self.read(self.build(uf2((0, 1)), name="b.bin", apps=apps))
        self.assertEqual(first, second)

    def test_device_names(self):
        for i, name in enumerate(("con", "AUX", "nul", "prn", "com1", "Lpt9")):
            for kind, path in (("file", name), ("folder", name + "/x.py")):
                with self.subTest(name=name, kind=kind):
                    apps = "%s%d" % (kind, i)
                    self.write(os.path.join(apps, "a", path), b"")
                    self.rejects(uf2((0, 1)), "/a/%s'.*device name" % name, apps=os.path.join(self.dir, apps))

    def test_non_ascii_names(self):
        for i, name in enumerate(("caf\u00e9.py", "\U0001f600.py")):
            with self.subTest(name=ascii(name)):
                self.write("apps%d/a/%s" % (i, name), b"")
                self.rejects(uf2((0, 1)), "not ASCII", apps=os.path.join(self.dir, "apps%d" % i))

    def test_no_free_cluster(self):
        failed = subprocess.CompletedProcess([], 1, "", "No free cluster")
        with mock.patch("subprocess.run", return_value=failed):
            self.rejects(uf2((0, 1)), "does not fit")

    def test_too_large(self):
        self.write("apps/big/data.bin", bytes(defs["ZF_PUBLIC_BYTES"]))
        self.rejects(uf2((0, 1)), "does not fit", apps=os.path.join(self.dir, "apps"))

    def test_two_files_that_fill_the_volume(self):
        half = bytes(defs["ZF_PUBLIC_BYTES"] // 2)
        self.write("apps/a/data.bin", half)
        self.write("apps/b/data.bin", half)
        self.rejects(uf2((0, 1)), "does not fit", apps=os.path.join(self.dir, "apps"))

    def test_bad_names(self):
        self.write("apps/a/what?.py", b"")
        self.rejects(uf2((0, 1)), "cannot hold this name", apps=os.path.join(self.dir, "apps"))

    def test_names_differing_in_case(self):
        self.write("apps/a/Main.py", b"")
        self.write("apps/a/main.py", b"")
        self.rejects(uf2((0, 1)), "only in case", apps=os.path.join(self.dir, "apps"))

    def test_missing_folder(self):
        self.rejects(uf2((0, 1)), "not a folder", apps=os.path.join(self.dir, "none"))


class Rejections(Case):
    def test_protected_partitions(self):
        for name, offset in (("public", PUBLIC), ("public", PUBLIC_END - PAGE),
                             ("private", defs["ZF_PRIVATE_OFFSET"]), ("reserved", defs["ZF_RESERVED_OFFSET"])):
            with self.subTest(name=name, offset=offset):
                self.rejects(uf2((offset, 1)), "writes into the %s partition" % name)

    def test_outside_flash(self):
        self.rejects(uf2((FLASH, 1)), "outside flash")
        self.rejects(uf2((-PAGE, 1)), "outside flash")

    def test_family(self):
        self.rejects(uf2((0, 1), family=0x12345678), "unknown family 0x12345678")
        self.rejects(uf2((0, 1), family=RP2040), "unknown family")
        self.rejects(uf2((0, 1), flags=0), "unknown family")

    def test_magic(self):
        for at in (0, 4, 508):
            with self.subTest(at=at):
                data = bytearray(uf2((0, 1)))
                data[at] ^= 1
                self.rejects(bytes(data), "bad magic")

    def test_block_size(self):
        self.rejects(block(0, b"x" * PAGE, size=PAGE - 1), "block size")
        self.rejects(block(0, b"x" * PAGE, size=477), "block size")

    def test_alignment(self):
        self.rejects(uf2((1, 1)), "not a multiple")

    def test_truncated(self):
        data = uf2((0, 1), (PAGE, 2))
        self.rejects(data[:-1], "truncated")
        self.rejects(data[:512], "truncated")
        self.rejects(data[512:], "incomplete")
        self.rejects(b"", "truncated")
        self.rejects(e10(), "no blocks")

    def test_two_blocks_for_one_address(self):
        self.rejects(uf2((0, 1), (0, 2)), "different data")
        self.build(uf2((0, 1), (0, 1)))

    def test_failure_keeps_the_old_file(self):
        flash = self.write("flash.bin", b"old")
        with self.assertRaises(mkflash.FlashError):
            self.build(b"")
        self.assertEqual(self.read(flash), b"old")
        with mock.patch("os.replace", side_effect=OSError("stop")), self.assertRaises(OSError):
            self.build(uf2((0, 1)))
        self.assertEqual(self.read(flash), b"old")
        self.assertEqual([n for n in os.listdir(self.dir) if n.startswith(".mkflash-")], [])


class CommandLine(Case):
    def test_exit_status_and_message(self):
        image = self.write("image.uf2", uf2((PUBLIC, 1)))
        out = os.path.join(self.dir, "flash.bin")
        with mock.patch("sys.stderr") as stderr:
            self.assertEqual(mkflash.main(["--uf2", image, "--out", out]), 1)
        self.assertIn("public partition", "".join(c.args[0] for c in stderr.write.call_args_list))
        self.write("image.uf2", uf2((0, 1)))
        self.assertEqual(mkflash.main(["--uf2", image, "--out", out]), 0)
        self.assertEqual(os.path.getsize(out), FLASH)


if __name__ == "__main__":
    unittest.main()
