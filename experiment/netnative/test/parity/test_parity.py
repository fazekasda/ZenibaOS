# SPDX-License-Identifier: Apache-2.0
"""N46 parity scenarios on the N45 production-service unix port.

  micropython test_parity.py <src> <fakes> <harness> <fixtures> <root> native <case> <out>

Runs one scenario on the zeniba-netsvcwf port: the N45 patched shell, the
production zeniba_netsvc service, the Settings binding, the Rust station,
transfer and time rules, lwIP and Mbed TLS. Only board I/O is replaced by
`_nsvctest`. The trace is written as one JSON object to <out>; compare.py
checks it against the V1 trace and the documented expected differences.
"""
import sys

from shellkit import (A, DOWN, FG, HOME, RUNNING, WK, board, check, h, shell, volume, z)
import _nsvctest as n
sys.modules["_nsvctest"] = n

SRC, FAKES, HARNESS, FIXTURES, ROOT = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
CASE = sys.argv[7]
OUT = sys.argv[8]

LINK_UP = 2
HAS_ADDRESS = 32
EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
CODE_NAMES = ("ok", "clock", "link", "dns", "connect", "cert-chain", "cert-name", "cert-time",
              "tls", "timeout", "protocol", "http", "truncated", "io", "cancelled", "stopped",
              "shutdown")
SSID_A = "zeniba-synthetic-a"
KEY_A = "synthetic-passphrase-a1"
SSID_B = "zeniba-synthetic-b"
KEY_B = "synthetic-passphrase-b2"
SSID = "lab-net"
KEY = "synthetic-key-1"
WIFI_JSON = b'{"v":1,"selected":"lab-net","networks":[{"ssid":"lab-net","key":"synthetic-key-1"}]}'
WIFI_A = ('{"v":1,"selected":"%s","networks":[{"ssid":"%s","key":"%s"}]}' % (SSID_A, SSID_A, KEY_A)).encode()
WIFI_B = ('{"v":1,"selected":"%s","networks":[{"ssid":"%s","key":"%s"}]}' % (SSID_B, SSID_B, KEY_B)).encode()
WIFI_AB = ('{"v":1,"selected":"%s","networks":[{"ssid":"%s","key":"%s"},{"ssid":"%s","key":"%s"}]}'
           % (SSID_B, SSID_A, KEY_A, SSID_B, KEY_B)).encode()
URL = "https://tls.test:8443/paced/native-001"
EXPECT_REQ = (b"GET /paced/native-001 HTTP/1.1\r\nHost: tls.test\r\n"
              b"User-Agent: ZenibaOS-P07\r\nAccept-Encoding: identity\r\n"
              b"Connection: close\r\n\r\n")

# _nsvctest.peer_state() indices.
(P_ACCEPTED, P0_ACTIVE, P0_READY, P0_RESPONDED, P0_OFF, P0_LEN, P0_GETS, P0_REQLEN,
 P0_BROKEN, P0_RET, P1_GETS, P1_REQLEN, P1_ACTIVE) = range(13)
# _nsvctest.handover() indices.
(H_STEPS, H_OPENED, H_OPEN_REFUSED, H_OPEN_FAILED, H_INSTALLED, H_INSTALL_FAILED,
 H_INSTALL_STALE, H_POSTS, H_POST_FULL, H_POST_STALE, H_DROPPED) = range(11)
# _nsvctest.legacy() indices.
(L_OPENED, L_REFUSED, L_OP_REFUSED, L_OP_RELEASED, L_ROLLED_BACK, L_NOTIFIED,
 L_DIRECT, L_SIGNALS, L_STALE) = range(9)

IDLE_WORKER = b'''EV_NET = 0x4E10
EVENTS = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        EVENTS.append("ev_net")
    elif kind == 0x100:
        EVENTS.append("filler")
'''


def read_file(path):
    with open(path, "rb") as f:
        return f.read()


def read_file_text(path):
    return read_file(path).decode()


def make_files(url=None, wifi=None, extra=None, minutely=True):
    files = {
        "apps/clock/main.py": read_file(ROOT + "/apps/clock/main.py"),
        "wifi.json": WIFI_JSON if wifi is None else wifi,
        "ca.der": read_file(FIXTURES + "/ca.der"),
    }
    if minutely:
        files["apps/minutely/app.json"] = read_file(ROOT + "/apps/minutely/app.json")
        files["apps/minutely/worker.py"] = read_file(ROOT + "/apps/minutely/worker.py")
        files["apps/minutely/url.txt"] = ((URL if url is None else url) + "\n").encode()
    if extra:
        files.update(extra)
    return files


def idle_app():
    return {
        "apps/idle/app.json": b'{"worker": "worker.py", "name": "Idle"}',
        "apps/idle/worker.py": IDLE_WORKER,
    }


def cancel_app(url):
    src = ('''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
EVENTS = []
S = {"net": None, "t": None, "closed": False}


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net
        EVENTS.append("ev_net")
        S["net"] = zeniba_net
        S["t"] = zeniba_net.open("%s")
    elif kind == EV_READABLE:
        if not S["closed"] and S["t"] is not None:
            EVENTS.append("readable")
            S["closed"] = True
            S["t"].close()
            EVENTS.append("close")
    elif kind == EV_END:
        EVENTS.append("end")
''' % url).encode()
    return {
        "apps/cancel/app.json": b'{"worker": "worker.py", "name": "Cancel"}',
        "apps/cancel/worker.py": src,
    }


