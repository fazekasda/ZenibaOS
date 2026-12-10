# SPDX-License-Identifier: Apache-2.0
#
# Host tests for the badge packages under tools/hwbench/packages/: every
# .py file must compile under plain CPython and stay inside the rules the
# ZenibaOS runtime enforces (allowed imports, no f-strings, no walrus), and
# the probe app's behaviour is checked against fake _zeniba, _zeniba_board
# and zeniba_ipc modules.
import ast
import importlib.util
import io
import os
import re
import sys
import types
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGES = os.path.join(HERE, "packages")
PROBE_MAIN = os.path.join(PACKAGES, "probe", "main.py")
ALLOWED_IMPORTS = {"_zeniba", "_zeniba_board", "zeniba_ipc", "gc", "time"}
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
            for node in tree.body:
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for name in names:
                    self.assertIn(
                        name,
                        ALLOWED_IMPORTS,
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


if __name__ == "__main__":
    unittest.main()