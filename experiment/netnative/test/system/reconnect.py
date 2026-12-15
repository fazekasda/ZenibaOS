#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N02j: a V1 reconnect under two live transfers, from the S06 fixture log.

experiment/netconfig/test/wifi_network.py runs the real network service over
real sockets. This reads its saved log, checks the reconnect from network B
to A and prints one stable JSON trace without times, run ids or lengths:

    out=$(nix build --no-link --print-out-paths .#checks.x86_64-linux.netconfig-tests)
    python3 experiment/netnative/test/system/reconnect.py "$out/logs/wifi_network.log"
"""

import json
import re
import sys
from pathlib import Path

CASE = "reconnect"
BODY = 65536
TL = r"S06 TL \d+ "


def trace(text):
    """Return the trace, or raise ValueError naming the missing evidence."""
    lines = text.splitlines()

    def find(pattern):
        return [(i, m) for i, line in enumerate(lines) if (m := re.fullmatch(pattern, line))]

    def one(what, pattern):
        hits = find(pattern)
        if len(hits) != 1:
            raise ValueError("%s: expected one line, found %d" % (what, len(hits)))
        return hits[0]

    def need(ok, what):
        if not ok:
            raise ValueError(what)

    need(not any(line.startswith("FAIL") for line in lines), "the fixture log has a failure")
    done, _ = one("fixture success", r"wifi_network: ok")

    # The run id comes from the log; every later line must carry the same one.
    fg_req, m = one("foreground request on B", r"S06 REQUEST (\S+)-cut-fg B cut")
    run = re.escape(m[1])
    w_req, _ = one("worker request on B", r"S06 REQUEST %s-cut-w B cut" % run)
    first = r"first-bytes %s-%s gen=(\d+) bytes=([1-9]\d*)"
    fg_first, fg = one("foreground first bytes", TL + first % (run, "cut-fg"))
    w_first, worker = one("worker first bytes", TL + first % (run, "cut-w"))
    need(int(worker[2]) < BODY, "the worker had already received the whole response")
    need(fg_req < fg_first and w_req < w_first, "first bytes before their request")

    # The first reconnect after both requests must be the one that cuts them.
    applied = [(i, m) for i, m in find(TL + r"reconnect applied requests=\d+-\d+ result=\('(\w+)', (\d+), .*\)")
               if i > max(fg_req, w_req)]
    need(applied, "no reconnect was applied")
    cut, m = applied[0]
    state, interrupted = m[1], int(m[2])
    need(max(fg_first, w_first) < cut, "the reconnect came before both first bytes")
    need((state, interrupted) == ("joining", 2), "the reconnect did not interrupt two transfers")

    end = r"end %s-%s gen=(\d+) code=(\w+) detail=(\d+) bytes=(\d+)"
    fg_end, m = one("foreground end", TL + end % (run, "cut-fg"))
    need(m[1] == fg[1], "the foreground end went to the wrong generation")
    need(int(fg[2]) <= int(m[4]) < BODY, "inconsistent interrupted foreground byte count")
    code, detail = m[2], int(m[3])
    need((code, detail) == ("link", 5), "the foreground end is not link, detail 5")
    worker_ends = len(find(TL + end % (run, "cut-w")))
    need(worker_ends == 0, "the stopped worker received an end")
    stale, _ = one("no stale delivery",
                   r"ok   the stopped worker got nothing and its replacement no network event")
    on_a, _ = one("link on A", r"ok   the badge is on network A")

    req, _ = one("new request on A", r"S06 REQUEST %s-after A ok" % run)
    after_first, after = one("new transfer first bytes", TL + first % (run, "after"))
    after_end, m = one("new transfer end", TL + end % (run, "after"))
    need(m[1] == after[1], "the new transfer ended on the wrong generation")
    need(m[2] == "ok" and int(after[2]) <= int(m[3]) == int(m[4]) == BODY,
         "the new transfer did not complete")
    whole, _ = one("new transfer digest", r"ok   a new transfer after the reconnect completes on network A")
    order = [cut, fg_end, stale, on_a, req, after_first, after_end, whole, done]
    need(order == sorted(order), "the events are out of order")

    # The servers' own logs, appended by the runner, confirm the networks.
    for net, name, expect, complete in (("B", "cut-fg", "cut", 0), ("B", "cut-w", "cut", 0), ("A", "after", "ok", 1)):
        one("server %s saw %s" % (net, name),
            r"ok   server %s: %s-%s %s requests=1 other=0 complete=%d" % (net, run, name, expect, complete))

    return {
        "case": CASE,
        # Either peer may get its first byte first: list them in a fixed order.
        "events": [
            {"kind": "first_bytes", "network": "B", "peer": "foreground"},
            {"kind": "first_bytes", "network": "B", "peer": "worker"},
            {"kind": "reconnect", "state": state, "interrupted": interrupted},
            {"kind": "end", "peer": "foreground", "code": code, "detail": detail},
            {"kind": "link_up", "network": "A"},
            {"kind": "end", "peer": "after", "network": "A", "code": "ok"},
        ],
        "result": {"foreground": [code, detail], "stale_delivery": False, "after": "ok", "network": "A"},
        "counters": {"interrupted": interrupted, "foreground_ends": 1, "worker_ends": worker_ends,
                     "after_completed": 1},
    }


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: reconnect.py <wifi_network.log>")
    try:
        tr = trace(Path(sys.argv[1]).read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as e:
        sys.exit("reconnect: %s" % (e.strerror if isinstance(e, OSError) else e))
    print(json.dumps(tr, sort_keys=True))


if __name__ == "__main__":
    main()
