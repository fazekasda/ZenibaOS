# SPDX-License-Identifier: Apache-2.0
#
# Runs the P07 cases under the MicroPython unix port with the badge's device
# port (zeniba_net_device.Port). Its socket, select and tls (mbedTLS) calls run
# for real against the P06 fixture on loopback. Only the radio and DNS are
# stand-ins: `network` and `_zeniba_net` do not exist on the unix port.
#
# micropython mpy_cases.py <service dir> <fixture host> <good> <wrong-host> <untrusted> <ca.der> <run id>
#
# test_micropython_port.py starts the fixture and runs this script. Prints one
# "P07 CHECK ..." line per check and "P07 RESULT PASS|FAIL n/m".
import sys
import time

SERVICE, HOST = sys.argv[1], sys.argv[2]
PORTS = {"good": int(sys.argv[3]), "wrong-host": int(sys.argv[4]), "untrusted": int(sys.argv[5])}
CA, RUN_ID = sys.argv[6], sys.argv[7]
sys.path.insert(0, SERVICE)


class _Module:
    pass


class _WLAN:
    PM_NONE = 0

    def __init__(self, interface):
        self.state = 0

    def active(self, on):
        pass

    def config(self, **kw):
        pass

    def connect(self, ssid, key):
        self.state = 3

    def disconnect(self):
        self.state = 0

    def status(self):
        return self.state


network = _Module()
network.STA_IF = 0
network.WLAN = _WLAN
sys.modules["network"] = network
sys.modules["_zeniba_net"] = _Module()

import zeniba_net as zn  # noqa: E402
import zeniba_net_cases as cases  # noqa: E402
import zeniba_net_device as dev  # noqa: E402


class Port(dev.Port):
    """The badge port with the fixture name resolved to loopback."""

    def __init__(self):
        super().__init__()
        self.year = None
        self.dns = {}
        self.next_dns = 1
        self.raw = []  # every TCP socket connect() created

    def connect(self, addr, port):
        s = super().connect(addr, port)
        self.raw.append(s)
        return s

    def utc_year(self):
        return self.year if self.year is not None else time.gmtime()[0]

    def dns_start(self, host):
        token = self.next_dns
        self.next_dns += 1
        self.dns[token] = host
        return token

    def dns_poll(self, token):
        host = self.dns.pop(token)
        return (1, "127.0.0.1") if host == HOST else (-100, None)

    def dns_cancel(self, token):
        self.dns.pop(token, None)


class Sup:
    """Synchronous supervisor with the `_zeniba` event contract."""

    DEPTH = 8

    def __init__(self):
        self.apps = {}
        self.generation = [0, 0]
        self.next_gen = [1, 1]
        self.instances = [None, None]
        self.queues = [[], []]
        self.notes = []
        self.ctx = None

    def register(self, ref, factory):
        self.apps[ref] = factory

    def current(self):
        return self.ctx

    def occupant(self, slot):
        return self.generation[slot]

    def post(self, slot, generation, kind, arg):
        if generation == 0 or self.generation[slot] != generation:
            return zn.SV_ERR_STALE
        if len(self.queues[slot]) >= self.DEPTH:
            return zn.SV_ERR_FULL
        self.queues[slot].append((generation, kind, arg))
        return zn.SV_OK

    def spawn_worker(self, ref):
        if self.generation[1]:
            return -1
        g = self.next_gen[1]
        self.next_gen[1] += 1
        app = self.apps[ref]()
        self.generation[1] = g
        self.instances[1] = app
        self.queues[1] = []
        self.ctx = (1, g)
        try:
            app.start((1, g))
        finally:
            self.ctx = None
        return g

    def stop(self, slot, generation):
        if self.generation[slot] != generation:
            return zn.SV_ERR_STALE
        self.generation[slot] = 0
        self.instances[slot] = None
        self.queues[slot] = []
        self.notes.append((2, slot, generation, 1, 0))
        return zn.SV_OK

    def notices(self):
        n = self.notes
        self.notes = []
        return n

    def run(self, ms):
        end = time.ticks_add(time.ticks_ms(), ms)
        while time.ticks_diff(end, time.ticks_ms()) > 0:
            if not self.queues[1]:
                time.sleep_ms(1)
                return
            g, kind, arg = self.queues[1].pop(0)
            app = self.instances[1]
            if app is None or g != self.generation[1]:
                continue
            self.ctx = (1, g)
            try:
                # on_event is optional, as in zl_call_event().
                if hasattr(app, "on_event"):
                    app.on_event((1, g), kind, arg)
            finally:
                self.ctx = None


class Rig:
    tls_reads_clock = False  # mbedTLS on the unix port reads the host clock

    def __init__(self):
        self.port = Port()
        self.sv = Sup()
        self.svc = zn.Service(self.port, self.sv)
        with open(CA, "rb") as f:
            self.svc.configure({"ssid": "unix"}, f.read())
        self.endpoint = {v: (HOST, p) for v, p in PORTS.items()}
        self.run_id = RUN_ID
        self.results = []
        self.ticks_ms = time.ticks_ms
        self.ticks_add = time.ticks_add
        self.ticks_diff = time.ticks_diff

    def raw_sockets_open(self):
        """TCP sockets the service opened that are still open at the OS
        level. Catches a TLS close that never reached the socket."""
        return len([s for s in self.port.raw if s.fileno() >= 0])

    def log(self, text):
        print("P07 " + text)

    def check(self, name, ok, detail=""):
        self.results.append((name, ok))
        print("P07 CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def set_clock_unset(self):
        self.port.year = 2021

    def restore_clock(self):
        self.port.year = None

    def drop_link(self):
        self.svc.leave()

    def rejoin(self):
        self.svc.join()


rig = Rig()
cases.register(rig.sv)
rig.svc.join()
cases.Cases(rig).run()
failed = [n for n, ok in rig.results if not ok]
print("P07 RESULT %s %d/%d %s" % ("FAIL" if failed else "PASS", len(rig.results) - len(failed), len(rig.results),
                                   " ".join(failed)))
