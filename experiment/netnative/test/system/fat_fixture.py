#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02e: one MicroPython script on the S06 FAT harness, staged the way
experiment/netconfig/default.nix stages its host tests.

run_fixture(upy, script) assembles a throwaway tree: the image's boot path
in src/, the generated fake flash and the fake rp2, zeniba_p08 and
shadowlog in fakes/, and s06_harness.py, s03_harness.py and the script
itself in tests/. It then runs the supplied pinned unix port as

    <upy> -X heapsize=96M <script> <src> <fakes>    (cwd: the tests dir)

and returns the captured stdout and stderr on success. A nonzero exit
raises subprocess.CalledProcessError and a timeout raises
subprocess.TimeoutExpired. Both paths clean up the temporary tree.

Run with the pinned netcfg port, built from this checkout:

    nix build --no-link --print-out-paths --impure --expr '
      let f = builtins.getFlake (toString ./.);
          pkgs = import f.inputs.nixpkgs {};
          reference = import ./reference/tufty2350 { inherit pkgs; };
      in (import ./experiment/unix-ports.nix { inherit pkgs reference; }).netcfg'

and pass the printed <out>/bin/micropython as upy.
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]

# The same files experiment/netconfig/default.nix stages for its host tests.
SRC_FILES = (
    "experiment/netconfig/main.py",
    "experiment/netconfig/zeniba_wifi.py",
    "experiment/volumes/_boot_fat.py",
    "experiment/volumes/zeniba_volumes.py",
    "experiment/volumes/zeniba_settings.py",
    "experiment/volumes/zeniba_recovery.py",
    "experiment/storage/zeniba_storage.py",
    "experiment/network-service/zeniba_net.py",
    "experiment/network-service/zeniba_net_device.py",
)
FAKE_FILES = (
    "experiment/storage/test/fake/rp2.py",
    "experiment/volumes/test/fake/zeniba_p08.py",
    "experiment/volumes/test/fake/shadowlog.py",
)
HARNESS_FILES = (
    "experiment/netconfig/test/s06_harness.py",
    "experiment/volumes/test/s03_harness.py",
)


def run_fixture(upy, script, timeout=1800):
    """Stage one script on the S06 FAT harness, run it, return its output."""
    with tempfile.TemporaryDirectory(prefix="n02-fat-") as directory:
        work = Path(directory)
        src, fakes, tests = work / "src", work / "fakes", work / "tests"
        for d in (src, fakes, tests):
            d.mkdir()
        for rel in SRC_FILES:
            shutil.copy(ROOT / rel, src / Path(rel).name)
        subprocess.run(
            [sys.executable, "-I", ROOT / "experiment/storage/test/gen_layout.py",
             ROOT / "firmware/storage/zeniba_layout.h", fakes / "_zeniba_flash.py"],
            check=True, capture_output=True, text=True, timeout=timeout,
        )
        for rel in FAKE_FILES:
            shutil.copy(ROOT / rel, fakes / Path(rel).name)
        for rel in HARNESS_FILES:
            shutil.copy(ROOT / rel, tests / Path(rel).name)
        shutil.copy(script, tests / Path(script).name)
        p = subprocess.run([str(upy), "-X", "heapsize=96M", Path(script).name, str(src), str(fakes)],
                           cwd=tests, check=True, capture_output=True, text=True, timeout=timeout)
        return p.stdout + p.stderr
