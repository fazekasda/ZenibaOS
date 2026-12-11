# SPDX-License-Identifier: Apache-2.0
"""Host stand-ins for the badge: a CPython port of the network service, a
simulated supervisor with the `_zeniba` event contract, and a rig that runs
the P06 fixture on loopback.

HostPort uses real non-blocking sockets and CPython's ssl module with the
fixture's test CA, so certificate chain, hostname and handshake failures come
from a real TLS stack. Association, DNS and the clock are simulated.
"""

from __future__ import annotations

import json
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERVICE = HERE.parent
FIXTURE = SERVICE.parent.parent / "tools" / "paced-fixture" / "fixture.py"
sys.path.insert(0, str(SERVICE))

import zeniba_net as zn  # noqa: E402

FIXTURE_HOST = "zeniba-fixture.test"


class HostPort:
    def __init__(self):
        self.t0 = time.monotonic_ns()
        self.year = None  # None: the host clock
        self.up = False
        self.joined_at = None
        self.join_delay_ms = 50
        self.fail_join = False
        self.resolver = {FIXTURE_HOST: "127.0.0.1"}
        self.dns_delay_ms = 20
        self._dns = {}
        self._next_dns = 1
        self.open_sockets = set()
        self.dns_cancelled = 0

    # time
    def ticks_ms(self):
        return (time.monotonic_ns() - self.t0) // 1_000_000

    def ticks_us(self):
        return (time.monotonic_ns() - self.t0) // 1_000

    @staticmethod
    def ticks_add(t, d):
        return t + d

    @staticmethod
    def ticks_diff(a, b):
        return a - b

    ticks_diff_us = ticks_diff

    def utc_year(self):
        return self.year if self.year is not None else time.gmtime()[0]

    @staticmethod
    def allocate_lock():
        return threading.Lock()

    # association
    def join(self, config):
        assert config["ssid"]
        self.up = False
        self.joined_at = None if self.fail_join else self.ticks_ms()

    def leave(self):
        self.up = False
        self.joined_at = None

    def link_up(self):
        if not self.up and self.joined_at is not None and self.ticks_ms() - self.joined_at >= self.join_delay_ms:
            self.up = True
        return self.up

    def join_failed(self):
        return self.fail_join

    # DNS
    def dns_start(self, host):
        token = self._next_dns
        self._next_dns += 1
        self._dns[token] = (host, self.ticks_ms())
        return token

    def dns_poll(self, token):
        host, started = self._dns[token]
        if self.ticks_ms() - started < self.dns_delay_ms:
            return 0, None
        del self._dns[token]
        addr = self.resolver.get(host)
        return (1, addr) if addr else (-100, None)

    def dns_cancel(self, token):
        if self._dns.pop(token, None) is not None:
            self.dns_cancelled += 1

    def dns_pending(self):
        return len(self._dns)

    # TCP and TLS
    def connect(self, addr, port):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setblocking(False)
        s.connect_ex((addr, port))
        self.open_sockets.add(s)
        return s

    def connected(self, s):
        import select

        _r, w, x = select.select([], [s], [s], 0)
        if x or w:
            err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
            if err:
                raise OSError(err, os.strerror(err))
            return True
        return False

    def wrap_tls(self, s, host, ca_der):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.check_hostname = True
        ctx.load_verify_locations(cadata=ca_der)
        t = ctx.wrap_socket(s, server_hostname=host, do_handshake_on_connect=False)
        self.open_sockets.discard(s)
        self.open_sockets.add(t)
        t._zn_handshaken = False
        return t

    def send(self, t, data):
        try:
            if not t._zn_handshaken:
                t.do_handshake()
                t._zn_handshaken = True
            return t.send(data)
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            return None

    def recv(self, t, n):
        try:
            return t.recv(n)
        except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            return None
        except ssl.SSLEOFError:
            return b""

    def close(self, s):
        self.open_sockets.discard(s)
        s.close()

    def classify(self, e, phase):
        if isinstance(e, ssl.SSLCertVerificationError):
            if e.verify_code == 62:  # X509_V_ERR_HOSTNAME_MISMATCH
                return zn.ERR_CERT_NAME, 62
            if e.verify_code in (9, 10):  # not yet valid, expired
                return zn.ERR_CERT_TIME, e.verify_code
            return zn.ERR_CERT_CHAIN, e.verify_code
        errno_ = getattr(e, "errno", None) or 0
        if phase == zn.CONNECTING:
            return zn.ERR_CONNECT, errno_
        if phase == zn.HANDSHAKE:
            return zn.ERR_TLS, errno_
        if isinstance(e, (ConnectionError, ssl.SSLError, OSError)):
            return zn.ERR_IO, errno_
        raise e  # a bug in the service, not a network outcome


