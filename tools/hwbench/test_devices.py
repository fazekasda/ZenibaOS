# SPDX-License-Identifier: Apache-2.0
"""Tests for devices.py. No real lsblk, udisksctl, gdbus or hardware."""

import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import unittest.mock

import devices


SERIAL = "49a88fae7ca2f00b"
TUFTY_BY_ID = (
    "usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_"
    "49a88fae7ca2f00b-if00"
)
FS_MODE_BY_ID = f"usb-MicroPython_Board_in_FS_mode_{SERIAL}-if00"


def dev(name, path, **kw):
    d = {
        "name": name,
        "path": path,
        "label": kw.pop("label", None),
        "fstype": kw.pop("fstype", None),
        "mountpoints": kw.pop("mountpoints", [None]),
        "serial": kw.pop("serial", None),
        "vendor": kw.pop("vendor", None),
        "model": kw.pop("model", None),
        "tran": kw.pop("tran", None),
        "size": kw.pop("size", 0),
        "rm": kw.pop("rm", True),
        "type": kw.pop("type", "disk"),
    }
    d.update(kw)
    return d


class FakeRun:
    """Scripted stand-in for subprocess.run.

    ``table`` maps a matched command prefix (list of argv elements) to a
    result or exception. Records every argv it sees in ``calls``.
    """

    def __init__(self, table):
        self.table = table
        self.calls = []

    def match(self, argv):
        for i in range(len(argv), 0, -1):
            key = self.table.get(tuple(argv[:i]))
            if key is not None:
                return key
        raise AssertionError(f"unexpected command: {argv}")

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        result = self.match(argv)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, tuple):
            returncode, stdout, stderr = result
            return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
        return result

    def find(self, *prefix):
        return any(call[: len(prefix)] == list(prefix) for call in self.calls)


def fresh(tree):
    """Deep copy so iter_devices' "parent" key never pollutes fixtures."""
    return copy.deepcopy(tree)


def lsblk_output(tree):
    return json.dumps({"blockdevices": fresh(tree)})


NORMAL_TREE = [
    {
        "name": "sda", "path": "/dev/sda", "label": None, "fstype": None,
        "mountpoints": [None], "serial": "Generic_STORAGE_DEVICE-0:0",
        "vendor": "Generic ", "model": "STORAGE DEVICE", "tran": "usb",
        "size": 0, "rm": True, "type": "disk",
    },
    {
        "name": "sdb", "path": "/dev/sdb", "label": None, "fstype": None,
        "mountpoints": [None], "serial": SERIAL, "vendor": "MicroPy ",
        "model": "Mass Storage", "tran": "usb", "size": 0, "rm": True,
        "type": "disk",
    },
    {
        "name": "nvme0n1", "path": "/dev/nvme0n1", "label": None,
        "fstype": "ext4", "mountpoints": ["/"], "serial": None,
        "vendor": None, "model": "Host SSD", "tran": "nvme",
        "size": 1000000000, "rm": False, "type": "disk",
        "children": [
            {
                "name": "nvme0n1p1", "path": "/dev/nvme0n1p1", "label": "root",
                "fstype": "ext4", "mountpoints": [None], "serial": None,
                "vendor": None, "model": None, "tran": None,
                "size": 999000000, "type": "part",
            },
        ],
    },
]

DISK_MODE_TREE = [
    {
        "name": "sdb", "path": "/dev/sdb", "label": None, "fstype": "vfat",
        "mountpoints": [None], "serial": SERIAL, "vendor": "MicroPy ",
        "model": "Mass Storage", "tran": "usb", "size": 12582912, "rm": True,
        "type": "disk",
    },
]

DISK_MODE_PARTITION_TREE = [
    {
        "name": "sdb", "path": "/dev/sdb", "label": None, "fstype": None,
        "mountpoints": [None], "serial": SERIAL, "vendor": "MicroPy ",
        "model": "Mass Storage", "tran": "usb", "size": 12582912, "rm": True,
        "type": "disk",
        "children": [
            {
                "name": "sdb1", "path": "/dev/sdb1", "label": "TUFTY",
                "fstype": "vfat", "mountpoints": [None], "serial": None,
                "vendor": None, "model": None, "tran": None,
                "size": 12582912, "type": "part",
            },
        ],
    },
]

