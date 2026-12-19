#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""N46: V1 traces for the time-beside-transfer and two-transfer scenarios.

Drives the real V1 network service (experiment/network-service/zeniba_net.py)
through the existing V1 network-service test harnesses:
  test_network_time.QueryTests (scripted TimePort with SNTP) and
  test_service (scripted StatusPort/Transfer).

Run inside the locked development shell:
    python3 -I experiment/netnative/test/parity/v1_time_two.py <case>
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / "experiment" / "network-service"))
sys.path.insert(0, str(ROOT / "experiment" / "network-service" / "test"))
sys.path.insert(0, str(ROOT / "tools" / "paced-fixture"))

import test_service as ts  # noqa: E402
import test_network_time as tnt  # noqa: E402
import zeniba_net as zn  # noqa: E402
import fixture as paced  # noqa: E402


def fixture_body(size):
    return b"".join(paced.body_blocks(size, paced.DEFAULT_SEED))


def digest31(data):
    d = 0
    for b in data:
        d = (d * 31 + b) & 0xFFFFFFFF
    return "%08x" % d


def read_available(sv, t, buf, out):
    while True:
        n = sv.as_worker(t.readinto, buf)
        if not n:
            return
        out += buf[:n]


def time_beside_transfer():
    data = fixture_body(65536)
    # The first 1000 bytes arrive, then several would-block polls keep the
    # transfer in flight while the time query runs and ends.
    script = [ts.HEAD_OK % len(data) + data[:1000]] + [None] * 10 + [data[1000:], b""]
    t = tnt.QueryTests()
    port, sv, svc = t.make(script)
    port.now = 1000
    url = "https://tls.test:8443/paced/time-beside"
    tr = sv.as_worker(svc.open, url, buffer=1024, deadline_ms=60000, idle_ms=15000)
    got = bytearray()
    buf = bytearray(1024)
    events = []
    q = None
    q_started = None
    time_done = False
    transfer_done = False
    qres = None
    time_utc = None
    time_rtt = None
    udp_answers = 0
    for _ in range(400):
        svc.poll()
        port.now += 10
        events_sv = sv.take()
        for kind, arg in events_sv:
            if kind == zn.EV_READABLE:
                read_available(sv, tr, buf, got)
            elif kind == zn.EV_END:
                read_available(sv, tr, buf, got)
        if tr.result() is not None:
            read_available(sv, tr, buf, got)
        if q is None and len(got) > 0:
            q = svc.query_time("ntp.test")
            q_started = port.now
            svc.poll()  # sends the SNTP request
            events.append({"kind": "query_started", "pending": q.result() is None,
                           "transfer_active": tr.result() is None})
        if q is not None and not time_done and len(port.udp) > 0 and port.udp[-1].sent:
            if port.now - q_started >= 40:
                port.udp[-1].inbox.append((tnt.reply(port.udp[-1].sent[0][40:48]), True))
                udp_answers += 1
                svc.poll()
                if q.result() is not None:
                    qres = q.result()
                    time_utc = q.utc()
                    time_rtt = q.rtt_ms
                    events.append({"kind": "time_finished", "status": qres[0], "detail": qres[1]})
                    time_done = True
        if tr.result() is not None and not transfer_done:
            transfer_done = True
            events.append({"kind": "transfer_finished", "status": tr.result()[0],
                           "bytes": len(got)})
        if time_done and transfer_done:
            break
    assert time_done and transfer_done, (time_done, transfer_done, len(got), qres)
    assert bytes(got) == data, len(got)
    conn = port.conns[0]
    accepted = len(port.conns)
    gets = sum(1 for c in port.conns if b"GET " in c.sent)
    udp = port.udp[0]
    # The worker closes its transfer after EV_END in the real app; do the
    # same V1 close + poll so cleanup observes the released handle.
    sv.as_worker(tr.close)
    for _ in range(3):
        svc.poll()
        port.now += 10
    cleanup = {
        "open_handles": svc.active(),
        "open_sockets": svc.stats["sockets_open"],
        "active_transfers": svc.active(),
        "dns_pending": svc.stats["dns_open"],
    }
    return {
        "case": "time_beside_transfer",
        "events": events,
        "result": {
            "transfer_status": tr.result()[0],
            "transfer_bytes": len(got),
            "transfer_digest": digest31(bytes(got)),
            "time_status": qres[0],
            "time_detail": qres[1],
            "utc": time_utc,
            "rtt_ms": time_rtt,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": cleanup,
        "counters": {
            "peer_accepted": accepted,
            "peer_gets": gets,
            "ntp_queries": len(udp.sent),
            "ntp_answers": udp_answers,
        },
    }


def two_transfer():
    data = fixture_body(4096)
    script = [ts.HEAD_OK % len(data) + data, b""]
    port, sv, svc = ts.make(script)
    url_a = "https://tls.test:8443/paced/two-a"
    url_b = "https://tls.test:8443/paced/two-b"
    ta = sv.as_worker(svc.open, url_a, buffer=1024, deadline_ms=60000, idle_ms=15000)
    tb = sv.as_worker(svc.open, url_b, buffer=1024, deadline_ms=60000, idle_ms=15000)
    ts_list = [ta, tb]
    opened = sum(1 for t in ts_list if t is not None)
    bufs = [bytearray(1024), bytearray(1024)]
    got = [bytearray(), bytearray()]
    ended = [False, False]
    ends = 0
    for _ in range(400):
        svc.poll()
        port.now += 10
        evs = sv.take()
        for kind, arg in evs:
            if kind in (zn.EV_READABLE, zn.EV_END):
                for i, t in enumerate(ts_list):
                    if t is not None and t.id == (zn.end_id(arg) if kind == zn.EV_END else arg):
                        read_available(sv, t, bufs[i], got[i])
        for i, t in enumerate(ts_list):
            if not ended[i] and t is not None and t.result() is not None:
                read_available(sv, t, bufs[i], got[i])
                ended[i] = True
                ends += 1
        if all(ended):
            break
    assert all(ended), ended
    results = [t.result() for t in ts_list]
    sizes = [len(got[0]), len(got[1])]
    digests = [digest31(bytes(got[0])), digest31(bytes(got[1]))]
    conns = port.conns
    gets = [c.sent.count(b"GET ") for c in conns]
    reqlen = [len(c.sent) for c in conns]
    for t in ts_list:
        if t is not None:
            sv.as_worker(t.close)
    for _ in range(3):
        svc.poll()
        port.now += 10
    cleanup = {
        "open_handles": svc.active(),
        "open_sockets": svc.stats["sockets_open"],
        "active_transfers": svc.active(),
        "dns_pending": svc.stats["dns_open"],
    }
    events = [{"kind": "open", "count": opened}, {"kind": "end", "count": ends}]
    return {
        "case": "two_transfer",
        "events": events,
        "result": {
            "both_ok": all(r == (zn.OK, len(data)) for r in results),
            "digests": digests,
            "sizes": sizes,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": cleanup,
        "counters": {
            "peer_accepted": len(conns),
            "peer_gets": sum(gets),
            "p0_gets": gets[0] if len(gets) > 0 else 0,
            "p1_gets": gets[1] if len(gets) > 1 else 0,
            "p0_reqlen": reqlen[0] if len(reqlen) > 0 else 0,
            "p1_reqlen": reqlen[1] if len(reqlen) > 1 else 0,
        },
    }


if __name__ == "__main__":
    case = sys.argv[1]
    tr = {"time_beside_transfer": time_beside_transfer, "two_transfer": two_transfer}[case]()
    print(json.dumps(tr, sort_keys=True))