class FakeSupervisor:
    """The `_zeniba` calls the service and the cases use, with the P03/P04
    semantics that matter here: per-instance event queues of depth 8,
    generation-checked posts (STALE for a stopped instance), current() bound
    only inside a callback, and stopped notices. Callbacks run synchronously
    in run(); `threaded=True` runs the worker's callbacks on a second thread
    instead, like core 1.

    It also has the P05 operation table calls the service uses for callback
    delivery: listen() for the bound instance, signal() from system code,
    cancel() by the owner, completions that merge until delivered, and
    handles that go stale when their instance stops."""

    DEPTH = 8
    OPS_PER_SLOT = 8
    EVENT_OPERATION = 0x8001

    def __init__(self, threaded=False):
        self.apps = {}
        self.generation = [0, 0]
        self.next_gen = [1, 1]
        self.instances = [None, None]
        self.queues = [[], []]
        self.notes = []
        self.local = threading.local()
        self.threaded = threaded
        self.cond = threading.Condition()
        self.worker_thread = None
        self.posted = 0
        self.full = 0
        self.stale = 0
        self.delivered_to = []  # (slot, generation, kind, arg)
        self.ops = {}  # handle -> [slot, generation, callback, pending]
        self.next_op = 1
        self.signals_stale = 0
        self.ops_delivered = 0

    def register(self, ref, factory):
        self.apps[ref] = factory

    def current(self):
        return getattr(self.local, "ctx", None)

    def occupant(self, slot):
        return self.generation[slot]

    def post(self, slot, generation, kind, arg):
        with self.cond:
            if generation == 0 or self.generation[slot] != generation:
                self.stale += 1
                return zn.SV_ERR_STALE
            if len(self.queues[slot]) >= self.DEPTH:
                self.full += 1
                return zn.SV_ERR_FULL
            self.queues[slot].append((generation, kind, arg))
            self.posted += 1
            self.cond.notify_all()
            return zn.SV_OK

    def listen(self, callback):
        ctx = self.current()
        if ctx is None:
            raise RuntimeError("not inside an instance")
        with self.cond:
            if sum(1 for o in self.ops.values() if o[0] == ctx[0]) >= self.OPS_PER_SLOT:
                raise RuntimeError("too many operations")
            handle = self.next_op
            self.next_op += 1
            self.ops[handle] = [ctx[0], ctx[1], callback, False]
            return handle

    def cancel(self, handle):
        ctx = self.current()
        with self.cond:
            o = self.ops.get(handle)
            if o is None or ctx != (o[0], o[1]):
                return False
            del self.ops[handle]
            return True

    def signal(self, handle):
        with self.cond:
            o = self.ops.get(handle)
            if o is None:
                self.signals_stale += 1
                return False
            if not o[3]:
                # The runtime keeps a ready operation until its post fits the
                # instance's queue, so a completion is never dropped as full.
                o[3] = True
                self.queues[o[0]].append((o[1], self.EVENT_OPERATION, handle))
                self.cond.notify_all()
            return True

    def operations(self, slot):
        with self.cond:
            return sum(1 for o in self.ops.values() if o[0] == slot)

    def spawn_worker(self, ref):
        return self._launch(1, ref)

    def launch_foreground(self, ref):
        return self._launch(0, ref)

    def _launch(self, slot, ref):
        if self.generation[slot]:
            return zn.SV_ERR_STALE
        g = self.next_gen[slot]
        self.next_gen[slot] += 1
        app = self.apps[ref]()
        with self.cond:
            self.generation[slot] = g
            self.instances[slot] = app
            self.queues[slot] = []
        self._call(slot, g, app.start, (slot, g))
        self.notes.append((1, slot, g, 0, 0))
        return g

    def stop(self, slot, generation, reason=1):
        """Stops the instance. `reason` is the notice's reason code: 1
        (requested) by default, 4 (replaced) when a launch replaces it."""
        with self.cond:
            if self.generation[slot] != generation:
                return zn.SV_ERR_STALE
            self.generation[slot] = 0
            self.instances[slot] = None
            self.queues[slot] = []
            # Stop cancels every operation of the instance: its handles go stale.
            self.ops = {h: o for h, o in self.ops.items() if o[0] != slot}
        self.notes.append((2, slot, generation, reason, 0))
        return zn.SV_OK

    def notices(self):
        n, self.notes = self.notes, []
        return n

    def _call(self, slot, g, fn, *args):
        self.local.ctx = (slot, g)
        try:
            fn(*args)
        finally:
            self.local.ctx = None

    def _dispatch_one(self, slot):
        with self.cond:
            if not self.queues[slot]:
                return False
            g, kind, arg = self.queues[slot].pop(0)
            app = self.instances[slot]
            if g != self.generation[slot] or app is None:
                return True
            if kind == self.EVENT_OPERATION:
                o = self.ops.get(arg)
                if o is None or (o[0], o[1]) != (slot, g):
                    return True  # stale: never reaches guest code
                o[3] = False
                callback = o[2]
                self.ops_delivered += 1
        if kind == self.EVENT_OPERATION:
            self.delivered_to.append((slot, g, kind, arg))
            self._call(slot, g, callback, (slot, g), arg)
            return True
        self.delivered_to.append((slot, g, kind, arg))
        # on_event is optional, as in zl_call_event().
        if hasattr(app, "on_event"):
            self._call(slot, g, app.on_event, (slot, g), kind, arg)
        return True

    def run(self, ms):
        if self.threaded:
            self._ensure_worker_thread()
            moved = self._dispatch_one(0)
            if not moved:
                time.sleep(0.001)
            return
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            moved = self._dispatch_one(0) | self._dispatch_one(1)
            if not moved:
                time.sleep(0.001)
                return

    def _ensure_worker_thread(self):
        if self.worker_thread is not None:
            return
        self.worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
        self.worker_running = True
        self.worker_thread.start()

    def _worker_loop(self):
        while self.worker_running:
            if not self._dispatch_one(1):
                with self.cond:
                    self.cond.wait(0.005)

    def close(self):
        if self.worker_thread is not None:
            self.worker_running = False
            with self.cond:
                self.cond.notify_all()
            self.worker_thread.join(2)