BOOT_TREE = [
    {
        "name": "sdc", "path": "/dev/sdc", "label": None, "fstype": None,
        "mountpoints": [None], "serial": "E0C9125B0D9B", "vendor": "RPI",
        "model": "RP2350", "tran": "usb", "size": 134217728, "rm": True,
        "type": "disk",
        "children": [
            {
                "name": "sdc1", "path": "/dev/sdc1", "label": "RP2350",
                "fstype": "vfat", "mountpoints": [None], "serial": None,
                "vendor": None, "model": None, "tran": None,
                "size": 134209536, "type": "part",
            },
        ],
    },
]


class UsbSerialTest(unittest.TestCase):
    def test_tufty_name(self):
        self.assertEqual(devices.usb_serial(TUFTY_BY_ID), SERIAL)

    def test_full_path(self):
        self.assertEqual(
            devices.usb_serial(f"/dev/serial/by-id/{TUFTY_BY_ID}"), SERIAL
        )

    def test_fs_mode_name(self):
        self.assertEqual(devices.usb_serial(FS_MODE_BY_ID), SERIAL)

    def test_bad_name(self):
        self.assertIsNone(devices.usb_serial("usb-Something-without-if00"))
        self.assertIsNone(devices.usb_serial("ttyACM0"))
        self.assertIsNone(devices.usb_serial(""))


class FindSerialPortsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def touch(self, name):
        open(os.path.join(self.dir, name), "w").close()

    def test_finds_if00_only(self):
        self.touch(TUFTY_BY_ID)
        self.touch("usb-Other_NoSuffix-if01")
        self.touch("readme.txt")
        self.assertEqual(
            devices.find_serial_ports(self.dir), [os.path.join(self.dir, TUFTY_BY_ID)]
        )

    def test_serial_filter(self):
        self.touch(TUFTY_BY_ID)
        self.touch(FS_MODE_BY_ID)
        self.assertEqual(
            devices.find_serial_ports(self.dir, serial=SERIAL),
            sorted([
                os.path.join(self.dir, TUFTY_BY_ID),
                os.path.join(self.dir, FS_MODE_BY_ID),
            ]),
        )

    def test_serial_filter_mismatch(self):
        self.touch(TUFTY_BY_ID)
        self.assertEqual(devices.find_serial_ports(self.dir, serial="deadbeef"), [])

    def test_missing_dir(self):
        missing = os.path.join(self.dir, "nope")
        self.assertEqual(devices.find_serial_ports(missing), [])


class LsblkTest(unittest.TestCase):
    def test_parses_blockdevices(self):
        run = FakeRun({
            ("lsblk",): (0, lsblk_output(NORMAL_TREE), ""),
        })
        tree = devices.lsblk(run)
        self.assertEqual(tree[1]["serial"], SERIAL)
        self.assertTrue(run.find("lsblk", "-J", "-b"))


class IterDevicesTest(unittest.TestCase):
    def test_order_and_parent(self):
        tree = [
            {
                "name": "sdc", "path": "/dev/sdc",
                "children": [
                    {
                        "name": "sdc1", "path": "/dev/sdc1",
                        "children": [
                            {"name": "sdc1p", "path": "/dev/sdc1p"},
                        ],
                    },
                    {"name": "sdc2", "path": "/dev/sdc2"},
                ],
            },
            {"name": "sda", "path": "/dev/sda"},
        ]
        seen = [(d["path"], d["parent"]["path"] if d["parent"] else None)
                for d in devices.iter_devices(fresh(tree))]
        self.assertEqual(seen, [
            ("/dev/sdc", None),
            ("/dev/sdc1", "/dev/sdc"),
            ("/dev/sdc1p", "/dev/sdc"),
            ("/dev/sdc2", "/dev/sdc"),
            ("/dev/sda", None),
        ])