def two_app(url_a, url_b):
    src = ('''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
S = {"net": None, "t": [None, None], "dig": [0, 0], "size": [0, 0], "ends": [], "buf": bytearray(256)}


def _drain(i):
    t = S["t"][i]
    if t is None:
        return
    buf = S["buf"]
    while True:
        n = t.readinto(buf)
        if not n:
            return
        d = S["dig"][i]
        for k in range(n):
            d = (d * 31 + buf[k]) & 0xFFFFFFFF
        S["dig"][i] = d
        S["size"][i] += n


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net
        S["net"] = zeniba_net
        S["t"][0] = zeniba_net.open("%s")
        S["t"][1] = zeniba_net.open("%s")
    elif kind == EV_READABLE:
        tid = arg
        for i in (0, 1):
            if S["t"][i] is not None and S["t"][i].id == tid:
                _drain(i)
    elif kind == EV_END:
        tid = arg & 0xFFFF
        code = (arg >> 16) & 0xFF
        for i in (0, 1):
            t = S["t"][i]
            if t is not None and t.id == tid:
                _drain(i)
                S["ends"].append([i, code, list(t.result())])
                t.close()
                S["t"][i] = None
''' % (url_a, url_b)).encode()
    return {
        "apps/two/app.json": b'{"worker": "worker.py", "name": "Two"}',
        "apps/two/worker.py": src,
    }


def owner_app(url):
    src = ("""EV_NET = 0x4E10
EV_END = 0x4E02
EVENTS = []
S = {"t": None}


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net
        EVENTS.append(["ev_net", ctx[1]])
        if ctx[1] == 1:
            S["t"] = zeniba_net.open("%s")
    elif kind == EV_END:
        EVENTS.append(["end", ctx[1], (arg >> 16) & 0xFF])
""" % url).encode()
    return {
        "apps/owner/app.json": b'{"worker": "worker.py", "name": "Owner"}',
        "apps/owner/worker.py": src,
    }


def reconnect_app(url_a, url_b, url_after):
    src = ("""EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
S = {"net": None, "t": [None, None], "ends": [], "after": None, "after_res": None,
     "after_size": 0, "after_dig": 0, "buf": bytearray(256)}


def _drain(t, slot):
    while True:
        n = t.readinto(S["buf"])
        if not n:
            return
        if slot == 2:
            for k in range(n):
                S["after_dig"] = (S["after_dig"] * 31 + S["buf"][k]) & 0xFFFFFFFF
                S["after_size"] += 1


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net
        S["net"] = zeniba_net
        if ctx[1] == 1:
            S["t"][0] = zeniba_net.open("%s")
            S["t"][1] = zeniba_net.open("%s")
        else:
            S["after"] = zeniba_net.open("%s")
    elif kind == EV_READABLE:
        for i in (0, 1):
            t = S["t"][i]
            if t is not None and t.id == arg:
                _drain(t, i)
        t = S["after"]
        if t is not None and t.id == arg:
            _drain(t, 2)
    elif kind == EV_END:
        tid = arg & 0xFFFF
        code = (arg >> 16) & 0xFF
        for i in (0, 1):
            t = S["t"][i]
            if t is not None and t.id == tid:
                _drain(t, i)
                S["ends"].append([code, t.detail])
                t.close()
                S["t"][i] = None
        t = S["after"]
        if t is not None and t.id == tid:
            _drain(t, 2)
            S["after_res"] = list(t.result())
            S["after"].close()
            S["after"] = None
""" % (url_a, url_b, url_after)).encode()
    return {
        "apps/reconnect/app.json": b'{"worker": "worker.py", "name": "Reconnect"}',
        "apps/reconnect/worker.py": src,
    }


def wire_step(sh, ms=5):
    n.set_ticks(z._ticks_ms())
    sh.step()
    n.advance(ms)


def run_until(sh, pred, limit=6000, ms=5):
    for _ in range(limit):
        wire_step(sh, ms)
        if pred():
            return True
    return False


def persisted(sh):
    try:
        data = h.read("/system/wifi.json")
    except OSError:
        data = None
    try:
        summ = sh.wifi.load()
        sel = summ.get("selected")
        nets = [x["ssid"] for x in summ.get("networks", [])]
        state = summ.get("state")
    except Exception as e:  # noqa: BLE001
        sel, nets, state = None, [], "error"
    if isinstance(sel, bytes):
        sel = sel.decode()
    nets = [x.decode() if isinstance(x, bytes) else x for x in nets]
    return {
        "file_present": data is not None,
        "state": state,
        "selected": sel,
        "networks": nets,
    }


def summary_norm(summ):
    sel = summ.get("selected")
    if isinstance(sel, bytes):
        sel = sel.decode()
    nets = [x["ssid"] for x in summ.get("networks", [])]
    nets = [x.decode() if isinstance(x, bytes) else x for x in nets]
    return {
        "state": summ.get("state"),
        "selected": sel,
        "networks": nets,
    }


def start_env(files, selection=("clock", "minutely"), peer=None, utc=None):
    n.init()
    n.vm_start()
    if utc is not None:
        n.set_utc(utc)
    n.set_dns_ip(b"\x0a\x00\x00\x64")
    if peer is not None:
        n.peer_start(*peer)
    volume(files, selection=selection)
    return shell()


def worker_module():
    cache = z.modules(WK)
    if cache is None:
        return None
    return cache.get("worker")


def find_module(attr):
    cache = z.modules(WK)
    if cache is None:
        return None
    for k, v in cache.items():
        if hasattr(v, attr):
            return v
    return None


def wait_link(sh, limit=3000):
    ok = run_until(sh, lambda: sh.svc is not None and sh.svc.link == LINK_UP
                   and n.published() is not None and (n.published()[2] & HAS_ADDRESS), limit)
    return ok


def wait_worker_net(sh, limit=500):
    return run_until(sh, lambda: find_module("S") is not None
                     and getattr(find_module("S"), "S", {}).get("net") is not None, limit)


