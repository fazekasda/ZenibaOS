# SPDX-License-Identifier: Apache-2.0
"""N26 differential: the V1 Scanner of zeniba_wifiscan.py over the SET05
table (experiment/network-service/c/zeniba_scan.c) against the native
binding (scan_service.c with the scan.rs rules) over the N25 scan.c. Both
run on the same scripted driver (drv.c), loaded as two separate libraries.
One reader, interface epoch constant (V1 has no epoch).

usage: diff.py <v1 lib> <n26 lib> <zeniba_wifiscan.py dir> <seed> <scripts>
Prints one summary line; exit 1 and the first differences on mismatch."""

import ctypes as C
import random
import sys

v1lib, n26lib, pydir, seed, scripts = sys.argv[1:6]
sys.path.insert(0, pydir)
import zeniba_wifiscan as W  # noqa: E402

V1 = C.CDLL(v1lib, mode=C.RTLD_LOCAL)
N = C.CDLL(n26lib, mode=C.RTLD_LOCAL)


class Station(C.Structure):
    _fields_ = [("active", C.c_int), ("ap", C.c_int), ("status", C.c_int),
                ("epoch", C.c_uint32), ("driver_calls", C.c_int)]


class Ap(C.Structure):
    _fields_ = [("ssid", C.c_uint8 * 32), ("ssid_len", C.c_uint8), ("secured", C.c_uint8),
                ("channel", C.c_uint8), ("seen", C.c_uint8), ("rssi", C.c_int16)]


for lib in (V1, N):
    lib.drv_heard.argtypes = [C.c_int, C.c_char_p, C.c_int, C.c_int, C.c_int]
    lib.zn_scan_get.argtypes = [C.c_uint32, C.c_int, C.POINTER(Ap)]
V1st = Station.in_dll(V1, "drv_st")
Nst = Station.in_dll(N, "drv_st")
clock = [0]

SCAN_ETIMEDOUT, SCAN_ECANCELLED, SCAN_ELOST = -103, -104, -105


def rows(lib, t):
    out = []
    for i in range(lib.zn_scan_count(C.c_uint32(t))):
        a = Ap()
        assert lib.zn_scan_get(t, i, C.byref(a)) == 0
        out.append((bytes(a.ssid[:a.ssid_len]), a.rssi, bool(a.secured), a.channel))
    return out


class Native:
    """_zeniba_net's scan_* calls over the SET05 table."""
    SCAN_ETIMEDOUT, SCAN_ECANCELLED, SCAN_ELOST = SCAN_ETIMEDOUT, SCAN_ECANCELLED, SCAN_ELOST

    def scan_active(self):
        return bool(V1.zn_scan_active(C.c_uint32(clock[0])))

    def scan_start(self, timeout):
        t = C.c_uint32(0)
        rc = V1.zn_scan_start(C.c_uint32(clock[0]), C.c_uint32(timeout), C.byref(t))
        if rc == -101:
            raise OSError(16)
        if rc < 0:
            raise OSError(-rc)
        return t.value

    def scan_poll(self, t):
        rc = V1.zn_scan_poll(C.c_uint32(t), C.c_uint32(clock[0]))
        if rc == -106:
            raise ValueError
        return None if rc == 0 else rc

    def scan_results(self, t):
        if V1.zn_scan_count(C.c_uint32(t)) < 0:
            raise ValueError
        return rows(V1, t), V1.zn_scan_hidden(C.c_uint32(t))

    def scan_cancel(self, t):
        V1.zn_scan_cancel(C.c_uint32(t), C.c_uint32(clock[0]))


class Wlan:
    def __init__(self):
        self.ups = self.downs = 0

    def status(self):
        return V1st.status

    def active(self, on=None):
        if on is None:
            return bool(V1st.active)
        if on:
            self.ups += 1
        else:
            self.downs += 1
        V1.drv_set_active(1 if on else 0)


REASON = {1: "busy", 2: "joining", 6: "radio", 7: "timeout", 8: "cancelled", 9: "lost", 10: "error"}