class FindBootDriveTest(unittest.TestCase):
    def test_finds_partition(self):
        boot = devices.find_boot_drive(fresh(BOOT_TREE))
        self.assertEqual(boot["path"], "/dev/sdc1")

    def test_none_without_boot_drive(self):
        self.assertIsNone(devices.find_boot_drive(fresh(NORMAL_TREE)))

    def test_two_boot_drives_are_ambiguous(self):
        second = json.loads(json.dumps(BOOT_TREE).replace("sdc", "sdd"))
        with self.assertRaises(devices.AmbiguousDevice) as e:
            devices.find_boot_drive(fresh(BOOT_TREE + second))
        self.assertIn("/dev/sdd1", str(e.exception))

    def test_a_disk_that_is_not_usb_is_ignored(self):
        tree = fresh(BOOT_TREE)
        tree[0]["tran"] = "nvme"
        self.assertIsNone(devices.find_boot_drive(tree))

    def test_waiting_does_not_hide_the_ambiguity(self):
        second = json.loads(json.dumps(BOOT_TREE).replace("sdc", "sdd"))
        with self.assertRaises(devices.AmbiguousDevice):
            devices.wait_for(lambda: devices.find_boot_drive(fresh(BOOT_TREE + second)), 1.0)


class FindVolumeTest(unittest.TestCase):
    def test_normal_mode_none(self):
        # size 0 on the badge's disk: not a copyable volume.
        self.assertIsNone(devices.find_volume(fresh(NORMAL_TREE)))

    def test_disk_mode_vfat_on_disk(self):
        vol = devices.find_volume(fresh(DISK_MODE_TREE), serial=SERIAL)
        self.assertEqual(vol["path"], "/dev/sdb")

    def test_disk_mode_vfat_on_partition(self):
        vol = devices.find_volume(fresh(DISK_MODE_PARTITION_TREE), serial=SERIAL)
        self.assertEqual(vol["path"], "/dev/sdb1")

    def test_boot_volume_not_a_candidate(self):
        self.assertIsNone(devices.find_volume(fresh(BOOT_TREE)))

    def test_serial_mismatch(self):
        self.assertIsNone(
            devices.find_volume(fresh(DISK_MODE_TREE), serial="0" * 16)
        )

    def test_two_candidates_raises(self):
        tree = fresh(DISK_MODE_PARTITION_TREE) + fresh(DISK_MODE_TREE)
        tree[1]["serial"] = "other"
        with self.assertRaises(ValueError) as ctx:
            devices.find_volume(tree)
        self.assertIn("/dev/sdb", str(ctx.exception))
        self.assertIn("/dev/sdb1", str(ctx.exception))


class MountTest(unittest.TestCase):
    def test_parses_mountpoint(self):
        out = "Mounted /dev/sdb at /run/media/fazekasda/TUFTY.\n"
        run = FakeRun({
            ("udisksctl", "mount"): (0, out, ""),
        })
        self.assertEqual(
            devices.mount("/dev/sdb", run), "/run/media/fazekasda/TUFTY"
        )
        self.assertTrue(run.find("udisksctl", "mount", "-b", "/dev/sdb"))

    def test_already_mounted_falls_back_to_lsblk(self):
        mounted = dev(
            "sdb", "/dev/sdb", mountpoints=["/run/media/fazekasda/TUFTY"],
            size=12582912,
        )
        err = subprocess.CalledProcessError(
            1, ["udisksctl"], "", "Error mounted: GDBus.Error:...AlreadyMounted"
        )
        run = FakeRun({
            ("udisksctl", "mount"): err,
            ("lsblk",): (0, lsblk_output([mounted]), ""),
        })
        self.assertEqual(
            devices.mount("/dev/sdb", run), "/run/media/fazekasda/TUFTY"
        )

    def test_other_failure_raises(self):
        err = subprocess.CalledProcessError(
            1, ["udisksctl"], "", "boom: no such device"
        )
        run = FakeRun({("udisksctl", "mount"): err})
        with self.assertRaises(RuntimeError) as ctx:
            devices.mount("/dev/sdb", run)
        self.assertIn("boom", str(ctx.exception))