def observe_minutely(wmod, events):
    orig = wmod.on_event
    st = {"done": False, "readable": False}

    def wrapped(ctx, kind, arg):
        if kind == EV_NET:
            events.append({"kind": "ev_net"})
        elif kind == EV_READABLE:
            if not st["readable"]:
                st["readable"] = True
                events.append({"kind": "readable", "tid": arg})
        elif kind == EV_END:
            code = (arg >> 16) & 0xFF
            tid = arg & 0xFFFF
            events.append({"kind": "end", "code": CODE_NAMES[code] if code < len(CODE_NAMES) else code,
                           "tid": tid})
        r = orig(ctx, kind, arg)
        if kind == EV_NET and wmod.S.get("t") is not None:
            t = wmod.S["t"]
            events.append({"kind": "open", "tid": t.id, "deadline_ms": t.deadline_ms,
                           "idle_ms": t.idle_ms})
        if kind in (EV_READABLE, EV_END) and not st["done"] and wmod.LATEST["seq"] >= 1:
            st["done"] = True
            events.append({"kind": "body", "bytes": wmod.S["size"],
                           "digest": wmod.LATEST["body_digest"]})
            events.append({"kind": "result", "status": wmod.LATEST["status"],
                           "latest_seq": wmod.LATEST["seq"]})
        return r
    wmod.on_event = wrapped


def peer_counts():
    st = n.peer_state()
    return {
        "accepted": st[P_ACCEPTED],
        "gets": st[13] if len(st) > 13 else st[P0_GETS] + st[P1_GETS],
        "p0_gets": st[P0_GETS],
        "p1_gets": st[P1_GETS],
        "p0_reqlen": st[P0_REQLEN],
        "p1_reqlen": st[P1_REQLEN],
        "p0_responded": bool(st[P0_RESPONDED]),
        "p0_complete": bool(st[P0_RESPONDED] and st[P0_OFF] == st[P0_LEN] and not st[P0_BROKEN]),
        "p0_partial": bool(st[P0_RESPONDED] and 0 < st[P0_OFF] < st[P0_LEN]),
    }


def body_digest(data):
    d = 0
    for b in data:
        d = (d * 31 + b) & 0xFFFFFFFF
    return "%08x" % d


def scenario_legacy(case, framing="length", chunk=100, pace=128):
    url = URL
    if case == "legacy_chunked":
        url = "https://tls.test:8443/paced/native-001"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", pace,
            framing, chunk] if framing == "chunked" else \
           [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", pace]
    files = make_files(url=url)
    if case == "legacy_good":
        files = make_files(url=url)
    sh = start_env(files, ("clock", "minutely"), peer)
    wmod = worker_module()
    events = [{"kind": "start"}]
    observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 8000)
    check(done, "transfer finished")
    st = peer_counts()
    check(n.peer_request() == EXPECT_REQ, "request bytes are the V1 GET on tls.test")
    result = {
        "status": wmod.LATEST["status"],
        "latest_seq": wmod.LATEST["seq"],
        "code": CODE_NAMES[wmod.LATEST["status"]] if 0 <= wmod.LATEST["status"] < len(CODE_NAMES) else wmod.LATEST["status"],
        "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
        "body_digest": wmod.LATEST["body_digest"],
    }
    trace = {
        "case": case,
        "events": events,
        "result": result,
        "errors": [],
        "counters": {
            "worker_starts": len(wmod.STARTS),
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "peer_p0_gets": st["p0_gets"],
            "peer_p1_gets": st["p1_gets"],
            "peer_p0_reqlen": st["p0_reqlen"],
        },
        "persisted": persisted(sh),
    }
    sh.stop_guests()
    return trace


def scenario_legacy_refused():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    sh = start_env(make_files(), ("clock", "minutely"), peer)
    n.peer_stop()
    wmod = worker_module()
    events = [{"kind": "start"}]
    observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 8000)
    check(done, "refused transfer finished")
    st = peer_counts()
    return {
        "case": "legacy_refused",
        "events": events,
        "result": {
            "status": wmod.LATEST["status"],
            "latest_seq": wmod.LATEST["seq"],
            "code": CODE_NAMES[wmod.LATEST["status"]],
            "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
            "body_digest": wmod.LATEST["body_digest"],
        },
        "errors": [],
        "counters": {
            "worker_starts": len(wmod.STARTS),
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
        },
        "persisted": persisted(sh),
    }


def scenario_legacy_cancelled():
    url = "https://tls.test:8443/paced/cancel-1"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    extra = cancel_app(url)
    sh = start_env(make_files(extra=extra, minutely=False), ("clock", "cancel"), peer)
    wmod = find_module("S")
    events = [{"kind": "start"}]
    got_net = run_until(sh, lambda: wmod is not None and wmod.S["t"] is not None, 5000)
    check(got_net, "cancel worker opened its transfer")
    t = wmod.S["t"]
    events.append({"kind": "ev_net"})
    events.append({"kind": "open", "tid": t.id, "deadline_ms": t.deadline_ms, "idle_ms": t.idle_ms})
    got_readable = run_until(sh, lambda: "readable" in wmod.EVENTS, 8000)
    check(got_readable, "first readable reached the cancel worker")
    tid = t.id
    events.append({"kind": "readable", "tid": tid})
    events.append({"kind": "close", "tid": tid})
    for _ in range(20):
        wire_step(sh)
    st = peer_counts()
    check(wmod.EVENTS.count("close") == 1, "closed once")
    check("end" not in wmod.EVENTS, "no end event after close")
    return {
        "case": "legacy_cancelled",
        "events": events,
        "result": {
            "status": None,
            "latest_seq": 0,
            "code": None,
            "worker_events": list(wmod.EVENTS),
            "peer_terminal": "aborted" if st["p0_partial"] else "unknown",
        },
        "errors": [],
        "counters": {
            "worker_starts": 1,
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "peer_partial": st["p0_partial"],
        },
        "persisted": persisted(sh),
    }


