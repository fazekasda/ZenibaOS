# SPDX-License-Identifier: Apache-2.0
"""Tests for runlog.py. No real ping, journalctl, network or hardware."""

import contextlib
import io
import json
import os
import tempfile
import unittest

import runlog

LOG = """\
1765372800.123456 bench-host dnsmasq[4242]: query[A] example.com from 10.42.0.153
1765372801.000000 bench-host dnsmasq[4242]: query[AAAA] example.com from 10.42.0.153
1765372802.000000 bench-host dnsmasq[4242]: query[A] www.example.com from 10.42.0.153
1765372803.000000 bench-host dnsmasq[4242]: query[A] example.com from 10.42.0.15
1765372804.000000 bench-host dnsmasq[4242]: reply example.com is 93.184.216.34
garbage line without a timestamp
"""


class ParseQueriesTests(unittest.TestCase):
    def test_exact_name_and_client(self):
        self.assertEqual(runlog.parse_queries(LOG, "example.com",
                                              "10.42.0.153"),
                         [1765372800.123456])

    def test_name_is_case_insensitive(self):
        self.assertEqual(runlog.parse_queries(LOG, "EXAMPLE.COM",
                                              "10.42.0.153"),
                         [1765372800.123456])

    def test_client_is_exact(self):
        # A prefix of the real address must not match.
        text = ("1765372800.000000 bench-host dnsmasq[1]: "
                "query[A] example.com from 10.42.0.153\n")
        self.assertEqual(runlog.parse_queries(text, "example.com",
                                              "10.42.0.15"),
                         [])
        self.assertEqual(runlog.parse_queries(text, "example.com",
                                              "10.42.0.1"),
                         [])

    def test_sorted_and_deduplicated_by_sort(self):
        text = ("\n".join([
            "1765372805.000000 bench-host dnsmasq[1]: query[A] a.test from 10.0.0.1",
            "1765372802.000000 bench-host dnsmasq[1]: query[A] a.test from 10.0.0.1",
            "1765372803.500000 bench-host dnsmasq[1]: query[A] a.test from 10.0.0.1",
        ]))
        self.assertEqual(runlog.parse_queries(text, "a.test", "10.0.0.1"),
                         [1765372802.0, 1765372803.5, 1765372805.0])

    def test_empty_text(self):
        self.assertEqual(runlog.parse_queries("", "example.com", "10.0.0.1"),
                         [])


