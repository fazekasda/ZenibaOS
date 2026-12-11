# SPDX-License-Identifier: Apache-2.0
"""Tests for cue.py: the cue rules, the WAV writer, follow() and main().

No test touches real hardware or a real player: `follow()` gets fake
clocks and a fake `play`, and `main()` gets a fake player and a mocked
`subprocess.Popen`. Everything lives in temporary directories.
"""

import io
import json
import os
import tempfile
import unittest
import wave
from unittest import mock

import cue


def rec(text, d="rx", **extra):
    """One serial log record as a line, like serialmux.py writes."""
    record = {"t": 1765372800.0, "m": 5123.0, "d": d, "s": text,
              "p": False}
    record.update(extra)
    return json.dumps(record) + "\n"


class SoundsTest(unittest.TestCase):
    def test_table(self):
        self.assertEqual(set(cue.SOUNDS), {"start", "a", "home", "end"})
        self.assertEqual(cue.SOUNDS["start"],
                         [(0, 0.6), (330, 0.25), (0, 0.1), (330, 0.25)])
        self.assertEqual(cue.SOUNDS["a"],
                         [(0, 0.15), (880, 0.9), (0, 0.2)])
        self.assertEqual(cue.SOUNDS["home"],
                         [(0, 0.15), (600, 0.2), (0, 0.12), (600, 0.2),
                          (0, 0.12), (600, 0.2), (0, 0.12)])
        self.assertEqual(cue.SOUNDS["end"],
                         [(0, 0.15), (520, 0.25), (780, 0.4)])


class WriteWavTest(unittest.TestCase):
    def test_readable_mono_16bit_of_right_length(self):
        notes = [(0, 0.1), (330, 0.2), (0, 0.05)]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "test.wav")
            cue.write_wav(path, notes, rate=22050)
            with wave.open(path, "rb") as handle:
                self.assertEqual(handle.getnchannels(), 1)
                self.assertEqual(handle.getsampwidth(), 2)
                self.assertEqual(handle.getframerate(), 22050)
                expected = sum(int(round(s * 22050)) for _, s in notes)
                self.assertEqual(handle.getnframes(), expected)

    def test_silence_is_not_all_zeros(self):
        # Frequency 0 is a 60 Hz hum, not true silence, so audio
        # outputs that sleep do not swallow the first sound.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "hush.wav")
            cue.write_wav(path, [(0, 0.05)], rate=22050)
            with wave.open(path, "rb") as handle:
                frames = handle.readframes(handle.getnframes())
            self.assertTrue(any(frames[i:i + 2] != b"\x00\x00"
                                for i in range(0, len(frames), 2)))


class CuesTest(unittest.TestCase):
    def test_start_cancels_waiting(self):
        c = cue.Cues()
        self.assertEqual(c.line("ACTION press A", 0), "a")
        self.assertEqual(c.waiting, "a")
        self.assertEqual(c.line("P08 1 ms BEGIN run=7", 5), "start")
        self.assertIsNone(c.waiting)

    def test_press_a_waits_until_limit(self):
        c = cue.Cues()
        self.assertEqual(c.line("ACTION press A", 0), "a")
        self.assertEqual(c.waiting, "a")
        self.assertEqual(c.tick(16.9), "a")
        self.assertIsNone(c.tick(17.0))  # the limit: the waiting ends
        self.assertIsNone(c.waiting)

    def test_press_home_waits_until_limit(self):
        c = cue.Cues()
        self.assertEqual(c.line("ACTION press HOME", 0), "home")
        self.assertEqual(c.waiting, "home")
        self.assertEqual(c.tick(11.9), "home")
        self.assertIsNone(c.tick(12.0))
        self.assertIsNone(c.waiting)

    def test_press_ends_waiting(self):
        c = cue.Cues()
        c.line("ACTION press A", 0)
        self.assertIsNone(c.line("keys: press mask=16", 3))
        self.assertIsNone(c.waiting)
        c.line("ACTION press HOME", 5)
        self.assertIsNone(c.line("home press: home_press pin", 6))
        self.assertIsNone(c.waiting)

    def test_presses_do_not_end_the_wrong_wait(self):
        c = cue.Cues()
        c.line("ACTION press A", 0)
        c.line("keys: home_press pin", 1)  # HOME's press does not end A
        self.assertEqual(c.waiting, "a")
        c.line("ACTION press HOME", 2)
        c.line("keys: press mask=16", 3)  # A's press does not end HOME
        self.assertEqual(c.waiting, "home")

    def test_end_cancels_and_finishes(self):
        c = cue.Cues()
        c.line("ACTION press A", 0)
        self.assertEqual(c.line("P08 1 ms END run=7 ok", 4), "end")
        self.assertIsNone(c.waiting)
        self.assertTrue(c.finished)

    def test_rule_order(self):
        # BEGIN wins over a press ending the waiting.
        c = cue.Cues()
        c.line("ACTION press A", 0)
        self.assertEqual(c.line("P08 1 ms BEGIN run=9", 1), "start")
        # END after the waiting has ended still plays.
        c = cue.Cues()
        self.assertEqual(c.line("P08 1 ms END run=9", 1), "end")
        # A press of the other button switches the waiting.
        c = cue.Cues()
        c.line("ACTION press HOME", 0)
        self.assertEqual(c.line("ACTION press A", 1), "a")
        self.assertEqual(c.waiting, "a")
        self.assertIsNone(c.tick(2.9))

    def test_repeats_only_after_repeat_s(self):
        c = cue.Cues(repeat_s=2.0)
        c.line("ACTION press A", 0)  # the first "a" at 0
        self.assertIsNone(c.tick(1.9))
        self.assertEqual(c.tick(2.0), "a")
        self.assertIsNone(c.tick(3.9))
        self.assertEqual(c.tick(4.0), "a")  # 2 s after the last repeat

    def test_repeat_after_line_resets_the_timer(self):
        c = cue.Cues(repeat_s=2.0)
        c.line("ACTION press A", 0)
        self.assertEqual(c.tick(2.0), "a")
        c.line("noise", 2.5)  # a line does not reset, the tick did
        self.assertEqual(c.tick(4.0), "a")

    def test_no_repeat_after_the_limit(self):
        c = cue.Cues(repeat_s=2.0)
        c.line("ACTION press HOME", 0)
        self.assertEqual(c.tick(2.0), "home")
        self.assertEqual(c.tick(10.0), "home")
        self.assertIsNone(c.tick(12.0))
        self.assertIsNone(c.waiting)
        self.assertIsNone(c.tick(14.0))

    def test_no_repeat_when_not_waiting(self):
        c = cue.Cues()
        self.assertIsNone(c.tick(100.0))