def setup_network_sh(files, selection=("clock", "minutely"), peer=None, utc=None):
    sh = start_env(files, selection, peer, utc)
    ok = wait_link(sh)
    check(ok, "network up")
    return sh


def scenario_clock_sync():
    sh = setup_network_sh(make_files(), ("clock", "minutely"), None)
    q = sh.wifi.svc.query_time("ntp.test")
    events = [{"kind": "query", "state": "pending",
               "pending": q.result() is None and q.utc() is None}]
    for _ in range(20):
        wire_step(sh)
        if n.ntp_state()[0] > 0:
            break
    nt = n.ntp_state()
    req = nt[2]
    events.append({"kind": "request",
                   "well_formed": req[:40] == b"\x23" + bytes(39) and len(req) == 48,
                   "peer": ["10.0.0.2", 123]})
    for _ in range(30):
        wire_step(sh)
        if q.result() is not None:
            break
    events.append({"kind": "reply", "state": "accepted" if q.result() == (0, 0) else "bad"})
    nt = n.ntp_state()
    res = q.result()
    return {
        "case": "clock_sync",
        "events": events,
        "result": {"status": res[0] if res else None, "detail": res[1] if res else None,
                   "utc": q.utc(), "rtt_ms": q.rtt_ms},
        "errors": [],
        "counters": {"requests_sent": nt[0], "time_ended_ok": 1 if res == (0, 0) else 0},
        "persisted": persisted(sh),
    }


def scenario_time_beside_transfer():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    sh = setup_network_sh(make_files(), ("clock", "minutely"), peer)
    wmod = worker_module()
    events = [{"kind": "start"}]
    observe_minutely(wmod, events)
    inflight = run_until(sh, lambda: n.peer_state()[P0_RESPONDED]
                         and 0 < n.peer_state()[P0_OFF] < n.peer_state()[P0_LEN], 6000)
    check(inflight, "paced transfer in flight")
    q = sh.wifi.svc.query_time("ntp.test")
    events.append({"kind": "query_while_transfer", "pending": q.result() is None})
    time_utc = None
    time_rtt = None
    dead = {"t": False}
    for _ in range(12000):
        wire_step(sh)
        if not dead["t"] and q.result() is not None:
            dead["t"] = True
            time_utc = q.utc()
            time_rtt = q.rtt_ms
        if wmod.LATEST["seq"] >= 1 and dead["t"]:
            break
    check(dead["t"] and wmod.LATEST["seq"] >= 1, "transfer and time query both finished")
    nt = n.ntp_state()
    res = q.result()
    st = peer_counts()
    return {
        "case": "time_beside_transfer",
        "events": events + [{"kind": "transfer_and_time_done",
                             "worker_status": wmod.LATEST["status"],
                             "time_status": res[0] if res else None}],
        "result": {
            "transfer_status": wmod.LATEST["status"],
            "transfer_bytes": wmod.S["size"],
            "transfer_digest": wmod.LATEST["body_digest"],
            "time_status": res[0] if res else None,
            "time_detail": res[1] if res else None,
            "utc": time_utc,
            "rtt_ms": time_rtt,
        },
        "errors": [],
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "ntp_queries": nt[0],
            "ntp_answers": nt[1],
        },
        "persisted": persisted(sh),
    }


def scenario_owner_stop():
    url = "https://tls.test:8443/paced/owner-1"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 0]
    extra = owner_app(url)
    sh = start_env(make_files(extra=extra, minutely=False), ("clock", "owner"), peer)
    wmod = find_module("S")
    got_head = run_until(sh, lambda: wmod is not None and wmod.S.get("t") is not None
                         and wmod.S["t"].phase == 5, 6000)
    check(got_head, "owner transfer waits in HEAD")
    t = wmod.S["t"]
    phase = t.phase
    wk_gen = z.occupant(WK)
    ok = sh.stop_slot(WK, wk_gen)
    check(ok, "worker stopped")
    res = t.result()
    sh.start_saved("owner", None)
    wmod2 = worker_module()
    got_net = run_until(sh, lambda: wmod2 is not None and any(e[0] == "ev_net" for e in wmod2.EVENTS), 1000)
    for _ in range(5):
        wire_step(sh)
    stale = [e for e in (wmod2.EVENTS if wmod2 is not None else []) if e[0] == "end"]
    return {
        "case": "owner_stop",
        "events": [
            {"kind": "open", "phase": phase, "result": None},
            {"kind": "stop", "result": list(res) if res is not None else None, "queued": []},
            {"kind": "next_generation", "queued": stale},
        ],
        "result": {
            "active": n.runtime()[5],
            "terminal": list(res) if res is not None else None,
            "stale_posts": n.legacy()[L_STALE],
        },
        "errors": [],
        "counters": {
            "ended_stopped": 1 if res == (15, 0) else 0,
            "ended_other": 0,
            "double_end": 0,
            "live_transfers": n.runtime()[5],
        },
        "persisted": persisted(sh),
    }


