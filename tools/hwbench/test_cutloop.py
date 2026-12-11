# SPDX-License-Identifier: Apache-2.0
"""Tests for cutloop.py.

The badge code runs under CPython with fake modules in sys.modules.
The fake zeniba_settings.save raises StopLoop after N saves so the
endless loop ends and the printed lines can be checked.
"""

import contextlib
import io
import re
import sys
import types
import unittest

import cutloop
from cutloop import (
    PAIRS,
    check_code,
    judge,
    loop_code,
    parse_check,
    parse_saved,
    parse_start,
    summarize,
)

THREE_PAIRS = (("clock", None), ("clock", "minutely"), ("probe", None))


class StopLoop(Exception):
    """Raised by the fake save to end the endless loop."""


class FakeTime(types.ModuleType):
    def __init__(self):
        types.ModuleType.__init__(self, "time")
        self.sleeps = []
        self.ticks = [1000000]

    def ticks_us(self):
        self.ticks[0] += 250
        return self.ticks[0]

    def ticks_diff(self, end, start):
        return end - start

    def sleep_ms(self, ms):
        self.sleeps.append(ms)


class FakeBoard(types.ModuleType):
    def __init__(self):
        types.ModuleType.__init__(self, "_zeniba_board")
        self.WIDTH = 320
        self.HEIGHT = 240
        self.fills = []
        self.texts = []
        self.presented = 0

    def fill(self, x, y, w, h, color):
        self.fills.append((x, y, w, h, color))

    def text(self, x, y, text, scale, color):
        self.texts.append((x, y, text, scale, color))

    def present(self):
        self.presented += 1


class FakeSettings(types.ModuleType):
    def __init__(self, loaded, stop_after):
        types.ModuleType.__init__(self, "zeniba_settings")
        self.loaded = loaded
        self.stop_after = stop_after
        self.saved = []

    def load(self):
        return dict(self.loaded)

    def save(self, foreground, worker=None):
        if len(self.saved) >= self.stop_after:
            raise StopLoop()
        self.saved.append((foreground, worker))
        return {"foreground": foreground, "worker": worker}


class FakeStorage(types.ModuleType):
    def __init__(self, state):
        types.ModuleType.__init__(self, "zeniba_storage")
        self.state = state

    def private_state(self):
        return self.state


def run_code(code, modules, listdir=None, stop=None):
    """exec() code with the fake modules injected; returns stdout text.
    ``stop`` names an exception class that ends the code early (the fake
    save raising StopLoop); its output up to that point is returned."""
    saved = {}
    for name, module in modules.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = module
    real_listdir = None
    if listdir is not None:
        import os

        real_listdir = os.listdir
        os.listdir = listdir
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            try:
                exec(code, {})
            except BaseException as exc:
                if stop is not None and isinstance(exc, stop):
                    pass
                else:
                    raise
    finally:
        if real_listdir is not None:
            import os

            os.listdir = real_listdir
        for name, module in saved.items():
            if module is None:
                del sys.modules[name]
            else:
                sys.modules[name] = module
    return out.getvalue()


class TestLoopCode(unittest.TestCase):
    def exec_loop(self, cut, stop_after, pairs=PAIRS, loaded=None):
        if loaded is None:
            loaded = {
                "foreground": "clock",
                "worker": "minutely",
                "source": "saved",
                "reason": "",
            }
        fake_time = FakeTime()
        board = FakeBoard()
        settings = FakeSettings(loaded, stop_after)
        modules = {
            "time": fake_time,
            "_zeniba_board": board,
            "zeniba_settings": settings,
        }
        text = run_code(loop_code(cut, pairs), modules, stop=StopLoop)
        return text, fake_time, board, settings

    def test_printed_lines_and_alternation(self):
        text, fake_time, board, settings = self.exec_loop(7, 9)
        lines = text.splitlines()
        self.assertEqual(
            lines[0],
            "CUTLOOP start cut=7 foreground='clock' worker='minutely' source=saved",
        )
        saved = parse_saved(lines)
        self.assertEqual(len(saved), 9)
        for n, record in enumerate(saved):
            self.assertEqual(record["cut"], 7)
            self.assertEqual(record["n"], n)
            self.assertEqual(record["pair"], n % 2)
            self.assertGreater(record["us"], 0)
        self.assertEqual(
            settings.saved,
            [("clock", None), ("clock", "minutely")] * 4 + [("clock", None)],
        )
        self.assertEqual(fake_time.sleeps, [n % 7 for n in range(9)])

    def test_screen(self):
        _text, _fake_time, board, _settings = self.exec_loop(3, 0)
        self.assertEqual(board.fills, [(0, 0, 320, 240, 0)])
        self.assertEqual(
            board.texts,
            [(4, 20, "CUT 3", 2, 0xFFFF), (4, 60, "PULL USB NOW", 2, 0xFFE0)],
        )
        self.assertEqual(board.presented, 1)

    def test_three_pairs(self):
        text, _fake_time, _board, _settings = self.exec_loop(0, 7, THREE_PAIRS)
        saved = parse_saved(text.splitlines())
        self.assertEqual([r["pair"] for r in saved], [0, 1, 2, 0, 1, 2, 0])

    def test_torn_last_line_ignored(self):
        text, _fake_time, _board, _settings = self.exec_loop(1, 4)
        lines = text.splitlines()
        torn = lines[:-1] + [lines[-1][:20]]
        saved = parse_saved(torn)
        self.assertEqual(len(saved), 3)
        start = parse_start(lines)
        self.assertEqual(start["cut"], 1)
        self.assertIsNone(parse_start([lines[0][:25]]))

    def test_no_fstrings_and_compiles(self):
        for code in (loop_code(0), check_code()):
            compile(code, "<cutloop>", "exec")
            self.assertIsNone(re.search(r"\bf'", code))
            self.assertIsNone(re.search(r'\bf"', code))