class PlayerTest(unittest.TestCase):
    def test_first_found_wins(self):
        with mock.patch.object(cue.shutil, "which",
                               side_effect=[None, "/usr/bin/paplay"]):
            self.assertEqual(cue.player(), "/usr/bin/paplay")

    def test_none_when_nothing_found(self):
        with mock.patch.object(cue.shutil, "which",
                               return_value=None):
            self.assertIsNone(cue.player())


class FakeBench:
    """A fake clock with queued actions for the follow() tests."""

    def __init__(self):
        self.now = 0.0
        self.actions = []

    def clock(self):
        return self.now

    def sleep(self, _):
        self.now += 0.03
        if self.actions:
            self.actions.pop(0)()


class FollowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "serial.jsonl")
        self.played = []
        self.bench = FakeBench()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(text)

    def run_follow(self, timeout_s=30, cues=None):
        return cue.follow(self.path, timeout_s, self.played.append,
                          clock=self.bench.clock, sleep=self.bench.sleep,
                          cues=cues)

    def test_old_lines_ignored_and_run_finishes(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write(rec("P08 1 ms BEGIN run=old"))  # before follow: ignored
        self.bench.actions = [
            lambda: self.write(rec("ACTION press A")),
            lambda: (self.write(rec("keys: press mask=16")),
                     self.write(rec("P08 1 ms END run=7 ok"))),
        ]
        self.assertTrue(self.run_follow())
        self.assertEqual(self.played, ["a", "end"])

    def test_a_partial_line_behind_a_complete_one_is_kept(self):
        self.write("")
        whole = rec("ACTION press A") + rec("P08 1 ms END run=7")
        self.bench.actions = [lambda: self.write(whole[:-20]), lambda: self.write(whole[-20:])]
        self.assertTrue(self.run_follow())
        self.assertEqual(self.played, ["a", "end"])

    def test_tx_and_ev_records_ignored(self):
        self.write("")
        self.bench.actions = [
            lambda: (self.write(rec("P08 1 ms BEGIN run=1", d="tx")),
                     self.write(rec("P08 1 ms END run=1", d="ev"))),
            lambda: self.write(rec("P08 1 ms END run=1 ok")),
        ]
        self.assertTrue(self.run_follow())
        self.assertEqual(self.played, ["end"])

    def test_partial_line_kept_and_completed(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("")
        self.bench.actions = [
            # a record being written: no trailing newline yet
            lambda: self.write('{"t": 1.0, "m": 2.0, "d": "rx", '
                               '"s": "P08 1 ms END run='),
            lambda: self.write('7 ok", "p": false}\n'),
        ]
        self.assertTrue(self.run_follow())
        self.assertEqual(self.played, ["end"])

    def test_timeout(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("")
        self.assertFalse(self.run_follow(timeout_s=0.1))
        self.assertEqual(self.played, [])

    def test_repeats_until_press_or_timeout(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("")
        cues = cue.Cues(repeat_s=1.0)

        class Fast(FakeBench):
            def sleep(self, _):
                self.now += 1.0
                if self.actions:
                    self.actions.pop(0)()

        self.bench = Fast()
        self.bench.actions = [lambda: self.write(rec("ACTION press A"))]
        # A never gets pressed: the first "a" at 1 s, then repeats at
        # 2, 3, 4 s until the 5 s timeout. The 17 s limit never matters.
        self.assertFalse(self.run_follow(timeout_s=5, cues=cues))
        self.assertEqual(self.played, ["a", "a", "a", "a"])


class MainTest(unittest.TestCase):
    def test_without_player(self):
        err = io.StringIO()
        with mock.patch.object(cue, "player", return_value=None), \
                mock.patch("sys.stderr", err):
            rc = cue.main(["--log", "nope.jsonl"])
        self.assertEqual(rc, 1)
        self.assertIn("no audio player", err.getvalue())

    def test_test_mode_plays_all_four_in_order(self):
        proc = mock.Mock()
        proc.wait.return_value = 0
        with mock.patch.object(cue, "player",
                               return_value="/fake/pw-play"), \
                mock.patch.object(cue.subprocess, "Popen",
                                  return_value=proc) as popen:
            rc = cue.main(["--log", "nope.jsonl", "--test"])
        self.assertEqual(rc, 0)
        self.assertEqual(popen.call_count, 4)
        names = [os.path.basename(call.args[0][1])
                 for call in popen.call_args_list]
        self.assertEqual(names, ["start.wav", "a.wav", "home.wav",
                                 "end.wav"])
        for call in popen.call_args_list:
            self.assertEqual(call.args[0][0], "/fake/pw-play")
            self.assertEqual(call.kwargs["stderr"],
                             cue.subprocess.DEVNULL)
        self.assertEqual(proc.wait.call_count, 4)


if __name__ == "__main__":
    unittest.main()