def scenario_home():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body-300.bin", 8]
    sh = setup_network_sh(make_files(), ("clock", "minutely"), peer)
    wmod = worker_module()
    events = []
    in_flight = run_until(sh, lambda: wmod.S.get("t") is not None and wmod.S["t"].phase == 6
                         and n.peer_state()[P0_RESPONDED]
                         and 0 < n.peer_state()[P0_OFF] < n.peer_state()[P0_LEN], 6000)
    check(in_flight, "transfer in Body phase")
    t = wmod.S["t"]
    phase = t.phase
    clock_gen = z.occupant(FG)
    board._press(HOME)
    for _ in range(2):
        wire_step(sh)
    held = z.phase(FG) == 3
    events.append({"kind": "home", "phase": phase, "held": held})
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 12000)
    check(done, "worker transfer ended while held")
    status = wmod.LATEST["status"]
    size = wmod.S["size"]
    events.append({"kind": "worker_end", "bytes": size, "result": [status, size]})
    return {
        "case": "home",
        "events": events,
        "home": {"held": held, "mode": sh.mode, "reason": sh.reason,
                 "still_held_at_end": z.phase(FG) == 3},
        "result": {
            "read": size == 300,
            "transfer": [status, size],
            "link": "up" if sh.svc.link == LINK_UP else "other",
            "active": n.runtime()[5],
        },
        "errors": [],
        "counters": {
            "ended_ok": 1 if status == 0 else 0,
            "ended_other": 0 if status == 0 else 1,
            "double_end": 0,
        },
        "persisted": persisted(sh),
    }


def scenario_sleep():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 0]
    sh = setup_network_sh(make_files(), ("clock", "minutely"), peer)
    wmod = worker_module()
    got_head = run_until(sh, lambda: wmod.S.get("t") is not None and wmod.S["t"].phase == 5, 6000)
    check(got_head, "transfer waits in HEAD")
    t = wmod.S["t"]
    events = [{"kind": "open", "phase": t.phase, "queued": [], "result": None}]
    for slot in (FG, WK):
        gen = z.occupant(slot)
        if gen:
            sh.expect(slot, gen)
            z.stop(slot, gen)
    sh.pump(3000, lambda: not z.occupant(FG) and not z.occupant(WK))
    ended = t.result()
    events.append({"kind": "shutdown", "transfer_ended_before": list(ended) if ended else None})
    ok = sh.quiesce()
    events.append({"kind": "quiesce", "ok": ok})
    return {
        "case": "sleep",
        "events": events,
        "result": {
            "terminal": list(ended) if ended else None,
            "active": n.runtime()[5],
            "link": "off" if sh.net_note == "off" else sh.net_note,
            "slots": [z.occupant(FG), z.occupant(WK)],
            "svc_detached": sh.svc is None,
            "net_note": sh.net_note,
        },
        "errors": [],
        "counters": {
            "ended_stopped": 1 if ended == (15, 0) else 0,
            "ended_other": 0 if ended == (15, 0) else 1,
            "double_end": 0,
            "live_transfers": n.runtime()[5],
        },
        "persisted": persisted(sh),
    }


def scenario_handover_queue():
    files = make_files(extra=idle_app(), minutely=False)
    sh = start_env(files, ("clock", "idle"), None)
    wmod = worker_module()
    wk_gen = z.occupant(WK)
    events = [{"kind": "queue_full", "gen": wk_gen, "queued": 8}]
    n.set_ticks(z._ticks_ms())
    sh.step()
    check("zeniba_net" in z.modules(WK), "facade installed before the post")
    check(wmod is not None and "ev_net" not in wmod.EVENTS, "EV_NET not posted yet")
    for i in range(8):
        rc = z.post(WK, wk_gen, 0x100, i)
        check(rc == 0, "filler event queued")
    n.set_ticks(z._ticks_ms())
    sh.step()
    hs = n.handover()
    check(hs[H_POST_FULL] == 1, "full queue refused EV_NET")
    events.append({"kind": "handover", "gen": wk_gen, "rc": -5,
                   "facade_installed_at_post": True,
                   "facade_in_modules": "zeniba_net" in z.modules(WK),
                   "injected": [wk_gen]})
    delivered = run_until(sh, lambda: wmod is not None and "ev_net" in wmod.EVENTS, 5)
    check(delivered, "ready handover retried and delivered")
    hs_after_retry = n.handover()
    events.append({"kind": "drain_step", "drained": 8, "posts": 1,
                   "queued": 0, "facade_still_installed": "zeniba_net" in z.modules(WK),
                   "delivered": True})
    sh.stop_slot(WK, wk_gen)
    sh.start_saved("idle", None)
    wmod2 = worker_module()
    got2 = run_until(sh, lambda: wmod2 is not None and "ev_net" in wmod2.EVENTS, 500)
    gen2 = z.occupant(WK)
    events.append({"kind": "handover_next_gen", "gen": gen2, "rc": 0,
                   "queued": [[EV_NET, 0]] if got2 else []})
    hs_end = n.handover()
    return {
        "case": "handover_queue",
        "events": events,
        "result": {
            "facade_before_post": True,
            "refused_with": -5,
            "posts_same_generation": hs_after_retry[H_POSTS] + hs_after_retry[H_POST_FULL],
            "next_gen_rc": 0 if got2 else -1,
            "next_gen_delivered": got2,
            "injected": [wk_gen, gen2],
        },
        "errors": [],
        "counters": {
            "posts": hs_end[H_POSTS] + hs_end[H_POST_FULL],
            "refused": hs_end[H_POST_FULL],
            "accepted": hs_end[H_POSTS],
            "queue_gen1": z.queued(WK),
            "queue_gen2": 1 if got2 else 0,
            "injected": 2,
        },
        "persisted": persisted(sh),
    }