class Native26:
    """The same public states as Scanner, from the binding."""

    def __init__(self):
        self.state, self.reason, self.reader, self.networks = "idle", None, 0, []

    def _fail(self, why):
        self.state, self.reason = "failed", REASON.get(why, "error")
        if self.reader:
            N.zn_scansvc_cancel(C.c_uint32(self.reader), C.c_uint32(clock[0]))
        self.reader = 0

    def start(self):
        if self.state == "scanning":
            return False
        self.networks, self.reason = [], None
        r, e = C.c_uint32(0), C.c_int32(0)
        rc = N.zn_scansvc_request(0, C.c_uint32(clock[0]), C.byref(r), C.byref(e))
        if rc:
            self._fail(rc)
            return False
        self.reader = r.value
        s = self._st()
        if s < 0:
            self._fail(-s)
            return False
        self.state = "scanning"
        return True

    def _st(self):
        t, e = C.c_uint32(0), C.c_int32(0)
        s = N.zn_scansvc_state(C.c_uint32(self.reader), C.byref(t), C.byref(e))
        self.table = t.value
        return s

    def poll(self):
        if self.state != "scanning":
            return self.state
        N.zn_scansvc_step(C.c_uint32(clock[0]))
        s = self._st()
        if s == 0:
            return "scanning"
        if s < 0:
            self._fail(-s if s != -100 else 8)
            return "failed"
        self.networks = rows(N, self.table)
        N.zn_scansvc_cancel(C.c_uint32(self.reader), C.c_uint32(clock[0]))
        self.reader, self.state = 0, "done"
        return "done"

    def cancel(self):
        if self.state == "scanning":
            self._fail(8)
        elif self.reader:
            N.zn_scansvc_cancel(C.c_uint32(self.reader), C.c_uint32(clock[0]))
            self.reader = 0
        self.networks = []


def run(rng, n):
    V1.drv_reset()
    V1.zn_scan_reset(0)
    N.glue_init()
    clock[0] = rng.randrange(1 << 32)
    wlan = Wlan()
    old = W.Scanner(wlan=wlan, native=Native())
    new = Native26()
    trace = []
    for step in range(n):
        op = rng.choice("ssppphhhcklqttax")
        if op == "s":
            a, b = old.start(), new.start()
        elif op == "p":
            a, b = old.poll(), new.poll()
        elif op == "h":
            args = (rng.randrange(40), ("net-%d" % rng.randrange(20)).encode(),
                    -rng.randrange(20, 90), rng.choice((0, 4, 6)), rng.randrange(16))
            V1.drv_heard(*args)
            N.drv_heard(*args)
            a = b = None
        elif op == "c":
            V1.drv_complete()
            N.drv_complete()
            a = b = None
        elif op == "l":
            V1.drv_lose()
            N.drv_lose()
            a = b = None
        elif op == "k":
            old.cancel()
            new.cancel()
            a = b = None
        elif op == "q":
            s = rng.choice((0, 0, 1, 2, 3))
            V1st.status = Nst.status = s
            a = b = None
        elif op == "x":
            V1.drv_itf_off()
            N.drv_itf_off()
            a = b = None
        elif op == "a":  # the service switches the interface
            on = rng.randrange(2)
            V1.drv_set_active(on)
            N.drv_set_active(on)
            a = b = None
        else:
            clock[0] = (clock[0] + rng.choice((500, 3000, 9000, 33000))) & 0xFFFFFFFF
            a = b = None
        nets_old = [(x.ssid, x.rssi, x.secured, x.channel) for x in old.networks]
        o = (a, old.state, old.reason, nets_old, wlan.ups, wlan.downs, V1st.active)
        m = (b, new.state, new.reason, new.networks, N.glue_ups_v(), N.glue_downs_v(), Nst.active)
        trace.append((step, op, o, m))
        seen[(old.state, old.reason)] = seen.get((old.state, old.reason), 0) + 1
        if o != m:
            return trace
    return None


N.glue_ups_v = lambda: C.c_int.in_dll(N, "glue_ups").value
N.glue_downs_v = lambda: C.c_int.in_dll(N, "glue_downs").value

seen = {}
rng = random.Random(int(seed))
done = events = 0
for i in range(int(scripts)):
    bad = run(rng, 60)
    events += 60
    if bad:
        for t in bad[-6:]:
            print(t)
        print("FAIL differential seed %s script %d" % (seed, i))
        sys.exit(1)
    done += 1
print("note differential seed %s: %d scripts, %d events, 0 differences" % (seed, done, events))
need = [("done", None), ("failed", "busy"), ("failed", "joining"), ("failed", "radio"),
        ("failed", "timeout"), ("failed", "cancelled"), ("failed", "lost")]
missing = [k for k in need if not seen.get(k)]
if missing:
    print("FAIL differential seed %s did not reach %r" % (seed, missing))
    sys.exit(1)
print("note differential seed %s reached: %s" % (seed, ", ".join(
    "%s/%s %d" % (a, b, seen[(a, b)]) for a, b in need)))
