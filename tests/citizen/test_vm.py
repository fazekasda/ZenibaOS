# SPDX-License-Identifier: Apache-2.0
"""The citizen badge on the pinned MicroPython unix port of the launcher
fixtures: the settings reader, and the app under the real shell, loader and
supervisor. CITIZEN_MICROPYTHON names the port's binary; without it these
tests are skipped. `nix build .#checks.x86_64-linux.citizen-app-tests` sets it."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
UPY = os.environ.get("CITIZEN_MICROPYTHON")
LAUNCHER = os.path.join(ROOT, "experiment", "launcher", "test")
APP = os.path.join(ROOT, "apps", "citizen")

# What the launcher image freezes, as experiment/launcher/default.nix stages it.
SRC = ("volumes/_boot_fat.py", "volumes/zeniba_volumes.py", "volumes/zeniba_settings.py",
       "volumes/zeniba_recovery.py", "storage/zeniba_storage.py", "usbdisk/zeniba_disk.py",
       "packages/zeniba_packages.py", "netconfig/zeniba_wifi.py", "network-service/zeniba_net.py",
       "launcher/zeniba_shell.py", "launcher/zeniba_ui.py", "launcher/zeniba_icons.py",
       "launcher/main.py")
FAKES = ("usbdisk/test/fake/rp2.py", "volumes/test/fake/zeniba_p08.py", "volumes/test/fake/shadowlog.py")


@unittest.skipUnless(UPY, "CITIZEN_MICROPYTHON is not set")
class Vm(unittest.TestCase):
    def run_vm(self, path, *argv):
        p = subprocess.run([UPY, "-X", "heapsize=96M"] + list(argv), capture_output=True, text=True, timeout=600,
                           env=dict(os.environ, MICROPYPATH=":".join([".frozen"] + path)))
        return p.stdout + p.stderr

    def test_settings(self):
        out = self.run_vm([APP, HERE], os.path.join(HERE, "vm_settings.py"))
        self.assertRegex(out, r"(?m)^vm_settings: [1-9][0-9]* checks, 0 failed$")

    def test_app_under_the_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, fakes = os.path.join(tmp, "src"), os.path.join(tmp, "fakes")
            os.mkdir(src)
            os.mkdir(fakes)
            experiment = os.path.join(ROOT, "experiment")
            for name in SRC:
                shutil.copy(os.path.join(experiment, name), src)
            for name in FAKES:
                shutil.copy(os.path.join(experiment, name), fakes)
            for name in os.listdir(os.path.join(LAUNCHER, "fake")):
                if name.endswith(".py"):
                    shutil.copy(os.path.join(LAUNCHER, "fake", name), fakes)
            shutil.copy(os.path.join(experiment, "storage/test/fake/rp2.py"), os.path.join(fakes, "rp2_s02.py"))
            subprocess.run([sys.executable, "-I", os.path.join(experiment, "storage/test/gen_layout.py"),
                            os.path.join(ROOT, "firmware/storage/zeniba_layout.h"),
                            os.path.join(fakes, "_zeniba_flash.py")], check=True, capture_output=True)
            out = self.run_vm([LAUNCHER], os.path.join(HERE, "vm_app.py"), src, fakes,
                              os.path.join(experiment, "volumes", "test"), APP)
        self.assertIn("\ncitizen: ok\n", out, out)
        self.assertNotIn("FAIL", out)


if __name__ == "__main__":
    unittest.main()