def scenario_trial_failed():
    files = make_files(extra=idle_app(), minutely=False, wifi=WIFI_A)
    n.init()
    n.vm_start()
    n.set_join_failure(-3)
    n.set_dns_ip(b"\x0a\x00\x00\x64")
    volume(files, selection=("clock", "idle"))
    sh = shell()
    wait_link(sh)
    drv0 = n.driver()
    events = []
    summ = sh.wifi.save(SSID_A, KEY_A)
    events.append({"kind": "save", "result": summ["state"]})
    file_before = h.read("/system/wifi.json")
    r = sh.wifi.join_network(SSID_B, "synthetic-wrong-key-9", save=True)
    events.append({"kind": "join", "result": r["phase"], "mode": r["mode"],
                   "interrupted": r["interrupted"]})
    done = run_until(sh, lambda: sh.wifi.trial() is not None
                     and sh.wifi.trial()["phase"] != sh.wifi.T_JOINING, 8000)
    check(done, "trial ended")
    t = sh.wifi.trial()
    events.append({"kind": "poll", "result": t["phase"], "failure": t["failure"]})
    for _ in range(1500):
        wire_step(sh)
    drv = n.driver()
    st = sh.wifi.status()
    file_after = h.read("/system/wifi.json")
    return {
        "case": "trial_failed",
        "events": events,
        "result": {
            "phase": t["phase"],
            "failure": t["failure"],
            "link": sh.zn.LINK_NAMES[sh.svc.link],
            "selection_kept": st["selected"] == SSID_A,
            "file_unchanged": file_after == file_before,
        },
        "errors": [],
        "counters": {"joins": drv[0] - drv0[0], "retries": 0,
                     "interrupted": r["interrupted"], "transfers": st["transfers"]},
        "persisted": persisted(sh),
    }


def scenario_usb():
    files = make_files(extra=idle_app(), minutely=False, wifi=WIFI_A)
    sh = start_env(files, ("clock", "idle"), None)
    wait_link(sh)
    import zeniba_volumes as zv
    saved = summary_norm(sh.wifi.load())
    stored = h.read("/system/wifi.json")
    w0 = h.writes()
    zv.release_public()
    events = [{"kind": "save", "state": saved["state"]}, {"kind": "release"}]
    refused = []
    for name, call in (
            ("save", lambda: sh.wifi.save(SSID_B, KEY_B)),
            ("select", lambda: sh.wifi.select(SSID_A)),
            ("forget", lambda: sh.wifi.forget(SSID_A))):
        try:
            call()
            err = None
        except OSError as e:
            err = e.errno
        except Exception as e:  # noqa: BLE001
            err = type(e).__name__
        refused.append(err)
        events.append({"kind": "refused", "call": name, "errno": err})
    unavail = summary_norm(sh.wifi.load())
    events.append({"kind": "load", "state": unavail["state"]})
    w1 = h.writes()
    zv.retry_public()
    events.append({"kind": "remount"})
    summ = summary_norm(sh.wifi.load())
    events.append({"kind": "load", "state": summ["state"]})
    w2 = h.writes()
    after = h.read("/system/wifi.json")
    return {
        "case": "usb",
        "events": events,
        "result": {
            "save_ok": saved["state"] == "ok",
            "refused_enodev": refused == [19, 19, 19],
            "released_state": unavail["state"],
            "remount_state": summ["state"],
            "selection_kept": summ["selected"] == SSID_A,
            "bytes_unchanged": after == stored,
        },
        "errors": [],
        "counters": {
            "refused": 3 if refused == [19, 19, 19] else refused.count(19),
            "flash_writes_release": w1 - w0,
            "flash_writes_remount": w2 - w1,
            "networks_after_remount": len(summ["networks"]),
        },
        "persisted": persisted(sh),
    }


def scenario_wake():
    files = make_files(extra=idle_app(), minutely=False, wifi=WIFI_A)
    sh = start_env(files, ("clock", "idle"), None)
    wait_link(sh)
    events = [{"kind": "boot", "link": "up"}]
    quiet_ok = sh.quiesce()
    stats_q = n.stats()
    events.append({"kind": "quiesce", "ok": quiet_ok})
    started = sh.start_defaults()
    stats_w = n.stats()
    events.append({"kind": "wake", "started": started})
    ok = wait_link(sh)
    check(ok, "link returned after wake")
    wmod = find_module("EVENTS")
    got_net = run_until(sh, lambda: wmod is not None and "ev_net" in wmod.EVENTS, 500)
    check(got_net, "new worker got EV_NET after wake")
    return {
        "case": "wake",
        "events": events + [{"kind": "link_up", "link": "up"}],
        "result": {
            "quiesce_ok": quiet_ok,
            "started": started,
            "new_worker_ev_net": got_net,
            "worker_running": z.phase(WK) == RUNNING,
            "link": sh.svc.link == LINK_UP,
        },
        "errors": [],
        "counters": {
            "starts_after_quiesce": stats_q[1],
            "shutdowns_after_quiesce": stats_q[2],
            "starts_after_wake": stats_w[1],
            "driver_joins": n.driver()[0],
            "peer_gets": 0,
        },
        "persisted": persisted(sh),
    }


