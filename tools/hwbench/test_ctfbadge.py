# SPDX-License-Identifier: Apache-2.0
"""ctfbadge with a fake console and a fake file system."""

import base64
import hashlib
import json
import os
import pty
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
APP = HERE.parent.parent / "apps" / "ctf"
sys.path.insert(0, str(HERE))

import ctfbadge  # noqa: E402
import logparse  # noqa: E402
import repl  # noqa: E402

FILES = {"/zeniba/ctf/s-hamburg-1.json": b"12345678[1]", "/system/apps/ctf/settings.json": b"{}",
         "/config.txt": bytes(range(256)) * 5}


def run(files):
    """What the badge prints for LISTING and READ."""

    def go(code):
        if code == ctfbadge.LISTING:
            return "".join("BKF %s\n" % json.dumps([p, hashlib.sha256(d).hexdigest()])
                           for p, d in files.items()) + "BKF-END\n"
        path = re.search(r"open\('([^']+)'", code).group(1)
        return "BKD %s\nBKD-END\n" % base64.b64encode(files[path]).decode()

    return go


class SnippetTest(unittest.TestCase):
    def test_what_runs_on_the_badge_compiles(self):
        for code in (ctfbadge.PAD, ctfbadge.IDENTITY, ctfbadge.SCORES % "hamburg-1", ctfbadge.LISTING,
                     ctfbadge.READ % "/a b'c"):
            compile(code, "badge", "exec")

    def test_the_listing_needs_both_volumes_mounted(self):
        for points in (["/"], ["/system"], []):
            vfs = types.SimpleNamespace(mount=lambda points=points: [(None, p) for p in points])
            with mock.patch.dict(sys.modules, {"vfs": vfs}):
                with self.assertRaisesRegex(OSError, "not mounted"):
                    exec(ctfbadge.LISTING, {})

    def test_screens_and_label_are_those_of_controls(self):
        source = (APP / "main.py").read_text(encoding="utf-8")
        names = re.search(r"^([A-Z, ]+) = range\(7\)$", source, re.M).group(1).split(", ")
        for name in ("HOME", "JOIN", "ASK", "STOPPED"):
            self.assertEqual(names.index(name), getattr(ctfbadge, name), name)
        self.assertEqual(json.loads((APP / "app.json").read_text())["name"], ctfbadge.CONTROLS)

    def test_tagged_and_pad_lines(self):
        self.assertEqual(ctfbadge.tagged('noise\nID ["v", "m"]\n', "ID"), ["v", "m"])
        with self.assertRaises(ctfbadge.BadgeError):
            ctfbadge.tagged("", "ID")
        self.assertEqual(ctfbadge.parse_pad(['OKPAD {"n": 0}', "log", 'PAD {"n": 1}', 'PAD {"n"'])["n"], 1)
        self.assertIsNone(ctfbadge.parse_pad(["nothing"]))


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bench = tmp.name
        self.folder = os.path.join(self.bench, "ctf-backup-ABC-1")
        ctfbadge.backup(run(FILES), self.folder, "ABC", "v")

    def verify(self, files=FILES, serial="ABC"):
        listing = ctfbadge.parse_listing(run(files)(ctfbadge.LISTING))
        return ctfbadge.verify_backup(ctfbadge.latest_backup(self.bench, "ABC"), serial, listing)

    def test_both_volumes(self):
        self.assertIsNone(self.verify())
        for path in ("public/apps/ctf/settings.json", "private/config.txt", "private/zeniba/ctf/s-hamburg-1.json"):
            self.assertTrue(os.path.isfile(os.path.join(self.folder, path)), path)

    def test_refusals(self):
        self.assertIn("another badge", self.verify(serial="DEF"))
        self.assertIn("changed", self.verify(dict(FILES, **{"/new": b"x"})))
        self.assertIn("no backup", ctfbadge.verify_backup(None, "ABC", {}))
        with open(os.path.join(self.folder, "private", "config.txt"), "ab") as f:
            f.write(b"!")
        self.assertIn("damaged", self.verify())
        os.unlink(os.path.join(self.folder, "private", "config.txt"))
        self.assertIn("missing", self.verify())

    def test_one_volume_is_not_enough(self):
        for n, files in enumerate(({"/a": b"1"}, {"/system/a": b"1"}, {})):
            folder = os.path.join(self.bench, "ctf-backup-ABC-%d" % (n + 2))
            with self.assertRaises(ctfbadge.BadgeError):
                ctfbadge.backup(run(files), folder, "ABC", "v")
            self.assertFalse(os.path.exists(folder))
        self.assertEqual(ctfbadge.latest_backup(self.bench, "ABC"), self.folder)

    def test_what_was_copied_is_counted_for_each_volume(self):
        self.assertEqual(ctfbadge.volume_totals(self.folder, FILES),
                         {"public": (1, 2), "private": (2, 11 + 256 * 5)})

    def test_cut_output_and_odd_paths(self):
        with self.assertRaises(ValueError):
            ctfbadge.parse_listing("BKF []\n")
        with self.assertRaises(ValueError):
            ctfbadge.parse_file("BKD aGk=\n")
        for path in ("/", "/a/../b", "/./a"):
            with self.assertRaises(ValueError):
                ctfbadge.local_path("x", path)


