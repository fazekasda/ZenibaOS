# SPDX-License-Identifier: Apache-2.0
"""The P08 replace scenario on the host, end to end against the P06 fixture.

The guest sources the badge writes into its fixture directory
(zeniba_p08_apps.PACKAGES) run unchanged under CPython: the clock and the
button foregrounds on the calling thread, the worker on a second thread as
on core 1. Each launch loads a package into its own module namespace with a
private module cache, like the P05 loader, and system code hands the worker
the same NetFacade the badge does. The network service is zeniba_net with
CPython TLS (network-service/test/host_rig.py) and callback delivery
through operation handles. The timeline goes through the badge's own checks
(zeniba_p08_trace) and the correlator.

What the host cannot show, and this test does not claim: a physical button
press (the press is synthetic, so input-physical must fail here), the
display, the radio, two cores and the badge's memory. Those are the bench
gate in docs/lifecycle-gate.md.
"""

from __future__ import annotations

import builtins
import json
import os
import sys
import threading
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIFECYCLE = HERE.parent
NET = LIFECYCLE.parent / "network-service"
sys.path.insert(0, str(LIFECYCLE))
sys.path.insert(0, str(NET))
sys.path.insert(0, str(NET / "test"))

import correlate  # noqa: E402
import zeniba_net as zn  # noqa: E402
import zeniba_p08_apps as apps  # noqa: E402
import zeniba_p08_trace as tr  # noqa: E402
from host_rig import FakeSupervisor, Fixture, HostPort  # noqa: E402

PERIOD = 1 << 30
# zeniba_p08.REASONS: notice reason codes as the badge prints them.
REASONS = {1: "requested", 2: "stopped-by-owner", 3: "owner-stopped", 4: "replaced", 5: "exited",
           6: "start-failed", 7: "raised"}
EVIDENCE = Path(os.environ.get("P08_EVIDENCE", "evidence"))
VERBOSE = bool(os.environ.get("P08_VERBOSE"))