class TestCheckCode(unittest.TestCase):
    def test_check_lines(self):
        settings = FakeSettings(
            {
                "foreground": "clock",
                "worker": "minutely",
                "source": "saved",
                "reason": "",
            },
            0,
        )
        storage = FakeStorage(("mounted", ""))
        modules = {
            "zeniba_settings": settings,
            "zeniba_storage": storage,
        }
        text = run_code(check_code(), modules, listdir=lambda path: ["zeniba", "boot.py", "app"])
        check = parse_check(text.splitlines())
        self.assertEqual(check["foreground"], "clock")
        self.assertEqual(check["worker"], "minutely")
        self.assertEqual(check["source"], "saved")
        self.assertEqual(check["reason"], "")
        self.assertEqual(check["private"], "('mounted', '')")
        self.assertEqual(check["root"], ["app", "boot.py", "zeniba"])
        self.assertIs(check["restarted"], True)

    def test_a_badge_that_kept_running_still_has_the_loops_global(self):
        self.assertIn("\nCUTLOOP_RAN = cut\n", loop_code(3))
        for ran, restarted in ((False, "1"), (True, "0")):
            line = check_code().splitlines()[-1]
            scope = {"CUTLOOP_RAN": 3} if ran else {}
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                exec(line, scope)
            self.assertEqual(out.getvalue(), "CUTCHECK restarted=%s\n" % restarted)

    def test_missing_lines_raise(self):
        settings = FakeSettings(
            {"foreground": None, "worker": None, "source": "default", "reason": "no saved selection"},
            0,
        )
        storage = FakeStorage(("unmounted", "not mounted"))
        modules = {
            "zeniba_settings": settings,
            "zeniba_storage": storage,
        }
        text = run_code(check_code(), modules, listdir=lambda path: ["boot.py"])
        lines = text.splitlines()
        parse_check(lines)
        with self.assertRaises(ValueError):
            parse_check(lines[:1])
        with self.assertRaises(ValueError):
            parse_check(lines[:2])
        with self.assertRaises(ValueError):
            parse_check(["nonsense"])


class TestParsers(unittest.TestCase):
    def test_parse_start_last_line_wins(self):
        lines = [
            "CUTLOOP start cut=0 foreground=None worker=None source=default",
            "noise",
            "CUTLOOP start cut=1 foreground='clock' worker='minutely' source=saved",
            "CUTLOOP start cut=2 foreg",
        ]
        start = parse_start(lines)
        self.assertEqual(
            start,
            {"cut": 1, "foreground": "clock", "worker": "minutely", "source": "saved"},
        )
        self.assertIsNone(parse_start(["nothing here"]))
        self.assertIsNone(parse_start([]))

    def test_parse_saved(self):
        lines = [
            "CUTLOOP saved cut=0 n=0 pair=0 us=1200",
            "CUTLOOP saved cut=0 n=1 pair=1 us=900",
            "CUTLOOP saved cut=0 n=2 pai",
        ]
        saved = parse_saved(lines)
        self.assertEqual(
            saved,
            [
                {"cut": 0, "n": 0, "pair": 0, "us": 1200},
                {"cut": 0, "n": 1, "pair": 1, "us": 900},
            ],
        )

    def test_parse_check_last_complete_set(self):
        first = [
            "CUTCHECK selection foreground='clock' worker=None source=saved reason=''",
            "CUTCHECK private=('mounted', '')",
            "CUTCHECK root=['boot.py', 'zeniba']",
            "CUTCHECK restarted=1",
        ]
        second = [
            "CUTCHECK selection foreground='clock' worker='minutely' source=saved reason=''",
            "CUTCHECK private=('mounted', '')",
            "CUTCHECK root=['app', 'boot.py']",
            "CUTCHECK restarted=1",
        ]
        check = parse_check(first + ["noise"] + second)
        self.assertEqual(check["worker"], "minutely")
        self.assertEqual(check["root"], ["app", "boot.py"])
        # An incomplete second set does not displace the first.
        check = parse_check(first + second[:3])
        self.assertEqual(check["worker"], None)