class Fixture:
    """Three P06 fixture servers on loopback, one per certificate variant,
    with throwaway certificates in a temporary state directory."""

    VARIANTS = ("good", "wrong-host", "untrusted")

    def __init__(self):
        self.work = tempfile.TemporaryDirectory(prefix="zn-fixture-")
        self.state = Path(self.work.name) / "state"
        self.procs = {}
        self.ports = {}
        self.logs = {}

    def start(self):
        subprocess.run(
            [sys.executable, str(FIXTURE), "certs", "--state-dir", str(self.state), "--hostname", FIXTURE_HOST],
            check=True, capture_output=True,
        )
        for variant in self.VARIANTS:
            self.start_variant(variant)
        return self

    def start_variant(self, variant, port=0):
        if port == 0:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        log = Path(self.work.name) / ("%s.jsonl" % variant)
        log.write_text("")
        proc = subprocess.Popen(
            [sys.executable, str(FIXTURE), "serve", "--state-dir", str(self.state), "--variant", variant,
             "--bind", "127.0.0.1", "--port", str(port), "--log", str(log)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.procs[variant] = proc
        self.ports[variant] = port
        self.logs[variant] = log
        deadline = time.monotonic() + 15
        while '"listening"' not in log.read_text():
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("fixture %s did not start" % variant)
            time.sleep(0.05)

    def kill(self, variant):
        """Drops every connection of that server at once (SIGKILL)."""
        proc = self.procs.pop(variant)
        proc.kill()
        proc.wait()

    def ca_der(self):
        return (self.state / "ca.der").read_bytes()

    def events(self, variant):
        return [json.loads(line) for line in self.logs[variant].read_text().splitlines() if line.strip()]

    def stop(self):
        for proc in self.procs.values():
            proc.terminate()
        for proc in self.procs.values():
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.procs = {}
        self.work.cleanup()


class HostRig:
    """The rig interface of zeniba_net_cases on the host."""

    tls_reads_clock = False  # CPython checks validity against the host clock

    def __init__(self, fixture, threaded=False, verbose=False):
        self.fixture = fixture
        self.port = HostPort()
        self.sv = FakeSupervisor(threaded=threaded)
        self.svc = zn.Service(self.port, self.sv)
        self.svc.configure({"ssid": "host-test"}, fixture.ca_der())
        self.endpoint = {v: (FIXTURE_HOST, p) for v, p in fixture.ports.items()}
        self.run_id = "h%x" % (time.monotonic_ns() & 0xFFFFFFF)
        self.results = []
        self.verbose = verbose
        self.ticks_ms = self.port.ticks_ms
        self.ticks_add = self.port.ticks_add
        self.ticks_diff = self.port.ticks_diff

    def log(self, text):
        if self.verbose:
            print("P07 %s" % text)

    def check(self, name, ok, detail=""):
        self.results.append((name, bool(ok), detail))
        self.log("CHECK %s %s %s" % ("PASS" if ok else "FAIL", name, detail))

    def failures(self):
        return [r for r in self.results if not r[1]]

    def set_clock_unset(self):
        self.port.year = 2021

    def restore_clock(self):
        self.port.year = None

    def drop_link(self):
        self.port.leave()

    def rejoin(self):
        self.svc.join()