def _ticks_us():
    return (time.monotonic_ns() // 1000) & (PERIOD - 1)


def _ticks_diff(a, b):
    return ((a - b + PERIOD // 2) & (PERIOD - 1)) - PERIOD // 2


# MicroPython's time functions the guests use, with the badge's 2**30 wrap.
TIME = types.SimpleNamespace(
    ticks_us=_ticks_us,
    ticks_ms=lambda: (time.monotonic_ns() // 1_000_000) & (PERIOD - 1),
    ticks_diff=_ticks_diff,
    ticks_add=lambda a, d: (a + d) & (PERIOD - 1),
    sleep_ms=lambda ms: time.sleep(ms / 1000),
)


class Clock:
    """zeniba_p08.Clock on the shim."""

    def __init__(self):
        self.raw = _ticks_us()
        self.ext = 0

    def now(self):
        raw = _ticks_us()
        self.ext += _ticks_diff(raw, self.raw)
        self.raw = raw
        return self.ext

    def at(self, raw):
        self.now()
        return self.ext + _ticks_diff(raw & (PERIOD - 1), self.raw)


class Board:
    """_zeniba_board for the host. Like the badge binding it refuses the
    worker, whose callbacks run on the second thread here."""

    WIDTH, HEIGHT = 160, 120
    HOME, A, B, C, UP, DOWN = 0x20, 0x10, 0x08, 0x04, 0x02, 0x01

    def __init__(self, sv):
        self.sv = sv
        self.frames = 0
        self.texts = []

    def _core0(self):
        cur = self.sv.current()
        if cur is not None and cur[0] == 1:
            raise RuntimeError("board services: core 0 only")

    def rgb(self, r, g, b):
        return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)

    def fill(self, x, y, w, h, color):
        self._core0()

    def text(self, x, y, s, scale, color):
        self._core0()
        self.texts.append(s)
        return len(s) * 6 * scale

    def present(self, vsync=False):
        self._core0()
        self.frames += 1
        return 0

    def rtc(self):
        self._core0()
        t = time.gmtime()
        return 0, (t[0], t[1], t[2], t[3], t[4], t[5], 0)


class GuestZ:
    """The `_zeniba` calls the P08 guests make."""

    def __init__(self, sv):
        self.sv = sv
        self.timers = 0

    def current(self):
        return self.sv.current()

    def after(self, ms, callback, period=None):
        # The clock's redraw timer. The host scenario checks no frames.
        self.timers += 1
        return self.timers

    def listen(self, callback):
        return self.sv.listen(callback)

    def cancel(self, handle):
        return self.sv.cancel(handle)

    def spawn_worker(self, ref):
        return self.sv.spawn_worker(ref)


class Packages:
    """Loads a package per launch into a fresh namespace and module cache.
    Imports resolve against that instance only: its cache, the stand-in
    built-ins, its own package files, then the host's standard library."""

    def __init__(self, sv, board):
        self.shims = {"_zeniba": GuestZ(sv), "_zeniba_board": board, "time": TIME}
        self.caches = {}

    def factory(self, pkg):
        return lambda: self.load(pkg)

    def load(self, pkg):
        files = apps.PACKAGES[pkg]
        cache = {}

        def find(name, globals=None, locals=None, fromlist=(), level=0):
            if level == 0 and name in cache:
                return cache[name]
            if level == 0 and name in self.shims:
                return self.shims[name]
            if level == 0 and name + ".py" in files:
                return module(name)
            return builtins.__import__(name, globals, locals, fromlist, level)

        def module(name):
            m = types.ModuleType(name)
            m.__dict__["__builtins__"] = dict(vars(builtins), __import__=find)
            m.__file__ = "%s/%s.py" % (pkg, name)
            cache[name] = m
            try:
                exec(compile(files[name + ".py"], m.__file__, "exec"), m.__dict__)
            except BaseException:
                del cache[name]
                raise
            return m

        entry = module("main")
        self.caches[id(entry)] = cache
        return entry

    def cache_of(self, instance):
        return self.caches[id(instance)]


class Run:
    """System code of the badge experiment, reduced to the replace
    scenario and an owned-worker stop, on the host rig."""

    def __init__(self, fixture):
        self.fixture = fixture
        self.port = HostPort()
        self.sv = FakeSupervisor(threaded=True)
        self.svc = zn.Service(self.port, self.sv)
        self.svc.configure({"ssid": "host-test"}, fixture.ca_der())
        self.https_port = fixture.ports["good"]
        self.board = Board(self.sv)
        self.pkgs = Packages(self.sv, self.board)
        for ref, pkg in apps.REGISTRY:
            self.sv.register(ref, self.pkgs.factory(pkg))
        self.clock = Clock()
        self.lines = []
        self.events = []
        self.run_id = "h8%x" % (time.monotonic_ns() & 0xFFFFFFF)
        self.wout = None
        self.wseen = {}
        self.fg_out = None
        self.fg_last = None
        self.fg_gen = 0
        self.seq = 0
        self.digest = None
        self.link_samples = 0
        self.link_down = 0

    def close(self):
        self.sv.close()

    def log(self, text):
        line = "P08 %7d ms %s" % (self.clock.now() // 1000, text)
        self.lines.append(line)
        if VERBOSE:
            print(line)

    def tl(self, name, t_us=None, **fields):
        t = self.clock.now() if t_us is None else t_us
        ev, line = tr.record(t, name, fields)
        self.events.append(ev)
        self.lines.append(line)
        if VERBOSE:
            print(line)

    def step(self):
        self.svc.poll()
        self.link_samples += 1
        if self.svc.link != zn.LINK_UP:
            self.link_down += 1
        self.sv.run(5)
        for kind, slot, generation, reason, detail in self.sv.notices():
            if kind == 2:
                self.svc.instance_stopped(slot, generation)
            # Into the timeline as zeniba_p08.Experiment.collect_notices does.
            self.tl(tr.NOTICE, kind="started" if kind == 1 else "stopped", slot=slot, gen=generation,
                    reason=REASONS.get(reason, "-"), cls=detail >> 24, line=detail & 0xFFFFFF)
        self.watch()

    def pump(self, ms, until=None):
        end = time.monotonic() + ms / 1000
        while time.monotonic() < end:
            self.step()
            if until is not None and until():
                return True
        return until is not None and until()

    def watch(self):
        o = self.wout
        if o is not None:
            ident = {"gen": o[apps.W_GEN], "token": o[apps.W_TOKEN]}
            if "open" not in self.wseen and o[apps.W_OPEN_US] is not None:
                self.wseen["open"] = True
                self.tl(tr.OPEN, self.clock.at(o[apps.W_OPEN_US]), request=o[apps.W_REQUEST], op=o[apps.W_OP],
                        **ident)
            if "first" not in self.wseen and o[apps.W_FIRST_US] is not None:
                self.wseen["first"] = True
                self.tl(tr.FIRST_BYTES, self.clock.at(o[apps.W_FIRST_US]), bytes=o[apps.W_FIRST_BYTES], **ident)
            if "final" not in self.wseen and o[apps.W_CODE] is not None:
                self.wseen["final"] = True
                self.tl(tr.FINAL_BYTES, self.clock.at(o[apps.W_FINAL_US]), bytes=o[apps.W_BYTES],
                        code=o[apps.W_CODE], **ident)
                self.tl(tr.DIGEST, sha=o[apps.W_SHA], ok=o[apps.W_SHA] == self.digest,
                        header_ok=o[apps.W_HEADER_OK], **ident)
        f = self.fg_out
        if f is not None:
            last = f[1]
            if last is not None and last is not self.fg_last:
                self.fg_last = last
                self.tl(tr.INPUT_HANDLED, self.clock.at(last[-1]), gen=self.fg_gen, seq=last[0])

    def get_json(self, path):
        t = self.svc.open("https://%s:%d%s" % ("zeniba-fixture.test", self.https_port, path), owner=zn.SYSTEM)
        body = bytearray()
        buf = bytearray(256)

        def drain():
            while True:
                n = t.readinto(buf)
                if not n:
                    return t.ended
                body.extend(buf[:n])

        self.pump(15000, drain)
        res = t.result()
        t.close()
        self.svc.poll()
        return json.loads(bytes(body).decode()) if res and res[0] == zn.OK else None

    def link(self, name):
        s = self.svc.stats
        fields = {"joins": s["joins"], "link_lost": s["link_lost"], "state": zn.LINK_NAMES[self.svc.link]}
        if name == tr.LINK_UP:
            self.link_samples = self.link_down = 0
        else:
            # The host does not time its samples; the badge does.
            fields.update(samples=self.link_samples, down=self.link_down, gap_us=0)
        self.tl(name, **fields)

    def launch_fg(self, ref, kind):
        # The badge's launch_foreground() replaces the occupant, which the
        # supervisor reports as stopped with reason replaced.
        old = self.sv.occupant(0)
        if old:
            self.sv.stop(0, old, reason=4)
            self.step()
        g = self.sv.launch_foreground(ref)
        # The badge waits for the instance to run, which records its started
        # notice, before fg_started.
        self.step()
        self.fg_gen = g
        self.fg_out = self.sv.instances[0].OUT if kind == "buttons" else None
        self.fg_last = None
        self.tl(tr.FG_STARTED, gen=g, app=kind)
        return g

    def start_worker(self, name, size, pause_ms):
        g = self.sv.spawn_worker(apps.WORKER)
        self.step()
        request = "%s-%s" % (self.run_id, name)
        url = "https://zeniba-fixture.test:%d/paced/%s?size=%d&seed=zenibaos&first_pause_ms=%d" % (
            self.https_port, request, size, pause_ms)
        instance = self.sv.instances[1]
        self.pkgs.cache_of(instance)["zeniba_net"] = apps.NetFacade(self.svc, url, request, pause_ms + 15000,
                                                                    pause_ms + 60000)
        self.wout = instance.OUT
        self.wseen = {}
        self.tl(tr.WORKER_STARTED, gen=g, token=self.wout[apps.W_TOKEN])
        self.sv.post(1, g, apps.START, 0)
        return g, request


class HostScenario(unittest.TestCase):
    SIZE = 65536

    @classmethod
    def setUpClass(cls):
        cls.fixture = Fixture().start()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.stop()

    def run_rig(self, pause_ms=1500):
        r = Run(self.fixture)
        self.addCleanup(r.close)
        r.log("BEGIN run=%s power_on_run=1 release=host version=host-cpython" % r.run_id)
        r.log("IMAGE release=host version=host-cpython")
        # The host worker uses the fixture's default interval of 20 ms.
        r.log("RUN id=%s fixture=zeniba-fixture.test port=%d size=%d pause_ms=%d control_pause_ms=4000 "
              "owned_pause_ms=120000 interval_ms=20 owned_interval_ms=100 synthetic=1"
              % (r.run_id, r.https_port, self.SIZE, pause_ms))
        r.svc.join()
        self.assertTrue(r.pump(5000, lambda: r.svc.link == zn.LINK_UP))
        doc = r.get_json("/manifest?size=%d&seed=zenibaos" % self.SIZE)
        r.digest = doc["sha256"]
        r.log("MANIFEST size=%d sha256=%s" % (self.SIZE, r.digest))
        return r

    def test_replace_during_download(self):
        r = self.run_rig()
        r.log("SCENARIO replace")
        r.link(tr.LINK_UP)
        fg = r.launch_fg(apps.CLOCK, "clock")
        wk, request = r.start_worker("main", self.SIZE, 1500)
        self.assertTrue(r.pump(10000, lambda: r.wout[apps.W_FIRST_US] is not None), "first bytes")
        r.tl(tr.REPLACE, from_gen=fg, app="buttons")
        fg2 = r.launch_fg(apps.BUTTONS, "buttons")
        # Allocation pressure from the new foreground, and the press. The
        # host has no button: the press is synthetic and says so.
        for i in range(5):
            r.sv.post(0, fg2, apps.TICK, i)
        r.pump(100)
        r.seq += 1
        r.tl(tr.PRESS, seq=r.seq, mask=apps_mask_a(), synthetic=1)
        r.sv.post(0, fg2, apps.INPUT, (r.seq << 8) | apps_mask_a())
        self.assertTrue(r.pump(20000, lambda: r.wout[apps.W_CODE] is not None), "final bytes")
        r.pump(100)
        n = r.get_json("/requests/%s" % request)["count"]
        r.tl(tr.SERVER_COUNT, request=request, count=n)
        r.link(tr.LINK_CHECK)
        r.log("RESULT INCOMPLETE host run: synthetic press")
        checks = tr.evaluate_replacement(r.events, "replace", {"digest": r.digest, "size": self.SIZE,
                                                               "request": request})
        failed = {name: detail for name, ok, detail in checks if not ok}
        self.assertEqual(sorted(failed), ["replace-input-physical"], failed)
        self.assertEqual(r.sv.occupant(1), wk)
        self.assertEqual(r.wout[apps.W_GEN], wk)
        # The worker heard only operation completions, on its own handle.
        worker = [d for d in r.sv.delivered_to if d[0] == 1]
        self.assertTrue(worker)
        self.assertTrue(all(k in (apps.START, FakeSupervisor.EVENT_OPERATION) for _s, _g, k, _a in worker))
        self.assertEqual(r.svc.stats["signals_stale"], 0)
        self.assertEqual(r.svc.stats["link_lost"], 0)
        self.assertEqual(r.board.texts.count("PRESS A"), 1)
        # The worker closed its transfer from the final callback, which
        # also gave back its operation handle.
        r.pump(50)
        self.assertEqual(r.svc.active(), 0)
        self.assertEqual(r.sv.operations(1), 0)
        self.assertEqual(r.port.open_sockets, set())
        # The badge stops the worker at the end of the scenario.
        r.sv.stop(1, wk)
        r.step()

        # The correlator agrees with the server's log.
        r.log("END run=%s" % r.run_id)
        server = self.fixture.events("good")
        checks, merged = correlate.analyse(r.lines, server, scenarios=("replace",))
        failed = {name: detail for name, ok, detail in checks if not ok}
        # The correlator refuses the host run as gate evidence, and says
        # why: a host image, a synthetic press, no badge check lines or
        # verdict, no badge metrics, no board and no fixture directory.
        # Every replace check except the physical press passes, and so does
        # everything it can check against the real fixture's log: one
        # session, the request, first chunk, pause and complete no sooner
        # than the fixture can send them, the clock bounds and the pause
        # spanning the press.
        self.assertEqual(sorted(failed), [
            "badge-checks", "badge-result", "board-record", "cleanup-record", "image-identity",
            "input-physical-all", "replace-input-physical", "run-config", "run-metrics"],
            "\n".join("%s %s" % kv for kv in sorted(failed.items())))
        names = [name for name, _ok, _d in checks]
        for name in ("fixture-session", "fixture-monotonic", "run-requests", "replace-server-request",
                     "replace-server-first-chunk", "replace-server-pause", "replace-server-terminal",
                     "replace-server-order", "replace-causal-order", "fixture-common-offset",
                     "replace-server-paused-across-input", "replace-link-counters-unchanged", "replace-lifecycle"):
            self.assertIn(name, names)
        EVIDENCE.mkdir(exist_ok=True)
        (EVIDENCE / "host-replace.log").write_text("\n".join(r.lines) + "\n")
        (EVIDENCE / "host-replace-fixture.jsonl").write_text(
            "\n".join(json.dumps(e) for e in server if e.get("request_id") == request) + "\n")
        (EVIDENCE / "host-replace-correlated.txt").write_text(
            "\n".join(merged + ["%s %s %s" % ("PASS" if ok else "FAIL", n, d) for n, ok, d in checks]) + "\n")

    def test_stopped_worker_releases_transfer_and_handle(self):
        r = self.run_rig()
        r.launch_fg(apps.CLOCK, "clock")
        wk, request = r.start_worker("owned", self.SIZE, 20000)
        self.assertTrue(r.pump(10000, lambda: r.wout[apps.W_FIRST_US] is not None))
        op = r.wout[apps.W_OP]
        self.assertEqual(r.svc.active(), 1)
        self.assertEqual(r.sv.operations(1), 1)
        stopped = r.svc.stats["ended"][zn.ERR_STOPPED]
        r.sv.stop(1, wk)
        r.pump(100)
        self.assertEqual(r.svc.stats["ended"][zn.ERR_STOPPED], stopped + 1)
        self.assertEqual(r.svc.active(), 0)
        self.assertEqual(r.svc.stats["sockets_open"], 0)
        self.assertEqual(r.port.open_sockets, set())
        self.assertEqual(r.sv.operations(1), 0)
        # A late completion for the old handle reaches nobody.
        self.assertFalse(r.sv.signal(op))
        self.assertEqual(r.sv.post(1, wk, apps.START, 0), zn.SV_ERR_STALE)
        # The slot is reusable, and the replacement hears nothing of the old
        # transfer.
        wk2 = r.sv.spawn_worker(apps.WORKER)
        self.assertNotEqual(wk2, wk)
        out2 = r.sv.instances[1].OUT
        r.pump(300)
        self.assertEqual(out2[apps.W_CALLBACKS], 0)
        self.assertEqual(r.get_json("/requests/%s" % request)["count"], 1)
        r.sv.stop(1, wk2)

    def test_board_refuses_the_worker(self):
        sv = FakeSupervisor()
        board = Board(sv)
        sv.local.ctx = (1, 1)
        with self.assertRaises(RuntimeError):
            board.present()
        sv.local.ctx = (0, 1)
        self.assertEqual(board.present(), 0)


def apps_mask_a():
    return Board.A


if __name__ == "__main__":
    unittest.main()
