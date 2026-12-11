# SPDX-License-Identifier: Apache-2.0
"""Logs pings to the badge and its DNS queries through a long run.

The badge fetches a fixture name once a minute for an hour (H7.02) or for
about ten hours on its battery (H9.01). The host watches from outside: it
pings the badge once a minute, and the hotspot's dnsmasq logs each DNS
query the badge makes, which we read with journalctl. The JSON Lines log
survives a restart of the logger: `watch()` continues the same run when
its file already has records, never writes a query twice, and keeps the
first start time for the `max_s` budget.

`summarize()` is a pure function over the records: uptime, ping
success, DNS request rate against the expected minute count, interval
statistics, and how the run stopped.

Standard library only. The command line:

    runlog.py watch --log FILE --host 10.42.0.153 --name example.com \
        [--interval 60] [--dead-after 10] [--hours H]
    runlog.py summary --log FILE [--period 60]
"""

import argparse
import json
import math
import os
import re
import statistics
import subprocess
import sys
import time

# journalctl -o short-unix line, e.g.
# 1765372800.123456 bench-host dnsmasq[4242]: query[A] example.com from 10.42.0.153
_QUERY_LINE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s+\S+\s+dnsmasq\[\d+\]:\s+"
    r"query\[A\]\s+(\S+)\s+from\s+(\S+)\s*$")

# ping output, e.g. "time=12.3 ms" or "time<1 ms"
_RTT_EQUAL = re.compile(r"time=([\d.]+)\s*ms")
_RTT_UNDER = re.compile(r"time<([\d.]+)\s*ms")


def parse_queries(text, name, client):
    """Timestamps of A queries for exactly `name` from exactly `client`.

    `text` is the output of `journalctl -o short-unix`. The name matches
    case-insensitively; the client matches exactly. Every other line
    (AAAA, other names, other clients, replies, malformed lines) is
    ignored. The result is sorted.
    """
    times = []
    wanted = name.lower()
    for line in text.splitlines():
        match = _QUERY_LINE.match(line)
        if match is None:
            continue
        stamp, queried, source = match.groups()
        if queried.lower() == wanted and source == client:
            times.append(float(stamp))
    times.sort()
    return times


def read_queries(name, client, since, run=subprocess.run):
    """A queries for `name` from `client` logged since the epoch `since`."""
    argv = ["journalctl", "-o", "short-unix", "--no-pager",
            "--since", f"@{int(since)}", "-g", r"query\[A\]"]
    proc = run(argv, capture_output=True, text=True)
    if proc.returncode == 1 and not (proc.stderr or "").strip():
        # journalctl exits 1 without a message when -g matches nothing.
        return []
    if proc.returncode != 0:
        raise RuntimeError(f"journalctl failed: {(proc.stderr or '').strip()}")
    return parse_queries(proc.stdout, name, client)


def ping(host, run=subprocess.run):
    """One ping: the round trip in ms, or None when it failed."""
    proc = run(["ping", "-n", "-c", "1", "-W", "2", host],
               capture_output=True, text=True)
    if proc.returncode != 0:
        return None
    output = proc.stdout or ""
    match = _RTT_EQUAL.search(output)
    if match is not None:
        return float(match.group(1))
    match = _RTT_UNDER.search(output)
    if match is not None:
        return 1.0
    return None


def append(path, record):
    """Append one record as a JSON line, flushed and fsynced."""
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def load(path):
    """The records in `path`.

    A last line cut off by a crash is skipped; invalid JSON anywhere
    else raises ValueError.
    """
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return []
    records = []
    for index, line in enumerate(lines):
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except ValueError:
            if index == len(lines) - 1:
                continue  # a torn last line from a crash
            raise
    return records


def drop_torn_line(path):
    """Cuts a last line without its newline, which a crash left behind:
    the next record would otherwise be glued to it."""
    try:
        with open(path, "r+b") as handle:
            data = handle.read()
            if data and not data.endswith(b"\n"):
                handle.truncate(data.rfind(b"\n") + 1)
    except FileNotFoundError:
        pass