class FakeProc:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class ReadQueriesTests(unittest.TestCase):
    def test_arguments_and_exit_zero(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return FakeProc(0, LOG)

        result = runlog.read_queries("example.com", "10.42.0.153", 1000.7,
                                     run=fake_run)
        self.assertEqual(result, [1765372800.123456])
        self.assertEqual(seen["argv"], [
            "journalctl", "-o", "short-unix", "--no-pager",
            "--since", "@1000", "-g", r"query\[A\]"])
        self.assertTrue(seen["kwargs"]["capture_output"])
        self.assertTrue(seen["kwargs"]["text"])

    def test_exit_one_is_empty_not_an_error(self):
        def fake_run(argv, **kwargs):
            return FakeProc(1, "-- No entries --\n", "")

        self.assertEqual(
            runlog.read_queries("example.com", "10.42.0.153", 0,
                                run=fake_run),
            [])

    def test_exit_one_with_a_message_raises(self):
        def fake_run(argv, **kwargs):
            return FakeProc(1, "", "Failed to open the journal")

        with self.assertRaises(RuntimeError):
            runlog.read_queries("example.com", "10.42.0.153", 0,
                                run=fake_run)

    def test_other_exit_code_raises(self):
        def fake_run(argv, **kwargs):
            return FakeProc(2, "", "boom")

        with self.assertRaises(RuntimeError):
            runlog.read_queries("example.com", "10.42.0.153", 0,
                                run=fake_run)


class PingTests(unittest.TestCase):
    def test_parses_time(self):
        def fake_run(argv, **kwargs):
            return FakeProc(0, "64 bytes from 10.42.0.153: "
                               "icmp_seq=1 ttl=64 time=12.3 ms")

        self.assertEqual(runlog.ping("10.42.0.153", run=fake_run), 12.3)

    def test_time_under_one_ms_is_one(self):
        def fake_run(argv, **kwargs):
            return FakeProc(0, "64 bytes: icmp_seq=1 time<1 ms")

        self.assertEqual(runlog.ping("10.42.0.153", run=fake_run), 1.0)

    def test_nonzero_exit_is_none(self):
        def fake_run(argv, **kwargs):
            return FakeProc(1, "")

        self.assertIsNone(runlog.ping("10.42.0.153", run=fake_run))

    def test_no_time_is_none(self):
        def fake_run(argv, **kwargs):
            return FakeProc(0, "ping: connect: Network is unreachable")

        self.assertIsNone(runlog.ping("10.42.0.153", run=fake_run))

    def test_arguments(self):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["argv"] = argv
            seen["kwargs"] = kwargs
            return FakeProc(0, "time=1.0 ms")

        runlog.ping("10.42.0.153", run=fake_run)
        self.assertEqual(seen["argv"],
                         ["ping", "-n", "-c", "1", "-W", "2", "10.42.0.153"])
        self.assertTrue(seen["kwargs"]["capture_output"])


class AppendLoadTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "run.jsonl")
        self.addCleanup(self.dir.cleanup)

    def test_round_trip(self):
        runlog.append(self.path, {"t": 1.0, "kind": "ping", "rtt_ms": 2.5})
        runlog.append(self.path, {"t": 2.0, "kind": "ping", "rtt_ms": None})
        self.assertEqual(runlog.load(self.path), [
            {"t": 1.0, "kind": "ping", "rtt_ms": 2.5},
            {"t": 2.0, "kind": "ping", "rtt_ms": None}])

    def test_missing_file_is_empty(self):
        self.assertEqual(runlog.load(os.path.join(self.dir.name, "x")), [])

    def test_torn_last_line_is_skipped(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write('{"t": 1.0, "kind": "ping", "rtt_ms": 1.0}\n'
                         '{"t": 2.0, "kin')
        self.assertEqual(runlog.load(self.path),
                         [{"t": 1.0, "kind": "ping", "rtt_ms": 1.0}])

    def test_invalid_json_elsewhere_raises(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write('{"t": 1.0}\nnot json\n{"t": 2.0}\n')
        with self.assertRaises(ValueError):
            runlog.load(self.path)


class Clock:
    """A wall clock the tests move by hand."""

    def __init__(self, start=1000.0):
        self.t = start

    def __call__(self):
        return self.t


def make_queries_fn(clock, batches, step=0.0, calls=None):
    """queries_fn returning the batches in order, repeating the last one."""
    state = {"round": 0}

    def fake_queries(name, client, since):
        if calls is not None:
            calls.append((name, client, since))
        batch = batches[min(state["round"], len(batches) - 1)]
        state["round"] += 1
        if step:
            clock.t += step
        return list(batch)

    return fake_queries


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "run.jsonl")
        self.addCleanup(self.dir.cleanup)

    def run_watch(self, clock, ping_results, batches, sleeps,
                  queries_step=0.0, **kwargs):
        pings = iter(ping_results)

        def fake_ping(host):
            return next(pings)

        def fake_sleep(delay):
            sleeps.append(delay)
            clock.t += delay

        return runlog.watch(
            self.path, "10.42.0.153", "example.com",
            clock=clock, sleep=fake_sleep, ping_fn=fake_ping,
            queries_fn=make_queries_fn(clock, batches, queries_step),
            **kwargs)

    def read(self):
        with open(self.path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def test_a_torn_line_does_not_spoil_the_restart(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write('{"t": 900.0, "kind": "start"}\n{"t": 960.0, "kin')
        why = self.run_watch(Clock(1000.0), [None], [[]], [], dead_after=1)
        self.assertEqual(why, "dead")
        records = runlog.load(self.path)
        self.assertEqual(records[0], {"t": 900.0, "kind": "start"})
        self.assertEqual([r["kind"] for r in records], ["start", "start", "ping", "stop"])

    def test_schedule_does_not_drift(self):
        # Each round costs 10 s of work; sleeps must stay 50 s, not shrink.
        clock = Clock(1000.0)
        sleeps = []
        why = self.run_watch(clock, [None, None, None], [[]], sleeps,
                             queries_step=10.0, dead_after=3, interval=60.0)
        self.assertEqual(why, "dead")
        self.assertEqual(sleeps, [50.0, 50.0])

    def test_dead_only_after_dead_after_rounds(self):
        clock = Clock(1000.0)
        sleeps = []
        why = self.run_watch(clock, [None, None, None], [[]], sleeps,
                             dead_after=3, interval=60.0)
        self.assertEqual(why, "dead")
        records = self.read()
        self.assertEqual(sum(1 for r in records if r["kind"] == "ping"), 3)
        self.assertEqual(records[-1], {"t": clock.t, "kind": "stop",
                                       "why": "dead"})

    def test_a_query_resets_the_dead_count(self):
        clock = Clock(1000.0)
        sleeps = []
        batches = [[], [1005.0], [], [], []]
        why = self.run_watch(clock, [None, None, None, None, None],
                             batches, sleeps, dead_after=3, interval=60.0)
        self.assertEqual(why, "dead")
        queries = [r for r in self.read() if r["kind"] == "query"]
        self.assertEqual([r["t"] for r in queries], [1005.0])
        # Rounds: fail, query, fail, fail, fail -> dead on round 5.
        self.assertEqual(len(sleeps), 4)

    def test_max_stops_after_max_s(self):
        clock = Clock(1000.0)
        sleeps = []
        why = self.run_watch(clock, [1.5, 1.5, 1.5, 1.5], [[]], sleeps,
                             dead_after=10, max_s=170.0, interval=60.0)
        self.assertEqual(why, "max")
        # Rounds at 1000, 1060, 1120, 1180: 1180 - 1000 >= 170.
        self.assertEqual(sleeps, [60.0, 60.0, 60.0])

    def test_keyboard_interrupt_writes_stop(self):
        clock = Clock(1000.0)

        def fake_sleep(delay):
            raise KeyboardInterrupt

        why = runlog.watch(
            self.path, "10.42.0.153", "example.com",
            clock=clock, sleep=fake_sleep,
            ping_fn=lambda host: 1.0,
            queries_fn=make_queries_fn(clock, [[]]))
        self.assertEqual(why, "interrupted")
        self.assertEqual(self.read()[-1],
                         {"t": clock.t, "kind": "stop", "why": "interrupted"})

    def test_restart_continues_without_duplicates(self):
        runlog.append(self.path, {"t": 900.0, "kind": "start",
                                  "host": "10.42.0.153",
                                  "name": "example.com", "interval": 60.0})
        runlog.append(self.path, {"t": 950.0, "kind": "query"})
        clock = Clock(1000.0)
        sleeps = []
        calls = []
        queries_fn = make_queries_fn(clock, [[950.0, 970.0]], calls=calls)

        def fake_sleep(delay):
            sleeps.append(delay)
            clock.t += delay

        why = runlog.watch(self.path, "10.42.0.153", "example.com",
                           clock=clock, sleep=fake_sleep,
                           ping_fn=lambda host: 1.0,
                           queries_fn=queries_fn,
                           max_s=50.0, dead_after=10)
        # max_s is measured from the first start (900), not from 1000.
        self.assertEqual(why, "max")
        # The queries are read since the newest one already written.
        self.assertEqual(calls, [("example.com", "10.42.0.153", 950.0)])
        records = self.read()
        starts = [r for r in records if r["kind"] == "start"]
        self.assertEqual(len(starts), 2)  # a new start record on resume
        query_times = [r["t"] for r in records if r["kind"] == "query"]
        self.assertEqual(query_times, [950.0, 970.0])  # 950 not rewritten

    def test_fresh_run_reads_since_start_minus_five(self):
        clock = Clock(1000.0)
        calls = []
        queries_fn = make_queries_fn(clock, [[]], calls=calls)

        def fake_sleep(delay):
            clock.t += delay

        runlog.watch(self.path, "10.42.0.153", "example.com",
                     clock=clock, sleep=fake_sleep,
                     ping_fn=lambda host: None,
                     queries_fn=queries_fn, dead_after=1, interval=60.0)
        self.assertEqual(calls[0], ("example.com", "10.42.0.153", 995.0))


class SummarizeTests(unittest.TestCase):
    def test_regular_minutes(self):
        records = [
            {"t": 0.0, "kind": "start", "host": "h", "name": "n",
             "interval": 60.0},
            {"t": 10.0, "kind": "ping", "rtt_ms": 5.0},
            {"t": 70.0, "kind": "ping", "rtt_ms": 7.0},
            {"t": 0.0, "kind": "query"},
            {"t": 60.0, "kind": "query"},
            {"t": 120.0, "kind": "query"},
            {"t": 125.0, "kind": "stop", "why": "max"},
        ]
        out = runlog.summarize(records)
        self.assertEqual(out["started"], 0.0)
        self.assertEqual(out["last_alive"], 120.0)
        self.assertEqual(out["hours"], 0.03)
        self.assertEqual(out["pings"], 2)
        self.assertEqual(out["pings_ok"], 2)
        self.assertEqual(out["rtt_median_ms"], 6.0)
        self.assertEqual(out["requests"], 3)
        self.assertEqual(out["expected"], 3)
        self.assertEqual(out["interval_min_s"], 60.0)
        self.assertEqual(out["interval_median_s"], 60.0)
        self.assertEqual(out["interval_max_s"], 60.0)
        self.assertEqual(out["late"], 0)
        self.assertEqual(out["missed_minutes"], 0)
        self.assertEqual(out["short"], 0)
        self.assertEqual(out["stopped"], "max")

    def test_one_late_request_and_one_missed_minute(self):
        records = [
            {"t": 0.0, "kind": "start"},
            {"t": 0.0, "kind": "query"},
            {"t": 60.0, "kind": "query"},
            {"t": 180.0, "kind": "query"},  # 120 s gap: one minute missed
        ]
        out = runlog.summarize(records)
        self.assertEqual(out["requests"], 3)
        self.assertEqual(out["expected"], 4)  # floor(180/60)+1
        self.assertEqual(out["late"], 1)
        self.assertEqual(out["missed_minutes"], 1)
        self.assertEqual(out["interval_max_s"], 120.0)
        self.assertEqual(out["short"], 0)

    def test_short_interval(self):
        records = [
            {"t": 0.0, "kind": "query"},
            {"t": 50.0, "kind": "query"},  # 10 s under period - 1
        ]
        out = runlog.summarize(records, period=60.0)
        self.assertEqual(out["short"], 1)
        self.assertEqual(out["late"], 0)
        self.assertEqual(out["missed_minutes"], 0)

    def test_no_queries_at_all(self):
        records = [
            {"t": 0.0, "kind": "start"},
            {"t": 5.0, "kind": "ping", "rtt_ms": None},
        ]
        out = runlog.summarize(records)
        self.assertEqual(out["requests"], 0)
        self.assertEqual(out["expected"], 0)
        self.assertIsNone(out["interval_min_s"])
        self.assertIsNone(out["interval_median_s"])
        self.assertIsNone(out["interval_max_s"])
        self.assertIsNone(out["last_alive"])
        self.assertEqual(out["hours"], 0.0)
        self.assertEqual(out["pings"], 1)
        self.assertEqual(out["pings_ok"], 0)
        self.assertIsNone(out["rtt_median_ms"])
        self.assertIsNone(out["stopped"])

    def test_duplicates_are_removed(self):
        records = [
            {"t": 0.0, "kind": "query"},
            {"t": 0.0, "kind": "query"},
            {"t": 60.0, "kind": "query"},
            {"t": 60.0, "kind": "query"},
        ]
        out = runlog.summarize(records)
        self.assertEqual(out["requests"], 2)
        self.assertEqual(out["interval_median_s"], 60.0)
        self.assertEqual(out["missed_minutes"], 0)


class MainTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "run.jsonl")
        self.addCleanup(self.dir.cleanup)

    def test_summary_prints_json(self):
        records = [
            {"t": 0.0, "kind": "start", "host": "h", "name": "n",
             "interval": 60.0},
            {"t": 0.0, "kind": "query"},
            {"t": 60.0, "kind": "query"},
        ]
        with open(self.path, "w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runlog.main(["summary", "--log", self.path])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["requests"], 2)
        self.assertEqual(data["expected"], 2)
        # Sorted keys and indentation.
        self.assertTrue(out.getvalue().startswith('{\n  "expected"'))

    def test_missing_file_returns_one(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = runlog.main(["summary", "--log",
                                os.path.join(self.dir.name, "nope.jsonl")])
        self.assertEqual(code, 1)
        self.assertIn("runlog:", err.getvalue())

    def test_invalid_json_returns_one(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write('oops\n{"t": 1.0}\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = runlog.main(["summary", "--log", self.path])
        self.assertEqual(code, 1)
        self.assertIn("runlog:", err.getvalue())


if __name__ == "__main__":
    unittest.main()