class UnmountTest(unittest.TestCase):
    def test_ok(self):
        run = FakeRun({
            ("udisksctl", "unmount"): (0, "Unmounted /dev/sdb.\n", ""),
        })
        devices.unmount("/dev/sdb", run)
        self.assertTrue(run.find("udisksctl", "unmount", "-b", "/dev/sdb"))

    def test_not_mounted_ignored(self):
        err = subprocess.CalledProcessError(
            1, ["udisksctl"], "", "Error unmounting: NotMounted"
        )
        run = FakeRun({("udisksctl", "unmount"): err})
        devices.unmount("/dev/sdb", run)  # must not raise

    def test_other_failure_raises(self):
        err = subprocess.CalledProcessError(
            1, ["udisksctl"], "", "nope"
        )
        run = FakeRun({("udisksctl", "unmount"): err})
        with self.assertRaises(RuntimeError):
            devices.unmount("/dev/sdb", run)


class DriveObjectTest(unittest.TestCase):
    def test_parses_drive_line(self):
        stdout = (
            "Information for /dev/sdb:\n"
            "  Device:                   /org/freedesktop/UDisks2/block_devices/sdb\n"
            "    Drive:                      "
            "'/org/freedesktop/UDisks2/drives/MicroPy_Mass_Storage_49a88fae7ca2f00b'\n"
        )
        run = FakeRun({("udisksctl", "info"): (0, stdout, "")})
        self.assertEqual(
            devices.drive_object("/dev/sdb", run),
            "/org/freedesktop/UDisks2/drives/MicroPy_Mass_Storage_49a88fae7ca2f00b",
        )

    def test_no_drive_line(self):
        run = FakeRun({("udisksctl", "info"): (0, "nothing here\n", "")})
        self.assertIsNone(devices.drive_object("/dev/sdb", run))


class EjectTest(unittest.TestCase):
    OBJ = "/org/freedesktop/UDisks2/drives/MicroPy_Mass_Storage_49a88fae7ca2f00b"

    def info_run(self, gdbus_result, poweroff_result=None):
        return FakeRun({
            ("udisksctl", "info"): (
                0,
                f"    Drive:                      '{self.OBJ}'\n",
                "",
            ),
            ("gdbus",): gdbus_result,
            ("udisksctl", "power-off"): poweroff_result,
        })

    def test_gdbus_eject(self):
        run = self.info_run((0, "()\n", ""))
        self.assertEqual(devices.eject("/dev/sdb1", run), "eject")
        self.assertTrue(run.find("gdbus", "call", "--system",
                                 "--dest", "org.freedesktop.UDisks2",
                                 "--object-path", self.OBJ))
        self.assertTrue(any(self.OBJ in call for call in run.calls))

    def test_poweroff_fallback(self):
        err = subprocess.CalledProcessError(1, ["gdbus"], "", "g-fail")
        run = self.info_run(err, (0, "", ""))
        self.assertEqual(devices.eject("/dev/sdb", run), "power-off")
        self.assertTrue(run.find("udisksctl", "power-off", "-b", "/dev/sdb"))

    def test_partition_path_stripped_to_disk(self):
        err = subprocess.CalledProcessError(1, ["gdbus"], "", "g-fail")
        run = self.info_run(err, (0, "", ""))
        devices.eject("/dev/sdb1", run)
        self.assertTrue(run.find("udisksctl", "power-off", "-b", "/dev/sdb"))

    def test_gone_counts_as_success(self):
        info_err = subprocess.CalledProcessError(1, ["udisksctl"], "", "gone")
        power_err = subprocess.CalledProcessError(1, ["udisksctl"], "", "gone")
        run = FakeRun({
            ("udisksctl", "info"): info_err,
            ("udisksctl", "power-off"): power_err,
        })
        with unittest.mock.patch("os.path.exists", return_value=False):
            self.assertEqual(devices.eject("/dev/sdb", run), "gone")

    def test_both_fail_device_present(self):
        info_err = subprocess.CalledProcessError(1, ["udisksctl"], "", "gone")
        power_err = subprocess.CalledProcessError(1, ["udisksctl"], "", "gone")
        run = FakeRun({
            ("udisksctl", "info"): info_err,
            ("udisksctl", "power-off"): power_err,
        })
        with unittest.mock.patch("os.path.exists", return_value=True), \
                unittest.mock.patch.object(devices, "medium_present", return_value=True):
            with self.assertRaises(RuntimeError):
                devices.eject("/dev/sdb", run)

    def test_dropped_medium_counts_as_ejected(self):
        err = subprocess.CalledProcessError(1, ["udisksctl"], "", "gone")
        run = FakeRun({("udisksctl", "info"): err, ("udisksctl", "power-off"): err})
        with unittest.mock.patch("os.path.exists", return_value=True), \
                unittest.mock.patch.object(devices, "medium_present", return_value=False):
            self.assertEqual(devices.eject("/dev/sdb", run), "gone")


