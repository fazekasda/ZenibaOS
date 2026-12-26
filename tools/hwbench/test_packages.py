# SPDX-License-Identifier: Apache-2.0
#
# Host tests for the badge packages under tools/hwbench/packages/: every
# .py file must compile under plain CPython and stay inside the rules the
# ZenibaOS runtime enforces (allowed imports, no f-strings, no walrus), and
# the probe app's behaviour is checked against fake _zeniba, _zeniba_board
# and zeniba_ipc modules, and the ipcsrv/ipcfg bench apps against fakes of
# the same modules plus a fake time (CPython's time has no ticks_ms).
import ast
import importlib.util
import io
import json
import os
import re
import sys
import types
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGES = os.path.join(HERE, "packages")
PROBE_MAIN = os.path.join(PACKAGES, "probe", "main.py")
IPCSRV_MAIN = os.path.join(PACKAGES, "ipcsrv", "worker.py")
IPCSRV_MANIFEST = os.path.join(PACKAGES, "ipcsrv", "app.json")
IPCFG_MAIN = os.path.join(PACKAGES, "ipcfg", "main.py")
IPCFG_MANIFEST = os.path.join(PACKAGES, "ipcfg", "app.json")
ALLOWED_IMPORTS = {"_zeniba", "_zeniba_board", "zeniba_ipc", "zeniba_wifiscan", "gc", "time"}
FSTRING_RE = re.compile(r"""(^|[^A-Za-z0-9_])f['"]""")


def py_files():
    out = []
    for root, _dirs, files in os.walk(PACKAGES):
        for name in sorted(files):
            if name.endswith(".py"):
                out.append(os.path.join(root, name))
    return sorted(out)


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestPackagesCompile(unittest.TestCase):
    def test_every_package_file_compiles(self):
        files = py_files()
        self.assertTrue(files, "no .py files found under tools/hwbench/packages/")
        for path in files:
            with open(path, "r", encoding="utf-8") as fh:
                source = fh.read()
            try:
                compile(source, path, "exec")
            except SyntaxError as e:
                self.fail("%s does not compile: %s" % (path, e))

    def test_no_fstrings_or_walrus(self):
        for path in py_files():
            with open(path, "r", encoding="utf-8") as fh:
                source = fh.read()
            for i, line in enumerate(source.splitlines(), 1):
                self.assertIsNone(
                    FSTRING_RE.search(line),
                    "%s:%d: f-string is not allowed: %s" % (path, i, line),
                )
                self.assertNotIn(
                    ":=",
                    line,
                    "%s:%d: walrus operator is not allowed: %s" % (path, i, line),
                )

    def test_top_level_imports_are_allowed(self):
        for path in py_files():
            with open(path, "r", encoding="utf-8") as fh:
                tree = ast.parse(fh.read(), path)
            siblings = {name[:-3] for name in os.listdir(os.path.dirname(path)) if name.endswith(".py")}
            for node in tree.body:
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    self.assertIn(
                        name,
                        ALLOWED_IMPORTS | siblings,
                        "%s: top-level import %r is not allowed" % (path, name),
                    )

    def test_probe_defines_callbacks(self):
        with open(PROBE_MAIN, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), PROBE_MAIN)
        defined = set()
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                defined.add(node.name)
        for name in ("start", "on_event", "tick", "on_reply", "draw"):
            self.assertIn(name, defined, "probe/main.py must define %s()" % name)


