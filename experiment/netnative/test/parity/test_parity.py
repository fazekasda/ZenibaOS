# SPDX-License-Identifier: Apache-2.0
"""N46 parity scenarios on the N45 production-service unix port.

  micropython test_parity.py <src> <fakes> <harness> <fixtures> <root> native <case> <out>

Runs one scenario on the zeniba-netsvcwf port: the N45 patched shell, the
production zeniba_netsvc service, the Settings binding, the Rust station,
transfer and time rules, lwIP and Mbed TLS. Only board I/O is replaced by
`_nsvctest`. Every trace field comes from what the run observed (worker
events, usermod counters, peer state, persisted files, shell logs). The
trace is written as one JSON object to <out>; compare.py checks it against
the freshly generated V1 trace and the documented expected differences.
"""
import sys

sys.path.insert(0, sys.argv[5] + "/experiment/netnative/test/parity")
from normalize import normalize_trace

import shellkit as sk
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

# Harness-observed start events (wake) and cleanup additions. The start
# wrapper is installed on the production module before the shell boots; it
# counts every call of zeniba_netsvc.start in the whole scenario.
START_SEQUENCE = []
START_PHASE = ["boot"]
_START_ORIG = None

(P_ACCEPTED, P0_ACTIVE, P0_READY, P0_RESPONDED, P0_OFF, P0_LEN, P0_GETS, P0_REQLEN,
 P0_BROKEN, P0_RET, P1_GETS, P1_REQLEN, P1_ACTIVE) = range(13)
(H_STEPS, H_OPENED, H_OPEN_REFUSED, H_OPEN_FAILED, H_INSTALLED, H_INSTALL_FAILED,
 H_INSTALL_STALE, H_POSTS, H_POST_FULL, H_POST_STALE, H_DROPPED) = range(11)
(L_OPENED, L_REFUSED, L_OP_REFUSED, L_OP_RELEASED, L_ROLLED_BACK, L_NOTIFIED,
 L_DIRECT, L_SIGNALS, L_STALE) = range(9)

IDLE_WORKER = b'''EV_NET = 0x4E10
EVENTS = []
RAW = []


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    RAW.append((kind, arg))
    if kind == EV_NET:
        EVENTS.append("ev_net")
    elif kind == 0x100:
        EVENTS.append("filler")
'''

NET_WORKER = b'''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
URL = %s
EVENTS = []
RAW = []
S = {"t": None, "open": None, "size": 0, "ends": []}


def start(ctx):
    pass


def _drain():
    t = S["t"]
    if t is None:
        return
    buf = bytearray(256)
    while True:
        n = t.readinto(buf)
        if not n:
            return
        S["size"] += n


def on_event(ctx, kind, arg):
    RAW.append((kind, arg))
    if kind == EV_NET:
        EVENTS.append("ev_net")
        if URL:
            import zeniba_net
            t = zeniba_net.open(URL)
            S["t"] = t
            S["open"] = [t.id, t.deadline_ms, t.idle_ms]
    elif kind == EV_READABLE:
        _drain()
    elif kind == EV_END:
        if S["t"] is not None and (arg & 0xFFFF) == S["t"].id:
            _drain()
            code = (arg >> 16) & 0xFF
            S["ends"].append([code, S["t"].detail])
            EVENTS.append("end")
            S["t"].close()
            S["t"] = None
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


def net_app(url=None, name="Net", app="net"):
    src = NET_WORKER.replace(b"URL = %s", b"URL = " + (b'"' + url.encode() + b'"' if url else b"None"))
    return {
        "apps/%s/app.json" % app: ('{"worker": "worker.py", "name": "%s"}' % name).encode(),
        "apps/%s/worker.py" % app: src,
    }


def cancel_app(url):
    src = ('''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
NAMES = ("ok", "clock", "link", "dns", "connect", "cert-chain", "cert-name", "cert-time",
         "tls", "timeout", "protocol", "http", "truncated", "io", "cancelled", "stopped",
         "shutdown")
EVENTS = []
S = {"net": None, "t": None, "closed": False, "seq": 0, "status": None, "starts": 0,
     "after_close": [], "errors": [], "end_ids": [], "double_end": 0}


def start(ctx):
    S["starts"] += 1
    EVENTS.append({"kind": "start"})


def on_event(ctx, kind, arg):
    if S["closed"]:
        S["after_close"].append({"kind": "after_close", "event_kind": kind})
        if kind == EV_READABLE:
            try:
                S["t"].readinto(bytearray(8))
            except Exception as e:
                S["errors"].append({"kind": "event_error", "event_kind": kind,
                                    "error": str(e)})
        return
    if kind == EV_NET:
        import zeniba_net
        EVENTS.append({"kind": "ev_net"})
        S["net"] = zeniba_net
        t = zeniba_net.open("%s")
        S["t"] = t
        EVENTS.append({"kind": "open", "tid": t.id, "deadline_ms": t.deadline_ms,
                       "idle_ms": t.idle_ms})
    elif kind == EV_READABLE:
        if not S["closed"] and S["t"] is not None:
            EVENTS.append({"kind": "readable", "tid": arg})
            S["t"].close()
            S["closed"] = True
            EVENTS.append({"kind": "close", "tid": arg})
    elif kind == EV_END:
        code = (arg >> 16) & 0xFF
        tid = arg & 0xFFFF
        if tid in S["end_ids"]:
            S["double_end"] += 1
        S["end_ids"].append(tid)
        EVENTS.append({"kind": "end", "code": NAMES[code], "tid": tid})
        S["seq"] += 1
        S["status"] = code
''' % url).encode()
    return {
        "apps/cancel/app.json": b'{"worker": "worker.py", "name": "Cancel"}',
        "apps/cancel/worker.py": src,
    }


def two_app(url_a, url_b):
    src = ('''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
S = {"net": None, "t": [None, None], "dig": [0, 0], "size": [0, 0], "ends": [], "opens": 0,
     "buf": bytearray(256)}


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
        S["opens"] += 1
        S["t"][1] = zeniba_net.open("%s")
        S["opens"] += 1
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
RAW = []
S = {"t": None}


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    RAW.append((kind, arg))
    if kind == EV_NET:
        import zeniba_net
        if ctx[1] == 1:
            S["t"] = zeniba_net.open("%s")
    elif kind == EV_END:
        EVENTS.append({"kind": "end", "gen": ctx[1], "code": (arg >> 16) & 0xFF,
                       "tid": arg & 0xFFFF})
