# SPDX-License-Identifier: Apache-2.0
"""Unit tests of the picture handling in smoke.py."""

import argparse
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

import smoke

W, H = smoke.WIDTH, smoke.HEIGHT


def rgb888(c):
    """An RGB565 value as the emulator writes it."""
    return (c >> 11 << 3, (c >> 5 & 63) << 2, (c & 31) << 3)


def png(path, pixels, filters=(0, 1, 2, 3, 4), alpha=False):
    """A PNG that cycles through the given row filters."""
    step = 4 if alpha else 3
    previous, raw = bytearray(W * step), b""
    for y in range(H):
        row = bytearray()
        for c in pixels[y * W:(y + 1) * W]:
            row += bytes(rgb888(c)) + (b"\xff" if alpha else b"")
        kind = filters[y % len(filters)]
        line = bytearray()
        for i in range(len(row)):
            a = row[i - step] if i >= step else 0
            b = previous[i]
            d = previous[i - step] if i >= step else 0
            line.append((row[i] - (0, a, b, (a + b) // 2, smoke._paeth(a, b, d))[kind]) & 255)
        raw += bytes([kind]) + line
        previous = row

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 6 if alpha else 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


# Every RGB565 channel value appears.
PICTURE = [(i * 7 + i // W) & 0xFFFF for i in range(W * H)]


class Pictures(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, "p")

    def test_png_with_every_filter(self):
        for alpha in (False, True):
            png(self.path, PICTURE, alpha=alpha)
            self.assertEqual(smoke.read_png(self.path), PICTURE)

    def test_ppm_as_replay_scales_it(self):
        # replay.c: v * 255 / 31 and v * 255 / 63, rounded down.
        data = bytearray()
        for c in PICTURE:
            data += bytes(((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31))
        with open(self.path, "wb") as f:
            f.write(b"P6 %d %d 255\n" % (W, H) + data)
        self.assertEqual(smoke.read_ppm(self.path), PICTURE)

    def test_one_wrong_pixel_is_found_and_shown(self):
        found = list(PICTURE)
        found[100 * W + 200] ^= 1
        count, box = smoke.difference(PICTURE, found)
        self.assertEqual((count, box), (1, (200, 100, 201, 101)))
        view = smoke.text_view(PICTURE, found, box)
        expected, got = view.split("found:")
        self.assertNotEqual(expected.split("expected:")[1].strip(), got.strip())

    def test_a_single_pixel_stays_visible_in_a_large_region(self):
        flat, found = [0] * (W * H), [0] * (W * H)
        found[0] = found[W * H - 1] = 0xFFFF
        view = smoke.text_view(flat, found, smoke.difference(flat, found)[1])
        self.assertEqual(view.split("found:")[1].count("b"), 2)

    def test_equal_pictures(self):
        self.assertIsNone(smoke.difference(PICTURE, list(PICTURE)))

    def test_wait_points_are_changed_pixels(self):
        after = [0] * (W * H)
        after[5 * W + 3:5 * W + 13] = [7] * 10
        points = smoke.wait_points([0] * (W * H), after)
        self.assertEqual(len(points), 3)
        for x, y, c in points:
            self.assertEqual((after[y * W + x], c), (7, 7))
        self.assertEqual(smoke.wait_points(after, after), [])

    def test_colour_for_the_emulator(self):
        self.assertEqual(smoke.hex888(0xFFFF), "#f8fcf8")

    def test_failed_step(self):
        self.assertEqual(smoke.failed_step('msg="scenario failed" step=3 steps=20'), 3)
        self.assertIsNone(smoke.failed_step("no script line"))


# Stands in for rp2350sim: writes the pictures the scenario asks for, prints a
# log and a summary, as plan.json says.
FAKE = """#!%s
import json, os, shutil, sys
args = sys.argv[1:]
def value(name):
    return args[args.index(name) + 1]
with open(value("-boards")) as f:
    steps = json.loads(f.read().split("scenarios: ", 1)[1])[0]["steps"]
with open(PLAN) as f:
    plan = json.load(f)
for step in steps:
    if "screenshot" in step and plan["pictures"]:
        shutil.copy(PICTURE, step["screenshot"])
if plan.get("symlink"):
    os.symlink(plan["symlink"], value("-summary-file"))
else:
    with open(value("-summary-file"), "w") as f:
        json.dump({"cycles": 1, "boots": plan["boots"]}, f)
print((sys.stdin.read() if plan.get("stdin") else "") + plan["log"])
if "-flash-busy" in args:
    print('level=INFO msg="flash busy" ' + plan.get("timed", "erases=1 programs=16 faults=0"))
sys.exit(plan["exit"])
"""


class Runs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.plan = os.path.join(self.dir, "plan.json")
        picture = os.path.join(self.dir, "picture.png")
        png(picture, PICTURE, filters=(0,))
        fake = os.path.join(self.dir, "fake")
        with open(fake, "w") as f:
            f.write((FAKE % sys.executable).replace("(PLAN)", "(%r)" % self.plan).replace("PICTURE,", "%r," % picture))
        os.chmod(fake, 0o755)
        board = os.path.join(self.dir, "board.yaml")
        with open(board, "w") as f:
            f.write("boards:\n  - id: tufty\n")
        self.args = argparse.Namespace(name="v1-candidate", emulator=fake, board=board, sandbox=None, psram_latency=0,
                                       fault=None)
        self.screens = {name: PICTURE for name in ("launcher", "red", "clock-unset", "launcher-home", "recovery")}

    def failures(self, **plan):
        plan = dict({"pictures": True, "boots": 1, "exit": 0, "log": "\n".join(smoke.expected("v1-candidate", "first"))}, **plan)
        with open(self.plan, "w") as f:
            json.dump(plan, f)
        return smoke.emulate(self.args, "first", "flash.bin", self.screens, self.dir)[0]

    def test_all_fine(self):
        self.assertEqual(self.failures(), [])

    def test_no_picture_fails_also_after_a_good_run(self):
        self.assertEqual(self.failures(), [])
        found = self.failures(pictures=False)
        self.assertEqual(len(found), 3)
        self.assertIn("wrote no picture", found[0])

    def test_a_save_run_that_times_nothing_fails(self):
        self.assertEqual(self.failures(timed="erases=0 programs=0 faults=0"),
                         ["the emulator timed no erase or program"])

    def test_exit_code_fails(self):
        self.assertIn("exited with code 6", self.failures(exit=6)[0])

    def test_missing_console_text_fails(self):
        log = "\n".join(t for t in smoke.expected("v1-candidate", "first") if "netapi" not in t)
        self.assertEqual(self.failures(log=log), ["the console lacks 'extension zeniba_netapi attached'"])

    def test_extension_error_fails(self):
        log = "\n".join(smoke.expected("v1-candidate", "first") + ["extension zeniba_x attach() raised OSError()"])
        self.assertEqual(self.failures(log=log), ["the console shows 'attach() raised'"])

    def test_native_image_needs_no_netapi(self):
        self.args.name = "netnative"
        log = "\n".join(smoke.expected("netnative", "first"))
        self.assertNotIn("netapi", log)
        self.assertEqual(self.failures(log=log), [])

    def test_reboot_fails(self):
        self.assertEqual(self.failures(boots=2), ["the badge booted 2 times in this run, expected once"])

    def test_reset_run_expects_two_boots(self):
        log = "\n".join(smoke.expected("v1-candidate", "reset"))
        for boots, found in ((2, []), (1, ["the badge booted 1 times in this run, expected 2"])):
            with open(self.plan, "w") as f:
                json.dump({"pictures": True, "boots": boots, "exit": 0, "log": log}, f)
            self.assertEqual(smoke.emulate(self.args, "reset", "flash.bin", self.screens, self.dir)[0], found)

    def test_unlisted_extension_fails(self):
        log = "\n".join(smoke.expected("v1-candidate", "first") + ["ZenibaOS: extension zeniba_new attached"])
        found = self.failures(log=log)
        self.assertEqual(len(found), 1)
        self.assertIn("zeniba_new attached", found[0])
        self.assertIn("EXTENSIONS", found[0])

    def test_an_exception_of_a_running_ctf_app_fails(self):
        self.args.name = "ctf"
        log = "\n".join(smoke.expected("ctf", "boot") + ["ZenibaOS: worker CTF Controls raised: an exception at line 1"])
        with open(self.plan, "w") as f:
            json.dump({"pictures": False, "boots": 1, "exit": 0, "log": log}, f)
        screens = dict.fromkeys(("name", "games", "games-ctf", "ctf-off", "launcher-controls", "controls",
                                 "controls-rounds"), PICTURE)
        found = smoke.emulate(self.args, "boot", "flash.bin", screens, self.dir)[0]
        self.assertIn("the console shows 'raised: '", found)

    def pair(self, log):
        self.args.name, self.args.pair_latency = "netnative", 0
        with open(self.plan, "w") as f:
            json.dump({"pictures": True, "boots": 1, "exit": 0, "log": log}, f)
        screens = dict.fromkeys(("name", "pair-launcher", "pair-launcher-processes", "pair-processes",
                                 "pair-processes-starting", "pair-processes-worker"), PICTURE)
        return smoke.emulate(self.args, "pair-boot", "flash.bin", screens, self.dir)[0]

    def test_the_pairs_worker_must_run_and_have_its_network_object(self):
        good = "\n".join(smoke.expected("netnative", "pair-boot")).replace(
            "worker CTF Controls spawned", "worker CTF Controls spawned as instance 1")
        runs, net = "worker phase 2 instance 1 starts 1 stops 0", "worker has zeniba_net True"
        lost, bare = "the worker is not running", "did not get its network object"
        # What the prompt says: all is well, still loading, failed, another
        # instance, started twice, stopped once, no object, never asked.
        for state, wanted in (((runs, net), []),
                              (("worker phase 1 instance 1 starts 1 stops 0", net), [lost]),
                              (("worker phase 0 instance 0 starts 1 stops 0", net), [lost]),
                              (("worker phase 2 instance 3 starts 1 stops 0", net), [lost]),
                              (("worker phase 2 instance 1 starts 2 stops 0", net), [lost]),
                              (("worker phase 2 instance 1 starts 1 stops 1", net), [lost]),
                              ((runs, "worker has zeniba_net False"), [bare]),
                              ((), [lost, bare])):
            found = self.pair("\n".join((good,) + state))
            self.assertEqual(len(found), len(wanted), (state, found))
            for text, part in zip(found, wanted):
                self.assertIn(part, text)

    def test_no_handover_fails_only_for_the_missing_object(self):
        self.args.fault = "no-handover"
        log = "\n".join(smoke.expected("netnative", "pair-boot", "no-handover")).replace(
            "worker CTF Controls spawned", "worker CTF Controls spawned as instance 1")
        self.assertNotIn("procman: Home", log)
        log += "\nworker phase 2 instance 1 starts 1 stops 0\nworker has zeniba_net "
        self.assertEqual(self.pair(log + "True"), [])
        self.assertEqual(self.pair(log + "False"), ["the worker did not get its network object, zeniba_net"])

    def test_home_comes_while_the_worker_loads(self):
        screens = dict.fromkeys(("name", "pair-launcher", "pair-launcher-processes", "pair-processes",
                                 "pair-processes-starting", "pair-processes-worker"), PICTURE)
        steps = smoke.build_script("pair-boot", screens, self.dir).steps
        home = steps.index({"button": {"id": "home", "hold": "200ms"}})
        # Right after the picture of the card: a wait here would let the worker finish.
        self.assertIn("screenshot", steps[home - 1])
        # The line can come before the card, and a wait sees only later text.
        network = [i for i, step in enumerate(steps) if "Wi-Fi" in str(step.get("wait_console"))]
        card = [i for i, step in enumerate(steps) if "screenshot" in step]
        self.assertLess(network[0], card[0])

    def test_a_screen_is_told_from_the_one_before_it(self):
        # Between two pages that differ in little, the wait must look at that.
        size = smoke.WIDTH * smoke.HEIGHT
        starting, running = [7] * size, [7] * size
        running[5000] = 9
        s = smoke.Script("pair-boot", {"starting": starting, "running": running}, self.dir)
        s.screen("running", unlike="starting")
        self.assertIn({"x": 5000 % smoke.WIDTH, "y": 5000 // smoke.WIDTH, "color": smoke.hex888(9), "tolerance": 0,
                       "timeout": "20s"}, [step.get("wait_pixel") for step in s.steps])

    def test_an_apps_own_text_is_no_extension(self):
        log = "\n".join(smoke.expected("v1-candidate", "first") + ["app: extension cord attached"])
        self.assertEqual(self.failures(log=log), [])

    def test_the_emulator_gets_no_stdin(self):
        # The fake prints what it can read. Give this process a stdin with text.
        read, write = os.pipe()
        os.write(write, b"failed to import\n")
        os.close(write)
        saved = os.dup(0)
        try:
            os.dup2(read, 0)
            self.assertEqual(self.failures(stdin=True), [])
        finally:
            os.dup2(saved, 0)
            os.close(saved)
            os.close(read)

    def test_planted_summary_symlink_is_not_read(self):
        target = os.path.join(self.dir, "host.json")
        with open(target, "w") as f:
            json.dump({"cycles": 1, "boots": "private text"}, f)
        found = self.failures(symlink=target)
        self.assertEqual(len(found), 1)
        self.assertNotIn("private text", found[0])

    def test_planted_symlink_is_not_written_through(self):
        target = os.path.join(self.dir, "host-file")
        with open(target, "w") as f:
            f.write("mine")
        os.symlink(target, os.path.join(self.dir, "first.yaml"))
        self.assertEqual(self.failures(), [])
        with open(target) as f:
            self.assertEqual(f.read(), "mine")


class Ctf(unittest.TestCase):
    def test_any_frame_of_a_moving_screen_matches(self):
        other = [c ^ 1 for c in PICTURE]
        screens = {"name": other, "name.1": PICTURE}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "p.png")
            png(path, PICTURE, filters=(0,))
            self.assertIsNone(smoke.compare("name", screens, path))
            self.assertIn("differs", smoke.compare("name", {"name": other}, path))

    def test_only_our_interrupt_is_no_failure(self):
        interrupt = "Traceback (most recent call last):\n  File \"main.py\", line 1\nKeyboardInterrupt: \n"
        self.assertNotIn("Traceback", smoke.INTERRUPTED.sub("", interrupt, count=1))
        error = "Traceback (most recent call last):\n  File \"main.py\", line 1\nNameError: x\n"
        self.assertIn("Traceback", smoke.INTERRUPTED.sub("", error + interrupt, count=1))


class Runner(unittest.TestCase):
    def test_sandbox_binds_only_the_store_and_the_keep_folder(self):
        command = smoke.sandbox("bwrap", "/k")
        binds = [command[i:i + 3] for i, x in enumerate(command) if x.startswith("--") and "bind" in x]
        self.assertEqual(binds, [["--ro-bind", "/nix/store", "/nix/store"], ["--bind", "/k", "/k"]])
        self.assertIn("--unshare-all", command)

    def test_crash_keeps_the_console_lines(self):
        log = "ZenibaOS: here\nSIGSEGV: segmentation violation\n" + "rax 0x0\n" * 100
        self.assertIn("ZenibaOS: here", smoke.tail(log))
        self.assertIn("SIGSEGV", smoke.tail(log))
        log = "ZenibaOS: here\n>>> SIGQUIT: quit\n" + "rax 0x0\n" * 100
        self.assertIn("ZenibaOS: here", smoke.tail(log))
        self.assertIn("SIGQUIT", smoke.tail(log))

    def test_keep_refuses_the_home_folder_and_its_parents(self):
        for folder in (os.path.expanduser("~"), os.path.dirname(os.path.realpath(os.path.expanduser("~"))), "/"):
            with self.assertRaises(SystemExit) as stopped:
                smoke.keep_folder(folder)
            self.assertIn("home folder", str(stopped.exception))


if __name__ == "__main__":
    unittest.main()