class Menu:
    """Stands in for the pad script: a launcher with rows."""

    def __init__(self):
        self.records, self.sent = [], []
        self.state = {"n": 0, "mode": "app", "sel": 0, "items": ["Clock", "CTF Controls", "Processes", "Sleep"],
                      "apps": ["Clock", "CTF Controls"], "fg": 2, "wk": 0}

    def mark(self, label):
        return len(self.records)

    def lines_since(self, offset):
        return [logparse.Line(x, 0, 0) for x in self.records[offset:]]

    def write(self, data):
        c = data.decode()
        self.sent.append(c)
        s = self.state
        s["n"] += 1
        if c == "h":
            s["mode"] = "launcher"
        elif c == "d" and s["mode"] == "launcher":
            s["sel"] = (s["sel"] + 1) % len(s["items"])
        elif c == "c" and s["mode"] == "sleep":
            s["mode"] = "launcher"
        elif c == "a" and s["mode"] == "launcher":
            s["mode"] = "sleep" if s["items"][s["sel"]] == "Sleep" else "app"
        self.records.append("PAD " + json.dumps(s))


class PadTest(unittest.TestCase):
    def pad(self):
        link = Menu()
        pad = ctfbadge.Pad(link)
        pad.n = 0
        return pad, link

    def test_rows_are_found_and_pressed(self):
        pad, link = self.pad()
        pad.sleep()
        self.assertEqual(link.state["mode"], "sleep")
        self.assertEqual([c for c in link.sent if c != "s"], ["h", "d", "d", "d", "a"])

    def test_wake_needs_a_sleeping_badge(self):
        pad, link = self.pad()
        with self.assertRaises(ctfbadge.BadgeError):
            pad.wake()
        self.assertNotIn("c", link.sent)
        pad.sleep()
        pad.wake()
        self.assertEqual(link.state["mode"], "launcher")

    def test_other_app_and_missing_row(self):
        pad, link = self.pad()
        self.assertEqual(pad.other_app(), "Clock")
        with self.assertRaises(ctfbadge.BadgeError):
            pad.select("USB disk mode")

    def test_no_answer(self):
        pad, _ = self.pad()
        with self.assertRaises(ctfbadge.BadgeError):
            pad.wait_state(5, 0)


class Records(repl.Badge):
    def __init__(self, events=(), stream=""):
        self.events, self.stream = [{"d": "ev", "s": e} for e in events], stream

    def _records(self, offset):
        return self.events[offset:]

    def stream_since(self, offset):
        return self.stream


class ConsoleTest(unittest.TestCase):
    def test_a_restart_is_the_port_going_and_coming_back(self):
        for events, want in (((), False), (("close",), False), (("open",), False), (("open", "close"), False),
                             (("close", "open"), True), (("close", "open", "close"), False),
                             (("close EIO", "open /dev/ttyACM0"), True)):
            self.assertIs(ctfbadge.Console(Records(events)).restarted(0, 0), want, events)

    def test_a_restart_that_is_over_counts(self):
        """The port goes and comes back before anything looks at it."""
        with tempfile.TemporaryDirectory() as folder:
            port, ends = Path(folder) / "port", []

            def plug():
                ends[:] = pty.openpty()
                port.symlink_to(os.ttyname(ends[1]))

            def unplug():
                port.unlink(missing_ok=True)
                while ends:
                    os.close(ends.pop())

            plug()
            link = ctfbadge.Link(str(port))
            try:
                console = ctfbadge.Console(link)
                self.assertTrue(link.wait_connected(20))

                def restart():
                    since = link.mark("restart")
                    unplug()
                    self.assertTrue(link.wait_closed(since, 20))
                    plug()
                    self.assertTrue(link.wait_reopened(since, 20))
                    return since

                since = restart()
                self.assertTrue(console.restarted(since, 0))
                with mock.patch.object(link, "expect"):
                    console.booted(since)

                pad = ctfbadge.Pad(link)
                with mock.patch.object(pad, "select"), \
                        mock.patch.object(link, "write", lambda data: restart()):
                    pad.disk()

                # One from before the mark does not count.
                since, wait = link.mark("nothing"), link.wait_closed
                with mock.patch.object(link, "wait_closed", lambda since, timeout: wait(since, 0)):
                    with self.assertRaisesRegex(ctfbadge.BadgeError, "did not reset"):
                        console.booted(since)
            finally:
                link.close()
                unplug()

    def test_a_returned_prompt_means_no_fault(self):
        line = "machine.mem32[0x30000000]\n"
        for stream, faulted in ((line, True), ("\r\n>>> ", True), ("\n>>> " + line, True),
                                (line + "0\n>>> ", False), (line + "Traceback\nOSError\n>>> ", False)):
            got = ctfbadge.Console(Records(stream=stream)).prompt_back(0)
            self.assertIs(got is None, faulted, repr(stream))


class HandsTest(unittest.TestCase):
    def test_numbered_instructions_wait_for_the_person(self):
        out, asked = [], []
        hands = ctfbadge.Hands(None, ask=lambda q: asked.append(q) or "y", ask_secret=lambda q: "abcd efgh",
                               out=out.append, clock=lambda: 7)
        self.assertEqual(hands.stop(), 7)
        self.assertEqual(hands.ended(), {"sessions": True, "listeners": True, "radio": True})
        self.assertEqual(hands.key(), "abcdefgh")
        self.assertEqual([x[:2] for x in out if x], ["1.", "2."])
        self.assertEqual(len(asked), 3)


if __name__ == "__main__":
    unittest.main()