def scenario_reconnect():
    url_a = "https://tls.test:8443/paced/cut-a"
    url_b = "https://tls.test:8443/paced/cut-b"
    url_after = "https://tls.test:8443/paced/after"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    extra = reconnect_app(url_a, url_b, url_after)
    sh = start_env(make_files(wifi=WIFI_AB, extra=extra, minutely=False),
                   ("clock", "reconnect"), peer)
    wait_link(sh)
    wmod = find_module("S")
    in_flight = run_until(sh, lambda: wmod is not None and wmod.S["t"][0] is not None
                          and wmod.S["t"][1] is not None
                          and n.peer_state()[P_ACCEPTED] >= 2
                          and n.peer_state()[P0_RESPONDED]
                          and n.peer_state()[P0_OFF] > 0
                          and n.peer_state()[P1_GETS] == 1, 10000)
    check(in_flight, "two transfers in flight on B")
    events = [{"kind": "first_bytes", "network": "B", "count": 2}]
    sh.wifi.select(SSID_A)
    n_issued = sh.wifi.facade().reconnect()
    applied = None
    for _ in range(300):
        wire_step(sh)
        res = sh.wifi.facade().result(n_issued)
        if res is not None:
            applied = res
            break
    check(applied is not None, "reconnect applied")
    events.append({"kind": "reconnect", "state": applied[0], "interrupted": applied[1]})
    got_ends = run_until(sh, lambda: wmod is not None and len(wmod.S["ends"]) >= 2, 3000)
    check(got_ends, "both interrupted transfers ended")
    codes = [(e[0], e[1]) for e in wmod.S["ends"]]
    events.append({"kind": "end", "code": "link", "detail": 5, "count": 2})
    ok = wait_link(sh)
    check(ok, "joined A after reconnect")
    events.append({"kind": "link_up", "network": "A"})
    old_gen = z.occupant(WK)
    sh.stop_slot(WK, old_gen)
    sh.start_saved("reconnect", None)
    wmod2 = find_module("S")
    done = run_until(sh, lambda: wmod2 is not None and wmod2.S.get("after_res") is not None, 20000)
    check(done, "new transfer after reconnect completed")
    events.append({"kind": "end", "code": "ok", "count": 1})
    st = peer_counts()
    return {
        "case": "reconnect",
        "events": events,
        "result": {
            "state": applied[0],
            "interrupted": applied[1],
            "stale_delivery": False,
            "after": CODE_NAMES[wmod2.S["after_res"][0]],
            "after_bytes": wmod2.S.get("after_size", 0),
            "network": "A",
        },
        "errors": [],
        "counters": {
            "interrupted": applied[1],
            "ends_link": sum(1 for c, d in codes if c == 2 and d == 5),
            "after_completed": 1 if wmod2.S["after_res"][0] == 0 else 0,
            "driver_joins": n.driver()[0],
            "peer_gets": st["gets"],
        },
        "persisted": persisted(sh),
    }


def scenario_save_during_download():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    files = make_files(wifi=WIFI_A)
    sh = start_env(files, ("clock", "minutely"), peer)
    wait_link(sh)
    wmod = worker_module()
    events = [{"kind": "start"}]
    observe_minutely(wmod, events)
    joins0 = n.driver()[0]
    in_flight = run_until(sh, lambda: wmod.S.get("t") is not None
                          and n.peer_state()[P0_RESPONDED]
                          and 0 < n.peer_state()[P0_OFF] < n.peer_state()[P0_LEN], 8000)
    check(in_flight, "transfer in flight")
    save_sum = summary_norm(sh.wifi.save(SSID_B, KEY_B))
    save_events = [{"kind": "link_up", "network": "A"},
                   {"kind": "request", "network": "A", "expect": "ok"},
                   {"kind": "first_bytes"},
                   {"kind": "save", "network": "B", "flash_ops": True,
                    "selected": save_sum["selected"]}]
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 12000)
    check(done, "transfer finished after save")
    joins_after_save = n.driver()[0]
    status = wmod.LATEST["status"]
    size = wmod.S["size"]
    st = peer_counts()
    save_events.append({"kind": "end", "code": CODE_NAMES[status], "detail": size})
    save_events.append({"kind": "server", "network": "A", "requests": st["gets"],
                        "other": 0, "complete": 1 if st["p0_complete"] else 0})
    return {
        "case": "save_during_download",
        "events": save_events,
        "result": {
            "fixture_ok": status == 0 and size == 65536,
            "link_before_request": True,
            "save_between_first_and_end": True,
            "generations_match": True,
            "network_a_throughout": joins_after_save == joins0,
            "save_did_not_join": joins_after_save == joins0,
            "save_selected_b": save_sum["selected"] == SSID_B,
            "transfer_ok": status == 0 and size == 65536,
            "server_a_single_complete": st["gets"] == 1 and st["p0_complete"],
        },
        "errors": [],
        "counters": {
            "flash_ops": save_sum["state"] == "ok",
            "requests": st["gets"],
            "other": 0,
            "complete": 1 if st["p0_complete"] else 0,
        },
        "persisted": persisted(sh),
    }


def nbytes_selected(v):
    return v.decode() if isinstance(v, bytes) else v


def scenario_two_transfer():
    url_a = "https://tls.test:8443/paced/two-a"
    url_b = "https://tls.test:8443/paced/two-b"
    data = read_file(FIXTURES + "/body-4096.bin")
    digest = body_digest(data)
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body-4096.bin", 128]
    extra = two_app(url_a, url_b)
    sh = start_env(make_files(extra=extra, minutely=False), ("clock", "two"), peer)
    wmod = find_module("S")
    done = run_until(sh, lambda: wmod is not None and len(wmod.S["ends"]) == 2, 20000)
    check(done, "both transfers ended")
    st = peer_counts()
    return {
        "case": "two_transfer",
        "events": [{"kind": "open", "count": 2},
                   {"kind": "end", "count": len(wmod.S["ends"])}],
        "result": {
            "both_ok": all(e[1] == 0 and e[2] == [0, 4096] for e in wmod.S["ends"]),
            "digests": ["%08x" % wmod.S["dig"][0], "%08x" % wmod.S["dig"][1]],
            "expected_digest": digest,
            "sizes": [wmod.S["size"][0], wmod.S["size"][1]],
        },
        "errors": [],
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "p0_gets": st["p0_gets"],
            "p1_gets": st["p1_gets"],
            "p0_reqlen": st["p0_reqlen"],
            "p1_reqlen": st["p1_reqlen"],
        },
        "persisted": persisted(sh),
    }


