# SPDX-License-Identifier: Apache-2.0
"""Tests for logparse.py."""

import json
import os
import tempfile
import unittest

from logparse import (
    Line,
    find,
    find_all,
    kv,
    lines,
    p08,
    procman_home,
    read_log,
    rtc_state,
    s02,
    since_mark,
    zeniba,
)

P08_PASS = [
    "P08       0 ms BEGIN run=p80badc0de power_on_run=1 release=1.29.0 version=bw-1.29.0-gc-zenibaos-p08",
    "P08   60001 ms RADIO service polls=12000 gap_us_max=1600000 gap_active_us_max=40000 gaps_over_20ms=30 gaps_over_50ms=12 gaps_over_100ms=9 poll_us_max=8000 join_ms=2100",
    "P08   60001 ms RADIO dispatch callback0_us_max=1500300 callback1_us_max=9000 gc_stopped0_us_max=12000 gc_stopped1_us_max=11000",
    "P08   60001 ms LIMIT radio-gap unmeasured: the RADIO lines time",
    "P08   60002 ms MEM sram power_on_run=1 samples=590 sample_ms=100 static=217668 malloc_live_max=52000 arena_max_since_power_on=64000 stack0_watermark=5400",
    "P08   60002 ms MEM psram size=8388608 samples=12000 gc_heap=7000000 gc_used_max=1900000 stack1_watermark=6000",
    "P08   60003 ms CHECK PASS replace-order detail text",
    "P08   60004 ms RESULT PASS 31/31 checks passed",
    "P08   60005 ms END run=p80badc0de",
]


def rx(text, p=False, t=1.0, m=2.0):
    return {"t": t, "m": m, "d": "rx", "s": text, "p": p}


def tx(text, t=1.0, m=2.0):
    return {"t": t, "m": m, "d": "tx", "s": text}


def ev(text, t=1.0, m=2.0):
    return {"t": t, "m": m, "d": "ev", "s": text}


class ReadLogTest(unittest.TestCase):
    def test_offset_and_half_written_last_line(self):
        records = [
            {"t": 1.0, "m": 2.0, "d": "rx", "s": "one", "p": False},
            {"t": 3.0, "m": 4.0, "d": "tx", "s": "two", "p": False},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "serial.jsonl")
            with open(path, "w", encoding="utf-8") as f:
                for record in records:
                    f.write(json.dumps(record) + "\n")
                f.write("\n")  # blank line
                f.write('{"t": 5.0, "m": 6.0, "d": "rx", "s": "thr')  # no newline
            self.assertEqual(read_log(path), records[:2])
            size = os.path.getsize(path)
            # offset at the start of the second record: one line only
            first_len = len(json.dumps(records[0]).encode("utf-8")) + 1
            self.assertEqual(read_log(path, offset=first_len), records[1:2])
            # offset at end of file: nothing, the half-written line stays ignored
            self.assertEqual(read_log(path, offset=size), [])


class LinesTest(unittest.TestCase):
    def test_prompt_and_reconnect_end_a_line(self):
        recs = [
            {"t": 1.0, "m": 1.0, "d": "rx", "s": ">>> ", "p": True},
            {"t": 2.0, "m": 2.0, "d": "rx", "s": "ZenibaOS: after the prompt", "p": False},
            {"t": 3.0, "m": 3.0, "d": "rx", "s": "\x04>", "p": True},
            {"t": 4.0, "m": 4.0, "d": "ev", "s": "close EIO"},
            {"t": 5.0, "m": 5.0, "d": "ev", "s": "open /dev/ttyACM0"},
            {"t": 6.0, "m": 6.0, "d": "rx", "s": "ZenibaOS: booted", "p": False},
        ]
        self.assertEqual([ln.text for ln in lines(recs)],
                         [">>> ", "ZenibaOS: after the prompt", "\x04>", "ZenibaOS: booted"])

    def test_joins_partials_keeping_first_t_m(self):
        records = [
            rx("hello ", p=True, t=10.0, m=20.0),
            tx("ignored", t=11.0, m=21.0),
            ev("mark x", t=11.5, m=21.5),
            rx("world", p=False, t=12.0, m=22.0),
            rx("next", t=13.0, m=23.0),
        ]
        self.assertEqual(
            lines(records),
            [Line("hello world", 10.0, 20.0), Line("next", 13.0, 23.0)],
        )

    def test_trailing_partial_is_returned(self):
        records = [
            rx("abc", p=True, t=1.0, m=2.0),
            tx("noise", t=1.5, m=2.5),
            rx("de", p=True, t=3.0, m=4.0),
        ]
        self.assertEqual(lines(records), [Line("abcde", 1.0, 2.0)])


class SinceMarkTest(unittest.TestCase):
    def test_two_marks_takes_the_last(self):
        records = [
            ev("mark boot", t=1.0, m=2.0),
            rx("a", t=1.1, m=2.1),
            ev("mark boot", t=1.2, m=2.2),
            rx("b", t=1.3, m=2.3),
            ev("other", t=1.4, m=2.4),
            rx("c", t=1.5, m=2.5),
        ]
        self.assertEqual(
            since_mark(records, "boot"),
            [records[3], records[4], records[5]],
        )

    def test_no_mark_returns_all(self):
        records = [rx("a"), ev("mark other")]
        self.assertEqual(since_mark(records, "boot"), records)

    def test_exact_label_match(self):
        records = [ev("mark boot"), ev("mark booting"), rx("a")]
        self.assertEqual(since_mark(records, "boot"), [records[1], records[2]])