def watch(path, host, name, *, interval=60.0, dead_after=10, max_s=None,
          clock=time.time, sleep=time.sleep, ping_fn=ping,
          queries_fn=read_queries):
    """Ping `host` and follow its DNS queries until the run ends.

    The badge's dnsmasq logs queries from the badge's own address, so
    the client is `host`. Each round: one ping, then new queries, then
    sleep until the next multiple of `interval` after the loop started,
    so the schedule does not drift. When `path` already has records the
    same run continues: a new "start" record is appended, the first
    start time of the file is kept for `max_s`, and queries already
    written are not written again. Returns the stop reason: "dead",
    "max" or "interrupted".
    """
    drop_torn_line(path)
    records = load(path)
    starts = [rec["t"] for rec in records if rec.get("kind") == "start"]
    start_t = starts[0] if starts else clock()
    known = {rec["t"] for rec in records if rec.get("kind") == "query"}
    newest = max(known) if known else None
    since = newest if newest is not None else start_t - 5.0

    append(path, {"t": clock(), "kind": "start", "host": host,
                  "name": name, "interval": interval})

    loop_start = clock()
    round_no = 0
    fails = 0
    try:
        while True:
            rtt = ping_fn(host)
            append(path, {"t": clock(), "kind": "ping", "rtt_ms": rtt})
            fresh = []
            for stamp in sorted(queries_fn(name, host, since)):
                if stamp not in known:
                    known.add(stamp)
                    fresh.append(stamp)
                    append(path, {"t": stamp, "kind": "query"})
            if fresh:
                since = fresh[-1]
            if rtt is None and not fresh:
                fails += 1
            else:
                fails = 0
            now = clock()
            if fails >= dead_after:
                append(path, {"t": now, "kind": "stop", "why": "dead"})
                return "dead"
            if max_s is not None and now - start_t >= max_s:
                append(path, {"t": now, "kind": "stop", "why": "max"})
                return "max"
            round_no += 1
            delay = loop_start + round_no * interval - clock()
            if delay > 0:
                sleep(delay)
    except KeyboardInterrupt:
        append(path, {"t": clock(), "kind": "stop", "why": "interrupted"})
        return "interrupted"


def summarize(records, period=60.0):
    """Uptime and DNS request statistics for a run's records."""
    starts = [rec["t"] for rec in records if rec.get("kind") == "start"]
    started = starts[0] if starts else None
    pings = [rec for rec in records if rec.get("kind") == "ping"]
    rtt_ok = [rec["rtt_ms"] for rec in pings if rec.get("rtt_ms") is not None]
    queries = sorted({rec["t"] for rec in records
                      if rec.get("kind") == "query"})
    alive = ([rec["t"] for rec in pings
              if rec.get("rtt_ms") is not None] + queries)
    last_alive = max(alive) if alive else None

    hours = 0.0
    if started is not None and last_alive is not None:
        hours = round((last_alive - started) / 3600.0, 2)

    expected = 0
    if queries and last_alive is not None:
        expected = math.floor((last_alive - queries[0]) / period) + 1

    intervals = [later - earlier
                 for earlier, later in zip(queries, queries[1:])]

    def one(value):
        return None if value is None else round(value, 1)

    stops = [rec for rec in records if rec.get("kind") == "stop"]
    return {
        "started": started,
        "last_alive": last_alive,
        "hours": hours,
        "pings": len(pings),
        "pings_ok": len(rtt_ok),
        "rtt_median_ms": one(statistics.median(rtt_ok)) if rtt_ok else None,
        "requests": len(queries),
        "expected": expected,
        "interval_min_s": one(min(intervals)) if intervals else None,
        "interval_median_s": one(statistics.median(intervals))
        if intervals else None,
        "interval_max_s": one(max(intervals)) if intervals else None,
        "late": sum(1 for gap in intervals if gap > 1.5 * period),
        "missed_minutes": sum(max(0, round(gap / period) - 1)
                              for gap in intervals),
        "short": sum(1 for gap in intervals if gap < period - 1.0),
        "stopped": stops[-1].get("why") if stops else None,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="runlog.py",
        description="Log pings to the badge and its DNS queries.")
    commands = parser.add_subparsers(dest="command", required=True)

    watch_cmd = commands.add_parser("watch", help="run the logger loop")
    watch_cmd.add_argument("--log", required=True)
    watch_cmd.add_argument("--host", required=True)
    watch_cmd.add_argument("--name", required=True)
    watch_cmd.add_argument("--interval", type=float, default=60.0)
    watch_cmd.add_argument("--dead-after", type=int, default=10)
    watch_cmd.add_argument("--hours", type=float, default=None,
                           help="stop after H hours since the first start")

    summary_cmd = commands.add_parser("summary", help="print the summary")
    summary_cmd.add_argument("--log", required=True)
    summary_cmd.add_argument("--period", type=float, default=60.0)

    args = parser.parse_args(argv)
    if args.command == "watch":
        max_s = args.hours * 3600.0 if args.hours is not None else None
        why = watch(args.log, args.host, args.name,
                    interval=args.interval, dead_after=args.dead_after,
                    max_s=max_s)
        print(why)
        return 0
    if not os.path.exists(args.log):
        print(f"runlog: no such file: {args.log}", file=sys.stderr)
        return 1
    try:
        records = load(args.log)
    except (OSError, ValueError) as exc:
        print(f"runlog: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summarize(records, period=args.period),
                     indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