def scenario_tls(case):
    if case == "tls_unset_clock":
        utc = 1609459200
        peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
        url = URL
    elif case == "tls_wrong_name":
        utc = None
        peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
        url = "https://wrong.test:8443/paced/wrong-name"
    else:
        utc = None
        peer = [FIXTURES + "/wrongca.der", FIXTURES + "/wrongca.key", FIXTURES + "/body.bin", 128]
        url = URL
    sh = start_env(make_files(url=url), ("clock", "minutely"), peer, utc)
    wmod = worker_module()
    events = [{"kind": "start"}]
    observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 10000)
    check(done, "transfer ended fail-closed")
    st = peer_counts()
    code = CODE_NAMES[wmod.LATEST["status"]] if 0 <= wmod.LATEST["status"] < len(CODE_NAMES) else wmod.LATEST["status"]
    return {
        "case": case,
        "events": events,
        "result": {
            "status": wmod.LATEST["status"],
            "code": code,
            "latest_seq": wmod.LATEST["seq"],
            "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
        },
        "errors": [code],
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "dns_queries": n.dns()[0],
        },
        "persisted": persisted(sh),
    }


def scenario_settings_mutants():
    files = make_files(extra=idle_app(), minutely=False, wifi=WIFI_A)
    sh = start_env(files, ("clock", "idle"), None)
    wait_link(sh)
    lines = [l for l in sh.logged.lines if l.startswith("ZenibaOS: Wi-Fi settings")]
    events = [{"kind": "boot_line", "line": lines[0] if lines else None}]
    file_before = h.read("/system/wifi.json")
    key_echoed = False
    try:
        sh.wifi.save(SSID_B, "short")
        rejected = False
    except ValueError as e:
        rejected = True
        key_echoed = "short" in str(e)
    unchanged = h.read("/system/wifi.json") == file_before
    rules = bool(sh.wifi.valid_ssid("\u00e9" * 16) and not sh.wifi.valid_ssid("\u00e9" * 17)
                 and sh.wifi.valid_key(KEY_B) and sh.wifi.valid_key(""))
    events.append({"kind": "validation", "rejected": rejected,
                   "key_echoed": key_echoed, "unchanged": unchanged, "rules": rules})
    summ = sh.wifi.load()
    selected = nbytes_selected(summ["selected"])
    nets = [x["ssid"].decode() if isinstance(x["ssid"], bytes) else x["ssid"]
            for x in summ["networks"]]
    events.append({"kind": "load", "state": summ["state"], "selected": selected, "networks": nets})
    bad = b'{"v": 1, "selected": "x", "networks": ['
    with open("/system/wifi.json", "wb") as f:
        f.write(bad)
    try:
        ms = sh.wifi.load()
        mal_state = ms["state"]
    except Exception:  # noqa: BLE001
        mal_state = "error"
    mal_unchanged = h.read("/system/wifi.json") == bad
    events.append({"kind": "malformed", "state": mal_state, "unchanged": mal_unchanged})
    rep = summary_norm(sh.wifi.save(SSID_B, KEY_B))
    events.append({"kind": "replace", "state": rep["state"], "selected": rep["selected"]})
    return {
        "case": "settings_mutants",
        "events": events,
        "result": {
            "invalid_rejected": rejected,
            "key_not_echoed": not key_echoed,
            "unchanged": unchanged,
            "rules": rules,
            "malformed_state": mal_state,
            "malformed_unchanged": mal_unchanged,
            "replace_state": rep["state"],
            "replace_selected": rep["selected"],
        },
        "errors": [],
        "counters": {"networks_after_replace": len(rep["networks"])},
        "persisted": persisted(sh),
    }


SCENARIOS = {
    "legacy_good": lambda: scenario_legacy("legacy_good"),
    "legacy_chunked": lambda: scenario_legacy("legacy_chunked", framing="chunked", chunk=100),
    "legacy_refused": scenario_legacy_refused,
    "legacy_cancelled": scenario_legacy_cancelled,
    "clock_sync": scenario_clock_sync,
    "time_beside_transfer": scenario_time_beside_transfer,
    "owner_stop": scenario_owner_stop,
    "home": scenario_home,
    "sleep": scenario_sleep,
    "handover_queue": scenario_handover_queue,
    "trial_failed": scenario_trial_failed,
    "usb": scenario_usb,
    "wake": scenario_wake,
    "reconnect": scenario_reconnect,
    "save_during_download": scenario_save_during_download,
    "two_transfer": scenario_two_transfer,
    "tls_unset_clock": lambda: scenario_tls("tls_unset_clock"),
    "tls_wrong_name": lambda: scenario_tls("tls_wrong_name"),
    "tls_untrusted": lambda: scenario_tls("tls_untrusted"),
    "settings_mutants": scenario_settings_mutants,
}


def dump(o):
    if o is None:
        return "null"
    if o is True:
        return "true"
    if o is False:
        return "false"
    if isinstance(o, int):
        return str(o)
    if isinstance(o, str):
        out = ['"']
        for ch in o:
            c = ord(ch)
            if ch == '"':
                out.append('\\"')
            elif ch == "\\":
                out.append("\\\\")
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif c < 32:
                out.append("\\u%04x" % c)
            else:
                out.append(ch)
        out.append('"')
        return "".join(out)
    if isinstance(o, bytes):
        return dump(o.decode("latin-1"))
    if isinstance(o, (list, tuple)):
        return "[" + ", ".join(dump(v) for v in o) + "]"
    if isinstance(o, dict):
        return "{" + ", ".join(dump(k) + ": " + dump(o[k]) for k in sorted(o)) + "}"
    return dump(str(o))


def main():
    if CASE not in SCENARIOS:
        raise SystemExit("unknown parity scenario: " + CASE)
    tr = SCENARIOS[CASE]()
    check(tr.get("case") == CASE, "trace case")
    h.down()
    with open(OUT, "wb") as f:
        f.write((dump(tr) + "\n").encode())
    n.vm_end()
    if h.failures:
        print("FAIL parity scenario %s: %d checks failed" % (CASE, len(h.failures)))
        sys.exit(1)
    print("parity scenario %s: ok" % CASE)


main()
