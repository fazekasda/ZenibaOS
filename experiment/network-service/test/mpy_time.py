# SPDX-License-Identifier: Apache-2.0
#
# Runs the SNTP query (SET09A) under the MicroPython unix port with the
# badge's device port, real UDP sockets and a real TLS transfer beside it.
# Only the radio and DNS are stand-ins, as in mpy_cases.py.
#
# micropython mpy_time.py <service dir> <fixture host> <https port> <ca.der> <udp port> <silent udp port>
#
# test_network_time.py starts both servers. Prints "TIME RESULT PASS|FAIL n/m".
import sys
import time

sys.path.insert(0, sys.argv[1])
HOST, CA = sys.argv[2], sys.argv[4]
HTTPS, UDP, SILENT = int(sys.argv[3]), int(sys.argv[5]), int(sys.argv[6])


class _Module:
    pass


class _WLAN:
    PM_NONE = 0

    def __init__(self, interface):
        self.state = 0

    def active(self, *on):
        return True

    def config(self, **kw):
        pass

    def connect(self, ssid, key):
        self.state = 3

    def disconnect(self):
        self.state = 0

    def status(self, *what):
        return self.state


network = _Module()
network.STA_IF = 0
network.WLAN = _WLAN
dns = _Module()
dns.dns_start = lambda host: 1
dns.dns_poll = lambda token: "127.0.0.1"
dns.dns_cancel = lambda token: None
sys.modules["network"] = network
sys.modules["_zeniba_net"] = dns

import zeniba_net as zn  # noqa: E402
import zeniba_net_device as dev  # noqa: E402


class Sup:
    def current(self):
        return None


class Port(dev.Port):
    """Keeps every UDP socket, to see that it was closed."""

    def __init__(self):
        super().__init__()
        self.udp = []

    def udp_open(self, addr, port):
        s = super().udp_open(addr, port)
        self.udp.append(s)
        return s


results = []


def check(name, ok, detail=""):
    results.append(ok)
    print("TIME CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))


def finish(q, limit_ms):
    end = time.ticks_add(time.ticks_ms(), limit_ms)
    while q.result() is None and time.ticks_diff(end, time.ticks_ms()) > 0:
        svc.poll()
        time.sleep_ms(1)
    return q.result()


def query(udp_port):
    svc._time_asked = None  # the interval has its own test
    return svc.query_time("ntp.test", udp_port)


# The parser's 64-bit arithmetic with MicroPython integers.
msg = bytearray(48)
msg[0], msg[1] = 0x24, 1
for seconds, want in ((3944678400, zn.MIN_UTC), (0xFFFFFFFF, 2085978495), (0, 2085978496),
                      (2016466303, zn.MAX_UTC)):
    msg[40:44] = seconds.to_bytes(4, "big")
    msg[44:48] = b"\xff\xff\xff\xff"
    got = zn.parse_time(bytes(msg), bytes(8))
    check("parse-%d" % seconds, got == (zn.TIME_OK, want, 999), got)

port = Port()
svc = zn.Service(port, Sup())
with open(CA, "rb") as f:
    svc.configure({"ssid": "unix"}, f.read())
svc.join()
svc.poll()
check("random", len(port.random(8)) == 8 and port.random(8) != port.random(8))

# The second query runs beside a paced TLS transfer.
q = query(UDP)
check("answer", finish(q, 4000) == (zn.OK, 0), q.result())
check("utc", q.utc() in (2085978501, 2085978502), q.utc())
check("only-the-wrong-cookie-arrived", q.ignored == 1, q.ignored)

t = svc.open("https://%s:%d/paced/time-%d?size=20000&chunk=1000&interval_ms=20" % (HOST, HTTPS, time.ticks_us()),
             owner=zn.SYSTEM)
buf = bytearray(512)
total = 0
q = None
beside = False
while t.result() is None:
    svc.poll()
    total += t.readinto(buf)
    if q is None and t.phase == zn.BODY:
        q = query(UDP)
    if q is not None and q.result() is not None and t.result() is None:
        beside = True
    time.sleep_ms(1)
check("transfer", t.result() == (zn.OK, 20000) and total == 20000, t.result())
check("answer-beside-transfer", beside and q.result() == (zn.OK, 0), q and q.result())

q = query(SILENT)
t0 = time.ticks_ms()
code = finish(q, 8000)
took = time.ticks_diff(time.ticks_ms(), t0)
check("silent-times-out", code == (zn.ERR_TIMEOUT, zn.HEAD) and 4900 <= took < 6000, (code, took))

q = query(SILENT)
svc.poll()
svc.leave()
check("leave", q.result()[0] == zn.ERR_LINK)
check("closed", len(port.udp) == 4 and all([s.fileno() < 0 for s in port.udp]) and not port._peers,
      [s.fileno() for s in port.udp])

failed = len([r for r in results if not r])
print("TIME RESULT %s %d/%d" % ("FAIL" if failed else "PASS", len(results) - failed, len(results)))