def saved_pairs(*pairs):
    return [
        {"cut": 0, "n": i, "pair": pair, "us": 100}
        for i, pair in enumerate(pairs)
    ]


def check_of(foreground, worker, source="saved", reason="", restarted=True):
    return {
        "foreground": foreground,
        "worker": worker,
        "source": source,
        "reason": reason,
        "private": "('mounted', '')",
        "root": ["boot.py"],
        "restarted": restarted,
    }


class TestJudge(unittest.TestCase):
    def test_no_restart_is_no_power_cut(self):
        result = judge(saved_pairs(0, 1, 0), check_of("clock", None, restarted=False))
        self.assertFalse(result["ok"])
        self.assertIn("battery", result["why"])

    def test_ok_printed(self):
        result = judge(saved_pairs(0, 1, 0), check_of("clock", None))
        self.assertTrue(result["ok"])
        self.assertEqual(result["why"], "ok")
        self.assertEqual(result["last_saved_pair"], 0)
        self.assertEqual(result["found_pair"], 0)
        self.assertEqual(result["saves"], 3)
        self.assertFalse(result["in_flight"])

    def test_ok_in_flight(self):
        result = judge(saved_pairs(0), check_of("clock", "minutely"))
        self.assertTrue(result["ok"])
        self.assertTrue(result["in_flight"])
        self.assertEqual(result["found_pair"], 1)

    def test_no_save_before_the_cut(self):
        result = judge([], check_of("clock", None))
        self.assertFalse(result["ok"])
        self.assertEqual(result["why"], "no save before the cut")
        self.assertIsNone(result["last_saved_pair"])
        self.assertEqual(result["found_pair"], 0)

    def test_not_saved(self):
        result = judge(
            saved_pairs(0),
            check_of(None, None, source="default", reason="no saved selection"),
        )
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["why"], "selection is not saved: default no saved selection"
        )

    def test_no_matching_pair(self):
        result = judge(saved_pairs(0), check_of("probe", None))
        self.assertFalse(result["ok"])
        self.assertEqual(result["why"], "selection matches no saved pair")
        self.assertIsNone(result["found_pair"])

    def test_three_pairs_older_selection(self):
        # Last printed pair is 2; the one after it in the cycle is 0,
        # so the cut finding pair 1 is older than both.
        result = judge(
            saved_pairs(0, 1, 2), check_of("clock", "minutely"), THREE_PAIRS
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["why"], "an older selection came back")
        self.assertEqual(result["found_pair"], 1)
        self.assertEqual(result["last_saved_pair"], 2)

    def test_three_pairs_next(self):
        result = judge(saved_pairs(1), check_of("probe", None), THREE_PAIRS)
        self.assertTrue(result["ok"])
        self.assertTrue(result["in_flight"])
        self.assertEqual(result["found_pair"], 2)

    def test_summarize(self):
        results = [
            judge(saved_pairs(0, 1, 0), check_of("clock", None)),
            judge(saved_pairs(0), check_of("clock", "minutely")),
            judge([], check_of("clock", None)),
            judge(saved_pairs(0), check_of(None, None, source="default", reason="x")),
            judge(saved_pairs(0, 1, 0), check_of("clock", "minutely")),
        ]
        summary = summarize(results)
        self.assertEqual(
            summary,
            {"cuts": 5, "ok": 3, "in_flight": 2, "saves": 8, "failed": [2, 3]},
        )
        self.assertEqual(summarize([]), {"cuts": 0, "ok": 0, "in_flight": 0, "saves": 0, "failed": []})


class TestPairs(unittest.TestCase):
    def test_pairs_constant(self):
        self.assertEqual(PAIRS, (("clock", None), ("clock", "minutely")))


if __name__ == "__main__":
    unittest.main()