class KvTest(unittest.TestCase):
    def test_example(self):
        self.assertEqual(
            kv("RADIO service polls=12000 gap_us_max=1600000 join_ms=-1 version=bw-1.29.0"),
            {
                "polls": 12000,
                "gap_us_max": 1600000,
                "join_ms": -1,
                "version": "bw-1.29.0",
            },
        )

    def test_tokens_without_equals_ignored(self):
        self.assertEqual(kv("nope 007 a=1 2=notint"), {"a": 1, "2": "notint"})


class ZenibaTest(unittest.TestCase):
    def test_strips_prefix(self):
        items = [
            "ZenibaOS: boot selection foreground='clock' worker='minutely' (ok)",
            "other noise",
            Line("ZenibaOS: hello", 1.0, 2.0),
        ]
        self.assertEqual(
            zeniba(items),
            [
                "boot selection foreground='clock' worker='minutely' (ok)",
                "hello",
            ],
        )


class FindTest(unittest.TestCase):
    def test_find_and_find_all(self):
        items = ["alpha 1", "beta 2", "alpha 3"]
        self.assertEqual(find(items, r"alpha"), "alpha 1")
        self.assertIsNone(find(items, r"gamma"))
        self.assertEqual(find_all(items, r"alpha"), ["alpha 1", "alpha 3"])


class P08Test(unittest.TestCase):
    def test_complete_passing_run(self):
        parsed = p08(P08_PASS)
        self.assertTrue(parsed["passed"])
        self.assertEqual(parsed["begin"]["run"], "p80badc0de")
        self.assertEqual(parsed["begin"]["power_on_run"], 1)
        self.assertEqual(parsed["end"], {"run": "p80badc0de"})
        self.assertEqual(parsed["radio_service"]["polls"], 12000)
        self.assertEqual(parsed["radio_dispatch"]["callback0_us_max"], 1500300)
        self.assertEqual(parsed["mem_sram"]["static"], 217668)
        self.assertEqual(parsed["mem_psram"]["size"], 8388608)
        self.assertEqual(
            parsed["limits"], ["radio-gap unmeasured: the RADIO lines time"]
        )
        self.assertEqual(parsed["checks"], [("PASS", "replace-order")])
        self.assertEqual(parsed["result"], "PASS 31/31 checks passed")

    def test_check_fail(self):
        parsed = p08(
            P08_PASS[:-3]
            + ["P08   60003 ms CHECK FAIL replace-order detail text"]
            + P08_PASS[-2:]
        )
        self.assertFalse(parsed["passed"])
        self.assertEqual(parsed["checks"], [("FAIL", "replace-order")])

    def test_mismatched_end_run(self):
        bad = [
            line.replace("END run=p80badc0de", "END run=otherdeadbeef")
            for line in P08_PASS
        ]
        parsed = p08(bad)
        self.assertFalse(parsed["passed"])
        self.assertEqual(parsed["end"], {"run": "otherdeadbeef"})

    def test_tl_lines_ignored(self):
        mixed = P08_PASS[:1] + ["P08    500 ms TL something happened"] + P08_PASS[1:]
        self.assertEqual(p08(mixed), p08(P08_PASS))


class S02Test(unittest.TestCase):
    def test_windows_and_result(self):
        items = [
            "S02 WINDOW 1 saves=10 long_saves=0 failures=0 worst_save_ms=44",
            "S02 WINDOW 2 saves=10 long_saves=0 failures=0 worst_save_ms=41",
            "S02 RESULT PASS saves=20 long_saves=0 failures=0 worst_save_ms=41 stall_max_us=3100 problems: ",
            "S02 not a record shape",
        ]
        parsed = s02(items)
        self.assertEqual(
            parsed["windows"],
            [
                {"saves": 10, "long_saves": 0, "failures": 0, "worst_save_ms": 44},
                {"saves": 10, "long_saves": 0, "failures": 0, "worst_save_ms": 41},
            ],
        )
        self.assertEqual(parsed["result"]["verdict"], "PASS")
        self.assertEqual(parsed["result"]["saves"], 20)
        self.assertEqual(parsed["stall_max_us"], 3100)

    def test_no_result(self):
        self.assertEqual(
            s02(["S02 WINDOW 1 saves=1", "S02 other shape"]),
            {"windows": [{"saves": 1}], "result": None, "stall_max_us": None},
        )


class ProcmanHomeTest(unittest.TestCase):
    def test_parses_ints(self):
        items = zeniba(
            [
                "ZenibaOS: procman: Home gen=3 queued=1 free=2 alloc=5",
                "ZenibaOS: procman: Home gen=4 queued=0 free=3 alloc=5",
                "noise",
            ]
        )
        self.assertEqual(
            procman_home(items),
            [
                {"gen": 3, "queued": 1, "free": 2, "alloc": 5},
                {"gen": 4, "queued": 0, "free": 3, "alloc": 5},
            ],
        )
        self.assertEqual(procman_home(["nothing"]), [])


class RtcStateTest(unittest.TestCase):
    def test_parses_json(self):
        text = 'ZenibaOS: RTC_STATE {"epoch": 1765372800, "valid": true, "tz": "UTC"}'
        self.assertEqual(
            rtc_state(text),
            {"epoch": 1765372800, "valid": True, "tz": "UTC"},
        )

    def test_missing_returns_none(self):
        self.assertIsNone(rtc_state("ZenibaOS: nothing here"))
        self.assertIsNone(rtc_state("RTC_STATE {broken"))


if __name__ == "__main__":
    unittest.main()