""" % url).encode()
    return {
        "apps/owner/app.json": b'{"worker": "worker.py", "name": "Owner"}',
        "apps/owner/worker.py": src,
    }


RECONNECT_NAMES = ("ok", "clock", "link", "dns", "connect", "cert-chain", "cert-name",
                   "cert-time", "tls", "timeout", "protocol", "http", "truncated", "io",
                   "cancelled", "stopped", "shutdown")

RECONNECT_WORKER = b'''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
NAMES = %s
URL_CUT = %s
URL_AFTER = %s
EVENTS = []
RAW = []
S = {"net": None, "t": None, "after": None, "after_res": None, "after_size": 0,
     "after_dig": 0, "size": 0, "first": False, "buf": bytearray(256),
     "generations": [], "foreign": 0}


def _drain(t):
    while True:
        n = t.readinto(S["buf"])
        if not n:
            return
        S["size"] += n


def start(ctx):
    S["generations"].append(ctx[1])


def on_event(ctx, kind, arg):
    RAW.append((ctx[1], kind, arg))
    if kind == EV_NET:
        import zeniba_net
        S["net"] = zeniba_net
        if ctx[1] == 1:
            S["t"] = zeniba_net.open(URL_CUT)
        else:
            S["after"] = zeniba_net.open(URL_AFTER)
    elif kind == EV_READABLE:
        t = S["t"]
        if t is not None and t.id == arg:
            _drain(t)
            if not S["first"] and S["size"] > 0:
                S["first"] = True
                EVENTS.append({"kind": "first_bytes", "peer": "worker"})
        else:
            a = S["after"]
            if a is not None and a.id == arg:
                while True:
                    n = a.readinto(S["buf"])
                    if not n:
                        break
                    for k in range(n):
                        S["after_dig"] = (S["after_dig"] * 31 + S["buf"][k]) & 0xFFFFFFFF
                    S["after_size"] += n
            else:
                S["foreign"] += 1
    elif kind == EV_END:
        tid = arg & 0xFFFF
        code = (arg >> 16) & 0xFF
        t = S["t"]
        if t is not None and t.id == tid:
            _drain(t)
            EVENTS.append({"kind": "end", "peer": "worker", "code": NAMES[code],
                           "detail": t.detail})
            t.close()
            S["t"] = None
        else:
            a = S["after"]
            if a is not None and a.id == tid:
                while True:
                    n = a.readinto(S["buf"])
                    if not n:
                        break
                    S["after_size"] += n
                S["after_res"] = list(a.result())
                EVENTS.append({"kind": "end", "peer": "after", "code": NAMES[code]})
                a.close()
                S["after"] = None
            else:
                S["foreign"] += 1
'''

RECONNECT_FG = b'''OPEN = 0x4E20
EV_READABLE = 0x4E01
EV_END = 0x4E02
NAMES = %s
URL_FG = %s
EVENTS = []
S = {"t": None, "first": False, "size": 0, "ends": []}


def _drain(t):
    buf = bytearray(256)
    while True:
        n = t.readinto(buf)
        if not n:
            return
        S["size"] += n


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == OPEN:
        import zeniba_net
        S["t"] = zeniba_net.open(URL_FG)
    elif kind == EV_READABLE:
        t = S["t"]
        if t is not None and t.id == arg:
            _drain(t)
            if not S["first"] and S["size"] > 0:
                S["first"] = True
                EVENTS.append({"kind": "first_bytes", "peer": "foreground"})
    elif kind == EV_END:
        tid = arg & 0xFFFF
        code = (arg >> 16) & 0xFF
        t = S["t"]
        if t is not None and t.id == tid:
            _drain(t)
            S["ends"].append([NAMES[code], t.detail])
            EVENTS.append({"kind": "end", "peer": "foreground", "code": NAMES[code],
                           "detail": t.detail})
            t.close()
            S["t"] = None
'''

SAVE_WORKER = b'''EV_NET = 0x4E10
EV_READABLE = 0x4E01
EV_END = 0x4E02
NAMES = %s
URL = %s
EVENTS = []
S = {"t": None, "first": False, "size": 0, "dig": 0}


def _drain(t):
    buf = bytearray(256)
    while True:
        n = t.readinto(buf)
        if not n:
            return
        for k in range(n):
            S["dig"] = (S["dig"] * 31 + buf[k]) & 0xFFFFFFFF
        S["size"] += n


def start(ctx):
    pass


def on_event(ctx, kind, arg):
    if kind == EV_NET:
        import zeniba_net
        S["t"] = zeniba_net.open(URL)
    elif kind == EV_READABLE:
        t = S["t"]
        if t is not None and t.id == arg:
            _drain(t)
            if not S["first"] and S["size"] > 0:
                S["first"] = True
                EVENTS.append({"kind": "first_bytes", "gen": ctx[1]})
    elif kind == EV_END:
        tid = arg & 0xFFFF
        code = (arg >> 16) & 0xFF
        t = S["t"]
        if t is not None and t.id == tid:
            _drain(t)
            EVENTS.append({"kind": "end", "gen": ctx[1], "code": NAMES[code],
                           "detail": t.detail})
            t.close()
            S["t"] = None
'''


def reconnect_apps(url_cut, url_after, url_fg):
    names = ("NAMES = %s" % (repr(RECONNECT_NAMES),)).encode()
    wsrc = (RECONNECT_WORKER
            .replace(b"NAMES = %s", names)
            .replace(b"URL_CUT = %s", ('URL_CUT = "%s"' % url_cut).encode())
            .replace(b"URL_AFTER = %s", ('URL_AFTER = "%s"' % url_after).encode()))
    fsrc = (RECONNECT_FG
            .replace(b"NAMES = %s", names)
            .replace(b"URL_FG = %s", ('URL_FG = "%s"' % url_fg).encode()))
    return {
        "apps/reconnect/app.json": b'{"worker": "worker.py", "name": "Reconnect"}',
        "apps/reconnect/worker.py": wsrc,
        "apps/rf/app.json": b'{"foreground": "main.py", "name": "ReconnectFg"}',
        "apps/rf/main.py": fsrc,
    }


def save_app(url):
    src = (SAVE_WORKER
           .replace(b"NAMES = %s", ("NAMES = %s" % (repr(RECONNECT_NAMES),)).encode())
           .replace(b"URL = %s", ('URL = "%s"' % url).encode()))
    return {
        "apps/save/app.json": b'{"worker": "worker.py", "name": "Save"}',
        "apps/save/worker.py": src,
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
    except Exception:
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


def shell_observed_starts():
    """Boot the shell like shellkit.shell(), wrapping Shell.start_network to
    record every observed transition from no service to a started service in
    the whole scenario."""
    sk.boot(False)
    z._clear()
    board._reset()
    import _nsvctest as ns
    ns.set_ticks(0)
    import zeniba_shell
    zeniba_shell._ticks = z._ticks_ms
    zeniba_shell._boot_buttons = lambda: 0
    original = zeniba_shell.Shell.start_network

    def observed_start_network(self):
        before = self.svc
        result = original(self)
        if before is None and self.svc is not None:
            START_SEQUENCE.append(START_PHASE[0])
        return result

    zeniba_shell.Shell.start_network = observed_start_network
    log = sk.Log()
    sh = zeniba_shell.Shell(log=log, console=log)
    sh.boot()
    sh.logged = log
    return sh


def native_cleanup():
    c = n.cleanup()
    return {
        "open_handles": c[0],
        "open_sockets": c[1],
        "active_transfers": c[2],
        "dns_pending": c[3],
    }


def start_env(files, selection=("clock", "minutely"), peer=None, utc=None, observe_starts=False):
    n.init()
    n.vm_start()
    if utc is not None:
        n.set_utc(utc)
    n.set_dns_ip(b"\x0a\x00\x00\x64")
    if peer is not None:
        n.peer_start(*peer)
    del START_SEQUENCE[:]
    START_PHASE[0] = "boot"
    volume(files, selection=selection)
    if observe_starts:
        return shell_observed_starts()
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


def worker_started(sh):
    return any(e[0] == "wk_running" for e in sh.events)


def current_network():
    ssid = n.driver()[2]
    if ssid == SSID_A.encode():
        return "A"
    if ssid == SSID_B.encode():
        return "B"
    if ssid == SSID.encode():
        return "lab"
    return ssid.decode() if ssid else "none"


def wait_link(sh, limit=3000, ssid=None):
    def ok():
        if sh.svc is None or sh.svc.link != LINK_UP:
            return False
        pub = n.published()
        if pub is None or not (pub[2] & HAS_ADDRESS):
            return False
        if ssid is not None and n.driver()[2] != ssid.encode():
            return False
        return True
    return run_until(sh, ok, limit)


def observe_minutely(wmod, events):
    orig = wmod.on_event
    st = {"done": False, "readable": False, "closed": False}
    aux = {"errors": [], "after_close": [], "double_end": 0, "end_ids": []}

    def wrapped(ctx, kind, arg):
        if st["closed"]:
            aux["after_close"].append({"kind": "after_close", "event_kind": kind})
            try:
                return orig(ctx, kind, arg)
            except Exception as e:  # noqa: BLE001 - observed event error
                aux["errors"].append({"kind": "event_error", "event_kind": kind,
                                      "error": str(e)})
                return None
        if kind == EV_NET:
            events.append({"kind": "ev_net"})
        elif kind == EV_READABLE:
            if not st["readable"]:
                st["readable"] = True
                events.append({"kind": "readable", "tid": arg})
        elif kind == EV_END:
            code = (arg >> 16) & 0xFF
            tid = arg & 0xFFFF
            if tid in aux["end_ids"]:
                aux["double_end"] += 1
            aux["end_ids"].append(tid)
            events.append({"kind": "end", "code": CODE_NAMES[code] if code < len(CODE_NAMES) else code,
                           "tid": tid})
        try:
            r = orig(ctx, kind, arg)
        except Exception as e:  # noqa: BLE001 - observed event error
            aux["errors"].append({"kind": "event_error", "event_kind": kind,
                                  "error": str(e)})
            r = None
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
        if kind == EV_END:
            st["closed"] = True
        return r
    wmod.on_event = wrapped
    return aux


def watch_ends(wmod, ends):
    orig = wmod.on_event

    def wrapped(ctx, kind, arg):
        if kind == EV_END:
            ends.append([arg & 0xFFFF, (arg >> 16) & 0xFF])
        return orig(ctx, kind, arg)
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


def peer_terminal(st):
    if st["p0_complete"]:
        return "complete"
    if st["p0_partial"]:
        return "aborted"
    return None


def body_digest(data):
    d = 0
    for b in data:
        d = (d * 31 + b) & 0xFFFFFFFF
    return "%08x" % d


def scenario_legacy(case, framing="length", chunk=100, pace=128):
    url = URL
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", pace,
            framing, chunk] if framing == "chunked" else \
           [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", pace]
    files = make_files(url=url)
    sh = start_env(files, ("clock", "minutely"), peer)
    wmod = worker_module()
    events = []
    if worker_started(sh):
        events.append({"kind": "start"})
    aux = observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 12000)
    check(done, "transfer finished")
    st = peer_counts()
    check(n.peer_request() == EXPECT_REQ, "request bytes are the V1 GET on tls.test")
    status = wmod.LATEST["status"]
    result = {
        "status": status,
        "latest_seq": wmod.LATEST["seq"],
        "code": CODE_NAMES[status] if 0 <= status < len(CODE_NAMES) else status,
        "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
        "body_digest": wmod.LATEST["body_digest"],
    }
    term = peer_terminal(st)
    if term is not None:
        result["server_terminal"] = term
    if st["p0_complete"]:
        result["server_sha256"] = n.peer_sha256()
    cleanup = native_cleanup()
    cleanup["double_end"] = aux["double_end"]
    cleanup["event_errors"] = len(aux["errors"])
    trace = {
        "case": case,
        "events": events,
        "result": result,
        "errors": aux["errors"],
        "after_close": aux["after_close"],
        "cleanup": cleanup,
        "counters": {
            "worker_starts": len(wmod.STARTS),
            "peer_gets": st["gets"],
        },
    }
    sh.stop_guests()
    return trace


def scenario_legacy_refused():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    sh = start_env(make_files(), ("clock", "minutely"), peer)
    n.peer_stop()
    wmod = worker_module()
    events = []
    if worker_started(sh):
        events.append({"kind": "start"})
    aux = observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 8000)
    check(done, "refused transfer finished")
    st = peer_counts()
    status = wmod.LATEST["status"]
    cleanup = native_cleanup()
    cleanup["double_end"] = aux["double_end"]
    cleanup["event_errors"] = len(aux["errors"])
    return {
        "case": "legacy_refused",
        "events": events,
        "result": {
            "status": status,
            "latest_seq": wmod.LATEST["seq"],
            "code": CODE_NAMES[status] if 0 <= status < len(CODE_NAMES) else status,
            "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
            "body_digest": wmod.LATEST["body_digest"],
        },
        "errors": aux["errors"],
        "after_close": aux["after_close"],
        "cleanup": cleanup,
        "counters": {
            "worker_starts": len(wmod.STARTS),
            "peer_gets": st["gets"],
        },
    }


def scenario_legacy_cancelled():
    url = "https://tls.test:8443/paced/cancel-1"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    extra = cancel_app(url)
    sh = start_env(make_files(extra=extra, minutely=False), ("clock", "cancel"), peer)
    wmod = find_module("S")
    got_close = run_until(sh, lambda: wmod is not None
                          and any(e.get("kind") == "close" for e in wmod.EVENTS), 12000)
    check(got_close, "cancel worker closed after first readable")
    for _ in range(20):
        wire_step(sh)
    st = peer_counts()
    events = list(wmod.EVENTS)
    check(not any(e.get("kind") == "end" for e in events), "no end event after close")
    result = {
        "latest_seq": wmod.S["seq"],
        "status": wmod.S["status"],
    }
    term = peer_terminal(st)
    if term is not None:
        result["server_terminal"] = term
    counters = {
        "worker_starts": wmod.S["starts"],
        "peer_gets": st["gets"],
    }
    if st["p0_partial"]:
        counters["peer_partial"] = True
    cleanup = native_cleanup()
    cleanup["double_end"] = wmod.S["double_end"]
    cleanup["event_errors"] = len(wmod.S["errors"])
    return {
        "case": "legacy_cancelled",
        "events": events,
        "result": result,
        "errors": list(wmod.S["errors"]),
        "after_close": list(wmod.S["after_close"]),
        "cleanup": cleanup,
        "counters": counters,
    }


def setup_network_sh(files, selection=("clock", "minutely"), peer=None, utc=None):
    sh = start_env(files, selection, peer, utc)
    ok = wait_link(sh)
    check(ok, "network up")
    return sh


def fmt_ip(dst):
    return "%d.%d.%d.%d" % (dst[0], dst[1], dst[2], dst[3])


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
    peer = [fmt_ip(nt[4]), nt[5]]
    well_formed = (len(req) == 48 and req[:40] == b"\x23" + bytes(39)
                   and any(req[40:]))
    events.append({"kind": "request", "well_formed": well_formed, "peer": peer})
    for _ in range(60):
        wire_step(sh)
        if q.result() is not None:
            break
    res = q.result()
    events.append({"kind": "reply",
                   "state": "accepted" if res is not None and res[0] == 0 else "rejected"})
    nt = n.ntp_state()
    return {
        "case": "clock_sync",
        "events": events,
        "result": {"status": res[0] if res else None, "detail": res[1] if res else None,
                   "utc": q.utc(), "rtt_ms": q.rtt_ms},
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {"requests_sent": nt[0],
                     "time_ended_ok": 1 if res == (0, 0) else 0},
    }


def scenario_time_beside_transfer():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    sh = setup_network_sh(make_files(), ("clock", "minutely"), peer)
    wmod = worker_module()
    in_flight = run_until(sh, lambda: n.peer_state()[P0_RESPONDED]
                         and 0 < n.peer_state()[P0_OFF] < n.peer_state()[P0_LEN]
                         and wmod.S.get("t") is not None
                         and wmod.S["t"].result() is None, 6000)
    check(in_flight, "paced transfer in flight")
    q = sh.wifi.svc.query_time("ntp.test")
    events = [{"kind": "query_started", "pending": q.result() is None,
               "transfer_active": wmod.S.get("t") is not None
                                  and wmod.S["t"].result() is None}]
    time_done = False
    transfer_done = False
    time_utc = None
    time_rtt = None
    res = None
    for _ in range(12000):
        wire_step(sh)
        if not time_done and q.result() is not None:
            time_done = True
            res = q.result()
            time_utc = q.utc()
            time_rtt = q.rtt_ms
            events.append({"kind": "time_finished", "status": res[0], "detail": res[1]})
        if not transfer_done and wmod.LATEST["seq"] >= 1:
            transfer_done = True
            events.append({"kind": "transfer_finished", "status": wmod.LATEST["status"],
                           "bytes": wmod.S["size"]})
        if time_done and transfer_done:
            break
    check(time_done and transfer_done, "transfer and time query both finished")
    nt = n.ntp_state()
    st = peer_counts()
    return {
        "case": "time_beside_transfer",
        "events": events,
        "result": {
            "transfer_status": wmod.LATEST["status"],
            "transfer_bytes": wmod.S["size"],
            "transfer_digest": wmod.LATEST["body_digest"],
            "time_status": res[0] if res else None,
            "time_detail": res[1] if res else None,
            "utc": time_utc,
            "rtt_ms": time_rtt,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "ntp_queries": nt[0],
            "ntp_answers": nt[1],
        },
    }


def transfer_event_list(raw):
    return [[int(k), int(a)] for k, a in raw if k in (EV_READABLE, EV_END)]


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
    tid = t.id
    fac = z.modules(WK).get("zeniba_net")
    events = [{"kind": "open", "phase": t.phase, "result": t.result()}]
    raw_before = list(wmod.RAW)
    stop_ended = []
    watch_ends(wmod, stop_ended)
    wk_gen = z.occupant(WK)
    ok = sh.stop_slot(WK, wk_gen)
    check(ok, "worker stopped")
    res = t.result()
    queued = [[int(k), int(a)] for k, a in wmod.RAW if k in (EV_READABLE, EV_END)]
    events.append({"kind": "stop", "result": list(res) if res is not None else None,
                   "queued": queued})
    resets = []
    sh.start_saved("owner", None)
    wmod2 = worker_module()
    run_until(sh, lambda: wmod2 is not None and any(
        k == EV_NET for k, _a in (wmod2.RAW if hasattr(wmod2, "RAW") else [])), 500)
    for _ in range(5):
        wire_step(sh)
    stale = [[int(k), int(a)] for k, a in wmod2.RAW
             if k in (EV_READABLE, EV_END)] if wmod2 is not None else []
    events.append({"kind": "next_generation", "queued": stale})
    forgotten = fac is not None and fac.transfer(tid) is None
    stop_end_count = len(stop_ended) + len(resets)
    ended_stopped = 1 if res == (15, 0) else 0
    ended_other = 1 if res is not None and res != (15, 0) else 0
    return {
        "case": "owner_stop",
        "events": events,
        "result": {
            "active": n.runtime()[5],
            "stale_posts": n.legacy()[L_STALE],
            "transfer_forgotten": forgotten,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "ended_stopped": ended_stopped,
            "ended_other": ended_other,
            "double_end": max(0, stop_end_count - 1),
        },
    }


def scenario_home():
    data = read_file(FIXTURES + "/body-300.bin")
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body-300.bin", 8]
    sh = start_env(make_files(), ("clock", "minutely"), peer)
    wmod = worker_module()
    ends = []
    watch_ends(wmod, ends)
    ok = wait_link(sh)
    check(ok, "network up")
    in_flight = run_until(sh, lambda: wmod.S.get("t") is not None and wmod.S["t"].phase == 6
                         and n.peer_state()[P0_RESPONDED]
                         and 0 < n.peer_state()[P0_OFF] < n.peer_state()[P0_LEN], 6000)
    check(in_flight, "transfer in Body phase")
    t = wmod.S["t"]
    phase = t.phase
    board._press(HOME)
    for _ in range(2):
        wire_step(sh)
    held = z.phase(FG) == 3
    events = [{"kind": "home", "phase": phase, "held": held}]
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 12000)
    check(done, "worker transfer ended while held")
    status = wmod.LATEST["status"]
    size = wmod.S["size"]
    events.append({"kind": "worker_end", "bytes": size, "result": [status, size]})
    ended_ok = sum(1 for _tid, code in ends if code == 0)
    ended_other = sum(1 for _tid, code in ends if code != 0)
    links = [{"state": e[2]["state"]} for e in sh.events if e[0] == "link"]
    link_name = sh.zn.LINK_NAMES[sh.svc.link] if sh.svc is not None else "off"
    pub = n.published()
    port_up = bool(sh.svc is not None and sh.svc.link == LINK_UP
                   and pub is not None and (pub[2] & HAS_ADDRESS))
    return {
        "case": "home",
        "events": events,
        "home": {"held": held, "mode": sh.mode, "reason": sh.reason,
                 "still_held_at_end": z.phase(FG) == 3},
        "result": {
            "read": size == len(data) and wmod.LATEST["body_digest"] == body_digest(data),
            "transfer": [status, size],
            "ends": ends,
            "link": link_name,
            "port_up": port_up,
            "active": n.runtime()[5],
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "ended_ok": ended_ok,
            "ended_other": ended_other,
            "double_end": max(0, len(ends) - 1),
            "link_notes": links,
        },
    }


def scenario_sleep():
    url = "https://tls.test:8443/paced/sleep-net"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 0]
    extra = net_app(url=url, name="Net")
    sh = start_env(make_files(extra=extra, minutely=False), (None, "net"), peer)
    ok = wait_link(sh)
    check(ok, "network up")
    wmod = find_module("S")
    got_head = run_until(sh, lambda: wmod is not None and wmod.S.get("t") is not None
                         and wmod.S["t"].phase == 5, 6000)
    check(got_head, "transfer waits in HEAD")
    t = wmod.S["t"]
    tid = t.id
    fac = z.modules(WK).get("zeniba_net")
    events = [{"kind": "open", "phase": t.phase,
               "queued": transfer_event_list(wmod.RAW), "result": t.result()}]
    logs0 = len(sh.logged.lines)
    for slot in (FG, WK):
        gen = z.occupant(slot)
        if gen:
            sh.expect(slot, gen)
            z.stop(slot, gen)
    sh.pump(3000, lambda: not z.occupant(FG) and not z.occupant(WK))
    ended = t.result()
    events.append({"kind": "shutdown",
                   "transfer_ended_before": list(ended) if ended else None})
    quiet_ok = sh.quiesce()
    events.append({"kind": "quiesce", "ok": quiet_ok})
    logs = sh.logged.lines[logs0:]
    queued_after = transfer_event_list(wmod.RAW)
    ended_stopped = 1 if ended == (15, 0) else 0
    ended_other = 1 if ended is not None and ended != (15, 0) else 0
    end_count = sum(1 for k, _a in wmod.RAW if k == EV_END)
    forgotten = fac is not None and fac.transfer(tid) is None
    link_name = sh.net_note
    port_up = bool(sh.svc is not None and sh.svc.link == LINK_UP)
    return {
        "case": "sleep",
        "events": events,
        "result": {
            "terminal": list(ended) if ended else None,
            "active": n.runtime()[5],
            "link": link_name,
            "port_up": port_up,
            "slots": [z.occupant(FG), z.occupant(WK)],
            "svc_detached": sh.svc is None,
            "net_note": sh.net_note,
            "transfer_forgotten": forgotten,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "ended_stopped": ended_stopped,
            "ended_other": ended_other,
            "double_end": max(0, end_count - 1),
            "queued_after": queued_after,
            "logs": logs,
        },
    }


def scenario_handover_queue():
    files = make_files(extra=idle_app(), minutely=False)
    sh = start_env(files, ("clock", "idle"), None)
    wmod = worker_module()
    wk_gen = z.occupant(WK)
    # First step opens and runs the install operation; the record is then
    # INSTALLED and the next service step attempts EV_NET.
    n.set_ticks(z._ticks_ms())
    sh.step()
    hs_install = n.handover()
    check(hs_install[H_INSTALLED] == 1, "facade installed")
    for i in range(8):
        rc = z.post(WK, wk_gen, 0x100, i)
        check(rc == 0, "filler event queued")
    queued_full = z.queued(WK)
    events = [{"kind": "queue_full", "gen": wk_gen, "queued": queued_full}]
    hs0 = n.handover()
    n.set_ticks(z._ticks_ms())
    sh.step()
    hs1 = n.handover()
    full1 = hs1[H_POST_FULL] - hs0[H_POST_FULL]
    accepted1 = hs1[H_POSTS] - hs0[H_POSTS]
    rc1 = -5 if full1 > 0 else (0 if accepted1 > 0 else -3)
    in_mods = z.modules(WK) is not None and "zeniba_net" in z.modules(WK)
    check(full1 == 1 and in_mods, "full queue refused EV_NET with facade installed")
    events.append({"kind": "handover", "gen": wk_gen, "rc": rc1,
                   "facade_installed_at_post": in_mods,
                   "facade_in_modules": in_mods,
                   "injected": [wk_gen] if hs1[H_INSTALLED] > 0 else []})
    # The filler drained during that step; the next step retries EV_NET.
    wire_step(sh)
    hs2 = n.handover()
    drained = len([1 for e in wmod.EVENTS if e == "filler"]) if wmod else 0
    delivered_ev = wmod is not None and any(k == EV_NET for k, _a in wmod.RAW)
    check(delivered_ev, "ready handover retried and delivered")
    events.append({"kind": "drain_step", "drained": drained,
                   "posts": hs2[H_POSTS] + hs2[H_POST_FULL],
                   "queued": z.queued(WK),
                   "facade_still_installed": z.modules(WK) is not None
                   and "zeniba_net" in z.modules(WK)})
    sh.stop_slot(WK, wk_gen)
    sh.start_saved("idle", None)
    wmod2 = worker_module()
    got2 = run_until(sh, lambda: wmod2 is not None and any(k == EV_NET for k, _a in wmod2.RAW), 500)
    gen2 = z.occupant(WK)
    raw2 = [[int(k), int(a)] for k, a in wmod2.RAW] if wmod2 is not None else []
    hs3 = n.handover()
    rc2 = 0 if got2 else -3
    events.append({"kind": "handover_next_gen", "gen": gen2,
                   "rc": rc2, "queued": raw2})
    hs_end = n.handover()
    installed_final = [wk_gen] if hs_install[H_INSTALLED] > 0 else []
    if hs3[H_INSTALLED] > hs2[H_INSTALLED]:
        installed_final.append(gen2)
    attempts = hs_end[H_POSTS] + hs_end[H_POST_FULL]
    after_retry_posts = hs2[H_POSTS] + hs2[H_POST_FULL]
    return {
        "case": "handover_queue",
        "events": events,
        "result": {
            "facade_before_post": hs_install[H_INSTALLED] > 0,
            "refused_with": rc1,
            "posts_same_generation": after_retry_posts,
            "next_gen_rc": rc2,
            "next_gen_delivered": got2,
            "injected": installed_final,
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {"installed_facades": hs_end[H_INSTALLED]},
        "counters": {
            "posts": attempts,
            "refused": hs_end[H_POST_FULL],
            "accepted": hs_end[H_POSTS],
            "queue_gen1": z.queued(WK),
            "queue_gen2": len(raw2),
            "injected": len(installed_final),
        },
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
    summ = sh.wifi.save(SSID_A, KEY_A)
    events = [{"kind": "save", "result": summ["state"]}]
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
    joins = drv[0] - drv0[0]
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
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {"active_transfers": st["transfers"],
                    "harness_failures": len(h.failures)},
        "counters": {"joins": joins, "retries": max(0, joins - 1),
                     "interrupted": r["interrupted"], "transfers": st["transfers"]},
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
        except Exception as e:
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
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {"harness_failures": len(h.failures)},
        "counters": {
            "refused": refused.count(19),
            "flash_writes_release": w1 - w0,
            "flash_writes_remount": w2 - w1,
            "networks_after_remount": len(summ["networks"]),
        },
    }


def scenario_wake():
    files = make_files(extra=net_app(url=None, name="Net"), minutely=False, wifi=WIFI_A)
    sh = start_env(files, ("clock", "net"), None, observe_starts=True)
    ok = wait_link(sh)
    check(ok, "network up")
    for _ in range(100):
        w = worker_module()
        if w is not None and "ev_net" in w.EVENTS:
            break
        wire_step(sh)
    w = worker_module()
    boot_ev_net = bool(w is not None and "ev_net" in w.EVENTS)
    boot_link = sh.zn.LINK_NAMES[sh.svc.link] if sh.svc is not None else "none"
    old_svc = sh.svc
    events = [{"kind": "boot", "link": boot_link}]
    START_PHASE[0] = "quiesce"
    quiet_ok = sh.quiesce()
    stats_q = n.stats()
    active_after_quiesce = sh.svc is not None
    events.append({"kind": "quiesce", "ok": quiet_ok})
    START_PHASE[0] = "wake"
    started = sh.start_defaults()
    events.append({"kind": "wake", "started": started})
    ok = wait_link(sh)
    check(ok, "link returned after wake")
    for _ in range(500):
        w2 = worker_module()
        if w2 is not None and "ev_net" in w2.EVENTS:
            break
        wire_step(sh)
    w2 = worker_module()
    got_net = bool(w2 is not None and "ev_net" in w2.EVENTS)
    check(got_net, "new worker got EV_NET after wake")
    link_name = sh.zn.LINK_NAMES[sh.svc.link] if sh.svc is not None else "none"
    new_svc = sh.svc
    events = events + [{"kind": "link_up", "link": link_name}]
    return {
        "case": "wake",
        "events": events,
        "result": {
            "quiesce_ok": quiet_ok,
            "started": started,
            "new_worker_ev_net": got_net,
            "worker_running": z.phase(WK) == RUNNING,
            "link": bool(sh.svc is not None and sh.svc.link == LINK_UP),
        },
        "errors": [line for line in sh.logged.lines
                   if "error" in line.lower() or "fail" in line.lower()],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "start_sequence": list(START_SEQUENCE),
            "starts_total": len(START_SEQUENCE),
            "starts_before_quiesce": sum(1 for p in START_SEQUENCE if p == "boot"),
            "starts_at_wake": sum(1 for p in START_SEQUENCE if p == "wake"),
            "shutdowns_after_quiesce": stats_q[2],
            "driver_joins": n.driver()[0],
            "boot_ev_net": boot_ev_net,
            "active_after_quiesce": active_after_quiesce,
        },
    }


def collect_new_events(app_mod, seen, out, annotate_network):
    if app_mod is None:
        return
    evs = app_mod.EVENTS
    while seen[0] < len(evs):
        e = dict(evs[seen[0]])
        seen[0] += 1
        if annotate_network and "network" not in e and (
                e.get("kind") == "first_bytes"
                or (e.get("kind") == "end" and e.get("peer") == "after")):
            e["network"] = current_network()
        out.append(e)


def scenario_reconnect():
    url_fg = "https://tls.test:8443/paced/cut-fg"
    url_cut = "https://tls.test:8443/paced/cut-w"
    url_after = "https://tls.test:8443/paced/after"
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    extra = reconnect_apps(url_cut, url_after, url_fg)
    sh = start_env(make_files(wifi=WIFI_AB, extra=extra, minutely=False),
                   ("rf", "reconnect"), peer)
    ok = wait_link(sh, ssid=SSID_B)
    check(ok, "joined B")
    fg_mod = z.modules(FG).get("main") if z.modules(FG) else None
    if fg_mod is None and z.modules(FG):
        for k, v in z.modules(FG).items():
            if hasattr(v, "S") and hasattr(v, "EVENTS"):
                fg_mod = v
                break
    # Give the foreground app the same V1 worker facade the V1 S06 fixture
    # gives its foreground Fetcher, then ask it to open via a custom event.
    z.modules(FG)["zeniba_net"] = z.modules(WK).get("zeniba_net")
    fg_gen = z.occupant(FG)
    z.post(FG, fg_gen, 0x4E20, 0)
    fg_seen = [0]
    worker = find_module("S")
    w_seen = [0]
    events = []
    for _ in range(2000):
        wire_step(sh)
        collect_new_events(fg_mod, fg_seen, events, True)
        collect_new_events(worker, w_seen, events, True)
        firsts = [e for e in events if e.get("kind") == "first_bytes"]
        if len(firsts) >= 2:
            break
    check(len([e for e in events if e.get("kind") == "first_bytes"]) >= 2,
          "two transfers got first bytes")
    sh.wifi.select(SSID_A)
    n_issued = sh.wifi.facade().reconnect()
    applied = None
    for _ in range(300):
        n.set_ticks(z._ticks_ms())
        sh.poll_network()
        n.advance(5)
        res = sh.wifi.facade().result(n_issued)
        if res is not None:
            applied = res
            break
    check(applied is not None, "reconnect applied")
    events.append({"kind": "reconnect", "state": applied[0], "interrupted": applied[1]})
    old_gen = z.occupant(WK)
    # Stop the old worker before its queued END can be delivered, as the V1
    # N02 fixture does, then launch the replacement generation.
    sh.stop_slot(WK, old_gen)
    collect_new_events(fg_mod, fg_seen, events, True)
    collect_new_events(worker, w_seen, events, True)
    sh.start_saved("reconnect", None)
    worker2 = find_module("S")
    w2_seen = [0]
    link_recorded = False
    ended = 0
    for _ in range(12000):
        wire_step(sh)
        collect_new_events(fg_mod, fg_seen, events, True)
        collect_new_events(worker, w_seen, events, True)
        collect_new_events(worker2, w2_seen, events, True)
        if not link_recorded and sh.svc is not None and sh.svc.link == LINK_UP \
                and n.driver()[2] == SSID_A.encode():
            events.append({"kind": "link_up", "network": current_network()})
            link_recorded = True
        if worker2 is not None and worker2.S.get("after_res") is not None:
            ended = 1
            break
    check(ended == 1, "transfer after reconnect completed")
    st = peer_counts()
    fg_ends = [e for e in events if e.get("kind") == "end" and e.get("peer") == "foreground"]
    worker_ends = [e for e in events if e.get("kind") == "end" and e.get("peer") == "worker"]
    after_res = worker2.S["after_res"] if worker2 is not None else None
    after_code = CODE_NAMES[after_res[0]] if after_res and after_res[0] < len(CODE_NAMES) else None
    stale = worker2.S["foreign"] if worker2 is not None else 0
    dup_ends = max(0, len(fg_ends) - 1) + max(0, len(worker_ends) - 1)
    cc = native_cleanup()
    released = (cc["open_handles"] == 0 and cc["open_sockets"] == 0
                and cc["dns_pending"] == 0 and cc["active_transfers"] == 0)
    return {
        "case": "reconnect",
        "events": events,
        "result": {
            "foreground": [fg_ends[0]["code"], fg_ends[0]["detail"]] if fg_ends else None,
            "stale_delivery": stale > 0,
            "after": after_code,
            "network": current_network(),
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {
            "no_socket_open": cc["open_sockets"] == 0,
            "no_double_end": dup_ends == 0,
            "every_handle_socket_dns_released": released,
        },
        "counters": {
            "interrupted": applied[1],
            "foreground_ends": len(fg_ends),
            "worker_ends": len(worker_ends),
            "after_completed": ended if after_res and after_res[0] == 0 else 0,
        },
    }


def wait_network(sh, ssid, limit):
    return run_until(sh, lambda: sh.svc is not None and sh.svc.link == LINK_UP
                     and n.driver()[2] == ssid.encode()
                     and n.published() is not None and (n.published()[2] & HAS_ADDRESS), limit)


def scenario_save_during_download():
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body.bin", 128]
    url = "https://tls.test:8443/paced/old"
    files = make_files(wifi=WIFI_A, extra=save_app(url), minutely=False)
    sh = start_env(files, ("clock", "save"), peer)
    ok = wait_link(sh, ssid=SSID_A)
    check(ok, "joined A")
    events = [{"kind": "link_up", "network": current_network()}]
    worker = find_module("S")
    joins0 = n.driver()[0]
    requests_by_net = {}
    last_gets = [0]
    request_recorded = False
    save_info = {"selected": None, "flash_ops": False, "gen": None, "network": None}
    seen = [0]
    in_flight = False
    done = False
    for _ in range(20000):
        wire_step(sh)
        st = peer_counts()
        if st["gets"] > last_gets[0]:
            net = current_network()
            requests_by_net[net] = requests_by_net.get(net, 0) + st["gets"] - last_gets[0]
            last_gets[0] = st["gets"]
            if not request_recorded:
                request_recorded = True
                events.append({"kind": "request", "network": net, "expect": None})
        if worker is not None and worker.S.get("first") and not in_flight:
            in_flight = True
            while seen[0] < len(worker.EVENTS):
                events.append(dict(worker.EVENTS[seen[0]]))
                seen[0] += 1
            w0 = h.writes()
            save_sum = summary_norm(sh.wifi.save(SSID_B, KEY_B))
            w1 = h.writes()
            save_info["selected"] = save_sum["selected"]
            save_info["flash_ops"] = (w1 - w0) > 0
            save_info["gen"] = z.occupant(WK)
            save_info["network"] = "B" if save_sum["selected"] == SSID_B else "?"
            events.append({"kind": "save", "gen": save_info["gen"],
                           "network": save_info["network"], "flash_ops": save_info["flash_ops"]})
        while worker is not None and seen[0] < len(worker.EVENTS):
            events.append(dict(worker.EVENTS[seen[0]]))
            seen[0] += 1
        if worker is not None and worker.S.get("t") is None and worker.S.get("first") \
                and any(e.get("kind") == "end" for e in events):
            done = True
            break
    check(done and in_flight, "transfer completed after save")
    st = peer_counts()
    # The request's expected outcome is the peer's observed terminal state.
    term = peer_terminal(st)
    for e in events:
        if e.get("kind") == "request":
            e["expect"] = "ok" if term == "complete" else "cut"
    net_counts = requests_by_net
    net_a = "A"
    requests = net_counts.get(net_a, 0)
    other = sum(v for k, v in net_counts.items() if k != net_a)
    events.append({"kind": "server", "network": net_a, "requests": requests,
                   "other": other, "complete": 1 if st["p0_complete"] else 0})
    end_events = [e for e in events if e.get("kind") == "end"]
    end = end_events[-1] if end_events else None
    gens = [e.get("gen") for e in events if "gen" in e]
    joins_after_save = n.driver()[0]
    link_idx = next(i for i, e in enumerate(events) if e.get("kind") == "link_up")
    req_idx = next(i for i, e in enumerate(events) if e.get("kind") == "request")
    first_idx = next(i for i, e in enumerate(events) if e.get("kind") == "first_bytes")
    save_idx = next(i for i, e in enumerate(events) if e.get("kind") == "save")
    end_idx = next(i for i, e in enumerate(events) if e.get("kind") == "end")
    link_ok = (end is not None and end.get("code") == "ok"
               and worker is not None and end.get("detail") == worker.S["size"])
    cc = native_cleanup()
    released = (cc["open_handles"] == 0 and cc["open_sockets"] == 0
                and cc["dns_pending"] == 0 and cc["active_transfers"] == 0)
    dup_ends = max(0, len(end_events) - 1)
    return {
        "case": "save_during_download",
        "events": events,
        "result": {
            "fixture_ok": link_ok,
            "link_before_request": link_idx < req_idx,
            "save_between_first_and_end": first_idx < save_idx < end_idx,
            "generations_match": len(set(gens)) == 1,
            "network_a_throughout": joins_after_save == joins0,
            "save_selected_b": save_info["selected"] == SSID_B,
            "transfer_ok": link_ok,
            "server_a_single_complete": requests == 1 and other == 0 and st["p0_complete"],
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {
            "no_socket_open": cc["open_sockets"] == 0,
            "no_double_end": dup_ends == 0,
            "every_handle_socket_dns_released": released,
        },
        "counters": {
            "flash_ops": save_info["flash_ops"],
            "requests": requests,
            "other": other,
            "complete": 1 if st["p0_complete"] else 0,
        },
    }


def scenario_two_transfer():
    urls = ("https://tls.test:8443/paced/two-a", "https://tls.test:8443/paced/two-b")
    peer = [FIXTURES + "/good.der", FIXTURES + "/good.key", FIXTURES + "/body-4096.bin", 128]
    extra = two_app(urls[0], urls[1])
    sh = start_env(make_files(extra=extra, minutely=False), ("clock", "two"), peer)
    wmod = find_module("S")
    done = run_until(sh, lambda: wmod is not None and len(wmod.S["ends"]) == 2, 20000)
    check(done, "both transfers ended")
    st = peer_counts()
    ends = wmod.S["ends"]
    events = [{"kind": "open", "count": wmod.S["opens"]},
              {"kind": "end", "count": len(ends)}]
    return {
        "case": "two_transfer",
        "events": events,
        "result": {
            "both_ok": all(e[1] == 0 and e[2][0] == 0 for e in ends),
            "digests": ["%08x" % wmod.S["dig"][0], "%08x" % wmod.S["dig"][1]],
            "sizes": [wmod.S["size"][0], wmod.S["size"][1]],
        },
        "errors": [e for e in events if e.get("kind") == "error"],
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": native_cleanup(),
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "p0_gets": st["p0_gets"],
            "p1_gets": st["p1_gets"],
            "p0_reqlen": st["p0_reqlen"],
            "p1_reqlen": st["p1_reqlen"],
        },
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
    events = []
    if worker_started(sh):
        events.append({"kind": "start"})
    aux = observe_minutely(wmod, events)
    done = run_until(sh, lambda: wmod.LATEST["seq"] >= 1, 10000)
    check(done, "transfer ended fail-closed")
    st = peer_counts()
    status = wmod.LATEST["status"]
    code = CODE_NAMES[status] if 0 <= status < len(CODE_NAMES) else status
    return {
        "case": case,
        "events": events,
        "result": {
            "status": status,
            "code": code,
            "latest_seq": wmod.LATEST["seq"],
            "body_bytes": wmod.S["size"] if wmod.LATEST["seq"] else 0,
        },
        "errors": [code] + list(aux["errors"]),
        "after_close": list(aux["after_close"]),
        "cleanup": native_cleanup(),
        "counters": {
            "peer_accepted": st["accepted"],
            "peer_gets": st["gets"],
            "dns_queries": n.dns()[0],
        },
    }


def scenario_settings_mutants():
    files = make_files(extra=idle_app(), minutely=False, wifi=WIFI_A)
    sh = start_env(files, ("clock", "idle"), None)
    wait_link(sh)
    lines = [l for l in sh.logged.lines if l.startswith("ZenibaOS: Wi-Fi settings")]
    events = [{"kind": "boot_line", "line": lines[0] if lines else None}]
    file_before = h.read("/system/wifi.json")
    key_echoed = False
    rejected = False
    try:
        sh.wifi.save(SSID_B, "short")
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
    except Exception:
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
        "errors": list(h.failures),
        "after_close": [e for e in events if e.get("kind") == "after_close"],
        "cleanup": {"harness_failures": len(h.failures)},
        "counters": {"networks_after_replace": len(rep["networks"])},
        "persisted": persisted(sh),
    }


def nbytes_selected(v):
    return v.decode() if isinstance(v, bytes) else v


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
    normalize_trace(tr)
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