class TestProbeBehaviour(unittest.TestCase):
    def setUp(self):
        self.after_calls = []
        self.drawn = []
        self.requests = []
        self.fake_ret = 7

        z = types.ModuleType("_zeniba")

        def after(ms, cb, period=None):
            self.after_calls.append((ms, cb, period))

        z.after = after
        b = types.ModuleType("_zeniba_board")
        b.WIDTH = 160
        b.HEIGHT = 120
        b.fill = lambda x, y, w, h, color: None
        b.text = lambda x, y, s, scale, color: self.drawn.append(s)
        b.present = lambda vsync=False: 0
        ipc = types.ModuleType("zeniba_ipc")
        ipc.OK = 0

        def request(service, value, cb, timeout):
            self.requests.append((service, value, cb, timeout))
            return self.fake_ret

        ipc.request = request
        self.saved = {}
        for name, mod in (("_zeniba", z), ("_zeniba_board", b), ("zeniba_ipc", ipc)):
            self.saved[name] = sys.modules.get(name)
            sys.modules[name] = mod
        self.probe = load_module(PROBE_MAIN, "probe_under_test")

    def tearDown(self):
        for name, mod in self.saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def test_start_schedules_timer(self):
        self.probe.start((1, 3))
        self.assertEqual(len(self.after_calls), 1)
        ms, cb, period = self.after_calls[0]
        self.assertEqual(ms, 200)
        self.assertIs(cb, self.probe.tick)
        self.assertEqual(period, 5000)
        self.assertTrue(self.drawn, "start() must draw once")

    def test_tick_requests_latest_and_waits_while_outstanding(self):
        self.probe.start((1, 3))
        self.probe.tick((1, 3), 1)
        self.assertEqual(len(self.requests), 1)
        service, value, cb, timeout = self.requests[0]
        self.assertEqual(service, "minutely")
        self.assertEqual(value, "latest")
        self.assertIs(cb, self.probe.on_reply)
        self.assertEqual(timeout, 2000)
        self.probe.tick((1, 3), 2)
        self.assertEqual(len(self.requests), 1, "no second request while outstanding")

    def test_on_reply_prints_and_draws(self):
        self.probe.start((1, 3))
        self.probe.tick((1, 3), 1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.probe.on_reply(
                (1, 3), 7, 0,
                {"seq": 2, "status": 0, "t_mono": 1234, "body_digest": "0badc0de"},
            )
        self.assertEqual(
            buf.getvalue().strip(),
            "PROBE latest ipc=0 seq=2 status=0 t_mono=1234 digest=0badc0de n=1",
        )
        self.assertTrue(
            any(s == "seq 2" for s in self.drawn),
            "draw() must show the seq, drew: %r" % (self.drawn,),
        )
        self.assertIsNone(self.probe.S["rid"], "on_reply must clear the outstanding rid")

    def test_negative_request_status_prints(self):
        self.fake_ret = -1
        self.probe.start((1, 3))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.probe.tick((1, 3), 1)
        self.assertEqual(buf.getvalue().strip(), "PROBE ipc status=-1")

    def test_on_event_redraws_on_resumed(self):
        self.probe.start((1, 3))
        self.drawn.clear()
        self.probe.on_event((1, 3), 0x4202, 0)
        self.assertTrue(self.drawn, "EV_RESUMED must redraw")
        self.drawn.clear()
        self.probe.on_event((1, 3), 0x4201, 0)
        self.assertEqual(self.drawn, [], "other events must not redraw")


class TestIpcManifests(unittest.TestCase):
    def test_ipcsrv_app_json(self):
        with open(IPCSRV_MANIFEST, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        self.assertEqual(
            manifest,
            {"v": 1, "name": "ipcsrv", "foreground": None,
             "worker": "worker.py", "service": "weather"},
        )

    def test_ipcfg_has_no_app_json(self):
        self.assertFalse(
            os.path.exists(IPCFG_MANIFEST),
            "ipcfg is a plain foreground app and must not ship an app.json",
        )


class TestIpcSrvBehaviour(unittest.TestCase):
    def test_has_no_on_event(self):
        # Its answers after the Wi-Fi join are the badge check of HF8.
        self.assertFalse(hasattr(self.worker, "on_event"))

    def setUp(self):
        self.after_calls = []
        self.registered = []
        self.replies = []

        z = types.ModuleType("_zeniba")

        def after(ms, cb, period=None):
            self.after_calls.append((ms, cb, period))

        z.after = after
        ipc = types.ModuleType("zeniba_ipc")
        ipc.OK = 0

        def register(name, handler):
            self.registered.append((name, handler))
            return 0

        def reply(rid, value):
            self.replies.append((rid, value))
            return True

        ipc.register = register
        ipc.reply = reply
        tm = types.ModuleType("time")
        tm.ticks_ms = lambda: 1000
        self.saved = {}
        for name, mod in (("_zeniba", z), ("zeniba_ipc", ipc), ("time", tm)):
            self.saved[name] = sys.modules.get(name)
            sys.modules[name] = mod
        self.worker = load_module(IPCSRV_MAIN, "ipcsrv_under_test")

    def tearDown(self):
        for name, mod in self.saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def test_start_registers_and_schedules_flush(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.worker.start((0, 1))
        self.assertEqual(self.registered, [("weather", self.worker.on_request)])
        self.assertEqual(len(self.after_calls), 1)
        ms, cb, period = self.after_calls[0]
        self.assertEqual(ms, 2000)
        self.assertIs(cb, self.worker.flush)
        self.assertEqual(period, 2000)
        self.assertEqual(buf.getvalue().strip(), "IPCSRV start register=0")

    def test_requests_park_and_flush_replies_all(self):
        with redirect_stdout(io.StringIO()):
            self.worker.start((0, 1))
            self.worker.on_request((0, 1), 1, "latest")
            self.worker.on_request((0, 1), 2, "latest")
        self.assertEqual(self.worker.S["parked"], [1, 2])
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.worker.flush((0, 1), 1)
        self.assertEqual(
            buf.getvalue().strip(),
            "IPCSRV flush n=1 replied=2 of=2 answered=2",
        )
        self.assertEqual(
            self.replies,
            [(1, {"n": 1, "t": 1000}), (2, {"n": 1, "t": 1000})],
        )
        self.assertEqual(self.worker.S["parked"], [])
        self.assertEqual(self.worker.S["answered"], 2)


class TestIpcCfgBehaviour(unittest.TestCase):
    def setUp(self):
        self.after_calls = []
        self.drawn = []
        self.requests = []
        self.next_rid = 1
        self.refuse = None

        z = types.ModuleType("_zeniba")

        def after(ms, cb, period=None):
            self.after_calls.append((ms, cb, period))

        z.after = after
        b = types.ModuleType("_zeniba_board")
        b.WIDTH = 160
        b.HEIGHT = 120
        b.fill = lambda x, y, w, h, color: None
        b.text = lambda x, y, s, scale, color: self.drawn.append(s)
        b.present = lambda vsync=False: 0
        ipc = types.ModuleType("zeniba_ipc")
        ipc.OK = 0
        ipc.MISSING = -1
        ipc.BUSY = -2
        ipc.LIMIT = -3
        ipc.TIMEOUT = -4
        ipc.PEER_GONE = -5

        def request(service, value, cb, timeout):
            self.requests.append((service, value, cb, timeout))
            if self.refuse is not None:
                return self.refuse
            rid = self.next_rid
            self.next_rid += 1
            return rid

        ipc.request = request
        tm = types.ModuleType("time")
        tm.ticks_ms = lambda: 1000
        self.saved = {}
        for name, mod in (("_zeniba", z), ("_zeniba_board", b),
                          ("zeniba_ipc", ipc), ("time", tm)):
            self.saved[name] = sys.modules.get(name)
            sys.modules[name] = mod
        self.app = load_module(IPCFG_MAIN, "ipcfg_under_test")

    def tearDown(self):
        for name, mod in self.saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod

    def test_start_draws_and_schedules_tick(self):
        with redirect_stdout(io.StringIO()):
            self.app.start((1, 3))
        self.assertTrue(self.drawn, "start() must draw once")
        self.assertEqual(len(self.after_calls), 1)
        ms, cb, period = self.after_calls[0]
        self.assertEqual(ms, 500)
        self.assertIs(cb, self.app.tick)
        self.assertEqual(period, 1000)

    def test_tick_fills_four_outstanding_requests(self):
        self.app.start((1, 3))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.app.tick((1, 3), 1)
        self.assertEqual(len(self.requests), 4)
        for service, value, cb, timeout in self.requests:
            self.assertEqual(service, "weather")
            self.assertEqual(value, "latest")
            self.assertIs(cb, self.app.on_end)
            self.assertEqual(timeout, 3000)
        self.assertEqual(self.app.S["out"], 4)
        self.assertEqual(self.app.S["sent"], 4)
        lines = buf.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(line.startswith("IPCFG sent rid=") for line in lines))
        with redirect_stdout(io.StringIO()):
            self.app.tick((1, 3), 2)
        self.assertEqual(len(self.requests), 4, "a full window sends nothing")

    def test_on_end_prints_status_and_decrements_out(self):
        self.app.start((1, 3))
        with redirect_stdout(io.StringIO()):
            self.app.tick((1, 3), 1)
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.app.on_end((1, 3), 2, -5, None)
        line = buf.getvalue().strip()
        self.assertIn("status=-5", line)
        self.assertIn("out=3", line)
        self.assertEqual(self.app.S["out"], 3)
        self.assertEqual(self.app.S["endings"], 1)
        self.assertEqual(self.app.S["last"], -5)
        self.assertEqual(self.app.S["counts"][-5], 1)

    def test_next_tick_sends_exactly_one_after_an_ending(self):
        self.app.start((1, 3))
        with redirect_stdout(io.StringIO()):
            self.app.tick((1, 3), 1)
            self.app.on_end((1, 3), 2, -5, None)
            self.app.tick((1, 3), 2)
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(self.app.S["out"], 4)

    def test_refused_status_prints(self):
        self.refuse = -1
        self.app.start((1, 3))
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.app.tick((1, 3), 1)
        self.assertIn("IPCFG refused status=-1", buf.getvalue())
        self.assertEqual(self.app.S["out"], 0)
        self.assertEqual(self.app.S["counts"][-1], 1)

    def test_on_event_prints_and_redraws_on_resumed(self):
        self.app.start((1, 3))
        self.drawn.clear()
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.app.on_event((1, 3), 0x4202, 0)
        self.assertIn("IPCFG resumed t=1000 endings=0", buf.getvalue().strip())
        self.assertTrue(self.drawn, "EV_RESUMED must redraw")
        self.drawn.clear()
        with redirect_stdout(io.StringIO()):
            self.app.on_event((1, 3), 0x4201, 0)
        self.assertEqual(self.drawn, [], "other events must not redraw")


class FakeBadge:
    """The modules that the apps of the extra bench parts use. Time passes only
    in advance() and, one millisecond for each, in ticks_ms() and read()."""

    MISSING, OK = -1, 0

    def __init__(self, folder):
        self.folder = os.path.join(PACKAGES, folder)
        self.now, self.timers, self.drawn, self.requests = 0, [], [], []
        self.services, self.scans, self.reads, self.replies = {}, [], 0, []
        self.damage = {}  # which read of a package file goes wrong, and how

    def ticks_ms(self):
        self.now += 1
        return self.now

    def advance(self, ms):
        end = self.now + ms
        while self.timers and min(self.timers)[0] <= end:
            at, n, fn, period = min(self.timers)
            self.timers.remove((at, n, fn, period))
            self.now = max(self.now, at)
            self.timers.append((at + period, n, fn, period))
            fn((0, 1), n)
            while self.replies:  # after the request has returned, as on the badge
                self.replies.pop(0)()
        self.now = max(self.now, end)

    def read(self, name):
        self.reads += 1
        with open(os.path.join(self.folder, name), "rb") as f:
            return self.damage.get(self.reads, lambda x: x)(f.read())

    def request(self, service, value, callback, timeout_ms=2000):
        if service not in self.services:
            return self.MISSING
        self.requests.append(callback)
        self.services[service]((1, 1), len(self.requests), value)
        return len(self.requests)

    def modules(self):
        badge = self

        class Scanner:
            """Answers from badge.scans: ("busy",) refuses, ("ok", "done", 3)
            accepts and ends with three networks."""

            state, reason = "idle", None

            def start(self):
                self.plan = badge.scans.pop(0)
                if self.plan[0] != "ok":
                    self.state, self.reason = "failed", self.plan[0]
                    return False
                self.state, self.reason = "scanning", None
                return True

            def poll(self):
                if self.state == "scanning":
                    self.state = self.plan[1]
                    self.reason = self.plan[2] if self.state == "failed" else None
                return self.state

            def results(self, limit=None):
                return [None] * self.plan[2]

        def after(ms, fn, period=None):
            badge.timers.append((badge.now + ms, len(badge.timers) + 1, fn, period))

        def reply(rid, value):
            badge.replies.append(lambda: badge.requests[rid - 1]((0, 1), rid, badge.OK, value))
            return True

        def text(x, y, s, scale, color):
            if x + 6 * scale * len(s) > 160 or y + 8 * scale > 120:
                raise AssertionError("%r does not fit the screen" % s)
            badge.drawn.append(s)

        return {
            "_zeniba": types.SimpleNamespace(after=after, read=self.read),
            "_zeniba_board": types.SimpleNamespace(WIDTH=160, HEIGHT=120, text=text, present=lambda vsync=False: 0,
                                                   fill=lambda *a: badge.drawn.clear()),
            "zeniba_ipc": types.SimpleNamespace(OK=0, MISSING=-1, request=self.request, reply=reply,
                                                register=lambda name, fn: self.services.update({name: fn})),
            "zeniba_wifiscan": types.SimpleNamespace(Scanner=Scanner),
            "time": types.SimpleNamespace(ticks_ms=self.ticks_ms, ticks_diff=lambda a, b: a - b),
        }


class ExtraPartsCase(unittest.TestCase):
    """The apps of docs/emulator-badge-comparison.md, parts X1 to X3."""

    package = None

    def setUp(self):
        self.badge = FakeBadge(self.package)
        fakes = self.badge.modules()
        before = dict(sys.modules)

        def restore():
            sys.modules.clear()
            sys.modules.update(before)

        self.addCleanup(restore)
        sys.modules.update(fakes)
        sys.path.insert(0, self.badge.folder)
        self.addCleanup(sys.path.remove, self.badge.folder)
        self.out = io.StringIO()

    def load(self, name):
        with redirect_stdout(self.out):
            return load_module(os.path.join(self.badge.folder, name + ".py"), "%s_%s" % (self.package, name))

    def go(self, fn, *args):
        with redirect_stdout(self.out):
            return fn(*args)


class TestScanTest(ExtraPartsCase):
    package = "scantest"

    def test_the_first_try_is_made_in_start(self):
        self.badge.scans = [("busy",), ("busy",), ("ok", "done", 3)]
        app = self.load("main")
        self.go(app.start, (0, 1))
        self.assertEqual(len(self.badge.scans), 2)
        self.assertIn("first try busy", self.badge.drawn)
        self.go(self.badge.advance, 3000)
        self.assertEqual(self.badge.drawn[1:5], ["first try busy", "tries 3", "busy 2", "other none"])
        self.assertEqual(self.badge.drawn[-1], "FOUND 3")
        self.assertRegex(self.out.getvalue(), r"^SCANTEST app: first try busy, tries 3, .*FOUND 3\n$")

    def test_a_scan_that_was_accepted_too_early_shows(self):
        self.badge.scans = [("ok", "failed", "cancelled"), ("ok", "failed", "radio"), ("ok", "failed", "radio"),
                            ("ok", "done", 0)]
        app = self.load("main")
        self.go(app.start, (0, 1))
        self.go(self.badge.advance, 9000)
        self.assertEqual(self.badge.drawn[1:5], ["first try accepted", "tries 4", "busy 0",
                                                 "other cancelled radio"])
        self.assertEqual(self.badge.drawn[-1], "FOUND 0")

    def test_busy_for_ever_ends(self):
        self.badge.scans = [("busy",)] * 100
        app = self.load("main")
        self.go(app.start, (0, 1))
        self.go(self.badge.advance, 60000)
        self.assertEqual(self.badge.drawn[-1], "NO SCAN ENDED WELL")
        self.assertEqual(len(self.badge.scans), 40)

    def test_with_a_worker_only_the_worker_scans(self):
        self.badge.scans = [("busy",), ("ok", "done", 5)]
        worker, app = self.load("worker"), self.load("main")
        self.go(worker.start, (1, 1))
        self.assertEqual(len(self.badge.scans), 1, "the worker tries in start()")
        self.go(app.start, (0, 1))
        self.go(self.badge.advance, 3000)
        self.assertEqual(self.badge.scans, [])
        self.assertEqual((self.badge.drawn[0], self.badge.drawn[-1]), ("SCAN TEST worker", "FOUND 5"))
        self.assertIn("SCANTEST worker: ", self.out.getvalue())
        self.badge.services.clear()
        self.go(self.badge.advance, 1000)
        self.assertEqual(self.badge.drawn[-1], "the worker is gone")


class TestLoadTest(ExtraPartsCase):
    package = "loadtest"

    def test_the_parts_are_what_the_worker_expects(self):
        worker = self.load("worker")
        self.assertGreater(worker.READS, 8 * worker.PARTS)
        self.assertGreaterEqual(self.badge.now, worker.PARTS * worker.PART_MS)
        self.assertEqual(sorted(x for x in os.listdir(self.badge.folder) if x.startswith("part")),
                         ["part%d.py" % n for n in range(worker.PARTS)])

    def test_a_wrong_byte_or_an_error_ends_the_load(self):
        def fail(data):
            raise OSError(5)

        for damage in (lambda x: x[:-2] + b"\n\n", lambda x: x[:4096 // 8], fail):
            self.badge.reads, self.badge.damage = 0, {20: damage}
            with self.assertRaises((ValueError, OSError)):
                self.load("worker")

    def test_a_module_with_wrong_rows_ends_the_load(self):
        sys.modules["part3"] = types.SimpleNamespace(ROWS=(1, 2))
        with self.assertRaisesRegex(ValueError, "part3 has wrong rows"):
            self.load("worker")

    def test_the_screen_counts_until_the_worker_is_there(self):
        app, worker = self.load("main"), None
        self.go(app.start, (0, 1))
        self.go(self.badge.advance, 5300)
        self.assertIn("5", self.badge.drawn)
        worker = self.load("worker")
        self.go(worker.start, (1, 1))
        self.go(self.badge.advance, 500)
        self.assertEqual(self.badge.drawn, ["LOAD TEST", "LOADED", "reads %d" % worker.READS])

    def test_a_worker_that_never_comes(self):
        app = self.load("main")
        self.go(app.start, (0, 1))
        self.go(self.badge.advance, 29000)
        self.assertNotIn("NOT LOADED", self.badge.drawn)
        self.go(self.badge.advance, 2000)
        self.assertEqual(self.badge.drawn, ["LOAD TEST", "NOT LOADED"])


if __name__ == "__main__":
    unittest.main()