class WaitForTest(unittest.TestCase):
    def test_returns_truthy_immediately(self):
        self.assertEqual(devices.wait_for(lambda: "yes", 1.0), "yes")

    def test_times_out(self):
        start = time.monotonic()
        self.assertIsNone(devices.wait_for(lambda: False, 0.3, interval=0.05))
        self.assertGreaterEqual(time.monotonic() - start, 0.25)

    def test_succeeds_after_failures(self):
        state = {"n": 0}

        def fn():
            state["n"] += 1
            if state["n"] < 3:
                raise OSError("not yet")
            return "found"

        self.assertEqual(devices.wait_for(fn, 2.0, interval=0.01), "found")


class CopyFileTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def test_copy_creates_dirs_and_returns_digest(self):
        src = os.path.join(self.dir, "src.bin")
        payload = b"hello badge"
        with open(src, "wb") as f:
            f.write(payload)
        dst = os.path.join(self.dir, "out", "nested", "dst.bin")
        digest = devices.copy_file(src, dst)
        import hashlib
        self.assertEqual(digest, hashlib.sha256(payload).hexdigest())
        with open(dst, "rb") as f:
            self.assertEqual(f.read(), payload)

    def test_sha256_file(self):
        p = os.path.join(self.dir, "x")
        with open(p, "wb") as f:
            f.write(b"abc")
        self.assertEqual(
            devices.sha256_file(p),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )


class TreeTest(unittest.TestCase):
    def setUp(self):
        self.src = tempfile.mkdtemp()
        self.dst = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.src)
        self.addCleanup(shutil.rmtree, self.dst)

    def write(self, root, rel, data=b"x"):
        full = os.path.join(root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(data)

    def test_tree_digests(self):
        self.write(self.src, "apps/main.py", b"print(1)")
        self.write(self.src, "System Volume Information/hidden", b"sneak")
        self.write(self.src, "._junk", b"apple")
        digests = devices.tree_digests(self.src)
        self.assertEqual(list(digests), ["apps/main.py"])

    def test_copy_tree(self):
        self.write(self.src, "apps/main.py", b"print(1)")
        self.write(self.src, "lib/mod.py", b"m = 1")
        self.write(self.src, "System Volume Information/x", b"sneak")
        self.write(self.src, "._dot", b"junk")
        result = devices.copy_tree(self.src, self.dst)
        self.assertEqual(sorted(result), ["apps/main.py", "lib/mod.py"])
        self.assertEqual(devices.tree_digests(self.dst), result)
        with open(os.path.join(self.dst, "apps/main.py"), "rb") as f:
            self.assertEqual(f.read(), b"print(1)")


class SerialCaseTest(unittest.TestCase):
    def test_glob_matches_both_cases(self):
        import fnmatch

        g = devices.serial_glob("49a88fae7ca2f00b")
        for name in ("usb-Pimoroni_Pimoroni_Tufty_2350_MicroPython_49a88fae7ca2f00b-if00",
                     "usb-Raspberry_Pi_Pico_49A88FAE7CA2F00B-if00"):
            self.assertTrue(fnmatch.fnmatchcase("/dev/serial/by-id/" + name, g), name)
        self.assertFalse(fnmatch.fnmatchcase("/dev/serial/by-id/usb-X_49a88fae7ca2f00c-if00", g))


if __name__ == "__main__":
    unittest.main()
